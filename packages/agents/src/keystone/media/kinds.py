"""The kinds of media and how each of our fields is named by the providers. Ours are the same for every provider; what
a model takes by another name is mapped here, and a `fields:` setting of a kind overrides it for one model."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from keystone.core.errors import KeystoneError

KINDS = ("picture", "video", "voice", "music", "sound")
FAL = {
    "picture": {"prompt": "prompt", "shape": "aspect_ratio", "size": "resolution", "from_picture": "image_urls"},
    "video": {"prompt": "prompt", "shape": "aspect_ratio", "size": "resolution", "seconds": "duration",
              "from_picture": "start_image_url"},
    "voice": {"prompt": "text", "voice": "voice", "language": "language_code"},
    "music": {"prompt": "prompt", "seconds": "music_length_ms"},
    "sound": {"prompt": "text", "seconds": "duration_seconds"},
}
"""Ours to fal's names, for the models the brief names. A different model is given `fields:` in its kind."""
OPENAI = {"voice": {"prompt": "input", "voice": "voice"}}
"""Ours to an OpenAI-compatible speech server's names."""
RESULT = {"picture": ("images", 0, "url"), "video": ("video", "url"), "voice": ("audio", "url"),
          "music": ("audio", "url"), "sound": ("audio", "url")}
"""Where a fal answer keeps the file's address, by kind."""
SHAPES = ("1:1", "4:3", "3:4", "16:9", "9:16", "21:9")
SIZES = {"picture": ("1K", "2K", "4K"), "video": ("720p", "1080p", "4k")}
PRICE_FIELDS = ("shape", "size", "seconds")
"""What a price estimate may be given: the fields that set the price. Never the words, nor a picture."""
WORDS = 20_000
"""Longest prompt or text, in characters."""


class MediaError(KeystoneError):
    code = "media.refused"


@dataclass
class Plan:
    """One checked request: what is asked of which model, and what the person is shown before it is sent."""

    kind: str
    provider: str
    model: str
    title: str
    prompt: str
    input: dict[str, Any] = field(default_factory=dict)
    """The provider's fields, as the model names them."""
    price_input: dict[str, Any] = field(default_factory=dict)
    shown: dict[str, str] = field(default_factory=dict)
    """What the person is shown of the request, by its name in words: shape, size, length, voice, from a picture."""
    revises: str | None = None
    """The id of the artifact that this one is made instead of."""


def names_of(kind: str, provider_kind: str, overrides: dict[str, str]) -> dict[str, str]:
    """Our field names to this model's, for one kind: the provider's defaults, with the kind's `fields:` on top."""
    table = (OPENAI if provider_kind == "openai" else FAL).get(kind, {})
    return {**table, **overrides}


def converted(field_name: str, seconds: int) -> int | float:
    """A length in seconds in the unit the model names: `music_length_ms` is milliseconds, the rest seconds."""
    return seconds * 1000 if field_name.endswith("_ms") else seconds


def check_against(schema: dict[str, Any] | None, fields: dict[str, Any]) -> None:
    """What a model's own input schema says of these fields: a field it doesn't take, or a value not among its choices,
    is refused before anybody is asked. Without a schema there is nothing to check."""
    if not schema:
        return
    known = schema.get("properties") or {}
    for name, value in fields.items():
        if name not in known:
            raise MediaError(f"this model does not take '{name}'", fix=f"it takes: {', '.join(sorted(known)[:20])}")
        choices = known[name].get("enum")
        if choices is not None and value not in choices:
            raise MediaError(f"'{value}' is not a choice of '{name}' for this model",
                             fix=f"the choices are: {', '.join(map(str, choices))}")
        least, most = known[name].get("minimum"), known[name].get("maximum")
        if isinstance(value, int | float) and ((least is not None and value < least)
                                               or (most is not None and value > most)):
            raise MediaError(f"{value} is out of range for '{name}' of this model",
                             fix=f"it takes {least if least is not None else 'anything'} to "
                                 f"{most if most is not None else 'anything'}")


NAME = "make_media"
MEDIA_TOOLS = frozenset({NAME})
"""Tools the `media` feature switch takes away; the tool is given only where a kind of media can be made."""
JOB = "media_job"
"""The held record of a request sent to a provider: its state, and the job's addresses. Never a key."""
