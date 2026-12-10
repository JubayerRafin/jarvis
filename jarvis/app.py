"""Wiring: builds every service from settings. Used by the real app and by
tests (with a fake model backend and a fake notifier)."""

from __future__ import annotations

import asyncio
import logging
import signal
from dataclasses import dataclass
from datetime import datetime
from typing import Callable

from .boss.boss import Boss
from .boss.notifier import Notifier
from .config import Secrets, Settings
from .core.approval import ActionSpec, ApprovalGate, Risk
from .core.budget import BudgetGate
from .core.db import Database
from .core.llm import AnthropicBackend, LLMBackend, LLMClient
from .core.memory import Memory
from .core.queue import TaskQueue
from .core.router import ModelRouter
from .core.scheduler import Job, Scheduler
from .devteam.store import ProjectStore
from .devteam.team import DevTeam
from .fiverr.commands import FiverrCommands
from .fiverr.drafts import DraftStore
from .github import plugin as github_plugin
from .github.commands import GitHubCommands
from .github.review import CodeReviewer, ReviewCommands
from .github.review import manifest as review_manifest
from .github.writers import WriterCommands
from .github.writers import manifests as writer_manifests
from .core.kv import KV
from .health.backup import BackupManager
from .health.digest import Digest, HealthCommands
from .health.watchdog import Heartbeat, end_run, sd_notify, start_run
from .web import server as web_server
from .web.auth import WebAuth
from .web.feed import FeedNotifier
from .plugins import clock
from .research import papers as papers_plugin
from .research import web as web_plugin
from .research.commands import ResearchCommands
from .applications.helper import ApplicationCommands, ApplicationHelper
from .applications.helper import manifest as applications_manifest
from .jobs.store import JobStore
from .jobs.tracker import JobCommands, JobTracker, JobWatch
from .jobs.tracker import manifest as jobs_manifest
from .research.scout import Scout, ScoutCommands, ScoutStore
from .research.scout import manifest as scout_manifest
from .plugins.registry import PluginRegistry
from .schedule.briefing import Briefing
from .schedule.calendar import LocalCalendar
from .schedule.commands import ScheduleCommands
from .schedule.service import ScheduleService
from .timeutil import parse_iso, utcnow
from .workers.base import WorkerContext
from .workers.devteam import DevTeamWorker
from .workers.fiverr import FiverrWorker
from .files.library import FileLibrary
from .mail.triage import EmailCommands, EmailTriage
from .mail.triage import manifest as email_manifest
from .files.library import manifest as files_manifest
from .prep import PrepCommands
from .workers.applications import ApplicationsWorker
from .workers.coach import CoachWorker
from .workers.coach import manifest as prep_manifest
from .workers.jobs import JobsWorker
from .workers.general import GeneralWorker
from .workers.github import GitHubWorker
from .workers.research import ResearchWorker
from .workers.pool import WorkerPool
from .workers.schedule import ScheduleWorker

log = logging.getLogger(__name__)


@dataclass
class Services:
    settings: Settings
    db: Database
    queue: TaskQueue
    router: ModelRouter
    budget: BudgetGate
    approvals: ApprovalGate
    memory: Memory
    plugins: PluginRegistry
    llm: LLMClient
    ctx: WorkerContext
    pool: WorkerPool
    boss: Boss
    calendar: LocalCalendar
    scheduler: Scheduler
    schedule: ScheduleService
    briefing: Briefing
    github: github_plugin.GitHubService
    papers: papers_plugin.PaperSearch
    drafts: DraftStore
    devteam: DevTeam
    backups: BackupManager | None = None
    digest: Digest | None = None
    scout: Scout | None = None
    jobs: JobTracker | None = None
    email: EmailTriage | None = None
    applications_helper: ApplicationHelper | None = None
    code_reviewer: CodeReviewer | None = None

    def ensure_health_jobs(self) -> None:
        """Nightly backup and the daily digest check (it sends only on the configured weekday)."""
        for kind, hhmm in (("backup", self.settings.backup.time), ("digest", self.settings.digest.time),
                           ("scout", self.settings.scout.time), ("jobwatch", self.settings.jobs.watch_time),
                           ("pr_review", self.settings.code_review.auto_time)):
            hour, _, minute = hhmm.partition(":")
            self.scheduler.ensure_daily(kind, int(hour), int(minute))
        for slot in self.settings.email.check_times:
            hour, _, minute = slot.partition(":")
            self.scheduler.ensure_daily("email", int(hour), int(minute), {"at": slot})

    def ensure_briefing(self) -> Job:
        """Create the daily briefing job the first time; keeps your /briefing setting after that."""
        hour, _, minute = self.settings.schedule.briefing_time.partition(":")
        return self.scheduler.ensure_daily("briefing", int(hour), int(minute))


def register_core_actions(approvals: ApprovalGate, queue: TaskQueue, memory: Memory) -> None:
    def delete_note(p: dict) -> str:
        note_id = int(p["note_id"])
        return f"Note #{note_id} deleted." if memory.delete(note_id) else f"Note #{note_id} was already gone."

    def delete_task(p: dict) -> str:
        task_id = int(p["task_id"])
        if queue.get(task_id).status == "running":
            raise ValueError(f"Task #{task_id} is running; /cancel it first")
        queue.delete(task_id)
        return f"Task #{task_id} deleted. Its cost records are kept."

    def run_expensive(p: dict) -> str:
        task = queue.approve_cost(int(p["task_id"]))
        return f"Task #{task.id} approved and queued."

    def skip_expensive(p: dict) -> str:
        task = queue.cancel(int(p["task_id"]))
        return f"Task #{task.id} cancelled. Nothing was spent on it."

    approvals.register(ActionSpec("memory.delete_note", Risk.IRREVERSIBLE,
                                  "Permanently delete a memory note. payload: {note_id}", delete_note))
    approvals.register(ActionSpec("task.delete", Risk.IRREVERSIBLE,
                                  "Permanently delete a task. payload: {task_id}", delete_task))
    approvals.register(ActionSpec("task.run_expensive", Risk.SPEND,
                                  "Run a task estimated above the ask limit.", run_expensive,
                                  on_reject=skip_expensive))


def register_schedule_actions(approvals: ApprovalGate, schedule: ScheduleService) -> None:
    def move_event(p: dict) -> str:
        end = parse_iso(p["end"]) if p.get("end") else None
        event = schedule.move_event(int(p["event_id"]), parse_iso(p["start"]), end)
        return f"Moved: {schedule.fmt_event(event)}"

    def cancel_event(p: dict) -> str:
        event = schedule.cancel_event(int(p["event_id"]))
        return f"Cancelled: {schedule.fmt_event(event)}"

    approvals.register(ActionSpec("calendar.move_event", Risk.SENSITIVE,
                                  "Move a calendar event to a new time.", move_event))
    approvals.register(ActionSpec("calendar.cancel_event", Risk.SENSITIVE,
                                  "Cancel a calendar event.", cancel_event))


def build_services(settings: Settings, backend: LLMBackend, notifier: Notifier,
                   now: Callable[[], datetime] = utcnow, db: Database | None = None,
                   github_token: str | None = None, github_transport=None,
                   papers_transport=None, secrets: Secrets | None = None, gmail_transport=None) -> Services:
    db = db or Database(settings.db_path)
    db.migrate()
    notifier = FeedNotifier(db, notifier, now)   # the web dashboard shows everything sent to Telegram
    queue = TaskQueue(db, now)
    router = ModelRouter(settings)
    budget = BudgetGate(db, settings.budget, settings.tz, now, agent_caps=settings.agent_caps)
    approvals = ApprovalGate(db, settings.approval.expiry_hours, now)
    memory = Memory(db, now)
    plugins = PluginRegistry(db, approvals, now)
    plugins.register(clock.build(settings.tz))
    github = github_plugin.GitHubService(settings.github, github_token, github_transport)
    plugins.register(github_plugin.build(github))
    plugins.register(web_plugin.build(settings.research))
    paper_search = papers_plugin.PaperSearch(transport=papers_transport)
    plugins.register(papers_plugin.build(paper_search))
    plugins.register(scout_manifest())
    plugins.register(jobs_manifest())
    plugins.register(applications_manifest())
    plugins.register(review_manifest())
    plugins.register(prep_manifest())
    plugins.register(files_manifest())
    plugins.register(email_manifest())
    for writer_manifest in writer_manifests():
        plugins.register(writer_manifest)
    register_core_actions(approvals, queue, memory)
    llm = LLMClient(backend, router, budget)
    calendar = LocalCalendar(db, settings.tz, now)
    scheduler = Scheduler(db, settings.tz, now, settings.schedule.catchup_hours)
    schedule = ScheduleService(settings, calendar, scheduler, queue, now)
    register_schedule_actions(approvals, schedule)

    async def send_reminder(job: Job, late) -> None:
        await notifier.send(schedule.reminder_text(job, late))
    scheduler.register("reminder", send_reminder)

    ctx = WorkerContext(settings=settings, queue=queue, router=router, llm=llm, memory=memory,
                        approvals=approvals, plugins=plugins, notifier=notifier, now=now)
    drafts = DraftStore(db, now)
    job_tracker = JobTracker(ctx, JobStore(db, now), schedule, KV(db, now), plugins)
    app_helper = ApplicationHelper(ctx, drafts, job_tracker, KV(db, now), plugins)
    devteam = DevTeam(ctx, ProjectStore(db, now), github)
    devteam.register_actions(approvals)
    workers = {"general": GeneralWorker(), "schedule": ScheduleWorker(schedule), "github": GitHubWorker(),
               "research": ResearchWorker(), "fiverr": FiverrWorker(drafts), "devteam": DevTeamWorker(devteam),
               "jobs": JobsWorker(job_tracker), "applications": ApplicationsWorker(app_helper),
               "coach": CoachWorker(app_helper, schedule)}
    pool = WorkerPool(ctx, budget, workers)
    boss = Boss(ctx, budget, {name: w.description for name, w in workers.items() if w.routable})
    briefing = Briefing(ctx, budget, schedule)
    boss.schedule = ScheduleCommands(ctx, schedule, briefing)
    boss.github = GitHubCommands(github, plugins, queue, router)
    boss.research = ResearchCommands(paper_search, plugins)
    boss.fiverr = FiverrCommands(ctx, drafts)
    boss.devteam = devteam
    boss.writers = WriterCommands(ctx, plugins, devteam.store)

    async def send_briefing(job: Job, late) -> None:
        await notifier.send(await briefing.compose(settings.schedule.briefing_uses_model))
    scheduler.register("briefing", send_briefing)

    services = Services(settings, db, queue, router, budget, approvals, memory, plugins, llm, ctx, pool, boss,
                        calendar, scheduler, schedule, briefing, github, paper_search, drafts, devteam)
    kv = KV(db, now)
    services.backups = BackupManager(settings, db, kv, github, plugins, now)
    services.digest = Digest(ctx, budget, services.backups, scheduler, now)
    boss.health = HealthCommands(services.digest, services.backups)

    async def nightly_backup(job: Job, late) -> None:
        result = await services.backups.run()
        if result.upload_error:
            await notifier.send(f"⚠️ {result.text()}")
        if services.backups.restore_test_due():
            ok, message = services.backups.restore_test()
            if not ok:
                await notifier.send(message)

    async def weekly_digest(job: Job, late) -> None:
        local = now().astimezone(settings.tz)
        if local.strftime("%a") == settings.digest.weekday[:3].title():
            await notifier.send(services.digest.text())

    services.scout = Scout(ctx, ScoutStore(db, now), paper_search, plugins)
    services.jobs = job_tracker
    job_watch = JobWatch(job_tracker)
    boss.jobs = JobCommands(job_tracker, job_watch)
    boss.applications = ApplicationCommands(app_helper)
    boss.prep = PrepCommands(ctx, plugins, job_tracker.store)
    boss.files = FileLibrary(ctx, db, plugins, settings.data_path / "files", now)
    boss.files.register_actions(approvals)
    email_triage = EmailTriage(ctx, db, plugins, secrets, drafts, job_tracker.store, gmail_transport, now)
    boss.email = EmailCommands(email_triage)
    services.applications_helper = app_helper

    async def job_watch_run(job: Job, late) -> None:
        if now().astimezone(settings.tz).strftime("%a") in settings.jobs.watch_days:
            message = await job_watch.run()
            if message:
                await notifier.send(message)
    boss.scout = ScoutCommands(services.scout)

    async def daily_scout(job: Job, late) -> None:
        message = await services.scout.run()
        if message:
            await notifier.send(message)

    scheduler.register("backup", nightly_backup)
    scheduler.register("digest", weekly_digest)
    scheduler.register("scout", daily_scout)
    scheduler.register("jobwatch", job_watch_run)

    reviewer = CodeReviewer(ctx, github, plugins, KV(db, now))
    boss.review = ReviewCommands(reviewer)
    services.code_reviewer = reviewer

    async def auto_review(job: Job, late) -> None:
        message = await reviewer.auto_run()
        if message:
            await notifier.send(message)

    scheduler.register("pr_review", auto_review)
    services.email = email_triage

    async def email_check(job: Job, late) -> None:
        message = await email_triage.run()
        if message:
            await notifier.send(message)

    scheduler.register("email", email_check)
    return services


def _install_signal_handlers(stop: asyncio.Event) -> None:
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, stop.set)
        except (NotImplementedError, RuntimeError):
            pass  # Windows: Ctrl+C raises KeyboardInterrupt instead


async def run_bot(settings: Settings, secrets: Secrets) -> None:
    from .boss.telegram_bot import (COMMAND_MENU, TelegramNotifier, build_application,
                                    build_setup_application)

    if secrets.telegram_bot_token is None:
        raise SystemExit("TELEGRAM_BOT_TOKEN is not set. See .env.example.")
    token = secrets.telegram_bot_token.get_secret_value()
    stop = asyncio.Event()
    _install_signal_handlers(stop)

    if secrets.telegram_allowed_chat_id is None:
        log.warning("setup mode: TELEGRAM_ALLOWED_CHAT_ID not set; /start replies with your chat ID")
        app = build_setup_application(token)
        async with app:
            await app.start()
            await app.updater.start_polling()
            sd_notify("READY=1")
            beat = Heartbeat(settings.data_path, settings.health.heartbeat_seconds, lambda: app.updater.running)
            beat_task = asyncio.create_task(beat.run_forever(stop))
            await stop.wait()
            sd_notify("STOPPING=1")
            await beat_task
            await app.updater.stop()
            await app.stop()
        return

    if secrets.anthropic_api_key is None:
        raise SystemExit("ANTHROPIC_API_KEY is not set. See .env.example.")
    unclean = start_run(settings.data_path)
    notifier = TelegramNotifier(secrets.telegram_allowed_chat_id, settings.telegram.max_message_chars)
    github_token = secrets.github_token.get_secret_value() if secrets.github_token else None
    services = build_services(settings, AnthropicBackend(secrets.anthropic_api_key.get_secret_value()), notifier,
                              github_token=github_token, secrets=secrets)
    app = build_application(token, secrets.telegram_allowed_chat_id, services.boss, notifier)
    notifier.bind(app.bot)
    async with app:
        await app.start()
        await app.updater.start_polling()
        try:
            await app.bot.set_my_commands(COMMAND_MENU)
        except Exception:
            log.warning("could not set the command menu", exc_info=True)
        briefing_job = services.ensure_briefing()
        services.ensure_health_jobs()
        sd_notify("READY=1")
        log.info("JARVIS online", extra={"next_briefing": briefing_job.run_at, "unclean_restart": unclean})
        if unclean:
            await notifier.send("⚠️ JARVIS restarted after an unexpected stop. It is running again; "
                                "send /health for details.")
        beat = Heartbeat(settings.data_path, settings.health.heartbeat_seconds, lambda: app.updater.running)
        beat_task = asyncio.create_task(beat.run_forever(stop))
        services.digest.started_at = beat.started_at
        web_runner = None
        if settings.web.enabled:
            auth = WebAuth(services.db, KV(services.db), notifier, settings.web.session_days)
            try:
                web_runner = await web_server.start(services, auth)
            except OSError:
                log.exception("dashboard could not start (port in use?)")
        pool_task = asyncio.create_task(services.pool.run_forever(stop))
        sched_task = asyncio.create_task(
            services.scheduler.run_forever(stop, settings.schedule.check_seconds))
        await stop.wait()
        log.info("shutting down")
        sd_notify("STOPPING=1")
        try:
            await asyncio.wait_for(asyncio.gather(pool_task, sched_task, beat_task), timeout=60)
        except asyncio.TimeoutError:
            pool_task.cancel()
            sched_task.cancel()
            beat_task.cancel()
        if web_runner is not None:
            await web_runner.cleanup()
        await app.updater.stop()
        await app.stop()
    await services.github.aclose()
    await services.papers.aclose()
    await services.email.aclose()
    services.db.close()
    end_run(settings.data_path)
