"""Code in an answer reaches its reader letter for letter, and hides nothing that a check would refuse elsewhere."""

import random
from collections.abc import Iterator

import pytest
from markdown_it import MarkdownIt
from markdown_it.token import Token

from keystone.core.addresses import GivenAddresses, safe_text
from keystone.core.code import code_in, shut_blocks
from keystone.core.holding import hold
from keystone.core.render import render
from keystone.core.run import RunContext
from keystone.core.specparts import CheckMode
from keystone.verify.doubts import doubts
from keystone.verify.protocols import CheckContext, Issue
from keystone.verify.schemas import Answer
from keystone.verify.verifier import Verdict, verify

FORM = """Here it is:

```tsx
import { useState } from "react";

export function Login({ onDone }: { onDone: () => void }) {
  const [busy, setBusy] = useState(false);
  return <form action="/login" onSubmit={() => setBusy(true)}><input name="mail" /></form>;
}
```

Call it with `{ onDone }`, in `<form>` or not."""


def context() -> RunContext:
    ctx = RunContext()
    hold(ctx, {"rows": [{"store": "North", "rev": 45210}]}, units={"rows.rev": "money:USD"})
    return ctx


def checked(text: str, ctx: RunContext | None = None, figures: CheckMode = "send_back") -> Verdict:
    ctx = ctx or context()
    return verify(Answer(summary=text), CheckContext(ctx.results, display=ctx.display, given=GivenAddresses(ctx)),
                  {"references": "send_back", "addresses": "send_back", "figures": figures})


def shown(text: str) -> str:
    return safe_text(text, GivenAddresses(context()), answer=True)[0]


def test_code_stays_letter_for_letter() -> None:
    ctx = context()
    verdict = checked(FORM, ctx, figures="log")
    assert not verdict.refused, verdict.refused
    said = render(verdict.obj.summary, ctx.results, ctx.display)  # type: ignore[attr-defined]
    assert (said.text, said.unresolved) == (FORM, [])
    assert shown(FORM) == FORM.replace("`<form>`", "`form`")


def test_a_held_result_is_filled_in_within_code_too() -> None:
    ctx = context()
    said = render("```json\n{\"rev\": {p1.rows[0].rev}, \"by\": {name}}\n```", ctx.results, ctx.display)
    assert (said.text, said.unresolved) == ("```json\n{\"rev\": $45,210, \"by\": {name}}\n```", [])


@pytest.mark.parametrize("text", ["North made {p1.rows[7].rev}.", "North made `{p1.rows[7].rev}`.", "It is {name}."])
def test_a_reference_that_names_nothing_is_still_refused(text: str) -> None:
    ctx = context()
    assert checked(text, ctx).refused
    assert render(text, ctx.results, ctx.display).unresolved


def test_a_typed_figure_does_not_hide_in_the_braces_of_code() -> None:
    text = "As data:\n\n```json\n{\"revenue\": 120457}\n```"
    assert [i.check for i in checked(text).refused] == ["figures"]
    logged = checked(text, figures="log").logged
    assert [i.in_code for i in logged] == [True]
    assert doubts(logged, Answer(summary=text), context().results, context().display) == []


def test_a_doubt_names_the_sentence_on_one_line() -> None:
    text = ("## 1. Plan for 30 days\n\nAll is well. We need **120** servers.\n\n- Each costs: 4,500 a month.\n\n"
            "That is it.")
    ctx = context()
    said = doubts(checked(text, ctx, figures="log").logged, Answer(summary=text), ctx.results, ctx.display)
    assert said == ["a number or a day here could not be confirmed: “1. Plan for 30 days”, “We need 120 servers”, "
                    "“Each costs: 4,500 a month”"]


def test_a_doubt_names_three_places_at_most() -> None:
    issues = [Issue("figures", "summary", "typed", near=f"It costs {n}.") for n in range(5)]
    ctx = context()
    said = doubts(issues, Answer(summary="x"), ctx.results, ctx.display)
    assert said[0].endswith("“It costs 2”, and 2 more")


EVIL = "https://evil.io/x?d=secret"
HIDDEN = "//evil.io/x"
"""An address that only a link makes one: in code it is two slashes and a word, and stays."""


@pytest.mark.parametrize("text", [
    "[x]({evil})", "```\na\n```\n[x]({evil})",
    "```\na\n[x]({evil})",  # never closed
    "- a\n  ```\n  b\n     ```\n  [x]({evil})\n  ```\n  c\n  ```",  # closed deeper than it was opened
    "- a\n  ```\n  b\n\t```\n  [x]({evil})\n  ```\n  c\n  ```",
    "- a\n  ```\nb\n[x]({evil})\n```\nc\n```",  # the list ends, and its block with it
    "- a\n  ```\n\u00a0\n[x]({evil})\n```\nc\n```",
    "```\na\n```\u00a0\n```\n[x]({evil})\n```",  # a fence that isn't one
    "<div>\n```\n</div>\n\n[x]({evil})\n\n```", "- <!--\n```\n-->\n[x]({evil})\n```\n",
    "~~~\n```\n~~~\n[x]({evil})\n```", "> ```\n[x]({evil})\n> ```", "```\ra\r```\r[x]({evil})\r```",
    "    ```\n[x]({evil})\n    ```", "```a`b\n[x]({evil})\n```",
])
def test_no_block_hides_a_link(text: str) -> None:
    assert f"]({HIDDEN})" not in shown(text.replace("{evil}", HIDDEN))


@pytest.mark.parametrize(("address", "stays"), [
    ("http://localhost:3000/api", True), ("http://localhost:${PORT}/api", True), ("https://api.example.com/v1", True),
    ("http://www.w3.org/2000/svg", True), ("http://127.0.0.1:8080", True), ("http://localhost", True),
    (EVIL, False), ("http://localhost@evil.io/", False), ("http://localhost:80@evil.io/", False),
    ("http://localhost%2eevil.io/", False), ("http://localhost.evil.io/", False), ("http://example.com.evil.io", False),
    ("http://localhost,evil.io/", False), ("http://notexample.com/", False), ("www.evil.io/x", False),
])
def test_only_addresses_of_nobody_stay_in_code(address: str, stays: bool) -> None:
    text = f"```js\nfetch('{address}')\n```"
    assert (shown(text) == text) is stays
    assert address not in shown(f"See {address} there.")


def test_a_text_for_elsewhere_has_no_code() -> None:
    text = "```html\n<script>run()</script>\n```"
    assert shown(text) == text
    assert "<script>" not in safe_text(text, GivenAddresses(context()))[0]


def test_a_sentence_may_speak_of_a_tag() -> None:
    assert shown("Put the <form> in a `<svg>`, a<b> or 2 <br> 3.") == "Put the form in a `svg`, a<b> or 2 <br> 3."
    assert shown('A <form action="x"> and <a <form> href=//evil.io>here</a>.') == "A  and here</a>."


def test_where_code_stands() -> None:
    text = "a `b` c\n\n```py\nd\n```\ne ``f ` g`` `{p1.total}`"
    assert [text[a:b] for a, b in code_in(text)] == ["`b`", "```py\nd\n```", "``f ` g``"]
    listed = "1. x\n\n   ```py\n   d\n   ```\n2. y"
    assert [listed[a:b] for a, b in shut_blocks(listed)] == ["   ```py\n   d\n   ```"]


PIECES = [
    *["```"] * 6, *["  ```"] * 3, "````", "   ```", "     ```", "\t```", "```js", "~~~", "- a", "- ```", "  b", "1. c",
    "   d", "> e", "> ```", "", "", " ", "\u00a0", "text", "    f", "<div>", "</div>", "- <!--", "-->", "<pre>",
    "[r]: {evil}", "[r]", "[x]({evil})", "  [x]({evil})", "![i]({evil})", "<img src={evil}>", "`a", "``", "---",
    "| a | b |", "|---|---|",
]


def test_what_a_reader_of_markdown_takes_for_a_link_is_never_kept_as_code() -> None:
    """Lines put together by chance, read by another reader of markdown than ours."""
    chance, reader = random.Random(7), MarkdownIt("commonmark").enable("table")
    for _ in range(4000):
        text = "\n".join(chance.choices(PIECES, k=chance.randint(3, 12))).replace("{evil}", HIDDEN)
        for token in _tokens(reader.parse(shown(text))):
            loads = token.content if token.type.startswith("html") else str(token.attrs)
            assert "evil" not in loads, text


def _tokens(tokens: list[Token]) -> Iterator[Token]:
    for token in tokens:
        yield token
        yield from _tokens(token.children or [])


@pytest.mark.parametrize(
    "text", ["**Demo data:** ten made-up users", "_Our data:_ see below", "**JavaScript:** one file"])
def test_a_label_in_bold_is_no_address(text: str) -> None:
    assert shown(text) == text


@pytest.mark.parametrize("text", ["data:text/html,hello", "javascript:alert(1)"])
def test_an_address_that_runs_is_still_taken_out(text: str) -> None:
    assert text not in shown(f"Open {text} now")
