"""Code reviewer (Phase 4 plug-in): reviews pull requests for bugs, missing
tests and security problems, and reports to the owner on Telegram.

Posting the review on GitHub is optional: it is offered only when GitHub write
access is approved, and each post waits for the owner's Approve button. It is
written as the owner, with no mention of AI. Off until
/plugin_approve code_review read.
"""

from __future__ import annotations

import json
import logging

from ..attribution import scan_text
from ..boss.reports import usd
from ..core.budget import BudgetBlocked
from ..core.kv import KV
from ..plugins.registry import PluginManifest, PluginRegistry
from ..workers.base import WorkerContext
from .plugin import GitHubService

log = logging.getLogger(__name__)

REVIEW_PROMPT = """Review this pull request as a senior engineer.
Repository: {repo} · PR #{number}: {title}
Description: {body}

Diff (may be cut off):
{diff}

Look for: bugs and edge cases, security problems (injection, secrets, unsafe shell or file use, auth), missing or weak tests, error handling, and anything that would break CI. Be concrete: name the file, say what is wrong and how to fix it. Do not nitpick style. Write as a colleague; never mention AI or tools."""

REVIEW_FORMAT = {"type": "json_schema", "schema": {
    "type": "object",
    "properties": {
        "verdict": {"type": "string", "enum": ["approve", "changes", "comment"]},
        "summary": {"type": "string"},
        "issues": {"type": "array", "items": {"type": "object", "properties": {
            "severity": {"type": "string", "enum": ["high", "medium", "low"]},
            "file": {"type": "string"}, "problem": {"type": "string"}, "suggestion": {"type": "string"}},
            "required": ["severity", "file", "problem", "suggestion"], "additionalProperties": False}},
        "tests": {"type": "string"}},
    "required": ["verdict", "summary", "issues", "tests"], "additionalProperties": False}}

ICON = {"approve": "✅", "changes": "🛠", "comment": "💬"}
SEVERITY = {"high": "🔴", "medium": "🟠", "low": "🟡"}


def manifest() -> PluginManifest:
    return PluginManifest(name="code_review", description="Reviews pull requests for bugs, tests and security.")


class CodeReviewer:
    def __init__(self, ctx: WorkerContext, github: GitHubService, plugins: PluginRegistry, kv: KV) -> None:
        self.ctx = ctx
        self.github = github
        self.plugins = plugins
        self.kv = kv

    @property
    def cfg(self):
        return self.ctx.settings.code_review

    def problem(self) -> str | None:
        if not self.plugins.is_approved("code_review", "read"):
            return "The code reviewer is off. Turn it on with /plugin_approve code_review read."
        if not self.plugins.is_approved("github", "read"):
            return "The code reviewer needs GitHub access: /plugin_approve github read."
        return None

    async def review(self, repo: str, number: int, *, offer_post: bool = True) -> str:
        problem = self.problem()
        if problem:
            raise ValueError(problem)
        gh = self.github.client()
        full = gh.full(repo)
        pr = await gh.get_pull(full, number)
        files = await gh.pull_files(full, number)
        diff, cut = "", False
        for f in files:
            chunk = f"--- {f['filename']} ({f.get('status')}, +{f.get('additions', 0)}/-{f.get('deletions', 0)})\n" \
                    f"{f.get('patch') or '(binary or too large to show)'}\n"
            if len(diff) + len(chunk) > self.cfg.max_diff_chars:
                cut = True
                break
            diff += chunk
        prompt = REVIEW_PROMPT.format(repo=full, number=number, title=pr.get("title", ""),
                                      body=(pr.get("body") or "")[:2000], diff=diff or "(no changes)")
        tier = self.ctx.router.tier_for_role("code_review", "reviewer", default="standard")
        res = await self.ctx.llm.call(tier=tier, messages=[{"role": "user", "content": prompt}],
                                      output_format=REVIEW_FORMAT, agent="code_review", purpose="review")
        try:
            review = json.loads(res.text)
        except (json.JSONDecodeError, TypeError):
            return f"Could not read the review of {full}#{number}. Try again."
        self.kv.set(f"review.{full}#{number}", (pr.get("head") or {}).get("sha", ""))
        report = self._report(full, number, pr, review, cut, res.cost_usd)
        if offer_post:
            await self._offer_post(full, number, review)
        return report

    def _report(self, full: str, number: int, pr: dict, review: dict, cut: bool, cost: float) -> str:
        lines = [f"{ICON[review['verdict']]} Review of {full}#{number}: {pr.get('title', '')}",
                 review["summary"]]
        for issue in review["issues"][:12]:
            lines.append(f"{SEVERITY[issue['severity']]} {issue['file']}: {issue['problem']}\n   → {issue['suggestion']}")
        if review.get("tests"):
            lines.append(f"Tests: {review['tests']}")
        if cut:
            lines.append(f"(The diff was longer than {self.cfg.max_diff_chars} characters; the rest was not reviewed.)")
        lines.append(f"{pr.get('html_url', '')} · {usd(cost)}")
        return "\n".join(lines)

    def comment_body(self, review: dict) -> str:
        parts = [review["summary"]]
        for issue in review["issues"][:12]:
            parts.append(f"- **{issue['severity']}** `{issue['file']}`: {issue['problem']} Suggestion: {issue['suggestion']}")
        if review.get("tests"):
            parts.append(f"\nTests: {review['tests']}")
        return "\n".join(parts)

    async def _offer_post(self, full: str, number: int, review: dict) -> None:
        if not self.plugins.is_approved("github", "write"):
            return
        body = self.comment_body(review)
        if scan_text(body, "review"):
            return
        await self.ctx.request_approval(
            "plugin.github.gh_comment", {"repo": full, "number": number, "body": body},
            summary=f"Post this review as a comment on {full}#{number}:\n{body[:600]}", requested_by="code_review")

    async def auto_run(self) -> str | None:
        """Review open PRs in [code_review] auto_repos whose latest commit was not reviewed yet."""
        if self.problem() or not self.cfg.auto_repos:
            return None
        reports = []
        gh = self.github.client()
        for repo in self.cfg.auto_repos:
            try:
                full = gh.full(repo)
                for pr in await gh.list_pulls(full):
                    sha = (pr.get("head") or {}).get("sha", "")
                    if sha and self.kv.get(f"review.{full}#{pr['number']}") != sha:
                        reports.append(await self.review(full, pr["number"]))
            except BudgetBlocked:
                break
            except Exception:
                log.warning("auto review failed", extra={"repo": repo}, exc_info=True)
        return "\n\n".join(reports) if reports else None


class ReviewCommands:
    def __init__(self, reviewer: CodeReviewer) -> None:
        self.reviewer = reviewer

    async def review(self, repo: str, number: str) -> str:
        if not repo or not number.isdigit():
            return "Usage: /review_pr <repo> <PR number>"
        return await self.reviewer.review(repo, int(number))
