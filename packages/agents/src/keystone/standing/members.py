"""Whom in an agent's team code can hold back from acting while nobody is there, or while something is tried out."""

from __future__ import annotations

from collections.abc import Mapping

from keystone.core.check import team
from keystone.core.specs import AgentSpec, GraphSpec, RemoteSpec


def free_members(entry: str, agents: Mapping[str, AgentSpec]) -> list[str]:
    """Who in an agent's team can't be kept from acting: their graphs are not made here."""
    return [s.name for s in team(entry, dict(agents)) if isinstance(s, GraphSpec | RemoteSpec)]
