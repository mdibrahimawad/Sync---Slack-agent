from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from core.risk import item_deadline_end_utc
from models.item import Item, RiskLevel, Status, VerificationVerdict
from slack.display import friendly_date, risk_label


OPEN_EXCLUDED_STATUSES = {Status.COMPLETED, Status.CANCELLED}
RISK_WEIGHTS = {
    RiskLevel.HIGH: 60,
    RiskLevel.MEDIUM: 35,
    RiskLevel.LOW: 10,
}
STATUS_WEIGHTS = {
    Status.BLOCKED: 20,
    Status.WAITING_ON_EXTERNAL_TEAM: 15,
    Status.WAITING_ON_OWNER: 10,
    Status.NEEDS_CONFIRMATION: 8,
    Status.ASSIGNED: 5,
    Status.IN_PROGRESS: 5,
    Status.OVERDUE: 10,
}
STATUS_REASON = {
    Status.BLOCKED: "blocked",
    Status.WAITING_ON_EXTERNAL_TEAM: "waiting on another team",
    Status.WAITING_ON_OWNER: "waiting on owner",
    Status.NEEDS_CONFIRMATION: "needs confirming",
    Status.ASSIGNED: "assigned",
    Status.IN_PROGRESS: "in progress",
}


@dataclass(frozen=True)
class PriorityItem:
    item: Item
    score: int
    reason: str
    signals: tuple[str, ...]


def prioritize(items: list[Item], now: datetime) -> list[PriorityItem]:
    active_now = _as_utc(now)
    ranked = [_score_item(item, active_now) for item in items if item.status not in OPEN_EXCLUDED_STATUSES]
    return sorted(
        ranked,
        key=lambda priority: (
            -priority.score,
            _deadline_sort(priority.item),
            _created_at(priority.item.created_at),
            priority.item.id,
        ),
    )


def _score_item(item: Item, now: datetime) -> PriorityItem:
    score = RISK_WEIGHTS[item.risk_level]
    signals: list[str] = [risk_label(item.risk_level)]

    deadline = item_deadline_end_utc(item, "UTC")
    if deadline is not None:
        if deadline < now:
            score += 45
            signals.append("overdue")
        else:
            until_deadline = deadline - now
            if until_deadline <= timedelta(hours=24):
                score += 20
                signals.append(f"due {friendly_date(item.needed_by or item.due_date)}")
            elif until_deadline <= timedelta(days=7):
                score += 10
                signals.append(f"due {friendly_date(item.needed_by or item.due_date)}")

    if item.status == Status.CONTRADICTED or _verdict(item) == VerificationVerdict.CONTRADICTED:
        score += 40
        signals.append("conflict on record")
    elif _verdict(item) == VerificationVerdict.UNSUPPORTED:
        score += 25
        signals.append("unsupported claim")

    status_weight = STATUS_WEIGHTS.get(item.status, 0)
    if status_weight:
        score += status_weight
        status_signal = STATUS_REASON.get(item.status)
        if status_signal and status_signal not in signals:
            signals.append(status_signal)

    age_points = _age_points(item.created_at, now)
    if age_points:
        score += age_points
        signals.append(f"open {age_points * 3}+ days")

    return PriorityItem(
        item=item,
        score=score,
        reason=" + ".join(signals),
        signals=tuple(signals),
    )


def _verdict(item: Item) -> VerificationVerdict | None:
    if item.verification is None:
        return None
    return item.verification.verdict


def _age_points(created_at: str, now: datetime) -> int:
    created = _created_at(created_at)
    if created == _max_datetime():
        return 0
    age_days = max((now - created).days, 0)
    return min(age_days // 3, 10)


def _deadline_sort(item: Item) -> datetime:
    return item_deadline_end_utc(item, "UTC") or _max_datetime()


def _created_at(value: str) -> datetime:
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return _max_datetime()
    return _as_utc(parsed)


def _as_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _max_datetime() -> datetime:
    return datetime.max.replace(tzinfo=UTC)
