"""Budget gate: tracks API spend against the monthly cap.

Rules:
- Every model call is checked before it is sent, using its worst-case cost.
- Past the cap nothing runs. In the last `essential_reserve_usd` of the cap
  only essential work runs (reading your messages, short replies).
- Tasks estimated above `ask_above_usd` need your approval first.
- An agent with its own monthly cap stops at that cap, even if the overall
  cap still has room.
- Warnings fire once per month at each `warn_at` threshold.
"""

from __future__ import annotations

import calendar
from dataclasses import dataclass
from datetime import datetime, tzinfo
from typing import Callable

from ..config import BudgetConfig
from ..timeutil import iso, utcnow
from .db import Database
from .router import TokenUsage


@dataclass(frozen=True)
class BudgetDecision:
    allowed: bool
    needs_approval: bool
    reason: str
    spent_usd: float
    cap_usd: float


class BudgetBlocked(Exception):
    def __init__(self, decision: BudgetDecision) -> None:
        super().__init__(decision.reason)
        self.decision = decision


class BudgetGate:
    def __init__(self, db: Database, cfg: BudgetConfig, tz: tzinfo,
                 now: Callable[[], datetime] = utcnow,
                 agent_caps: dict[str, float] | None = None) -> None:
        self.db = db
        self.cfg = cfg
        self.tz = tz
        self._now = now
        self.agent_caps = dict(agent_caps or {})

    @property
    def cap(self) -> float:
        return self.cfg.monthly_cap_usd

    def month_key(self, when: datetime | None = None) -> str:
        return (when or self._now()).astimezone(self.tz).strftime("%Y-%m")

    def spent(self, month: str | None = None) -> float:
        row = self.db.query_one(
            "SELECT COALESCE(SUM(cost_usd), 0) AS total FROM llm_calls WHERE month = ?",
            (month or self.month_key(),),
        )
        return round(float(row["total"]), 6)

    def spent_by(self, agent: str, month: str | None = None) -> float:
        row = self.db.query_one(
            "SELECT COALESCE(SUM(cost_usd), 0) AS total FROM llm_calls WHERE month = ? AND agent = ?",
            (month or self.month_key(), agent),
        )
        return round(float(row["total"]), 6)

    def check(self, worst_case_usd: float, typical_usd: float | None = None,
              essential: bool = False, agent: str | None = None) -> BudgetDecision:
        spent, cap = self.spent(), self.cap
        reserve_floor = cap - self.cfg.essential_reserve_usd

        def deny(reason: str) -> BudgetDecision:
            return BudgetDecision(False, False, reason, spent, cap)

        if spent >= cap or spent + worst_case_usd > cap:
            return deny(f"Monthly cap ${cap:.2f} reached or would be exceeded "
                        f"(spent ${spent:.2f}). All AI work is stopped until next month.")
        if not essential and spent + worst_case_usd > reserve_floor:
            return deny(f"Only ${cap - spent:.2f} of the ${cap:.2f} cap is left. "
                        "Non-essential work is stopped to protect the cap.")
        agent_cap = self.agent_caps.get(agent) if agent else None
        if agent_cap is not None:
            agent_spent = self.spent_by(agent)
            if agent_spent + worst_case_usd > agent_cap:
                return deny(f"Agent '{agent}' reached its ${agent_cap:.2f} monthly cap "
                            f"(spent ${agent_spent:.2f}).")
        expected = typical_usd if typical_usd is not None else worst_case_usd
        needs_approval = not essential and expected > self.cfg.ask_above_usd
        reason = (f"Estimated ${expected:.2f}, above the ${self.cfg.ask_above_usd:.2f} ask limit."
                  if needs_approval else "ok")
        return BudgetDecision(True, needs_approval, reason, spent, cap)

    def record_call(self, *, agent: str, purpose: str, requested_model: str, model: str,
                    usage: TokenUsage, cost_usd: float, task_id: int | None = None) -> None:
        now = self._now()
        with self.db.transaction() as conn:
            conn.execute(
                "INSERT INTO llm_calls (task_id, agent, purpose, requested_model, model,"
                " input_tokens, output_tokens, cache_write_tokens, cache_read_tokens,"
                " cost_usd, month, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                (task_id, agent, purpose, requested_model, model, usage.input_tokens,
                 usage.output_tokens, usage.cache_write_tokens, usage.cache_read_tokens,
                 cost_usd, self.month_key(now), iso(now)),
            )
            if task_id is not None:
                row = conn.execute("SELECT models_used FROM tasks WHERE id = ?", (task_id,)).fetchone()
                if row is not None:
                    used = [m for m in row["models_used"].split(",") if m]
                    if model not in used:
                        used.append(model)
                    conn.execute(
                        "UPDATE tasks SET cost_usd = cost_usd + ?, input_tokens = input_tokens + ?,"
                        " output_tokens = output_tokens + ?, models_used = ? WHERE id = ?",
                        (cost_usd, usage.prompt_tokens, usage.output_tokens, ",".join(used), task_id),
                    )

    def pending_alerts(self) -> list[float]:
        """Thresholds crossed this month that have not been announced yet."""
        month, spent = self.month_key(), self.spent()
        fired = []
        for threshold in self.cfg.warn_at:
            if spent >= threshold * self.cap:
                cur = self.db.execute(
                    "INSERT OR IGNORE INTO budget_alerts (month, threshold, sent_at) VALUES (?,?,?)",
                    (month, threshold, iso(self._now())),
                )
                if cur.rowcount == 1:
                    fired.append(threshold)
        return fired

    def breakdown(self, month: str | None = None) -> dict:
        month = month or self.month_key()

        def group(column: str) -> list[dict]:
            rows = self.db.query(
                f"SELECT {column} AS name, COUNT(*) AS calls, SUM(cost_usd) AS cost,"
                " SUM(input_tokens + cache_write_tokens + cache_read_tokens) AS tokens_in,"
                " SUM(output_tokens) AS tokens_out FROM llm_calls WHERE month = ?"
                f" GROUP BY {column} ORDER BY cost DESC",
                (month,),
            )
            return [dict(r) for r in rows]

        by_agent = group("agent")
        for row in by_agent:
            row["cap"] = self.agent_caps.get(row["name"])
        return {"month": month, "spent": self.spent(month), "cap": self.cap,
                "by_agent": by_agent, "by_model": group("model")}

    def forecast(self) -> float:
        """Straight-line projection of this month's spend."""
        now = self._now().astimezone(self.tz)
        days = calendar.monthrange(now.year, now.month)[1]
        elapsed = max(now.day - 1 + now.hour / 24, 0.5)
        return round(self.spent() / elapsed * days, 2)
