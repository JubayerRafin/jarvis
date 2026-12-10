"""GitHub REST client with JARVIS guardrails.

What it can do: read repos, issues, pull requests, branches, files and CI
status; create an issue; comment; and open a DRAFT pull request from a new
branch with one commit.

What it cannot do, by design: merge, force-push, delete branches or repos,
or write to the default or a protected branch. There is no code path for
those. Every commit uses the owner's configured name and email, and every
outgoing text (commit message, file content, PR, issue, comment) is scanned
for AI attribution before anything is sent.
"""

from __future__ import annotations

import base64
import re
from dataclasses import dataclass
from typing import Any

import httpx

from ..attribution import scan_identity, scan_text
from ..config import GitHubConfig

_REPO = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
_BRANCH = re.compile(r"^[A-Za-z0-9._/-]{1,100}$")


class GitHubError(Exception):
    pass


class AttributionBlocked(GitHubError):
    pass


class ProtectedBranch(GitHubError):
    pass


@dataclass(frozen=True)
class FileChange:
    path: str
    content: str


class GitHubClient:
    def __init__(self, token: str | None, cfg: GitHubConfig,
                 transport: httpx.AsyncBaseTransport | None = None) -> None:
        if not token:
            raise GitHubError("GITHUB_TOKEN is not set. See .env.example.")
        self.cfg = cfg
        self._http = httpx.AsyncClient(
            base_url=cfg.api_url, timeout=30.0, transport=transport,
            headers={"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json",
                     "X-GitHub-Api-Version": "2022-11-28", "User-Agent": "jarvis-agent"})

    async def aclose(self) -> None:
        await self._http.aclose()

    # ---- helpers ------------------------------------------------------------
    def full(self, repo: str) -> str:
        repo = repo.strip().strip("/")
        if repo.startswith("https://github.com/"):
            repo = repo.removeprefix("https://github.com/").removesuffix(".git")
        if "/" not in repo:
            if not self.cfg.owner:
                raise GitHubError("Name the repo as owner/name, or set [github] owner in config.toml.")
            repo = f"{self.cfg.owner}/{repo}"
        if not _REPO.match(repo):
            raise GitHubError(f"Not a repository name: {repo!r}")
        return repo

    async def _req(self, method: str, path: str, *, json: Any = None, params: dict | None = None,
                   ok404: bool = False) -> Any:
        response = await self._http.request(method, path, json=json, params=params)
        if response.status_code == 404 and ok404:
            return None
        if response.status_code >= 400:
            try:
                message = response.json().get("message", "")
            except ValueError:
                message = response.text[:200]
            raise GitHubError(f"GitHub {response.status_code}: {message}")
        return response.json() if response.content else {}

    @staticmethod
    def check_text(*items: tuple[str, str]) -> None:
        """items are (where, text). Raises if any text credits an AI assistant."""
        for where, text in items:
            findings = scan_text(text or "", where)
            if findings:
                raise AttributionBlocked(f"Blocked: AI attribution found in {findings[0]}")

    def identity(self) -> dict[str, str]:
        name, email = self.cfg.author_name.strip(), self.cfg.author_email.strip()
        if not name or not email:
            raise GitHubError("Set [github] author_name and author_email in config.toml.")
        if scan_identity(name, email, "author"):
            raise AttributionBlocked("The commit author must be you, not an AI assistant.")
        return {"name": name, "email": email}

    def check_branch(self, branch: str, default: str | None = None) -> None:
        if not _BRANCH.match(branch) or branch.startswith(("/", "-")) or ".." in branch or branch.endswith("/"):
            raise GitHubError(f"Not a valid branch name: {branch!r}")
        protected = {b.lower() for b in self.cfg.protected_branches}
        if branch.lower() in protected or (default and branch == default):
            raise ProtectedBranch(f"JARVIS never writes to {branch}. Use a new branch and a draft pull request.")

    # ---- reads ----------------------------------------------------------------
    async def repo(self, repo: str) -> dict:
        return await self._req("GET", f"/repos/{self.full(repo)}")

    async def list_repos(self, limit: int = 50) -> list[dict]:
        return await self._req("GET", "/user/repos",
                               params={"affiliation": "owner", "sort": "updated", "per_page": limit})

    async def list_issues(self, repo: str, state: str = "open", limit: int = 30) -> list[dict]:
        items = await self._req("GET", f"/repos/{self.full(repo)}/issues",
                                params={"state": state, "per_page": limit})
        return [i for i in items if "pull_request" not in i]

    async def get_issue(self, repo: str, number: int) -> dict:
        return await self._req("GET", f"/repos/{self.full(repo)}/issues/{int(number)}")

    async def list_pulls(self, repo: str, state: str = "open", limit: int = 30) -> list[dict]:
        return await self._req("GET", f"/repos/{self.full(repo)}/pulls",
                               params={"state": state, "per_page": limit})

    async def list_branches(self, repo: str, limit: int = 50) -> list[dict]:
        return await self._req("GET", f"/repos/{self.full(repo)}/branches", params={"per_page": limit})

    async def read_file(self, repo: str, path: str, ref: str | None = None) -> str:
        data = await self._req("GET", f"/repos/{self.full(repo)}/contents/{path.lstrip('/')}",
                               params={"ref": ref} if ref else None)
        if isinstance(data, list):
            return "Directory:\n" + "\n".join(f"{i['type']}: {i['path']}" for i in data)
        if data.get("encoding") != "base64":
            raise GitHubError(f"{path} is not a regular file")
        return base64.b64decode(data["content"]).decode("utf-8", errors="replace")

    async def ci_status(self, repo: str, ref: str | None = None) -> dict:
        full = self.full(repo)
        ref = ref or (await self.repo(full))["default_branch"]
        checks = await self._req("GET", f"/repos/{full}/commits/{ref}/check-runs", params={"per_page": 50})
        status = await self._req("GET", f"/repos/{full}/commits/{ref}/status")
        failed, running, passed = [], [], 0
        for run in checks.get("check_runs", []):
            if run.get("status") != "completed":
                running.append(run["name"])
            elif run.get("conclusion") in ("success", "neutral", "skipped"):
                passed += 1
            else:
                failed.append(run["name"])
        for s in status.get("statuses", []):
            state = s.get("state")
            if state == "pending":
                running.append(s.get("context", "status"))
            elif state == "success":
                passed += 1
            else:
                failed.append(s.get("context", "status"))
        state = "failure" if failed else "pending" if running else "success" if passed else "none"
        return {"ref": ref, "state": state, "failed": failed, "running": running, "passed": passed}

    async def get_pull(self, repo: str, number: int) -> dict:
        return await self._req("GET", f"/repos/{self.full(repo)}/pulls/{int(number)}")

    async def pull_files(self, repo: str, number: int, limit: int = 100) -> list[dict]:
        """Changed files of a pull request with their patches."""
        return await self._req("GET", f"/repos/{self.full(repo)}/pulls/{int(number)}/files",
                               params={"per_page": limit})

    async def list_tree(self, repo: str, ref: str | None = None, limit: int = 400) -> list[str]:
        """File paths in the repository (empty list for an empty repository)."""
        full = self.full(repo)
        ref = ref or (await self.repo(full))["default_branch"]
        data = await self._req("GET", f"/repos/{full}/git/trees/{ref}", params={"recursive": "1"}, ok404=True)
        if not data:
            return []
        return [i["path"] for i in data.get("tree", []) if i.get("type") == "blob"][:limit]

    async def recent_commits(self, repo: str, limit: int = 30) -> list[dict]:
        return await self._req("GET", f"/repos/{self.full(repo)}/commits", params={"per_page": limit})

    async def audit_attribution(self, repo: str, limit: int = 30) -> list[str]:
        """Read-only check of recent commits and open PRs for AI attribution."""
        full = self.full(repo)
        problems = []
        for c in await self.recent_commits(full, limit):
            sha = c["sha"][:10]
            info = c.get("commit", {})
            for role in ("author", "committer"):
                person = info.get(role) or {}
                for f in scan_identity(person.get("name", ""), person.get("email", ""), f"{sha} {role}"):
                    problems.append(str(f))
            for f in scan_text(info.get("message", ""), f"{sha} message"):
                problems.append(str(f))
        for pr in await self.list_pulls(full, state="all", limit=limit):
            for f in scan_text(f"{pr.get('title', '')}\n{pr.get('body') or ''}", f"PR #{pr['number']}"):
                problems.append(str(f))
        return problems

    # ---- writes: only these exist ------------------------------------------------
    async def commit_to_backup_branch(self, repo: str, branch: str, files: dict[str, bytes],
                                      message: str) -> str:
        """Commit backup files to a backups branch of a PRIVATE repository.

        Fast-forward only (never forced), never the default or a protected
        branch, and the branch name must start with "backups". Old backups
        stay in git history, so nothing is ever deleted."""
        full = self.full(repo)
        info = await self.repo(full)
        if not info.get("private"):
            raise GitHubError(f"{full} is not private. Backups go only to a private repository.")
        if not branch.startswith("backups"):
            raise GitHubError("The backup branch name must start with 'backups'.")
        self.check_branch(branch, info["default_branch"])
        self.check_text(("commit message", message))
        who = self.identity()
        head = await self._req("GET", f"/repos/{full}/git/ref/heads/{branch}", ok404=True)
        parent = (head or await self._req("GET", f"/repos/{full}/git/ref/heads/{info['default_branch']}"))["object"]["sha"]
        base_tree = (await self._req("GET", f"/repos/{full}/git/commits/{parent}"))["tree"]["sha"]
        entries = []
        for path, data in files.items():
            blob = await self._req("POST", f"/repos/{full}/git/blobs",
                                   json={"content": base64.b64encode(data).decode(), "encoding": "base64"})
            entries.append({"path": path, "mode": "100644", "type": "blob", "sha": blob["sha"]})
        tree = await self._req("POST", f"/repos/{full}/git/trees", json={"base_tree": base_tree, "tree": entries})
        commit = await self._req("POST", f"/repos/{full}/git/commits", json={
            "message": message, "tree": tree["sha"], "parents": [parent], "author": who, "committer": who})
        if head:
            await self._req("PATCH", f"/repos/{full}/git/refs/heads/{branch}",
                            json={"sha": commit["sha"], "force": False})
        else:
            await self._req("POST", f"/repos/{full}/git/refs",
                            json={"ref": f"refs/heads/{branch}", "sha": commit["sha"]})
        return commit["sha"]

    def validate_issue(self, title: str, body: str) -> None:
        if not title.strip():
            raise GitHubError("An issue needs a title.")
        self.check_text(("issue title", title), ("issue body", body))

    async def create_issue(self, repo: str, title: str, body: str) -> dict:
        self.validate_issue(title, body)
        issue = await self._req("POST", f"/repos/{self.full(repo)}/issues", json={"title": title, "body": body})
        return {"url": issue["html_url"], "number": issue["number"]}

    def validate_comment(self, body: str) -> None:
        if not body.strip():
            raise GitHubError("A comment cannot be empty.")
        self.check_text(("comment", body))

    async def comment(self, repo: str, number: int, body: str) -> dict:
        self.validate_comment(body)
        out = await self._req("POST", f"/repos/{self.full(repo)}/issues/{int(number)}/comments",
                              json={"body": body})
        return {"url": out["html_url"]}

    def validate_draft_pr(self, *, branch: str, title: str, body: str, commit_message: str,
                          files: list[FileChange]) -> None:
        self.identity()
        self.check_branch(branch)
        if not title.strip() or not commit_message.strip():
            raise GitHubError("A pull request needs a title and a commit message.")
        if not 1 <= len(files) <= self.cfg.max_files_per_pr:
            raise GitHubError(f"Change between 1 and {self.cfg.max_files_per_pr} files per pull request.")
        for f in files:
            parts = f.path.split("/")
            if not f.path or f.path.startswith("/") or ".." in parts or parts[0] == ".git":
                raise GitHubError(f"Not a safe file path: {f.path!r}")
            if len(f.content.encode("utf-8")) > self.cfg.max_file_bytes:
                raise GitHubError(f"{f.path} is larger than {self.cfg.max_file_bytes} bytes.")
        self.check_text(("PR title", title), ("PR body", body), ("commit message", commit_message),
                        *((f.path, f.content) for f in files))

    async def open_draft_pr(self, repo: str, *, branch: str, title: str, body: str, commit_message: str,
                            files: list[FileChange], base: str | None = None) -> dict:
        """New branch from base, one commit with the files, then a draft PR."""
        self.validate_draft_pr(branch=branch, title=title, body=body, commit_message=commit_message, files=files)
        full = self.full(repo)
        default = (await self.repo(full))["default_branch"]
        self.check_branch(branch, default)
        base = base or default
        if await self._req("GET", f"/repos/{full}/git/ref/heads/{branch}", ok404=True):
            raise GitHubError(f"Branch {branch} already exists. Pick a new branch name.")
        base_sha = (await self._req("GET", f"/repos/{full}/git/ref/heads/{base}"))["object"]["sha"]
        base_tree = (await self._req("GET", f"/repos/{full}/git/commits/{base_sha}"))["tree"]["sha"]
        tree = await self._req("POST", f"/repos/{full}/git/trees", json={
            "base_tree": base_tree,
            "tree": [{"path": f.path, "mode": "100644", "type": "blob", "content": f.content} for f in files]})
        who = self.identity()
        commit = await self._req("POST", f"/repos/{full}/git/commits", json={
            "message": commit_message, "tree": tree["sha"], "parents": [base_sha],
            "author": who, "committer": who})
        await self._req("POST", f"/repos/{full}/git/refs",
                        json={"ref": f"refs/heads/{branch}", "sha": commit["sha"]})
        pr = await self._req("POST", f"/repos/{full}/pulls", json={
            "title": title, "body": body, "head": branch, "base": base, "draft": True})
        return {"url": pr["html_url"], "number": pr["number"], "branch": branch, "commit": commit["sha"]}
