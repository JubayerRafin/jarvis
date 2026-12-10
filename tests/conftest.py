from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

import pytest

from jarvis.app import build_services
from jarvis.config import load_settings
from jarvis.core.db import Database
from jarvis.core.router import TokenUsage
from tests.fakes import Clock, FakeBackend, FakeNotifier

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture
def settings(tmp_path):
    s = load_settings(ROOT / "config.toml")
    return s.model_copy(update={"app": s.app.model_copy(update={"data_dir": str(tmp_path / "data")})})


@pytest.fixture
def clock():
    return Clock(datetime(2026, 12, 11, 9, 0, tzinfo=timezone.utc))


@pytest.fixture
def db(tmp_path):
    database = Database(tmp_path / "test.db")
    database.migrate()
    yield database
    database.close()


@pytest.fixture
def backend():
    return FakeBackend()


@pytest.fixture
def notifier():
    return FakeNotifier()


@pytest.fixture
def services(settings, backend, notifier, clock):
    svc = build_services(settings, backend, notifier, now=clock)
    yield svc
    svc.db.close()


def spend(budget, amount: float, agent: str = "test", model: str = "claude-haiku-5-5") -> None:
    """Record a fake model call of the given cost."""
    budget.record_call(agent=agent, purpose="test", requested_model=model, model=model,
                       usage=TokenUsage(1, 1), cost_usd=amount)
