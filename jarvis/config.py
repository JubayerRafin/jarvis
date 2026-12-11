"""Configuration: one TOML file for settings, environment variables for secrets."""

from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass
from datetime import timezone, tzinfo
from pathlib import Path
from zoneinfo import ZoneInfo

from pydantic import BaseModel, Field, SecretStr, model_validator


class AppConfig(BaseModel):
    owner_name: str = "Owner"
    timezone: str = "UTC"
    data_dir: str = "data"
    db_file: str = "jarvis.db"
    log_dir: str = "data/logs"
    log_level: str = "INFO"


class ModelTier(BaseModel):
    model: str
    effort: str | None = None
    max_tokens: int = Field(gt=0)
    typical_output_tokens: int = Field(gt=0)
    typical_calls: int = Field(default=1, ge=1)
    refusal_fallback: str | None = None


class ModelPrice(BaseModel):
    """USD per million tokens."""

    input: float = Field(ge=0)
    output: float = Field(ge=0)
    cache_write: float = Field(ge=0)
    cache_read: float = Field(ge=0)
    long_context_threshold: int | None = None
    long_input: float | None = None
    long_output: float | None = None


class RouterConfig(BaseModel):
    triage_tier: str = "triage"
    default_tier: str = "cheap"
    kind_to_tier: dict[str, str] = Field(default_factory=dict)
    aliases: dict[str, str] = Field(default_factory=dict)  # "opus" -> "strong"


class AgentConfig(BaseModel):
    """Optional per-agent settings."""

    monthly_cap_usd: float | None = Field(default=None, gt=0)
    roles: dict[str, str] = Field(default_factory=dict)    # role -> model tier


class BudgetConfig(BaseModel):
    monthly_cap_usd: float = Field(gt=0)
    warn_at: list[float] = Field(default_factory=lambda: [0.7, 0.9])
    ask_above_usd: float = Field(default=0.5, ge=0)
    essential_reserve_usd: float = Field(default=2.0, ge=0)

    @model_validator(mode="after")
    def _check(self) -> "BudgetConfig":
        for t in self.warn_at:
            if not 0 < t < 1:
                raise ValueError("budget.warn_at values must be between 0 and 1")
        if self.essential_reserve_usd >= self.monthly_cap_usd:
            raise ValueError("budget.essential_reserve_usd must be below the cap")
        self.warn_at = sorted(self.warn_at)
        return self


class WorkerConfig(BaseModel):
    concurrency: int = Field(default=1, ge=1)
    poll_seconds: float = Field(default=2.0, gt=0)
    max_tool_turns: int = Field(default=6, ge=1)


class ApprovalConfig(BaseModel):
    expiry_hours: float = Field(default=24, gt=0)


class MemoryConfig(BaseModel):
    context_notes: int = Field(default=5, ge=0)
    context_max_chars: int = Field(default=2500, ge=0)


class ScheduleConfig(BaseModel):
    briefing_time: str = "08:00"
    briefing_uses_model: bool = True
    event_reminder_minutes: int = Field(default=30, ge=0)
    deadline_days_ahead: int = Field(default=7, ge=1)
    catchup_hours: float = Field(default=6, gt=0)
    check_seconds: float = Field(default=30, gt=0)

    @model_validator(mode="after")
    def _check_time(self) -> "ScheduleConfig":
        hour, _, minute = self.briefing_time.partition(":")
        if not (hour.isdigit() and minute.isdigit() and int(hour) < 24 and int(minute) < 60):
            raise ValueError("schedule.briefing_time must be HH:MM")
        return self


class GitHubConfig(BaseModel):
    owner: str = ""                      # default owner for short repo names
    author_name: str = ""                # every commit uses this identity
    author_email: str = ""
    protected_branches: list[str] = Field(default_factory=lambda: ["main", "master"])
    api_url: str = "https://api.github.com"
    max_files_per_pr: int = Field(default=20, ge=1)
    max_file_bytes: int = Field(default=200_000, ge=1)


class ResearchConfig(BaseModel):
    max_readers: int = Field(default=3, ge=1, le=6)
    reader_turns: int = Field(default=4, ge=1)
    searches_per_call: int = Field(default=5, ge=1)
    web_search_tool: str = "web_search_20260318"
    web_fetch_tool: str = "web_fetch_20260318"


class ToolPrices(BaseModel):
    web_search_per_1000: float = Field(default=10.0, ge=0)


class FiverrConfig(BaseModel):
    gig_title_max: int = 80
    gig_description_max: int = 1200
    profile_description_max: int = 600
    message_max: int = 1500


class DevTeamConfig(BaseModel):
    max_milestones: int = Field(default=6, ge=1, le=12)
    developer_turns: int = Field(default=10, ge=2)
    review_rounds: int = Field(default=1, ge=0, le=3)
    review_file_chars: int = Field(default=12000, ge=1000)


def _check_hhmm(value: str, name: str) -> None:
    hour, _, minute = value.partition(":")
    if not (hour.isdigit() and minute.isdigit() and int(hour) < 24 and int(minute) < 60):
        raise ValueError(f"{name} must be HH:MM")


class BackupConfig(BaseModel):
    time: str = "03:00"
    keep_daily: int = Field(default=7, ge=1)
    keep_weekly: int = Field(default=4, ge=0)
    restore_test_days: int = Field(default=28, ge=1)
    github_repo: str = ""          # private repo for off-server copies; empty = off
    github_branch: str = "backups"

    @model_validator(mode="after")
    def _check(self) -> "BackupConfig":
        _check_hhmm(self.time, "backup.time")
        return self


class HealthConfig(BaseModel):
    heartbeat_seconds: float = Field(default=30, gt=0)
    heartbeat_stale_seconds: float = Field(default=300, gt=0)
    disk_warn_percent: float = Field(default=90, gt=0, le=100)
    backup_stale_hours: float = Field(default=30, gt=0)
    alert_repeat_minutes: float = Field(default=60, gt=0)
    service_name: str = "jarvis"
    ping_url: str = ""             # optional external dead-man's-switch URL; empty = off


class DigestConfig(BaseModel):
    weekday: str = "Mon"
    time: str = "09:00"

    @model_validator(mode="after")
    def _check(self) -> "DigestConfig":
        _check_hhmm(self.time, "digest.time")
        if self.weekday[:3].title() not in ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"):
            raise ValueError("digest.weekday must be Mon..Sun")
        return self


class ScoutConfig(BaseModel):
    time: str = "07:30"
    lookback_days: int = Field(default=7, ge=1, le=60)
    max_per_topic: int = Field(default=5, ge=1, le=20)
    max_topics: int = Field(default=10, ge=1, le=50)
    use_model: bool = True

    @model_validator(mode="after")
    def _check(self) -> "ScoutConfig":
        _check_hhmm(self.time, "scout.time")
        return self


class JobsConfig(BaseModel):
    remind_days: list[int] = Field(default_factory=lambda: [3, 1])
    follow_up_days: int = Field(default=14, ge=1)
    watch_time: str = "09:30"
    watch_days: list[str] = Field(default_factory=lambda: ["Mon", "Thu"])
    watch_searches_per_query: int = Field(default=3, ge=1, le=10)
    min_fit: int = Field(default=3, ge=1, le=5)
    max_queries: int = Field(default=5, ge=1, le=20)

    @model_validator(mode="after")
    def _check(self) -> "JobsConfig":
        _check_hhmm(self.watch_time, "jobs.watch_time")
        days = {"Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"}
        self.watch_days = [d[:3].title() for d in self.watch_days]
        if not set(self.watch_days) <= days:
            raise ValueError("jobs.watch_days must be Mon..Sun")
        return self


class CodeReviewConfig(BaseModel):
    auto_repos: list[str] = Field(default_factory=list)   # repos whose open PRs are reviewed daily
    auto_time: str = "13:00"
    max_diff_chars: int = Field(default=60000, ge=2000)

    @model_validator(mode="after")
    def _check(self) -> "CodeReviewConfig":
        _check_hhmm(self.auto_time, "code_review.auto_time")
        return self


class PortfolioConfig(BaseModel):
    repo: str = ""   # profile repository; empty = <github owner>/<github owner>


class FilesConfig(BaseModel):
    max_bytes: int = Field(default=20_000_000, ge=1000)   # Telegram bots can download up to 20 MB
    summarize: bool = True
    summary_chars: int = Field(default=20000, ge=1000)   # how much text the summary reads


class EmailConfig(BaseModel):
    check_times: list[str] = Field(default_factory=lambda: ["08:00", "13:00", "19:00"])
    query: str = "newer_than:2d -category:promotions -category:social"
    max_per_run: int = Field(default=40, ge=1, le=100)
    include_body: bool = False      # False: only sender, subject and Gmail's short preview are read
    body_chars: int = Field(default=1500, ge=200)

    @model_validator(mode="after")
    def _check(self) -> "EmailConfig":
        for t in self.check_times:
            _check_hhmm(t, "email.check_times")
        return self


class WebConfig(BaseModel):
    enabled: bool = True
    host: str = "127.0.0.1"
    port: int = Field(default=8710, ge=1024, le=65535)
    public: bool = False            # true when served over HTTPS by Caddy: cookies become Secure-only
    session_days: int = Field(default=14, ge=1, le=90)

    @model_validator(mode="after")
    def _check(self) -> "WebConfig":
        if self.host not in ("127.0.0.1", "localhost", "::1"):
            raise ValueError("web.host must stay 127.0.0.1. For access from outside, put Caddy (HTTPS) in front "
                             "and set web.public = true; see the README.")
        return self


class TelegramConfig(BaseModel):
    max_message_chars: int = Field(default=3500, ge=200, le=4096)


class Settings(BaseModel):
    app: AppConfig = Field(default_factory=AppConfig)
    budget: BudgetConfig
    router: RouterConfig = Field(default_factory=RouterConfig)
    models: dict[str, ModelTier]
    prices: dict[str, ModelPrice]
    agents: dict[str, AgentConfig] = Field(default_factory=dict)
    workers: WorkerConfig = Field(default_factory=WorkerConfig)
    approval: ApprovalConfig = Field(default_factory=ApprovalConfig)
    memory: MemoryConfig = Field(default_factory=MemoryConfig)
    schedule: ScheduleConfig = Field(default_factory=ScheduleConfig)
    github: GitHubConfig = Field(default_factory=GitHubConfig)
    research: ResearchConfig = Field(default_factory=ResearchConfig)
    tool_prices: ToolPrices = Field(default_factory=ToolPrices)
    fiverr: FiverrConfig = Field(default_factory=FiverrConfig)
    devteam: DevTeamConfig = Field(default_factory=DevTeamConfig)
    backup: BackupConfig = Field(default_factory=BackupConfig)
    health: HealthConfig = Field(default_factory=HealthConfig)
    digest: DigestConfig = Field(default_factory=DigestConfig)
    scout: ScoutConfig = Field(default_factory=ScoutConfig)
    jobs: JobsConfig = Field(default_factory=JobsConfig)
    code_review: CodeReviewConfig = Field(default_factory=CodeReviewConfig)
    portfolio: PortfolioConfig = Field(default_factory=PortfolioConfig)
    files: FilesConfig = Field(default_factory=FilesConfig)
    email: EmailConfig = Field(default_factory=EmailConfig)
    web: WebConfig = Field(default_factory=WebConfig)
    telegram: TelegramConfig = Field(default_factory=TelegramConfig)
    base_dir: Path = Path(".")

    @model_validator(mode="after")
    def _check_references(self) -> "Settings":
        tiers = {self.router.triage_tier, self.router.default_tier, *self.router.kind_to_tier.values(),
                 *self.router.aliases.values(),
                 *(tier for agent in self.agents.values() for tier in agent.roles.values())}
        missing = sorted(t for t in tiers if t not in self.models)
        if missing:
            raise ValueError(f"router refers to undefined model tiers: {missing}")
        unpriced = sorted({m.model for m in self.models.values()} - set(self.prices))
        if unpriced:
            raise ValueError(f"no price configured for models: {unpriced}")
        for name, agent in self.agents.items():
            if agent.monthly_cap_usd and agent.monthly_cap_usd > self.budget.monthly_cap_usd:
                raise ValueError(f"agents.{name}.monthly_cap_usd is above the overall cap")
        self.router.aliases = {k.lower(): v for k, v in self.router.aliases.items()}
        return self

    @property
    def agent_caps(self) -> dict[str, float]:
        return {name: a.monthly_cap_usd for name, a in self.agents.items() if a.monthly_cap_usd}

    def _resolve(self, p: str) -> Path:
        path = Path(p)
        return path if path.is_absolute() else (self.base_dir / path)

    @property
    def data_path(self) -> Path:
        return self._resolve(self.app.data_dir)

    @property
    def db_path(self) -> Path:
        return self.data_path / self.app.db_file

    @property
    def log_path(self) -> Path:
        return self._resolve(self.app.log_dir)

    @property
    def tz(self) -> tzinfo:
        if self.app.timezone.upper() == "UTC":
            return timezone.utc
        return ZoneInfo(self.app.timezone)


def _merge(base: dict, override: dict) -> dict:
    out = dict(base)
    for key, value in override.items():
        out[key] = _merge(out[key], value) if isinstance(value, dict) and isinstance(out.get(key), dict) else value
    return out


def load_settings(path: str | os.PathLike | None = None) -> Settings:
    """config.toml, then config.local.toml next to it (server-only overrides, not in git)."""
    cfg_path = Path(path or os.environ.get("JARVIS_CONFIG") or "config.toml").resolve()
    with open(cfg_path, "rb") as f:
        raw = tomllib.load(f)
    local = cfg_path.with_name("config.local.toml")
    if local.exists():
        with open(local, "rb") as f:
            raw = _merge(raw, tomllib.load(f))
    raw["base_dir"] = cfg_path.parent
    return Settings.model_validate(raw)


@dataclass(frozen=True)
class Secrets:
    """Secret values come only from the environment and are never logged."""

    anthropic_api_key: SecretStr | None
    telegram_bot_token: SecretStr | None
    telegram_allowed_chat_id: int | None
    github_token: SecretStr | None = None
    gmail_client_id: str | None = None
    gmail_client_secret: SecretStr | None = None
    gmail_refresh_token: SecretStr | None = None

    @classmethod
    def from_env(cls) -> "Secrets":
        def secret(name: str) -> SecretStr | None:
            value = os.environ.get(name, "").strip()
            return SecretStr(value) if value else None

        chat = os.environ.get("TELEGRAM_ALLOWED_CHAT_ID", "").strip()
        try:
            chat_id = int(chat) if chat else None
        except ValueError as exc:
            raise ValueError("TELEGRAM_ALLOWED_CHAT_ID must be a number") from exc
        return cls(
            anthropic_api_key=secret("ANTHROPIC_API_KEY"),
            telegram_bot_token=secret("TELEGRAM_BOT_TOKEN"),
            telegram_allowed_chat_id=chat_id,
            github_token=secret("GITHUB_TOKEN"),
            gmail_client_id=os.environ.get("GMAIL_CLIENT_ID", "").strip() or None,
            gmail_client_secret=secret("GMAIL_CLIENT_SECRET"),
            gmail_refresh_token=secret("GMAIL_REFRESH_TOKEN"),
        )
