"""AI-attribution detection, shared by the git hooks and the GitHub client.

Flags co-author trailers, "Generated with ..." lines, assistant bot emails,
assistant tool links and similar credit lines. Mentions of a model name in
code or config (for example an API model ID) are allowed; credit is not.
"""

from __future__ import annotations

import re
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
# Files that must contain the patterns they look for.
SELF_PATHS = {"jarvis/attribution.py", "scripts/attribution_scan.py", "tests/test_attribution_scan.py"}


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
