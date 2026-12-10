"""Telegram layer. Only the owner's chat ID is served; everyone else is ignored.
Uses long polling, so the VPS needs no open inbound port."""

from __future__ import annotations

import logging
from typing import Awaitable, Callable

from telegram import BotCommand, InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.ext import (Application, ApplicationBuilder, CallbackQueryHandler, CommandHandler,
                          ContextTypes, MessageHandler, filters)

from .boss import COMMAND_ERRORS, Boss
from .notifier import Buttons, split_message

log = logging.getLogger(__name__)

COMMAND_MENU = [
    BotCommand("today", "Today's plan, deadlines and what is waiting"),
    BotCommand("agenda", "Events for the next days: /agenda 14"),
    BotCommand("remind", "Reminder: /remind 19:00 call home"),
    BotCommand("tasks", "Open and recent tasks"),
    BotCommand("health", "System health"),
    BotCommand("status", "Task detail: /status <id>"),
    BotCommand("spend", "Spend this month"),
    BotCommand("tier", "Change a task's model: /tier <id> opus"),
    BotCommand("approvals", "Pending approvals"),
    BotCommand("note", "Save a note"),
    BotCommand("search", "Search notes"),
    BotCommand("help", "All commands"),
]


class TelegramNotifier:
    def __init__(self, chat_id: int, max_chars: int = 3500) -> None:
        self.chat_id = chat_id
        self.max_chars = max_chars
        self.bot = None

    def bind(self, bot) -> None:
        self.bot = bot

    async def send(self, text: str, *, buttons: Buttons | None = None) -> int | None:
        if self.bot is None:
            raise RuntimeError("TelegramNotifier is not bound to a bot")
        chunks = split_message(text, self.max_chars)
        markup = (InlineKeyboardMarkup([[InlineKeyboardButton(label, callback_data=data)
                                         for label, data in buttons]]) if buttons else None)
        message_id = None
        for i, chunk in enumerate(chunks):
            msg = await self.bot.send_message(
                chat_id=self.chat_id, text=chunk,
                reply_markup=markup if i == len(chunks) - 1 else None)
            message_id = msg.message_id
        return message_id


def _int_arg(context: ContextTypes.DEFAULT_TYPE, index: int = 0) -> int:
    try:
        return int(context.args[index])
    except (IndexError, ValueError, TypeError):
        raise ValueError("Please give a number, e.g. /status 12") from None


def _str_arg(context: ContextTypes.DEFAULT_TYPE, index: int) -> str:
    args = context.args or []
    return args[index] if len(args) > index else ""


def _rest(context: ContextTypes.DEFAULT_TYPE) -> str:
    """Everything after the command, with line breaks kept."""
    raw = context.chat_data.get("_raw_text", "") if context.chat_data is not None else ""
    parts = raw.split(maxsplit=1)
    return parts[1] if len(parts) > 1 else ""


def build_application(token: str, allowed_chat_id: int, boss: Boss,
                      notifier: TelegramNotifier) -> Application:
    app = ApplicationBuilder().token(token).build()
    only_owner = filters.Chat(chat_id=allowed_chat_id)

    def command(fn: Callable[[ContextTypes.DEFAULT_TYPE], Awaitable[str] | str]):
        async def handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
            if context.chat_data is not None and update.effective_message is not None:
                context.chat_data["_raw_text"] = update.effective_message.text or ""
            try:
                out = fn(context)
                if hasattr(out, "__await__"):
                    out = await out
            except COMMAND_ERRORS as exc:
                out = str(exc)
            await notifier.send(out)
        return handler

    text_after = lambda c: " ".join(c.args or [])
    routes: dict[str, Callable] = {
        "start": lambda c: boss.help_text(),
        "help": lambda c: boss.help_text(),
        "tasks": lambda c: boss.tasks_text(),
        "status": lambda c: boss.status_text(_int_arg(c)),
        "spend": lambda c: boss.spend_text(),
        "cancel": lambda c: boss.cancel(_int_arg(c)),
        "retry": lambda c: boss.retry(_int_arg(c)),
        "tier": lambda c: boss.set_tier(_int_arg(c), _str_arg(c, 1)),
        "delete_task": lambda c: boss.delete_task(_int_arg(c)),
        "note": lambda c: boss.add_note(_rest(c) or text_after(c)),
        "search": lambda c: boss.search_text(text_after(c)),
        "forget": lambda c: boss.forget(_int_arg(c)),
        "approvals": lambda c: boss.approvals_text(),
        "approve": lambda c: boss.decide(_int_arg(c), True),
        "reject": lambda c: boss.decide(_int_arg(c), False),
        "plugins": lambda c: boss.plugins_text(),
        "plugin_approve": lambda c: boss.plugin_approve(
            (c.args or [""])[0], (c.args or ["", "read"])[1] if len(c.args or []) > 1 else "read"),
        "plugin_revoke": lambda c: boss.plugin_revoke((c.args or [""])[0]),
    }
    if boss.schedule is not None:
        sched = boss.schedule
        routes.update({
            "today": lambda c: sched.today(),
            "agenda": lambda c: sched.agenda(_str_arg(c, 0)),
            "event": lambda c: sched.add_event(list(c.args or []), "event"),
            "deadline": lambda c: sched.add_event(list(c.args or []), "deadline"),
            "remind": lambda c: sched.remind(list(c.args or [])),
            "reminders": lambda c: sched.reminders(),
            "unremind": lambda c: sched.unremind(_int_arg(c)),
            "briefing": lambda c: sched.briefing_setting(_str_arg(c, 0)),
            "move_event": lambda c: sched.move_event(list(c.args or [])),
            "cancel_event": lambda c: sched.cancel_event(_int_arg(c)),
        })
    if boss.github is not None:
        gh = boss.github
        routes.update({
            "gh_repos": lambda c: gh.repos(),
            "gh_issues": lambda c: gh.issues(_str_arg(c, 0)),
            "gh_take": lambda c: gh.take(_str_arg(c, 0), _str_arg(c, 1)),
            "gh_ci": lambda c: gh.ci(_str_arg(c, 0), _str_arg(c, 1)),
            "gh_audit": lambda c: gh.audit(_str_arg(c, 0)),
        })
    if boss.research is not None:
        routes["papers"] = lambda c: boss.research.papers(" ".join(c.args or []))
    if boss.devteam is not None:
        team = boss.devteam

        def project_new(c):
            rest = _rest(c)
            repo, _, idea = rest.partition(" ")
            return team.new(repo.strip(), idea)

        routes.update({
            "project_new": project_new,
            "project": lambda c: team.status(),
            "project_pause": lambda c: team.pause(),
            "project_resume": lambda c: team.resume(),
            "project_cancel": lambda c: team.cancel(),
            "milestone_redo": lambda c: team.redo(_rest(c)),
            "milestone_skip": lambda c: team.skip(),
        })
    if boss.scout is not None:
        sc = boss.scout
        routes.update({
            "scout_add": lambda c: sc.add(_rest(c) or " ".join(c.args or [])),
            "scout": lambda c: sc.list(),
            "scout_remove": lambda c: sc.remove(_int_arg(c)),
            "scout_now": lambda c: sc.now(),
        })
    if boss.jobs is not None:
        jb = boss.jobs

        def job_status(c):
            args = list(c.args or [])
            note = _rest(c).split(maxsplit=2)[2] if len(args) > 2 else ""
            return jb.status(_int_arg(c), _str_arg(c, 1), note)

        routes.update({
            "jobs": lambda c: jb.list(),
            "job": lambda c: jb.show(_int_arg(c)),
            "job_add": lambda c: jb.add(_rest(c)),
            "job_status": job_status,
            "career_profile": lambda c: jb.profile(_rest(c)),
            "job_watch_add": lambda c: jb.watch_add(_rest(c)),
            "job_watch": lambda c: jb.watch_list(),
            "job_watch_remove": lambda c: jb.watch_remove(_int_arg(c)),
            "job_watch_now": lambda c: jb.watch_now(),
        })
    if boss.applications is not None:
        ap = boss.applications
        routes.update({
            "cv": lambda c: ap.cv(_rest(c)),
            "apply": lambda c: ap.apply(_rest(c) or " ".join(c.args or [])),
            "app_docs": lambda c: ap.docs(_str_arg(c, 0)),
        })
    if boss.writers is not None:
        routes["docs_write"] = lambda c: boss.writers.docs(_rest(c))
        routes["portfolio_update"] = lambda c: boss.writers.portfolio(_rest(c))
    if boss.prep is not None:
        routes["prep"] = lambda c: boss.prep.prep(_rest(c))
        routes["practice"] = lambda c: boss.prep.practice(_rest(c))
        routes["study_plan"] = lambda c: boss.prep.study_plan(_rest(c))
    if boss.email is not None:
        em = boss.email
        routes.update({
            "inbox": lambda c: em.inbox(),
            "email_reply": lambda c: em.reply(_rest(c)),
            "email_done": lambda c: em.done(_int_arg(c)),
            "email_check": lambda c: em.check(),
        })
    if boss.files is not None:
        lib = boss.files
        routes.update({
            "files": lambda c: lib.list(_str_arg(c, 0)),
            "file": lambda c: lib.show(_int_arg(c)),
            "file_search": lambda c: lib.search(" ".join(c.args or [])),
            "file_move": lambda c: lib.move(_int_arg(c), _str_arg(c, 1)),
            "file_delete": lambda c: lib.request_delete(_int_arg(c)),
        })
    if boss.review is not None:
        routes["review_pr"] = lambda c: boss.review.review(_str_arg(c, 0), _str_arg(c, 1))
    if boss.health is not None:
        hc = boss.health
        routes.update({
            "health": lambda c: hc.health(),
            "digest": lambda c: hc.weekly(),
            "backup_now": lambda c: hc.backup_now(),
            "backups": lambda c: hc.list(),
            "restore_test": lambda c: hc.restore_test(),
        })
    if boss.fiverr is not None:
        fv = boss.fiverr
        routes.update({
            "fiverr_profile": lambda c: fv.profile(_rest(c)),
            "drafts": lambda c: fv.list(),
            "draft": lambda c: fv.show(_int_arg(c)),
            "draft_sent": lambda c: fv.mark(_int_arg(c), "sent"),
            "draft_discard": lambda c: fv.mark(_int_arg(c), "discarded"),
        })
    for name, fn in routes.items():
        app.add_handler(CommandHandler(name, command(fn), filters=only_owner))

    async def on_text(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        msg = update.effective_message
        reply_to = msg.reply_to_message.message_id if msg.reply_to_message else None
        await boss.handle_message(msg.text or "", reply_to_message_id=reply_to)

    async def on_button(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        query = update.callback_query
        if update.effective_chat is None or update.effective_chat.id != allowed_chat_id:
            await query.answer()
            return
        _, approval_id, choice = query.data.split(":")
        await query.answer()
        await query.edit_message_reply_markup(reply_markup=None)
        await notifier.send(await boss.decide(int(approval_id), choice == "yes"))

    async def on_error(update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
        log.error("telegram handler error", exc_info=context.error)

    app.add_handler(MessageHandler(only_owner & filters.TEXT & ~filters.COMMAND, on_text))

    if boss.files is not None:
        async def on_document(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
            msg = update.effective_message
            problem = boss.files.problem()
            if problem:
                await notifier.send(problem)
                return
            doc = msg.document
            if doc.file_size and doc.file_size > boss.files.cfg.max_bytes:
                await notifier.send("That file is too large for a Telegram bot to download (20 MB).")
                return
            data = bytes(await (await doc.get_file()).download_as_bytearray())
            await notifier.send(await boss.files.ingest(doc.file_name or "file", data, msg.caption or ""))

        app.add_handler(MessageHandler(only_owner & filters.Document.ALL, on_document))
    app.add_handler(CallbackQueryHandler(on_button, pattern=r"^appr:\d+:(yes|no)$"))
    app.add_error_handler(on_error)
    return app


def build_setup_application(token: str) -> Application:
    """First-run mode: no chat ID configured yet. /start replies with the
    sender's chat ID and nothing else works."""
    app = ApplicationBuilder().token(token).build()

    async def start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        await update.effective_message.reply_text(
            f"Your chat ID is {update.effective_chat.id}. Put it in TELEGRAM_ALLOWED_CHAT_ID "
            "and restart the service.")

    app.add_handler(CommandHandler("start", start))
    return app
