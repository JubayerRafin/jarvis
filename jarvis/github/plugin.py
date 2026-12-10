"""The GitHub plug-in: read tools and approval-gated write tools.

It is off until the owner sends /plugin_approve github read. Write tools
(draft PR, issue, comment) need /plugin_approve github write as well, and
each single write still waits for an Approve button. Only the github worker
sees these tools.
"""

from __future__ import annotations

import httpx

from ..config import GitHubConfig
from ..plugins.registry import PluginManifest, ToolSpec
from .client import FileChange, GitHubClient, GitHubError

REPO = {"type": "string", "description": "Repository: name (default owner) or owner/name"}


class GitHubService:
    """Creates the API client lazily, so JARVIS runs without a token until GitHub is needed."""

    def __init__(self, cfg: GitHubConfig, token: str | None,
                 transport: httpx.AsyncBaseTransport | None = None) -> None:
        self.cfg = cfg
        self._token = token
        self._transport = transport
        self._client: GitHubClient | None = None

    @property
    def configured(self) -> bool:
        return bool(self._token)

    def client(self) -> GitHubClient:
        if self._client is None:
            self._client = GitHubClient(self._token, self.cfg, transport=self._transport)
        return self._client

    async def aclose(self) -> None:
        if self._client is not None:
            await self._client.aclose()


def _schema(properties: dict, required: list[str]) -> dict:
    return {"type": "object", "properties": properties, "required": required, "additionalProperties": False}


def _files(args: dict) -> list[FileChange]:
    return [FileChange(str(f.get("path", "")), str(f.get("content", ""))) for f in args.get("files") or []]


def build(service: GitHubService) -> PluginManifest:
    gh = service.client

    async def list_repos(args: dict) -> str:
        repos = await gh().list_repos()
        return "\n".join(f"{r['full_name']} · {'private' if r.get('private') else 'public'} · "
                         f"{(r.get('pushed_at') or '')[:10]} · {r.get('description') or ''}"
                         for r in repos) or "No repositories."

    async def list_issues(args: dict) -> str:
        issues = await gh().list_issues(args["repo"], args.get("state") or "open")
        return "\n".join(f"#{i['number']} {i['title']}"
                         + (f" [{', '.join(l['name'] for l in i.get('labels', []))}]" if i.get("labels") else "")
                         for i in issues) or "No issues."

    async def get_issue(args: dict) -> str:
        i = await gh().get_issue(args["repo"], int(args["number"]))
        return f"#{i['number']} {i['title']} ({i.get('state')})\n{i.get('html_url')}\n\n{(i.get('body') or '')[:4000]}"

    async def list_pulls(args: dict) -> str:
        pulls = await gh().list_pulls(args["repo"])
        return "\n".join(f"#{p['number']} {p['title']}{' (draft)' if p.get('draft') else ''} · {p['head']['ref']}"
                         for p in pulls) or "No open pull requests."

    async def list_branches(args: dict) -> str:
        return "\n".join(b["name"] for b in await gh().list_branches(args["repo"])) or "No branches."

    async def ci_status(args: dict) -> str:
        return format_ci(await gh().ci_status(args["repo"], args.get("ref") or None))

    async def read_file(args: dict) -> str:
        text = await gh().read_file(args["repo"], args["path"], args.get("ref") or None)
        return text if len(text) <= 20_000 else text[:20_000] + "\n[truncated]"

    async def audit(args: dict) -> str:
        return format_audit(args["repo"], await gh().audit_attribution(args["repo"]))

    async def open_draft_pr(args: dict) -> str:
        out = await gh().open_draft_pr(
            args["repo"], branch=args["branch"], title=args["title"], body=args.get("body", ""),
            commit_message=args["commit_message"], files=_files(args), base=args.get("base") or None)
        return f"Draft pull request #{out['number']} opened: {out['url']}"

    def validate_pr(args: dict) -> None:
        gh().validate_draft_pr(branch=str(args.get("branch", "")), title=str(args.get("title", "")),
                               body=str(args.get("body", "")), commit_message=str(args.get("commit_message", "")),
                               files=_files(args))
        gh().full(str(args.get("repo", "")))

    def summarize_pr(args: dict) -> str:
        files = _files(args)
        listing = ", ".join(f"{f.path} ({f.content.count(chr(10)) + 1} lines)" for f in files[:8])
        more = f" and {len(files) - 8} more" if len(files) > 8 else ""
        return (f"Open a DRAFT pull request in {gh().full(args['repo'])}: \"{args['title']}\"\n"
                f"New branch {args['branch']} → {args.get('base') or 'default branch'}\n"
                f"Files: {listing}{more}\nCommit: {args['commit_message'].splitlines()[0]}\n"
                f"Author: {service.cfg.author_name} <{service.cfg.author_email}>\n"
                f"{(args.get('body') or '')[:300]}")

    async def create_issue(args: dict) -> str:
        out = await gh().create_issue(args["repo"], args["title"], args.get("body", ""))
        return f"Issue #{out['number']} created: {out['url']}"

    def validate_issue(args: dict) -> None:
        gh().validate_issue(str(args.get("title", "")), str(args.get("body", "")))
        gh().full(str(args.get("repo", "")))

    def summarize_issue(args: dict) -> str:
        return (f"Create a public issue in {gh().full(args['repo'])}: \"{args['title']}\"\n"
                f"{(args.get('body') or '')[:400]}")

    async def comment(args: dict) -> str:
        out = await gh().comment(args["repo"], int(args["number"]), args["body"])
        return f"Comment posted: {out['url']}"

    def validate_comment(args: dict) -> None:
        gh().validate_comment(str(args.get("body", "")))
        gh().full(str(args.get("repo", "")))

    def summarize_comment(args: dict) -> str:
        return f"Comment on {gh().full(args['repo'])}#{args['number']}:\n{str(args.get('body', ''))[:400]}"

    file_item = {"type": "object", "properties": {"path": {"type": "string"}, "content": {"type": "string"}},
                 "required": ["path", "content"], "additionalProperties": False}
    return PluginManifest(
        name="github",
        description="GitHub: repos, issues, PRs, CI (read); draft PRs, issues, comments (write, each approved).",
        agents=("github",),
        tools=(
            ToolSpec("gh_list_repos", "List the owner's repositories.", _schema({}, []), list_repos),
            ToolSpec("gh_list_issues", "List issues in a repository.",
                     _schema({"repo": REPO, "state": {"type": "string", "enum": ["open", "closed", "all"]}},
                             ["repo"]), list_issues),
            ToolSpec("gh_get_issue", "Read one issue.",
                     _schema({"repo": REPO, "number": {"type": "integer"}}, ["repo", "number"]), get_issue),
            ToolSpec("gh_list_pulls", "List open pull requests.", _schema({"repo": REPO}, ["repo"]), list_pulls),
            ToolSpec("gh_list_branches", "List branches.", _schema({"repo": REPO}, ["repo"]), list_branches),
            ToolSpec("gh_ci_status", "CI status of a branch or commit (default branch if empty).",
                     _schema({"repo": REPO, "ref": {"type": "string"}}, ["repo"]), ci_status),
            ToolSpec("gh_read_file", "Read a file or list a directory.",
                     _schema({"repo": REPO, "path": {"type": "string"}, "ref": {"type": "string"}},
                             ["repo", "path"]), read_file),
            ToolSpec("gh_audit_attribution", "Check recent commits and PRs for AI attribution.",
                     _schema({"repo": REPO}, ["repo"]), audit),
            ToolSpec("gh_open_draft_pr",
                     "Propose a change: a NEW branch, one commit with the full new content of each file, and a "
                     "DRAFT pull request. Runs only after the owner approves. Never targets the default branch.",
                     _schema({"repo": REPO, "branch": {"type": "string", "description": "New branch, e.g. docs/update-readme"},
                              "title": {"type": "string"}, "body": {"type": "string"},
                              "commit_message": {"type": "string"},
                              "files": {"type": "array", "items": file_item},
                              "base": {"type": "string", "description": "Optional; default branch if empty"}},
                             ["repo", "branch", "title", "body", "commit_message", "files"]),
                     open_draft_pr, write=True, validate=validate_pr, summarize=summarize_pr),
            ToolSpec("gh_create_issue", "Propose a new issue. Runs only after the owner approves.",
                     _schema({"repo": REPO, "title": {"type": "string"}, "body": {"type": "string"}},
                             ["repo", "title", "body"]),
                     create_issue, write=True, validate=validate_issue, summarize=summarize_issue),
            ToolSpec("gh_comment", "Propose a comment on an issue or PR. Runs only after the owner approves.",
                     _schema({"repo": REPO, "number": {"type": "integer"}, "body": {"type": "string"}},
                             ["repo", "number", "body"]),
                     comment, write=True, validate=validate_comment, summarize=summarize_comment),
        ),
    )


def format_ci(ci: dict) -> str:
    icon = {"success": "✅", "failure": "❌", "pending": "⏳", "none": "➖"}[ci["state"]]
    parts = [f"{icon} CI on {ci['ref']}: {ci['state']}", f"{ci['passed']} passed"]
    if ci["failed"]:
        parts.append("failed: " + ", ".join(ci["failed"]))
    if ci["running"]:
        parts.append("running: " + ", ".join(ci["running"]))
    return " · ".join(parts)


def format_audit(repo: str, problems: list[str]) -> str:
    if not problems:
        return f"✅ No AI attribution found in recent commits and pull requests of {repo}."
    return f"⚠️ AI attribution found in {repo}:\n" + "\n".join(f"• {p}" for p in problems[:20])


__all__ = ["GitHubService", "build", "format_ci", "format_audit", "GitHubError"]
