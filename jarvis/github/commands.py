"""Direct GitHub commands from Telegram. Read-only and model-free (no cost).
They need read access: /plugin_approve github read."""

from __future__ import annotations

from ..core.queue import TaskQueue
from ..core.router import ModelRouter, estimate_tokens, short_model
from ..plugins.registry import PluginRegistry
from ..boss.reports import usd
from .plugin import GitHubService, format_audit, format_ci


class GitHubCommands:
    def __init__(self, service: GitHubService, plugins: PluginRegistry, queue: TaskQueue,
                 router: ModelRouter) -> None:
        self.service = service
        self.plugins = plugins
        self.queue = queue
        self.router = router

    def _client(self):
        if not self.plugins.is_approved("github", "read"):
            raise ValueError("GitHub access is not approved yet. Send /plugin_approve github read first.")
        return self.service.client()

    async def repos(self) -> str:
        repos = await self._client().list_repos()
        return "\n".join(f"{r['full_name']} · {'private' if r.get('private') else 'public'}" for r in repos) \
            or "No repositories."

    async def issues(self, repo: str) -> str:
        if not repo:
            return "Usage: /gh_issues <repo>"
        gh = self._client()
        issues = await gh.list_issues(repo)
        if not issues:
            return f"No open issues in {gh.full(repo)}."
        return f"Open issues in {gh.full(repo)}:\n" + "\n".join(f"#{i['number']} {i['title']}" for i in issues) \
            + "\nTurn one into a task with /gh_take <repo> <number>."

    async def ci(self, repo: str, ref: str = "") -> str:
        if not repo:
            return "Usage: /gh_ci <repo> [branch]"
        return format_ci(await self._client().ci_status(repo, ref or None))

    async def audit(self, repo: str) -> str:
        if not repo:
            return "Usage: /gh_audit <repo>"
        gh = self._client()
        return format_audit(gh.full(repo), await gh.audit_attribution(repo))

    async def take(self, repo: str, number: str) -> str:
        """Turn a GitHub issue into a JARVIS task for the github worker."""
        if not repo or not number.isdigit():
            return "Usage: /gh_take <repo> <issue number>"
        gh = self._client()
        issue = await gh.get_issue(repo, int(number))
        full = gh.full(repo)
        description = (f"GitHub issue {full}#{issue['number']}: {issue['title']}\n{issue.get('html_url', '')}\n\n"
                       f"{(issue.get('body') or '').strip()[:6000]}\n\n"
                       "Work on this issue. If it needs code or doc changes, propose them as a draft pull "
                       "request that mentions the issue number.")
        tier = self.router.tier_for_kind("coding")
        estimate = self.router.estimate_task_cost(tier, estimate_tokens(description) + 3000)
        task = self.queue.create(f"{full}#{issue['number']}: {issue['title']}", description,
                                 owner_agent="github", kind="coding", tier=tier, estimated_cost_usd=estimate)
        return (f"📋 #{task.id} queued for github: {task.title}\n"
                f"{short_model(self.router.spec(tier).model)} · est {usd(estimate)} · change with /tier {task.id} sonnet")
