"""Email triage (Phase 4 plug-in): sorts new Gmail messages a few times a day
and tells the owner only about what needs them. Read-only: it never sends,
moves, labels or deletes mail. Reply drafts are for the owner to send.

Privacy: by default only the sender, subject and Gmail's short preview of
each email are sent to the model. The full text of one email is read only
when the owner asks for a reply draft (or if [email] include_body is on).
"""

from __future__ import annotations

import json
import logging
from datetime import datetime
from typing import Callable

from ..attribution import scan_text
from ..config import Secrets
from ..core.budget import BudgetBlocked
from ..core.db import Database
from ..fiverr.drafts import DraftStore, check_draft
from ..plugins.registry import PluginManifest, PluginRegistry
from ..timeutil import iso, utcnow
from ..workers.base import WorkerContext
from .gmail import GmailClient, GmailError

log = logging.getLogger(__name__)

CATEGORIES = ("reply_needed", "job", "fiverr", "deadline", "bill", "personal", "newsletter", "notification", "ignore")
IMPORTANT = ("reply_needed", "job", "fiverr", "deadline", "bill", "personal")
ICON = {"reply_needed": "↩️", "job": "💼", "fiverr": "🟢", "deadline": "⏳", "bill": "💳", "personal": "👤"}

SORT_PROMPT = """Sort {owner}'s new emails. For each, pick a category:
reply_needed (a person expects an answer), job (recruiting, internship, interview, application), fiverr (Fiverr buyers or orders), deadline (a date {owner} must act by), bill (payment due), personal (friends, family, professors), newsletter, notification (automatic alerts), ignore.
Give a one-line summary of what it wants, whether a reply is needed, any action date (YYYY-MM-DD, else empty), and for job emails the company name (else empty).
Emails:
{emails}"""

SORT_FORMAT = {"type": "json_schema", "schema": {
    "type": "object", "properties": {"items": {"type": "array", "items": {
        "type": "object", "properties": {
            "number": {"type": "integer"}, "category": {"type": "string", "enum": list(CATEGORIES)},
            "summary": {"type": "string"}, "needs_reply": {"type": "boolean"},
            "date": {"type": "string"}, "company": {"type": "string"}},
        "required": ["number", "category", "summary", "needs_reply", "date", "company"],
        "additionalProperties": False}}},
    "required": ["items"], "additionalProperties": False}}

REPLY_PROMPT = """Draft a reply email from {owner}.
From: {sender}
Subject: {subject}
Email:
{body}

{owner}'s notes for the reply: {notes}
Write only the reply body, in {owner}'s voice: polite, short, specific. Do not invent facts, dates or promises that are not in the notes or the email. Never mention AI."""


def manifest() -> PluginManifest:
    return PluginManifest(name="email", description="Read-only Gmail triage: sorts new mail, drafts replies on request.")


class EmailTriage:
    def __init__(self, ctx: WorkerContext, db: Database, plugins: PluginRegistry, secrets: Secrets | None,
                 drafts: DraftStore, jobs=None, transport=None, now: Callable[[], datetime] = utcnow) -> None:
        self.ctx = ctx
        self.db = db
        self.plugins = plugins
        self.secrets = secrets
        self.drafts = drafts
        self.jobs = jobs          # JobStore, to link job emails to tracked jobs
        self._transport = transport
        self._client: GmailClient | None = None
        self._now = now

    @property
    def cfg(self):
        return self.ctx.settings.email

    def problem(self) -> str | None:
        if not self.plugins.is_approved("email", "read"):
            return "Email triage is off. Turn it on with /plugin_approve email read."
        s = self.secrets
        if not (s and s.gmail_client_id and s.gmail_client_secret and s.gmail_refresh_token):
            return "Gmail is not connected. Run scripts/gmail_auth.py once and add the GMAIL_* secrets."
        return None

    def client(self) -> GmailClient:
        if self._client is None:
            s = self.secrets
            self._client = GmailClient(s.gmail_client_id, s.gmail_client_secret.get_secret_value(),
                                       s.gmail_refresh_token.get_secret_value(), self._transport)
        return self._client

    async def aclose(self) -> None:
        if self._client is not None:
            await self._client.aclose()

    def _known(self, gmail_id: str) -> bool:
        return self.db.query_one("SELECT 1 FROM email_items WHERE gmail_id = ?", (gmail_id,)) is not None

    def _job_hint(self, company: str) -> str:
        if not company or self.jobs is None:
            return ""
        for job in self.jobs.list(limit=200):
            if company.lower() in job.company.lower() or job.company.lower() in company.lower():
                return f"job #{job.id} ({job.company})"
        return ""

    async def run(self) -> str | None:
        """One check. Returns a message when something needs the owner, else None."""
        if self.problem():
            return None
        gmail = self.client()
        ids = [i for i in await gmail.list_ids(self.cfg.query, self.cfg.max_per_run) if not self._known(i)]
        if not ids:
            return None
        metas = [await gmail.meta(i) for i in ids]
        blocks = []
        for n, m in enumerate(metas, 1):
            text = m.snippet
            if self.cfg.include_body:
                text = await gmail.body(m.id, self.cfg.body_chars)
            blocks.append(f"{n}. From: {m.sender}\nSubject: {m.subject}\n{text[:self.cfg.body_chars]}")
        try:
            res = await self.ctx.llm.call(
                tier=self.ctx.router.tier_for_role("email", "sorter", default="cheap"),
                messages=[{"role": "user", "content": SORT_PROMPT.format(
                    owner=self.ctx.settings.app.owner_name, emails="\n\n".join(blocks))}],
                output_format=SORT_FORMAT, agent="email", purpose="sort")
            sorted_items = {int(i["number"]): i for i in json.loads(res.text)["items"]}
        except BudgetBlocked:
            return None          # not marked as seen: sorted on the next check once there is budget
        now = iso(self._now())
        important = []
        for n, m in enumerate(metas, 1):
            item = sorted_items.get(n, {"category": "ignore", "summary": "", "needs_reply": False,
                                        "date": "", "company": ""})
            category = item["category"] if item["category"] in CATEGORIES else "ignore"
            hint = self._job_hint(item.get("company", "")) if category == "job" else ""
            if item.get("date"):
                hint = (hint + f" · date {item['date']}").strip(" ·")
            cur = self.db.execute(
                "INSERT OR IGNORE INTO email_items (gmail_id, thread_id, sender, subject, received_at, snippet,"
                " category, summary, needs_reply, hint, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (m.id, m.thread_id, m.sender[:200], m.subject[:300], m.date[:60], m.snippet[:500], category,
                 item.get("summary", "")[:300], int(bool(item.get("needs_reply"))), hint, now))
            if category in IMPORTANT or item.get("needs_reply"):
                important.append(cur.lastrowid)
        if not important:
            return None
        skipped = len(metas) - len(important)
        lines = [f"📬 Inbox · {len(important)} need you" + (f" · {skipped} skipped" if skipped else "")]
        lines += [self._line(self._item(i)) for i in important]
        lines.append("Draft a reply with /email_reply <id> [notes]; clear one with /email_done <id>.")
        return "\n".join(lines)

    def _item(self, item_id: int):
        return self.db.query_one("SELECT * FROM email_items WHERE id = ?", (item_id,))

    @staticmethod
    def _line(row) -> str:
        sender = row["sender"].split("<")[0].strip().strip('"') or row["sender"]
        line = f"{ICON.get(row['category'], '•')} #{row['id']} {sender} — {row['subject'][:70]}: {row['summary']}"
        if row["hint"]:
            line += f" ({row['hint']})"
        return line

    def inbox(self) -> str:
        marks = ",".join("?" * len(IMPORTANT))
        rows = self.db.query(f"SELECT * FROM email_items WHERE handled = 0 AND (category IN ({marks}) OR needs_reply = 1)"
                             " ORDER BY id DESC LIMIT 15", IMPORTANT)
        return "\n".join(self._line(r) for r in rows) if rows else "Nothing waiting in your inbox."

    def done(self, item_id: int) -> str:
        changed = self.db.execute("UPDATE email_items SET handled = 1 WHERE id = ?", (item_id,)).rowcount
        return f"#{item_id} cleared." if changed else f"Email #{item_id} not found."

    async def reply(self, item_id: int, notes: str = "") -> str:
        problem = self.problem()
        if problem:
            return problem
        row = self._item(item_id)
        if row is None:
            return f"Email #{item_id} not found."
        if row["category"] == "fiverr":
            note = "Reply to Fiverr buyers on Fiverr itself, not by email. "
        else:
            note = ""
        body = await self.client().body(row["gmail_id"], 4000)
        res = await self.ctx.llm.call(
            tier=self.ctx.router.tier_for_role("email", "writer", default="standard"),
            messages=[{"role": "user", "content": REPLY_PROMPT.format(
                owner=self.ctx.settings.app.owner_name, sender=row["sender"], subject=row["subject"], body=body,
                notes=notes.strip() or "none")}], agent="email", purpose="reply")
        text = res.text.strip()
        if not text or scan_text(text, "reply"):
            return "The draft was not usable. Try again with notes on what to say."
        if row["category"] == "fiverr":
            check = check_draft("reply", "Reply", text, self.ctx.settings.fiverr)
            if not check.ok:
                return "The draft broke Fiverr rules (" + "; ".join(check.blocking) + "). Try again with notes."
        draft = self.drafts.add("reply", f"Re: {row['subject'][:150]}", text, recipient=row["sender"][:100],
                                channel="email", kinds=("reply",))
        await self.ctx.notifier.send(f"✉️ {note}Reply draft #{draft.id} to {row['sender']} · Re: {row['subject'][:80]}\n"
                                     "Copy the next message and send it yourself from Gmail.")
        await self.ctx.notifier.send(draft.body)
        return f"Draft #{draft.id} sent above."


class EmailCommands:
    def __init__(self, triage: EmailTriage) -> None:
        self.triage = triage

    def _check(self) -> None:
        if not self.triage.plugins.is_approved("email", "read"):
            raise ValueError("Email triage is off. Turn it on with /plugin_approve email read.")

    def inbox(self) -> str:
        self._check()
        return self.triage.inbox()

    def done(self, item_id: int) -> str:
        self._check()
        return self.triage.done(item_id)

    async def reply(self, rest: str) -> str:
        self._check()
        token, _, notes = rest.strip().partition(" ")
        if not token.isdigit():
            return "Usage: /email_reply <id> [what to say]"
        return await self.triage.reply(int(token), notes)

    async def check(self) -> str:
        problem = self.triage.problem()
        if problem:
            return problem
        try:
            return await self.triage.run() or "Nothing new that needs you."
        except GmailError as exc:
            return str(exc)
