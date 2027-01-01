"""What the browser records of a video: one WebM file in a folder of its own, read in pieces by the engine and deleted
once it has been fetched. Nothing here needs the browser, so the engine can test it; `browser.py` and `hand.py` use it.

Kept apart from the profile, which lies beside it: a file the engine asks for is found by its name only, never by a
path, so a request can't reach what the browser keeps (its sign-ins)."""

from __future__ import annotations

import os
import re
import uuid
from pathlib import Path

FOLDER = "recordings"
MOST_BYTES = 400 * 1024 * 1024
"""What one recording may take: the browser's disk is memory; half an hour at the bitrate below is about 380 MB."""
MOST_SECONDS = 1_800
VIDEO_BITS = 1_500_000
AUDIO_BITS = 128_000
PIECE = 4 * 1024 * 1024
"""What one read gives back; its base64 text still fits the line the hand answers on."""
NAME = re.compile(r"^[0-9a-f]{32}\.webm$")
MIME = "video/webm;codecs=vp8,opus"

REASONS = {
    "no video": "there is no video on this page",
    "protected": "the video is copy-protected (encrypted media): it can't be recorded, and nothing is done to get "
                 "round that",
    "origin": "the video comes from another site, which doesn't let its picture and sound be read: it can't be "
              "recorded",
    "sound": "the browser won't play the video with sound, even after a click on the page",
    "start": "the video did not start",
    "format": "the browser can't record WebM here",
    "sign-in": "the page asks for a sign-in: the person signs in by hand in the browser first",
    "captcha": "a captcha asks for a human there: the person has to do it",
    "failed": "the video stopped with an error, before anything was recorded",
    "stalled": "the video stood still for 30 seconds, before anything was recorded",
}
"""What an agent is told when a recording does not happen, by the reason the page gave."""


def folder(home: Path) -> Path:
    return home / FOLDER


def new_file(home: Path) -> Path:
    """A fresh name in the folder: the engine asks for it by that name alone."""
    there = folder(home)
    there.mkdir(parents=True, exist_ok=True)
    return there / f"{uuid.uuid4().hex}.webm"


def _path(home: Path, name: str) -> Path:
    if not NAME.fullmatch(name):
        raise ValueError(f"{name!r} is no recording")
    return folder(home) / name


def read_piece(home: Path, name: str, offset: int) -> bytes:
    """Up to `PIECE` bytes from `offset`; empty at the end. A file that is gone is empty too: it was deleted."""
    try:
        with _path(home, name).open("rb") as file:
            file.seek(offset)
            return file.read(PIECE)
    except FileNotFoundError:
        return b""


def drop(home: Path, name: str) -> None:
    """Delete a recording, once it has been fetched (or when it is not wanted)."""
    _path(home, name).unlink(missing_ok=True)


def wipe(home: Path) -> None:
    """Delete every recording, when the place is given back: nothing of one person stays for the next."""
    for left in folder(home).glob("*.webm") if folder(home).is_dir() else ():
        left.unlink(missing_ok=True)
    if os.path.isdir(folder(home)) and not any(folder(home).iterdir()):
        os.rmdir(folder(home))
