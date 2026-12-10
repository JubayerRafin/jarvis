"""Developer-team orchestration: projects, approvals and commands.

Flow for one project (one at a time):
  /project_new <repo> <idea>  -> the tech lead plans (spec + milestones)
  approve the plan            -> approve milestone 1 (cost shown)
  milestone runs              -> developer builds, reviewer checks, docs as planned
  approve the draft PR        -> PR opened on GitHub; next milestone asks to start
You merge pull requests yourself on GitHub. If the previous PR is not merged
yet, the next milestone builds on its branch (a stacked draft PR).
"""

from __future__ import annotations

import logging
import re

from ..boss.reports import usd
from ..core.approval import ActionSpec, ApprovalGate, Risk
from ..core.queue import TaskQueue
from ..core.router import ModelRouter, short_model
from ..github.client import FileChange
from ..github.plugin import GitHubService, format_ci
from ..workers.base import WorkerContext
from .store import Milestone, Project, ProjectStore

log = logging.getLogger(__name__)

AGENT = "devteam"
DEFAULT_ROLE_TIERS = {"lead": "strong", "developer": "strong", "reviewer": "standard", "docs": "cheap"}
STATUS_ICON = {"planned": "·", "awaiting_start": "🔐", "in_progress": "🔨", "awaiting_pr": "🔐",
               "pr_open": "✅", "needs_changes": "✏️", "skipped": "⏭"}


def slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:30] or "project"


class DevTeam:
    def __init__(self, ctx: WorkerContext, store: ProjectStore, github: GitHubService) -> None:
        self.ctx = ctx
        self.store = store
        self.github = github

    @property
    def queue(self) -> TaskQueue:
        return self.ctx.queue

    @property
    def router(self) -> ModelRouter:
        return self.ctx.router

    def tier(self, role: str) -> str:
        return self.router.tier_for_role(AGENT, role, default=DEFAULT_ROLE_TIERS.get(role, "standard"))

    # ---- estimates ------------------------------------------------------------
    def plan_estimate(self) -> float:
        return self.router.estimate_task_cost(self.tier("lead"), 8000)

    def review_estimate(self) -> float:
        rounds = self.ctx.settings.devteam.review_rounds + 1
        return rounds * self.router.estimate_task_cost(self.tier("reviewer"), 10000)

    def milestone_estimate(self, m: Milestone) -> float:
        return round(self.router.estimate_task_cost(self.tier(m.role), 12000) + self.review_estimate(), 4)

    # ---- GitHub access ----------------------------------------------------------
    def client(self, level: str = "read"):
        if not self.ctx.plugins.is_approved("github", level):
            raise ValueError(f"GitHub {level} access is not approved. Send /plugin_approve github {level}.")
        return self.github.client()

    async def base_for(self, m: Milestone, project: Project) -> str:
        """Build on the previous milestone's branch until its PR is merged."""
        gh = self.client()
        prev = self.store.previous_with_pr(m)
        if prev and prev.pr_number and prev.branch:
            pr = await gh.get_pull(project.repo, prev.pr_number)
            if not pr.get("merged"):
                return prev.branch
        return (await gh.repo(project.repo))["default_branch"]

    # ---- approvals ----------------------------------------------------------------
    def register_actions(self, approvals: ApprovalGate) -> None:
        approvals.register(ActionSpec("devteam.approve_plan", Risk.SPEND, "Approve a project plan.",
                                      self._approve_plan, on_reject=self._reject_plan))
        approvals.register(ActionSpec("devteam.start_milestone", Risk.SPEND, "Start a project milestone.",
                                      self._start_milestone, on_reject=self._reject_start))
        approvals.register(ActionSpec("devteam.open_pr", Risk.OUTWARD, "Open a milestone's draft PR.",
                                      self._open_pr, on_reject=self._reject_pr))

    async def plan_ready(self, project: Project) -> None:
        milestones = self.store.milestones(project.id)
        total = sum(self.milestone_estimate(m) for m in milestones)
        lines = [f"Project plan: {project.name} ({project.repo})", project.spec[:700], "", "Milestones:"]
        lines += [f"{m.idx}. {m.title} [{m.role}] · est {usd(self.milestone_estimate(m))}" for m in milestones]
        lines.append(f"Total about {usd(total)}. Each milestone still asks before it starts.")
        await self.ctx.request_approval("devteam.approve_plan", {"project_id": project.id},
                                        summary="\n".join(lines), requested_by="devteam lead")

    async def request_start(self, project: Project) -> str:
        m = self.store.current(project.id)
        if m is None:
            self.store.update(project.id, status="done")
            return (f"All milestones of {project.name} have draft PRs. Project done. "
                    "Once merged, show it off with /portfolio_update.")
        self.store.update_milestone(m.id, status="awaiting_start")
        model = short_model(self.router.spec(self.tier(m.role)).model)
        await self.ctx.request_approval(
            "devteam.start_milestone", {"milestone_id": m.id},
            summary=(f"Start milestone {m.idx} of {project.name}: {m.title} [{m.role} on {model}]\n"
                     f"{m.description[:500]}\nEstimate {usd(self.milestone_estimate(m))}."),
            requested_by="devteam")
        return f"Milestone {m.idx} is waiting for your approval."

    async def change_set_ready(self, m: Milestone, project: Project) -> None:
        cs = m.changes
        files = ", ".join(f["path"] for f in cs["files"][:10])
        more = f" and {len(cs['files']) - 10} more" if len(cs["files"]) > 10 else ""
        cfg = self.ctx.settings.github
        await self.ctx.request_approval(
            "devteam.open_pr", {"milestone_id": m.id},
            summary=(f"Open a DRAFT pull request in {project.repo}: \"{cs['title']}\"\n"
                     f"Milestone {m.idx}: {m.title}\nNew branch {m.branch} → {m.base}\n"
                     f"Files: {files}{more}\nCommit: {cs['commit_message'].splitlines()[0]}\n"
                     f"Review: {m.review_notes or 'none'}\nAuthor: {cfg.author_name} <{cfg.author_email}>"),
            requested_by="devteam")

    async def _approve_plan(self, p: dict) -> str:
        project = self.store.update(int(p["project_id"]), status="active")
        return "Plan approved. " + await self.request_start(project)

    async def _reject_plan(self, p: dict) -> str:
        self.store.update(int(p["project_id"]), status="cancelled")
        return "Plan rejected and the project closed. Start again with /project_new and a clearer idea."

    async def _start_milestone(self, p: dict) -> str:
        m = self.store.milestone(int(p["milestone_id"]))
        project = self.store.project(m.project_id)
        if project.status != "active":
            return f"{project.name} is {project.status}; nothing started."
        tier = self.tier(m.role)
        task = self.queue.create(
            f"{project.name} · milestone {m.idx}: {m.title}", m.description, owner_agent=AGENT,
            kind="coding", tier=tier, estimated_cost_usd=self.milestone_estimate(m), cost_approved=True)
        self.store.update_milestone(m.id, status="in_progress", task_id=task.id, attempts=m.attempts + 1)
        return f"Milestone {m.idx} started as task #{task.id}."

    async def _reject_start(self, p: dict) -> str:
        m = self.store.milestone(int(p["milestone_id"]))
        self.store.update_milestone(m.id, status="planned")
        self.store.update(m.project_id, status="paused")
        return "Project paused. Continue later with /project_resume."

    async def _open_pr(self, p: dict) -> str:
        m = self.store.milestone(int(p["milestone_id"]))
        project = self.store.project(m.project_id)
        cs = m.changes
        gh = self.client("write")
        out = await gh.open_draft_pr(
            project.repo, branch=m.branch, base=m.base, title=cs["title"], body=cs["body"],
            commit_message=cs["commit_message"],
            files=[FileChange(f["path"], f["content"]) for f in cs["files"]])
        self.store.update_milestone(m.id, status="pr_open", pr_number=out["number"], pr_url=out["url"])
        nxt = await self.request_start(project) if project.status == "active" else "Project is paused."
        return f"Draft PR #{out['number']} opened: {out['url']}\n{nxt}"

    async def _reject_pr(self, p: dict) -> str:
        m = self.store.milestone(int(p["milestone_id"]))
        self.store.update_milestone(m.id, status="needs_changes")
        return (f"Milestone {m.idx} not opened. Say what to change with /milestone_redo <notes>, "
                "or /milestone_skip.")

    # ---- commands ------------------------------------------------------------------
    async def new(self, repo: str, idea: str) -> str:
        if not repo or not idea.strip():
            return "Usage: /project_new <repo> <what to build>. Create the repo on GitHub first."
        active = self.store.active()
        if active:
            return (f"One project at a time: {active.name} is {active.status}. "
                    "Finish it or send /project_cancel first.")
        gh = self.client()
        full = gh.full(repo)
        await gh.repo(full)  # fails clearly if the repo does not exist or is not shared with the token
        name = idea.strip().split("\n", 1)[0][:60]
        project = self.store.create(name, full, idea.strip())
        task = self.queue.create(f"Plan project: {name}", idea.strip(), owner_agent=AGENT, kind="coding",
                                 tier=self.tier("lead"), estimated_cost_usd=self.plan_estimate())
        self.store.update(project.id, plan_task_id=task.id)
        return (f"📦 Project #{project.id} {name} in {full}\nThe tech lead is planning it (task #{task.id}, "
                f"est {usd(self.plan_estimate())}). You will get the plan to approve.")

    async def status(self) -> str:
        project = self.store.active() or self.store.latest()
        if project is None:
            return "No project yet. Start one with /project_new <repo> <what to build>."
        lines = [f"📦 {project.name} · {project.repo} · {project.status}"]
        for m in self.store.milestones(project.id):
            line = f"{STATUS_ICON.get(m.status, '·')} {m.idx}. {m.title} [{m.role}] {m.status}"
            if m.pr_url:
                line += f" · PR #{m.pr_number}"
                try:
                    ci = await self.github.client().ci_status(project.repo, m.branch)
                    line += " · " + format_ci(ci).split(" ")[0]
                except Exception:
                    pass
            lines.append(line)
        return "\n".join(lines)

    def pause(self) -> str:
        project = self.store.active()
        if project is None:
            return "No active project."
        self.store.update(project.id, status="paused")
        return f"{project.name} paused. Pending approvals will not start new work."

    async def resume(self) -> str:
        project = self.store.active()
        if project is None or project.status not in ("paused", "active"):
            return "No paused project to resume."
        project = self.store.update(project.id, status="active")
        m = self.store.current(project.id)
        if m and m.status in ("in_progress", "awaiting_pr"):
            return f"Milestone {m.idx} is already {m.status}."
        return await self.request_start(project)

    def cancel(self) -> str:
        project = self.store.active()
        if project is None:
            return "No active project."
        self.store.update(project.id, status="cancelled")
        return f"{project.name} closed. Its branches and draft PRs stay on GitHub for you to keep or close."

    async def redo(self, notes: str) -> str:
        project = self.store.active()
        m = self.store.current(project.id) if project else None
        if m is None or m.status not in ("needs_changes", "planned"):
            return "No milestone is waiting for changes."
        if not notes.strip():
            return "Usage: /milestone_redo <what to change>"
        self.store.update_milestone(m.id, description=f"{m.description}\n\nChanges requested by the owner:\n{notes}",
                                    status="planned")
        self.store.update(project.id, status="active")
        return await self.request_start(self.store.project(project.id))

    async def skip(self) -> str:
        project = self.store.active()
        m = self.store.current(project.id) if project else None
        if m is None or m.status in ("in_progress", "awaiting_pr"):
            return "Nothing to skip right now."
        self.store.update_milestone(m.id, status="skipped")
        self.store.update(project.id, status="active")
        return f"Milestone {m.idx} skipped. " + await self.request_start(self.store.project(project.id))
