"""What a provider sends back is untrusted: an address is used only when it is https on one of the provider's hosts,
a redirect is not followed, the size is limited while it is read, and the type is taken from the first bytes, never
from the name."""

from __future__ import annotations

from collections.abc import Callable
from urllib.parse import urlsplit

import httpx

from keystone.core.http import client, read_within
from keystone.media.kinds import MediaError

FAMILY = {"picture": "picture", "video": "video", "voice": "audio", "music": "audio", "sound": "audio"}
"""The family of file each kind makes."""
TYPES: tuple[tuple[str, str, str, Callable[[bytes], bool]], ...] = (  # family, extension, media type, first bytes
    ("picture", "png", "image/png", lambda b: b[:8] == b"\x89PNG\r\n\x1a\n"),
    ("picture", "jpg", "image/jpeg", lambda b: b[:3] == b"\xff\xd8\xff"),
    ("picture", "webp", "image/webp", lambda b: b[:4] == b"RIFF" and b[8:12] == b"WEBP"),
    ("video", "mp4", "video/mp4", lambda b: b[4:8] == b"ftyp"),
    ("video", "webm", "video/webm", lambda b: b[:4] == b"\x1a\x45\xdf\xa3"),
    ("audio", "mp3", "audio/mpeg", lambda b: b[:3] == b"ID3" or b[:2] in (b"\xff\xfb", b"\xff\xf3", b"\xff\xf2")),
    ("audio", "wav", "audio/wav", lambda b: b[:4] == b"RIFF" and b[8:12] == b"WAVE"),
    ("audio", "ogg", "audio/ogg", lambda b: b[:4] == b"OggS"),
    ("audio", "flac", "audio/flac", lambda b: b[:4] == b"fLaC"),
)


def sniffed(data: bytes, kind: str) -> tuple[str, str]:
    """The extension and media type of what `data` is, when it is a file of `kind`'s family; refused otherwise."""
    for family, ext, media_type, is_it in TYPES:
        if family == FAMILY[kind] and is_it(data[:16]):
            return ext, media_type
    raise MediaError(f"the provider's file is not a {FAMILY[kind]} file this kind can keep")


def checked_address(url: str, hosts: list[str], *, scheme: str = "https") -> str:
    """The address, when it is https on one of `hosts` (or a subdomain of one); refused otherwise."""
    parts = urlsplit(url)
    host = (parts.hostname or "").lower()
    if parts.scheme != scheme or not any(host == h or host.endswith("." + h) for h in hosts):
        raise MediaError("the provider sent an address that is not its own, and it is not followed",
                         fix="tell the person; nothing was fetched from it")
    return url


async def fetched(url: str, hosts: list[str], most: int, *, transport: httpx.AsyncBaseTransport | None = None) -> bytes:
    """The bytes at `url`, when they are at most `most` long. Nothing is followed: a redirect is refused."""
    checked_address(url, hosts)
    async with client(timeout=120.0, retries=1, guard=transport is None, transport=transport, follow=False) as http, \
            http.stream("GET", url) as response:
        if response.status_code >= 300:
            raise MediaError(f"the result answered {response.status_code}, and redirects are not followed")
        data = await read_within(response, most)
    if data is None:
        raise MediaError(f"the result is larger than {most:,} bytes", fix="ask for a shorter or smaller one")
    return data
