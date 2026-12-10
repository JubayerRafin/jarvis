"""GitHub plug-in, worker and commands, end to end with a mocked model and a fake GitHub."""

import pytest

from jarvis.app import build_services
from jarvis.boss.telegram_bot import TelegramNotifier, build_application
from tests.fakes import text_response, tool_response
from tests.github_fake import TRAILER, FakeGitHub

PR_ARGS = {"repo": "jarvis", "branch": "docs/setup-steps", "title": "Clarify setup steps",
           "body": "Adds the Hostinger steps.", "commit_message": "Clarify setup steps",
           "files": [{"path": "README.md", "content": "# JARVIS\nSetup on Hostinger.\n"}]}


@pytest.fixture
def fake():
    return FakeGitHub()


@pytest.fixture
def svc(settings, backend, notifier, clock, fake):
    s = build_services(settings, backend, notifier, now=clock, github_token="test-token",
                       github_transport=fake.transport)
    yield s
    s.db.close()


def tool_names(svc, worker):
    tools, _, _ = svc.pool.workers[worker]._tools(svc.ctx)
    return {t["name"] for t in tools}


def test_tools_follow_approval_levels(svc):
    assert not any(n.startswith("gh_") for n in tool_names(svc, "github"))
    svc.plugins.approve("github", "read")
    names = tool_names(svc, "github")
    assert {"gh_list_issues", "gh_read_file", "gh_ci_status", "gh_audit_attribution"} <= names
    assert not {"gh_open_draft_pr", "gh_create_issue", "gh_comment"} & names
    svc.plugins.approve("github", "write")
    assert {"gh_open_draft_pr", "gh_create_issue", "gh_comment"} <= tool_names(svc, "github")
    # Only the github worker ever sees GitHub tools.
    assert not any(n.startswith("gh_") for n in tool_names(svc, "general"))
    assert not any(n.startswith("gh_") for n in tool_names(svc, "schedule"))


async def test_draft_pr_waits_for_approval_then_opens(svc, backend, notifier, fake):
    svc.plugins.approve("github", "read")
    svc.plugins.approve("github", "write")
    svc.queue.create("Docs", "Clarify the setup steps", owner_agent="github", tier="strong")
    backend.work.append(tool_response("gh_open_draft_pr", PR_ARGS, model="claude-opus-5-5"))
    backend.work.append(text_response("Proposed a draft PR; waiting for your approval.", model="claude-opus-5-5"))
    await svc.pool.run_once()

    assert fake.writes() == []                       # nothing sent to GitHub yet
    approval = svc.approvals.pending()[0]
    assert approval.action == "plugin.github.gh_open_draft_pr" and approval.risk == "outward"
    ask = next(m for m in notifier.messages if m["text"].startswith("🔐 Approval"))
    assert "DRAFT pull request in JubayerRafin/jarvis" in ask["text"]
    assert "New branch docs/setup-steps" in ask["text"] and "README.md (3 lines)" in ask["text"]
    assert "Author: Jubayer <mjhossain808@gmail.com>" in ask["text"]
    tool_result = backend.calls[1]["messages"][-1]["content"][0]["content"]
    assert "Nothing has changed" in tool_result

    outcome = await svc.boss.decide(approval.id, True)
    assert "Draft pull request #7 opened: https://github.com/JubayerRafin/jarvis/pull/7" in outcome
    assert [p for _, p in fake.writes()][-1] == "/repos/JubayerRafin/jarvis/pulls"


@pytest.mark.parametrize("change, reason", [
    ({"branch": "main"}, "never writes to main"),
    ({"commit_message": "Docs\n\n" + TRAILER}, "AI attribution"),
    ({"files": [{"path": "../outside", "content": "x"}]}, "safe file path"),
])
async def test_bad_proposals_refused_without_asking(svc, backend, notifier, fake, change, reason):
    svc.plugins.approve("github", "read")
    svc.plugins.approve("github", "write")
    svc.queue.create("Docs", "x", owner_agent="github")
    backend.work.append(tool_response("gh_open_draft_pr", {**PR_ARGS, **change}))
    backend.work.append(text_response("Could not propose that."))
    await svc.pool.run_once()
    result = backend.calls[1]["messages"][-1]["content"][0]
    assert result["is_error"] and result["content"].startswith("Not proposed") and reason in result["content"]
    assert svc.approvals.pending() == [] and fake.requests == []


async def test_worker_reads_issues(svc, backend):
    svc.plugins.approve("github", "read")
    svc.queue.create("Triage issues", "What is open in jarvis?", owner_agent="github")
    backend.work.append(tool_response("gh_list_issues", {"repo": "jarvis"}))
    backend.work.append(text_response("One open issue: #3 Add reminders."))
    await svc.pool.run_once()
    assert backend.calls[1]["messages"][-1]["content"][0]["content"] == "#3 Add reminders [feature]"
    assert svc.queue.get(1).status == "done"


async def test_commands_need_read_approval(svc):
    with pytest.raises(ValueError, match="plugin_approve github read"):
        await svc.boss.github.issues("jarvis")


async def test_read_commands(svc):
    svc.plugins.approve("github", "read")
    gh = svc.boss.github
    assert "JubayerRafin/jarvis · public" in await gh.repos()
    assert "#3 Add reminders" in await gh.issues("jarvis")
    assert await gh.ci("jarvis") == "❌ CI on main: failure · 1 passed · failed: tests · running: deploy"
    audit = await gh.audit("jarvis")
    assert audit.startswith("⚠️ AI attribution found in JubayerRafin/jarvis") and "co-author trailer" in audit
    assert "Usage" in await gh.issues("")


async def test_take_issue_as_task(svc):
    svc.plugins.approve("github", "read")
    out = await svc.boss.github.take("jarvis", "3")
    assert out.startswith("📋 #1 queued for github: JubayerRafin/jarvis#3: Add reminders")
    task = svc.queue.get(1)
    assert task.owner_agent == "github" and task.tier == "strong" and "Need /remind" in task.description
    assert "Usage" in await svc.boss.github.take("jarvis", "x")


def test_plugin_listed_and_commands_registered(svc):
    assert "github [off]" in svc.boss.plugins_text()
    app = build_application("123456789:" + "A" * 35, 42, svc.boss, TelegramNotifier(42))
    commands = {c for g in app.handlers.values() for h in g for c in getattr(h, "commands", ())}
    assert {"gh_repos", "gh_issues", "gh_take", "gh_ci", "gh_audit"} <= commands


async def test_runs_without_token(services):
    services.plugins.approve("github", "read")
    with pytest.raises(Exception, match="GITHUB_TOKEN"):
        await services.boss.github.repos()
