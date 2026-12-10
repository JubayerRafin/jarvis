"""The boss/orchestrator: receives the owner's messages and commands,
creates tasks, routes them, and reports back. Telegram-agnostic so it can be
tested without Telegram."""

from __future__ import annotations

import logging

from ..core.approval import ApprovalError
from ..core.budget import BudgetBlocked, BudgetGate
from ..core.memory import NOTE_KINDS
from ..core.queue import OPEN_STATUSES, InvalidTransition, TaskNotFound
from ..core.router import estimate_tokens, short_model
from ..plugins.registry import PluginError
from ..github.client import GitHubError
from ..schedule.calendar import CalendarError
from ..workers.base import WorkerContext
from . import triage
from .reports import budget_alert, spend_report, task_detail, task_line, usd

log = logging.getLogger(__name__)

HELP = """I am your boss agent. Send a task in plain words and I will plan, route and report it with its cost.

Start a task with "use opus", "use sonnet" or "use haiku" to force a model.

Tasks: /tasks · /status <id> · /cancel <id> · /retry <id> · /delete_task <id>
Model: /tier <id> <opus|sonnet|haiku|strong|standard|cheap>
Schedule: /today · /agenda [days] · /event <when> [category] <title> · /deadline <date> [category] <title>
  /remind <when> <text> · /reminders · /unremind <id> · /briefing [HH:MM|off|now]
  /move_event <id> <when> · /cancel_event <id>   (when = YYYY-MM-DD HH:MM, YYYY-MM-DD or HH:MM)
GitHub: /gh_repos · /gh_issues <repo> · /gh_take <repo> <issue> · /gh_ci <repo> [branch] · /gh_audit <repo>
  /review_pr <repo> <number> · /docs_write <repo> [focus] · /portfolio_update [notes]
Research: ask in plain words, e.g. "research X" or "is my idea Y new?" · /papers <keywords>
Scout (daily new papers): /scout_add <topic> · /scout · /scout_remove <id> · /scout_now
Fiverr (drafts only, you send): paste a buyer message and ask for a reply · /fiverr_profile [text]
  /drafts · /draft <id> · /draft_sent <id> · /draft_discard <id>
Dev team (one project at a time, draft PRs only): /project_new <repo> <idea> · /project
  /project_pause · /project_resume · /project_cancel · /milestone_redo <notes> · /milestone_skip
Jobs: paste a posting and say "track this" · /job_add <text|link> · /jobs · /job <id>
  /job_status <id> <status> [note] · /career_profile [text] · /job_watch_add <search> · /job_watch · /job_watch_now
Applications (drafts only): /cv [text] · /apply <job id> [cv|cover|both|answer] [notes] · /app_docs [job id]
Prep: /prep <job id> · /practice <job id|topic> [n] · /study_plan <goal>
Health: /health · /digest · /backup_now · /backups · /restore_test
Email (read-only Gmail): /inbox · /email_reply <id> [notes] · /email_done <id> · /email_check
Files: send any document to save it · /files [folder] · /file <id> · /file_search <words>
  /file_move <id> <folder> · /file_delete <id>
Memory: /note [kind] <text> · /search <words> · /forget <note id>
Approvals: /approvals · /approve <id> · /reject <id>
Spend: /spend
Plug-ins: /plugins · /plugin_approve <name> read|write · /plugin_revoke <name>
Reply to a ❓ question message to answer it."""


class Boss:
    name = "boss"

    def __init__(self, ctx: WorkerContext, budget: BudgetGate,
                 agents: dict[str, str] | None = None) -> None:
        self.ctx = ctx
        self.budget = budget
        # worker name -> description, shown to triage so it can route tasks
        self.agents = agents or {"general": "Any task."}
        self.schedule = None  # ScheduleCommands, attached by the app
        self.github = None    # GitHubCommands, attached by the app
        self.research = None  # ResearchCommands, attached by the app
        self.fiverr = None    # FiverrCommands, attached by the app
        self.devteam = None   # DevTeam, attached by the app
        self.health = None    # HealthCommands, attached by the app
        self.scout = None     # ScoutCommands, attached by the app
        self.jobs = None      # JobCommands, attached by the app
        self.applications = None  # ApplicationCommands, attached by the app
        self.review = None    # ReviewCommands, attached by the app
        self.writers = None   # WriterCommands, attached by the app
        self.prep = None      # PrepCommands, attached by the app
        self.files = None     # FileLibrary, attached by the app
        self.email = None     # EmailCommands, attached by the app

    # ---- free-text messages ----------------------------------------------
    async def handle_message(self, text: str, reply_to_message_id: int | None = None) -> None:
        text = text.strip()
        if not text:
            return
        send = self.ctx.notifier.send
        if reply_to_message_id is not None:
            task = self.ctx.queue.find_by_question_message(reply_to_message_id)
            if task is not None:
                self.ctx.queue.answer(task.id, text)
                await send(f"👍 Thanks. #{task.id} is back in the queue.")
                return
        forced_tier, body = self.ctx.router.split_override(text)
        if forced_tier and not body:
            await send("Add the task after the model name, e.g. \"use opus: draft the abstract\".")
            return
        try:
            result = await self._triage(body)
        except BudgetBlocked as exc:
            await send(f"⛔ {exc.decision.reason}")
            return
        except triage.TriageError as exc:
            await send(str(exc))
            return
        finally:
            await self._budget_alerts()

        if result.action == "answer_question":
            task = self.ctx.queue.find(result.answers_task_id)
            if task is not None and task.status == "needs_input":
                self.ctx.queue.answer(task.id, text)
                await send(f"👍 Thanks. #{task.id} is back in the queue.")
                return
            result.action = "task" if result.description else "answer"

        if forced_tier and result.action == "answer":
            # A model was named, so treat the message as work for that model.
            result.action = "task"
            result.title = result.title or body.split("\n", 1)[0][:60]
            result.description = result.description or body

        if result.action == "answer":
            await send(result.reply or "OK.")
            return

        router = self.ctx.router
        tier = forced_tier or router.tier_for_kind(result.kind)
        estimate = router.estimate_task_cost(
            tier, estimate_tokens(result.description) + 1500)
        model = short_model(router.spec(tier).model) + (" (your choice)" if forced_tier else "")
        owner = result.agent if result.agent in self.agents else "general"
        if result.action == "clarify":
            task = self.ctx.queue.create(
                result.title, result.description or body, tier=tier, kind=result.kind,
                priority=result.priority_number, deadline=result.deadline_iso,
                estimated_cost_usd=estimate, status="needs_input", question=result.reply,
                owner_agent=owner)
            msg_id = await send(f"❓ #{task.id} {result.reply}\n(Reply to this message to answer.)")
            if msg_id is not None:
                self.ctx.queue.set_question_message(task.id, msg_id)
            return

        task = self.ctx.queue.create(
            result.title, result.description or body, tier=tier, kind=result.kind,
            priority=result.priority_number, deadline=result.deadline_iso, estimated_cost_usd=estimate,
            owner_agent=owner)
        log.info("task created", extra={"task_id": task.id, "agent": self.name, "tier": tier,
                                        "forced": bool(forced_tier)})
        worker = "" if owner == "general" else f" for {owner}"
        await send(f"📋 #{task.id} queued{worker}: {task.title}\n{model} · est {usd(estimate)}")

    async def _triage(self, text: str) -> triage.TriageResult:
        settings, ctx = self.ctx.settings, self.ctx
        open_q = "\n".join(f"#{t.id}: {t.question}" for t in ctx.queue.list(["needs_input"], limit=10))
        prompt = triage.build_prompt(
            text, today=ctx.now().astimezone(settings.tz).strftime("%A %Y-%m-%d %H:%M"),
            notes=ctx.memory.context_for(text, settings.memory.context_notes, settings.memory.context_max_chars),
            open_questions=open_q, owner=settings.app.owner_name)
        kinds = list(settings.router.kind_to_tier) or ["routine"]
        agents = "\n".join(f"- {name}: {desc}" for name, desc in self.agents.items())
        system = triage.SYSTEM_PROMPT.format(owner=settings.app.owner_name, kinds=", ".join(kinds),
                                             agents=agents, tz=settings.app.timezone)
        res = await ctx.llm.call(
            tier=ctx.router.triage_tier, system=system, messages=[{"role": "user", "content": prompt}],
            output_format=triage.output_format(kinds, list(self.agents)), agent=self.name,
            purpose="triage", essential=True)
        return triage.parse(res.text, res.stop_reason)

    async def _budget_alerts(self) -> None:
        for threshold in self.budget.pending_alerts():
            await self.ctx.notifier.send(
                budget_alert(threshold, self.budget.spent(), self.budget.cap, self.budget.forecast()))

    # ---- commands (return text to show) -----------------------------------
    def help_text(self) -> str:
        return HELP

    def tasks_text(self) -> str:
        tasks = self.ctx.queue.list(OPEN_STATUSES, limit=15)
        recent = [t for t in self.ctx.queue.list(["done", "failed"], limit=5)]
        lines = ["Open tasks:"] + ([task_line(t) for t in tasks] or ["(none)"])
        if recent:
            lines += ["", "Recent:"] + [task_line(t) for t in recent]
        return "\n".join(lines)

    def status_text(self, task_id: int) -> str:
        task = self.ctx.queue.get(task_id)
        text = task_detail(task, self.ctx.queue.events(task_id))
        if task.result:
            text += f"\n\nResult:\n{task.result}"
        return text

    def spend_text(self) -> str:
        return spend_report(self.budget.breakdown(), self.budget.forecast())

    def cancel(self, task_id: int) -> str:
        self.ctx.queue.cancel(task_id)
        return f"#{task_id} cancelled."

    def set_tier(self, task_id: int, word: str) -> str:
        router = self.ctx.router
        tier = router.resolve_tier(word) if word else None
        if tier is None or tier == router.triage_tier:
            return f"Usage: /tier <id> <model>. Choices: {router.tier_names()}"
        task = self.ctx.queue.get(task_id)
        estimate = router.estimate_task_cost(tier, estimate_tokens(task.description) + 1500)
        self.ctx.queue.set_tier(task_id, tier, estimate)
        return f"#{task_id} now uses {short_model(router.spec(tier).model)} · est {usd(estimate)}"

    def retry(self, task_id: int) -> str:
        self.ctx.queue.retry(task_id)
        return f"#{task_id} re-queued."

    def add_note(self, text: str) -> str:
        words = text.split(maxsplit=1)
        kind = "fact"
        if len(words) == 2 and words[0].lower().rstrip(":") in NOTE_KINDS:
            kind, text = words[0].lower().rstrip(":"), words[1]
        if not text.strip():
            return "Usage: /note [project|decision|preference|fact] <text>"
        title = text.strip().split("\n", 1)[0][:60]
        note = self.ctx.memory.add(kind, title, text)
        return f"📝 Saved {kind} note #{note.id}."

    def search_text(self, query: str) -> str:
        notes = self.ctx.memory.search(query, limit=8)
        if not notes:
            return "No matching notes."
        return "\n".join(f"#{n.id} [{n.kind}] {n.title}: {n.body[:150]}" for n in notes)

    async def forget(self, note_id: int) -> str:
        note = self.ctx.memory.get(note_id)
        if note is None:
            return f"Note #{note_id} not found."
        await self.ctx.request_approval(
            "memory.delete_note", {"note_id": note_id},
            summary=f"Permanently delete note #{note_id} \"{note.title}\". This cannot be undone.",
            requested_by=self.name)
        return "Waiting for your approval."

    async def delete_task(self, task_id: int) -> str:
        task = self.ctx.queue.get(task_id)
        await self.ctx.request_approval(
            "task.delete", {"task_id": task_id},
            summary=f"Permanently delete task #{task_id} \"{task.title}\" and its history. "
                    "Cost records are kept.",
            requested_by=self.name, task_id=task_id)
        return "Waiting for your approval."

    def approvals_text(self) -> str:
        pending = self.ctx.approvals.pending()
        if not pending:
            return "No pending approvals."
        return "\n".join(f"#{a.id} [{a.risk}] {a.summary}" for a in pending)

    async def decide(self, approval_id: int, approve: bool) -> str:
        try:
            _, outcome = await self.ctx.approvals.decide(approval_id, approve)
        except ApprovalError as exc:
            return str(exc)
        return f"Approval #{approval_id}: {outcome}"

    def plugins_text(self) -> str:
        rows = self.ctx.plugins.status()
        if not rows:
            return "No plug-ins installed."
        def access(r) -> str:
            return "read+write" if r.write_approved else "read" if r.read_approved else "off"
        return "\n".join(f"{r.name} [{access(r)}] {r.description}" for r in rows)

    def plugin_approve(self, name: str, level: str) -> str:
        try:
            return self.ctx.plugins.approve(name, level)
        except PluginError as exc:
            return str(exc)

    def plugin_revoke(self, name: str) -> str:
        return self.ctx.plugins.revoke(name)


COMMAND_ERRORS = (TaskNotFound, InvalidTransition, ApprovalError, PluginError, CalendarError,
                  GitHubError, ValueError)
