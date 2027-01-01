"""Skills over HTTP, for their person: `GET/POST /skills`, `GET/PATCH/DELETE /skills/{id}`, and
`POST /threads/{thread_id}/skill`, which writes one down from a chat for them to read and add. The team's shared ones:
`GET /skills/shared` for whoever may use skills, and `POST`, `PATCH` and `DELETE` for the editors of agents. Those
routes are registered before `/skills/{id}`, so that `shared` is not taken for an id."""

from __future__ import annotations

from typing import TYPE_CHECKING, Annotated, Any

from fastapi import Depends, FastAPI
from pydantic import BaseModel

from keystone.core.principal import Principal
from keystone.server.capabilities import AGENT_EDITING, SKILLS, requires
from keystone.server.chats import Chats
from keystone.server.errors import refuse_with
from keystone.skills import Draft, SkillError, Skills, TeamSkillConflict
from keystone.storage import Skill, TeamSkill

if TYPE_CHECKING:
    from keystone.agents import Keystone

Person = Annotated[Principal, Depends(requires(SKILLS))]
Editor = Annotated[Principal, Depends(requires(AGENT_EDITING))]


class TeamAdd(BaseModel):
    name: str
    when: str
    text: str
    on: bool = True
    source: str | None = None


class TeamChanged(BaseModel):
    when: str | None = None
    text: str | None = None
    on: bool | None = None
    source: str | None = None
    revision: int
    """The `revision` it was read at: one changed since is refused."""


class Changed(BaseModel):
    name: str | None = None
    when: str | None = None
    text: str | None = None
    on: bool | None = None


def _shown(skill: Skill) -> dict[str, Any]:
    return skill.model_dump(mode="json", exclude={"owner"})


def _team_shown(skill: TeamSkill) -> dict[str, Any]:
    return skill.model_dump(mode="json")


def skill_routes(app: FastAPI, keystone: Keystone, chats: Chats) -> None:
    """`Skills` made for the Keystone before are used."""
    skills: Skills = keystone.service("skills", Skills)
    refuse_with(app, 422, SkillError)
    refuse_with(app, 409, TeamSkillConflict)

    @app.get("/skills")
    async def listed(person: Person) -> dict[str, Any]:
        """By name, those that are off too."""
        return {"skills": [_shown(s) for s in await skills.all(person)]}

    @app.post("/skills")
    async def add(body: Draft, person: Person) -> dict[str, Any]:
        return _shown(await skills.add(person, body.name, body.when, body.text))

    @app.get("/skills/shared")
    async def team_listed(_: Person) -> dict[str, Any]:
        """By name, those that are off too."""
        return {"skills": [_team_shown(s) for s in await skills.team_all()]}

    @app.post("/skills/shared")
    async def team_add(body: TeamAdd, person: Editor) -> dict[str, Any]:
        """Share one with the team: the agents that name it by `skills:` use it from their next question on."""
        made = await skills.team_add(person, body.name, body.when, body.text, on=body.on, source=body.source)
        return _team_shown(made)

    @app.patch("/skills/shared/{name}")
    async def team_change(name: str, body: TeamChanged, person: Editor) -> dict[str, Any]:
        changed = await skills.team_change(person, name, revision=body.revision, when=body.when, text=body.text,
                                           on=body.on, source=body.source,
                                           source_given="source" in body.model_fields_set)
        return _team_shown(changed)

    @app.delete("/skills/shared/{name}")
    async def team_delete(name: str, person: Editor, revision: int) -> dict[str, bool]:
        await skills.team_delete(person, name, revision=revision)
        return {"deleted": True}

    @app.post("/threads/{thread_id}/skill")
    async def from_chat(thread_id: str, person: Person) -> Draft:
        """How the work in this chat was done, as a skill to read, change and add. It is not kept yet."""
        return await skills.draft(person, (await chats.one(person, thread_id)).thread)

    @app.get("/skills/{id}")
    async def one(id: str, person: Person) -> dict[str, Any]:
        return _shown(await skills.get(person, id))

    @app.patch("/skills/{id}")
    async def change(id: str, body: Changed, person: Person) -> dict[str, Any]:
        return _shown(await skills.change(person, id, **body.model_dump()))

    @app.delete("/skills/{id}")
    async def delete(id: str, person: Person) -> dict[str, bool]:
        await skills.delete(person, id)
        return {"deleted": True}
