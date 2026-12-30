"""MCP servers that people with the right role add while the app runs (`server.mcp_editors`): what may be said of one,
how it is kept, and how every server that shares the database comes to know it.

Such a server is somebody else's: it is never `trusted`, gets no person's token, and is an address, never a program.
What its tools say of themselves is held to from the start: an agent has only those that somebody accepted as they
were."""

from __future__ import annotations

import asyncio
import json
import logging
import re
from collections.abc import Mapping
from typing import TYPE_CHECKING, Literal

import httpx
from langchain_core.tools import BaseTool
from pydantic import Field, field_validator

from keystone.connectors.config import ConnectorsConfig
from keystone.connectors.sealing import Sealer
from keystone.core.connectors import ConnectorError
from keystone.core.errors import ConfigError, KeystoneError, NotFoundError, PermissionDeniedError
from keystone.core.http import origin, root_errors
from keystone.core.project import settings_of
from keystone.core.results import utcnow
from keystone.core.specparts import McpBinding
from keystone.core.strict import Strict
from keystone.mcp.accepted import Definition, State, definition
from keystone.mcp.away import AwayError
from keystone.mcp.config import McpServerConfig
from keystone.mcp.guarded import Running, checked_address
from keystone.storage import LastingMcpServers, McpServer, McpServersHere, McpServerStore
from keystone.storage.shared import StoreInUse

if TYPE_CHECKING:
    from keystone.agents import Keystone

log = logging.getLogger("keystone.mcp")
SERVICE = "mcp_servers"
NAME = re.compile(r"[a-z][a-z0-9_-]{0,62}")
HEADER = re.compile(r"[A-Za-z0-9!#$%&'*+.^_`|~-]{1,100}")
OURS = {"host", "connection", "content-length", "content-type", "transfer-encoding", "accept"}
"""Headers that the client writes itself."""
LONGEST = 1_000_000
"""Characters of all that a server's tools say of themselves."""


class McpServerError(KeystoneError):
    code = "mcp.refused"


class McpAddressError(McpServerError):
    code = "mcp.address_refused"


class McpChangedError(KeystoneError):
    """Somebody else changed it, or it says something else of its tools than what was looked at."""

    code = "mcp.changed"


class McpInUseError(KeystoneError):
    code = "mcp.in_use"

    def __init__(self, name: str, agents: list[str]) -> None:
        super().__init__(f"{', '.join(agents)} would lose the tools of '{name}'",
                         fix="take `mcp:` out of these agents first")
        self.agents = agents


class ServerDraft(Strict):
    """What may be said of a server over HTTP. The rest of `mcp:`, `command` and `trusted` above all, only the
    project's files can say."""

    url: str = Field(max_length=2_000)
    transport: Literal["streamable_http", "sse"] = "streamable_http"
    headers: dict[str, str | None] | None = Field(default=None, max_length=20)
    """All of them, sent with every request; null in the place of a value: the one that is kept. Left out: those that
    are kept stay."""
    reads: list[str] = Field(default_factory=list, max_length=200)
    timeout: float = Field(default=30.0, gt=0, le=300)

    @field_validator("url")
    @classmethod
    def _an_address(cls, url: str) -> str:
        try:
            parts = httpx.URL(url)
        except httpx.InvalidURL as exc:
            raise ValueError("this is no address") from exc
        if parts.scheme not in ("http", "https") or not parts.host:
            raise ValueError("an address begins with http:// or https://")
        if parts.userinfo or parts.query or parts.fragment:
            raise ValueError("leave out what stands before an @ and after a ? or #, which others would read: a key "
                             "goes in a header")
        return url

    @field_validator("headers")
    @classmethod
    def _can_be_sent(cls, headers: dict[str, str | None] | None) -> dict[str, str | None] | None:
        names = [name.lower() for name in headers or ()]
        if len(set(names)) < len(names):
            raise ValueError("a header is named twice")
        for name, value in (headers or {}).items():
            if not HEADER.fullmatch(name) or name.lower() in OURS or name.lower().startswith("mcp-"):
                raise ValueError("one of the headers can't be set")
            if value is not None and (len(value) > 8_000 or not (value.isascii() and value.isprintable())):
                raise ValueError(f"the value of {name} can't be sent in a header")
        return headers


class RunningServers:
    def __init__(self, keystone: Keystone, *, store: McpServerStore | None = None) -> None:
        self.keystone = keystone
        beside = keystone.services.get("connectors")
        config = beside.config if beside is not None else settings_of(
            ConnectorsConfig, "connectors", keystone.project)[0]
        self.has_key = bool(config.keys)
        self.sealer = Sealer(config.keys)
        self.store: StoreInUse[McpServerStore] = StoreInUse(keystone, store, McpServersHere, LastingMcpServers)
        self.known: dict[str, McpServer] = {}
        self.problems: dict[str, str] = {}
        """Why one of them can't work as it should."""
        self._seen = 0
        self._lock = asyncio.Lock()
        keystone.services[SERVICE] = self
        keystone.follows.append(self.follow)

    # what every server of the app knows

    async def follow(self) -> bool:
        """Take over what was changed, here or on another server. True when something was."""
        async with self._lock:
            store = await self.store()
            revision = await store.revision()
            if revision == self._seen:
                return False
            self.known, self.problems = {s.name: s for s in await store.all()}, {}
            self.keystone.mcp.take_over({name: running for name, one in self.known.items()
                                         if (running := self._running(one)) is not None})
            self._seen = revision
            return True

    def _running(self, server: McpServer) -> Running | None:
        if server.name in self.of_files():
            self._ails(server.name, "a server of the project's files has this name, and is used in its place")
            return None
        try:
            headers = self._headers(server)
        except KeystoneError:
            self._ails(server.name, "none of the keys under connectors.keys opens its headers, so it is asked without "
                                    "them: put the key back, or give the headers again")
            headers = {}
        return Running(McpServerConfig(**server.settings, headers=headers),
                       {name: Definition.model_validate(said) for name, said in server.accepted.items()})

    def _ails(self, name: str, why: str) -> None:
        self.problems[name] = why
        log.warning("the MCP server '%s': %s", name, why)

    def of_files(self) -> set[str]:
        client = self.keystone.mcp
        return set(client.servers) - set(client.running)

    def _headers(self, server: McpServer) -> dict[str, str]:
        if server.sealed is None:
            return {}
        opened: dict[str, str] = json.loads(self.sealer.open(server.sealed, _purpose(server)))
        return opened

    def used_by(self, name: str) -> list[str]:
        """The agents whose tools come from it, those whose edit is set aside too."""
        book = self.keystone.registry
        aside = {n: v.spec for n, v in book.edits.items() if n in book.aside and v.spec is not None}
        return sorted({n for agents in (self.keystone.agents, aside) for n, spec in agents.items()
                       if spec.mcp is not None and spec.mcp.server == name})

    # changing them

    def get(self, name: str) -> McpServer:
        if name not in self.known:
            if name in self.of_files():
                raise McpServerError(f"'{name}' is in the project's files, and is changed there")
            raise NotFoundError(f"no MCP server named '{name}'")
        return self.known[name]

    async def save(self, name: str, draft: ServerDraft, *, by: str | None, based_on: int) -> McpServer:
        """Add one, or change it. Nobody asks it anything yet. `based_on`: the revision its editor saw; 0: none."""
        await self.keystone.refresh()
        if not NAME.fullmatch(name):
            raise McpServerError("a name has small letters, digits, - and _, up to 63, and begins with a letter")
        if name in self.of_files():
            raise McpServerError(f"'{name}' is in the project's files, and is changed there")
        before = self.known.get(name)
        moved = before is None or before.settings["url"] != draft.url
        if moved:
            await self._allowed(draft.url)
        headers = self._merged(before, draft)
        made = McpServer(name=name, revision=based_on, changed_by=by, headers=sorted(headers),
                         settings=draft.model_dump(exclude={"headers"}),
                         accepted=before.accepted if before is not None and not moved else {})
        return await self._put(self._sealed(made, headers))

    @staticmethod
    async def _allowed(url: str) -> None:
        try:
            await asyncio.to_thread(checked_address, url)
        except PermissionDeniedError as exc:
            raise McpAddressError(f"this address is not asked: {exc.message}") from exc

    def _merged(self, before: McpServer | None, draft: ServerDraft) -> dict[str, str]:
        """The headers it has from now on. One that is kept never goes to another host: whoever may write an address
        could have it sent to themselves."""
        asked = draft.headers
        if asked is None:
            asked = dict.fromkeys(before.headers) if before is not None else {}
        kept = [name for name, value in asked.items() if value is None]
        if not kept:
            return {name: value for name, value in asked.items() if value is not None}
        if before is None or not set(kept) <= set(before.headers):
            raise McpServerError("a header without a value stands for one that is kept, and there is none of that name")
        if origin(before.settings["url"]) != origin(draft.url):
            raise McpServerError("the server is on another host now: give the values of its headers again",
                                 fix="those that are kept go only where they were meant to go")
        try:
            known = self._headers(before)
        except ConnectorError as exc:
            raise McpServerError(self.problems.get(before.name) or exc.message) from exc
        return {name: known[name] if value is None else value for name, value in asked.items()}

    def _sealed(self, server: McpServer, headers: Mapping[str, str]) -> McpServer:
        if not headers:
            return server.model_copy(update={"sealed": None})
        if self.keystone.storage is not None and not self.has_key:
            raise McpServerError("secrets are not kept in plain text, and there is no key to seal these headers with",
                                 fix="make a key with `openssl rand -base64 32` and name it: connectors: "
                                     "{keys: [env:CONNECTORS_KEY]}")
        try:
            return server.model_copy(update={"sealed": self.sealer.seal(json.dumps(dict(headers)), _purpose(server))})
        except ConfigError as exc:  # what seals them is not installed
            raise McpServerError(exc.message, fix=exc.fix) from exc

    async def _put(self, server: McpServer) -> McpServer:
        kept = await (await self.store()).put(server)
        if kept is None:
            raise _changed(server.name)
        await self.keystone.refresh()
        return kept

    async def remove(self, name: str, *, based_on: int | None = None) -> None:
        """Take it away. Refused while an agent has it; one that is given it on another server at this very moment is
        set aside there, and everything else goes on."""
        await self.keystone.refresh()
        server = self.get(name)
        if agents := self.used_by(name):
            raise McpInUseError(name, agents)
        if not await (await self.store()).remove(name, server.revision if based_on is None else based_on):
            raise _changed(name)
        await self.keystone.refresh()

    # its tools

    async def look(self, name: str) -> tuple[list[BaseTool], str | None]:
        """What it offers now, or why it says nothing."""
        self.get(name)
        try:
            return await self.keystone.mcp.offered(McpBinding(server=name)), None
        except AwayError as exc:
            refused = next((e for e in root_errors(exc.__cause__ or exc) if isinstance(e, PermissionDeniedError)), None)
            return [], refused.message if refused is not None else exc.message

    def states(self, name: str, tools: list[BaseTool]) -> dict[str, State]:
        return self.keystone.mcp.accepted.states(name, tools)

    async def accept(self, name: str, seen: Mapping[str, str], *, by: str | None) -> list[BaseTool]:
        """Agents get these tools from now on, and no others. `seen`: the fingerprint of each as it was looked at: one
        that says something else by now is not accepted."""
        await self.keystone.refresh()
        server = self.get(name)
        tools, problem = await self.look(name)
        if problem is not None:
            raise McpServerError(problem)
        now = {t.name: definition(t) for t in tools}
        if other := sorted(n for n, print_ in seen.items() if n not in now or now[n].fingerprint != print_):
            raise McpChangedError(f"{', '.join(other)}: not what was looked at any more", fix="look at the tools again")
        accepted = {n: now[n].model_dump() for n in sorted(seen)}
        if len(json.dumps(accepted)) > LONGEST:
            raise McpServerError(f"what these tools say of themselves is longer than {LONGEST:,} characters")
        await self._put(server.model_copy(update={"accepted": accepted, "changed_by": by, "changed_at": utcnow()}))
        return tools

    async def rotate(self) -> int:
        """Seal the headers anew with the first key; how many no key opens."""
        await self.keystone.refresh()
        left = 0
        for server in list(self.known.values()):
            if server.sealed is None:
                continue
            try:
                await self._put(self._sealed(server, self._headers(server)))
            except ConnectorError:
                left += 1
                log.warning("the headers of the MCP server '%s' can't be sealed anew: no key opens them", server.name)
        return left


def _purpose(server: McpServer) -> str:
    """What is sealed for one host opens for no other, even if somebody changes the address in the database."""
    return f"mcp server {server.name} {origin(server.settings['url'])}"


def _changed(name: str) -> McpChangedError:
    return McpChangedError(f"the MCP server '{name}' was changed meanwhile", fix="read it again, then change it")


def follow_servers(keystone: Keystone) -> None:
    """For a program beside the server, which otherwise finds agents whose servers it doesn't know."""
    config = keystone.project.sections.get("server") if keystone.project is not None else None
    if getattr(config, "mcp_editors", None):
        keystone.service(SERVICE, RunningServers)
