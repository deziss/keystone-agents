"""MCP servers added while the app runs: in this process, or in Postgres for every server that shares it. Their headers
are kept sealed; what they are sealed with is not here."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Protocol

from pydantic import BaseModel, Field

from keystone.core.results import utcnow
from keystone.storage.database import Storage
from keystone.storage.shared import as_json, one_at_a_time


class McpServer(BaseModel):
    name: str
    revision: int = 0
    """The number of its last change among those of all servers; 0: it isn't kept yet."""
    settings: dict[str, Any] = Field(default_factory=dict)
    """As under `mcp:`, without its headers."""
    headers: list[str] = Field(default_factory=list)
    """Their names."""
    sealed: str | None = None
    """Their names and values, sealed."""
    accepted: dict[str, dict[str, Any]] = Field(default_factory=dict)
    """What somebody accepted of its tools, by name."""
    changed_at: datetime = Field(default_factory=utcnow)
    changed_by: str | None = None


class McpServerStore(Protocol):
    async def revision(self) -> int:
        """The number of the last change to any, a removal too. Asked before every question."""
        ...

    async def all(self) -> list[McpServer]: ...

    async def put(self, server: McpServer) -> McpServer | None:
        """Keep it, as the next change; None when it was changed since its `revision`."""
        ...

    async def remove(self, name: str, revision: int) -> bool:
        """False when it was changed since that revision."""
        ...


class McpServersHere:
    def __init__(self) -> None:
        self._servers: dict[str, McpServer] = {}
        self._revision = 0

    async def revision(self) -> int:
        return self._revision

    async def all(self) -> list[McpServer]:
        return sorted(self._servers.values(), key=lambda s: s.name)

    def _is_at(self, name: str, revision: int) -> bool:
        found = self._servers.get(name)
        return (found.revision if found else 0) == revision

    async def put(self, server: McpServer) -> McpServer | None:
        if not self._is_at(server.name, server.revision):
            return None
        self._revision += 1
        kept = self._servers[server.name] = server.model_copy(update={"revision": self._revision})
        return kept

    async def remove(self, name: str, revision: int) -> bool:
        if not self._is_at(name, revision):
            return False
        if self._servers.pop(name, None) is not None:
            self._revision += 1
        return True


class LastingMcpServers:
    def __init__(self, storage: Storage) -> None:
        self.storage = storage

    async def revision(self) -> int:
        (found,) = await self.storage.rows("SELECT coalesce(max(revision), 0) AS last FROM keystone_mcp_server")
        return int(found["last"])

    async def all(self) -> list[McpServer]:
        rows = await self.storage.rows("SELECT body, revision FROM keystone_mcp_server WHERE body IS NOT NULL "
                                       "ORDER BY name")
        return [McpServer.model_validate(row["body"] | {"revision": row["revision"]}) for row in rows]

    async def _change(self, name: str, seen: int, body: McpServer | None) -> int | None:
        """The number of the change; None when another one came before it."""
        async with self.storage.connection() as conn, conn.transaction():
            await one_at_a_time(conn, "keystone_mcp_server")
            now = await (await conn.execute(
                "SELECT coalesce(max(revision), 0) AS last, "
                "coalesce(max(revision) FILTER (WHERE name = %s AND body IS NOT NULL), 0) AS its "
                "FROM keystone_mcp_server", (name,))).fetchone()
            if now["its"] != seen:
                return None
            revision = int(now["last"]) + 1
            await conn.execute(
                "INSERT INTO keystone_mcp_server (name, revision, body) VALUES (%s, %s, %s) ON CONFLICT (name) "
                "DO UPDATE SET (revision, body) = (EXCLUDED.revision, EXCLUDED.body)",
                (name, revision, as_json(body) if body is not None else None))
            return revision

    async def put(self, server: McpServer) -> McpServer | None:
        revision = await self._change(server.name, server.revision, server)
        return server.model_copy(update={"revision": revision}) if revision is not None else None

    async def remove(self, name: str, revision: int) -> bool:
        return await self._change(name, revision, None) is not None
