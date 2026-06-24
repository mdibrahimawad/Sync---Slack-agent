from __future__ import annotations

import json
from collections import Counter
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Callable

from pydantic import BaseModel, Field, ValidationError

import llm
from core.risk import item_deadline_end_utc
from models.item import Item, RiskLevel, Status
from slack.display import risk_label, status_display
from store.db import SyncDB


OPEN_EXCLUDED_STATUSES = {Status.COMPLETED, Status.CANCELLED}


class TrendHeadlineSchema(BaseModel):
    headline: str = Field(min_length=1, max_length=200)


@dataclass(frozen=True)
class TrendCounts:
    open_by_status: dict[Status, int] = field(default_factory=dict)
    open_by_risk: dict[RiskLevel, int] = field(default_factory=dict)
    overdue_this_week: int = 0
    overdue_this_month: int = 0
    new_contradictions: int = 0
    completed_in_window: int = 0


@dataclass(frozen=True)
class OwnerLoad:
    user_id: str
    open_count: int


@dataclass(frozen=True)
class ChannelTrend:
    channel_id: str
    label: str
    open_count: int
    overdue_count: int
    contradiction_count: int


@dataclass(frozen=True)
class TrendResult:
    counts: TrendCounts
    owner_load: list[OwnerLoad]
    channel_trends: list[ChannelTrend]
    lines: list[str]
    headline: str | None = None


HeadlineFn = Callable[[dict], str | None]


def build_trends(
    db: SyncDB,
    now: datetime,
    window_days: int = 30,
    headline_fn: HeadlineFn | None = None,
) -> TrendResult:
    active_now = _as_utc(now)
    window_start = active_now - timedelta(days=window_days)
    week_start = _week_start(active_now)
    month_start = active_now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)

    items = db.list_items()
    contradictions = db.list_contradictions()
    audit_entries = db.list_audit_since(window_start.isoformat())
    open_items = [item for item in items if _is_open(item)]
    overdue_open_items = [item for item in open_items if _is_overdue(item, active_now)]

    counts = TrendCounts(
        open_by_status=dict(Counter(item.status for item in open_items)),
        open_by_risk=dict(Counter(item.risk_level for item in open_items)),
        overdue_this_week=sum(1 for item in overdue_open_items if _deadline_in_window(item, week_start, active_now)),
        overdue_this_month=sum(1 for item in overdue_open_items if _deadline_in_window(item, month_start, active_now)),
        new_contradictions=_new_contradictions_count(contradictions, audit_entries, window_start),
        completed_in_window=_completed_count(audit_entries),
    )
    owner_load = _owner_load(open_items)
    channel_trends = _channel_trends(items, open_items, overdue_open_items, contradictions, db)
    lines = _render_lines(counts, owner_load, channel_trends, window_days)
    payload = _headline_payload(counts, owner_load, channel_trends, window_days)
    headline = _call_headline(headline_fn, payload)
    return TrendResult(
        counts=counts,
        owner_load=owner_load,
        channel_trends=channel_trends,
        lines=lines,
        headline=headline,
    )


def generate_trend_headline(payload: dict) -> str | None:
    prompt = (
        "Summarize only these computed Sync trend numbers in one sentence; "
        "do not invent counts, item names, owners, or channels. Return ONLY JSON "
        'like {"headline":"..."}. Computed numbers:\n'
        f"{json.dumps(payload, separators=(',', ':'))}"
    )
    try:
        parsed = llm.chat_json(prompt, TrendHeadlineSchema)
    except Exception:
        return None
    if parsed is None:
        return None
    return _clean_headline(parsed.headline)


def render_trends(result: TrendResult, max_lines: int = 8) -> str:
    lines = ["*Trends:*"]
    if result.headline:
        lines.append(result.headline)
    selected_lines = result.lines[:max_lines]
    if selected_lines:
        lines.extend(f"- {line}" for line in selected_lines)
    elif not result.headline:
        lines.append("No trends yet")
    return "\n".join(lines)


def _is_open(item: Item) -> bool:
    return item.status not in OPEN_EXCLUDED_STATUSES


def _is_overdue(item: Item, now: datetime) -> bool:
    deadline = item_deadline_end_utc(item, "UTC")
    return deadline is not None and deadline < _as_utc(now)


def _deadline_in_window(item: Item, window_start: datetime, now: datetime) -> bool:
    deadline = item_deadline_end_utc(item, "UTC")
    return deadline is not None and window_start <= deadline < _as_utc(now)


def _new_contradictions_count(contradictions, audit_entries: list[dict[str, str | None]], window_start: datetime) -> int:
    row_summaries = set()
    row_ids = set()
    for contradiction in contradictions:
        created_at = _parse_datetime(contradiction.created_at)
        if created_at is not None and created_at >= window_start:
            row_ids.add(contradiction.id)
            if contradiction.summary:
                row_summaries.add(contradiction.summary)

    audit_keys = {
        entry.get("detail") or entry.get("item_id") or entry.get("id") or ""
        for entry in audit_entries
        if entry.get("action") == "contradiction_recorded"
    }
    audit_keys.discard("")
    return len(row_ids) + len(audit_keys - row_summaries)


def _completed_count(audit_entries: list[dict[str, str | None]]) -> int:
    completed = {
        entry.get("item_id") or entry.get("id") or ""
        for entry in audit_entries
        if entry.get("action") == "completed"
    }
    completed.discard("")
    return len(completed)


def _owner_load(open_items: list[Item]) -> list[OwnerLoad]:
    counts = Counter(item.owner_user_id for item in open_items if item.owner_user_id)
    return [
        OwnerLoad(user_id=user_id, open_count=count)
        for user_id, count in counts.most_common(5)
    ]


def _channel_trends(
    all_items: list[Item],
    open_items: list[Item],
    overdue_open_items: list[Item],
    contradictions,
    db: SyncDB,
) -> list[ChannelTrend]:
    channels = sorted({item.source_channel_id for item in all_items if item.source_channel_id})
    team_by_channel = {}
    for team in db.list_teams():
        for channel_id in team.channel_ids:
            team_by_channel[channel_id] = team.name

    trends = []
    for channel_id in channels:
        channel_item_ids = {item.id for item in all_items if item.source_channel_id == channel_id}
        open_count = sum(1 for item in open_items if item.source_channel_id == channel_id)
        overdue_count = sum(1 for item in overdue_open_items if item.source_channel_id == channel_id)
        contradiction_count = sum(
            1
            for contradiction in contradictions
            if contradiction.item_a_id in channel_item_ids or contradiction.item_b_id in channel_item_ids
        )
        if open_count == 0 and overdue_count == 0 and contradiction_count == 0:
            continue
        label = f"{team_by_channel.get(channel_id, channel_id)} channel"
        trends.append(
            ChannelTrend(
                channel_id=channel_id,
                label=label,
                open_count=open_count,
                overdue_count=overdue_count,
                contradiction_count=contradiction_count,
            )
        )
    return sorted(
        trends,
        key=lambda trend: (-trend.overdue_count, -trend.contradiction_count, -trend.open_count, trend.label),
    )[:5]


def _render_lines(
    counts: TrendCounts,
    owner_load: list[OwnerLoad],
    channel_trends: list[ChannelTrend],
    window_days: int,
) -> list[str]:
    lines = []
    if counts.open_by_status:
        lines.append(
            "Open by status: "
            + " · ".join(
                f"{status_display(status)}: {count}"
                for status, count in sorted(counts.open_by_status.items(), key=lambda item: item[0].value)
                if count
            )
        )
    if counts.open_by_risk:
        lines.append(
            "Open by risk: "
            + " · ".join(
                f"{risk_label(risk)}: {count}"
                for risk, count in sorted(counts.open_by_risk.items(), key=lambda item: item[0].value)
                if count
            )
        )
    if counts.overdue_this_week or counts.overdue_this_month:
        lines.append(
            f"Open overdue: {counts.overdue_this_week} this week · "
            f"{counts.overdue_this_month} this month"
        )
    if counts.new_contradictions:
        lines.append(f"New conflicts: {counts.new_contradictions} in the last {window_days} days")
    if counts.completed_in_window:
        lines.append(f"Completed: {counts.completed_in_window} in the last {window_days} days")
    if owner_load:
        lines.append(
            "Top owners: "
            + " · ".join(f"<@{owner.user_id}>: {owner.open_count}" for owner in owner_load[:3])
        )
    for trend in channel_trends[:3]:
        pieces = [f"{trend.open_count} open"]
        if trend.overdue_count:
            pieces.append(f"{trend.overdue_count} overdue")
        if trend.contradiction_count:
            pieces.append(f"{trend.contradiction_count} conflicts")
        lines.append(f"{trend.label}: " + " · ".join(pieces))
    return [line for line in lines if not line.endswith(": ")]


def _headline_payload(
    counts: TrendCounts,
    owner_load: list[OwnerLoad],
    channel_trends: list[ChannelTrend],
    window_days: int,
) -> dict:
    return {
        "window_days": window_days,
        "open_by_status": {status.value: count for status, count in counts.open_by_status.items()},
        "open_by_risk": {risk.value: count for risk, count in counts.open_by_risk.items()},
        "overdue_this_week": counts.overdue_this_week,
        "overdue_this_month": counts.overdue_this_month,
        "new_contradictions": counts.new_contradictions,
        "completed_in_window": counts.completed_in_window,
        "top_owners": [owner.__dict__ for owner in owner_load[:5]],
        "channels": [trend.__dict__ for trend in channel_trends[:5]],
    }


def _call_headline(headline_fn: HeadlineFn | None, payload: dict) -> str | None:
    if headline_fn is None:
        return None
    try:
        return _clean_headline(headline_fn(payload))
    except (TypeError, ValueError, ValidationError):
        return None
    except Exception:
        return None


def _clean_headline(value: str | None) -> str | None:
    if not value:
        return None
    clean = " ".join(value.strip().split())
    if not clean:
        return None
    return clean[:200]


def _week_start(now: datetime) -> datetime:
    start = now - timedelta(days=now.weekday())
    return start.replace(hour=0, minute=0, second=0, microsecond=0)


def _parse_datetime(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        return _as_utc(datetime.fromisoformat(value))
    except ValueError:
        return None


def _as_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)
