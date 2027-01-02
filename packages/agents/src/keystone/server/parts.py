"""What an agent written over HTTP may name (`GET /agents/parts`): the models, tools, MCP servers, skills, collections
and members of the project, so that an editor offers them instead of asking for names. What else a draft may hold is in
`keystone.server.drafts`."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Iterator
from pathlib import Path
from typing import TYPE_CHECKING, Any

import yaml
from fastapi import FastAPI
from langchain_core.tools import BaseTool

from keystone.agents.toolset import FEATURE_TOOLS, SWITCHED
from keystone.core.check import flatten
from keystone.core.errors import KeystoneError
from keystone.core.specparts import McpBinding
from keystone.core.specs import Worker
from keystone.core.tooling import meta_of, writes
from keystone.server.specs import Editor
from keystone.skills import Skills
from keystone.tools import TOOLS

if TYPE_CHECKING:
    from keystone.agents import Keystone

log = logging.getLogger("keystone.server")
FRONT = "---"


def part_routes(app: FastAPI, keystone: Keystone) -> None:
    told: dict[frozenset[str], list[dict[str, Any]]] = {}
    one = asyncio.Lock()

    async def tools() -> list[dict[str, Any]]:
        """Building every tool takes about a second of work, and they change only when another one is defined."""
        async with one:
            defined = frozenset(keystone.builder.defined_tools)
            if defined not in told:
                found = await asyncio.to_thread(_tools, keystone)
                told.clear()
                told[defined] = found
            return told[defined]

    @app.get("/agents/parts")
    async def parts(_: Editor) -> dict[str, Any]:
        """Only what there is: a tool of a feature that is off or not set up is left out."""
        return {"models": _models(keystone), "tools": await tools(),
                "mcp": [await _served(keystone, binding) for binding in bindings(keystone)],
                "skills": [*_skills(keystone), *await _team_skills(keystone)],
                "collections": _collections(keystone), "members": _members(keystone)}


def _models(keystone: Keystone) -> dict[str, Any]:
    """`default`: the model of an agent that names none."""
    return {"names": keystone.models.names(), "default": getattr(keystone.models, "default", None)}


def shown_tool(tool: BaseTool) -> dict[str, Any]:
    return {"name": tool.name, "description": tool.description, "writes": writes(tool),
            "approval": meta_of(tool).approval == "required"}


def _tools(keystone: Keystone) -> list[dict[str, Any]]:
    """Each tool as an agent that names it, and nothing else, would have it."""
    builder = keystone.builder
    features = {name: feature for feature, names in SWITCHED.items() for name in names}

    def has(*names: str) -> list[BaseTool]:
        return builder.tools_for(Worker(name="parts", description="has these tools", tools=list(names)))

    always = {t.name for t in has()}
    found = []
    for name in sorted({*TOOLS.names(), *FEATURE_TOOLS, *builder.defined_tools}):
        try:
            brought = [t for t in has(name) if t.name == name or t.name not in always]
        except Exception as exc:  # one that needs settings, which only the project's files can give it
            log.debug("the tool '%s' can't be named alone: %s", name, exc)
            continue
        if brought:
            first = next((t for t in brought if t.name == name), brought[0])
            found.append(shown_tool(first) | {"name": name, "feature": features.get(name)})
    return found


def bindings(keystone: Keystone) -> Iterator[McpBinding]:
    """Each MCP server with scopes that a draft may ask of it: those the files' own agents use, and
    the servers added while the app runs."""
    seen = set()
    for spec in flatten(keystone.registry.files.values()).values():
        for one in spec.servers:
            if (key := keystone.mcp.key(one)) not in seen:
                seen.add(key)
                yield McpBinding(server=one.server, scopes=sorted(one.scopes))
    yield from (McpBinding(server=name) for name in sorted(keystone.mcp.running))


async def _served(keystone: Keystone, binding: McpBinding) -> dict[str, Any]:
    """A server's tools as agents have them; `problem` says why there are none."""
    tools: list[BaseTool] = []
    problem = None
    try:
        await keystone.mcp.prepare([binding])
        tools = keystone.mcp.tools(binding)
        away = keystone.mcp.away.errors.get(keystone.mcp.key(binding))
        problem = away.message if away is not None else None
    except KeystoneError as exc:
        problem = exc.message
    source = "running" if binding.server in keystone.mcp.running else "files"
    return {"server": binding.server, "source": source, "scopes": binding.scopes,
            "tools": [shown_tool(t) for t in tools], "problem": problem}


def _skills(keystone: Keystone) -> list[dict[str, Any]]:
    folders = keystone.pack.skills if keystone.pack is not None else []
    return [{"name": folder.name, "description": _about(folder), "source": "files", "on": True} for folder in folders]


async def _team_skills(keystone: Keystone) -> list[dict[str, Any]]:
    """The team's shared skills, those that are off too: `on` tells whether an agent is given them."""
    if not keystone.features.skills:
        return []
    skills = keystone.service("skills", Skills)
    return [{"name": s.name, "description": s.when, "source": "shared", "on": s.on} for s in await skills.team_all()]


def _about(folder: Path) -> str:
    """The `description` at the head of a skill's SKILL.md."""
    try:
        _, head, _ = (folder / "SKILL.md").read_text(encoding="utf-8").split(FRONT, 2)
        return str((yaml.safe_load(head) or {}).get("description") or "")
    except (OSError, ValueError, AttributeError, yaml.YAMLError):
        return ""


def _collections(keystone: Keystone) -> list[dict[str, str]]:
    knowledge = keystone.knowledge
    return [{"name": name, "about": knowledge.config[name].about} for name in knowledge]


def _members(keystone: Keystone) -> list[dict[str, str]]:
    """Every agent: any may be in another's team."""
    return [{"name": name, "label": keystone.label(name), "description": spec.description, "kind": spec.kind}
            for name, spec in sorted(keystone.agents.items())]
