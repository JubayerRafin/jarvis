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

import subprocess
import sys
from pathlib import Path

# The patterns live in the jarvis package so the GitHub client uses the same rules.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from jarvis.attribution import (  # noqa: E402
    SELF_PATHS, Finding, scan_added_lines, scan_identity, scan_message, scan_text)

ZERO_SHA = "0" * 40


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
