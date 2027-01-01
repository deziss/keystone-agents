"""Evals of a version of an agent on a server that is in use: a draft, an earlier version, the one of now."""

from pathlib import Path
from typing import Any

import pytest
from langchain_core.tools import tool as plain

from keystone.agents import Keystone
from keystone.channels import Channels
from keystone.core.errors import Problem
from keystone.core.events import subscribe
from keystone.core.principal import Principal
from keystone.core.specs import AgentSpec, Worker
from keystone.core.specstore import SpecRefusedError
from keystone.core.tooling import with_meta
from keystone.evals import Drafted, Evaluation, Suite, run_sides, run_suite
from keystone.folder import Folder
from keystone.models.scripted import ScriptedChatModel, call
from keystone.own_agents import OwnAgents
from keystone.standing import Standing
from keystone.standing.trying import draft_tried

ED = Principal(user_id="ed", roles=frozenset({"keeper"}))
SENT: list[str] = []
READ: list[str] = []


@plain
def send_mail(to: str) -> str:
    """Send a mail."""
    SENT.append(to)
    return "sent"


@plain
def order(book: str) -> str:
    """Order a book."""
    SENT.append(book)
    return "ordered"


@plain
def loans() -> dict[str, int]:
    """How many books are lent."""
    READ.append("loans")
    return {"count": 12}


TOOLS = {"send_mail": with_meta(send_mail, kind="action", risk="write"), "loans": with_meta(loans, kind="view"),
         "order": with_meta(order, kind="action", risk="write", approval="required")}


def clerk(prompt: str = "You write reminders.", **more: Any) -> Worker:
    return Worker(name="clerk", description="Lends books", prompt=prompt, report="text",
                  tools=["loans", "send_mail", "order", "ask_user"], **more)


def project(*script: Any) -> tuple[Keystone, ScriptedChatModel]:
    SENT.clear()
    READ.clear()
    model = ScriptedChatModel(script=list(script))
    return Keystone([clerk(), Worker(name="other", description="d")], models={"main": model}, tools=TOOLS,
                    entry="clerk"), model


def suite(*cases: dict[str, Any], **more: Any) -> Suite:
    return Suite.model_validate({"runs": 1, "cases": [{"id": f"c{i}", **c} for i, c in enumerate(cases)], **more})


async def test_a_draft_is_tested_and_does_nothing() -> None:
    keystone, model = project(call("send_mail", to="ann"), call("order", book="Emma"), "Ann is reminded.")
    side = await Drafted.of(keystone, clerk("Be kind."), ED)
    found = await run_suite(suite({"ask": "Remind Ann", "expect": {
        "contains": "reminded", "approval": ["order"], "asks": False, "path": {"tools": ["send_mail", "order"]}}}),
        side)
    (run,) = found.runs
    assert (run.outcome, run.wrong) == ("passed", [])
    assert SENT == []
    assert [(s.name, s.args, s.noted) for s in run.chat.of("tool")] == [
        ("send_mail", {"to": "ann"}, True), ("order", {"book": "Emma"}, True)]
    assert "Be kind." in str(model.seen[0])
    assert "Be kind." not in str(keystone.agents["clerk"].prompt)


async def test_a_case_gives_what_a_tool_answers_and_the_app_in_use_keeps_the_real_one() -> None:
    keystone, model = project(call("loans"), "All read.", call("loans"), "All read.")
    side = await Drafted.of(keystone, clerk(), ED)
    found = await run_suite(suite({"ask": "How many?", "expect": {"contains": "read"},
                                   "results": {"loans": {"count": 99}}}), side)
    assert (found.runs[0].outcome, READ) == ("passed", [])
    assert found.runs[0].chat.of("tool")[0].given
    assert "99" in str(model.seen[1][-1])
    await keystone.ask("How many?", user="ann")
    assert READ == ["loans"]


async def test_asking_the_person_is_seen_and_never_waited_for() -> None:
    keystone, _ = project(call("ask_user", question="Which Ann?"), "I wrote to the first one.")
    side = await Drafted.of(keystone, clerk(), ED)
    found = await run_suite(suite({"ask": "Remind Ann", "expect": {"asks": True, "approval": []}}), side)
    assert (found.runs[0].outcome, found.runs[0].wrong) == ("passed", [])
    assert found.runs[0].chat.turns[0].asked_back == ["Which Ann?"]


async def test_two_versions_beside_each_other() -> None:
    keystone, _ = project("yes", "no")
    now = await Drafted.of(keystone, keystone.agents["clerk"], ED, "now")
    draft = await Drafted.of(keystone, clerk("Other words."), ED, "draft")
    assert now.hash != draft.hash
    assert (await Drafted.of(keystone, clerk(), ED)).hash == now.hash
    found = await run_sides(suite({"ask": "Well?", "expect": {"contains": "yes"}}),
                            {"now": Evaluation(now), "draft": Evaluation(draft)}, parallel=1)
    assert sorted(r.runs[0].outcome for r in found.values()) == ["failed", "passed"]


async def test_nothing_is_left_and_nobody_is_named(database: str) -> None:
    model = ScriptedChatModel(script=["Fine.", "Still fine."])
    keystone = Keystone([clerk()], models={"main": model}, tools=TOOLS, entry="clerk", storage={"url": database})
    side = await Drafted.of(keystone, clerk("Be kind."), ED)
    found = await run_suite(suite({"ask": ["One", "Two"], "expect": {"contains": "still"}}), side)
    assert found.runs[0].outcome == "passed"
    assert "One" in str(model.seen[1]), "the second question knows the first"
    assert keystone.storage is not None
    for table in ("keystone_held_run", "keystone_run", "keystone_chat", "keystone_agent_version", "checkpoints"):
        (left,) = await keystone.storage.rows(f"SELECT count(*) AS n FROM {table}")
        assert (table, left["n"]) == (table, 0)
    await keystone.close()


@pytest.mark.parametrize("more", [{"approve": ["order"]}, {"replies": ["Ann B."]}, {"remembers": True},
                                  {"files": ["a.txt"]}, {"agent": "other"}])
async def test_what_needs_a_project_of_its_own_is_skipped(more: dict[str, Any], tmp_path: Path) -> None:
    keystone, model = project("never")
    side = await Drafted.of(keystone, clerk(), ED)
    found = await run_suite(suite({"ask": "Well?", "expect": {"contains": "yes"}, **more}), side)
    assert found.runs[0].outcome == "skipped"
    assert model.seen == []


async def test_a_save_can_be_refused_and_going_back_can_not() -> None:
    keystone, _ = project()
    asked: list[AgentSpec] = []

    async def untested(spec: AgentSpec) -> list[Problem]:
        asked.append(spec)
        return [Problem(code="tests.not_passed", message="run the tests first")] if "New" in str(spec.prompt) else []

    keystone.before_save.append(untested)
    await keystone.update(clerk("Fine words."))
    with pytest.raises(SpecRefusedError) as refused:
        await keystone.update(clerk("New words."))
    assert [p.code for p in refused.value.problems] == ["tests.not_passed"]
    assert keystone.agents["clerk"].prompt == "Fine words."
    await keystone.roll_back("clerk", 0)
    assert [str(s.prompt) for s in asked] == ["Fine words.", "New words."]


def files_in(folder: Path) -> list[str]:
    return [str(p.relative_to(folder)) for p in folder.rglob("*") if p.is_file()]


@pytest.mark.parametrize("way", ["test", "try"])
async def test_no_file_and_no_message_is_left(tmp_path: Path, way: str) -> None:
    keystone = Keystone(
        [Worker(name="clerk", description="d", report="text", role="assistant", tools=[
            "save_data", "save_text", "change_text", "message_agent", "make_artifact"])],
        models={"main": ScriptedChatModel(script=[
            call("save_text", file="plan.md", text="A plan"),
            call("save_data", result="{p1.rows}", file="loans.csv"),
            call("change_text", file="plan.md", changes=[{"old": "", "new": "More"}]),
            call("message_agent", to="Rose reader", message="Look again.", wants_answer=False),
            call("make_artifact", kind="export", brief="Loans", rows=[{"branch": "North", "lent": 12}]),
            "All done."])},
        artifacts={"kinds": {"export": {}}}, root=tmp_path, entry=["clerk"])
    Channels(keystone, {})
    Standing(keystone, {})
    Folder(keystone, {})
    OwnAgents(keystone, {"entry": "clerk"})
    made: list[str] = []
    stop = subscribe(lambda event: made.append(event.type))
    try:
        if way == "try":
            tried = await draft_tried(keystone, ED, keystone.agents["clerk"], "Save it: North 12")
            noted, text = [w.tool for w in tried.would], tried.text
        else:
            side = await Drafted.of(keystone, keystone.agents["clerk"], ED)
            found = await run_suite(suite({"ask": "Save it: North 12", "expect": {"contains": "done"}}), side)
            noted, text = [s.name for s in found.runs[0].chat.of("tool") if s.noted], found.runs[0].chat.turns[0].text
    finally:
        stop()
    assert noted == ["save_text", "save_data", "change_text", "message_agent"]
    assert text == "All done."
    assert "artifact.made" in made, "what it makes in the chat goes with the chat"
    assert files_in(tmp_path) == []


async def test_words_in_a_table_of_the_answer_are_said() -> None:
    keystone, _ = project("The states:\n\n| State | Seen |\n|---|---|\n| **Empty** | a hint |")
    side = await Drafted.of(keystone, clerk(), ED)
    found = await run_suite(suite({"ask": "Which states?", "expect": {"contains": ["empty"]}}), side)
    assert found.runs[0].outcome == "passed"
