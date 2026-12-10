"""Research scout (Phase 4 plug-in): a daily check for NEW papers on the
owner's watch topics.

Each day it searches arXiv and Semantic Scholar (free) per topic, keeps only
papers from the last `lookback_days` that it has not reported before, and,
if [scout] use_model is on, asks the cheap model once per topic to pick the
relevant ones and say in one line why each matters. It messages the owner
only when something new turned up.

It is off until the owner sends /plugin_approve scout read, and it needs the
papers plug-in too (/plugin_approve papers read).
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Callable

from ..core.budget import BudgetBlocked
from ..core.db import Database
from ..plugins.registry import PluginManifest, PluginRegistry
from ..timeutil import iso, utcnow
from ..workers.base import WorkerContext
from .papers import Paper, PaperSearch, _norm

log = logging.getLogger(__name__)

RANK_PROMPT = """{owner} watches the research topic "{topic}". These papers are new this week:

{papers}

Pick only the papers that are genuinely relevant to the topic (at most {limit}). For each, write one plain line on why it matters for this topic: what is new in it. Skip anything off-topic."""

RANK_FORMAT = {"type": "json_schema", "schema": {
    "type": "object",
    "properties": {"items": {"type": "array", "items": {
        "type": "object",
        "properties": {"number": {"type": "integer"}, "why": {"type": "string"}},
        "required": ["number", "why"], "additionalProperties": False}}},
    "required": ["items"], "additionalProperties": False}}


@dataclass
class Topic:
    id: int
    query: str
    active: bool
    created_at: str


@dataclass
class Finding:
    paper: Paper
    why: str = ""


def manifest() -> PluginManifest:
    return PluginManifest(name="scout", description="Daily check for new papers on your watch topics (read-only).")


class ScoutStore:
    def __init__(self, db: Database, now: Callable[[], datetime] = utcnow) -> None:
        self.db = db
        self._now = now

    def add(self, query: str) -> Topic:
        cur = self.db.execute("INSERT INTO scout_topics (query, created_at) VALUES (?, ?)",
                              (query.strip()[:200], iso(self._now())))
        return self.get(cur.lastrowid)

    def get(self, topic_id: int) -> Topic | None:
        row = self.db.query_one("SELECT * FROM scout_topics WHERE id = ?", (topic_id,))
        return Topic(row["id"], row["query"], bool(row["active"]), row["created_at"]) if row else None

    def active(self) -> list[Topic]:
        rows = self.db.query("SELECT * FROM scout_topics WHERE active = 1 ORDER BY id")
        return [Topic(r["id"], r["query"], True, r["created_at"]) for r in rows]

    def deactivate(self, topic_id: int) -> bool:
        """Stops watching a topic. The topic and its history are kept."""
        return self.db.execute("UPDATE scout_topics SET active = 0 WHERE id = ? AND active = 1",
                               (topic_id,)).rowcount == 1

    def seen(self, topic_id: int, key: str) -> bool:
        return self.db.query_one("SELECT 1 FROM scout_seen WHERE topic_id = ? AND paper_key = ?",
                                 (topic_id, key)) is not None

    def mark_seen(self, topic_id: int, paper: Paper) -> None:
        self.db.execute(
            "INSERT OR IGNORE INTO scout_seen (topic_id, paper_key, title, url, paper_date, seen_at)"
            " VALUES (?,?,?,?,?,?)", (topic_id, _norm(paper.title), paper.title, paper.url, paper.date,
                                      iso(self._now())))

    def seen_count(self, topic_id: int) -> int:
        return self.db.query_one("SELECT COUNT(*) AS n FROM scout_seen WHERE topic_id = ?", (topic_id,))["n"]


class Scout:
    def __init__(self, ctx: WorkerContext, store: ScoutStore, search: PaperSearch,
                 plugins: PluginRegistry) -> None:
        self.ctx = ctx
        self.store = store
        self.search = search
        self.plugins = plugins

    @property
    def cfg(self):
        return self.ctx.settings.scout

    def enabled_problem(self) -> str | None:
        if not self.plugins.is_approved("scout", "read"):
            return "The research scout is off. Turn it on with /plugin_approve scout read."
        if not self.plugins.is_approved("papers", "read"):
            return "The scout needs paper search: /plugin_approve papers read."
        return None

    async def new_papers(self, topic: Topic) -> tuple[list[Paper], list[str]]:
        papers, notes = await self.search.search(topic.query, limit=15)
        cutoff = (self.ctx.now() - timedelta(days=self.cfg.lookback_days)).astimezone(self.ctx.settings.tz)
        fresh = []
        for p in papers:
            # Year-only dates cannot be placed in the window, so they are skipped.
            if len(p.date) >= 10 and p.date >= cutoff.strftime("%Y-%m-%d") and not self.store.seen(topic.id, _norm(p.title)):
                fresh.append(p)
        return fresh, notes

    async def rank(self, topic: Topic, papers: list[Paper]) -> list[Finding]:
        limit = self.cfg.max_per_topic
        if not self.cfg.use_model:
            return [Finding(p) for p in papers[:limit]]
        listing = "\n\n".join(f"{i}. [{p.date}] {p.title}\n{p.abstract[:600]}" for i, p in enumerate(papers, 1))
        prompt = RANK_PROMPT.format(owner=self.ctx.settings.app.owner_name, topic=topic.query,
                                    papers=listing, limit=limit)
        try:
            res = await self.ctx.llm.call(tier=self.ctx.router.tier_for_role("scout", "ranker", default="cheap"),
                                          messages=[{"role": "user", "content": prompt}],
                                          output_format=RANK_FORMAT, agent="scout", purpose="rank")
            items = json.loads(res.text)["items"]
        except BudgetBlocked:
            return [Finding(p) for p in papers[:limit]]
        except Exception:
            log.warning("scout ranking failed; listing by date", exc_info=True)
            return [Finding(p) for p in papers[:limit]]
        found = []
        for item in items[:limit]:
            n = int(item.get("number", 0))
            if 1 <= n <= len(papers):
                found.append(Finding(papers[n - 1], str(item.get("why", "")).strip()))
        return found

    async def run(self) -> str | None:
        """One scout pass. Returns the message to send, or None if nothing is new."""
        if self.enabled_problem():
            return None
        sections, total = [], 0
        for topic in self.store.active()[: self.cfg.max_topics]:
            try:
                fresh, notes = await self.new_papers(topic)
            except Exception:
                log.warning("scout search failed", extra={"topic": topic.query}, exc_info=True)
                continue
            if not fresh:
                continue
            findings = await self.rank(topic, fresh)
            for p in fresh:                      # everything checked counts as seen, relevant or not
                self.store.mark_seen(topic.id, p)
            if not findings:
                continue
            total += len(findings)
            lines = [f"• {topic.query}"]
            for f in findings:
                who = ", ".join(f.paper.authors[:2]) + (" et al." if len(f.paper.authors) > 2 else "")
                lines.append(f"  [{f.paper.date}] {f.paper.title} — {who}\n  {f.paper.url}")
                if f.why:
                    lines.append(f"  → {f.why}")
            sections.append("\n".join(lines))
        if not total:
            return None
        message = f"🔭 Research scout · {total} new paper{'s' if total != 1 else ''}\n\n" + "\n\n".join(sections)
        self.ctx.memory.add("fact", f"Scout {self.ctx.now().astimezone(self.ctx.settings.tz):%Y-%m-%d}",
                            message[:1500], tags="scout,papers")
        return message


class ScoutCommands:
    def __init__(self, scout: Scout) -> None:
        self.scout = scout

    def add(self, query: str) -> str:
        query = query.strip()
        if len(query) < 3:
            return "Usage: /scout_add <topic>, e.g. /scout_add layout-preserving document translation"
        if len(self.scout.store.active()) >= self.scout.cfg.max_topics:
            return f"You already watch {self.scout.cfg.max_topics} topics. Remove one with /scout_remove <id>."
        topic = self.scout.store.add(query)
        note = self.scout.enabled_problem()
        return f"🔭 Watching #{topic.id}: {topic.query}" + (f"\n{note}" if note else "")

    def list(self) -> str:
        topics = self.scout.store.active()
        problem = self.scout.enabled_problem()
        if not topics:
            return "No watch topics. Add one with /scout_add <topic>." + (f"\n{problem}" if problem else "")
        lines = [f"#{t.id} {t.query} · {self.scout.store.seen_count(t.id)} papers checked" for t in topics]
        lines.append(f"Daily at {self.scout.cfg.time}." + (f" {problem}" if problem else ""))
        return "\n".join(lines)

    def remove(self, topic_id: int) -> str:
        return (f"Stopped watching #{topic_id}." if self.scout.store.deactivate(topic_id)
                else f"Topic #{topic_id} is not being watched.")

    async def now(self) -> str:
        problem = self.scout.enabled_problem()
        if problem:
            return problem
        if not self.scout.store.active():
            return "No watch topics. Add one with /scout_add <topic>."
        return await self.scout.run() or "Nothing new since the last check."
