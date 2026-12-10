"""Developer-team worker: tech lead (plans), developer and docs writer (build),
reviewer/QA (checks). It never writes to GitHub itself; finished work
becomes a draft-PR approval request handled by jarvis.devteam.team."""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from typing import Awaitable, Callable

from ..core.llm import echo_content
from ..core.queue import Task
from ..devteam.store import Milestone, Project
from ..devteam.team import AGENT, DevTeam, slug
from ..github.client import FileChange, GitHubError
from .base import Worker, WorkerContext, WorkerOutcome
from .tooling import tool_def

log = logging.getLogger(__name__)

LEAD_PROMPT = """You are the tech lead of a small professional developer team building {owner}'s project.
Project idea: {goal}
Repository: {repo} (it may be empty).
- Look at the repository first with repo_tree and read_file.
- Write a short spec: goal, scope, main components, tech choices, and non-goals.
- Split the work into 3 to {max_m} milestones. Each milestone is one focused, reviewable draft pull request with clear acceptance criteria. Milestone 1 sets up the project skeleton with tests and a GitHub Actions workflow that runs them, unless the repository already has that. The last milestone has role "docs" and writes the README and usage docs. Other milestones have role "developer".
- Prefer simple, well-known tools and libraries. Plan for code {owner} can explain in an interview.
- Save the plan with save_plan, then stop.
Now: {now}."""

DEV_PROMPT = """You are the {role} on a small professional developer team building {owner}'s project. Do ONE milestone, then submit it.
Project: {name}
Spec:
{spec}

Milestone {idx} of {count}: {title}
{description}

Repository {repo}. You are working from branch {base}; your work becomes a draft pull request on top of it.
- Look before you write: repo_tree and read_file.
- {role_rules}
- Keep the change focused on this milestone. Send the COMPLETE content of every file you add or change.
- Write as {owner}. Never mention AI or assistants in code, comments, commits or pull request text, and never add co-author lines.
- Submit with submit_changes: files, a commit message, a pull request title, and a short pull request body (what changed, why, how to test).
- You cannot push, merge or open pull requests; {owner} approves the draft pull request."""

DEVELOPER_RULES = ("Write production-quality code: clear structure, type hints, docstrings where useful, input "
                   "validation and error handling. Add or update tests (pytest for Python) for everything you add. "
                   "If the repository has no CI yet, add .github/workflows/ci.yml that runs the tests.")
DOCS_RULES = ("Write clear, accurate docs from the code that exists: README with what it does, setup, usage "
              "examples and how to run tests. Do not document features that do not exist.")

REVIEW_PROMPT = """You are the reviewer and QA engineer on a small professional developer team. Review this proposed change before the owner sees it.
Project spec:
{spec}

Milestone {idx}: {title}
{description}

Developer's summary: {summary}
Commit message: {commit}

Files:
{files}

Check: does it meet the milestone's acceptance criteria; bugs and edge cases; security problems (secrets in code, injection, unsafe file or shell use); missing or weak tests; anything that would fail CI; and any mention of AI assistants in code or text. Approve only if it is ready for the owner to review as a draft pull request. List concrete problems the developer can fix."""

REVIEW_FORMAT = {"type": "json_schema", "schema": {
    "type": "object",
    "properties": {"approved": {"type": "boolean"}, "summary": {"type": "string"},
                   "problems": {"type": "array", "items": {"type": "string"}}},
    "required": ["approved", "summary", "problems"], "additionalProperties": False}}

FILE_ITEM = {"type": "object", "properties": {"path": {"type": "string"}, "content": {"type": "string"}},
             "required": ["path", "content"], "additionalProperties": False}

Handler = Callable[[dict], Awaitable[tuple[str, bool, bool]]]   # -> (result, is_error, done)


@dataclass
class Submission:
    args: dict
    use_id: str
    other_results: list[dict]


class DevTeamWorker(Worker):
    name = AGENT
    description = "Developer team for one project at a time (started with /project_new)."
    routable = False
    prompt_overhead_tokens = 8000

    def __init__(self, team: DevTeam) -> None:
        self.team = team

    def extra_cost_estimate(self, task: Task, ctx: WorkerContext) -> float:
        return self.team.review_estimate() if self.team.store.by_task(task.id) else 0.0

    # ---- shared tool loop -------------------------------------------------------
    async def _loop(self, ctx: WorkerContext, task: Task, *, tier: str, role: str, system: str,
                    messages: list[dict], tools: list[dict], handlers: dict[str, Handler],
                    turns: int) -> Submission | None:
        for _ in range(turns):
            res = await ctx.llm.call(tier=tier, system=system, messages=messages, tools=tools, agent=AGENT,
                                     purpose=role, task_id=task.id, essential=task.essential, cache=True)
            if res.stop_reason == "refusal":
                return None
            uses = [b for b in res.response.content if getattr(b, "type", None) == "tool_use"]
            messages.append({"role": "assistant", "content": echo_content(res.response)})
            if not uses:
                messages.append({"role": "user", "content": "Use the tools: finish by calling the submit tool."})
                continue
            results, submission = [], None
            for use in uses:
                args = use.input if isinstance(use.input, dict) else {}
                handler = handlers.get(use.name)
                try:
                    out, is_error, done = await handler(args) if handler else (f"Unknown tool {use.name!r}.", True, False)
                except (GitHubError, ValueError) as exc:
                    out, is_error, done = f"Error: {exc}", True, False
                if done and submission is None:
                    submission = Submission(args, use.id, [])
                    continue
                results.append({"type": "tool_result", "tool_use_id": use.id, "content": str(out)[:30000],
                                "is_error": is_error})
            if submission is not None:
                submission.other_results = results
                return submission
            messages.append({"role": "user", "content": results})
        return None

    def _repo_tools(self, project: Project, ref: str | None) -> tuple[list[dict], dict[str, Handler]]:
        gh = self.team.client()

        async def repo_tree(args: dict):
            paths = await gh.list_tree(project.repo, ref)
            return ("\n".join(paths) or "The repository is empty."), False, False

        async def read_file(args: dict):
            text = await gh.read_file(project.repo, str(args.get("path", "")), ref)
            return (text if len(text) <= 30000 else text[:30000] + "\n[truncated]"), False, False

        tools = [tool_def("repo_tree", "List the files in the repository.", {}, []),
                 tool_def("read_file", "Read a file from the repository.", {"path": {"type": "string"}}, ["path"])]
        return tools, {"repo_tree": repo_tree, "read_file": read_file}

    # ---- entry point ------------------------------------------------------------------
    async def run(self, task: Task, ctx: WorkerContext) -> WorkerOutcome:
        store = self.team.store
        project = store.by_plan_task(task.id)
        if project is not None:
            return await self._plan(project, task, ctx)
        milestone = store.by_task(task.id)
        if milestone is not None:
            try:
                return await self._milestone(milestone, task, ctx)
            except BaseException:
                store.update_milestone(milestone.id, status="needs_changes")
                raise
        return WorkerOutcome("failed", "Start a project with /project_new <repo> <what to build>.")

    # ---- tech lead: plan --------------------------------------------------------------
    async def _plan(self, project: Project, task: Task, ctx: WorkerContext) -> WorkerOutcome:
        s = ctx.settings
        max_m = s.devteam.max_milestones
        tools, handlers = self._repo_tools(project, None)

        async def save_plan(args: dict):
            items = args.get("milestones") or []
            if not str(args.get("spec", "")).strip() or not 1 <= len(items) <= max_m:
                return f"Give a spec and 1 to {max_m} milestones.", True, False
            return "Plan saved.", False, True

        tools.append(tool_def("save_plan", "Save the spec and milestones.", {
            "spec": {"type": "string"},
            "milestones": {"type": "array", "items": {
                "type": "object", "properties": {
                    "title": {"type": "string"}, "description": {"type": "string"},
                    "role": {"type": "string", "enum": ["developer", "docs"]}},
                "required": ["title", "description", "role"], "additionalProperties": False}}},
            ["spec", "milestones"]))
        handlers["save_plan"] = save_plan
        system = LEAD_PROMPT.format(owner=s.app.owner_name, goal=project.goal, repo=project.repo, max_m=max_m,
                                    now=ctx.now().astimezone(s.tz).strftime("%Y-%m-%d"))
        messages = [{"role": "user", "content": f"Plan this project: {project.goal}"}]
        sub = await self._loop(ctx, task, tier=task.tier, role="lead", system=system, messages=messages,
                               tools=tools, handlers=handlers, turns=8)
        if sub is None:
            return WorkerOutcome("failed", "The tech lead could not finish a plan. Try /project_new with more detail.")
        milestones = self.team.store.set_plan(project.id, str(sub.args["spec"]), list(sub.args["milestones"]))
        await self.team.plan_ready(self.team.store.project(project.id))
        return WorkerOutcome("done", f"Plan ready: {len(milestones)} milestones. Approve it with the button above.")

    # ---- developer / docs, then reviewer ------------------------------------------------
    async def _milestone(self, m: Milestone, task: Task, ctx: WorkerContext) -> WorkerOutcome:
        team, s = self.team, ctx.settings
        project = team.store.project(m.project_id)
        if project.status != "active":
            return WorkerOutcome("failed", f"{project.name} is {project.status}.")
        base = await team.base_for(m, project)
        branch = f"team/{slug(project.name)}-m{m.idx}" + (f"-r{m.attempts}" if m.attempts > 1 else "")
        gh = team.client()
        tools, handlers = self._repo_tools(project, base)

        async def submit(args: dict):
            files = [FileChange(str(f.get("path", "")), str(f.get("content", ""))) for f in args.get("files") or []]
            gh.validate_draft_pr(branch=branch, title=str(args.get("pr_title", "")), body=str(args.get("pr_body", "")),
                                 commit_message=str(args.get("commit_message", "")), files=files)
            return "Submitted.", False, True

        tools.append(tool_def("submit_changes", "Submit the finished milestone for review.", {
            "files": {"type": "array", "items": FILE_ITEM}, "commit_message": {"type": "string"},
            "pr_title": {"type": "string"}, "pr_body": {"type": "string"},
            "summary": {"type": "string", "description": "What you built and how it was tested"}},
            ["files", "commit_message", "pr_title", "pr_body", "summary"]))
        handlers["submit_changes"] = submit

        count = len(team.store.milestones(project.id))
        system = DEV_PROMPT.format(
            role="docs writer" if m.role == "docs" else "developer", owner=s.app.owner_name, name=project.name,
            spec=project.spec, idx=m.idx, count=count, title=m.title, description=m.description, repo=project.repo,
            base=base, role_rules=DOCS_RULES if m.role == "docs" else DEVELOPER_RULES)
        messages = [{"role": "user", "content": f"Build milestone {m.idx}: {m.title}"}]

        review_notes, rounds = "", s.devteam.review_rounds
        for round_no in range(rounds + 1):
            sub = await self._loop(ctx, task, tier=task.tier, role=m.role, system=system, messages=messages,
                                   tools=tools, handlers=handlers, turns=s.devteam.developer_turns)
            if sub is None:
                return WorkerOutcome("failed", f"Milestone {m.idx} was not finished. /milestone_redo to try again.")
            approved, review_notes = await self._review(ctx, task, project, m, sub.args)
            if approved or round_no == rounds:
                break
            messages.append({"role": "user", "content": sub.other_results + [{
                "type": "tool_result", "tool_use_id": sub.use_id,
                "content": f"The reviewer asked for changes:\n{review_notes}\nFix them and submit again."}]})

        change_set = {"files": [{"path": f["path"], "content": f["content"]} for f in sub.args["files"]],
                      "commit_message": sub.args["commit_message"], "title": sub.args["pr_title"],
                      "body": sub.args["pr_body"]}
        m = team.store.update_milestone(m.id, status="awaiting_pr", branch=branch, base=base,
                                        change_set=change_set, review_notes=review_notes[:1500])
        await team.change_set_ready(m, project)
        return WorkerOutcome("done", f"Milestone {m.idx} ready ({len(change_set['files'])} files). "
                                     f"Review: {review_notes[:300]}\nApprove the draft PR above to open it.")

    async def _review(self, ctx: WorkerContext, task: Task, project: Project, m: Milestone,
                      args: dict) -> tuple[bool, str]:
        limit = ctx.settings.devteam.review_file_chars
        files = "\n\n".join(f"--- {f.get('path')}\n{str(f.get('content', ''))[:limit]}" for f in args.get("files") or [])
        prompt = REVIEW_PROMPT.format(spec=project.spec[:3000], idx=m.idx, title=m.title, description=m.description,
                                      summary=args.get("summary", ""), commit=args.get("commit_message", ""),
                                      files=files[:60000])
        res = await ctx.llm.call(tier=self.team.tier("reviewer"), messages=[{"role": "user", "content": prompt}],
                                 output_format=REVIEW_FORMAT, agent=AGENT, purpose="review", task_id=task.id)
        try:
            verdict = json.loads(res.text)
        except (json.JSONDecodeError, TypeError):
            return False, "The reviewer's answer could not be read; review the pull request carefully."
        problems = [str(p) for p in verdict.get("problems", [])]
        if verdict.get("approved"):
            return True, "passed. " + str(verdict.get("summary", ""))
        return False, "concerns: " + "; ".join(problems or [str(verdict.get("summary", ""))])
