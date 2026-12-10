"""Web dashboard: Telegram-code login, sessions, CSRF guard, security headers, and the API."""

import asyncio
import re

import pytest
from aiohttp.test_utils import TestClient, TestServer
from pydantic import ValidationError

from jarvis.config import WebConfig
from jarvis.core.kv import KV
from jarvis.web.auth import WebAuth
from jarvis.web.server import STATIC, create_app
from tests.conftest import spend
from tests.fakes import text_response, triage_json

H = {"X-Jarvis": "1"}


@pytest.fixture
async def client(services, notifier, clock):
    auth = WebAuth(services.db, KV(services.db, clock), notifier, 14, clock)
    async with TestClient(TestServer(create_app(services, auth))) as c:
        yield c


def code_from(notifier) -> str:
    return re.search(r"code: (\d{6})", notifier.texts[-1]).group(1)


async def login(client, notifier):
    assert (await client.post("/api/login/request", headers=H)).status == 200
    r = await client.post("/api/login/verify", json={"code": code_from(notifier)}, headers=H)
    assert r.status == 200
    return r


async def test_page_and_static_with_security_headers(client):
    r = await client.get("/")
    assert r.status == 200 and "J.A.R.V.I.S." in await r.text()
    assert "default-src 'self'" in r.headers["Content-Security-Policy"] and r.headers["X-Frame-Options"] == "DENY"
    assert (await client.get("/static/app.js")).status == 200
    assert (await client.get("/api/live")).status == 401


def test_frontend_never_injects_html():
    js = (STATIC / "app.js").read_text(encoding="utf-8")
    assert "innerHTML" not in js and "outerHTML" not in js and "insertAdjacentHTML" not in js
    assert "http://" not in js.replace("http://www.w3.org/2000/svg", "") and "https://" not in js


async def test_login_flow(client, notifier, services):
    assert (await client.post("/api/login/request")).status == 403          # no CSRF header
    r = await login(client, notifier)
    cookie = r.headers["Set-Cookie"]
    assert "HttpOnly" in cookie and "SameSite=Strict" in cookie
    assert (await client.get("/api/live")).status == 200
    assert not any("login code" in m["text"] for m in services.ctx.notifier.recent())   # codes stay out of the feed
    assert (await client.post("/api/logout", headers=H)).status == 200
    assert (await client.get("/api/live")).status == 401


async def test_codes_expire_limit_attempts_and_rate(client, notifier, clock):
    await client.post("/api/login/request", headers=H)
    good = code_from(notifier)
    for _ in range(5):
        await client.post("/api/login/verify", json={"code": "000000" if good != "000000" else "111111"}, headers=H)
    assert (await client.post("/api/login/verify", json={"code": good}, headers=H)).status == 401   # attempts used up
    await client.post("/api/login/request", headers=H)
    clock.advance(minutes=11)
    assert (await client.post("/api/login/verify", json={"code": code_from(notifier)}, headers=H)).status == 401
    for _ in range(3):
        await client.post("/api/login/request", headers=H)
    assert (await client.post("/api/login/request", headers=H)).status == 429     # 5 codes per hour


async def test_session_expires(client, notifier, clock):
    await login(client, notifier)
    clock.advance(days=15)
    assert (await client.get("/api/live")).status == 401


async def test_live_view_and_feed(client, notifier, services):
    await login(client, notifier)
    services.queue.create("Write abstract", "x", owner_agent="general", tier="standard")
    services.queue.claim_next()
    await services.ctx.notifier.send("Hello from JARVIS", buttons=[("✅ Approve", "appr:9:yes")])
    live = await (await client.get("/api/live")).json()
    assert {a["name"] for a in live["agents"]} >= {"general", "schedule", "github", "research", "devteam"}
    general = next(a for a in live["agents"] if a["name"] == "general")
    assert general["state"] == "working" and general["tasks"] == 1
    assert live["tasks"][0]["model"] == "sonnet-5-5" and live["spend"]["cap"] == 100.0
    assert live["timezone"] == "Asia/Seoul"
    feed = await (await client.get("/api/feed")).json()
    assert feed[-1]["text"] == "Hello from JARVIS" and feed[-1]["buttons"] == [["✅ Approve", "appr:9:yes"]]
    assert await (await client.get(f"/api/feed?after={feed[-1]['id']}")).json() == []


async def test_chat_reaches_the_boss(client, notifier, services, backend):
    await login(client, notifier)
    backend.triage.append(text_response(triage_json(action="answer", reply="Good evening.")))
    assert (await client.post("/api/message", json={"text": "hello"}, headers=H)).status == 200
    for _ in range(50):
        await asyncio.sleep(0.01)
        if any(m["text"] == "Good evening." for m in services.ctx.notifier.recent()):
            break
    texts = [m["text"] for m in services.ctx.notifier.recent()]
    assert "› hello" in texts and "Good evening." in texts
    assert (await client.post("/api/message", json={"text": " "}, headers=H)).status == 400


async def test_approvals_tasks_spend_plugins(client, notifier, services):
    await login(client, notifier)
    note = services.memory.add("fact", "Old", "remove")
    await services.boss.forget(note.id)
    approval = (await (await client.get("/api/live")).json())["approvals"][0]
    r = await client.post(f"/api/approvals/{approval['id']}", json={"approve": True}, headers=H)
    assert "deleted" in (await r.json())["result"] and services.memory.get(note.id) is None

    t = services.queue.create("Job", "do it")
    detail = await (await client.get(f"/api/tasks/{t.id}")).json()
    assert detail["description"] == "do it" and detail["events"][0]["event"] == "created"
    r = await client.post(f"/api/tasks/{t.id}", json={"action": "tier", "tier": "opus"}, headers=H)
    assert "opus-5-5" in (await r.json())["result"]
    await client.post(f"/api/tasks/{t.id}", json={"action": "cancel"}, headers=H)
    assert services.queue.get(t.id).status == "cancelled"
    bad = await client.post("/api/tasks/999", json={"action": "cancel"}, headers=H)
    assert bad.status == 400 and "not found" in (await bad.json())["error"]

    spend(services.budget, 1.5, agent="research")
    s = await (await client.get("/api/spend")).json()
    assert s["spent"] == 1.5 and s["daily"][0]["cost"] == 1.5 and s["by_agent"][0]["name"] == "research"

    r = await client.post("/api/plugins/clock", json={"action": "read"}, headers=H)
    assert "approved" in (await r.json())["result"] and services.plugins.is_approved("clock")
    for path in ("/api/agenda", "/api/jobs", "/api/drafts", "/api/notes?q=x", "/api/files", "/api/plugins", "/api/health"):
        assert (await client.get(path)).status == 200, path


def test_dashboard_never_listens_publicly():
    with pytest.raises(ValidationError, match="127.0.0.1"):
        WebConfig(host="0.0.0.0")
    assert WebConfig().host == "127.0.0.1"
