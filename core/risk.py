from __future__ import annotations

from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from models.item import (
    Category,
    EscalationTier,
    Item,
    ItemKind,
    RiskLevel,
    RiskType,
    Status,
)


HIGH_STAKES_CATEGORIES = {
    Category.PRODUCT_PROMISE,
    Category.PRICING_COMMITMENT,
    Category.LEGAL_SECURITY_CLAIM,
    Category.BUG_FIX_ETA,
    Category.CUSTOMER_COMMITMENT,
}
HIGH_STAKES_RISK_TYPES = {
    RiskType.REVENUE_RISK,
    RiskType.CHURN_RISK,
    RiskType.LEGAL_RISK,
    RiskType.SECURITY_RISK,
    RiskType.SLA_RISK,
    RiskType.REPUTATION_RISK,
    RiskType.COMPLIANCE_RISK,
    RiskType.CUSTOMER_TRUST_RISK,
}


def escalation_tier(item: Item, now: datetime) -> EscalationTier:
    if _is_high_stakes(item) and item.status in {Status.OVERDUE, Status.CONTRADICTED}:
        return EscalationTier.URGENT

    deadline = _deadline_date(item)
    if item.risk_level == RiskLevel.LOW or deadline is None:
        return EscalationTier.GENTLE

    deadline_end = _deadline_end(deadline, now.tzinfo)
    if deadline_end - now > timedelta(hours=24):
        return EscalationTier.GENTLE

    if item.status == Status.OVERDUE:
        return EscalationTier.ACTIVE

    if item.kind == ItemKind.DEPENDENCY:
        return EscalationTier.ACTIVE

    if item.risk_level == RiskLevel.HIGH:
        return EscalationTier.ACTIVE

    if deadline == now.date():
        return EscalationTier.REMINDER

    return EscalationTier.GENTLE


def is_overdue_at(item: Item, now_utc: datetime, owner_tz: str) -> bool:
    deadline = _deadline_date(item)
    if deadline is None:
        return False
    deadline_end = deadline_end_utc(deadline, owner_tz)
    return deadline_end < _as_utc(now_utc)


def deadline_end_utc(deadline: date, owner_tz: str) -> datetime:
    tz = _zoneinfo(owner_tz)
    local_end = datetime.combine(deadline, time.max, tzinfo=tz)
    return local_end.astimezone(UTC)


def item_deadline_end_utc(item: Item, owner_tz: str) -> datetime | None:
    deadline = _deadline_date(item)
    if deadline is None:
        return None
    return deadline_end_utc(deadline, owner_tz)


def owner_now(now_utc: datetime, owner_tz: str) -> datetime:
    return _as_utc(now_utc).astimezone(_zoneinfo(owner_tz))


def _deadline_date(item: Item) -> date | None:
    raw = item.needed_by if item.kind == ItemKind.DEPENDENCY else item.due_date
    if not raw:
        raw = item.due_date or item.needed_by
    if not raw:
        return None
    try:
        return date.fromisoformat(raw)
    except ValueError:
        return None


def _deadline_end(deadline: date, tzinfo) -> datetime:
    tz = tzinfo or UTC
    return datetime.combine(deadline, time.max, tzinfo=tz)


def _is_high_stakes(item: Item) -> bool:
    return item.category in HIGH_STAKES_CATEGORIES or any(
        risk_type in HIGH_STAKES_RISK_TYPES for risk_type in item.risk_types
    )


def _zoneinfo(value: str) -> ZoneInfo:
    try:
        return ZoneInfo(value)
    except ZoneInfoNotFoundError:
        return ZoneInfo("UTC")


def _as_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)
