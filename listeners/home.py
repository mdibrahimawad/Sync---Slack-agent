from __future__ import annotations

from slack_bolt import App

from core.demo_seed import run_seed
from config import Settings
from core.router import slack_api_call
from core.team_registry import TeamRegistry
from integrations.canvas import update_ledger
from listeners.messages import enqueue_llm_job
from slack.home_view import RESET_DEMO_ACTION_ID, SEED_DEMO_ACTION_ID, build_home_view
from store.db import SyncDB


def register(app: App, db: SyncDB, registry: TeamRegistry, settings: Settings) -> None:
    @app.event("app_home_opened")
    def on_app_home_opened(event, client, logger):
        user_id = event.get("user")
        if not user_id:
            logger.warning("app_home_opened event had no user id")
            return
        publish_home(client, db, user_id, logger)

    @app.action(RESET_DEMO_ACTION_ID)
    def on_reset_demo(ack, body, client, logger):
        handle_reset_demo_action(
            ack=ack,
            body=body,
            client=client,
            logger=logger,
            db=db,
            fallback_channel=settings.ledger_channel,
        )

    @app.action(SEED_DEMO_ACTION_ID)
    def on_seed_demo(ack, body, client, logger):
        handle_seed_demo_action(
            ack=ack,
            body=body,
            client=client,
            logger=logger,
            db=db,
            registry=registry,
            settings=settings,
            fallback_channel=settings.ledger_channel,
        )


def handle_reset_demo_action(
    *,
    ack,
    body: dict,
    client,
    logger,
    db: SyncDB,
    fallback_channel: str,
) -> None:
    ack()
    user_id = _body_user_id(body)
    db.reset_demo_data()
    update_ledger(client, db, logger)
    if user_id:
        publish_home(client, db, user_id, logger)
    _post_home_ephemeral(
        client,
        logger,
        body=body,
        fallback_channel=fallback_channel,
        text="Demo reset is done. I cleared items, conflicts, mutes, and processed events.",
    )


def handle_seed_demo_action(
    *,
    ack,
    body: dict,
    client,
    logger,
    db: SyncDB,
    registry: TeamRegistry,
    settings: Settings,
    fallback_channel: str,
    enqueue_fn=enqueue_llm_job,
    seed_runner=run_seed,
) -> None:
    ack()
    user_id = _body_user_id(body)

    def job() -> None:
        try:
            result = seed_runner(client, db, registry, settings, logger)
            if user_id:
                publish_home(client, db, user_id, logger)
            _post_home_ephemeral(
                client,
                logger,
                body=body,
                fallback_channel=fallback_channel,
                text=result.summary_text(),
            )
        except Exception as exc:
            logger.error("Seed demo job failed error=%s", exc)
            _post_home_ephemeral(
                client,
                logger,
                body=body,
                fallback_channel=fallback_channel,
                text="Demo seed failed. Check the logs for details.",
            )

    enqueue_fn(job, logger, description="seed_demo")


def publish_home(client, db: SyncDB, user_id: str, logger) -> None:
    response = slack_api_call(client.views_publish, logger, user_id=user_id, view=build_home_view(db))
    if response is not None:
        logger.info("Published App Home user=%s", user_id)
        return
    logger.warning("Failed to publish App Home user=%s", user_id)


def _post_home_ephemeral(
    client,
    logger,
    *,
    body: dict,
    fallback_channel: str,
    text: str,
) -> None:
    user_id = _body_user_id(body)
    channel_id = _body_channel_id(body) or fallback_channel
    if not user_id or not channel_id:
        logger.warning("Cannot post home action response without channel_id/user_id")
        return
    slack_api_call(
        client.chat_postEphemeral,
        logger,
        channel=channel_id,
        user=user_id,
        text=text,
    )


def _body_user_id(body: dict) -> str | None:
    user = body.get("user")
    if isinstance(user, dict):
        value = user.get("id")
        return str(value) if value else None
    return None


def _body_channel_id(body: dict) -> str | None:
    channel = body.get("channel")
    if isinstance(channel, dict):
        value = channel.get("id")
        return str(value) if value else None
    return None
