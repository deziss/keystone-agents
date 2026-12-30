"""Evals of one version of an agent on a server that is in use: a draft nobody saved, an earlier version, or the one of
now. What it reads is real unless the case gives it, and what would change or send something is noted and not done, as
in a try run (`keystone.standing.trying`). The app's other agents, chats and people don't notice."""

from __future__ import annotations

import asyncio
import time
import uuid
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING, Any

from keystone.agents.editions import DRAFTED
from keystone.agents.unattended import DRAFT, TRIED, CantTryError, Unattended, free_members
from keystone.core.check import team
from keystone.core.principal import Principal, thread_key
from keystone.core.results import utcnow
from keystone.core.specdoc import spec_hash
from keystone.core.specs import AgentSpec
from keystone.evals.cases import Case
from keystone.evals.conversation import Approval, Step, Turn
from keystone.evals.given import GIVEN, GivenPages, GivenResults
from keystone.evals.recording import recording
from keystone.evals.targets import Chat, cited, models_of, nobody

if TYPE_CHECKING:
    from keystone.agents import Keystone
    from keystone.agents.build import Builder

ASK_USER = "ask_user"
NOT_HERE = ("user", "replies", "approve", "files", "remembers", "attack")


class Drafted:
    """One version of an agent, with the team it would have. Make it with `of`."""

    def __init__(self, keystone: Keystone, name: str, builder: Builder, person: Principal, label: str = "") -> None:
        self.keystone, self.name, self.builder, self.person = keystone, name, builder, person
        self.label, self.display = label, keystone.display
        self._servers = {keystone.mcp.key(s.mcp) for s in team(name, builder.agents) if s.mcp is not None}

    @classmethod
    async def of(cls, keystone: Keystone, spec: AgentSpec, person: Principal, label: str = "") -> Drafted:
        """`person`: whose roles, scopes and workspace the questions are asked with. Nothing is read or kept under
        their name."""
        builder = keystone.drafted(spec)
        if free := free_members(spec.name, builder.agents):
            raise CantTryError(f"{', '.join(free)} would really act: what an agent elsewhere or a graph of your own "
                               "does can't be held back", fix="leave them out while you test it")
        builder = replace(builder, middleware=[*builder.middleware, GivenResults()]).edition(builder.agents)
        await keystone.list_tools(builder)
        return cls(keystone, spec.name, builder, person, label)

    @property
    def hash(self) -> str:
        """The same for the same version of the agent, wherever it came from."""
        return spec_hash(self.builder.agents[self.name])

    def about(self) -> dict[str, Any]:
        return {"kind": "draft", "name": self.label, "models": models_of(self.keystone),
                "agents": {s.name: spec_hash(s) for s in team(self.name, self.builder.agents)}}

    def cannot(self, case: Case) -> str | None:
        if case.agent not in (None, self.name):
            return f"these are tests of '{self.name}', not of '{case.agent}'"
        if needs := next((n for n in NOT_HERE if getattr(case, n)), None):
            return f"`{needs}` can't be used while the app runs: use `keystone eval`"
        return None

    @asynccontextmanager
    async def chat(self, case: Case, folder: Path) -> AsyncIterator[Chat]:
        person = self.person.model_copy(update={"user_id": nobody(), "name": None})
        thread = thread_key(person, uuid.uuid4().hex)
        try:
            yield _DraftedChat(self, case, person, thread)
        finally:
            await asyncio.shield(self.keystone.forget(thread))

    def away(self) -> None:
        """An agent whose app is away isn't what it is. Apps of other agents don't matter."""
        for key, missing in self.keystone.mcp.away.errors.items():
            if key in self._servers:
                raise missing


class _DraftedChat:
    def __init__(self, target: Drafted, case: Case, person: Principal, thread: str) -> None:
        self.target, self.case, self.person, self.thread = target, case, person, thread
        self.run = Unattended(since=utcnow(), why=DRAFT, tries=True, there=True, asks=True, drafts=True,
                              today=case.today)

    async def ask(self, question: str) -> Turn:
        ks, case = self.target.keystone, self.case
        ctx = self.run.apply(ks.context(self.person, thread_id=self.thread, incognito=True))
        ctx.services |= {DRAFTED: self.target.builder, GIVEN: case.results}
        if case.pages:
            ctx.services["page_reader"] = GivenPages(case.pages, ks.page_reader.config)
        started = time.monotonic()
        with recording() as seen:
            reply = await ks.ask(question, agent=self.target.name, context=ctx)
        self.target.away()
        noted = ctx.services[TRIED].calls
        asks = [one for one in noted if one["asks"]]
        return Turn(asked=question, text=reply.text, data=reply.data, flags=reply.flags, figures=cited(reply, ctx),
                    asked_back=[str(one["args"].get("question") or one["args"]) for one in asks
                                if one["tool"] == ASK_USER],
                    approvals=[Approval(tool=one["tool"], args=one["args"]) for one in asks if one["tool"] != ASK_USER],
                    steps=_with_noted(list(seen.steps.values()), noted), offered=sorted(seen.offered),
                    seconds=time.monotonic() - started)

    async def answer(self, answers: Mapping[str, Any]) -> Turn:
        raise NotImplementedError("a try run waits for nothing")


def _with_noted(steps: list[Step], noted: list[dict[str, Any]]) -> list[Step]:
    """The steps, with those marked that were noted instead of done: for the agent they went well."""
    left = [one["tool"] for one in noted]
    for i, step in enumerate(steps):
        if step.kind == "tool" and not step.ran and step.name in left:
            left.remove(step.name)
            steps[i] = step.model_copy(update={"ran": True, "noted": True})
    return steps
