"""The sign-ins a person keeps on their computer that stands ready (`keep_sign_ins`): their cookies and site storage,
sealed by the server and kept on the host, outside every container. Each person's file is sealed with a key of its own
(the server's keys, HKDF-derived for that workspace and that person), so what is sealed for one person opens for no
other.

Not kept: sessionStorage, and what a page keeps in IndexedDB or caches. A person who never gave a place back has nothing
kept yet, and a place that ends without being given back keeps what it had as of its last save."""

from __future__ import annotations

import hashlib
import json
import logging
import os
from pathlib import Path
from typing import Any, Protocol

from keystone.core.errors import KeystoneError

log = logging.getLogger("keystone.computer")
MOST_BYTES = 2 * 1024 * 1024
"""What one person's sign-ins may take, before sealing: a file larger than this is not kept, and the last one stays."""


class Sealing(Protocol):
    """What seals and opens the text of a file: the server's `Sealer`, which keeps a key for each purpose."""

    def seal(self, text: str, purpose: str) -> str: ...

    def open(self, sealed: str, purpose: str) -> str: ...


class SignInsError(KeystoneError):
    code = "computer.sign_ins"


class SignIns:
    """The sign-ins of each person, one sealed file each, in `folder` (which lies on the host, not in a container)."""

    def __init__(self, folder: Path, sealer: Sealing, workspace: str) -> None:
        self.folder, self.sealer, self.workspace = folder, sealer, workspace

    def _name(self, person: str) -> Path:
        """The file of a person, as its hash stands in this workspace: the person's name is not on the disk."""
        return self.folder / f"{hashlib.sha256(f'{self.workspace}\n{person}'.encode()).hexdigest()[:40]}.sealed"

    def _purpose(self, person: str) -> str:
        return f"computer sign-ins {self.workspace} {person}"

    def load(self, person: str) -> dict[str, Any] | None:
        """What was kept for the person; None when nothing was. A file that the keys can't open stops the place from
        starting: it is not thrown away, so that it can still be opened with the right key."""
        there = self._name(person)
        if not there.exists():
            return None
        try:
            state: dict[str, Any] = json.loads(self.sealer.open(there.read_text("utf-8"), self._purpose(person)))
            return state
        except Exception as exc:
            raise SignInsError("the sign-ins kept for you can't be opened with the keys of this server",
                               fix="put back the key they were sealed with, under `connectors: keys:`") from exc

    def save(self, person: str, state: dict[str, Any]) -> bool:
        """Seal what the person's browser holds now. False: it is too big to keep, and the last one stays."""
        text = json.dumps(state, separators=(",", ":"))
        if len(text.encode()) > MOST_BYTES:
            log.warning("the sign-ins of a person are larger than %d bytes and were not kept", MOST_BYTES)
            return False
        self.folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        there = self._name(person)
        temporary = there.with_suffix(".tmp")
        sealed = self.sealer.seal(text, self._purpose(person)).encode()
        fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "wb") as file:
            file.write(sealed)
        os.replace(temporary, there)  # whole or not at all: a crash leaves the last one
        return True

    def forget(self, person: str) -> None:
        self._name(person).unlink(missing_ok=True)
