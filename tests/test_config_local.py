"""config.local.toml overrides config.toml on one server, without touching git."""

import shutil
from pathlib import Path

from jarvis.config import load_settings

ROOT = Path(__file__).resolve().parent.parent


def test_local_overrides_merge(tmp_path):
    shutil.copy(ROOT / "config.toml", tmp_path / "config.toml")
    assert load_settings(tmp_path / "config.toml").web.public is False
    (tmp_path / "config.local.toml").write_text("[web]\npublic = true\n\n[budget]\nmonthly_cap_usd = 80.0\n",
                                                encoding="utf-8")
    s = load_settings(tmp_path / "config.toml")
    assert s.web.public is True and s.web.port == 8710          # other [web] keys kept
    assert s.budget.monthly_cap_usd == 80.0 and s.budget.warn_at == [0.7, 0.9]
