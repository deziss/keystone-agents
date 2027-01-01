"""The sign-ins a person keeps on their computer: sealed on the host, one file for each person, put into their next
place and taken out of it when it is given back. Nobody else's sign-ins are ever put in a place, even after a crash."""

import os
from pathlib import Path
from typing import Any

import pytest
from pydantic import SecretStr

from keystone.computer.computers import Computer, Computers
from keystone.computer.config import ComputerConfig
from keystone.computer.ready import ReadyMachine
from keystone.computer.signins import MOST_BYTES, SignIns, SignInsError
from keystone.connectors.sealing import Sealer
from keystone.core.errors import ConfigError
from keystone.core.principal import Principal

KEY = SecretStr("k" * 40)
ANA, BEN = Principal(user_id="ana"), Principal(user_id="ben")
STATE = {"cookies": [{"name": "session", "value": "s3cr3t-cookie", "domain": "example.com", "path": "/"}],
         "origins": [{"origin": "https://example.com", "localStorage": [{"name": "a", "value": "b"}]}]}


def signins(folder: Path, sealer: Sealer | None = None) -> SignIns:
    return SignIns(folder, sealer or Sealer([KEY]), "workspace-one")


def test_what_is_kept_is_sealed_and_comes_back_whole(tmp_path: Path) -> None:
    kept = signins(tmp_path / "kept")
    assert kept.save(ANA.hashed_id(), STATE)
    files = list((tmp_path / "kept").iterdir())
    assert len(files) == 1
    assert b"s3cr3t-cookie" not in files[0].read_bytes()  # sealed: the value is not on the disk
    assert ANA.user_id not in files[0].name
    assert ANA.hashed_id() not in files[0].name
    assert os.stat(files[0]).st_mode & 0o777 == 0o600
    assert kept.load(ANA.hashed_id()) == STATE


def test_nothing_kept_loads_as_nothing(tmp_path: Path) -> None:
    assert signins(tmp_path).load(ANA.hashed_id()) is None


def test_one_persons_sign_ins_open_for_no_one_else(tmp_path: Path) -> None:
    kept = signins(tmp_path)
    kept.save(ANA.hashed_id(), STATE)
    ana_file = kept._name(ANA.hashed_id())
    ben_file = kept._name(BEN.hashed_id())
    assert ana_file != ben_file
    ben_file.write_bytes(ana_file.read_bytes())  # as if the file had been put under another person's name
    with pytest.raises(SignInsError):
        kept.load(BEN.hashed_id())
    assert kept.load(ANA.hashed_id()) == STATE  # the other one is not thrown away


def test_another_workspace_opens_nothing(tmp_path: Path) -> None:
    here = signins(tmp_path)
    here.save(ANA.hashed_id(), STATE)
    other = SignIns(tmp_path, Sealer([KEY]), "workspace-two")
    other._name(ANA.hashed_id()).write_bytes(here._name(ANA.hashed_id()).read_bytes())  # put under the other workspace
    with pytest.raises(SignInsError):
        other.load(ANA.hashed_id())


def test_a_key_that_does_not_open_them_stops_the_place(tmp_path: Path) -> None:
    signins(tmp_path).save(ANA.hashed_id(), STATE)
    other_key = signins(tmp_path, Sealer([SecretStr("j" * 40)]))
    with pytest.raises(SignInsError):
        other_key.load(ANA.hashed_id())
    assert other_key._name(ANA.hashed_id()).exists()  # kept, so that the right key can still open it


def test_too_large_is_not_kept_and_the_last_one_stays(tmp_path: Path) -> None:
    kept = signins(tmp_path)
    kept.save(ANA.hashed_id(), STATE)
    big = {"cookies": [{"name": "x", "value": "y" * MOST_BYTES}]}
    assert kept.save(ANA.hashed_id(), big) is False
    assert kept.load(ANA.hashed_id()) == STATE


def test_forgetting_removes_them(tmp_path: Path) -> None:
    kept = signins(tmp_path)
    kept.save(ANA.hashed_id(), STATE)
    kept.forget(ANA.hashed_id())
    assert kept.load(ANA.hashed_id()) is None
    kept.forget(ANA.hashed_id())  # nothing there: no error


def test_the_keep_flag_needs_connectors_keys_and_a_ready_machine() -> None:
    with pytest.raises(ValueError, match="machine: ready"):
        ComputerConfig(machine="docker", keep_sign_ins=True)
    with pytest.raises(ValueError, match="machine: ready"):
        ComputerConfig(machine="ssh", ssh={"servers": ["host"]}, keep_sign_ins=True)


class Place(ReadyMachine):
    """A ready machine whose answers are written here: what the hand would say."""

    def __init__(self, owner: str, config: ComputerConfig, folder: Path) -> None:
        super().__init__(owner, config, folder)
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.answers: dict[str, dict[str, Any]] = {}
        self.stopped = False

    async def ask(self, what: str, *, seconds: float = 120, **fields: Any) -> dict[str, Any]:
        self.calls.append((what, fields))
        return self.answers.get(what, {})

    def stop(self) -> None:
        self.stopped = True


def place_of(tmp_path: Path, computers: Computers, person: Principal) -> tuple[Computer, Place]:
    config = computers.config
    place = Place(person.hashed_id(), config, tmp_path / "folder")
    one = Computer("key", place, None, person.hashed_id(), keeps=True, running=True)  # type: ignore[arg-type]
    return one, place


def computers_with_keys(tmp_path: Path) -> Computers:
    found = Computers(ComputerConfig(machine="ready", keep_sign_ins=True), tmp_path / "project")
    found.use_sealer(Sealer([KEY]))
    return found


@pytest.mark.asyncio
async def test_a_person_gets_their_sign_ins_in_the_place_before_its_browser_starts(tmp_path: Path) -> None:
    found = computers_with_keys(tmp_path)
    found.signins.save(ANA.hashed_id(), STATE)  # type: ignore[union-attr]
    one, place = place_of(tmp_path, found, ANA)
    await found._put(one)
    assert place.calls == [("signins_put", {"state": STATE})]


@pytest.mark.asyncio
async def test_given_back_they_are_kept_and_taken_out_of_the_place(tmp_path: Path) -> None:
    found = computers_with_keys(tmp_path)
    one, place = place_of(tmp_path, found, ANA)
    place.answers = {"signins_get": {"state": STATE}, "signins_wipe": {"wiped": True}}
    await found.stop(one)
    assert [what for what, _ in place.calls] == ["signins_get", "signins_wipe"]
    assert found.signins.load(ANA.hashed_id()) == STATE  # type: ignore[union-attr]
    assert place.stopped


@pytest.mark.asyncio
async def test_a_wipe_that_is_not_confirmed_is_reported_and_the_place_still_ends(tmp_path: Path) -> None:
    found = computers_with_keys(tmp_path)
    one, place = place_of(tmp_path, found, ANA)
    place.answers = {"signins_get": {"state": None}, "signins_wipe": {"wiped": False}}
    assert await found._wipe(one) is False
    await found.stop(one)
    assert place.stopped


@pytest.mark.asyncio
async def test_a_place_that_cannot_take_the_sign_ins_ends_and_gives_nothing(tmp_path: Path) -> None:
    found = computers_with_keys(tmp_path)
    found.signins.save(ANA.hashed_id(), STATE)  # type: ignore[union-attr]
    one, place = place_of(tmp_path, found, ANA)

    async def refused(what: str, **fields: Any) -> dict[str, Any]:
        raise RuntimeError("the browser is running already")

    place.ask = refused  # type: ignore[method-assign]
    with pytest.raises(RuntimeError):
        await found._put(one)
    assert place.stopped


@pytest.mark.asyncio
async def test_forgetting_a_person_removes_what_is_kept_and_wipes_their_running_place(tmp_path: Path) -> None:
    found = computers_with_keys(tmp_path)
    found.signins.save(ANA.hashed_id(), STATE)  # type: ignore[union-attr]
    one, place = place_of(tmp_path, found, ANA)
    place.answers = {"signins_wipe": {"wiped": True}}
    found._all[one.key] = one
    await found.forget_sign_ins(ANA)
    assert found.signins.load(ANA.hashed_id()) is None  # type: ignore[union-attr]
    assert [what for what, _ in place.calls] == ["signins_wipe"]


@pytest.mark.asyncio
async def test_taking_a_computer_away_deletes_what_is_kept(tmp_path: Path) -> None:
    found = computers_with_keys(tmp_path)
    for who in (ANA, BEN):
        found.signins.save(who.hashed_id(), STATE)  # type: ignore[union-attr]
    one, _ = place_of(tmp_path, found, ANA)
    found._all[one.key] = one
    await found.remove(ANA)
    assert found.signins.load(ANA.hashed_id()) is None  # type: ignore[union-attr]
    assert found.signins.load(BEN.hashed_id()) == STATE  # type: ignore[union-attr]


@pytest.mark.asyncio
async def test_a_place_without_keys_refuses_to_start_when_sign_ins_are_kept(tmp_path: Path) -> None:
    found = Computers(ComputerConfig(machine="ready", keep_sign_ins=True), tmp_path / "project")
    with pytest.raises(ConfigError):
        await found.ready(ANA, None)
