from __future__ import annotations

import calendar
import re
from datetime import UTC, datetime, time, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


WEEKDAYS = {
    "monday": 0,
    "tuesday": 1,
    "wednesday": 2,
    "thursday": 3,
    "friday": 4,
    "saturday": 5,
    "sunday": 6,
}

MONTHS = {month.lower(): index for index, month in enumerate(calendar.month_name) if month}
QUARTER_ENDS = {
    "q1": (3, 31),
    "q2": (6, 30),
    "q3": (9, 30),
    "q4": (12, 31),
}


def _zone(author_tz: str) -> ZoneInfo:
    try:
        return ZoneInfo(author_tz)
    except ZoneInfoNotFoundError:
        return ZoneInfo("UTC")


def _base_datetime(message_ts: str, author_tz: str) -> datetime:
    tz = _zone(author_tz)
    try:
        return datetime.fromtimestamp(float(message_ts), UTC).astimezone(tz)
    except ValueError:
        parsed = datetime.fromisoformat(message_ts.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=UTC)
        return parsed.astimezone(tz)


def _last_day(year: int, month: int) -> int:
    return calendar.monthrange(year, month)[1]


def _iso(year: int, month: int, day: int) -> str:
    return datetime(year, month, day).date().isoformat()


def _date_for_time(raw: str, base: datetime) -> str | None:
    lowered = raw.lower()
    if "eod" in lowered or "end of day" in lowered:
        target = datetime.combine(base.date(), time(17, 0), tzinfo=base.tzinfo)
        if target <= base:
            target += timedelta(days=1)
        return target.date().isoformat()

    by_time = re.search(
        r"\bby\s+(\d{1,2})(?::(\d{2}))?\s*(am|pm)\b",
        lowered,
        re.IGNORECASE,
    )
    if by_time:
        hour = int(by_time.group(1))
        minute = int(by_time.group(2) or 0)
        meridiem = by_time.group(3).lower()
        if meridiem == "pm" and hour != 12:
            hour += 12
        if meridiem == "am" and hour == 12:
            hour = 0
        target = datetime.combine(base.date(), time(hour, minute), tzinfo=base.tzinfo)
        if target <= base:
            target += timedelta(days=1)
        return target.date().isoformat()

    return None


def _next_weekday(base: datetime, weekday: int) -> str:
    days = (weekday - base.weekday()) % 7
    if days == 0:
        days = 7
    return (base.date() + timedelta(days=days)).isoformat()


def _next_month_day(base: datetime, day: int) -> str | None:
    if day < 1 or day > 31:
        return None
    year = base.year
    month = base.month
    for _ in range(13):
        last = _last_day(year, month)
        if day <= last:
            candidate = datetime(year, month, day).date()
            if candidate >= base.date():
                return candidate.isoformat()
        month += 1
        if month == 13:
            month = 1
            year += 1
    return None


def _quarter_end(raw: str, base: datetime) -> str | None:
    match = re.search(r"\b(q[1-4])\b", raw.lower())
    if not match:
        return None
    month, day = QUARTER_ENDS[match.group(1)]
    year = base.year
    candidate = datetime(year, month, day).date()
    if candidate < base.date():
        year += 1
    return _iso(year, month, day)


def _end_of_named_month(raw: str, base: datetime) -> str | None:
    match = re.search(r"\bend of\s+([a-zA-Z]+)\b", raw, re.IGNORECASE)
    if not match:
        return None
    month = MONTHS.get(match.group(1).lower())
    if month is None:
        return None
    year = base.year
    day = _last_day(year, month)
    candidate = datetime(year, month, day).date()
    if candidate < base.date():
        year += 1
        day = _last_day(year, month)
    return _iso(year, month, day)


def resolve_due(raw: str | None, msg_ts: str, author_tz: str) -> str | None:
    if raw is None or raw.strip() == "":
        return None

    base = _base_datetime(msg_ts, author_tz)
    lowered = raw.strip().lower()

    timed = _date_for_time(lowered, base)
    if timed is not None:
        return timed

    if re.search(r"\btoday\b", lowered):
        target = datetime.combine(base.date(), time(23, 59), tzinfo=base.tzinfo)
        if target <= base:
            target += timedelta(days=1)
        return target.date().isoformat()

    if re.search(r"\btomorrow\b", lowered):
        return (base.date() + timedelta(days=1)).isoformat()

    if re.search(r"\bnext week\b", lowered):
        return _next_weekday(base, WEEKDAYS["friday"])

    if re.search(r"\bend of (?:the )?month\b", lowered):
        return _iso(base.year, base.month, _last_day(base.year, base.month))

    named_month = _end_of_named_month(lowered, base)
    if named_month is not None:
        return named_month

    quarter = _quarter_end(lowered, base)
    if quarter is not None:
        return quarter

    ordinal = re.search(r"\b(?:the\s+)?(\d{1,2})(?:st|nd|rd|th)\b", lowered)
    if ordinal:
        return _next_month_day(base, int(ordinal.group(1)))

    for name, weekday in WEEKDAYS.items():
        if re.search(rf"\b{name}\b", lowered):
            return _next_weekday(base, weekday)

    return None

