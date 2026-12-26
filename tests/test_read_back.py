"""What a search in a held text brings: enough around each place to read the sentence it stands in."""

import pytest

from keystone.agents import Keystone
from keystone.context.config import ContextConfig
from keystone.context.offload import read_back_value
from keystone.core.holding import hold
from keystone.core.run import RunContext
from keystone.core.specs import Orchestrator, Worker

PAGE = """- text: Michael Eavis
- text: hosted the first festival, then called the
- link: Pilton Festival
- text: ", after seeing an open-air"
- text: concert.""" + "\n- link: other" * 40 + "\n- text: The festival rested in 2012."


def found(text: str, search: str) -> str:
    ctx = RunContext()
    page = hold(ctx, {"url": "https://example.com/a", "text": text}, outside=True).id
    value, why_not = read_back_value(page, ctx, search=search)
    assert why_not is None
    return str(value.get("text", ""))


def test_a_sentence_that_links_break_is_brought_whole() -> None:
    brought = found(PAGE, "Pilton Festival")
    assert "Michael Eavis" in brought
    assert "concert." in brought
    assert "2012" not in brought


def test_words_that_stand_on_lines_beside_each_other_are_found() -> None:
    assert "Pilton Festival" in found(PAGE, "Michael Eavis hosted")
    assert found(PAGE, "Michael Eavis 2012") == ""


def test_a_file_without_line_ends_brings_what_stands_around() -> None:
    brought = found("a " * 5000 + "the pier is open" + " b" * 5000, "pier")
    assert "the pier is open" in brought
    assert len(brought) < 1500


def test_lines_of_a_text_can_be_read_by_their_number() -> None:
    ctx = RunContext()
    page = hold(ctx, {"text": PAGE}, outside=True).id
    assert read_back_value(page, ctx, rows="1:3")[0]["text"].startswith("- text: hosted")


def test_a_word_that_stands_everywhere_says_how_often() -> None:
    assert "more places" in found("\n".join(["it is open"] + ["-"] * 9) + "\n" + "\n".join(["open"] * 50), "open")


@pytest.mark.parametrize("window", [16_000, 32_768, 131_072])
def test_what_is_shown_whole_fits_the_window_beside_the_reply(window: int) -> None:
    for kind in ("worker", "orchestrator"):
        config = ContextConfig().for_kind(kind)
        assert config.largest_result(window) < config.budget.room(window) / 3
        assert config.budget.room(window) <= window * 0.75


def test_a_model_has_limits_of_its_own() -> None:
    """The project's hold for every model, a model's own for its agents, an agent's own for itself."""
    small = {"model": "small", "base_url": "http://127.0.0.1:9/v1", "context_tokens": 16_000, "max_tokens": 2_000,
             "context": {"approx_chars_per_token": 1.5, "offload": {"share": 0.1}}}
    agents = [Worker(name="a", description="a", model="small"),
              Worker(name="b", description="b", model="small", context={"offload": {"over_tokens": 900}}),
              Orchestrator(name="lead", description="c", members=["a", "b"])]
    large = {**small, "context_tokens": 100_000, "max_tokens": None, "context": {}}
    keystone = Keystone(agents, models={"large": large,
                                        "small": small}, context={"offload": {"share": 0.2}})
    team = keystone.builder
    a, b, lead = (team.config_for(team.agents[name]) for name in ("a", "b", "lead"))
    assert (a.approx_chars_per_token, a.budget.reply_tokens) == (1.5, 2_000)
    assert [team.largest_result(team.agents[n])() for n in ("a", "b", "lead")] == [1_400, 900, 15_000]
    assert (b.approx_chars_per_token, lead.approx_chars_per_token) == (1.5, 2.5)


def test_a_misspelled_limit_is_found_before_it_is_used() -> None:
    agent = Worker(name="a", description="a", context={"offload": {"shares": 0.1}})
    models = {"main": {"model": "m", "base_url": "http://127.0.0.1:9/v1", "context": {"budgett": {}}}}
    said = [str(p) for p in Keystone([agent], models=models, check=False).problems()]
    assert any("models.main.context.budgett" in one for one in said)
    assert any("agents.a.context.offload.shares" in one for one in said)
