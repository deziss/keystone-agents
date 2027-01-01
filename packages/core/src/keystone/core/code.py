"""Code in a text: what stands between three backticks, or in a pair of them in a sentence. Braces, numbers and tags
are its own there. So only a reference that names a held result is filled in, and the rest stays letter for letter."""

from __future__ import annotations

import re
from collections.abc import Callable

from keystone.core.references import REFERENCE

_BLOCK = re.compile(r"^(?P<lead>[ \t>]*(?:(?:[-*+]|\d+[.)])[ \t]+)*)(?P<ticks>`{3,}|~{3,})[^\n]*\n"
                    r"(?:.*?^[ \t>]*(?P=ticks)[`~]*[ \t]*$|.*)", re.MULTILINE | re.DOTALL)
"""A block from its first line to its last, or to the end of the text where it is never closed."""
_INLINE = re.compile(r"(?<!`)(?P<ticks>`{1,2})(?!`)(?:(?!\n[ \t]*\n).)+?(?<!`)(?P=ticks)(?!`)", re.DOTALL)
_OPENS = re.compile(r"(?P<indent> {0,3})(?P<ticks>`{3,})[^`]*")
_TAG_FIRST = re.compile(r"[ \t>]*(?:(?:[-*+]|\d+[.)])[ \t]*)*<[a-z!?/]", re.IGNORECASE)

Span = tuple[int, int]


def blocks_in(text: str) -> list[Span]:
    """Where the blocks of code stand, as a reader takes them."""
    return [m.span() for m in _BLOCK.finditer(text)] if "```" in text or "~~~" in text else []


def code_in(text: str) -> list[Span]:
    """Where code stands, in blocks and within sentences. A reference alone between backticks is a reference."""
    if "`" not in text and "~~~" not in text:
        return []
    spans, at = [], 0
    for start, end in [*blocks_in(text), (len(text), len(text))]:
        spans += [(at + m.start(), at + m.end()) for m in _INLINE.finditer(text[at:start])
                  if not REFERENCE.fullmatch(m[0].strip("` "))]
        if start < end:
            spans.append((start, end))
        at = end
    return spans


def within(at: int, spans: list[Span]) -> bool:
    return any(a <= at < b for a, b in spans)


def by_part(text: str, spans: list[Span], prose: Callable[[str], str],
            code: Callable[[str], str] = lambda part: part) -> str:
    """`text` with `prose` applied between the spans, and `code` within them."""
    shown, at = [], 0
    for start, end in spans:
        shown += [prose(text[at:start]), code(text[start:end])]
        at = end
    return "".join([*shown, prose(text[at:])])


def shut_blocks(text: str) -> list[Span]:
    """The blocks of code that every reader of markdown shows as code, whatever stands around them: nothing in them can
    become a link, an image or a tag. None at all where that isn't certain: a fence that isn't closed or stands deeper,
    a line that leaves the list its fence is in, a tag before which markdown may not be read at all."""
    if "```" not in text or "~~~" in text or "\r" in text:
        return []
    spans: list[Span] = []
    opened: tuple[int, int, str] | None = None  # where the block begins, its indent and its ticks
    at = 0
    for line in text.split("\n"):
        end = at + len(line)
        if opened is None:
            if (fence := _OPENS.fullmatch(line)) is not None:
                opened = at, len(fence["indent"]), fence["ticks"]
            elif "```" in line or _TAG_FIRST.match(line):
                return []
        else:
            start, indent, ticks = opened
            own, said = len(line) - len(line.lstrip(" ")), line.strip(" \t")
            if said and own < indent:
                return []
            if len(said) >= len(ticks) and not said.strip("`"):
                if own > 3 or line[own] == "\t":  # it ends the block in a list and not elsewhere
                    return []
                spans.append((start, end))
                opened = None
        at = end + 1
    return [] if opened is not None else spans
