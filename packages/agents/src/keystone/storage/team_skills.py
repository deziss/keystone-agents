"""Skills the team shares, in this process or in Postgres for every server that shares it. One that was deleted keeps
its row, empty, so that the last `revision` tells every server that something changed and no number is used twice."""

from __future__ import annotations

import re
from datetime import datetime
from typing import Any, Protocol

from pydantic import BaseModel, Field

from keystone.core.results import utcnow
from keystone.storage.database import Storage
from keystone.storage.shared import as_json, one_at_a_time

TEAM_NAME = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
"""What a team skill's name may be, as the Agent Skills rule has it (at most 64 characters, checked by the caller)."""


class TeamSkill(BaseModel):
    name: str
    """Its key: 1 to 64 of a-z, 0-9 and -, as the Agent Skills rule says."""
    when: str
    """When to use it: what an agent decides by."""
    text: str
    on: bool = True
    """Off: kept, and no agent is given it."""
    source: str | None = None
    """Where it came from, such as a GitHub address."""
    revision: int = 0
    """The number of its last change among those of all team skills; 0: it isn't kept yet."""
    created_at: datetime = Field(default_factory=utcnow)
    changed_at: datetime = Field(default_factory=utcnow)
    changed_by: str | None = None


class TeamSkillStore(Protocol):
    async def all(self) -> list[TeamSkill]:
        """By name, those that are off too."""
        ...

    async def put(self, skill: TeamSkill, *, based_on: int) -> TeamSkill | None:
        """Keep it as the next change; None when it was changed since `based_on` (0: it is new and the name is free)."""
        ...

    async def remove(self, name: str, revision: int) -> bool:
        """False when it was changed since that revision."""
        ...


class TeamSkillsHere:
    def __init__(self) -> None:
        self._skills: dict[str, TeamSkill] = {}
        self._revision = 0

    async def all(self) -> list[TeamSkill]:
        return sorted(self._skills.values(), key=lambda s: s.name)

    def _is_at(self, name: str, revision: int) -> bool:
        found = self._skills.get(name)
        return (found.revision if found else 0) == revision

    async def put(self, skill: TeamSkill, *, based_on: int) -> TeamSkill | None:
        if not self._is_at(skill.name, based_on):
            return None
        self._revision += 1
        kept = self._skills[skill.name] = skill.model_copy(update={"revision": self._revision})
        return kept

    async def remove(self, name: str, revision: int) -> bool:
        if not self._is_at(name, revision):
            return False
        if self._skills.pop(name, None) is not None:
            self._revision += 1
        return True


class LastingTeamSkills:
    def __init__(self, storage: Storage) -> None:
        self.storage = storage

    async def all(self) -> list[TeamSkill]:
        rows = await self.storage.rows("SELECT body, revision FROM keystone_team_skill WHERE body IS NOT NULL "
                                       "ORDER BY name")
        return [TeamSkill.model_validate(row["body"] | {"revision": row["revision"]}) for row in rows]

    async def _change(self, name: str, seen: int, body: dict[str, Any] | None) -> int | None:
        """The number of the change; None when another one came before it."""
        async with self.storage.connection() as conn, conn.transaction():
            await one_at_a_time(conn, "keystone_team_skill")
            now = await (await conn.execute(
                "SELECT coalesce(max(revision), 0) AS last, "
                "coalesce(max(revision) FILTER (WHERE name = %s AND body IS NOT NULL), 0) AS its "
                "FROM keystone_team_skill", (name,))).fetchone()
            if now["its"] != seen:
                return None
            revision = int(now["last"]) + 1
            await conn.execute(
                "INSERT INTO keystone_team_skill (name, revision, body) VALUES (%s, %s, %s) ON CONFLICT (name) "
                "DO UPDATE SET (revision, body) = (EXCLUDED.revision, EXCLUDED.body)",
                (name, revision, as_json(body) if body is not None else None))
            return revision

    async def put(self, skill: TeamSkill, *, based_on: int) -> TeamSkill | None:
        revision = await self._change(skill.name, based_on, skill.model_dump(mode="json"))
        return skill.model_copy(update={"revision": revision}) if revision is not None else None

    async def remove(self, name: str, revision: int) -> bool:
        return await self._change(name, revision, None) is not None
