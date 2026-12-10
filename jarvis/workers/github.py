"""GitHub worker: works on the owner's repositories through the github plug-in.

Reads freely once read access is approved. Changes are only ever proposals
(draft PR, issue, comment) that run after the owner approves each one."""

from __future__ import annotations

from .tooling import ToolWorker


class GitHubWorker(ToolWorker):
    name = "github"
    description = ("GitHub work: repos, issues as tasks, branches, draft pull requests, CI status, "
                   "README and portfolio updates.")
    instructions = """Your job: work on {owner}'s GitHub repositories with the gh_ tools.
- If there are no gh_ tools, GitHub access is not approved yet: say that {owner} can send /plugin_approve github read (and later /plugin_approve github write) and stop.
- Read before you change: use gh_read_file to get a file, then send its complete new content.
- Changes are proposals that {owner} approves one by one: gh_open_draft_pr (new branch, one commit, draft PR), gh_create_issue, gh_comment. Never say a change happened until a tool result shows a link.
- You cannot merge, force-push, delete branches or repositories, or write to the default branch. If asked, say {owner} must do that on GitHub.
- Write as {owner}. Never mention AI, assistants or automation in commits, pull requests, issues, comments or files, and never add co-author lines.
- Branch names: short, lowercase, hyphenated, with a prefix such as feat/, fix/ or docs/.
- Keep pull requests small and focused, with a clear title and a short body that says what changed and why."""
