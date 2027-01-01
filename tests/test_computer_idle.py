"""A computer is stopped for being idle only when nothing is asked of it and the person has not got it in hand. A
request counts as use until it has ended, as it is the one that keeps the computer busy."""

import time
from pathlib import Path
from typing import Any

import pytest

from keystone.computer.computers import Computer, Computers
from keystone.computer.config import ComputerConfig
from keystone.computer.machine import Machine
from keystone.core.principal import Principal

ANA = Principal(user_id="ana")


class Busy(Machine):
    id = "busy"

    def __init__(self, gate: Any = None) -> None:
        self.gate = gate

    def start(self) -> None:
        pass

    def on_it(self, command: list[str], *, given: bool = False) -> list[str]:
        return command

    async def ask(self, what: str, *, seconds: float = 120, **fields: Any) -> dict[str, Any]:
        if self.gate is not None:
            await self.gate.wait()
        return {}


def setup(tmp_path: Path, machine: Machine, *, used_ago: float) -> tuple[Computers, Computer]:
    computers = Computers(ComputerConfig(idle_minutes=1), tmp_path)
    one = Computer("key", machine, None, ANA.hashed_id(), running=True)  # type: ignore[arg-type]
    one.used = time.monotonic() - used_ago
    computers._all[one.key] = one
    return computers, one


@pytest.mark.asyncio
async def test_a_computer_with_a_request_going_on_is_not_stopped_for_idle(tmp_path: Path) -> None:
    computers, one = setup(tmp_path, Busy(), used_ago=600)
    one.asking = 1
    stopped: list[Computer] = []

    async def stop(found: Computer) -> None:
        stopped.append(found)

    computers.stop = stop  # type: ignore[method-assign]
    await computers.stop_idle()
    assert stopped == []
    one.asking = 0
    await computers.stop_idle()
    assert stopped == [one]


@pytest.mark.asyncio
async def test_a_computer_the_person_has_in_hand_is_not_stopped_for_idle(tmp_path: Path) -> None:
    computers, one = setup(tmp_path, Busy(), used_ago=600)
    one.hand = "person"
    stopped: list[Computer] = []

    async def stop(found: Computer) -> None:
        stopped.append(found)

    computers.stop = stop  # type: ignore[method-assign]
    await computers.stop_idle()
    assert stopped == []


@pytest.mark.asyncio
async def test_a_request_renews_the_time_of_use_when_it_ends(tmp_path: Path) -> None:
    import asyncio

    gate = asyncio.Event()
    computers, one = setup(tmp_path, Busy(gate), used_ago=600)
    task = asyncio.create_task(one.ask("look"))
    await asyncio.sleep(0.01)
    one.used = time.monotonic() - 600  # as if the request had gone on for ten minutes without the computer being used
    gate.set()
    await task
    assert one.asking == 0
    assert time.monotonic() - one.used < 5  # renewed when it has ended
