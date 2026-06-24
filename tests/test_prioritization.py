from datetime import UTC, datetime

from core.prioritization import prioritize
from models.item import (
    Category,
    Confidence,
    Item,
    ItemKind,
    RiskLevel,
    Status,
    Verification,
    VerificationVerdict,
)
from store.db import SyncDB


NOW = datetime(2026, 6, 24, 12, tzinfo=UTC)


def make_item(
    item_id: str,
    *,
    risk_level: RiskLevel = RiskLevel.MEDIUM,
    status: Status = Status.DETECTED,
    due_date: str | None = None,
    created_at: str = "2026-06-20T00:00:00+00:00",
    verification: Verification | None = None,
) -> Item:
    return Item(
        id=item_id,
        kind=ItemKind.COMMITMENT,
        category=Category.PRODUCT_PROMISE,
        source_channel_id="C1",
        source_message_ts=f"{item_id}.123",
        source_permalink=f"https://slack.example/{item_id}",
        author_user_id="U1",
        owner_user_id="U1",
        text_excerpt=f"{item_id} update",
        claim=f"{item_id} claim",
        subject_tags=[item_id],
        due_date=due_date,
        risk_level=risk_level,
        risk_types=[],
        confidence=Confidence.EXPLICIT,
        status=status,
        verification=verification,
        created_at=created_at,
        updated_at=created_at,
    )


def contradicted_verification() -> Verification:
    return Verification(
        verdict=VerificationVerdict.CONTRADICTED,
        summary="Conflicts with roadmap.",
        suggested_response=None,
        checked_source="mock",
    )


def unsupported_verification() -> Verification:
    return Verification(
        verdict=VerificationVerdict.UNSUPPORTED,
        summary="No backing evidence.",
        suggested_response=None,
        checked_source="mock",
    )


def test_prioritize_orders_by_risk_deadline_conflict_status_and_age() -> None:
    ranked = prioritize(
        [
            make_item("fresh-low", risk_level=RiskLevel.LOW, due_date="2026-07-30"),
            make_item(
                "overdue-conflict",
                risk_level=RiskLevel.HIGH,
                status=Status.CONTRADICTED,
                due_date="2026-06-23",
                verification=contradicted_verification(),
            ),
            make_item("due-soon", risk_level=RiskLevel.MEDIUM, due_date="2026-06-24"),
            make_item("due-later", risk_level=RiskLevel.MEDIUM, due_date="2026-07-15"),
            make_item("blocked", risk_level=RiskLevel.LOW, status=Status.BLOCKED),
            make_item("waiting", risk_level=RiskLevel.LOW, status=Status.WAITING_ON_EXTERNAL_TEAM),
        ],
        NOW,
    )

    ids = [priority.item.id for priority in ranked]
    assert ids.index("overdue-conflict") < ids.index("fresh-low")
    assert ids.index("due-soon") < ids.index("due-later")
    assert ids.index("blocked") < ids.index("fresh-low")
    assert ids.index("waiting") < ids.index("fresh-low")


def test_completed_and_cancelled_are_excluded() -> None:
    ranked = prioritize(
        [
            make_item("open", status=Status.DETECTED),
            make_item("done", status=Status.COMPLETED),
            make_item("dismissed", status=Status.CANCELLED),
        ],
        NOW,
    )

    assert [priority.item.id for priority in ranked] == ["open"]


def test_tiebreaker_uses_deadline_then_created_at_then_id() -> None:
    ranked = prioritize(
        [
            make_item("later-deadline", risk_level=RiskLevel.LOW, due_date="2026-07-02"),
            make_item("earlier-deadline", risk_level=RiskLevel.LOW, due_date="2026-07-01"),
            make_item(
                "newer-created",
                risk_level=RiskLevel.LOW,
                due_date="2026-07-03",
                created_at="2026-06-20T00:00:00+00:00",
            ),
            make_item(
                "older-created",
                risk_level=RiskLevel.LOW,
                due_date="2026-07-03",
                created_at="2026-06-19T00:00:00+00:00",
            ),
            make_item("b-id", risk_level=RiskLevel.LOW, due_date="2026-07-04"),
            make_item("a-id", risk_level=RiskLevel.LOW, due_date="2026-07-04"),
        ],
        NOW,
    )

    assert [priority.item.id for priority in ranked] == [
        "earlier-deadline",
        "later-deadline",
        "older-created",
        "newer-created",
        "a-id",
        "b-id",
    ]


def test_reason_strings_reflect_signals() -> None:
    ranked = prioritize(
        [
            make_item(
                "unsupported",
                risk_level=RiskLevel.HIGH,
                status=Status.BLOCKED,
                due_date="2026-06-23",
                verification=unsupported_verification(),
            )
        ],
        NOW,
    )

    assert ranked[0].reason == "high risk + overdue + unsupported claim + blocked + open 3+ days"
    assert ranked[0].signals == (
        "high risk",
        "overdue",
        "unsupported claim",
        "blocked",
        "open 3+ days",
    )


def test_prioritize_does_not_mutate_stored_item_risk_status_or_verdict(tmp_path) -> None:
    db = SyncDB(tmp_path / "sync.db")
    try:
        item = make_item(
            "guard",
            risk_level=RiskLevel.HIGH,
            status=Status.CONTRADICTED,
            due_date="2026-06-23",
            verification=contradicted_verification(),
        )
        db.create_item(item)

        before = db.get_item("guard")
        assert before is not None

        prioritize(db.list_items(), NOW)

        after = db.get_item("guard")
        assert after is not None
        assert after.risk_level == before.risk_level
        assert after.status == before.status
        assert after.verification is not None
        assert before.verification is not None
        assert after.verification.verdict == before.verification.verdict
    finally:
        db.close()
