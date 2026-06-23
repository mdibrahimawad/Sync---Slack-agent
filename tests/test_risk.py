from datetime import UTC, datetime

from core.risk import escalation_tier, is_overdue_at
from models.item import Category, Confidence, EscalationTier, Item, ItemKind, RiskLevel, RiskType, Status


def make_item(
    *,
    kind: ItemKind = ItemKind.COMMITMENT,
    category: Category = Category.FOLLOW_UP,
    risk_level: RiskLevel = RiskLevel.MEDIUM,
    risk_types: list[RiskType] | None = None,
    status: Status = Status.DETECTED,
    due_date: str | None = "2026-06-20",
    needed_by: str | None = None,
) -> Item:
    return Item(
        id="item-1",
        kind=kind,
        category=category,
        source_channel_id="C1",
        source_message_ts="123.456",
        thread_ts="123.456",
        source_permalink="https://slack.example/message",
        author_user_id="U1",
        owner_user_id="U1",
        text_excerpt="I will send the launch note.",
        subject_tags=["launch"],
        due_date=due_date,
        needed_by=needed_by,
        risk_level=risk_level,
        risk_types=risk_types or [],
        confidence=Confidence.EXPLICIT,
        status=status,
        created_at="2026-06-20T00:00:00+00:00",
        updated_at="2026-06-20T00:00:00+00:00",
    )


def test_escalation_tier_gentle_for_low_risk_no_deadline_or_more_than_24h() -> None:
    now = datetime(2026, 6, 20, 9, tzinfo=UTC)

    assert escalation_tier(make_item(risk_level=RiskLevel.LOW), now) == EscalationTier.GENTLE
    assert escalation_tier(make_item(due_date=None), now) == EscalationTier.GENTLE
    assert escalation_tier(make_item(due_date="2026-06-22"), now) == EscalationTier.GENTLE


def test_escalation_tier_reminder_for_normal_item_due_today() -> None:
    now = datetime(2026, 6, 20, 9, tzinfo=UTC)

    assert escalation_tier(make_item(), now) == EscalationTier.REMINDER


def test_escalation_tier_active_for_overdue_dependency_or_high_risk_within_24h() -> None:
    now = datetime(2026, 6, 20, 9, tzinfo=UTC)

    assert escalation_tier(make_item(status=Status.OVERDUE), now) == EscalationTier.ACTIVE
    assert (
        escalation_tier(
            make_item(
                kind=ItemKind.DEPENDENCY,
                category=Category.DEPENDENCY,
                due_date=None,
                needed_by="2026-06-20",
            ),
            now,
        )
        == EscalationTier.ACTIVE
    )
    assert escalation_tier(make_item(risk_level=RiskLevel.HIGH), now) == EscalationTier.ACTIVE


def test_escalation_tier_urgent_for_high_stakes_overdue_or_contradicted() -> None:
    now = datetime(2026, 6, 20, 9, tzinfo=UTC)

    assert (
        escalation_tier(
            make_item(
                category=Category.CUSTOMER_COMMITMENT,
                status=Status.OVERDUE,
                risk_level=RiskLevel.HIGH,
            ),
            now,
        )
        == EscalationTier.URGENT
    )
    assert (
        escalation_tier(
            make_item(
                risk_types=[RiskType.CUSTOMER_TRUST_RISK],
                status=Status.CONTRADICTED,
                risk_level=RiskLevel.HIGH,
            ),
            now,
        )
        == EscalationTier.URGENT
    )


def test_overdue_uses_end_of_day_in_owner_timezone() -> None:
    item = make_item(due_date="2026-06-20")

    assert is_overdue_at(item, datetime(2026, 6, 20, 19, 59, tzinfo=UTC), "Asia/Dubai") is False
    assert is_overdue_at(item, datetime(2026, 6, 20, 20, 1, tzinfo=UTC), "Asia/Dubai") is True
