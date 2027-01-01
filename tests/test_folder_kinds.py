"""Texts of more kinds, and what an agent may type in them: an agent whose checks let typed figures pass writes them,
and the file says so; code keeps its braces; and a file is downloaded, never rendered."""

from pathlib import Path
from typing import Any

import httpx
import pytest
from langchain_core.messages import ToolMessage
from langchain_core.tools import StructuredTool
from pydantic import ValidationError

from keystone.agents import Keystone
from keystone.core.principal import Principal
from keystone.core.specs import Worker
from keystone.core.tooling import with_meta
from keystone.folder import Folder
from keystone.folder.config import FolderConfig
from keystone.models.scripted import ScriptedChatModel, call
from keystone.server import create_app
from keystone.server.config import ServerConfig

ANA = Principal(user_id="ana")


def loans() -> dict[str, Any]:
    """Books lent, by branch."""
    return {"day": "2026-05-04T09:00:00+00:00", "rows": [{"branch": "North", "share": 41.5}]}


def desk(tmp_path: Path, *script: Any, checks: dict[str, str] | None = None, folder_config: Any = None
         ) -> tuple[Keystone, Folder, ScriptedChatModel]:
    lent = with_meta(StructuredTool.from_function(loans), units={"rows.share": "percent"}, as_of="day",
                     origin="City Library")
    report: Any = {"schema": "text", "checks": checks} if checks else "text"
    agent = Worker(name="writer", description="d", report=report,
                   tools=[lent, "save_text", "change_text", "open_file", "list_files"])
    model = ScriptedChatModel(script=list(script))
    keystone = Keystone([agent], models={"main": model}, entry="writer", root=tmp_path)
    Folder(keystone, folder_config or {})
    return keystone, keystone.services["folder"], model


def answers(model: ScriptedChatModel, name: str) -> list[str]:
    return [str(m.content) for seen in model.seen for m in seen if isinstance(m, ToolMessage) and m.name == name]


async def test_an_agent_whose_checks_let_typed_figures_through_writes_them_and_the_file_says_so(tmp_path: Path) -> None:
    keystone, folder, model = desk(tmp_path, call("save_text", file="talk.md", text="The talk runs 73 minutes."),
                                   "Saved.", checks={"figures": "log"})
    assert (await keystone.ask("Write the schedule", user=ANA)).text == "Saved."
    kept = await folder.get(ANA, "talk.md")
    assert (kept.typed, kept.from_code) == (True, True)
    assert "73 minutes" in folder.file(ANA, "talk.md").read_text()
    assert "not confirmed" in answers(model, "save_text")[0]


async def test_the_mark_stays_when_the_file_is_changed_later(tmp_path: Path) -> None:
    keystone, folder, _ = desk(tmp_path, call("save_text", file="talk.md", text="It runs 73 minutes."),
                               call("change_text", file="talk.md", changes=[{"old": "It", "new": "The talk"}]),
                               "Changed.", checks={"figures": "log"})
    await keystone.ask("Write it, then change it", user=ANA)
    kept = await folder.get(ANA, "talk.md")
    assert (kept.typed, kept.from_code) == (True, True)
    assert folder.file(ANA, "talk.md").read_text().startswith("The talk runs")


async def test_an_opened_typed_file_is_told_as_not_confirmed(tmp_path: Path) -> None:
    keystone, _, model = desk(tmp_path, call("save_text", file="talk.md", text="It runs 73 minutes."),
                              call("open_file", file="talk.md"), "Read.", checks={"figures": "log"})
    await keystone.ask("Write it and read it", user=ANA)
    opened = answers(model, "open_file")[0]
    assert "typed by writer and are not confirmed" in opened
    assert opened.index("not confirmed") < opened.index("It runs 73 minutes")


async def test_code_keeps_its_braces_and_fills_only_held_references(tmp_path: Path) -> None:
    page = ("<p style=\"color: red\">{p1.rows[0].share}</p>\n${name} {x} {{ x }} {color: red}\n"
            "{p9.total} stays as it is")
    keystone, folder, _ = desk(tmp_path, call("loans"), call("save_text", file="page.html", text=page),
                               "Written.", checks={"figures": "log"},
                               folder_config={"texts": [".md", ".txt", ".html"]})
    await keystone.ask("Make the page", user=ANA)
    written = folder.file(ANA, "page.html").read_text()
    assert "41.5" in written
    assert "{p1.rows[0].share}" not in written
    assert "${name} {x} {{ x }} {color: red}" in written
    assert "{p9.total} stays as it is" in written


async def test_a_send_back_agent_still_refuses_typed_figures_and_keeps_markdown_strict(tmp_path: Path) -> None:
    keystone, folder, model = desk(tmp_path, call("save_text", file="page.css", text="a { width: 12px; }"),
                                   call("save_text", file="a.md", text="It runs {p9.total}."), "Done.")
    await keystone.ask("Write both", user=ANA)
    assert answers(model, "save_text")[0].startswith("Not saved")
    assert answers(model, "save_text")[1].startswith("Not saved")
    assert await folder.list(ANA) == []


@pytest.mark.parametrize(("file", "text"), [("a.json", '{"revenue": 120457}'), ("a.css", "a { width: 731px; }"),
                                            ("a.js", "const fee = `${120457}`; const p9 = {p9.total731};")])
async def test_a_figure_in_the_braces_of_code_is_a_typed_one(tmp_path: Path, file: str, text: str) -> None:
    kinds = {"texts": [".md", ".json", ".css", ".js"]}
    strict, folder, model = desk(tmp_path, call("save_text", file=file, text=text), "Done.", folder_config=kinds)
    await strict.ask("Write it", user=ANA)
    assert "not the person's own number" in answers(model, "save_text")[0]
    assert await folder.list(ANA) == []
    loose, folder, _ = desk(tmp_path, call("save_text", file=file, text=text), "Done.", checks={"figures": "log"},
                            folder_config=kinds)
    await loose.ask("Write it", user=ANA)
    assert (await folder.get(ANA, file)).typed
    assert folder.file(ANA, file).read_text() == text


@pytest.mark.parametrize("file", ["talk.md", "talk.html"])
async def test_a_typed_file_is_no_source_for_a_figure(tmp_path: Path, file: str) -> None:
    kinds = {"texts": [".md", ".html"]}
    writer, _, _ = desk(tmp_path, call("save_text", file=file, text="Revenue was 120457 euros."), "Done.",
                        checks={"figures": "log"}, folder_config=kinds)
    await writer.ask("Write it", user=ANA)
    reader = Worker(name="reader", description="d", report="text", tools=["open_file", "calculate"])
    model = ScriptedChatModel(script=[
        call("open_file", file=file),
        call("calculate", expression="120457 * 2", quoted_from="{f1.passages[0]}"), "I can't confirm it."])
    keystone = Keystone([reader], models={"main": model}, entry="reader", root=tmp_path)
    Folder(keystone, kinds)
    await keystone.ask("Twice the revenue?", user=ANA)
    assert "no source for a number" in answers(model, "calculate")[0]


async def test_a_project_ending_is_written_and_read_as_it_stands(tmp_path: Path) -> None:
    keystone, folder, model = desk(
        tmp_path, call("save_text", file="page.html", text="<h1>Hi</h1>\n\n<p>Plain & simple</p>"),
        call("open_file", file="page.html"),
        call("change_text", file="page.html", changes=[{"old": "<h1>Hi</h1>", "new": "<h1>Hello</h1>"}]),
        "Done.", folder_config={"texts": [".md", ".txt", ".html"]})
    await keystone.ask("Write the page", user=ANA)
    opened = answers(model, "open_file")[0]
    assert "<h1>Hi</h1>" in opened
    assert "<p>Plain & simple</p>" in opened
    assert folder.file(ANA, "page.html").read_text() == "<h1>Hello</h1>\n\n<p>Plain & simple</p>"
    assert "html" in keystone.builder.defined_tools["save_text"].description


@pytest.mark.parametrize("texts", [[".csv"], [".tsv"], [".desktop"], [".pdf"], [".xlsx"], [".png"], ["md"], [],
                                   [".h t"]])
def test_a_setting_may_not_name_data_or_binary_files(texts: list[str]) -> None:
    with pytest.raises(ValidationError):
        FolderConfig(texts=texts)


def test_the_endings_a_project_may_add_are_accepted() -> None:
    names = [".html", ".css", ".js", ".ts", ".tsx", ".jsx", ".py", ".go", ".rs", ".sql", ".yaml", ".yml", ".json",
             ".toml", ".sh", ".svg", ".srt", ".vtt", ".tf"]
    assert FolderConfig(texts=[".md", *names]).texts[-1] == ".tf"


async def test_a_file_is_downloaded_and_its_preview_is_data_not_a_page(tmp_path: Path) -> None:
    keystone, folder, _ = desk(tmp_path, "unused")
    await folder.put(ANA, "page.html", b"<script>alert(1)</script><h1>Hi</h1>")
    app = create_app(keystone, ServerConfig.model_validate({"title_model": "off"}))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://t",
                                 headers={"x-keystone-user": "ana"}) as client:
        download = await client.get("/folder/page.html")
        assert download.headers["content-type"] == "application/octet-stream"
        preview = await client.get("/folder/page.html?preview=true")
        assert preview.headers["content-type"].startswith("application/json")
