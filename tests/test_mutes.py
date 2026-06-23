from __future__ import annotations

from datetime import UTC, datetime

import pytest

from core.mutes import MuteParseError, channel_key, is_channel_muted, is_item_muted, item_key, parse_duration, topic_key
from models.item import Category, Confidence, Item, ItemKind, RiskLevel, Status
from store.db import SyncDB


def make_item() -> Item:
    return Item(
        id="item-1",
        kind=ItemKind.COMMITMENT,
        category=Category.FOLLOW_UP,
        source_channel_id="C1",
        source_message_ts="123.456",
        source_permalink="https://slack.example/message",
        author_user_id="U1",
        owner_user_id="U1",
        text_excerpt="I will send notes.",
        subject_tags=["feature:export", "launch-date"],
        due_date="2026-06-30",
        risk_level=RiskLevel.MEDIUM,
        risk_types=[],
        confidence=Confidence.EXPLICIT,
        status=Status.DETECTED,
    )


def test_parse_duration_relative_and_until_date() -> None:
    now = datetime(2026, 6, 20, 10, 0, tzinfo=UTC)

    assert parse_duration("30m", now) == "2026-06-20T10:30:00+00:00"
    assert parse_duration("2h", now) == "2026-06-20T12:00:00+00:00"
    assert parse_duration("3d", now) == "2026-06-23T10:00:00+00:00"
    assert parse_duration("until 2026-06-21", now) == "2026-06-21T23:59:59+00:00"


def test_parse_duration_rejects_bad_input() -> None:
    now = datetime(2026, 6, 20, 10, 0, tzinfo=UTC)

    for value in ("", "15x", "0m", "until nope", "until 2026-06-19"):
        with pytest.raises(MuteParseError):
            parse_duration(value, now)


def test_mute_keys_and_active_expired_logic(tmp_path) -> None:
    db = SyncDB(tmp_path / "sync.db")
    item = make_item()
    now = datetime(2026, 6, 20, 10, tzinfo=UTC)
    try:
        assert item_key("abc") == "item:abc"
        assert channel_key("C1") == "channel:C1"
        assert topic_key("Feature Export") == "topic:feature-export"

        db.set_mute(item_key(item.id), "2026-06-20T09:00:00+00:00")
        assert is_item_muted(db, item, now) is False

        db.set_mute(channel_key(item.source_channel_id), "2026-06-20T11:00:00+00:00")
        assert is_item_muted(db, item, now) is True
        assert is_channel_muted(db, "C1", now) is True

        db.set_mute(channel_key(item.source_channel_id), "2026-06-20T09:00:00+00:00")
        db.set_mute(topic_key("launch_date"), "2026-06-20T11:00:00+00:00")
        assert is_item_muted(db, item, now) is True
    finally:
        db.close()
