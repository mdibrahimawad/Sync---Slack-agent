from __future__ import annotations

import logging

from slack_bolt import App
from slack_bolt.adapter.socket_mode import SocketModeHandler

from config import ConfigError, Settings, configure_logging, load_settings
from core.company_context import load_company_roadmap_from_config
from core.digest_schedule import register_digest_job
from core.escalation import start_scheduler
from core.history_scan import bot_user_id as fetch_bot_user_id
from core.team_registry import TeamRegistry, seed_teams_from_config
from integrations.canvas import ensure_ledger
from integrations.slack_client import create_slack_web_client
from listeners import register_listeners
from llm import smoke_test
from store.db import SyncDB


def create_app(settings: Settings, db: SyncDB, registry: TeamRegistry, *, scheduler=None, bot_user_id: str | None = None) -> App:
    app = App(
        client=create_slack_web_client(settings.slack_bot_token),
        signing_secret=settings.slack_signing_secret,
    )

    @app.error
    def on_error(error, body, logger):
        logger.exception("Unhandled Bolt error: %s", error)

    register_listeners(app, db=db, registry=registry, settings=settings, scheduler=scheduler, bot_user_id=bot_user_id)
    return app


def check_llm(settings: Settings, logger: logging.Logger) -> None:
    result = smoke_test(settings)
    if result is None:
        logger.warning(
            "LM Studio not reachable or did not return valid JSON at %s; "
            "start the local server and load a model. Slack will still start.",
            settings.llm_base_url,
        )
        return
    logger.info("LM Studio JSON round-trip OK model=%s", settings.llm_model)


def main() -> int:
    try:
        settings = load_settings()
    except ConfigError as exc:
        raise SystemExit(f"Configuration error: {exc}") from exc

    configure_logging(settings.log_level)
    logger = logging.getLogger(__name__)

    db = SyncDB(settings.db_path)
    load_company_roadmap_from_config(db, settings.company_context_path, logger)
    startup_client = create_slack_web_client(settings.slack_bot_token)
    bot_user_id = fetch_bot_user_id(startup_client, logger)
    ensure_ledger(startup_client, db, settings.ledger_channel, logger)

    check_llm(settings, logger)

    seeded_count = seed_teams_from_config(db, settings.teams_config_path)
    if seeded_count:
        logger.info("Seeded team registry count=%s", seeded_count)

    registry = TeamRegistry(db, ledger_channel=settings.ledger_channel)
    _scheduler = start_scheduler(
        client=startup_client,
        db=db,
        registry=registry,
        default_timezone=settings.default_timezone,
        logger=logger,
        interval_minutes=settings.escalation_interval_minutes,
    )
    register_digest_job(
        scheduler=_scheduler,
        client=startup_client,
        db=db,
        registry=registry,
        settings=settings,
        logger=logger,
    )
    app = create_app(settings, db=db, registry=registry, scheduler=_scheduler, bot_user_id=bot_user_id)
    logger.info(
        "Starting Sync in Socket Mode ledger_channel=%s model=%s",
        settings.ledger_channel,
        settings.llm_model,
    )
    SocketModeHandler(app, settings.slack_app_token).start()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
