from models.contradiction import Contradiction
from models.item import Category, Confidence, Item, ItemKind, RiskLevel, Status
from slack.digest import build_digest


def item(
    item_id: str,
    *,
    status: Status,
    risk_level: RiskLevel,
    subject: str,
) -> Item:
    return Item(
        id=item_id,
        kind=ItemKind.COMMITMENT,
        category=Category.FOLLOW_UP,
        source_channel_id="C1",
        source_message_ts="123.456",
        source_permalink=f"https://slack.example/{item_id}",
        author_user_id="U1",
        owner_user_id="U1",
        text_excerpt=f"{subject} text",
        subject_tags=[subject],
        due_date="2026-06-30",
        risk_level=risk_level,
        risk_types=[],
        confidence=Confidence.EXPLICIT,
        status=status,
        created_at="2026-06-20T00:00:00+00:00",
        updated_at="2026-06-20T00:00:00+00:00",
    )


def test_digest_reflects_counts_and_notable_items() -> None:
    items = [
        item("item-overdue", status=Status.OVERDUE, risk_level=RiskLevel.HIGH, subject="sso"),
        item("item-blocked", status=Status.BLOCKED, risk_level=RiskLevel.MEDIUM, subject="export"),
    ]
    contradictions = [
        Contradiction(
            id="c1",
            item_a_id="item-overdue",
            item_b_id="item-blocked",
            subject="sso",
            summary="Conflict",
            created_at="2026-06-20T00:00:00+00:00",
        )
    ]

    digest = build_digest(items, contradictions)

    assert "*Here’s what Sync is tracking*" in digest
    assert "🔴 Overdue: 1" in digest
    assert "🚧 Blocked: 1" in digest
    assert "high risk: 1" in digest
    assert "*Possible conflicts:* 1" in digest
    assert "<https://slack.example/item-overdue|sso" in digest
    assert "*Waiting or blocked:*" in digest
    assert build_digest(items, contradictions).splitlines()[0] == "*Here’s what Sync is tracking*"
    assert build_digest(items, contradictions, title="*Team digest: Sales*").splitlines()[0] == "*Team digest: Sales*"
