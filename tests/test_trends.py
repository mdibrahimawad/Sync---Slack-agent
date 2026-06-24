from __future__ import annotations

from datetime import UTC, datetime

from core.trends import build_trends, render_trends
from models.contradiction import Contradiction
from models.item import Category, Confidence, Item, ItemKind, RiskLevel, Status
from models.team import Team
from store.db import SyncDB


NOW = datetime(2026, 6, 24, 12, tzinfo=UTC)


def make_item(
    item_id: str,
    *,
    channel_id: str,
    owner_user_id: str,
    status: Status,
    risk_level: RiskLevel,
    due_date: str | None,
    subject: str,
) -> Item:
    return Item(
        id=item_id,
        kind=ItemKind.COMMITMENT,
        category=Category.FOLLOW_UP,
        source_channel_id=channel_id,
        source_message_ts=f"{item_id}.123",
        source_permalink=f"https://slack.example/{item_id}",
        author_user_id=owner_user_id,
        owner_user_id=owner_user_id,
        text_excerpt=f"{subject} update",
        subject_tags=[subject],
        due_date=due_date,
        risk_level=risk_level,
        risk_types=[],
        confidence=Confidence.EXPLICIT,
        status=status,
        created_at="2026-06-20T00:00:00+00:00",
        updated_at="2026-06-20T00:00:00+00:00",
    )


def setup_db(tmp_path) -> SyncDB:
    db = SyncDB(tmp_path / "sync.db")
    db.upsert_team(
        Team(
            id="backend",
            name="Backend",
            channel_ids=["CBACKEND"],
            lead_user_id="U1",
            manager_user_id="UMGR",
        )
    )
    db.upsert_team(
        Team(
            id="marketing",
            name="Marketing",
            channel_ids=["CMKT"],
            lead_user_id="U1",
            manager_user_id="UMGR",
        )
    )
    return db


def seed_trend_data(db: SyncDB) -> None:
    db.create_item(
        make_item(
            "backend-week-overdue",
            channel_id="CBACKEND",
            owner_user_id="U1",
            status=Status.DETECTED,
            risk_level=RiskLevel.HIGH,
            due_date="2026-06-23",
            subject="sso",
        )
    )
    db.create_item(
        make_item(
            "backend-month-overdue",
            channel_id="CBACKEND",
            owner_user_id="U1",
            status=Status.BLOCKED,
            risk_level=RiskLevel.MEDIUM,
            due_date="2026-06-10",
            subject="export",
        )
    )
    db.create_item(
        make_item(
            "marketing-open",
            channel_id="CMKT",
            owner_user_id="U1",
            status=Status.IN_PROGRESS,
            risk_level=RiskLevel.LOW,
            due_date="2026-06-30",
            subject="campaign",
        )
    )
    db.create_item(
        make_item(
            "completed-overdue",
            channel_id="CBACKEND",
            owner_user_id="U2",
            status=Status.COMPLETED,
            risk_level=RiskLevel.HIGH,
            due_date="2026-06-23",
            subject="done",
        )
    )
    db.create_contradiction(
        Contradiction(
            id="conflict-1",
            item_a_id="backend-week-overdue",
            item_b_id="marketing-open",
            subject="launch-date",
            summary="Launch dates conflict.",
            created_at="2026-06-23T10:00:00+00:00",
        )
    )
    db.create_contradiction(
        Contradiction(
            id="old-conflict",
            item_a_id="backend-month-overdue",
            item_b_id="completed-overdue",
            subject="old",
            summary="Old conflict.",
            created_at="2026-04-01T10:00:00+00:00",
        )
    )
    db.append_audit(
        action="contradiction_recorded",
        item_id="backend-week-overdue",
        channel_id="CBACKEND",
        detail="Launch dates conflict.",
        ts="2026-06-23T10:00:01+00:00",
    )
    db.append_audit(
        action="completed",
        item_id="completed-overdue",
        channel_id="CBACKEND",
        detail="completed by reaction",
        ts="2026-06-23T11:00:00+00:00",
    )
    db.append_audit(
        action="completed",
        item_id="completed-overdue",
        channel_id="CBACKEND",
        detail="duplicate completion",
        ts="2026-06-23T11:01:00+00:00",
    )


def test_build_trends_computes_counts_and_channel_scoped_rollups(tmp_path) -> None:
    db = setup_db(tmp_path)
    try:
        seed_trend_data(db)

        result = build_trends(db, NOW, headline_fn=lambda _payload: "Backend has the biggest overdue load.")

        assert result.counts.open_by_status[Status.DETECTED] == 1
        assert result.counts.open_by_status[Status.BLOCKED] == 1
        assert result.counts.open_by_status[Status.IN_PROGRESS] == 1
        assert result.counts.open_by_risk[RiskLevel.HIGH] == 1
        assert result.counts.open_by_risk[RiskLevel.MEDIUM] == 1
        assert result.counts.open_by_risk[RiskLevel.LOW] == 1
        assert result.counts.overdue_this_week == 1
        assert result.counts.overdue_this_month == 2
        assert result.counts.new_contradictions == 1
        assert result.counts.completed_in_window == 1
        assert result.owner_load[0].user_id == "U1"
        assert result.owner_load[0].open_count == 3

        backend = next(trend for trend in result.channel_trends if trend.channel_id == "CBACKEND")
        marketing = next(trend for trend in result.channel_trends if trend.channel_id == "CMKT")
        assert backend.open_count == 2
        assert backend.overdue_count == 2
        assert backend.contradiction_count == 2
        assert marketing.open_count == 1
        assert marketing.overdue_count == 0
        assert marketing.contradiction_count == 1
        assert result.headline == "Backend has the biggest overdue load."

        rendered = render_trends(result)
        assert "*Trends:*" in rendered
        assert "Backend has the biggest overdue load." in rendered
        assert "Open overdue: 1 this week · 2 this month" in rendered
    finally:
        db.close()


def test_headline_none_or_failure_falls_back_to_numbers_only(tmp_path) -> None:
    db = setup_db(tmp_path)
    try:
        seed_trend_data(db)

        no_headline = build_trends(db, NOW, headline_fn=lambda _payload: None)

        def failing_headline(_payload):
            raise RuntimeError("llm down")

        failed = build_trends(db, NOW, headline_fn=failing_headline)

        assert no_headline.headline is None
        assert failed.headline is None
        assert "Open overdue" in render_trends(no_headline)
    finally:
        db.close()


def test_empty_data_renders_no_trends_yet(tmp_path) -> None:
    db = SyncDB(tmp_path / "sync.db")
    try:
        result = build_trends(db, NOW)

        assert result.lines == []
        assert render_trends(result) == "*Trends:*\nNo trends yet"
    finally:
        db.close()
