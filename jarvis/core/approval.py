"""Approval gate: nothing outward-facing, irreversible or costly runs without
an explicit yes from the owner.

Actions are registered with a risk level. Read-only and reversible actions
run immediately. Outward, irreversible and spend actions become a pending
approval; the handler runs only after `decide(..., approve=True)`, at most
once, and never after the approval expires.
"""

from __future__ import annotations

import inspect
import json
import logging
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import Enum
from typing import Any, Awaitable, Callable

from ..timeutil import iso, parse_iso, utcnow
from .db import Database

log = logging.getLogger(__name__)


class Risk(str, Enum):
    READ_ONLY = "read_only"
    REVERSIBLE = "reversible"
    OUTWARD = "outward"            # sends, posts or publishes something
    IRREVERSIBLE = "irreversible"  # deletes or overwrites data
    SPEND = "spend"                # spends money above the ask limit
    SENSITIVE = "sensitive"        # changes you asked to approve, e.g. moving events


REQUIRES_APPROVAL = frozenset({Risk.OUTWARD, Risk.IRREVERSIBLE, Risk.SPEND, Risk.SENSITIVE})

Handler = Callable[[dict[str, Any]], "Awaitable[str] | str"]


@dataclass(frozen=True)
class ActionSpec:
    name: str
    risk: Risk
    description: str
    handler: Handler
    on_reject: Handler | None = None


@dataclass
class Approval:
    id: int
    action: str
    risk: str
    summary: str
    payload: dict
    task_id: int | None
    requested_by: str
    status: str
    result: str | None
    created_at: str
    expires_at: str
    decided_at: str | None
    executed_at: str | None

    @classmethod
    def from_row(cls, row) -> "Approval":
        data = dict(row)
        data["payload"] = json.loads(data["payload"] or "{}")
        return cls(**data)


@dataclass
class SubmitResult:
    executed: bool
    result: str | None = None
    approval: Approval | None = None


class ApprovalError(Exception):
    pass


async def _call(handler: Handler, payload: dict) -> str:
    out = handler(payload)
    if inspect.isawaitable(out):
        out = await out
    return str(out) if out is not None else "done"


class ApprovalGate:
    def __init__(self, db: Database, expiry_hours: float = 24,
                 now: Callable[[], datetime] = utcnow) -> None:
        self.db = db
        self.expiry = timedelta(hours=expiry_hours)
        self._now = now
        self._actions: dict[str, ActionSpec] = {}

    def register(self, spec: ActionSpec) -> None:
        if spec.name in self._actions:
            raise ValueError(f"action {spec.name!r} already registered")
        self._actions[spec.name] = spec

    def actions(self) -> list[ActionSpec]:
        return list(self._actions.values())

    def spec(self, action: str) -> ActionSpec:
        try:
            return self._actions[action]
        except KeyError as exc:
            raise ApprovalError(f"Unknown action {action!r}") from exc

    def requires_approval(self, action: str) -> bool:
        return self.spec(action).risk in REQUIRES_APPROVAL

    async def submit(self, action: str, payload: dict[str, Any], *, summary: str,
                     requested_by: str, task_id: int | None = None) -> SubmitResult:
        """Run a safe action now, or file an approval request for a risky one."""
        spec = self.spec(action)
        if spec.risk not in REQUIRES_APPROVAL:
            return SubmitResult(executed=True, result=await _call(spec.handler, payload))
        now = self._now()
        cur = self.db.execute(
            "INSERT INTO approvals (action, risk, summary, payload, task_id, requested_by,"
            " created_at, expires_at) VALUES (?,?,?,?,?,?,?,?)",
            (action, spec.risk.value, summary, json.dumps(payload), task_id, requested_by,
             iso(now), iso(now + self.expiry)),
        )
        approval = self.get(cur.lastrowid)
        log.info("approval requested", extra={"approval_id": approval.id, "action": action,
                                              "task_id": task_id, "agent": requested_by})
        return SubmitResult(executed=False, approval=approval)

    def get(self, approval_id: int) -> Approval:
        row = self.db.query_one("SELECT * FROM approvals WHERE id = ?", (approval_id,))
        if row is None:
            raise ApprovalError(f"Approval #{approval_id} not found")
        return Approval.from_row(row)

    def pending(self) -> list[Approval]:
        self.expire_stale()
        rows = self.db.query("SELECT * FROM approvals WHERE status = 'pending' ORDER BY id")
        return [Approval.from_row(r) for r in rows]

    def expire_stale(self) -> int:
        cur = self.db.execute(
            "UPDATE approvals SET status = 'expired', decided_at = ?"
            " WHERE status = 'pending' AND expires_at <= ?",
            (iso(self._now()), iso(self._now())),
        )
        return cur.rowcount

    def _set_status(self, approval_id: int, old: str, new: str, **values) -> bool:
        sets = ", ".join(f"{k} = ?" for k in ("status", *values))
        cur = self.db.execute(
            f"UPDATE approvals SET {sets} WHERE id = ? AND status = ?",
            (new, *values.values(), approval_id, old),
        )
        return cur.rowcount == 1

    async def decide(self, approval_id: int, approve: bool) -> tuple[Approval, str]:
        """Apply the owner's decision. Returns the approval and a short outcome."""
        approval = self.get(approval_id)
        if approval.status != "pending":
            raise ApprovalError(f"Approval #{approval_id} is already {approval.status}")
        now = self._now()
        if parse_iso(approval.expires_at) <= now:
            self._set_status(approval_id, "pending", "expired", decided_at=iso(now))
            raise ApprovalError(f"Approval #{approval_id} expired; ask again if still needed")
        spec = self.spec(approval.action)

        if not approve:
            if not self._set_status(approval_id, "pending", "rejected", decided_at=iso(now)):
                raise ApprovalError(f"Approval #{approval_id} changed; try again")
            outcome = "Rejected. Nothing was done."
            if spec.on_reject is not None:
                outcome = await _call(spec.on_reject, approval.payload)
            log.info("approval rejected", extra={"approval_id": approval_id, "action": approval.action})
            return self.get(approval_id), outcome

        if not self._set_status(approval_id, "pending", "approved", decided_at=iso(now)):
            raise ApprovalError(f"Approval #{approval_id} changed; try again")
        # Claim the one execution slot before running the handler.
        if not self._set_status(approval_id, "approved", "executing"):
            raise ApprovalError(f"Approval #{approval_id} is already running")
        try:
            result = await _call(spec.handler, approval.payload)
        except Exception as exc:  # report, do not retry automatically
            self._set_status(approval_id, "executing", "failed", result=str(exc)[:1000],
                             executed_at=iso(self._now()))
            log.exception("approved action failed", extra={"approval_id": approval_id})
            return self.get(approval_id), f"Approved, but the action failed: {exc}"
        self._set_status(approval_id, "executing", "executed", result=result[:1000],
                         executed_at=iso(self._now()))
        log.info("approved action executed", extra={"approval_id": approval_id, "action": approval.action})
        return self.get(approval_id), result
