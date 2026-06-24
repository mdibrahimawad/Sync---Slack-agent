from models.item import Category, Confidence, Item, ItemKind, RiskLevel, Status
from core.trends import TrendCounts, TrendResult
from slack.home_view import PRIVACY_LINE, RESET_DEMO_ACTION_ID, SEED_DEMO_ACTION_ID, build_home_view
from store.db import SyncDB


def make_item(item_id: str, *, status: Status, risk_level: RiskLevel, subject: str) -> Item:
    return Item(
        id=item_id,
        kind=ItemKind.COMMITMENT,
        category=Category.FOLLOW_UP,
        source_channel_id="C1",
        source_message_ts="123.456",
        source_permalink=f"https://slack.example/{item_id}",
        author_user_id="U1",
        owner_user_id="U1",
        text_excerpt=f"{subject} commitment",
        subject_tags=[subject],
        due_date="2026-06-30",
        risk_level=risk_level,
        risk_types=[],
        confidence=Confidence.EXPLICIT,
        status=status,
        created_at="2026-06-20T00:00:00+00:00",
        updated_at="2026-06-20T00:00:00+00:00",
    )


def test_home_view_shows_counts_privacy_top_items_and_buttons(tmp_path) -> None:
    db = SyncDB(tmp_path / "sync.db")
    try:
        db.create_item(make_item("item-1", status=Status.OVERDUE, risk_level=RiskLevel.HIGH, subject="sso"))
        db.create_item(make_item("item-2", status=Status.BLOCKED, risk_level=RiskLevel.MEDIUM, subject="export"))

        view = build_home_view(db)
        text = "\n".join(
            block.get("text", {}).get("text", "")
            for block in view["blocks"]
            if "text" in block
        )
        context_text = "\n".join(
            element["text"]
            for block in view["blocks"]
            if block["type"] == "context"
            for element in block["elements"]
        )
        actions = [block for block in view["blocks"] if block["type"] == "actions"][0]

        assert view["type"] == "home"
        assert "🔴 Overdue: 1" in text
        assert "🚧 Blocked: 1" in text
        assert "high risk: 1" in text
        assert "<https://slack.example/item-1|sso" in text
        assert "high risk" in text
        assert "blocked" in text
        assert "*Trends:*" in text
        assert "Open by status" in text
        assert PRIVACY_LINE in context_text
        assert [element["action_id"] for element in actions["elements"]] == [
            SEED_DEMO_ACTION_ID,
            RESET_DEMO_ACTION_ID,
        ]
    finally:
        db.close()


def test_home_view_can_render_explicit_trends_headline_without_live_llm(tmp_path) -> None:
    db = SyncDB(tmp_path / "sync.db")
    try:
        trends = TrendResult(
            counts=TrendCounts(),
            owner_load=[],
            channel_trends=[],
            lines=["Backend channel: 2 open"],
            headline="Backend is the biggest risk area this week.",
        )
        view = build_home_view(db, trends=trends)
        text = "\n".join(
            block.get("text", {}).get("text", "")
            for block in view["blocks"]
            if "text" in block
        )

        assert "Backend is the biggest risk area this week." in text
        assert "Backend channel: 2 open" in text
    finally:
        db.close()
