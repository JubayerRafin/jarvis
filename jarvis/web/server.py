"""Web dashboard server (aiohttp), running in the bot's own process.

Security:
- Listens on 127.0.0.1 only (config refuses anything else). Outside access is
  through an SSH tunnel, or Caddy with HTTPS in front (web.public = true).
- Login with a one-time code sent to the owner's Telegram; session cookie is
  HttpOnly, SameSite=Strict, and Secure when public.
- Every state-changing request needs the X-Jarvis header, which a cross-site
  form cannot send. Strict Content-Security-Policy; the page loads nothing
  from other sites, and all text is inserted as text, never as HTML.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import timedelta
from pathlib import Path
from typing import Any

from aiohttp import web

from ..core.approval import ApprovalError
from ..core.queue import OPEN_STATUSES, InvalidTransition, TaskNotFound
from ..core.router import short_model
from ..github.client import GitHubError
from ..plugins.registry import PluginError
from ..schedule.calendar import CalendarError
from ..timeutil import iso
from .auth import WebAuth

log = logging.getLogger(__name__)

STATIC = Path(__file__).parent / "static"
COOKIE = "jarvis_session"
_background: set[asyncio.Task] = set()   # keeps fire-and-forget message handling alive

USER_ERRORS = (ValueError, TaskNotFound, InvalidTransition, ApprovalError, PluginError, CalendarError, GitHubError)
CSP = ("default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; connect-src 'self'; "
       "font-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'")


def create_app(services, auth: WebAuth) -> web.Application:
    cfg = services.settings.web

    @web.middleware
    async def guard(request: web.Request, handler):
        path = request.path
        if path.startswith("/api/"):
            if request.method not in ("GET", "HEAD") and request.headers.get("X-Jarvis") != "1":
                return web.json_response({"error": "missing X-Jarvis header"}, status=403)
            if not path.startswith("/api/login") and not auth.valid(request.cookies.get(COOKIE)):
                return web.json_response({"error": "login required"}, status=401)
        try:
            response = await handler(request)
        except USER_ERRORS as exc:
            response = web.json_response({"error": str(exc)}, status=400)
        response.headers["Content-Security-Policy"] = CSP
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        if path.startswith("/api/"):
            response.headers["Cache-Control"] = "no-store"
        elif path == "/" or path.startswith("/static/"):
            response.headers["Cache-Control"] = "no-cache"   # always re-check, so updates show at once
        return response

    app = web.Application(middlewares=[guard], client_max_size=64 * 1024)
    r = app.router
    s = services
    ctx = s.ctx

    async def body(request: web.Request) -> dict:
        try:
            data = await request.json()
        except Exception:
            return {}
        return data if isinstance(data, dict) else {}

    # ---- pages ---------------------------------------------------------------
    async def index(request):
        return web.FileResponse(STATIC / "index.html")
    r.add_get("/", index)
    r.add_static("/static/", STATIC, show_index=False)

    # ---- login -----------------------------------------------------------------
    async def login_request(request):
        ok, message = await auth.request_code()
        return web.json_response({"ok": ok, "message": message}, status=200 if ok else 429)

    async def login_verify(request):
        token = auth.verify(str((await body(request)).get("code", "")))
        if not token:
            return web.json_response({"error": "That code is wrong or expired."}, status=401)
        response = web.json_response({"ok": True})
        response.set_cookie(COOKIE, token, max_age=cfg.session_days * 86400, httponly=True, samesite="Strict",
                            secure=cfg.public, path="/")
        return response

    async def login_status(request):
        return web.json_response({"logged_in": auth.valid(request.cookies.get(COOKIE)),
                                  "owner": s.settings.app.owner_name})

    async def logout(request):
        auth.logout(request.cookies.get(COOKIE))
        response = web.json_response({"ok": True})
        response.del_cookie(COOKIE, path="/")
        return response

    r.add_post("/api/login/request", login_request)
    r.add_post("/api/login/verify", login_verify)
    r.add_get("/api/login/status", login_status)
    r.add_post("/api/logout", logout)

    # ---- live HUD: everything ongoing in one call ----------------------------------
    def task_json(t) -> dict[str, Any]:
        return {"id": t.id, "title": t.title, "status": t.status, "agent": t.owner_agent, "tier": t.tier,
                "model": short_model(s.router.spec(t.tier).model) if t.tier in s.settings.models else t.tier,
                "cost": round(t.cost_usd, 4), "estimate": t.estimated_cost_usd, "deadline": t.deadline,
                "question": t.question, "created_at": t.created_at, "updated_at": t.updated_at}

    async def live(request):
        open_tasks = s.queue.list(OPEN_STATUSES, limit=100)
        agents = []
        for name, worker in s.pool.workers.items():
            mine = [t for t in open_tasks if t.owner_agent == name]
            state = ("working" if any(t.status == "running" for t in mine) else
                     "waiting" if any(t.status in ("needs_input", "awaiting_approval") for t in mine) else
                     "queued" if mine else "idle")
            agents.append({"name": name, "state": state, "tasks": len(mine), "description": worker.description,
                           "on": True})
        b = s.budget.breakdown()
        tz = s.settings.tz
        now_local = ctx.now().astimezone(tz)
        today = [{"id": e.id, "title": e.title, "kind": e.kind, "category": e.category, "start": iso(e.start),
                  "end": iso(e.end), "all_day": e.all_day} for e in s.schedule.agenda(1)]
        upcoming = [{"kind": j.kind, "at": j.run_at, "text": j.payload.get("text", j.payload.get("at", ""))}
                    for j in s.scheduler.pending(limit=12)]
        approvals = [{"id": a.id, "action": a.action, "risk": a.risk, "summary": a.summary,
                      "by": a.requested_by, "expires_at": a.expires_at} for a in s.approvals.pending()]
        last_backup = s.backups.kv.get("health.last_backup") if s.backups else None
        plugins = [{"name": p.name, "read": p.read_approved, "write": p.write_approved} for p in s.plugins.status()]
        project = s.devteam.store.active() or s.devteam.store.latest()
        return web.json_response({
            "now": iso(ctx.now()), "local_time": now_local.strftime("%H:%M"), "local_date": now_local.strftime("%a %d %b"),
            "owner": s.settings.app.owner_name, "timezone": s.settings.app.timezone,
            "agents": agents,
            "tasks": [task_json(t) for t in open_tasks],
            "approvals": approvals,
            "spend": {"spent": b["spent"], "cap": b["cap"], "forecast": s.budget.forecast(),
                      "by_agent": b["by_agent"], "by_model": b["by_model"]},
            "today": today, "upcoming": upcoming,
            "health": {"backup": last_backup, "started_at": iso(s.digest.started_at) if s.digest and s.digest.started_at else None},
            "plugins": plugins,
            "project": ({"name": project.name, "status": project.status, "repo": project.repo,
                         "milestones": [{"idx": m.idx, "title": m.title, "status": m.status, "pr": m.pr_url}
                                        for m in s.devteam.store.milestones(project.id)]} if project else None),
        })
    r.add_get("/api/live", live)

    async def feed(request):
        return web.json_response(ctx.notifier.recent(int(request.query.get("after", 0) or 0)))
    r.add_get("/api/feed", feed)

    async def message(request):
        data = await body(request)
        text = str(data.get("text", "")).strip()[:4000]
        if not text:
            raise ValueError("Type a message first.")
        reply_to = data.get("reply_to")
        # Recorded in the feed so the conversation reads the same on the web.
        ctx.notifier.db.execute("INSERT INTO feed (text, buttons, created_at) VALUES (?,?,?)",
                                (f"› {text}", "[]", iso(ctx.now())))
        job = asyncio.create_task(s.boss.handle_message(text, reply_to_message_id=int(reply_to) if reply_to else None))
        _background.add(job)
        job.add_done_callback(_background.discard)
        return web.json_response({"ok": True})
    r.add_post("/api/message", message)

    # ---- approvals and tasks -----------------------------------------------------
    async def decide(request):
        approve = bool((await body(request)).get("approve"))
        result = await s.boss.decide(int(request.match_info["id"]), approve)
        return web.json_response({"result": result})
    r.add_post("/api/approvals/{id}", decide)

    async def tasks(request):
        which = request.query.get("status", "open")
        statuses = OPEN_STATUSES if which == "open" else None if which == "all" else (which,)
        return web.json_response([task_json(t) for t in s.queue.list(statuses, limit=200)])
    r.add_get("/api/tasks", tasks)

    async def task_detail(request):
        t = s.queue.get(int(request.match_info["id"]))
        return web.json_response({**task_json(t), "description": t.description, "result": t.result, "error": t.error,
                                  "models_used": t.models_used, "input_tokens": t.input_tokens,
                                  "output_tokens": t.output_tokens, "events": s.queue.events(t.id)})
    r.add_get("/api/tasks/{id}", task_detail)

    async def task_action(request):
        task_id = int(request.match_info["id"])
        data = await body(request)
        action = data.get("action")
        if action == "cancel":
            return web.json_response({"result": s.boss.cancel(task_id)})
        if action == "retry":
            return web.json_response({"result": s.boss.retry(task_id)})
        if action == "tier":
            return web.json_response({"result": s.boss.set_tier(task_id, str(data.get("tier", "")))})
        raise ValueError("Unknown action.")
    r.add_post("/api/tasks/{id}", task_action)

    # ---- spend ---------------------------------------------------------------------
    async def spend(request):
        since = iso(ctx.now() - timedelta(days=30))
        daily = [{"day": row["day"], "cost": round(row["cost"], 4)} for row in s.db.query(
            "SELECT substr(created_at, 1, 10) AS day, SUM(cost_usd) AS cost FROM llm_calls WHERE created_at >= ?"
            " GROUP BY day ORDER BY day", (since,))]
        top = [dict(row) for row in s.db.query(
            "SELECT t.id, t.title, t.owner_agent AS agent, SUM(c.cost_usd) AS cost FROM llm_calls c JOIN tasks t"
            " ON t.id = c.task_id WHERE c.created_at >= ? GROUP BY t.id ORDER BY cost DESC LIMIT 8", (since,))]
        b = s.budget.breakdown()
        return web.json_response({**b, "forecast": s.budget.forecast(), "daily": daily, "top_tasks": top,
                                  "warn_at": s.settings.budget.warn_at})
    r.add_get("/api/spend", spend)

    # ---- the rest of JARVIS ------------------------------------------------------------
    async def agenda(request):
        days = min(int(request.query.get("days", 14) or 14), 60)
        events = [{"id": e.id, "title": e.title, "kind": e.kind, "category": e.category, "start": iso(e.start),
                   "end": iso(e.end), "all_day": e.all_day, "location": e.location} for e in s.schedule.agenda(days)]
        reminders = [{"id": j.id, "at": j.run_at, "text": j.payload.get("text", "")} for j in s.scheduler.pending("reminder")]
        return web.json_response({"events": events, "reminders": reminders, "timezone": s.settings.app.timezone})
    r.add_get("/api/agenda", agenda)

    async def jobs(request):
        rows = s.jobs.store.list(limit=200) if s.jobs else []
        return web.json_response([{"id": j.id, "company": j.company, "role": j.role, "status": j.status,
                                   "deadline": j.deadline, "fit": j.fit_score, "fit_reason": j.fit_reason,
                                   "url": j.url, "location": j.location} for j in rows])
    r.add_get("/api/jobs", jobs)

    async def drafts(request):
        rows = s.db.query("SELECT * FROM drafts ORDER BY id DESC LIMIT 60")
        return web.json_response([{"id": d["id"], "channel": d["channel"], "kind": d["kind"], "title": d["title"],
                                   "recipient": d["recipient"], "status": d["status"], "body": d["body"],
                                   "created_at": d["created_at"]} for d in rows])
    r.add_get("/api/drafts", drafts)

    async def notes(request):
        q = request.query.get("q", "").strip()
        found = s.memory.search(q, 20) if q else s.memory.recent(20)
        return web.json_response([{"id": n.id, "kind": n.kind, "title": n.title, "body": n.body, "tags": n.tags,
                                   "created_at": n.created_at} for n in found])
    r.add_get("/api/notes", notes)

    async def files(request):
        rows = s.db.query("SELECT id, name, folder, size, tags, summary, created_at FROM files"
                          " WHERE status = 'active' ORDER BY id DESC LIMIT 100")
        return web.json_response([dict(row) for row in rows])
    r.add_get("/api/files", files)

    async def plugins(request):
        return web.json_response([{"name": p.name, "description": p.description, "read": p.read_approved,
                                   "write": p.write_approved, "write_tools": p.write_tools} for p in s.plugins.status()])
    r.add_get("/api/plugins", plugins)

    async def plugin_action(request):
        name, action = request.match_info["name"], (await body(request)).get("action")
        if action in ("read", "write"):
            return web.json_response({"result": s.plugins.approve(name, action)})
        if action == "revoke":
            return web.json_response({"result": s.plugins.revoke(name)})
        raise ValueError("Unknown action.")
    r.add_post("/api/plugins/{name}", plugin_action)

    async def health(request):
        return web.json_response({"text": s.digest.health_text() if s.digest else "", "digest": s.digest.text() if s.digest else ""})
    r.add_get("/api/health", health)

    return app


async def start(services, auth: WebAuth) -> web.AppRunner:
    cfg = services.settings.web
    runner = web.AppRunner(create_app(services, auth), access_log=None)
    await runner.setup()
    await web.TCPSite(runner, cfg.host, cfg.port).start()
    log.info("dashboard listening", extra={"host": cfg.host, "port": cfg.port})
    return runner
