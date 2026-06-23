from __future__ import annotations

import re
from datetime import UTC, datetime, time, timedelta

from core.detector import normalize_subject_tag
from models.item import Item
from store.db import SyncDB


DURATION_RE = re.compile(r"^(\d+)([mhd])$")


class MuteParseError(ValueError):
    pass


def item_key(item_id: str) -> str:
    return f"item:{item_id}"


def channel_key(channel_id: str) -> str:
    return f"channel:{channel_id}"


def topic_key(subject_tag: str) -> str:
    return f"topic:{normalize_subject_tag(subject_tag)}"


def parse_duration(value: str, now: datetime | None = None) -> str:
    active_now = _as_utc(now or datetime.now(UTC))
    clean = value.strip()
    match = DURATION_RE.match(clean)
    if match:
        amount = int(match.group(1))
        unit = match.group(2)
        delta = {
            "m": timedelta(minutes=amount),
            "h": timedelta(hours=amount),
            "d": timedelta(days=amount),
        }[unit]
        if amount <= 0:
            raise MuteParseError("duration must be positive")
        return (active_now + delta).isoformat()

    if clean.casefold().startswith("until "):
        raw_date = clean[6:].strip()
        try:
            parsed_date = datetime.fromisoformat(raw_date).date()
        except ValueError as exc:
            raise MuteParseError("invalid until date") from exc
        until = datetime.combine(parsed_date, time(23, 59, 59), tzinfo=UTC)
        if until <= active_now:
            raise MuteParseError("until date must be in the future")
        return until.isoformat()

    raise MuteParseError("invalid duration")


def is_item_muted(db: SyncDB, item: Item, now: datetime | None = None) -> bool:
    active_now = _as_utc(now or datetime.now(UTC))
    keys = [
        item_key(item.id),
        channel_key(item.source_channel_id),
        *(topic_key(subject) for subject in item.subject_tags),
    ]
    return any(_mute_active(db.get_mute(key), active_now) for key in keys)


def is_channel_muted(db: SyncDB, channel_id: str, now: datetime | None = None) -> bool:
    return _mute_active(db.get_mute(channel_key(channel_id)), _as_utc(now or datetime.now(UTC)))


def mute_until_text(until: str) -> str:
    return until


def _mute_active(until: str | None, now: datetime) -> bool:
    if not until:
        return False
    try:
        parsed = datetime.fromisoformat(until)
    except ValueError:
        return False
    return _as_utc(parsed) > _as_utc(now)


def _as_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)
