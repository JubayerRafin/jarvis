"""Email triage: read-only Gmail, sorting, quiet runs, job links, reply drafts, schedule."""

import base64
import json
import sys
from pathlib import Path

import httpx
import pytest
from pydantic import SecretStr

from jarvis.app import build_services
from jarvis.boss.telegram_bot import TelegramNotifier, build_application
from jarvis.config import Secrets
from jarvis.mail.gmail import GmailClient, GmailError
from tests.conftest import spend
from tests.fakes import FakeNotifier, text_response

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import gmail_auth  # noqa: E402

MAILS = {
    "m1": ("Prof. Kim <kim@uni.example>", "Thesis meeting", "Can we meet next week about your thesis?"),
    "m2": ("Naver Recruiting <jobs@naver.example>", "Interview invitation", "We would like to invite you on 2026-12-18."),
    "m3": ("Newsletter <news@x.example>", "Weekly digest", "Top stories this week"),
    "m4": ("Fiverr <noreply@fiverr.example>", "New message from buyer", "Sam sent you a message"),
}


class FakeGoogle:
    def __init__(self, ids=("m1", "m2", "m3", "m4")):
        self.ids, self.token_calls, self.requests = list(ids), 0, []

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append((request.method, request.url.path))
        if request.url.host == "oauth2.googleapis.com":
            self.token_calls += 1
            return httpx.Response(200, json={"access_token": "at", "expires_in": 3600})
        assert request.method == "GET", "Gmail is read-only"
        assert request.headers["authorization"] == "Bearer at"
        path = request.url.path
        if path.endswith("/messages"):
            return httpx.Response(200, json={"messages": [{"id": i, "threadId": f"t{i}"} for i in self.ids]})
        mid = path.rsplit("/", 1)[1]
        sender, subject, snippet = MAILS[mid]
        if request.url.params.get("format") == "full":
            data = base64.urlsafe_b64encode(f"Full text: {snippet}".encode()).decode().rstrip("=")
            return httpx.Response(200, json={"id": mid, "snippet": snippet, "payload": {
                "mimeType": "multipart/alternative", "parts": [{"mimeType": "text/plain", "body": {"data": data}}]}})
        return httpx.Response(200, json={"id": mid, "threadId": f"t{mid}", "snippet": snippet, "payload": {"headers": [
            {"name": "From", "value": sender}, {"name": "Subject", "value": subject},
            {"name": "Date", "value": "Fri, 11 Dec 2026 09:00:00 +0900"}]}})

    @property
    def transport(self):
        return httpx.MockTransport(self.handle)


SECRETS = Secrets(anthropic_api_key=None, telegram_bot_token=None, telegram_allowed_chat_id=None,
                  gmail_client_id="cid", gmail_client_secret=SecretStr("csecret"),
                  gmail_refresh_token=SecretStr("rtoken"))


def sorted_reply(*items):
    return text_response(json.dumps({"items": [
        {"number": n, "category": c, "summary": s, "needs_reply": r, "date": d, "company": co}
        for n, c, s, r, d, co in items]}))


@pytest.fixture
def google():
    return FakeGoogle()


@pytest.fixture
def svc(settings, backend, clock, google):
    s = build_services(settings, backend, FakeNotifier(), now=clock, secrets=SECRETS, gmail_transport=google.transport)
    yield s
    s.db.close()


def on(svc):
    svc.plugins.approve("email", "read")


async def test_needs_approval_and_secrets(svc, settings, backend, clock):
    assert "plugin_approve email read" in await svc.boss.email.check()
    with pytest.raises(ValueError):
        svc.boss.email.inbox()
    bare = build_services(settings, backend, FakeNotifier(), now=clock)
    bare.plugins.approve("email", "read")
    assert "Gmail is not connected" in await bare.boss.email.check()
    with pytest.raises(GmailError):
        GmailClient(None, None, None)
    bare.db.close()


async def test_sorting_is_quiet_for_noise_and_links_jobs(svc, backend, google):
    on(svc)
    svc.plugins.approve("jobs", "read")
    svc.jobs.save("Naver", "NLP Intern")
    backend.triage.append(sorted_reply(
        (1, "reply_needed", "wants a meeting time next week", True, "", ""),
        (2, "job", "interview invitation", True, "2026-12-18", "Naver"),
        (3, "newsletter", "weekly news", False, "", ""),
        (4, "fiverr", "buyer Sam sent a message", True, "", "")))
    message = await svc.boss.email.check()
    lines = message.splitlines()
    assert lines[0] == "📬 Inbox · 3 need you · 1 skipped"
    assert "↩️ #1 Prof. Kim — Thesis meeting: wants a meeting time next week" in message
    assert "💼 #2 Naver Recruiting — Interview invitation: interview invitation (job #1 (Naver) · date 2026-12-18)" in message
    assert "Weekly digest" not in message
    prompt = backend.calls[0]["messages"][0]["content"]
    assert "Can we meet next week" in prompt and "Full text" not in prompt      # previews only
    assert backend.calls[0]["model"] == "claude-haiku-5-5"
    assert await svc.boss.email.check() == "Nothing new that needs you."      # already sorted
    assert len(backend.calls) == 1 and google.token_calls == 1                 # token reused
    assert all(m == "GET" for m, p in google.requests if "gmail" in p)


async def test_newsletters_only_is_quiet(svc, backend):
    on(svc)
    svc.email._transport = FakeGoogle(ids=("m3",)).transport
    backend.triage.append(sorted_reply((1, "newsletter", "news", False, "", "")))
    assert await svc.email.run() is None


async def test_budget_block_leaves_mail_unsorted(svc, backend):
    on(svc)
    spend(svc.budget, 100.0)
    assert await svc.email.run() is None
    assert svc.db.query_one("SELECT COUNT(*) AS n FROM email_items")["n"] == 0


async def test_reply_draft_and_done(svc, backend, google):
    on(svc)
    backend.triage.append(sorted_reply((1, "reply_needed", "meeting", True, "", ""), (2, "ignore", "", False, "", ""),
                                       (3, "ignore", "", False, "", ""), (4, "fiverr", "buyer", True, "", "")))
    await svc.email.run()
    backend.work.append(text_response("Dear Prof. Kim,\nTuesday 3pm works for me.\nBest, Jubayer",
                                      model="claude-sonnet-5-5"))
    out = await svc.boss.email.reply("1 say Tuesday 3pm")
    assert out.startswith("Draft #1")
    notifier = svc.ctx.notifier
    assert notifier.texts[-2].startswith("✉️ Reply draft #1 to Prof. Kim") and "send it yourself" in notifier.texts[-2]
    assert notifier.texts[-1].startswith("Dear Prof. Kim")
    prompt = backend.calls[-1]["messages"][0]["content"]
    assert "Full text: Can we meet" in prompt and "say Tuesday 3pm" in prompt
    backend.work.append(text_response("Hi Sam, contact me on WhatsApp for faster replies."))
    assert "broke Fiverr rules" in await svc.boss.email.reply("4")
    assert svc.boss.email.done(1) == "#1 cleared." and "#1" not in svc.boss.email.inbox()
    assert "Usage" in await svc.boss.email.reply("x")


async def test_three_daily_slots(svc, backend, clock):
    svc.ensure_health_jobs()
    slots = sorted(j.payload["at"] for j in svc.scheduler.pending("email"))
    assert slots == ["08:00", "13:00", "19:00"]
    svc.ensure_health_jobs()
    assert len(svc.scheduler.pending("email")) == 3                          # not duplicated


def test_auth_script_helpers(tmp_path):
    verifier, challenge = gmail_auth.pkce_pair()
    assert len(verifier) >= 43 and challenge != verifier
    url = gmail_auth.auth_url("cid", "http://127.0.0.1:5555", challenge, "st")
    assert "gmail.readonly" in url and "access_type=offline" in url and "code_challenge_method=S256" in url
    env = tmp_path / ".env"
    env.write_text("TELEGRAM_BOT_TOKEN=x\nGMAIL_REFRESH_TOKEN=old\n", encoding="utf-8")
    gmail_auth.write_env(env, {"GMAIL_REFRESH_TOKEN": "new", "GMAIL_CLIENT_ID": "cid"})
    assert env.read_text(encoding="utf-8").splitlines() == ["TELEGRAM_BOT_TOKEN=x", "GMAIL_REFRESH_TOKEN=new",
                                                            "GMAIL_CLIENT_ID=cid"]


def test_registered(svc):
    app = build_application("123456789:" + "A" * 35, 42, svc.boss, TelegramNotifier(42))
    assert {"inbox", "email_reply", "email_done", "email_check"} <= {
        c for g in app.handlers.values() for h in g for c in getattr(h, "commands", ())}
    assert "email [off]" in svc.boss.plugins_text()
