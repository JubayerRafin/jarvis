#!/usr/bin/env python3
"""Block AI-assistant attribution from reaching git history or GitHub.

Checks commit messages, author/committer identities and added lines for
Co-Authored-By trailers, "Generated with ..." lines, assistant bot emails
and similar credit lines. Mentions of a model name in code or config (for
example an API model ID) are allowed; credit lines are not.

Usage:
    attribution_scan.py message <file>     # commit-msg hook
    attribution_scan.py pre-push           # pre-push hook (reads refs on stdin)
    attribution_scan.py range <a..b>       # scan commits in a range
    attribution_scan.py history            # scan every commit in the repo
    attribution_scan.py tree               # scan all tracked files
Exit code 1 if anything is found.
"""

from __future__ import annotations

import re
import subprocess
import sys
from dataclasses import dataclass

AI = r"(?:claude|anthropic)"
PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("co-author trailer", re.compile(rf"co-?authored-?by:[^\n]*{AI}", re.I)),
    ("generated-with line", re.compile(rf"generated\s+(?:with|by|using)\s+[^\n]{{0,60}}{AI}", re.I)),
    ("assistant email", re.compile(r"noreply@anthropic\.com", re.I)),
    ("assistant tool link", re.compile(r"claude\.(?:com|ai)/(?:claude-)?code", re.I)),
    ("assistant tool name", re.compile(r"\bclaude[ -]code\b", re.I)),
    ("robot credit", re.compile("\U0001F916\\s*generated", re.I)),
    ("credit line", re.compile(
        rf"\b(?:written|created|authored|assisted|built|made|developed)\s+(?:with|by)\s+"
        rf"(?:the\s+help\s+of\s+)?[^\n]{{0,20}}{AI}", re.I)),
]
IDENTITY = re.compile(AI, re.I)
# This scanner and its tests must contain the patterns they look for.
SELF_PATHS = {"scripts/attribution_scan.py", "tests/test_attribution_scan.py"}
ZERO_SHA = "0" * 40


@dataclass(frozen=True)
class Finding:
    where: str
    rule: str
    text: str

    def __str__(self) -> str:
        return f"{self.where}: {self.rule}: {self.text.strip()[:160]}"


def scan_text(text: str, where: str) -> list[Finding]:
    found = []
    for lineno, line in enumerate(text.splitlines(), 1):
        for rule, pattern in PATTERNS:
            if pattern.search(line):
                found.append(Finding(f"{where}:{lineno}", rule, line))
                break
    return found


def scan_message(message: str, where: str = "commit message") -> list[Finding]:
    body = "\n".join(l for l in message.splitlines() if not l.startswith("#"))
    return scan_text(body, where)


def scan_identity(name: str, email: str, where: str) -> list[Finding]:
    if IDENTITY.search(name) or IDENTITY.search(email):
        return [Finding(where, "assistant identity", f"{name} <{email}>")]
    return []


def scan_added_lines(diff: str, where: str) -> list[Finding]:
    found, path = [], "?"
    for line in diff.splitlines():
        if line.startswith("+++ "):
            path = line[6:] if line.startswith("+++ b/") else line[4:]
            continue
        if line.startswith("+") and path not in SELF_PATHS:
            found += scan_text(line[1:], f"{where} {path}")
    return found


def git(*args: str, stdin: str | None = None) -> str:
    return subprocess.run(["git", *args], input=stdin, capture_output=True, text=True,
                          encoding="utf-8", errors="replace", check=True).stdout


def scan_commit(sha: str) -> list[Finding]:
    meta = git("show", "-s", "--format=%an%x00%ae%x00%cn%x00%ce%x00%B", sha)
    an, ae, cn, ce, message = meta.split("\x00", 4)
    short = sha[:10]
    found = scan_identity(an, ae, f"{short} author") + scan_identity(cn, ce, f"{short} committer")
    found += scan_message(message, f"{short} message")
    found += scan_added_lines(git("show", "--format=", "--unified=0", "--no-color", sha), short)
    return found


def scan_revs(*rev_args: str) -> list[Finding]:
    shas = [s for s in git("rev-list", *rev_args).split() if s]
    return [f for sha in shas for f in scan_commit(sha)]


def scan_pre_push(stdin: str) -> list[Finding]:
    found = []
    for line in stdin.splitlines():
        parts = line.split()
        if len(parts) != 4:
            continue
        _, local_sha, _, remote_sha = parts
        if local_sha == ZERO_SHA:  # deleting a remote branch
            continue
        if remote_sha == ZERO_SHA:
            found += scan_revs(local_sha, "--not", "--remotes")
        else:
            found += scan_revs(f"{remote_sha}..{local_sha}")
    return found


def scan_tree() -> list[Finding]:
    found = []
    for path in git("ls-files").splitlines():
        if path in SELF_PATHS:
            continue
        try:
            with open(path, encoding="utf-8") as f:
                found += scan_text(f.read(), path)
        except (UnicodeDecodeError, FileNotFoundError, IsADirectoryError):
            continue
    return found


def main(argv: list[str]) -> int:
    if not argv:
        print(__doc__)
        return 2
    mode = argv[0]
    if mode == "message" and len(argv) == 2:
        with open(argv[1], encoding="utf-8", errors="replace") as f:
            findings = scan_message(f.read())
    elif mode == "pre-push":
        findings = scan_pre_push(sys.stdin.read())
    elif mode == "range" and len(argv) == 2:
        findings = scan_revs(argv[1])
    elif mode == "history":
        findings = scan_revs("--all")
    elif mode == "tree":
        findings = scan_tree()
    else:
        print(__doc__)
        return 2
    if findings:
        print("BLOCKED: AI attribution found. Remove it and try again.", file=sys.stderr)
        for finding in findings:
            print(f"  {finding}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
