"""A fake GitHub REST API for tests (httpx MockTransport). No network."""

from __future__ import annotations

import base64
import json

import httpx

# Built from pieces so no line in the test sources is itself an attribution line.
AI_NAME = "Cla" + "ude"
AI_TOOL = AI_NAME + " Code"
AI_MAIL = "noreply@" + "anthro" + "pic.com"
TRAILER = "Co-Authored-By: " + AI_NAME + " <" + AI_MAIL + ">"

REPO = "/repos/JubayerRafin/jarvis"


class FakeGitHub:
    def __init__(self, default_branch: str = "main", repo: str = "jarvis", private: bool = False) -> None:
        self.repo_path = f"/repos/JubayerRafin/{repo}"
        self.full_name = f"JubayerRafin/{repo}"
        self.private = private
        self.blobs: dict[str, str] = {}
        self.requests: list[tuple[str, str, object]] = []
        self.default_branch = default_branch
        self.branches = {default_branch: "base-sha"}
        self.files = {"README.md": "# JARVIS\n"}
        self.merged: set[int] = set()
        self.commits = 0
        self.next_pr = 7
        self.pulls: list[dict] = []
        self.head_sha = "head-1"
        self.pr_files = [{"filename": "app/db.py", "status": "modified", "additions": 3, "deletions": 1,
                          "patch": "@@ -1,2 +1,4 @@\n+query = f\"SELECT * FROM users WHERE name = '{name}'\"\n"}]

    @property
    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.handle)

    def writes(self) -> list[tuple[str, str]]:
        return [(m, p) for m, p, _ in self.requests if m != "GET"]

    def handle(self, request: httpx.Request) -> httpx.Response:
        REPO = self.repo_path  # noqa: N806 - shadows the module default
        body = json.loads(request.content) if request.content else None
        m, p = request.method, request.url.path
        self.requests.append((m, p, body))
        ok = lambda data, status=200: httpx.Response(status, json=data)
        if m == "GET" and p == "/user/repos":
            return ok([{"full_name": "JubayerRafin/jarvis", "private": False, "description": "agents",
                        "pushed_at": "2026-12-11T00:00:00Z"}])
        if m == "GET" and p == REPO:
            return ok({"full_name": self.full_name, "default_branch": self.default_branch,
                       "private": self.private})
        if m == "POST" and p == REPO + "/git/blobs":
            sha = f"blob-{len(self.blobs) + 1}"
            self.blobs[sha] = body["content"]
            return ok({"sha": sha}, 201)
        if m == "PATCH" and p.startswith(REPO + "/git/refs/heads/"):
            assert body.get("force") is False, "backups never force-push"
            self.branches[p.split("/heads/", 1)[1]] = body["sha"]
            return ok({"object": {"sha": body["sha"]}})
        if m == "GET" and p.startswith(REPO + "/git/ref/heads/"):
            name = p.split("/heads/", 1)[1]
            if name in self.branches:
                return ok({"object": {"sha": self.branches[name]}})
            return ok({"message": "Not Found"}, 404)
        if m == "GET" and p.startswith(REPO + "/git/commits/"):
            return ok({"tree": {"sha": "base-tree"}})
        if m == "GET" and p.startswith(REPO + "/git/trees/"):
            return ok({"tree": [{"path": "README.md", "type": "blob"}, {"path": "src", "type": "tree"}]})
        if m == "POST" and p == REPO + "/git/trees":
            return ok({"sha": "new-tree"}, 201)
        if m == "POST" and p == REPO + "/git/commits":
            self.commits += 1
            return ok({"sha": "new-commit" if self.commits == 1 else f"new-commit-{self.commits}"}, 201)
        if m == "POST" and p == REPO + "/git/refs":
            self.branches[body["ref"].removeprefix("refs/heads/")] = body["sha"]
            return ok({"ref": body["ref"]}, 201)
        if m == "POST" and p == REPO + "/pulls":
            number, self.next_pr = self.next_pr, self.next_pr + 1
            self.pulls.append({**body, "number": number})
            return ok({"html_url": f"https://github.com/JubayerRafin/jarvis/pull/{number}", "number": number}, 201)
        if m == "GET" and p.startswith(REPO + "/pulls/") and p.endswith("/files"):
            return ok(self.pr_files)
        if m == "GET" and p.startswith(REPO + "/pulls/"):
            number = int(p.rsplit("/", 1)[1])
            return ok({"number": number, "merged": number in self.merged, "title": f"PR {number}",
                       "body": "Adds a feature.", "draft": True, "head": {"sha": self.head_sha, "ref": "feat/x"},
                       "html_url": f"https://github.com/{self.full_name}/pull/{number}"})
        if m == "GET" and p == REPO + "/pulls":
            return ok([{"number": 5, "title": "Add docs", "body": "Clean body", "draft": True,
                        "html_url": "https://github.com/JubayerRafin/jarvis/pull/5",
                        "head": {"ref": "docs/add", "sha": self.head_sha}}])
        if m == "GET" and p == REPO + "/issues":
            return ok([
                {"number": 3, "title": "Add reminders", "body": "Need /remind", "html_url": "https://x/3",
                 "labels": [{"name": "feature"}]},
                {"number": 4, "title": "A PR", "pull_request": {}, "html_url": "https://x/4", "labels": []},
            ])
        if m == "GET" and p == REPO + "/issues/3":
            return ok({"number": 3, "title": "Add reminders", "body": "Need /remind", "state": "open",
                       "html_url": "https://github.com/JubayerRafin/jarvis/issues/3"})
        if m == "POST" and p == REPO + "/issues":
            return ok({"html_url": "https://github.com/JubayerRafin/jarvis/issues/12", "number": 12}, 201)
        if m == "POST" and p == REPO + "/issues/3/comments":
            return ok({"html_url": "https://github.com/JubayerRafin/jarvis/issues/3#c1"}, 201)
        if m == "GET" and p == REPO + "/branches":
            return ok([{"name": n} for n in self.branches])
        if m == "GET" and p.endswith("/check-runs"):
            return ok({"check_runs": [
                {"name": "tests", "status": "completed", "conclusion": "failure"},
                {"name": "lint", "status": "completed", "conclusion": "success"}]})
        if m == "GET" and p.endswith("/status"):
            return ok({"statuses": [{"context": "deploy", "state": "pending"}]})
        if m == "GET" and p == REPO + "/commits":
            return ok([
                {"sha": "a" * 40, "commit": {"message": "Clean commit",
                                             "author": {"name": "Jubayer", "email": "me@example.com"},
                                             "committer": {"name": "Jubayer", "email": "me@example.com"}}},
                {"sha": "b" * 40, "commit": {"message": "Fix\n\n" + TRAILER,
                                             "author": {"name": "Jubayer", "email": "me@example.com"},
                                             "committer": {"name": "claude", "email": "bot@example.com"}}},
            ])
        if m == "GET" and p.startswith(REPO + "/contents/"):
            path = p.split("/contents/", 1)[1]
            if path in self.files:
                return ok({"encoding": "base64",
                           "content": base64.b64encode(self.files[path].encode()).decode()})
            return ok({"message": "Not Found"}, 404)
        return ok({"message": f"Not Found: {m} {p}"}, 404)
