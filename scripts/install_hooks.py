#!/usr/bin/env python3
"""Install the attribution hooks into another git repository.

    python scripts/install_hooks.py /path/to/repo [--force]

Adds commit-msg and pre-push hooks that run this repo's attribution scanner,
so commits and pushes with AI credit are blocked in that repo too. Existing
hooks that JARVIS did not write are left alone unless --force is given; with
--force they are kept as <hook>.bak.
"""

from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

MARKER = "# Installed by JARVIS attribution guard"
SCANNER = Path(__file__).resolve().parent / "attribution_scan.py"
HOOKS = {"commit-msg": 'message "$1"', "pre-push": "pre-push"}


def hooks_dir(repo: Path) -> Path:
    out = subprocess.run(["git", "-C", str(repo), "rev-parse", "--git-path", "hooks"],
                         capture_output=True, text=True, check=True).stdout.strip()
    path = Path(out)
    return path if path.is_absolute() else repo / path


def install(repo: Path, force: bool = False) -> list[str]:
    target = hooks_dir(repo)
    target.mkdir(parents=True, exist_ok=True)
    python = Path(sys.executable).as_posix()
    done = []
    for name, args in HOOKS.items():
        hook = target / name
        if hook.exists() and MARKER not in hook.read_text(encoding="utf-8", errors="replace"):
            if not force:
                raise SystemExit(f"{hook} already exists. Re-run with --force to replace it (a .bak copy is kept).")
            shutil.copy2(hook, hook.with_name(name + ".bak"))
        hook.write_text(f'#!/bin/sh\n{MARKER}\nexec "{python}" "{SCANNER.as_posix()}" {args}\n',
                        encoding="utf-8", newline="\n")
        hook.chmod(0o755)
        done.append(str(hook))
    return done


def main(argv: list[str]) -> int:
    if not argv or argv[0].startswith("-"):
        print(__doc__)
        return 2
    for path in install(Path(argv[0]).resolve(), force="--force" in argv):
        print(f"installed {path}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
