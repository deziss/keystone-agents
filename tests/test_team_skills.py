"""Team skills: kept by name for the team, given to the agents that name them, and used from the next question on."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import httpx
import pytest
from langchain_core.messages import ToolMessage

from keystone.agents import Keystone
from keystone.agents.library import skill_folders, team_names
from keystone.core.errors import ConfigError
from keystone.core.principal import Principal
from keystone.core.specs import Orchestrator, Worker
from keystone.models.scripted import ScriptedChatModel, call
from keystone.server import create_app
from keystone.server.config import ServerConfig
from keystone.skills import Skills
from keystone.testing.serving import running

PERSON = Principal(user_id="ann")
EDITOR = {"X-Keystone-User": "root", "X-Keystone-Roles": "keeper"}
RUNBOOK = "Open the figures first. Leave out the visitors."
WORKER = Worker(name="desk", description="Answers people", report="text", skills=["runbook"])


def project(script: list[Any], *, agents: list[Worker] | None = None, **options: Any
            ) -> tuple[Keystone, ScriptedChatModel]:
    model = ScriptedChatModel(script=list(script))
    keystone = Keystone(agents or [WORKER], entry="desk", models={"main": model}, **options)
    Skills(keystone)
    return keystone, model


def tool_texts(model: ScriptedChatModel, name: str = "skill") -> list[str]:
    """What the tool `name` answered, over every model call of the run."""
    return [str(m.content) for seen in model.seen for m in seen if isinstance(m, ToolMessage) and m.name == name]


def told(model: ScriptedChatModel) -> str:
    return "\n".join(str(m.content) for seen in model.seen for m in seen)


async def test_the_agent_opens_the_team_skill_it_names_and_the_next_question_has_the_new_text() -> None:
    keystone, model = project([call("skill", name="runbook"), "Done.", call("skill", name="runbook"), "Done again."])
    skills: Skills = keystone.service("skills", Skills)
    made = await skills.team_add(PERSON, "runbook", "When a figure is asked for", RUNBOOK)

    assert (await keystone.ask("How many?", user=PERSON)).text == "Done."
    (first,) = tool_texts(model)
    assert RUNBOOK in first
    assert "the team's way" in first
    assert "not the person's own words" in first

    changed = await skills.team_change(PERSON, "runbook", revision=made.revision, text="Count the visitors first.")
    assert (await keystone.ask("Again?", user=PERSON)).text == "Done again."
    assert "Count the visitors first." in tool_texts(model)[-1]
    assert changed.revision > made.revision


async def test_an_agent_is_told_of_its_team_skills_even_without_naming_the_tool() -> None:
    keystone, model = project(["Nothing to open."])
    await keystone.service("skills", Skills).team_add(PERSON, "runbook", "When a figure is asked for", RUNBOOK)
    assert (await keystone.ask("Hello", user=PERSON)).text == "Nothing to open."
    assert "- runbook: When a figure is asked for" in told(model)


async def test_a_person_s_own_skill_of_the_same_name_wins_for_that_person() -> None:
    keystone, model = project([call("skill", name="runbook"), "Done."])
    skills: Skills = keystone.service("skills", Skills)
    await skills.team_add(PERSON, "runbook", "When a figure is asked for", RUNBOOK)
    await skills.add(PERSON, "runbook", "When they ask for my way", "My way: the visitors last.")

    assert (await keystone.ask("How many?", user=PERSON)).text == "Done."
    (answer,) = tool_texts(model)
    assert "My way: the visitors last." in answer
    assert RUNBOOK not in answer
    assert "- runbook: When they ask for my way" in told(model)


async def test_a_skill_that_is_off_or_gone_does_not_break_the_agent() -> None:
    keystone, model = project([call("skill", name="runbook"), "Ran without it."])
    skills: Skills = keystone.service("skills", Skills)
    made = await skills.team_add(PERSON, "runbook", "When a figure is asked for", RUNBOOK)
    await skills.team_change(PERSON, "runbook", revision=made.revision, on=False)

    assert (await keystone.ask("How many?", user=PERSON)).text == "Ran without it."
    assert "There is no skill “runbook”" in tool_texts(model)[0]
    warned = [p for p in await keystone.problems_with(WORKER) if p.code == "skills.off"]
    assert [(p.severity, "runbook" in p.message) for p in warned] == [("warning", True)]


async def test_saving_an_agent_that_names_a_skill_that_exists_nowhere_is_refused() -> None:
    keystone, _ = project(["unused"])
    missing = WORKER.model_copy(update={"skills": ["nowhere"]})
    assert [(p.code, p.severity) for p in await keystone.problems_with(missing)] == [("skills.unknown", "error")]
    with pytest.raises(Exception, match=r"not saved"):
        await keystone.update(missing)


async def test_an_agent_whose_skill_was_deleted_can_still_be_changed() -> None:
    keystone, _ = project(["unused"])
    reworded = WORKER.model_copy(update={"description": "Answers everybody"})
    assert [(p.code, p.severity) for p in await keystone.problems_with(reworded)] == [("skills.unknown", "warning")]
    await keystone.update(reworded)
    assert keystone.agents["desk"].description == "Answers everybody"


async def test_an_agent_that_names_a_skill_that_is_off_can_be_saved() -> None:
    keystone, _ = project(["unused"])
    await keystone.service("skills", Skills).team_add(PERSON, "product", "What we sell", "Fill in", on=False)
    await keystone.update(WORKER.model_copy(update={"skills": ["product"]}))
    assert keystone.agents["desk"].skills == ["product"]


async def test_a_path_that_leads_nowhere_is_an_error_of_the_files() -> None:
    lost = WORKER.model_copy(update={"skills": ["./skills/gone"]})
    with pytest.raises(ConfigError, match="no skill"):
        skill_folders(lost, None, Path())


async def test_a_lead_and_its_member_are_told_each_of_their_own_team_skills() -> None:
    lead = Orchestrator(name="desk", description="Leads", members=["clerk"], skills=["planning"], planning="off",
                        answer="text")
    clerk = Worker(name="clerk", description="Looks things up", report="text", skills=["runbook"])
    keystone, model = project([call("delegate", member="clerk", need="Look it up"), "Found.", "Done."],
                              agents=[lead, clerk])
    skills: Skills = keystone.service("skills", Skills)
    await skills.team_add(PERSON, "planning", "When work is given out", "Ask one at a time.")
    await skills.team_add(PERSON, "runbook", "When a figure is asked for", RUNBOOK)

    await keystone.ask("How many?", user=PERSON)
    asked, member = ("\n".join(str(m.content) for m in seen) for seen in model.seen[:2])
    assert "- planning:" in asked
    assert "- runbook:" not in asked
    assert "- runbook:" in member
    assert "- planning:" not in member


def test_a_name_of_the_files_is_not_a_team_skill() -> None:
    assert team_names(WORKER, None, Path("/nonexistent-root")) == ["runbook"]


async def test_the_rules_for_names_and_sizes_are_plain() -> None:
    keystone, _ = project(["unused"])
    skills: Skills = keystone.service("skills", Skills)
    for bad in ("Run-Book", "-run", "run--book", "x" * 65, ""):
        with pytest.raises(Exception, match=r"name|needs"):
            await skills.team_add(PERSON, bad, "when", "text")
    with pytest.raises(Exception, match=r"20,000"):
        await skills.team_add(PERSON, "runbook", "when", "x" * 20_001)
    await skills.team_add(PERSON, "runbook", "when", "text")
    with pytest.raises(Exception, match="already"):
        await skills.team_add(PERSON, "runbook", "when", "text")


@asynccontextmanager
async def served(keystone: Keystone) -> AsyncIterator[httpx.AsyncClient]:
    config = ServerConfig(agent_editors=["keeper"], title_model="off")
    async with running(create_app(keystone, config)) as url, \
            httpx.AsyncClient(base_url=url, headers=EDITOR, timeout=30) as http:
        yield http


async def test_the_agent_list_carries_the_labels_of_each_agent() -> None:
    labelled = WORKER.model_copy(update={"labels": {"group": "Sales"}})
    keystone, _ = project(["unused"], agents=[labelled])
    async with served(keystone) as http:
        listed = {a["name"]: a for a in (await http.get("/agents/specs")).json()["agents"]}
    assert listed["desk"]["labels"] == {"group": "Sales"}


async def test_the_routes_create_change_and_remove_with_a_revision() -> None:
    keystone, _ = project(["unused"])
    async with served(keystone) as http:
        assert (await http.get("/skills/shared")).json() == {"skills": []}
        made = (await http.post("/skills/shared", json={"name": "runbook", "when": "When", "text": RUNBOOK})).json()
        assert made["on"] is True
        assert made["source"] is None
        taken = await http.post("/skills/shared", json={"name": "runbook", "when": "w", "text": "t"})
        assert taken.status_code == 409
        bad = await http.post("/skills/shared", json={"name": "Bad Name", "when": "w", "text": "t"})
        assert bad.status_code == 422

        stale = await http.patch("/skills/shared/runbook", json={"on": False, "revision": 0})
        assert stale.status_code == 409
        source = {"on": False, "source": "https://example.org/x", "revision": made["revision"]}
        changed = await http.patch("/skills/shared/runbook", json=source)
        assert changed.status_code == 200
        assert changed.json()["on"] is False
        gone = await http.delete("/skills/shared/runbook", params={"revision": made["revision"]})
        assert gone.status_code == 409
        parts = {s["name"]: s for s in (await http.get("/agents/parts")).json()["skills"]}
        assert parts["runbook"] == {"name": "runbook", "description": "When", "source": "shared", "on": False}
        assert (await http.delete("/skills/shared/runbook",
                                  params={"revision": changed.json()["revision"]})).json() == {"deleted": True}
        assert (await http.get("/skills/shared")).json() == {"skills": []}


async def test_with_a_database_every_server_reads_the_change_at_its_next_question(database: str) -> None:
    one, _ = project(["unused"], storage={"url": database})
    two, model_two = project([call("skill", name="runbook"), "Done."], storage={"url": database})
    made = await one.service("skills", Skills).team_add(PERSON, "runbook", "When", RUNBOOK)
    assert (await two.ask("How many?", user=PERSON)).text == "Done."
    assert RUNBOOK in tool_texts(model_two)[0]
    await one.service("skills", Skills).team_delete(PERSON, "runbook", revision=made.revision)
    assert "There is no skill" in (await _answer(two, model_two))


async def _answer(keystone: Keystone, model: ScriptedChatModel) -> str:
    model.script.extend([call("skill", name="runbook"), "After the delete."])
    await keystone.ask("Again?", user=PERSON)
    return tool_texts(model)[-1]
