"""A video is recorded on the computer and given to the caller in pieces, and then deleted there. One at a time for each
computer; nothing of a page is read from the recording folder except by its name."""

import base64
from pathlib import Path
from typing import Any

import pytest

from keystone.computer.computers import WATCH_S, Computers, Desk, Recording
from keystone.computer.config import ComputerConfig
from keystone.computer.image import recording
from keystone.computer.machine import ComputerRefusedError
from keystone.core.principal import Principal

ANA = Principal(user_id="ana")
NAME = "0123456789abcdef0123456789abcdef.webm"


def test_a_recording_is_read_in_pieces_and_deleted(tmp_path: Path) -> None:
    path = recording.new_file(tmp_path)
    assert path.parent == tmp_path / recording.FOLDER
    assert path.name.endswith(".webm")
    path.write_bytes(b"x" * (recording.PIECE + 10))
    assert len(recording.read_piece(tmp_path, path.name, 0)) == recording.PIECE
    assert recording.read_piece(tmp_path, path.name, recording.PIECE) == b"x" * 10
    assert recording.read_piece(tmp_path, path.name, recording.PIECE + 10) == b""
    recording.drop(tmp_path, path.name)
    assert not path.exists()
    assert recording.read_piece(tmp_path, path.name, 0) == b""  # deleted: it reads as empty, not as an error


@pytest.mark.parametrize("name", ["../profile/Cookies", "x.webm", "/etc/passwd", "a" * 32 + ".webm/../../x"])
def test_only_a_recording_name_is_read_or_deleted(tmp_path: Path, name: str) -> None:
    with pytest.raises(ValueError, match="no recording"):
        recording.read_piece(tmp_path, name, 0)
    with pytest.raises(ValueError, match="no recording"):
        recording.drop(tmp_path, name)


def test_the_place_is_emptied_of_recordings(tmp_path: Path) -> None:
    kept = [recording.new_file(tmp_path) for _ in range(2)]
    for path in kept:
        path.write_bytes(b"x")
    recording.wipe(tmp_path)
    assert not any(path.exists() for path in kept)
    recording.wipe(tmp_path)  # nothing there: no error


def test_every_reason_a_page_gives_is_told_in_words() -> None:
    for code in ("no video", "protected", "origin", "sound", "start", "format", "sign-in", "captcha", "failed"):
        assert recording.REASONS[code]


class FakeComputer:
    """What a `Desk` talks to: its `ask` answers from a table, as the hand would."""

    def __init__(self, answers: dict[str, Any]) -> None:
        self.answers, self.asked, self.recording = answers, [], False
        self.pieces = [b"first", b"second"]

    async def ask(self, what: str, **fields: Any) -> dict[str, Any]:
        self.asked.append((what, fields))
        if what == "read":
            return {"data": base64.b64encode(self.pieces.pop(0) if self.pieces else b"").decode()}
        return self.answers.get(what, {})


@pytest.mark.asyncio
async def test_a_watch_returns_the_recording_and_holds_the_place_meanwhile() -> None:
    computer = FakeComputer({"watch": {"name": NAME, "bytes": 10, "seconds": 59.9, "stopped": "time"}})
    desk = Desk(computer, "chat")  # type: ignore[arg-type]
    found = await desk.watch("https://example.com/video", 60)
    assert found == Recording(NAME, 10, 59.9, "time")
    assert computer.asked[0][0] == "watch"
    assert computer.asked[0][1]["length"] == 60
    assert computer.recording is False  # given back once it is done


@pytest.mark.asyncio
async def test_one_recording_at_a_time_for_a_computer() -> None:
    computer = FakeComputer({})
    computer.recording = True
    with pytest.raises(ComputerRefusedError):
        await Desk(computer, "chat").watch("https://example.com/video", 60)  # type: ignore[arg-type]
    assert not computer.asked


@pytest.mark.asyncio
async def test_a_recording_is_fetched_in_pieces_and_then_deleted_there() -> None:
    computer = FakeComputer({})
    got = [piece async for piece in Desk(computer, "chat").fetch(  # type: ignore[arg-type]
        Recording(NAME, 11, 1.0, "ended"))]
    assert got == [b"first", b"second"]
    assert [what for what, _ in computer.asked] == ["read", "read", "read", "drop"]
    assert computer.asked[-1][1] == {"name": NAME}


@pytest.mark.asyncio
async def test_a_recording_is_deleted_even_when_the_caller_stops_early() -> None:
    computer = FakeComputer({})
    pieces = Desk(computer, "chat").fetch(Recording(NAME, 11, 1.0, "ended"))  # type: ignore[arg-type]
    await pieces.__anext__()
    await pieces.aclose()
    assert computer.asked[-1][0] == "drop"


@pytest.mark.asyncio
async def test_the_length_and_the_closed_sites_are_refused_before_anything_starts(tmp_path: Path) -> None:
    computers = Computers(ComputerConfig(), tmp_path, blocked=["closed.example"])
    with pytest.raises(ComputerRefusedError):
        await computers.watch(ANA, None, "https://example.com/v", WATCH_S + 1)
    with pytest.raises(ComputerRefusedError):
        await computers.watch(ANA, None, "https://example.com/v", 0)
    with pytest.raises(ComputerRefusedError):
        await computers.watch(ANA, None, "https://www.closed.example/v", 60)


@pytest.mark.asyncio
async def test_stop_is_not_held_up_by_the_recording_on_the_desk() -> None:
    """A recording holds its desk for as long as it runs; Stop must get through meanwhile, to end it."""
    computer = FakeComputer({"watch_stop": {"running": True}})
    desk = Desk(computer, "chat")  # type: ignore[arg-type]
    async with desk.lock:
        assert await desk.stop_watch() is True
    assert computer.asked == [("watch_stop", {"who": "chat"})]


@pytest.mark.asyncio
async def test_a_recording_that_broke_is_told_as_broken_when_the_engine_gets_it() -> None:
    computer = FakeComputer({"watch": {"name": NAME, "bytes": 5, "seconds": 3.0, "stopped": "broken"}})
    found = await Desk(computer, "chat").watch("https://example.com/video", 60)  # type: ignore[arg-type]
    assert found.stopped == "broken"
