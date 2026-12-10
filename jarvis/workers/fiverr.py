"""Fiverr worker, DRAFT-ONLY.

It writes offers, buyer replies, gig text and profile text for the owner to
copy and send personally. It has no tool that can log in to Fiverr, send,
post or submit anything, and there is no Fiverr integration anywhere in
JARVIS. Each draft is checked against Fiverr's on-platform rules before the
owner sees it, then delivered as its own message so it is easy to copy.
"""

from __future__ import annotations

from ..core.queue import Task
from ..fiverr.drafts import KINDS, DraftStore, check_draft
from .base import WorkerContext
from .tooling import ExtraTool, ToolWorker, tool_def


class FiverrWorker(ToolWorker):
    name = "fiverr"
    description = ("Fiverr drafts only: offers for buyer requests, replies to buyers, gig and profile text. "
                   "The owner copies and sends them; nothing is ever sent automatically.")
    instructions = """Your job: draft Fiverr text for {owner} to copy and send personally. You can never send, post or submit anything on Fiverr.
- Kinds: offer (a proposal for a buyer's request or brief), reply (an answer to a buyer message), gig (title, description, tags, packages, FAQ), profile (seller bio).
- First call fiverr_profile for {owner}'s skills, services, prices and tone. Use memory_search for past projects worth mentioning.
- Never invent experience, reviews, clients or portfolio items that are not in the profile or notes. If something important is missing, use ask_user.
- Fiverr rules: no email, phone number, outside links or other contact details; no talk of paying or chatting outside Fiverr; never ask for or trade reviews.
- Write as {owner} in the first person: warm, specific to the buyer's need, short paragraphs, a clear next step. Never mention AI or automation.
- Save each finished draft with fiverr_save_draft. It checks the rules; if it refuses, fix the text and save again.
- After saving, answer in 1-3 lines: what you drafted, a suggested price or delivery time if relevant, and any warnings. Do not repeat the draft text."""

    def __init__(self, drafts: DraftStore) -> None:
        self.drafts = drafts

    def extra_tools(self, ctx: WorkerContext) -> list[ExtraTool]:
        store, cfg = self.drafts, ctx.settings.fiverr

        async def profile(args: dict, task: Task, ctx: WorkerContext):
            text = store.profile()
            if not text:
                return ("No seller profile saved yet. Draft from the task and notes only, and tell the owner "
                        "they can save one with /fiverr_profile <skills, services, prices, tone>."), False
            return text, False

        async def save_draft(args: dict, task: Task, ctx: WorkerContext):
            kind = str(args.get("kind") or "other")
            title, body = str(args.get("title") or ""), str(args.get("body") or "")
            check = check_draft(kind, title, body, cfg)
            if not check.ok:
                return ("Not saved. Fix and save again: " + "; ".join(check.blocking)
                        + (". Also: " + "; ".join(check.warnings) if check.warnings else "")), True
            draft = store.add(kind, title, body, recipient=str(args.get("recipient") or ""), task_id=task.id)
            header = f"✉️ Fiverr draft #{draft.id} ({draft.kind}): {draft.title}"
            if draft.recipient:
                header += f" · for {draft.recipient}"
            header += "\nCopy the next message and send it yourself on Fiverr. Then /draft_sent " + str(draft.id)
            if check.warnings:
                header += "\n⚠️ " + "; ".join(check.warnings)
            await ctx.notifier.send(header)
            await ctx.notifier.send(draft.body)
            out = f"Saved draft #{draft.id}; the owner received it as a separate message to copy."
            if check.warnings:
                out += " Warnings: " + "; ".join(check.warnings)
            return out, False

        return [
            ExtraTool(tool_def("fiverr_profile", "Get the owner's saved Fiverr seller profile.", {}, []), profile),
            ExtraTool(tool_def("fiverr_save_draft",
                               "Save a finished draft and deliver it to the owner to copy. Checks Fiverr rules first.",
                               {"kind": {"type": "string", "enum": list(KINDS)},
                                "title": {"type": "string", "description": "Short label, or the gig title for kind gig"},
                                "recipient": {"type": "string", "description": "Buyer name if known, else empty"},
                                "body": {"type": "string", "description": "The exact text the owner will paste"}},
                               ["kind", "title", "recipient", "body"]), save_draft),
        ]
