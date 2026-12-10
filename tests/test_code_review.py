"""Code reviewer: report, optional approved comment, daily auto-review of changed PRs."""

import json

import pytest

from jarvis.app import build_services
from jarvis.boss.telegram_bot import TelegramNotifier, build_application
from tests.fakes import FakeNotifier, text_response
from tests.github_fake import FakeGitHub

REVIEW = {"verdict": "changes", "summary": "SQL is built with an f-string.",
          "issues": [{"severity": "high", "file": "app/db.py", "problem": "SQL injection via name.",
                      "suggestion": "Use a parameterised query."}],
          "tests": "No test covers names with quotes."}


@pytest.fixture
def fake():
    return FakeGitHub()


@pytest.fixture
def svc(settings, backend, clock, fake):
    s = build_services(settings, backend, FakeNotifier(), now=clock, github_token="t", github_transport=fake.transport)
    yield s
    s.db.close()


def ok(svc):
    svc.plugins.approve("code_review", "read")
    svc.plugins.approve("github", "read")


async def test_needs_approvals(svc):
    with pytest.raises(ValueError, match="code_review read"):
        await svc.boss.review.review("jarvis", "7")
    svc.plugins.approve("code_review", "read")
    with pytest.raises(ValueError, match="github read"):
        await svc.boss.review.review("jarvis", "7")
    assert "Usage" in await svc.boss.review.review("jarvis", "x")


async def test_review_report_without_posting(svc, backend, fake):
    ok(svc)
    backend.triage.append(text_response(json.dumps(REVIEW), model="claude-sonnet-5-5"))
    report = await svc.boss.review.review("jarvis", "7")
    assert report.startswith("🛠 Review of JubayerRafin/jarvis#7: PR 7")
    assert "🔴 app/db.py: SQL injection via name.\n   → Use a parameterised query." in report
    assert "Tests: No test covers names with quotes." in report
    prompt = backend.calls[0]["messages"][0]["content"]
    assert "SELECT * FROM users" in prompt and "never mention AI" in prompt
    assert backend.calls[0]["model"] == "claude-sonnet-5-5"
    assert svc.approvals.pending() == [] and fake.writes() == []   # no write access: nothing offered


async def test_posting_is_offered_and_needs_approval(svc, backend, fake):
    ok(svc)
    svc.plugins.approve("github", "write")
    backend.triage.append(text_response(json.dumps(REVIEW)))
    await svc.boss.review.review("jarvis", "3")
    approval = svc.approvals.pending()[0]
    assert approval.action == "plugin.github.gh_comment" and "Post this review" in approval.summary
    assert fake.writes() == []
    assert "Comment posted" in await svc.boss.decide(approval.id, True)
    body = [b for m, p, b in fake.requests if m == "POST" and p.endswith("/issues/3/comments")][0]["body"]
    assert "**high** `app/db.py`" in body


async def test_auto_review_only_changed_prs(svc, backend, fake, clock):
    ok(svc)
    svc.settings.code_review.auto_repos = ["jarvis"]
    backend.triage += [text_response(json.dumps(REVIEW)), text_response(json.dumps(REVIEW))]
    first = await svc.code_reviewer.auto_run()
    assert "Review of JubayerRafin/jarvis#5" in first
    assert await svc.code_reviewer.auto_run() is None            # same head commit: skipped
    fake.head_sha = "head-2"
    assert "Review of JubayerRafin/jarvis#5" in await svc.code_reviewer.auto_run()
    assert len(backend.calls) == 2


def test_registered(svc):
    app = build_application("123456789:" + "A" * 35, 42, svc.boss, TelegramNotifier(42))
    assert "review_pr" in {c for g in app.handlers.values() for h in g for c in getattr(h, "commands", ())}
    assert "code_review [off]" in svc.boss.plugins_text()
