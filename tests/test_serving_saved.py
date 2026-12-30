"""Agents made over HTTP that are served without a restart, where the project says so."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import httpx
import pytest

from keystone.agents import Keystone
from keystone.core.specs import Worker
from keystone.models.scripted import ScriptedChatModel
from keystone.server import create_app
from keystone.server.config import ServerConfig, saved_agents
from keystone.storage import RunRecords
from keystone.testing.serving import running

ANA = {"X-Keystone-User": "ana"}
EDITOR = {"X-Keystone-User": "ed", "X-Keystone-Roles": "keeper"}
GARDENER = {"kind": "worker", "description": "Knows plants", "prompt": "You know plants.", "report": "text"}


def project(*script: str, **options: Any) -> Keystone:
    return Keystone([Worker(name="desk", description="Answers people", report="text")],
                    models={"main": ScriptedChatModel(script=list(script))}, **options)


@asynccontextmanager
async def served(keystone: Keystone, **config: Any) -> AsyncIterator[httpx.AsyncClient]:
    app = create_app(keystone, ServerConfig(agent_editors=["keeper"], title_model="off", **config))
    async with running(app) as url, httpx.AsyncClient(base_url=url, headers=ANA, timeout=30) as http:
        yield http


async def save(http: httpx.AsyncClient, name: str = "gardener") -> None:
    (await http.put(f"/agents/specs/{name}", json={"spec": GARDENER}, headers=EDITOR)).raise_for_status()


async def ask(http: httpx.AsyncClient, agent: str = "gardener", chat: str = "t", run: str = "r1") -> httpx.Response:
    return await http.post(f"/agents/{agent}", json={
        "threadId": chat, "runId": run, "state": {}, "tools": [], "context": [], "forwardedProps": {},
        "messages": [{"id": f"q-{run}", "role": "user", "content": "When do roses bloom?"}]})


async def names(http: httpx.AsyncClient) -> list[str]:
    return [a["name"] for a in (await http.get("/agents")).json()]


def code(response: httpx.Response) -> tuple[int, str]:
    return response.status_code, response.json()["detail"]["code"]


async def test_a_saved_agent_answers_at_once_until_it_is_deleted() -> None:
    async with served(project("Roses bloom in June."), serve_saved=True) as http:
        assert code(await ask(http)) == (404, "agent.not_found")
        await save(http)
        assert await names(http) == ["desk", "gardener"]
        assert (await http.get("/health")).json()["agents"] == ["desk", "gardener"]
        assert (await http.get("/ready")).status_code == 200
        assert "Roses bloom in June." in (await ask(http)).text
        assert (await http.delete("/agents/specs/gardener", headers=EDITOR)).status_code == 204
        assert await names(http) == (await http.get("/health")).json()["agents"] == ["desk"]
        assert code(await ask(http, run="r2")) == (404, "agent.not_found")
        said = (await http.get("/threads/t/messages")).raise_for_status().json()["messages"]
        assert [m["content"] for m in said] == ["When do roses bloom?", "Roses bloom in June."]
        assert [c["agent"] for c in (await http.get("/threads")).json()["chats"]] == ["gardener"]


async def test_a_question_can_wait_for_a_saved_agent_and_for_no_deleted_one() -> None:
    async with served(project("In June."), serve_saved=True) as http:
        await save(http)
        asked = {"text": "When?", "agent": "gardener"}
        assert (await http.post("/threads/t/queue", json=asked)).json()["started"] is True
        await http.delete("/agents/specs/gardener", headers=EDITOR)
        assert code(await http.post("/threads/t2/queue", json=asked)) == (404, "agent.not_found")


async def test_without_the_setting_nothing_more_is_served() -> None:
    async with served(project("In June.")) as http:
        await save(http)
        assert await names(http) == (await http.get("/health")).json()["agents"] == ["desk"]
        assert code(await ask(http)) == (404, "agent.not_found")
        assert (await http.get("/capabilities")).status_code == 200
        assert "In June." in (await ask(http, "desk")).text, "whom a question is for stays the same"


async def test_another_server_serves_it_too_and_ends_what_a_deleted_one_left(database: str) -> None:
    one, two = (project("In June.", storage={"url": database}) for _ in range(2))
    async with served(one, serve_saved=True) as here, served(two, serve_saved=True) as there:
        await save(here)
        assert "In June." in (await ask(there)).text
        await here.delete("/agents/specs/gardener", headers=EDITOR)
        assert await names(there) == ["desk"]
        assert code(await ask(there, run="r2")) == (404, "agent.not_found")
        assert saved_agents(two) == ["gardener"], "its runs are still taken over, to be ended"
        records = RunRecords(two.storage, lost_after=0)  # type: ignore[arg-type]
        await two.storage.do("UPDATE keystone_run SET outcome = NULL")  # type: ignore[union-attr]
        assert [r.agent for r in await records.adopt(saved_agents(two))] == ["gardener"]


def test_an_agent_that_is_not_there_is_still_told_at_the_start() -> None:
    with pytest.raises(Exception, match="unknown agents: nobody"):
        create_app(project(), ServerConfig(agents=["nobody"], serve_saved=True))
