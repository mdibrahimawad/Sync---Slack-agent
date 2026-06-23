from __future__ import annotations

import time
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Callable

from core.contradiction import ContradictionSchema
from core.router import slack_api_call
from core.team_registry import TeamRegistry
from core.verifier import IntegrationSettings, VerifySchema
from llm import chat_json
from store.db import SyncDB


IGNORED_SUBTYPES = {
    "bot_message",
    "channel_join",
    "channel_leave",
    "channel_topic",
    "channel_purpose",
    "channel_name",
    "thread_broadcast",
}


@dataclass(frozen=True)
class HistoryScanResult:
    reviewed: int
    skipped: int
    detected: int
    merged: int


def bot_user_id(client, logger) -> str | None:
    if not hasattr(client, "auth_test"):
        return None
    response = slack_api_call(client.auth_test, logger)
    if isinstance(response, dict):
        value = response.get("user_id")
        return str(value) if value else None
    return None


def eligible_history_message(message: dict, own_bot_user_id: str | None) -> bool:
    subtype = message.get("subtype")
    if message.get("bot_id") or subtype in IGNORED_SUBTYPES:
        return False
    if own_bot_user_id and message.get("user") == own_bot_user_id:
        return False
    text = message.get("text")
    return isinstance(text, str) and bool(text.strip())


def run_history_scan(
    *,
    channel_id: str,
    client,
    logger,
    db: SyncDB,
    registry: TeamRegistry,
    default_timezone: str,
    user_client=None,
    integration_settings: IntegrationSettings | None = None,
    limit: int = 25,
    oldest: str | None = None,
    pace_seconds: float = 0.0,
    own_bot_user_id: str | None = None,
    thread_context_limit: int = 0,
    chat_json_fn: Callable[[str, type[VerifySchema | ContradictionSchema]], object] = chat_json,
    handle_message_fn=None,
) -> HistoryScanResult:
    if handle_message_fn is None:
        from listeners.messages import handle_message as handle_message_fn

    history_kwargs = {"channel": channel_id, "limit": limit}
    if oldest:
        history_kwargs["oldest"] = oldest
    response = slack_api_call(client.conversations_history, logger, **history_kwargs)
    messages = response.get("messages", []) if isinstance(response, dict) else []
    if not isinstance(messages, list):
        messages = []

    active_bot_user_id = own_bot_user_id if own_bot_user_id is not None else bot_user_id(client, logger)
    reviewed = len(messages)
    skipped = 0
    detected = 0
    merged = 0
    for message in reversed(messages):
        if not isinstance(message, dict) or not eligible_history_message(message, active_bot_user_id):
            skipped += 1
            continue
        ts = str(message.get("ts") or "")
        before_ids = {item.id for item in db.list_items()}
        event = {
            "channel": channel_id,
            "ts": ts,
            "user": message.get("user"),
            "text": message.get("text") or "",
            "thread_ts": message.get("thread_ts"),
            "event_ts": ts,
        }
        try:
            handle_message_fn(
                event=event,
                client=client,
                logger=logger,
                db=db,
                registry=registry,
                default_timezone=default_timezone,
                chat_json_fn=chat_json_fn,
                user_client=user_client,
                integration_settings=integration_settings,
                verification_chat_json_fn=chat_json_fn,
                contradiction_chat_json_fn=chat_json_fn,
                force=True,
                bot_user_id=active_bot_user_id,
                thread_context_limit=thread_context_limit,
            )
        except Exception as exc:
            skipped += 1
            logger.exception("History scan message failed channel=%s ts=%s error=%s", channel_id, ts, exc)
            continue

        after_source_ids = {item.id for item in db.items_for_source_message(channel_id, ts)}
        after_ids = {item.id for item in db.list_items()}
        new_ids = after_ids - before_ids
        if new_ids:
            detected += len(new_ids)
        elif after_source_ids:
            merged += 1
        if pace_seconds > 0:
            time.sleep(pace_seconds)

    return HistoryScanResult(reviewed=reviewed, skipped=skipped, detected=detected, merged=merged)


def oldest_for_days(days: int, *, now: datetime | None = None) -> str:
    active_now = now or datetime.now(UTC)
    if active_now.tzinfo is None:
        active_now = active_now.replace(tzinfo=UTC)
    return str((active_now - timedelta(days=days)).timestamp())
