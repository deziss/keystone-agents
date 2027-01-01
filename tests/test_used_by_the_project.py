"""A feature that the project's own code makes use of, where no agent does (`Keystone.uses`)."""

from pathlib import Path

import httpx

from keystone.agents import Keystone
from keystone.core.specs import Worker
from keystone.models.scripted import ScriptedChatModel
from keystone.server import create_app
from keystone.server.config import ServerConfig


async def asked(keystone: Keystone) -> tuple[bool, int]:
    """Whether the computer stands as on, and what its route answers."""
    app = create_app(keystone, ServerConfig.model_validate({"title_model": "off"}))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://here") as http:
        told = {c["id"]: c["on"] for c in (await http.get("/capabilities")).json()}
        assert not told["browser"]  # no agent got a browser by this
        return told["computer"], (await http.get("/computer")).status_code


async def test_the_computer_opens_to_people_when_the_project_says_it_uses_it(tmp_path: Path) -> None:
    keystone = Keystone([Worker(name="clerk", description="d", report="text")],
                        models={"main": ScriptedChatModel(script=[])}, root=tmp_path)
    assert await asked(keystone) == (False, 403)
    keystone.uses.add("computer")
    assert await asked(keystone) == (True, 200)
