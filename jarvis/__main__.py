"""Entry point.

    python -m jarvis            run the bot (default)
    python -m jarvis check      validate config and secrets, migrate the database
    python -m jarvis spend      print this month's spend
    python -m jarvis health     one health check (run every 5 minutes by a systemd timer)
"""

from __future__ import annotations

import argparse
import asyncio
import sys

from dotenv import load_dotenv

from .config import Secrets, load_settings
from .logging_setup import Redactor, setup_logging


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="jarvis")
    parser.add_argument("command", nargs="?", default="run", choices=["run", "check", "spend", "health"])
    parser.add_argument("--config", help="path to config.toml")
    args = parser.parse_args(argv)
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")

    load_dotenv(override=False)  # local .env for development; systemd supplies env on the VPS
    settings = load_settings(args.config)
    secrets = Secrets.from_env()
    secret_values = [s.get_secret_value() for s in
                     (secrets.anthropic_api_key, secrets.telegram_bot_token, secrets.github_token) if s]
    setup_logging(settings.app.log_level, settings.log_path, Redactor(secret_values))

    if args.command == "health":
        from .health.check import run_health
        return run_health(settings, secrets)

    if args.command in ("check", "spend"):
        from .boss.reports import spend_report
        from .core.budget import BudgetGate
        from .core.db import Database

        db = Database(settings.db_path)
        applied = db.migrate()
        budget = BudgetGate(db, settings.budget, settings.tz, agent_caps=settings.agent_caps)
        if args.command == "check":
            print(f"config:   {settings.base_dir}")
            print(f"database: {settings.db_path} (migrations applied now: {applied or 'none'})")
            print(f"tiers:    " + ", ".join(f"{k}={v.model}" for k, v in settings.models.items()))
            for name, value in [("ANTHROPIC_API_KEY", secrets.anthropic_api_key),
                                ("TELEGRAM_BOT_TOKEN", secrets.telegram_bot_token),
                                ("GITHUB_TOKEN", secrets.github_token)]:
                print(f"{name}: {'set' if value else 'MISSING'}")
            print(f"TELEGRAM_ALLOWED_CHAT_ID: {'set' if secrets.telegram_allowed_chat_id else 'not set (setup mode)'}")
        print(spend_report(budget.breakdown(), budget.forecast()))
        db.close()
        return 0

    from .app import run_bot

    try:
        asyncio.run(run_bot(settings, secrets))
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
