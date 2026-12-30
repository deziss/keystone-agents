"""MCP servers that were added while the app runs. Somebody typed their address into a page, so what is asked there goes
to no link-local address and to none where a cloud keeps a machine's keys, whatever a name resolves to and wherever a
redirect leads. Private networks are allowed: one's own servers are there."""

from __future__ import annotations

from dataclasses import dataclass, field

import httpx

from keystone.core.http import NEVER, PRIVATE, GuardedTransport, public_address
from keystone.mcp.accepted import Definition
from keystone.mcp.config import McpServerConfig

WAITS = httpx.Timeout(30.0, read=300.0)


@dataclass(frozen=True)
class Running:
    """One of them, and the tools that somebody accepted as they were."""

    config: McpServerConfig
    accepted: dict[str, Definition] = field(default_factory=dict)


def checked_address(url: str) -> None:
    """Refuse an address that may not be asked, or whose name leads nowhere."""
    public_address(url, allow_networks=PRIVATE, never_networks=NEVER)


def guarded_client(headers: dict[str, str] | None = None, timeout: httpx.Timeout | None = None,
                   auth: httpx.Auth | None = None) -> httpx.AsyncClient:
    """The client for all that is said to such a server: each request is checked, and goes to the address checked."""
    transport = GuardedTransport(httpx.AsyncHTTPTransport(), PRIVATE, NEVER)
    return httpx.AsyncClient(headers=headers, timeout=timeout or WAITS, auth=auth, transport=transport)
