"""Developer team end to end: plan, milestones, review loop, draft PRs, stacking.
Mocked model and fake GitHub; nothing leaves the machine."""

import json
from types import SimpleNamespace as NS

import pytest

from jarvis.app import build_services
from jarvis.boss.telegram_bot import TelegramNotifier, build_application
from tests.fakes import FakeNotifier, text_response, tool_response
from tests.github_fake import AI_TOOL, FakeGitHub

PLAN = {"spec": "A small CLI todo app with SQLite storage. Non-goals: GUI.",
        "milestones": [
            {"title": "Core storage and CLI", "description": "add/list/done commands with tests and CI",
             "role": "developer"},
            {"title": "README and usage", "description": "document setup and usage", "role": "docs"}]}
CHANGE = {"files": [{"path": "todo/cli.py", "content": "def main() -> None:\n    print('todo')\n"},
                    {"path": "tests/test_cli.py", "content": "def test_main():\n    assert True\n"}],
          "commit_message": "Add todo CLI skeleton with tests", "pr_title": "Todo CLI skeleton",
          "pr_body": "Adds the CLI and tests. Run pytest.", "summary": "CLI plus a test"}


class TeamBackend:
    """Scripted answers per role: lead, developer, docs, reviewer."""

    def __init__(self):
        self.calls = []
        self.queues = {"lead": [], "developer": [], "docs": [], "reviewer": []}

    def role(self, kwargs):
        system = kwargs.get("system") or ""
        if "format" in (kwargs.get("output_config") or {}):
            return "reviewer"
        if "tech lead" in system:
            return "lead"
        return "docs" if "docs writer" in system else "developer"

    async def create(self, *, fallback=None, **kwargs):
        role = self.role(kwargs)
        self.calls.append({"role": role, "fallback": fallback, **kwargs})
        return self.queues[role].pop(0)


def review(approved, problems=()):
    return text_response(json.dumps({"approved": approved, "summary": "ok" if approved else "needs work",
                                     "problems": list(problems)}), model="claude-sonnet-5-5")


@pytest.fixture
def fake():
    return FakeGitHub()


@pytest.fixture
def backend3():
    return TeamBackend()


@pytest.fixture
def svc(settings, backend3, clock, fake):
    s = build_services(settings, backend3, FakeNotifier(), now=clock, github_token="t", github_transport=fake.transport)
    s.plugins.approve("github", "read")
    s.plugins.approve("github", "write")
    yield s
    s.db.close()


def pending(svc, action):
    return [a for a in svc.approvals.pending() if a.action == action]


async def approve(svc, action):
    approvals = pending(svc, action)
    assert len(approvals) == 1, [a.action for a in svc.approvals.pending()]
    return await svc.boss.decide(approvals[0].id, True)


async def plan_project(svc, b):
    out = await svc.devteam.new("jarvis", "Build a CLI todo app\nwith SQLite storage")
    assert out.startswith("📦 Project #1 Build a CLI todo app in JubayerRafin/jarvis")
    await svc.pool.run_once()                                   # plan above the ask limit: waits
    await approve(svc, "task.run_expensive")
    b.queues["lead"] += [tool_response("repo_tree", {}, model="claude-opus-5-5"),
                         tool_response("save_plan", PLAN, model="claude-opus-5-5")]
    await svc.pool.run_once()


async def build_milestone(svc, b, role="developer", change=CHANGE, reviews=(True,)):
    b.queues[role].append(tool_response("submit_changes", change))
    for i, ok in enumerate(reviews):
        b.queues["reviewer"].append(review(ok, [] if ok else ["no test for empty input"]))
        if not ok:
            b.queues[role].append(tool_response("submit_changes", change, tool_id=f"toolu_{i + 2}"))
    await svc.pool.run_once()


async def test_full_project_flow(svc, backend3, fake):
    b = backend3
    await plan_project(svc, b)
    plan_msg = next(m for m in svc.ctx.notifier.texts if "Project plan" in m)
    assert "1. Core storage and CLI [developer]" in plan_msg and "2. README and usage [docs]" in plan_msg
    assert "Plan approved. Milestone 1 is waiting" in await approve(svc, "devteam.approve_plan")
    assert "Milestone 1 started as task" in await approve(svc, "devteam.start_milestone")

    # Milestone 1: the reviewer sends it back once, then approves.
    await build_milestone(svc, b, reviews=(False, True))
    assert fake.writes() == []                                    # nothing on GitHub yet
    dev_calls = [c for c in b.calls if c["role"] == "developer"]
    assert all(c["model"] == "claude-opus-5-5" for c in dev_calls)
    feedback = dev_calls[-1]["messages"][2]["content"][-1]["content"]   # user turn after submission 1
    assert "reviewer asked for changes" in feedback and "no test for empty input" in feedback
    pr_ask = pending(svc, "devteam.open_pr")[0].summary
    assert "New branch team/build-a-cli-todo-app-m1 → main" in pr_ask and "Review: passed" in pr_ask
    out = await approve(svc, "devteam.open_pr")
    assert "Draft PR #7 opened" in out and "Milestone 2 is waiting" in out
    assert fake.pulls[0]["draft"] is True and fake.pulls[0]["base"] == "main"

    # Milestone 2 (docs, cheap model) stacks on the unmerged milestone 1 branch.
    await approve(svc, "devteam.start_milestone")
    docs = dict(CHANGE, files=[{"path": "README.md", "content": "# Todo\nUsage: todo add\n"}],
                pr_title="Docs", commit_message="Add README")
    await build_milestone(svc, b, role="docs", change=docs)
    assert all(c["model"] == "claude-haiku-5-5" for c in b.calls if c["role"] == "docs")
    out = await approve(svc, "devteam.open_pr")
    assert "Draft PR #8 opened" in out and "Project done" in out
    assert fake.pulls[1]["base"] == "team/build-a-cli-todo-app-m1"

    status = await svc.devteam.status()
    assert status.startswith("📦 Build a CLI todo app · JubayerRafin/jarvis · done")
    assert "✅ 1. Core storage and CLI [developer] pr_open · PR #7" in status
    assert {r["name"] for r in svc.budget.breakdown()["by_agent"]} == {"devteam"}
    assert svc.budget.breakdown()["by_agent"][0]["cap"] == 30.0
    assert all(c["role"] == "reviewer" or c["model"] != "claude-sonnet-5-5" for c in b.calls)


async def test_merged_pr_means_next_milestone_uses_main(svc, backend3, fake):
    await plan_project(svc, backend3)
    await approve(svc, "devteam.approve_plan")
    await approve(svc, "devteam.start_milestone")
    await build_milestone(svc, backend3)
    await approve(svc, "devteam.open_pr")
    fake.merged.add(7)
    await approve(svc, "devteam.start_milestone")
    await build_milestone(svc, backend3, role="docs")
    assert "→ main" in pending(svc, "devteam.open_pr")[0].summary


async def test_rejected_pr_then_redo_uses_new_branch(svc, backend3, fake):
    await plan_project(svc, backend3)
    await approve(svc, "devteam.approve_plan")
    await approve(svc, "devteam.start_milestone")
    await build_milestone(svc, backend3)
    reject = pending(svc, "devteam.open_pr")[0]
    assert "/milestone_redo" in await svc.boss.decide(reject.id, False)
    assert "waiting for your approval" in await svc.devteam.redo("Use argparse subcommands")
    await approve(svc, "devteam.start_milestone")
    await build_milestone(svc, backend3)
    summary = pending(svc, "devteam.open_pr")[0].summary
    assert "team/build-a-cli-todo-app-m1-r2" in summary
    m = svc.devteam.store.milestones(1)[0]
    assert "Use argparse subcommands" in m.description and m.attempts == 2
    assert fake.writes() == []


async def test_attribution_in_change_is_refused(svc, backend3):
    await plan_project(svc, backend3)
    await approve(svc, "devteam.approve_plan")
    await approve(svc, "devteam.start_milestone")
    bad = dict(CHANGE, commit_message="Add CLI\n\nGenerated with " + AI_TOOL)
    backend3.queues["developer"] += [tool_response("submit_changes", bad), tool_response("submit_changes", CHANGE)]
    backend3.queues["reviewer"].append(review(True))
    await svc.pool.run_once()
    first_result = [c for c in backend3.calls if c["role"] == "developer"][-1]["messages"][2]["content"][0]
    assert first_result["is_error"] and "AI attribution" in first_result["content"]
    assert len(pending(svc, "devteam.open_pr")) == 1


async def test_reject_plan_and_one_project_at_a_time(svc, backend3):
    await plan_project(svc, backend3)
    assert "One project at a time" in await svc.devteam.new("jarvis", "Another idea")
    plan = pending(svc, "devteam.approve_plan")[0]
    assert "project closed" in await svc.boss.decide(plan.id, False)
    assert svc.devteam.store.project(1).status == "cancelled"
    assert "Project #2" in await svc.devteam.new("jarvis", "Another idea")


async def test_pause_blocks_starting(svc, backend3):
    await plan_project(svc, backend3)
    await approve(svc, "devteam.approve_plan")
    assert "paused" in svc.devteam.pause()
    assert "nothing started" in await approve(svc, "devteam.start_milestone")
    assert "waiting for your approval" in await svc.devteam.resume()


async def test_needs_github_access(settings, backend3, clock, fake):
    s = build_services(settings, backend3, FakeNotifier(), now=clock, github_token="t", github_transport=fake.transport)
    with pytest.raises(ValueError, match="plugin_approve github read"):
        await s.devteam.new("jarvis", "x")
    assert "Usage" in await s.devteam.new("", "")
    s.db.close()


def test_devteam_is_not_routed_by_triage_and_commands_exist(svc):
    assert "devteam" not in svc.boss.agents
    app = build_application("123456789:" + "A" * 35, 42, svc.boss, TelegramNotifier(42))
    commands = {c for g in app.handlers.values() for h in g for c in getattr(h, "commands", ())}
    assert {"project_new", "project", "project_pause", "project_resume", "project_cancel",
            "milestone_redo", "milestone_skip"} <= commands
