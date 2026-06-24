from __future__ import annotations

from datetime import UTC, datetime

from config import Settings
from core.digest_schedule import register_digest_job, run_scheduled_team_digests
from core.team_registry import TeamRegistry
from models.contradiction import Contradiction
from models.item import Category, Confidence, Item, ItemKind, RiskLevel, Status
from models.team import Team
from store.db import SyncDB


def make_settings(**updates) -> Settings:
    values = {
        "llm_base_url": "http://localhost:1234/v1",
        "llm_api_key": "test",
        "llm_model": "local",
        "slack_bot_token": "xoxb-test",
        "slack_app_token": "xapp-test",
        "slack_signing_secret": "secret",
        "slack_user_token": "xoxp-test",
        "ledger_channel": "CLEDGER",
        "default_timezone": "UTC",
    }
    values.update(updates)
    return Settings(**values)


def make_item(item_id: str, channel_id: str, subject: str, *, owner: str = "UDEMO") -> Item:
    return Item(
        id=item_id,
        kind=ItemKind.COMMITMENT,
        category=Category.FOLLOW_UP,
        source_channel_id=channel_id,
        source_message_ts=f"{item_id}.123",
        source_permalink=f"https://slack.example/{item_id}",
        author_user_id=owner,
        owner_user_id=owner,
        text_excerpt=f"{subject} update",
        subject_tags=[subject],
        due_date="2026-06-30",
        risk_level=RiskLevel.HIGH if subject == "sso" else RiskLevel.MEDIUM,
        risk_types=[],
        confidence=Confidence.EXPLICIT,
        status=Status.OVERDUE if subject == "sso" else Status.BLOCKED,
        created_at="2026-06-20T00:00:00+00:00",
        updated_at="2026-06-20T00:00:00+00:00",
    )


class FakeScheduler:
    def __init__(self) -> None:
        self.jobs = []

    def add_job(self, *args, **kwargs) -> None:
        self.jobs.append((args, kwargs))


class RecordingClient:
    def __init__(self, *, fail_channels: set[str] | None = None) -> None:
        self.fail_channels = fail_channels or set()
        self.posts = []

    def chat_postMessage(self, **kwargs) -> dict:
        if kwargs["channel"] in self.fail_channels:
            return {"ok": False, "error": "not_in_channel"}
        self.posts.append(kwargs)
        return {"ok": True, "channel": kwargs["channel"], "ts": f"{len(self.posts)}.000"}


class Logger:
    def __init__(self) -> None:
        self.records = []

    def info(self, message: str, *args) -> None:
        self.records.append(("info", message, args))

    def warning(self, message: str, *args) -> None:
        self.records.append(("warning", message, args))

    def error(self, message: str, *args) -> None:
        self.records.append(("error", message, args))

    def exception(self, message: str, *args) -> None:
        self.records.append(("exception", message, args))


def setup_db(tmp_path) -> tuple[SyncDB, TeamRegistry]:
    db = SyncDB(tmp_path / "sync.db")
    db.upsert_team(
        Team(
            id="sales",
            name="Sales",
            channel_ids=["CSALES"],
            lead_user_id="UDEMO",
            manager_user_id="UDEMO",
        )
    )
    db.upsert_team(
        Team(
            id="backend",
            name="Backend",
            channel_ids=["CBACKEND"],
            lead_user_id="UDEMO",
            manager_user_id="UDEMO",
        )
    )
    return db, TeamRegistry(db)


def test_per_team_digest_uses_only_source_channel_items_and_posts_to_team_channel(tmp_path) -> None:
    db, registry = setup_db(tmp_path)
    client = RecordingClient()
    try:
        db.create_item(make_item("item-sso", "CSALES", "sso"))
        db.create_item(make_item("item-export", "CBACKEND", "export"))
        db.create_contradiction(
            Contradiction(
                id="conflict-1",
                item_a_id="item-sso",
                item_b_id="item-export",
                subject="launch-date",
                summary="Conflict",
                created_at="2026-06-20T00:00:00+00:00",
            )
        )

        run_scheduled_team_digests(
            client=client,
            db=db,
            registry=registry,
            settings=make_settings(digest_cadence="daily"),
            logger=Logger(),
            now=datetime(2026, 6, 23, 9, tzinfo=UTC),
        )

        assert [post["channel"] for post in client.posts] == ["CSALES", "CBACKEND"]
        sales_digest = client.posts[0]["text"]
        backend_digest = client.posts[1]["text"]
        assert "*Team digest: Sales*" in sales_digest
        assert "sso" in sales_digest
        assert "export" not in sales_digest
        assert "*Possible conflicts:* 1" in sales_digest
        assert "export" in backend_digest
        assert "sso" not in backend_digest
    finally:
        db.close()


def test_register_digest_job_off_and_malformed_configs_do_not_add_jobs(tmp_path) -> None:
    db, registry = setup_db(tmp_path)
    try:
        for settings in (
            make_settings(digest_cadence="off"),
            make_settings(digest_cadence="hourly"),
            make_settings(digest_cadence="daily", digest_time="99:00"),
            make_settings(digest_cadence="weekly", digest_day="funday"),
            make_settings(digest_cadence="daily", default_timezone="Not/AZone"),
        ):
            scheduler = FakeScheduler()
            assert register_digest_job(
                scheduler,
                RecordingClient(),
                db,
                registry,
                settings,
                Logger(),
            ) is False
            assert scheduler.jobs == []
    finally:
        db.close()


def test_daily_and_weekly_register_one_cron_job_on_existing_scheduler(tmp_path) -> None:
    db, registry = setup_db(tmp_path)
    try:
        daily = FakeScheduler()
        assert register_digest_job(
            daily,
            RecordingClient(),
            db,
            registry,
            make_settings(digest_cadence="daily", digest_time="08:30"),
            Logger(),
        ) is True
        assert len(daily.jobs) == 1
        assert daily.jobs[0][1]["id"] == "sync_scheduled_digest"
        assert daily.jobs[0][1]["hour"] == 8
        assert daily.jobs[0][1]["minute"] == 30
        assert "day_of_week" not in daily.jobs[0][1]

        weekly = FakeScheduler()
        assert register_digest_job(
            weekly,
            RecordingClient(),
            db,
            registry,
            make_settings(digest_cadence="weekly", digest_time="10:15", digest_day="mon"),
            Logger(),
        ) is True
        assert len(weekly.jobs) == 1
        assert weekly.jobs[0][1]["day_of_week"] == "mon"
    finally:
        db.close()


def test_empty_muted_and_failing_teams_skip_without_blocking_other_teams(tmp_path) -> None:
    db, registry = setup_db(tmp_path)
    client = RecordingClient(fail_channels={"CSALES"})
    logger = Logger()
    try:
        db.upsert_team(
            Team(
                id="empty",
                name="Empty",
                channel_ids=["CEMPTY"],
                lead_user_id="UEMPTY",
                manager_user_id="UEMPTY",
            )
        )
        db.upsert_team(
            Team(
                id="muted",
                name="Muted",
                channel_ids=["CMUTED"],
                lead_user_id="UMUTED",
                manager_user_id="UMUTED",
            )
        )
        db.create_item(make_item("item-sales", "CSALES", "sso"))
        db.create_item(make_item("item-backend", "CBACKEND", "export"))
        db.create_item(make_item("item-muted", "CMUTED", "muted-topic"))
        db.set_mute("channel:CMUTED", "2026-06-24T00:00:00+00:00")

        run_scheduled_team_digests(
            client=client,
            db=db,
            registry=registry,
            settings=make_settings(digest_cadence="daily"),
            logger=logger,
            now=datetime(2026, 6, 23, 9, tzinfo=UTC),
        )

        assert [post["channel"] for post in client.posts] == ["CBACKEND"]
        assert any(record[0] == "warning" for record in logger.records)
    finally:
        db.close()


def test_period_key_prevents_duplicate_posts_across_restart(tmp_path) -> None:
    db, registry = setup_db(tmp_path)
    client = RecordingClient()
    try:
        db.create_item(make_item("item-sso", "CSALES", "sso"))
        settings = make_settings(digest_cadence="daily")
        now = datetime(2026, 6, 23, 9, tzinfo=UTC)

        run_scheduled_team_digests(
            client=client,
            db=db,
            registry=registry,
            settings=settings,
            logger=Logger(),
            now=now,
        )
        run_scheduled_team_digests(
            client=client,
            db=db,
            registry=registry,
            settings=settings,
            logger=Logger(),
            now=now,
        )

        assert [post["channel"] for post in client.posts] == ["CSALES"]
        assert db.get_canvas_meta("scheduled_digest:daily:sales:2026-06-23") is not None
    finally:
        db.close()
