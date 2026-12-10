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
from .plugins import clock
from .plugins.registry import PluginRegistry
from .timeutil import utcnow
from .workers.base import WorkerContext
from .workers.general import GeneralWorker
from .workers.pool import WorkerPool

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


def build_services(settings: Settings, backend: LLMBackend, notifier: Notifier,
                   now: Callable[[], datetime] = utcnow, db: Database | None = None) -> Services:
    db = db or Database(settings.db_path)
    db.migrate()
    queue = TaskQueue(db, now)
    router = ModelRouter(settings)
    budget = BudgetGate(db, settings.budget, settings.tz, now, agent_caps=settings.agent_caps)
    approvals = ApprovalGate(db, settings.approval.expiry_hours, now)
    memory = Memory(db, now)
    plugins = PluginRegistry(db, approvals, now)
    plugins.register(clock.build(settings.tz))
    register_core_actions(approvals, queue, memory)
    llm = LLMClient(backend, router, budget)
    ctx = WorkerContext(settings=settings, queue=queue, router=router, llm=llm, memory=memory,
                        approvals=approvals, plugins=plugins, notifier=notifier)
    pool = WorkerPool(ctx, budget, {"general": GeneralWorker()})
    boss = Boss(ctx, budget)
    return Services(settings, db, queue, router, budget, approvals, memory, plugins, llm, ctx, pool, boss)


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
            await stop.wait()
            await app.updater.stop()
            await app.stop()
        return

    if secrets.anthropic_api_key is None:
        raise SystemExit("ANTHROPIC_API_KEY is not set. See .env.example.")
    notifier = TelegramNotifier(secrets.telegram_allowed_chat_id, settings.telegram.max_message_chars)
    services = build_services(settings, AnthropicBackend(secrets.anthropic_api_key.get_secret_value()), notifier)
    app = build_application(token, secrets.telegram_allowed_chat_id, services.boss, notifier)
    notifier.bind(app.bot)
    async with app:
        await app.start()
        await app.updater.start_polling()
        try:
            await app.bot.set_my_commands(COMMAND_MENU)
        except Exception:
            log.warning("could not set the command menu", exc_info=True)
        log.info("JARVIS online")
        pool_task = asyncio.create_task(services.pool.run_forever(stop))
        await stop.wait()
        log.info("shutting down")
        try:
            await asyncio.wait_for(pool_task, timeout=60)
        except asyncio.TimeoutError:
            pool_task.cancel()
        await app.updater.stop()
        await app.stop()
    services.db.close()
