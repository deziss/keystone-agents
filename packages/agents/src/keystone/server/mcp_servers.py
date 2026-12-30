"""MCP servers added while the app runs, for the roles in `server.mcp_editors`: `GET /mcp/servers`,
`GET/PUT/DELETE /mcp/servers/{name}`, `POST /mcp/servers/{name}/test` (what it offers now, and what of that somebody
accepted) and `POST /mcp/servers/{name}/accept`. The value of a header is never told, only its name."""

from __future__ import annotations

from typing import TYPE_CHECKING, Annotated, Any

from fastapi import Depends, FastAPI, Request, Response
from fastapi.exception_handlers import http_exception_handler
from langchain_core.tools import BaseTool
from pydantic import BaseModel, Field

from keystone.connectors.servers import (
    SERVICE,
    McpChangedError,
    McpInUseError,
    McpServerError,
    RunningServers,
    ServerDraft,
)
from keystone.core.errors import NotFoundError
from keystone.core.principal import Principal
from keystone.core.specstore import FILES
from keystone.core.tooling import meta_of
from keystone.mcp.accepted import definition
from keystone.mcp.config import McpServerConfig
from keystone.server.capabilities import MCP_EDITING, requires
from keystone.server.config import ServerConfig
from keystone.server.errors import refusal, refuse_with

if TYPE_CHECKING:
    from keystone.agents import Keystone

Editor = Annotated[Principal, Depends(requires(MCP_EDITING))]


class Edit(ServerDraft):
    based_on: int = FILES
    """The `version` of the server as its editor read it; 0 for a new one."""


class Accept(BaseModel):
    tools: dict[str, str] = Field(max_length=1_000)
    """Each tool by name, with the `fingerprint` it had when somebody looked at it."""


def _of_files(config: McpServerConfig) -> dict[str, Any]:
    """One of the project's own. Where it is stays untold: such an address may hold a secret."""
    return {"source": "files", "url": None, "transport": "program" if config.command else config.transport,
            "trusted": config.trusted, "reads": config.reads, "timeout": config.timeout, "headers": [],
            "version": FILES, "accepted": None, "changed_at": None, "changed_by": None, "problem": None}


def _shown(servers: RunningServers, name: str) -> dict[str, Any]:
    client = servers.keystone.mcp
    if name in servers.known:
        kept = servers.known[name]
        said: dict[str, Any] = {
            "source": "running", **kept.settings, "trusted": False, "headers": kept.headers, "version": kept.revision,
            "accepted": sorted(kept.accepted), "changed_at": kept.changed_at, "changed_by": kept.changed_by,
            "problem": servers.problems.get(name)}
    elif name in client.servers:
        said = _of_files(client.servers[name])
    else:
        raise NotFoundError(f"no MCP server named '{name}'")
    return {"name": name, **said, "used_by": servers.used_by(name)}


def _tools(servers: RunningServers, name: str, tools: list[BaseTool]) -> list[dict[str, Any]]:
    """Each tool as the server describes it now, how it stands to what was accepted, and that, where it is another."""
    now, states = {t.name: t for t in tools}, servers.states(name, tools)
    accepted = servers.keystone.mcp.accepted.read().get(name, {})
    made = {t.name: t for t in servers.keystone.mcp.as_agents_have_them(name, tools)}
    found = []
    for tool, state in sorted(states.items()):
        said = definition(now[tool]) if tool in now else accepted[tool]
        found.append({"name": tool, "state": state, **said.model_dump(), "fingerprint": said.fingerprint,
                      "reads": tool in made and meta_of(made[tool]).risk != "write",
                      "accepted": accepted[tool].model_dump() if state == "changed" else None})
    return found


def mcp_server_routes(app: FastAPI, keystone: Keystone, config: ServerConfig) -> None:
    """Nothing without `server.mcp_editors`: then no question looks for such servers either."""
    if not config.mcp_editors:
        return
    servers = keystone.service(SERVICE, RunningServers)
    refuse_with(app, 422, McpServerError)
    refuse_with(app, 409, McpChangedError)
    app.add_exception_handler(McpInUseError, _in_use)

    @app.get("/mcp/servers")
    async def listed(_: Editor) -> dict[str, Any]:
        """The project's own too. `lasting`: whether what is added outlives the server's process."""
        names = sorted({*keystone.mcp.servers, *servers.known})
        return {"servers": [_shown(servers, name) for name in names], "lasting": keystone.storage is not None}

    @app.get("/mcp/servers/{name}")
    async def one(name: str, _: Editor) -> dict[str, Any]:
        return _shown(servers, name)

    @app.put("/mcp/servers/{name}")
    async def save(name: str, body: Edit, person: Editor) -> dict[str, Any]:
        """Add it, or change it. No agent gets a tool of it before somebody has accepted that tool."""
        await servers.save(name, ServerDraft(**body.model_dump(exclude={"based_on"})), by=person.user_id,
                           based_on=body.based_on)
        return _shown(servers, name)

    @app.delete("/mcp/servers/{name}", status_code=204)
    async def delete(name: str, _: Editor, based_on: int | None = None) -> None:
        await servers.remove(name, based_on=based_on)

    @app.post("/mcp/servers/{name}/test")
    async def test(name: str, _: Editor) -> dict[str, Any]:
        """Ask it for its tools now. Nothing is changed."""
        tools, problem = await servers.look(name)
        return {"ok": problem is None, "problem": problem,
                "tools": _tools(servers, name, tools) if problem is None else []}

    @app.post("/mcp/servers/{name}/accept")
    async def accept(name: str, body: Accept, person: Editor) -> dict[str, Any]:
        """Agents get these tools from now on, and no others of it."""
        tools = await servers.accept(name, body.tools, by=person.user_id)
        return {"ok": True, "problem": None, "tools": _tools(servers, name, tools)}


async def _in_use(request: Request, exc: Exception) -> Response:
    assert isinstance(exc, McpInUseError)
    return await http_exception_handler(request, refusal(exc, 409, agents=exc.agents))
