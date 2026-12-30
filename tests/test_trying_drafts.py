"""An agent nobody saved answers one question: it reads, and does nothing that lasts."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import httpx
from langchain_core.tools import tool as plain

from keystone.agents import Keystone
from keystone.core.principal import Principal
from keystone.core.specs import Orchestrator, Worker
from keystone.core.tooling import with_meta
from keystone.models.scripted import ScriptedChatModel, call
from keystone.server import create_app
from keystone.server.config import ServerConfig
from keystone.standing.trying import TRYING
from keystone.testing.serving import running

EDITOR = {"X-Keystone-User": "ed", "X-Keystone-Roles": "keeper"}
SENT: list[str] = []


@plain
def send_mail(to: str) -> str:
    """Send a mail."""
    SENT.append(to)
    return "sent"


@plain
def loans() -> dict[str, int]:
    """How many books are lent."""
    return {"count": 12}


TOOLS = {"send_mail": with_meta(send_mail, kind="action", risk="write"), "loans": with_meta(loans, kind="view")}
CLERK = {"kind": "worker", "description": "Lends books", "prompt": "You write reminders.", "report": "text",
         "tools": ["loans", "send_mail"]}


def project(*script: Any, **options: Any) -> tuple[Keystone, ScriptedChatModel]:
    SENT.clear()
    model = ScriptedChatModel(script=list(script))
    desk = Orchestrator(name="desk", description="Answers people", members=["mailer"])
    mailer = Worker(name="mailer", description="Sends mail", report="text", tools=["send_mail"])
    return Keystone([desk, mailer], models={"main": model}, tools=TOOLS, entry="desk", **options), model


@asynccontextmanager
async def served(keystone: Keystone, **config: Any) -> AsyncIterator[httpx.AsyncClient]:
    app = create_app(keystone, ServerConfig(agent_editors=["keeper"], title_model="off", **config))
    async with running(app) as url, httpx.AsyncClient(base_url=url, headers=EDITOR, timeout=30) as http:
        yield http


def trial(spec: dict[str, Any] = CLERK, question: str = "Remind Ann", name: str = "clerk", **more: Any
          ) -> dict[str, Any]:
    return {"name": name, "spec": spec, "question": question, **more}


async def test_it_reads_and_what_it_would_send_is_listed() -> None:
    keystone, model = project(call("loans"), call("send_mail", to="ann"), "Ann is reminded.")
    async with served(keystone) as http:
        found = (await http.post("/agents/specs/try", json=trial())).raise_for_status().json()
        assert (found["text"], found["error"]) == ("Ann is reminded.", None)
        assert [(w["tool"], w["args"]) for w in found["would"]] == [("send_mail", {"to": "ann"})]
        assert "send_mail" in found["report"]
        assert (await http.get("/threads?all=true")).json()["chats"] == []
        assert [a["name"] for a in (await http.get("/agents/specs")).json()["agents"]] == ["desk", "mailer"]
    assert SENT == []
    assert "You write reminders." in str(model.seen[0])
    assert "12" in str(model.seen[1][-1]), "what it reads is real"


async def test_a_changed_agent_is_tried_beside_the_one_in_use() -> None:
    keystone, model = project("Good day.")
    async with served(keystone) as http:
        spec = (await http.get("/agents/specs/mailer")).json()["spec"] | {"prompt": "Greet them."}
        found = (await http.post("/agents/specs/try", json=trial(spec, name="mailer"))).raise_for_status().json()
        assert found["text"] == "Good day."
        assert "Greet them." not in str((await http.get("/agents/specs/mailer")).json()["spec"])
    assert "Greet them." in str(model.seen[0])


async def test_its_members_send_nothing_either() -> None:
    lead = {"kind": "orchestrator", "description": "Leads", "members": ["mailer"], "answer": {"schema": "text"}}
    keystone, _ = project(call("delegate", member="mailer", need="Write to Bob"), call("send_mail", to="bob"),
                          "Sent to Bob.", "Bob has his mail.")
    async with served(keystone) as http:
        found = (await http.post("/agents/specs/try", json=trial(lead, name="lead"))).raise_for_status().json()
    assert SENT == []
    assert [w["args"] for w in found["would"]] == [{"to": "bob"}], found


async def test_what_can_not_be_saved_can_not_be_tried() -> None:
    keystone, model = project("never")
    async with served(keystone) as http:
        for spec in (CLERK | {"tools": ["nobody_has_this"]}, CLERK | {"middleware": ["os:system"]}):
            refused = await http.post("/agents/specs/try", json=trial(spec))
            assert (refused.status_code, refused.json()["detail"]["code"]) == (422, "agent.invalid")
            assert refused.json()["detail"]["problems"]
        assert (await http.post("/agents/specs/try", json=trial(question=" "))).json()["detail"][
            "code"] == "question.empty"
        assert (await http.post("/agents/specs/try", json=trial(depth="deepest"))).status_code == 422
        nobody = await http.post("/agents/specs/try", json=trial(), headers={"X-Keystone-Roles": "reader"})
        assert (nobody.status_code, nobody.json()["detail"]["code"]) == (403, "feature.off")
    assert model.seen == []


async def test_one_thing_is_tried_at_a_time() -> None:
    keystone, _ = project("never")
    keystone.services[TRYING] = {Principal(user_id="ed").hashed_id()}
    async with served(keystone) as http:
        assert (await http.post("/agents/specs/try", json=trial())).status_code == 409


async def test_a_team_with_somebody_who_can_not_be_held_back_is_refused() -> None:
    from langgraph.graph import START, MessagesState, StateGraph

    from keystone.core.specs import GraphSpec

    graph = StateGraph(MessagesState).add_node("say", lambda _: {}).add_edge(START, "say").compile()
    keystone = Keystone([Worker(name="desk", description="d"), GraphSpec(name="own", description="Ours", graph=graph)],
                        models={"main": ScriptedChatModel(script=["never"])}, tools=TOOLS, entry="desk")
    lead = {"kind": "orchestrator", "description": "Leads", "members": ["own"]}
    async with served(keystone) as http:
        refused = await http.post("/agents/specs/try", json=trial(lead, name="lead"))
        assert (refused.status_code, refused.json()["detail"]["code"]) == (422, "agent.cant_be_tried")
        assert "own" in refused.json()["detail"]["reason"]


async def test_with_a_database_nothing_of_it_is_left(database: str) -> None:
    keystone, _ = project(call("send_mail", to="ann"), "Done.", storage={"url": database})
    async with served(keystone) as http:
        assert (await http.post("/agents/specs/try", json=trial())).raise_for_status().json()["text"] == "Done."
        assert keystone.storage is not None
        for table in ("keystone_held_run", "keystone_run", "keystone_chat", "keystone_agent_version", "checkpoints"):
            (left,) = await keystone.storage.rows(f"SELECT count(*) AS n FROM {table}")
            assert (table, left["n"]) == (table, 0)
