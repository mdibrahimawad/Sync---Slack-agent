from __future__ import annotations

from datetime import UTC, datetime

from slack_bolt import App

from config import Settings
from core.audit import record_audit
from core.history_scan import oldest_for_days, run_history_scan
from core.router import slack_api_call
from core.team_registry import TeamRegistry
from integrations.canvas import update_ledger
from integrations.slack_client import create_slack_web_client
from listeners.messages import enqueue_llm_job
from listeners.messages import update_item_card
from llm import chat_json
from models.item import Status
from store.db import SyncDB


COMPLETE_REACTION = "white_check_mark"


def register(
    app: App,
    db: SyncDB,
    registry: TeamRegistry,
    settings: Settings,
    *,
    bot_user_id: str | None = None,
) -> None:
    user_client = create_slack_web_client(settings.slack_user_token)

    @app.event("reaction_added")
    def on_reaction_added(event, client, logger):
        handle_reaction_added(
            event=event,
            client=client,
            logger=logger,
            db=db,
            registry=registry,
        )

    @app.event("member_joined_channel")
    def on_member_joined_channel(event, client, logger):
        handle_member_joined_channel(
            event=event,
            client=client,
            logger=logger,
            db=db,
            registry=registry,
            settings=settings,
            bot_user_id=bot_user_id,
            user_client=user_client,
        )


def handle_reaction_added(*, event: dict, client, logger, db: SyncDB, registry: TeamRegistry) -> None:
    if event.get("reaction") != COMPLETE_REACTION:
        return
    item_ref = event.get("item") if isinstance(event.get("item"), dict) else {}
    if item_ref.get("type") != "message":
        return
    channel_id = item_ref.get("channel")
    message_ts = item_ref.get("ts")
    actor_id = event.get("user")
    if not channel_id or not message_ts or not actor_id:
        logger.warning("reaction_added missing channel/ts/user")
        return

    changed = False
    for item in db.items_for_source_message(str(channel_id), str(message_ts)):
        if not _can_complete(item, str(actor_id), registry):
            continue
        updated = item.model_copy(
            update={
                "status": Status.COMPLETED,
                "updated_at": datetime.now(UTC).isoformat(),
            }
        )
        db.update_item(updated)
        record_audit(
            db,
            action="completed",
            actor_user_id=str(actor_id),
            item_id=updated.id,
            channel_id=updated.source_channel_id,
            detail="completed by reaction",
        )
        update_item_card(client, logger, updated)
        changed = True

    if changed:
        update_ledger(client, db, logger)


def _can_complete(item, actor_id: str, registry: TeamRegistry) -> bool:
    if actor_id == item.owner_user_id:
        return True
    team = registry.team_for_channel(item.source_channel_id)
    return bool(team is not None and team.manager_user_id and team.manager_user_id == actor_id)


def handle_member_joined_channel(
    *,
    event: dict,
    client,
    logger,
    db: SyncDB,
    registry: TeamRegistry,
    settings: Settings,
    bot_user_id: str | None,
    user_client=None,
    enqueue_fn=enqueue_llm_job,
) -> None:
    channel_id = event.get("channel")
    joined_user = event.get("user")
    if not channel_id or not joined_user or joined_user != bot_user_id:
        return

    if not registry.is_monitored(str(channel_id)):
        slack_api_call(
            client.chat_postMessage,
            logger,
            channel=channel_id,
            text="Thanks for adding Sync. Run `/sync setup` here to start watching this channel.",
        )
        return

    event_key = f"backfill:{channel_id}"
    if db.has_processed_event(event_key):
        logger.info("Backfill already processed channel=%s", channel_id)
        return
    db.mark_processed_event(event_key, datetime.now(UTC).isoformat())

    def job() -> None:
        result = run_history_scan(
            channel_id=str(channel_id),
            client=client,
            logger=logger,
            db=db,
            registry=registry,
            default_timezone=settings.default_timezone,
            user_client=user_client,
            limit=settings.backfill_message_cap,
            oldest=oldest_for_days(settings.backfill_days),
            pace_seconds=settings.backfill_pace_seconds,
            own_bot_user_id=bot_user_id,
            thread_context_limit=settings.thread_context_limit,
            chat_json_fn=chat_json,
        )
        logger.info(
            "Backfill finished channel=%s reviewed=%s skipped=%s found=%s updated=%s",
            channel_id,
            result.reviewed,
            result.skipped,
            result.detected,
            result.merged,
        )

    enqueue_fn(job, logger, description=f"backfill channel={channel_id}")
