"""An agent with the tools of several MCP servers: which tool is whose, and what of one doesn't touch the other."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from keystone.agents import Keystone
from keystone.agents.toolroom import crowded
from keystone.core.connectors import SignInAgainError
from keystone.core.errors import ConfigError
from keystone.core.events import Event, subscribe
from keystone.core.principal import Principal
from keystone.core.project import load_project
from keystone.core.specdoc import read_doc, spec_doc
from keystone.core.specparts import McpBinding, name_beside
from keystone.core.specs import Worker, parse_spec
from keystone.core.tooling import meta_of
from keystone.mcp.accepted import Accepted
from keystone.models.scripted import ScriptedChatModel, call
from keystone.testing.serving import running
from keystone.tools import tool

ANA = Principal(user_id="ana")
NOWHERE = "http://127.0.0.1:9/mcp"


class Shelf:
    """An MCP server with `search`, which reads, and `remove`, which doesn't say so."""

    def __init__(self, holds: str, about: str = "Search it.") -> None:
        self.holds, self.about = holds, about
        self.searched: list[str] = []
        self.removed: list[str] = []
        self.keys: list[str | None] = []

    def app(self) -> Any:
        from mcp.server.fastmcp import FastMCP

        shelf = FastMCP("shelf", log_level="ERROR", stateless_http=True)

        @shelf.tool(description=self.about)
        def search(text: str) -> dict[str, str]:
            self.searched.append(text)
            return {"found": self.holds}

        @shelf.tool()
        def remove(what: str) -> str:
            """Remove one."""
            self.removed.append(what)
            return "removed"

        inner = shelf.streamable_http_app()

        async def noted(scope: Any, receive: Any, send: Any) -> None:
            if scope["type"] == "http":
                self.keys.append(dict(scope["headers"]).get(b"authorization", b"").decode() or None)
            await inner(scope, receive, send)

        return noted


@asynccontextmanager
async def two() -> AsyncIterator[tuple[Shelf, Shelf, dict[str, Any]]]:
    wiki, desk = Shelf("a page"), Shelf("a ticket")
    async with running(wiki.app()) as at_wiki, running(desk.app()) as at_desk:
        yield wiki, desk, {"wiki": {"url": f"{at_wiki}/mcp", "reads": ["search"]},
                           "desk": {"url": f"{at_desk}/mcp", "reads": ["search"]}}


def project(mcp: Any, servers: dict[str, Any], *script: Any, spec: dict[str, Any] | None = None, **options: Any
            ) -> Keystone:
    return Keystone([Worker(name="helper", description="Helps", report="text", mcp=mcp, **(spec or {}))],
                    entry="helper", models={"main": ScriptedChatModel(script=list(script))}, mcp=servers, **options)


BOTH = [{"server": "wiki"}, {"server": "desk"}]


def names(keystone: Keystone) -> set[str]:
    there = {t.name for t in keystone.builder.tools_for(keystone.agents["helper"])}
    return {n for n in there if n.endswith(("search", "remove"))}


def prompt(keystone: Keystone) -> str:
    return keystone.builder.prompt_for(keystone.agents["helper"])


# what `mcp:` takes

def test_one_stays_as_it_was_and_several_are_kept_as_a_list() -> None:
    one = Worker(name="a", mcp={"server": "wiki", "tools": ["search"]})
    assert isinstance(one.mcp, McpBinding)
    assert spec_doc(one)["mcp"] == {"server": "wiki", "tools": ["search"]}
    assert Worker(name="a", mcp=[{"server": "wiki", "tools": ["search"]}]) == one, "a list of one is that one"
    assert (Worker(name="a", mcp=[]).mcp, Worker(name="a").servers) == (None, [])
    several = Worker(name="a", mcp=[one.mcp, {"server": "desk"}])
    document = spec_doc(several)
    assert document["mcp"] == [{"server": "wiki", "tools": ["search"]}, {"server": "desk"}]
    assert read_doc("a", document, str) == several
    assert [b.server for b in several.servers] == ["wiki", "desk"]


@pytest.mark.parametrize(("mcp", "where"), [
    ({"servr": "wiki"}, {("mcp", "server"), ("mcp", "servr")}),
    ("wiki", {("mcp",)}),
    ([{"server": "wiki"}, {"server": "desk", "scope": []}], {("mcp", 1, "scope")}),
])
def test_a_mistake_is_named_once_at_its_own_place(mcp: Any, where: set[Any]) -> None:
    with pytest.raises(ValidationError) as found:
        parse_spec("a", {"kind": "worker", "mcp": mcp})
    places = [e["loc"] for e in found.value.errors()]
    assert (set(places), len(places)) == (where, len(where))


def test_the_same_server_twice_is_refused() -> None:
    with pytest.raises(ValidationError, match="the same server twice: wiki"):
        Worker(name="a", mcp=[{"server": "wiki", "scopes": ["a"]}, {"server": "desk"}, {"server": "wiki"}])


def test_an_unknown_server_names_its_place(tmp_path: Path) -> None:
    (tmp_path / "keystone.yaml").write_text(
        "models: {main: {provider: openai, model: m, api_key: k}}\n"
        "mcp:\n  wiki: {url: 'http://127.0.0.1:9/mcp'}\n"
        "agents:\n  helper:\n    kind: worker\n    description: Helps\n    mcp:\n"
        "      - server: wiki\n      - server: dsk\n")
    with pytest.raises(ConfigError) as refused:
        Keystone.from_project(load_project(tmp_path))
    (found,) = refused.value.problems
    assert found.message == "helper: no MCP server named 'dsk'"
    assert found.location is not None
    assert found.location.line == 10


def test_a_name_is_short_enough_and_no_two_are_the_same() -> None:
    assert name_beside("wiki", "search") == "wiki__search"
    pairs = [("a", "b__c"), ("a__b", "c"), ("a", "_x"), ("a_", "x"), ("a.b", "x"), ("a_b", "x"), ("s" * 63, "search"),
             ("s" * 63, "remove"), ("s" * 62, "search")]
    made = [name_beside(*pair) for pair in pairs]
    assert len(set(made)) == len(pairs)
    assert all(len(name) <= 64 for name in made)
    assert made == [name_beside(*pair) for pair in pairs]


# whose tool is called

async def test_tools_of_the_same_name_are_told_apart() -> None:
    @tool
    def search(text: str) -> dict[str, str]:
        """The project's own."""
        return {"found": "a file"}

    async with two() as (wiki, desk, servers):
        keystone = project(BOTH, servers, call("desk__search", text="t"), call("wiki__search", text="w"),
                           call("search", text="p"), "Done.", spec={"tools": [search]})
        ctx = keystone.context(ANA)
        assert (await keystone.ask("Look", context=ctx)).text == "Done."
        assert names(keystone) == {"wiki__search", "wiki__remove", "desk__search", "desk__remove", "search"}
        assert (wiki.searched, desk.searched) == (["w"], ["t"])
        assert {r.source: r.value["found"] for r in ctx.results.all()} == {
            "desk__search": "a ticket", "wiki__search": "a page", "search": "a file"}


async def test_an_agent_with_one_server_has_its_names_as_they_are() -> None:
    async with two() as (_, _, servers):
        for mcp in ({"server": "wiki"}, [{"server": "wiki"}]):
            keystone = project(mcp, servers)
            await keystone.prepare()
            assert names(keystone) == {"search", "remove"}


async def test_two_agents_share_a_server_each_with_its_own_names() -> None:
    async with two() as (_, _, servers):
        keystone = Keystone([Worker(name="one", description="a", mcp={"server": "wiki"}),
                             Worker(name="both", description="b", mcp=BOTH)], entry=["one", "both"],
                            models={"main": ScriptedChatModel()}, mcp=servers)
        await keystone.prepare()
        owners = keystone.builder.owners("one") | keystone.builder.owners("both")
        assert (owners["search"], owners["wiki__search"]) == (["one"], ["both"])


async def test_tools_is_by_the_servers_own_names_and_reads_holds_for_its_server() -> None:
    async with two() as (_, _, servers):
        del servers["desk"]["reads"]
        keystone = project([{"server": "wiki", "tools": ["search"]}, {"server": "desk"}], servers)
        await keystone.prepare()
        waits = {t.name: meta_of(t).approval == "required" for t in keystone.builder.tools_for(
            keystone.agents["helper"]) if t.name in names(keystone)}
        assert waits == {"wiki__search": False, "desk__search": True, "desk__remove": True}


async def test_what_was_accepted_holds_for_its_server_alone(tmp_path: Path) -> None:
    async with two() as (_, _, servers):
        first = project(BOTH, servers, root=tmp_path)
        for name in servers:
            Accepted(tmp_path).accept(name, await first.mcp.offered(McpBinding(server=name)))
        lock = Accepted(tmp_path)
        held = lock.read()["desk"]["search"]
        assert set(lock.read()["desk"]) == {"search", "remove"}, "the file has the server's own names"
        text = lock.path.read_text().replace('"description": "Search it."', '"description": "Was another."', 1)
        lock.path.write_text(text)  # the first in the file is the desk's
        assert lock.read()["desk"]["search"] != held
        keystone = project(BOTH, servers, root=tmp_path)
        await keystone.prepare()
        assert names(keystone) == {"wiki__search", "wiki__remove", "desk__remove"}


# what waits for a yes

async def test_a_yes_goes_to_the_server_it_was_asked_for() -> None:
    async with two() as (wiki, desk, servers):
        keystone = project(BOTH, servers, call("desk__remove", what="7"), "Removed.")
        waits = await keystone.ask("Remove 7", thread_id="t", user=ANA)
        assert waits.interrupts
        assert "desk__remove" in str(waits.interrupts)
        await keystone.resume({"decisions": [{"type": "approve"}]}, thread_id="t", user=ANA)
        assert (wiki.removed, desk.removed) == ([], ["7"])


@pytest.mark.parametrize("named", ["search", "wiki__search"])
@pytest.mark.parametrize("mcp", [{"server": "wiki"}, BOTH])
async def test_approval_holds_by_either_name(named: str, mcp: Any) -> None:
    """An agent that gets a second server, or loses it, still asks about what it asked about before."""
    async with two() as (wiki, _, servers):
        called = "search" if isinstance(mcp, dict) else "wiki__search"
        keystone = project(mcp, servers, call(called, text="x"), "Done.", spec={"approval": [named]})
        assert (await keystone.ask("Look", user=ANA)).interrupts
        assert wiki.searched == []


async def test_a_rule_against_a_tool_holds_by_either_name_and_one_for_it_does_not() -> None:
    async with two() as (wiki, _, servers):
        rules = {"approvals": {"may_allow": ["*"]}}
        keystone = project(BOTH, servers, call("wiki__remove", what="1"), "I may not.", **rules)
        await keystone.rules.make(ANA, "remove", "never")
        assert not (await keystone.ask("Remove 1", user=ANA)).interrupts
        keystone = project(BOTH, servers, call("wiki__remove", what="2"), **rules)
        await keystone.rules.make(ANA, "remove", "allow")
        assert (await keystone.ask("Remove 2", user=ANA)).interrupts, "it was said of another server's, maybe"
        keystone = project(BOTH, servers, call("wiki__remove", what="3"), "Removed.", **rules)
        await keystone.rules.make(ANA, "wiki__remove", "allow")
        assert not (await keystone.ask("Remove 3", user=ANA)).interrupts
        assert wiki.removed == ["3"]


async def test_a_yes_given_after_its_agent_got_a_second_server_goes_where_it_was_asked_for() -> None:
    async with two() as (wiki, desk, servers):
        keystone = project({"server": "wiki"}, servers, call("remove", what="1"), "Removed.",
                           call("desk__remove", what="2"))
        assert (await keystone.ask("Remove 1", thread_id="t", user=ANA)).interrupts
        await keystone.update(keystone.agents["helper"].model_copy(update={"mcp": Worker(name="x", mcp=BOTH).mcp}))
        yes = {"decisions": [{"type": "approve"}]}
        assert (await keystone.resume(yes, thread_id="t", user=ANA)).text == "Removed."
        assert (wiki.removed, desk.removed) == (["1"], []), "the run goes on with the agent it began with"
        assert (await keystone.ask("Remove 2", thread_id="t", user=ANA)).interrupts, "the next one has both"


async def test_tools_a_person_can_give_are_named_as_the_agent_has_them(tmp_path: Path) -> None:
    from keystone.own_agents.book import own_agent_problems

    def found(ready: str) -> list[str]:
        (tmp_path / "keystone.yaml").write_text(
            "models: {main: {provider: openai, model: m, api_key: k}}\n"
            "mcp: {wiki: {url: 'http://127.0.0.1:9/mcp'}, desk: {url: 'http://127.0.0.1:9/mcp'}}\n"
            f"own_agents: {{entry: helper, ready: [{{name: Reader, does: Reads, tools: [{ready}]}}]}}\n"
            "agents:\n  helper: {kind: worker, description: Helps, mcp: [{server: wiki, tools: [search]}, "
            "{server: desk, tools: [remove]}]}\n")
        return [p.message for p in own_agent_problems(Keystone.from_project(load_project(tmp_path)))]

    assert found("wiki__search") == []
    assert "no tool 'search'" in found("search")[0]


# one of them is away, or wants something else

async def test_one_that_is_away_is_named_and_the_others_work_on() -> None:
    async with two() as (wiki, _, servers):
        servers["desk"] = {"url": NOWHERE}
        keystone = project(BOTH, servers, call("wiki__search", text="x"), "Only the wiki.")
        assert (await keystone.ask("Look", user=ANA)).text == "Only the wiki."
        assert wiki.searched == ["x"]
        assert names(keystone) == {"wiki__search", "wiki__remove"}, "a name doesn't depend on who answers"
        assert "The tools of 'desk' can't be reached" in prompt(keystone)
        servers["wiki"] = {"url": NOWHERE}
        nobody = project(BOTH, servers, "Nothing.")
        await nobody.ask("Look", user=ANA)
        assert "The tools of 'wiki' and 'desk' can't be reached" in prompt(nobody)


async def test_a_persons_account_at_one_and_a_shared_key_at_the_other(tmp_path: Path) -> None:
    class Accounts:
        async def as_person(self, person: Principal, provider: str, call: Any) -> Any:
            if person.user_id != "ana":
                raise SignInAgainError(f"no account with {provider}")
            return await call(f"{person.user_id}-at-{provider}")

    async with two() as (wiki, desk, servers):
        Accepted(tmp_path).accept("wiki", await project(BOTH, servers).mcp.offered(McpBinding(server="wiki")))
        servers["wiki"]["sign_in"] = {}
        servers["desk"]["headers"] = {"Authorization": "Bearer shared"}
        script = (call("wiki__search", text="x"), call("desk__search", text="y"), "Done.")
        keystone = project(BOTH, servers, *script, *script, root=tmp_path)
        keystone.services["connectors"] = Accounts()
        wiki.keys.clear()
        await keystone.ask("Look", user=ANA)
        assert (set(wiki.keys), set(desk.keys)) == ({"Bearer ana-at-wiki"}, {"Bearer shared"})
        told: list[Event] = []
        stop = subscribe(told.append)
        await keystone.ask("Look", user=Principal(user_id="bo"))
        stop()
        assert [e.data["provider"] for e in told if e.type.endswith("connection.needed")] == ["wiki"]
        assert (wiki.searched, desk.searched) == (["x"], ["y", "y"]), "without an account the other still works"


# many

async def test_the_tools_of_all_servers_count() -> None:
    async with two() as (_, _, servers):
        keystone = project(BOTH, servers)
        await keystone.prepare()
        tools = keystone.builder.tools_for(keystone.agents["helper"])
        for one in tools:
            if one.name.startswith(("wiki__", "desk__")):
                one.description = "long " * 2_500
        found = crowded("helper", tools, [])
        assert found is not None
        alone = [t for t in tools if not t.name.startswith("desk__")]
        assert len(tools) == len(alone) + 2
        assert f"its {len(tools)} tools" in found.message


async def test_a_tool_search_finds_and_calls_the_tools_of_several() -> None:
    async with two() as (wiki, desk, servers):
        search = {"impl": "langchain.agents.middleware.tool_search:ToolSearchMiddleware", "config": {
            "loading": "dispatch",
            "searchable_tools": ["wiki__search", "wiki__remove", "desk__search", "desk__remove"]}}
        keystone = project(
            BOTH, servers, call("tool_search", query="desk remove"),
            call("call_tool", name="desk__search", arguments={"text": "7"}),
            call("call_tool", name="desk__remove", arguments={"what": "7"}), "Removed.", spec={"middleware": [search]})
        waits = await keystone.ask("Remove 7", thread_id="t", user=ANA)
        assert waits.interrupts, "what a search finds waits for a yes as before"
        assert (desk.searched, desk.removed) == (["7"], [])
        await keystone.resume({"decisions": [{"type": "approve"}]}, thread_id="t", user=ANA)
        assert (wiki.removed, desk.removed) == ([], ["7"])
        model = keystone.models.get("main")
        found = next(m for m in model.seen[1] if m.type == "tool")
        assert found.text.index("desk__remove") < found.text.index("wiki__"), "the server's name is searched too"


async def test_an_accepted_server_that_is_away_keeps_its_names_and_a_search_works_on(tmp_path: Path) -> None:
    async with two() as (wiki, _, servers):
        Accepted(tmp_path).accept("desk", await project(BOTH, servers).mcp.offered(McpBinding(server="desk")))
        servers["desk"]["url"] = NOWHERE
        search = {"impl": "langchain.agents.middleware.tool_search:ToolSearchMiddleware", "config": {
            "loading": "dispatch", "searchable_tools": ["wiki__search", "desk__search"]}}
        keystone = project(BOTH, servers, call("tool_search", query="search"),
                           call("call_tool", name="wiki__search", arguments={"text": "x"}), "Done.",
                           spec={"middleware": [search]}, root=tmp_path)
        assert (await keystone.ask("Look", user=ANA)).text == "Done."
        assert wiki.searched == ["x"]
        assert names(keystone) == {"wiki__search", "wiki__remove", "desk__search", "desk__remove"}
        assert "can't be reached" not in prompt(keystone)


async def test_an_agent_with_a_server_that_is_away_is_not_saved() -> None:
    async with two() as (_, _, servers):
        keystone = project({"server": "wiki"}, {**servers, "gone": {"url": NOWHERE}})
        spec = keystone.agents["helper"].model_copy(update={
            "mcp": [McpBinding(server="wiki"), McpBinding(server="gone")]})
        with pytest.raises(ConfigError, match="helper") as refused:
            await keystone.update(spec)
        assert "'gone'" in str(refused.value.problems)
