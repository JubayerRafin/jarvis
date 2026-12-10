"""GitHub client guardrails, against a fake GitHub API."""

import pytest

from jarvis.config import Secrets
from jarvis.github.client import (AttributionBlocked, FileChange, GitHubClient, GitHubError,
                                  ProtectedBranch)
from jarvis.logging_setup import Redactor
from tests.github_fake import AI_NAME, AI_TOOL, TRAILER, FakeGitHub


@pytest.fixture
def fake():
    return FakeGitHub()


@pytest.fixture
def gh(settings, fake):
    return GitHubClient("test-token", settings.github, transport=fake.transport)


def pr_args(**over):
    args = dict(branch="docs/readme-update", title="Update README", body="Explains setup.",
                commit_message="Update README setup steps",
                files=[FileChange("README.md", "# JARVIS\nNew text\n")])
    args.update(over)
    return args


async def test_open_draft_pr_flow(gh, fake):
    out = await gh.open_draft_pr("jarvis", **pr_args())
    assert out == {"url": "https://github.com/JubayerRafin/jarvis/pull/7", "number": 7,
                   "branch": "docs/readme-update", "commit": "new-commit"}
    assert fake.writes() == [
        ("POST", "/repos/JubayerRafin/jarvis/git/trees"),
        ("POST", "/repos/JubayerRafin/jarvis/git/commits"),
        ("POST", "/repos/JubayerRafin/jarvis/git/refs"),
        ("POST", "/repos/JubayerRafin/jarvis/pulls"),
    ]
    bodies = {p: b for m, p, b in fake.requests if m == "POST"}
    commit = bodies["/repos/JubayerRafin/jarvis/git/commits"]
    me = {"name": "Jubayer", "email": "mjhossain808@gmail.com"}
    assert commit["author"] == me and commit["committer"] == me and commit["parents"] == ["base-sha"]
    pr = bodies["/repos/JubayerRafin/jarvis/pulls"]
    assert pr["draft"] is True and pr["base"] == "main" and pr["head"] == "docs/readme-update"
    assert bodies["/repos/JubayerRafin/jarvis/git/refs"] == {"ref": "refs/heads/docs/readme-update",
                                                            "sha": "new-commit"}


async def test_no_merge_delete_or_force_paths_exist(gh):
    for forbidden in ("merge", "delete_branch", "delete_repo", "force_push", "push", "update_ref"):
        assert not hasattr(gh, forbidden)


@pytest.mark.parametrize("branch", ["main", "master", "MAIN"])
async def test_protected_branches_refused_before_any_request(gh, fake, branch):
    with pytest.raises(ProtectedBranch):
        await gh.open_draft_pr("jarvis", **pr_args(branch=branch))
    assert fake.requests == []


async def test_default_branch_refused_even_if_unusual(settings):
    fake = FakeGitHub(default_branch="develop")
    gh = GitHubClient("t", settings.github, transport=fake.transport)
    with pytest.raises(ProtectedBranch):
        await gh.open_draft_pr("jarvis", **pr_args(branch="develop"))
    assert fake.writes() == []


@pytest.mark.parametrize("field, value", [
    ("commit_message", "Update README\n\n" + TRAILER),
    ("body", "Generated with " + AI_TOOL),
    ("title", "Built with " + AI_NAME),
    ("files", [FileChange("README.md", "Thanks to " + AI_TOOL + " for writing this")]),
])
async def test_attribution_blocked_before_any_request(gh, fake, field, value):
    with pytest.raises(AttributionBlocked):
        await gh.open_draft_pr("jarvis", **pr_args(**{field: value}))
    assert fake.requests == []


async def test_existing_branch_not_reused(gh, fake):
    fake.branches["docs/readme-update"] = "other"
    with pytest.raises(GitHubError, match="already exists"):
        await gh.open_draft_pr("jarvis", **pr_args())
    assert fake.writes() == []


@pytest.mark.parametrize("files", [
    [FileChange("/etc/passwd", "x")], [FileChange("../x", "x")], [FileChange(".git/config", "x")], [],
    [FileChange(f"f{i}.txt", "x") for i in range(21)],
])
async def test_unsafe_file_sets_refused(gh, fake, files):
    with pytest.raises(GitHubError):
        await gh.open_draft_pr("jarvis", **pr_args(files=files))
    assert fake.requests == []


async def test_identity_must_be_configured(settings, fake):
    cfg = settings.github.model_copy(update={"author_email": ""})
    gh = GitHubClient("t", cfg, transport=fake.transport)
    with pytest.raises(GitHubError, match="author_email"):
        await gh.open_draft_pr("jarvis", **pr_args())


async def test_issues_and_comments(gh, fake):
    issues = await gh.list_issues("jarvis")
    assert [i["number"] for i in issues] == [3]          # pull requests filtered out
    assert (await gh.create_issue("jarvis", "Bug", "Steps..."))["number"] == 12
    with pytest.raises(AttributionBlocked):
        await gh.create_issue("jarvis", "Bug", "Written by " + AI_NAME)
    assert (await gh.comment("jarvis", 3, "Fixed in #7"))["url"].endswith("#c1")
    with pytest.raises(GitHubError):
        await gh.comment("jarvis", 3, "  ")


async def test_ci_status_summary(gh):
    ci = await gh.ci_status("jarvis")
    assert ci == {"ref": "main", "state": "failure", "failed": ["tests"], "running": ["deploy"], "passed": 1}


async def test_read_file_and_audit(gh):
    assert await gh.read_file("jarvis", "README.md") == "# JARVIS\n"
    problems = await gh.audit_attribution("jarvis")
    assert any("co-author trailer" in p for p in problems)
    assert any("committer" in p and "assistant identity" in p for p in problems)
    assert not any(p.startswith("aaaaaaaaaa") for p in problems)


def test_repo_names(gh):
    assert gh.full("jarvis") == "JubayerRafin/jarvis"
    assert gh.full("someone/thing") == "someone/thing"
    assert gh.full("https://github.com/JubayerRafin/jarvis.git") == "JubayerRafin/jarvis"
    with pytest.raises(GitHubError):
        gh.full("bad name!")


async def test_auth_header_and_missing_token(gh, fake, settings):
    await gh.list_repos()
    assert fake.requests[0][1] == "/user/repos"
    request_headers = gh._http.headers
    assert request_headers["authorization"] == "Bearer test-token"
    assert request_headers["x-github-api-version"] == "2022-11-28"
    with pytest.raises(GitHubError, match="GITHUB_TOKEN"):
        GitHubClient(None, settings.github)


def test_github_tokens_redacted_and_read_from_env(monkeypatch):
    r = Redactor()
    assert "ghp_" not in r("token ghp_" + "a" * 36)
    assert "github_pat_" not in r("token github_pat_" + "B" * 40)
    monkeypatch.setenv("GITHUB_TOKEN", "abc123token")
    assert Secrets.from_env().github_token.get_secret_value() == "abc123token"
