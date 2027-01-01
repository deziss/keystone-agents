"""What an editor may name in an agent, told by the server."""

import asyncio
import sys
from pathlib import Path
from typing import Any

import httpx
from langchain_core.tools import tool as plain

from keystone.agents import Keystone
from keystone.core.specs import Orchestrator, Worker
from keystone.core.tooling import with_meta
from keystone.models.scripted import ScriptedChatModel
from keystone.server import create_app, parts
from keystone.server.config import ServerConfig
from keystone.testing.serving import running

EDITOR = {"X-Keystone-User": "ed", "X-Keystone-Roles": "keeper"}
BACKEND = '''
from mcp.server.fastmcp import FastMCP
desk = FastMCP("desk", log_level="ERROR")

@desk.tool()
def flights() -> dict:
    """Flights of today."""
    return {}

desk.run()
'''


@plain
def send_mail(to: str) -> str:
    """Send a mail."""
    return "sent"


def project(folder: Path, **options: Any) -> Keystone:
    (folder / "backend.py").write_text(BACKEND)
    skill = folder / "pack" / "skills" / "greeting"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text("---\nname: greeting\ndescription: How we greet people.\n---\nSay hello.\n")
    (folder / "pack" / "pack.yaml").write_text("name: desk\n")
    (folder / "book.md").write_text("# Hours\nTen to four.\n")
    return Keystone(
        [Orchestrator(name="desk", description="Answers people", members=["planner"]),
         Worker(name="planner", description="Plans", mcp={"server": "backend"}),
         Worker(name="other", description="Asks elsewhere", mcp={"server": "gone"})],
        models={"main": ScriptedChatModel(), "small": ScriptedChatModel()}, default_model="main", entry="desk",
        tools={"send_mail": with_meta(send_mail, kind="action", risk="write")}, root=folder, pack=folder / "pack",
        knowledge={"handbook": {"about": "How we work", "sources": ["book.md"]}},
        mcp={"backend": {"command": sys.executable, "args": [str(folder / "backend.py")], "reads": ["flights"]},
             "gone": {"url": "http://127.0.0.1:9/mcp"}}, **options)


async def read(keystone: Keystone, headers: dict[str, str], **config: Any) -> httpx.Response:
    async with running(create_app(keystone, ServerConfig(**config))) as url, \
            httpx.AsyncClient(base_url=url, headers=headers, timeout=30) as http:
        return await http.get("/agents/parts")


async def test_the_tools_are_built_once_until_another_is_defined(tmp_path: Path, monkeypatch: Any) -> None:
    keystone = project(tmp_path)
    built: list[int] = []

    def build(k: Keystone) -> list[dict[str, Any]]:
        built.append(1)
        return [{"name": name} for name in k.builder.defined_tools]

    monkeypatch.setattr(parts, "_tools", build)
    async with running(create_app(keystone, ServerConfig(agent_editors=["keeper"]))) as url, \
            httpx.AsyncClient(base_url=url, headers=EDITOR, timeout=30) as http:
        answers = await asyncio.gather(*(http.get("/agents/parts") for _ in range(3)))
        assert len(built) == 1
        assert all(a.raise_for_status() for a in answers)
        keystone.builder.defined_tools["later"] = send_mail
        assert {"name": "later"} in (await http.get("/agents/parts")).json()["tools"]
    assert len(built) == 2


async def test_an_editor_is_told_all_that_a_draft_may_name(tmp_path: Path) -> None:
    got = (await read(project(tmp_path), EDITOR, agent_editors=["keeper"])).raise_for_status().json()
    assert got["models"] == {"names": ["main", "small"], "default": "main"}
    tools = {t["name"]: t for t in got["tools"]}
    assert tools["send_mail"] == {"name": "send_mail", "description": "Send a mail.", "writes": True,
                                  "approval": tools["send_mail"]["approval"], "feature": None}
    assert (tools["search_docs"]["feature"], tools["search_docs"]["writes"]) == ("rag", False)
    assert "draft_request" not in tools, "the pack has no kind of request"
    backend, gone = got["mcp"]
    assert (backend["server"], backend["scopes"], backend["problem"]) == ("backend", [], None)
    assert [(t["name"], t["writes"]) for t in backend["tools"]] == [("flights", False)]
    assert gone["tools"] == []
    assert "didn't list its tools" in gone["problem"]
    assert "127.0.0.1" not in str(got), "an address may hold a secret"
    assert got["skills"] == [{"name": "greeting", "description": "How we greet people.", "source": "files", "on": True}]
    assert got["collections"] == [{"name": "handbook", "about": "How we work"}]
    assert got["members"][0] == {"name": "desk", "label": "Desk", "description": "Answers people",
                                 "kind": "orchestrator"}


async def test_a_tool_whose_feature_is_off_is_not_offered(tmp_path: Path) -> None:
    got = await read(project(tmp_path, features={"rag": False}), EDITOR, agent_editors=["keeper"])
    assert "search_docs" not in {t["name"] for t in got.json()["tools"]}


async def test_nobody_else_is_told(tmp_path: Path) -> None:
    refused = await read(project(tmp_path), {"X-Keystone-User": "ana"}, agent_editors=["keeper"])
    assert (refused.status_code, refused.json()["detail"]["code"]) == (403, "feature.off")


async def test_without_editors_there_is_nobody_to_tell(tmp_path: Path) -> None:
    assert (await read(project(tmp_path), EDITOR)).status_code == 403
