from __future__ import annotations

import logging
import os
from dataclasses import dataclass

from dotenv import load_dotenv


REQUIRED_ENV_VARS = (
    "SLACK_BOT_TOKEN",
    "SLACK_APP_TOKEN",
    "SLACK_SIGNING_SECRET",
    "SLACK_USER_TOKEN",
    "LLM_BASE_URL",
    "LLM_API_KEY",
    "LLM_MODEL",
    "SYNC_LEDGER_CHANNEL",
)


class ConfigError(RuntimeError):
    """Raised when required runtime configuration is missing."""


@dataclass(frozen=True)
class LlmSettings:
    llm_base_url: str
    llm_api_key: str
    llm_model: str


@dataclass(frozen=True)
class Settings(LlmSettings):
    slack_bot_token: str
    slack_app_token: str
    slack_signing_secret: str
    slack_user_token: str
    ledger_channel: str = ""
    teams_config_path: str = "./teams.json"
    company_context_path: str = "./company_context.json"
    default_timezone: str = "UTC"
    db_path: str = "./sync.db"
    log_level: str = "INFO"
    use_mocks: bool = True
    github_token: str = ""
    jira_base_url: str = ""
    jira_email: str = ""
    jira_api_token: str = ""
    escalation_interval_minutes: int = 5
    demo_user_id: str = ""
    demo_deal_channel: str = ""
    demo_backend_channel: str = ""
    demo_marketing_channel: str = ""
    demo_channel_map_json: str = ""
    backfill_days: int = 14
    backfill_message_cap: int = 200
    backfill_pace_seconds: float = 0.0
    thread_context_limit: int = 5
    digest_cadence: str = "off"
    digest_time: str = "09:00"
    digest_day: str = "mon"


def _required(name: str) -> str:
    value = os.getenv(name)
    if value is None or value.strip() == "":
        raise ConfigError(f"Missing required environment variable: {name}")
    return value.strip()


def _env_bool(name: str, default: bool) -> bool:
    value = os.getenv(name)
    if value is None or value.strip() == "":
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


def _env_int(name: str, default: int) -> int:
    value = os.getenv(name)
    if value is None or value.strip() == "":
        return default
    try:
        parsed = int(value.strip())
    except ValueError as exc:
        raise ConfigError(f"Invalid integer environment variable: {name}") from exc
    if parsed <= 0:
        raise ConfigError(f"Environment variable must be positive: {name}")
    return parsed


def _env_float(name: str, default: float) -> float:
    value = os.getenv(name)
    if value is None or value.strip() == "":
        return default
    try:
        parsed = float(value.strip())
    except ValueError as exc:
        raise ConfigError(f"Invalid float environment variable: {name}") from exc
    if parsed < 0:
        raise ConfigError(f"Environment variable must be non-negative: {name}")
    return parsed


def load_llm_settings() -> LlmSettings:
    load_dotenv()
    missing = [name for name in ("LLM_BASE_URL", "LLM_API_KEY", "LLM_MODEL") if not os.getenv(name)]
    if missing:
        joined = ", ".join(missing)
        raise ConfigError(f"Missing required environment variable(s): {joined}")

    return LlmSettings(
        llm_base_url=_required("LLM_BASE_URL"),
        llm_api_key=_required("LLM_API_KEY"),
        llm_model=_required("LLM_MODEL"),
    )


def load_settings() -> Settings:
    load_dotenv()

    missing = [name for name in REQUIRED_ENV_VARS if not os.getenv(name)]
    if missing:
        joined = ", ".join(missing)
        raise ConfigError(f"Missing required environment variable(s): {joined}")

    ledger_channel = os.getenv("SYNC_LEDGER_CHANNEL", "").strip()
    return Settings(
        llm_base_url=_required("LLM_BASE_URL"),
        llm_api_key=_required("LLM_API_KEY"),
        llm_model=_required("LLM_MODEL"),
        slack_bot_token=_required("SLACK_BOT_TOKEN"),
        slack_app_token=_required("SLACK_APP_TOKEN"),
        slack_signing_secret=_required("SLACK_SIGNING_SECRET"),
        slack_user_token=_required("SLACK_USER_TOKEN"),
        ledger_channel=ledger_channel,
        teams_config_path=os.getenv("SYNC_TEAMS_CONFIG", "./teams.json").strip()
        or "./teams.json",
        company_context_path=os.getenv("SYNC_COMPANY_CONTEXT_PATH", "./company_context.json").strip()
        or "./company_context.json",
        default_timezone=os.getenv("SYNC_DEFAULT_TIMEZONE", "UTC").strip() or "UTC",
        db_path=os.getenv("SYNC_DB_PATH", "./sync.db").strip() or "./sync.db",
        log_level=os.getenv("SYNC_LOG_LEVEL", "INFO").strip().upper() or "INFO",
        use_mocks=_env_bool("SYNC_USE_MOCKS", True),
        github_token=os.getenv("GITHUB_TOKEN", "").strip(),
        jira_base_url=os.getenv("JIRA_BASE_URL", "").strip(),
        jira_email=os.getenv("JIRA_EMAIL", "").strip(),
        jira_api_token=os.getenv("JIRA_API_TOKEN", "").strip(),
        escalation_interval_minutes=_env_int("SYNC_ESCALATION_INTERVAL_MINUTES", 5),
        demo_user_id=os.getenv("SYNC_DEMO_USER_ID", "").strip(),
        demo_deal_channel=os.getenv("SYNC_DEMO_DEAL_CHANNEL", "").strip() or ledger_channel,
        demo_backend_channel=os.getenv("SYNC_DEMO_BACKEND_CHANNEL", "").strip() or ledger_channel,
        demo_marketing_channel=os.getenv("SYNC_DEMO_MARKETING_CHANNEL", "").strip() or ledger_channel,
        demo_channel_map_json=os.getenv("SYNC_DEMO_CHANNEL_MAP_JSON", "").strip(),
        backfill_days=_env_int("SYNC_BACKFILL_DAYS", 14),
        backfill_message_cap=_env_int("SYNC_BACKFILL_MESSAGE_CAP", 200),
        backfill_pace_seconds=_env_float("SYNC_BACKFILL_PACE_SECONDS", 0.0),
        thread_context_limit=_env_int("SYNC_THREAD_CONTEXT_LIMIT", 5),
        digest_cadence=os.getenv("SYNC_DIGEST_CADENCE", "off").strip().casefold() or "off",
        digest_time=os.getenv("SYNC_DIGEST_TIME", "09:00").strip() or "09:00",
        digest_day=os.getenv("SYNC_DIGEST_DAY", "mon").strip().casefold() or "mon",
    )


def configure_logging(level_name: str) -> None:
    level = getattr(logging, level_name.upper(), logging.INFO)
    logging.basicConfig(
        level=level,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
