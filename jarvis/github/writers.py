"""Docs writer and portfolio updater (Phase 4 plug-ins).

Both hand a precise task to the github worker, which reads the repository and
proposes the change as a DRAFT pull request the owner approves. They need
GitHub read and write access, plus their own plug-in approval:
/plugin_approve docs_writer read, /plugin_approve portfolio read.
"""

from __future__ import annotations

from ..boss.reports import usd
from ..core.router import estimate_tokens, short_model
from ..plugins.registry import PluginManifest, PluginRegistry
from ..workers.base import WorkerContext

DOCS_TASK = """Write or refresh the documentation of {repo}{focus}.
1. Read the repository first: gh_read_file with an empty path lists the top folder; then read the main modules, config and existing docs.
2. Write a README that a recruiter and a developer both understand: what it does and why, features, setup, usage examples, configuration, how to run the tests, and the project structure. Add docs/ pages only if the project is large.
3. Document only what exists in the code. No invented features, badges, numbers or roadmaps.
4. Propose it with gh_open_draft_pr on a new branch such as docs/readme-refresh, with a short pull request body.
Owner's notes: {notes}"""

PORTFOLIO_TASK = """Update the owner's GitHub profile README in {repo} so it shows their projects well.
1. Read the current README with gh_read_file (path README.md). If the repository has no README, create one.
2. List the owner's repositories with gh_list_repos and read the README of the most important ones to describe them accurately.
3. Projects recently finished by the developer team: {projects}.
4. Update the Projects section: one or two lines per notable project (what it does, main tech, link), most impressive first. Keep the rest of the README as the owner wrote it.
5. Never invent projects, numbers, users or skills. Never mention AI or assistants.
6. Propose it with gh_open_draft_pr on a new branch such as portfolio/update-projects.
Owner's notes: {notes}"""


def manifests() -> list[PluginManifest]:
    return [PluginManifest(name="docs_writer", description="Writes README and docs for a repo as a draft PR."),
            PluginManifest(name="portfolio", description="Updates your GitHub profile README as a draft PR.")]


class WriterCommands:
    def __init__(self, ctx: WorkerContext, plugins: PluginRegistry, projects=None) -> None:
        self.ctx = ctx
        self.plugins = plugins
        self.projects = projects   # devteam ProjectStore, for finished projects

    def _check(self, plugin: str) -> None:
        if not self.plugins.is_approved(plugin, "read"):
            raise ValueError(f"Turn it on first with /plugin_approve {plugin} read.")
        for level in ("read", "write"):
            if not self.plugins.is_approved("github", level):
                raise ValueError(f"This proposes a draft pull request, so it needs /plugin_approve github {level}.")

    def _queue(self, title: str, description: str) -> str:
        router = self.ctx.router
        tier = router.tier_for_kind("writing")
        estimate = router.estimate_task_cost(tier, estimate_tokens(description) + 12000)
        task = self.ctx.queue.create(title, description, owner_agent="github", kind="writing", tier=tier,
                                     estimated_cost_usd=estimate)
        return (f"📋 #{task.id} queued for github: {title}\n{short_model(router.spec(tier).model)} · est "
                f"{usd(estimate)}. You will get the draft pull request to approve.")

    def docs(self, rest: str) -> str:
        repo, _, notes = rest.strip().partition(" ")
        if not repo:
            return "Usage: /docs_write <repo> [what to focus on]"
        self._check("docs_writer")
        focus = f", focusing on: {notes.strip()}" if notes.strip() else ""
        return self._queue(f"Docs for {repo}", DOCS_TASK.format(repo=repo, focus=focus, notes=notes.strip() or "none"))

    def portfolio(self, notes: str = "") -> str:
        self._check("portfolio")
        cfg = self.ctx.settings.github
        repo = self.ctx.settings.portfolio.repo or (f"{cfg.owner}/{cfg.owner}" if cfg.owner else "")
        if not repo:
            return "Set [portfolio] repo (your profile repository) or [github] owner in config.toml."
        finished = []
        if self.projects is not None:
            rows = self.projects.db.query("SELECT name, repo FROM projects WHERE status = 'done' ORDER BY id DESC LIMIT 5")
            finished = [f"{r['name']} ({r['repo']})" for r in rows]
        return self._queue("Update portfolio README", PORTFOLIO_TASK.format(
            repo=repo, projects=", ".join(finished) or "none recorded", notes=notes.strip() or "none"))
