"""Plug-in registry with per-plug-in read/write approval stored in SQLite."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Awaitable, Callable

from ..core.approval import ActionSpec, ApprovalGate, Risk
from ..core.db import Database
from ..timeutil import iso, utcnow

ToolHandler = Callable[[dict[str, Any]], "Awaitable[str] | str"]


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    input_schema: dict
    handler: ToolHandler | None
    write: bool = False   # write tools need write approval and a per-call approval
    validate: Callable[[dict[str, Any]], None] | None = None   # raise to refuse before asking
    summarize: Callable[[dict[str, Any]], str] | None = None   # text shown in the approval request
    server_tool: dict | None = None   # an API-side tool (e.g. web search); sent as-is, no handler


@dataclass(frozen=True)
class PluginManifest:
    name: str
    description: str
    tools: tuple[ToolSpec, ...] = field(default_factory=tuple)
    agents: tuple[str, ...] = ()   # workers allowed to use the tools; empty = all


@dataclass(frozen=True)
class PluginStatus:
    name: str
    description: str
    read_approved: bool
    write_approved: bool
    read_tools: int
    write_tools: int


class PluginError(Exception):
    pass


class PluginRegistry:
    def __init__(self, db: Database, approvals: ApprovalGate,
                 now: Callable[[], datetime] = utcnow) -> None:
        self.db = db
        self.approvals = approvals
        self._now = now
        self._plugins: dict[str, PluginManifest] = {}

    def register(self, manifest: PluginManifest) -> None:
        """Make a plug-in known. It stays disabled until approved."""
        if manifest.name in self._plugins:
            raise PluginError(f"plug-in {manifest.name!r} already registered")
        self._plugins[manifest.name] = manifest
        for tool in manifest.tools:
            if tool.write:
                self.approvals.register(ActionSpec(
                    name=self.action_name(manifest.name, tool.name),
                    risk=Risk.OUTWARD,
                    description=tool.description,
                    handler=tool.handler,
                ))

    @staticmethod
    def action_name(plugin: str, tool: str) -> str:
        return f"plugin.{plugin}.{tool}"

    def _flags(self, name: str) -> tuple[bool, bool]:
        row = self.db.query_one("SELECT read_approved, write_approved FROM plugins WHERE name = ?", (name,))
        return (bool(row["read_approved"]), bool(row["write_approved"])) if row else (False, False)

    def is_approved(self, name: str, level: str = "read") -> bool:
        read_ok, write_ok = self._flags(name)
        return write_ok if level == "write" else read_ok

    def approve(self, name: str, level: str) -> str:
        """Record the owner's approval. Write access requires read access first."""
        if name not in self._plugins:
            raise PluginError(f"Unknown plug-in {name!r}")
        if level not in ("read", "write"):
            raise PluginError("level must be 'read' or 'write'")
        read_ok, _ = self._flags(name)
        now = iso(self._now())
        if level == "read":
            self.db.execute(
                "INSERT INTO plugins (name, read_approved, read_approved_at) VALUES (?, 1, ?)"
                " ON CONFLICT(name) DO UPDATE SET read_approved = 1, read_approved_at = excluded.read_approved_at",
                (name, now),
            )
            return f"Plug-in {name}: read access approved."
        if not read_ok:
            raise PluginError(f"Approve read access for {name} first.")
        if not any(t.write for t in self._plugins[name].tools):
            raise PluginError(f"Plug-in {name} has no write tools.")
        self.db.execute("UPDATE plugins SET write_approved = 1, write_approved_at = ? WHERE name = ?",
                        (now, name))
        return f"Plug-in {name}: write access approved. Each write still asks you first."

    def revoke(self, name: str) -> str:
        self.db.execute("UPDATE plugins SET read_approved = 0, write_approved = 0 WHERE name = ?", (name,))
        return f"Plug-in {name}: access revoked."

    def status(self) -> list[PluginStatus]:
        out = []
        for name, m in sorted(self._plugins.items()):
            read_ok, write_ok = self._flags(name)
            out.append(PluginStatus(name, m.description, read_ok, write_ok,
                                    sum(not t.write for t in m.tools), sum(t.write for t in m.tools)))
        return out

    def available_tools(self, agent: str | None = None) -> list[tuple[str, ToolSpec]]:
        """(plugin name, tool) pairs the owner has approved, for this worker."""
        tools = []
        for name, manifest in self._plugins.items():
            if manifest.agents and agent not in manifest.agents:
                continue
            read_ok, write_ok = self._flags(name)
            for tool in manifest.tools:
                if (tool.write and write_ok) or (not tool.write and read_ok):
                    tools.append((name, tool))
        return tools
