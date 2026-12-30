"""What ran, listed for who looks after the app: which runs, how one came about, and what they came to."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, date, datetime
from typing import Any

import httpx
import pytest

from keystone.agents import Keystone
from keystone.core.answers import AnswerRecord
from keystone.core.principal import Principal, thread_key
from keystone.core.specs import Worker
from keystone.models.scripted import ScriptedChatModel
from keystone.observability import Observability, ObservabilityConfig
from keystone.server import create_app
from keystone.server.config import ServerConfig
from keystone.storage import AnswersHere, AnswerStore, DayTotal, LastingAnswers, Storage, StorageConfig, Which
from keystone.testing.serving import running

ANA = Principal(user_id="ana")
READER = {"X-Keystone-User": "eve", "X-Keystone-Roles": "editor"}


@pytest.fixture(params=["here", "postgres"])
async def store(request: pytest.FixtureRequest) -> AsyncIterator[AnswerStore]:
    if request.param == "here":
        yield AnswersHere()
        return
    storage = Storage(StorageConfig(url=request.getfixturevalue("database")))
    await storage.open()
    yield LastingAnswers(storage)
    await storage.close()


def at(day: int, hour: int = 12) -> datetime:
    return datetime(2026, 12, day, hour, tzinfo=UTC)


def ran(id: str, when: datetime, agent: str = "desk", **facts: Any) -> AnswerRecord:
    return AnswerRecord(run_id=id, owner="hash-of-ana", thread="ana/t", agent=agent, created_at=when,
                        support=f"c-{id}", **facts)


async def fill(store: AnswerStore) -> None:
    for one in (
            ran("a", at(1), tokens={"input": 10, "output": 2}, cost=0.5, seconds=2,
                steps=[{"kind": "tool", "name": "look", "agent": "desk", "outcome": "ok", "ms": 3}]),
            ran("b", at(1, 23), tokens={"input": 5, "cached": 1}, outcome="failed", error="model.failed", seconds=1),
            ran("c", at(2), agent="planner", outcome="cancelled"),
            ran("d", at(2), tokens={"input": 1}, cost=0.25, question="Which?", text="These."),
            ran("e", at(3), workspace="elsewhere", cost=9)):
        await store.keep(one)


async def test_runs_are_found_by_agent_outcome_and_time(store: AnswerStore) -> None:
    await fill(store)

    async def ids(limit: int = 50, after: Any = None, **which: Any) -> str:
        return "".join(a.run_id for a in await store.runs(Which("default", **which), limit=limit, after=after))

    assert await ids() == "dcba"
    assert await ids(agent="desk") == "dba"
    assert await ids(agent="desk", outcome="failed") == "b"
    assert await ids(since=at(1, 23), until=at(2)) == "b"
    assert (await ids(limit=2), await ids(limit=2, after=(at(2), "c"))) == ("dc", "ba")
    assert (found := await store.run("default", "a")) is not None
    assert found.steps[0]["name"] == "look"
    assert await store.run("default", "e") is None, "another workspace's"


async def test_totals_are_for_each_agent_and_day(store: AnswerStore) -> None:
    await fill(store)
    assert await store.totals(Which("default")) == [
        DayTotal(day=date(2026, 12, 2), agent="desk", runs=1, tokens={"input": 1}, cost=0.25),
        DayTotal(day=date(2026, 12, 2), agent="planner", runs=1, cancelled=1, unpriced=1),
        DayTotal(day=date(2026, 12, 1), agent="desk", runs=2, failed=1, tokens={"input": 15, "output": 2, "cached": 1},
                 cost=0.5, unpriced=1, seconds=3)]
    assert [t.agent for t in await store.totals(Which("default", agent="planner"))] == ["planner"]
    assert await store.totals(Which("nowhere")) == []


@asynccontextmanager
async def served(keystone: Keystone, headers: dict[str, str] = READER) -> AsyncIterator[httpx.AsyncClient]:
    app = create_app(keystone, ServerConfig.model_validate({"title_model": "off"}))
    async with running(app) as url, httpx.AsyncClient(base_url=url, headers=headers, timeout=30) as http:
        yield http


def project(*script: str, **observed: Any) -> Keystone:
    keystone = Keystone([Worker(name="desk", description="d", report="text")],
                        models={"main": ScriptedChatModel(script=list(script))})
    Observability(keystone, ObservabilityConfig.model_validate(observed or {"feedback": {"readers": ["editor"]}}))
    return keystone


async def test_a_reader_sees_what_ran_and_not_who_asked() -> None:
    keystone = project("Roses are red.", "They are kept secret.", "Not for you.")
    first = await keystone.ask("Which roses?", user=ANA, thread_id=thread_key(ANA, "t"))
    await keystone.ask("My illness?", user=ANA, thread_id=thread_key(ANA, "p"), incognito=True)
    other = await keystone.ask("Theirs?", user=Principal(user_id="bo", workspace="elsewhere"))
    async with served(keystone) as http:
        said = await http.get("/runs")
        private, plain = said.json()["runs"]
        assert (plain["question"], plain["text"], plain["private"]) == ("Which roses?", "Roses are red.", False)
        assert (private["question"], private["text"], private["flags"], private["private"]) == ("", "", [], True)
        assert not {"owner", "thread", "thread_id", "names", "evidence", "steps"} & set(plain)
        assert "ana" not in said.text
        assert "illness" not in said.text

        one = (await http.get(f"/runs/{first.run_id}")).json()
        assert "model" in [s["kind"] for s in one.pop("steps")]
        assert one == plain
        assert (await http.get(f"/review/{plain['code']}")).json()["run_id"] == first.run_id
        for missing in (other.run_id, "nothing"):
            gone = await http.get(f"/runs/{missing}")
            assert (gone.status_code, gone.json()["detail"]["code"]) == (404, "not_found")

        [today] = (await http.get("/runs/totals")).json()["totals"]
        assert (today["agent"], today["runs"], today["failed"]) == ("desk", 2, 0)
        assert (await http.get("/runs/totals?agent=nobody")).json()["totals"] == []
        assert (await http.get("/runs/totals", params={"until": "2020-01-31T00:00:00Z"})).json() == {
            "since": "2020-01-01T00:00:00Z", "until": "2020-01-31T00:00:00Z", "totals": []}


async def test_runs_come_in_pages_and_a_wrong_filter_is_refused() -> None:
    keystone = project("Roses.", "Tulips.", "Lilies.")
    for question in "abc":
        await keystone.ask(question, user=ANA)
    async with served(keystone) as http:
        first = (await http.get("/runs?limit=2")).json()
        then = (await http.get("/runs", params={"limit": 2, "after": first["next"]})).json()
        assert [r["question"] for r in first["runs"] + then["runs"]] == ["c", "b", "a"]
        assert then["next"] is None
        assert (await http.get("/runs?outcome=failed")).json()["runs"] == []
        assert (await http.get("/runs", params={"since": "2100-01-01T00:00:00Z"})).json()["runs"] == []
        for wrong in ("outcome=odd", "since=yesterday", "since=2026-12-01T00:00:00", "after=nonsense"):
            assert (await http.get(f"/runs?{wrong}")).status_code == 422, wrong


@pytest.mark.parametrize(("observed", "headers"), [
    ({"feedback": {"readers": ["editor"]}}, {"X-Keystone-User": "ana"}),
    ({"feedback": {}}, READER),
    ({"logs": {}}, READER)])
async def test_nobody_else_reads_them(observed: dict[str, Any], headers: dict[str, str]) -> None:
    async with served(project(**observed), headers) as http:
        for path in ("/runs", "/runs/totals", "/runs/r1"):
            refused = await http.get(path)
            assert (refused.status_code, refused.json()["detail"]["code"]) == (403, "feature.off"), path
