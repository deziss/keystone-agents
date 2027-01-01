"""Skills: how a person wants some work done, written once in their own words and followed by their agents when it
fits. An agent's own `skills:` are folders the project gives it; these are the person's. The team's shared skills
(`/skills/shared`) are written by the editors of agents, kept for every server that shares the database, and given to
each agent that names one by name, from the next question on."""

from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

from keystone.agents.library import team_names
from keystone.context.ranking import BM25, ranked, words
from keystone.core.check import named_by
from keystone.core.errors import KeystoneError, Location, NotFoundError, Problem, existing
from keystone.core.hashing import new_id
from keystone.core.principal import Principal
from keystone.core.project import settings_of
from keystone.core.results import utcnow
from keystone.core.run import RunContext
from keystone.core.specs import AgentSpec
from keystone.core.state import add_own_words
from keystone.skills.config import SkillsConfig
from keystone.skills.writing import Draft, drafted
from keystone.storage import (
    LastingSkills,
    LastingTeamSkills,
    Skill,
    SkillsHere,
    SkillStore,
    TeamSkill,
    TeamSkillsHere,
    TeamSkillStore,
)
from keystone.storage.shared import StoreInUse
from keystone.storage.team_skills import TEAM_NAME
from keystone.tools import SKILL, SKILL_TOOLS

if TYPE_CHECKING:
    from keystone.agents import Keystone

LONGEST = {"name": 80, "when": 300}
TEAM_WHEN = 1024
"""How long the `when` of a team skill may be: the Agent Skills rule."""
TEAM_SOURCE = 2_000
THERE = "skills"
"""The service with the person's skills that are on."""
READ = "skills_read"
"""The service with the names of those the run opened."""
TEAM = "team_skills"
"""The service with the team's skills that are on, by name, as the run began: only those that some agent names."""


class SkillError(KeystoneError):
    code = "skill.refused"


class TeamSkillConflict(KeystoneError):
    """The name is taken, or the skill was changed since the revision that was looked at."""

    code = "skill.conflict"


class Skills:
    def __init__(self, keystone: Keystone, config: SkillsConfig | Mapping[str, Any] | None = None, *,
                 store: SkillStore | None = None, team_store: TeamSkillStore | None = None) -> None:
        """`config`: the project's `skills:` section unless given."""
        from keystone.skills.tools import skill_tools

        self.keystone = keystone
        self.config, self.given = settings_of(SkillsConfig, "skills", keystone.project, config)
        self.store: StoreInUse[SkillStore] = StoreInUse(keystone, store, SkillsHere, LastingSkills)
        self.team: StoreInUse[TeamSkillStore] = StoreInUse(keystone, team_store, TeamSkillsHere, LastingTeamSkills)
        keystone.services["skills"] = self
        keystone.on_run.append(self._note)
        keystone.builder.notes_of_tools[SKILL] = self._told
        keystone.builder.notes.append(self._told_team)
        keystone.before_save.append(self._named)
        keystone.checks.append(self._named)
        for tool in skill_tools(self):
            keystone.builder.defined_tools.setdefault(tool.name, tool)
        keystone.builder.forget()

    def __bool__(self) -> bool:
        """Whether the project uses skills: it has the section, or an agent has the tool or names a team skill."""
        return self.keystone.features.skills and (self.given or self._followed() or bool(self._wanted()))

    def _followed(self) -> bool:
        return named_by(SKILL_TOOLS, self.keystone.agents)

    async def all(self, person: Principal) -> list[Skill]:
        return await (await self.store()).all(person.hashed_id())

    async def get(self, person: Principal, id: str) -> Skill:
        return existing(await (await self.store()).get(person.hashed_id(), id), f"skill '{id}'")

    async def add(self, person: Principal, name: str, when: str, text: str) -> Skill:
        made = Skill(id=new_id(), owner=person.hashed_id(),
                     **self.checked(name=name, when=when, text=text))
        await self._free(person, made.name)
        if not await (await self.store()).keep(made, most=self.config.most):
            raise SkillError(f"there are {self.config.most} skills already", fix="delete one first")
        return made

    async def change(self, person: Principal, id: str, *, on: bool | None = None, **changes: str | None) -> Skill:
        """Its `name`, `when` or `text`, or whether it is `on`. The next question reads it so."""
        kept: dict[str, Any] = self.checked(**{k: v for k, v in changes.items() if v is not None})
        if "name" in kept:
            await self._free(person, kept["name"], but=id)
        kept |= {"updated_at": utcnow()} | ({} if on is None else {"on": on})
        return existing(await (await self.store()).change(
            person.hashed_id(), id, lambda s: s.model_copy(update=kept)), f"skill '{id}'")

    async def delete(self, person: Principal, id: str) -> None:
        existing(await (await self.store()).delete(person.hashed_id(), id), f"skill '{id}'")

    async def draft(self, person: Principal, thread: str) -> Draft:
        """One written down from one of the person's chats (its stored thread). It is kept nowhere: they read it, change
        it and add it."""
        turns = [t for t in await self.keystone.turns(thread) if t.get("text")]
        if not turns:
            raise NotFoundError("there is no answered question in this chat")
        models = self.keystone.builder.models
        return await drafted(models, self.config.model, turns, most=self.config.chars, person=person.user_id)

    def checked(self, **said: str) -> dict[str, str]:
        kept = {k: v.strip() if k == "text" else " ".join(v.split()) for k, v in said.items()}
        for field, value in kept.items():
            if not value:
                raise SkillError(f"a skill needs its `{field}`")
            if len(value) > (most := LONGEST.get(field, self.config.chars)):
                raise SkillError(f"the `{field}` of a skill may have {most:,} characters, this has {len(value):,}")
        return kept

    async def _free(self, person: Principal, name: str, but: str | None = None) -> None:
        if any(s.name.casefold() == name.casefold() and s.id != but for s in await self.all(person)):
            raise SkillError(f"there is a skill “{name}” already", fix="change that one, or take another name")

    # the team's shared skills

    async def team_all(self) -> list[TeamSkill]:
        """By name, those that are off too."""
        return await (await self.team()).all()

    async def _team_one(self, name: str) -> TeamSkill:
        return existing(next((s for s in await self.team_all() if s.name == name), None), f"team skill '{name}'")

    def team_checked(self, *, name: str, when: str, text: str, source: str | None) -> dict[str, Any]:
        """What a team skill holds, as it is kept; a problem says why it can't be."""
        if not TEAM_NAME.fullmatch(name) or len(name) > 64:
            raise SkillError("a team skill's name has 1 to 64 small letters, digits and dashes, and neither begins nor "
                             "ends with a dash, nor has two together", fix="take another name")
        when, text = " ".join(when.split()), text.strip()
        for field, value, most in (("when", when, TEAM_WHEN), ("text", text, self.config.shared_chars)):
            if not value:
                raise SkillError(f"a skill needs its `{field}`")
            if len(value) > most:
                raise SkillError(f"the `{field}` of a team skill may have {most:,} characters, this has {len(value):,}")
        source = source.strip() if source else None
        if source and len(source) > TEAM_SOURCE:
            raise SkillError(f"the `source` of a team skill may have {TEAM_SOURCE:,} characters")
        return {"name": name, "when": when, "text": text, "source": source or None}

    async def team_add(self, person: Principal, name: str, when: str, text: str, *, on: bool = True,
                       source: str | None = None) -> TeamSkill:
        said = self.team_checked(name=name, when=when, text=text, source=source)
        shared = await self.team_all()
        if any(s.name == said["name"] for s in shared):
            raise self._taken(name)
        if len(shared) >= self.config.shared_most:
            raise SkillError(f"the team has {self.config.shared_most} skills already", fix="delete one first")
        made = TeamSkill(**said, on=on, changed_by=person.user_id)
        kept = await (await self.team()).put(made, based_on=0)
        if kept is None:
            raise self._taken(name)
        return kept

    async def team_change(self, person: Principal, name: str, *, revision: int, when: str | None = None,
                          text: str | None = None, on: bool | None = None, source: str | None = None,
                          source_given: bool = False) -> TeamSkill:
        """What is given changes; `source` is cleared by giving null, and only then. `revision`: as it was read."""
        before = await self._team_one(name)
        if before.revision != revision:
            raise self._changed(name)
        said = self.team_checked(name=name, when=before.when if when is None else when,
                                 text=before.text if text is None else text,
                                 source=source if source_given else before.source)
        updated = before.model_copy(update=said | {"on": before.on if on is None else on, "changed_at": utcnow(),
                                                   "changed_by": person.user_id})
        kept = await (await self.team()).put(updated, based_on=revision)
        if kept is None:
            raise self._changed(name)
        return kept

    async def team_delete(self, person: Principal, name: str, *, revision: int) -> None:
        before = await self._team_one(name)
        if before.revision != revision or not await (await self.team()).remove(name, revision):
            raise self._changed(name)

    @staticmethod
    def _taken(name: str) -> TeamSkillConflict:
        return TeamSkillConflict(f"there is a team skill “{name}” already", fix="change that one, or take another name")

    @staticmethod
    def _changed(name: str) -> TeamSkillConflict:
        return TeamSkillConflict(f"the team skill “{name}” was changed meanwhile", fix="read it again, then change it")

    async def _named(self, spec: AgentSpec) -> list[Problem]:
        """The team skills an agent names that are missing or off. Naming one that isn't there is refused. Where the
        agent names it already, somebody deleted it since: that is a warning, and the agent runs without it."""
        if not self.keystone.features.skills:
            return []
        builder = self.keystone.builder
        names = team_names(spec, builder.pack, builder.root)
        if not names:
            return []
        stored = {s.name: s for s in await self.team_all()}
        now = self.keystone.agents.get(spec.name)
        had = set(now.skills) if now is not None else set()
        where = Location(path=f"agents.{spec.name}.skills")
        found = []
        for name in names:
            if (skill := stored.get(name)) is None:
                gone = name in had
                found.append(Problem(
                    code="skills.unknown", severity="warning" if gone else "error", location=where,
                    message=f"{spec.name}: there is no skill '{name}'" + (", so it runs without it" if gone else ""),
                    fix="take it out of `skills:`" if gone else "name a skill of the pack, a folder with a SKILL.md, "
                                                                "or one the team shares"))
            elif not skill.on:
                found.append(Problem(code="skills.off", severity="warning", location=where,
                                     message=f"{spec.name}: the team skill '{name}' is off, so it runs without it",
                                     fix="turn it on, or take it out of `skills:`"))
        return found

    # a run

    def _wanted(self) -> set[str]:
        """The team skills that some agent of the project names."""
        builder = self.keystone.builder
        return {n for spec in self.keystone.agents.values() for n in team_names(spec, builder.pack, builder.root)}

    async def _note(self, ctx: RunContext) -> None:
        """The run knows the person's skills and the team's. One it opened before it moved to another server counts as
        opened. The team's are read now, so that a change made a moment ago is used by this question."""
        if not self.keystone.features.skills:
            return
        wanted = self._wanted()
        if not (self._followed() or wanted):
            return
        ctx.services[THERE] = there = [s for s in await self.all(ctx.principal) if s.on]
        for skill in there:
            if skill.name in (ctx.service(READ) or []):
                follow(ctx, skill)
        ctx.services[TEAM] = {s.name: s for s in await self.team_all() if s.on and s.name in wanted}

    def _told(self, ctx: RunContext, question: str, state: dict[str, Any]) -> str | None:
        """What stands after the question for an agent that can open them (a context provider)."""
        there: list[Skill] = ctx.service(THERE) or []
        if not there:
            return None
        shown = there
        if len(there) > self.config.shown:
            fits = ranked(BM25([words(f"{s.name} {s.when}") for s in there]).scores(words(question)))
            first = [*fits, *(i for i in range(len(there)) if i not in set(fits))]
            shown = [there[i] for i in sorted(first[:self.config.shown])]
        left = len(there) - len(shown)
        return "\n".join([
            f"The person wrote down how they want some work done. When one of these fits the question, open it with "
            f"`{SKILL}` before you begin, and follow it.", *(f"- {s.name}: {s.when}" for s in shown),
            *([f"({left} more that seem to fit less; when they name one, open it.)"] if left else [])])

    def _told_team(self, ctx: RunContext, question: str, state: dict[str, Any]) -> str | None:
        """The team's skills this agent names, told to it whether or not it names the tool: it has the tool for them.
        A person's own skill of the same name stands in its place, with what they say of it."""
        spec: AgentSpec | None = ctx.service("spec")
        team: dict[str, TeamSkill] = ctx.service(TEAM) or {}
        if spec is None or not team:
            return None
        own: dict[str, Skill] = {s.name.casefold(): s for s in ctx.service(THERE) or []}
        told = set(own) if SKILL in spec.tool_names() else set()  # those of the person stand in `_told` already
        shown = [own.get(n) or team[n] for n in spec.skills if n in team and n not in told]
        if not shown:
            return None
        return "\n".join([
            f"There are set ways of doing some work here. When one of these fits the question, open it with `{SKILL}` "
            "before you begin, and follow it.", *(f"- {s.name}: {s.when}" for s in shown)])


def follow(ctx: RunContext, skill: Skill) -> None:
    """The run follows it: its words count as the person's own, so a figure they set there is theirs to use."""
    add_own_words(ctx, skill.text)
    read = ctx.services.setdefault(READ, [])
    if skill.name not in read:
        read.append(skill.name)
