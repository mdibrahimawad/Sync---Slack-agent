from datetime import UTC, datetime, timedelta

import core.escalation as escalation
from core.escalation import scan, start_scheduler
from core.router import clear_conversation_info_cache, clear_user_info_cache
from core.team_registry import TeamRegistry
from models.item import Category, Confidence, EscalationTier, Item, ItemKind, RiskLevel, Status
from models.team import Team
from store.db import SyncDB


class Logger:
    def __init__(self) -> None:
        self.records = []

    def info(self, *args) -> None:
        self.records.append(("info", args))

    def warning(self, *args) -> None:
        self.records.append(("warning", args))

    def error(self, *args) -> None:
        self.records.append(("error", args))

    def exception(self, *args) -> None:
        self.records.append(("exception", args))


class RecordingSlackClient:
    def __init__(
        self,
        *,
        tz: str = "UTC",
        fail_first_post: bool = False,
        is_private: bool = False,
        members: list[str] | None = None,
    ) -> None:
        self.tz = tz
        self.fail_first_post = fail_first_post
        self.is_private = is_private
        self.members = members or []
        self.users_info_calls = 0
        self.members_calls = 0
        self.dm_opens: list[dict] = []
        self.posts: list[dict] = []
        self.canvas_edits: list[dict] = []

    def users_info(self, user: str) -> dict:
        self.users_info_calls += 1
        return {"ok": True, "user": {"id": user, "tz": self.tz}}

    def conversations_open(self, users: str) -> dict:
        self.dm_opens.append({"users": users})
        return {"ok": True, "channel": {"id": f"D-{users}"}}

    def chat_postMessage(self, **kwargs) -> dict:
        if self.fail_first_post:
            self.fail_first_post = False
            raise RuntimeError("post failed")
        self.posts.append(kwargs)
        return {"ok": True, "channel": kwargs["channel"], "ts": "999.000"}

    def conversations_info(self, channel: str) -> dict:
        return {"ok": True, "channel": {"id": channel, "name": channel, "is_private": self.is_private}}

    def conversations_members(self, channel: str) -> dict:
        self.members_calls += 1
        return {"ok": True, "members": self.members}

    def canvases_edit(self, **kwargs) -> dict:
        self.canvas_edits.append(kwargs)
        return {"ok": True}


class FakeScheduler:
    instances: list["FakeScheduler"] = []

    def __init__(self, *, timezone: str) -> None:
        self.timezone = timezone
        self.jobs = []
        self.started = False
        FakeScheduler.instances.append(self)

    def add_job(self, *args, **kwargs) -> None:
        self.jobs.append((args, kwargs))

    def start(self) -> None:
        self.started = True


def make_item(
    *,
    item_id: str = "item-1",
    owner_user_id: str = "U1",
    source_channel_id: str = "C1",
    kind: ItemKind = ItemKind.COMMITMENT,
    category: Category = Category.FOLLOW_UP,
    risk_level: RiskLevel = RiskLevel.MEDIUM,
    status: Status = Status.DETECTED,
    due_date: str | None = "2026-06-20",
    needed_by: str | None = None,
    last_tier: EscalationTier | None = None,
    last_pinged_at: str | None = None,
) -> Item:
    return Item(
        id=item_id,
        kind=kind,
        category=category,
        source_channel_id=source_channel_id,
        source_message_ts="123.456",
        thread_ts="123.456",
        source_permalink=f"https://slack.example/{item_id}",
        author_user_id=owner_user_id,
        owner_user_id=owner_user_id,
        text_excerpt="I will send the customer update.",
        subject_tags=["customer-update"],
        due_date=due_date,
        needed_by=needed_by,
        risk_level=risk_level,
        risk_types=[],
        confidence=Confidence.EXPLICIT,
        status=status,
        last_tier=last_tier,
        last_pinged_at=last_pinged_at,
        created_at="2000-01-01T00:00:00+00:00",
        updated_at="2000-01-01T00:00:00+00:00",
    )


def make_db(tmp_path) -> tuple[SyncDB, TeamRegistry]:
    db = SyncDB(tmp_path / "sync.db")
    db.upsert_team(
        Team(
            id="team-core",
            name="Core",
            channel_ids=["C1"],
            lead_user_id="ULEAD",
            manager_user_id="UMGR",
            aliases=["core"],
        )
    )
    return db, TeamRegistry(db)


def run_scan(
    *,
    db: SyncDB,
    registry: TeamRegistry,
    client: RecordingSlackClient,
    now: datetime,
    first_scan: bool = False,
    booted_at: datetime | None = None,
    logger: Logger | None = None,
) -> Logger:
    active_logger = logger or Logger()
    scan(
        client=client,
        db=db,
        registry=registry,
        default_timezone="UTC",
        logger=active_logger,
        now=now,
        first_scan=first_scan,
        booted_at=booted_at or now,
    )
    return active_logger


def test_first_scan_marks_already_overdue_without_retroactive_ping(tmp_path) -> None:
    clear_user_info_cache()
    db, registry = make_db(tmp_path)
    try:
        item = make_item(due_date="2026-06-18")
        db.create_item(item)
        client = RecordingSlackClient()

        run_scan(
            db=db,
            registry=registry,
            client=client,
            now=datetime(2026, 6, 20, 12, tzinfo=UTC),
            first_scan=True,
            booted_at=datetime(2026, 6, 20, 11, tzinfo=UTC),
        )

        loaded = db.get_item(item.id)
        assert loaded is not None
        assert loaded.status == Status.OVERDUE
        assert loaded.last_tier is None
        assert client.posts == []
    finally:
        db.close()


def test_first_scan_pings_item_that_crossed_deadline_after_boot(tmp_path) -> None:
    clear_user_info_cache()
    db, registry = make_db(tmp_path)
    try:
        item = make_item(due_date="2026-06-20")
        db.create_item(item)
        client = RecordingSlackClient()

        run_scan(
            db=db,
            registry=registry,
            client=client,
            now=datetime(2026, 6, 21, 1, tzinfo=UTC),
            first_scan=True,
            booted_at=datetime(2026, 6, 20, 12, tzinfo=UTC),
        )

        loaded = db.get_item(item.id)
        assert loaded is not None
        assert loaded.status == Status.OVERDUE
        assert loaded.last_tier == EscalationTier.ACTIVE
        assert len(client.posts) == 2
        assert {post["channel"] for post in client.posts} == {"C1", "D-U1"}
    finally:
        db.close()


def test_reminder_fires_once(tmp_path) -> None:
    clear_user_info_cache()
    db, registry = make_db(tmp_path)
    try:
        item = make_item(due_date="2026-06-20")
        db.create_item(item)
        client = RecordingSlackClient()
        now = datetime(2026, 6, 20, 9, tzinfo=UTC)

        run_scan(db=db, registry=registry, client=client, now=now)
        run_scan(db=db, registry=registry, client=client, now=now + timedelta(hours=1))

        loaded = db.get_item(item.id)
        assert loaded is not None
        assert loaded.last_tier == EscalationTier.REMINDER
        assert len(client.posts) == 1
        assert client.posts[0]["channel"] == "D-U1"
    finally:
        db.close()


def test_active_escalation_respects_24_hour_cooldown(tmp_path) -> None:
    clear_user_info_cache()
    db, registry = make_db(tmp_path)
    try:
        item = make_item(
            status=Status.OVERDUE,
            due_date="2026-06-19",
            last_tier=EscalationTier.ACTIVE,
            last_pinged_at="2026-06-20T10:00:00+00:00",
        )
        db.create_item(item)
        client = RecordingSlackClient()

        run_scan(
            db=db,
            registry=registry,
            client=client,
            now=datetime(2026, 6, 21, 9, 59, tzinfo=UTC),
        )
        assert client.posts == []

        run_scan(
            db=db,
            registry=registry,
            client=client,
            now=datetime(2026, 6, 21, 10, 1, tzinfo=UTC),
        )
        assert len(client.posts) == 2
    finally:
        db.close()


def test_urgent_escalation_respects_24_hour_cooldown(tmp_path) -> None:
    clear_user_info_cache()
    db, registry = make_db(tmp_path)
    try:
        item = make_item(
            category=Category.CUSTOMER_COMMITMENT,
            risk_level=RiskLevel.HIGH,
            status=Status.OVERDUE,
            due_date="2026-06-19",
            last_tier=EscalationTier.URGENT,
            last_pinged_at="2026-06-20T10:00:00+00:00",
        )
        db.create_item(item)
        client = RecordingSlackClient()

        run_scan(
            db=db,
            registry=registry,
            client=client,
            now=datetime(2026, 6, 21, 9, 59, tzinfo=UTC),
        )
        assert client.posts == []

        run_scan(
            db=db,
            registry=registry,
            client=client,
            now=datetime(2026, 6, 21, 10, 1, tzinfo=UTC),
        )
        assert len(client.posts) == 2
        assert any("<@UMGR>" in post["blocks"][1]["text"]["text"] for post in client.posts)
    finally:
        db.close()


def test_mute_skips_escalation_action_but_still_marks_overdue(tmp_path) -> None:
    clear_user_info_cache()
    db, registry = make_db(tmp_path)
    try:
        item = make_item(due_date="2026-06-19")
        db.create_item(item)
        db.set_mute(f"item:{item.id}", "2099-01-01T00:00:00+00:00")
        client = RecordingSlackClient()

        run_scan(
            db=db,
            registry=registry,
            client=client,
            now=datetime(2026, 6, 21, 10, tzinfo=UTC),
        )

        loaded = db.get_item(item.id)
        assert loaded is not None
        assert loaded.status == Status.OVERDUE
        assert loaded.last_tier is None
        assert client.posts == []
    finally:
        db.close()


def test_channel_and_topic_mutes_skip_escalation(tmp_path) -> None:
    for index, mute_key in enumerate(("channel:C1", "topic:customer-update")):
        case_dir = tmp_path / f"case-{index}"
        case_dir.mkdir()
        clear_user_info_cache()
        db, registry = make_db(case_dir)
        try:
            item = make_item(due_date="2026-06-19")
            db.create_item(item)
            db.set_mute(mute_key, "2099-01-01T00:00:00+00:00")
            client = RecordingSlackClient()

            run_scan(
                db=db,
                registry=registry,
                client=client,
                now=datetime(2026, 6, 21, 10, tzinfo=UTC),
            )

            loaded = db.get_item(item.id)
            assert loaded is not None
            assert loaded.status == Status.OVERDUE
            assert loaded.last_tier is None
            assert client.posts == []
        finally:
            db.close()


def test_expired_mute_does_not_skip_escalation(tmp_path) -> None:
    clear_user_info_cache()
    db, registry = make_db(tmp_path)
    try:
        item = make_item(due_date="2026-06-19")
        db.create_item(item)
        db.set_mute("topic:customer-update", "2000-01-01T00:00:00+00:00")
        client = RecordingSlackClient()

        run_scan(
            db=db,
            registry=registry,
            client=client,
            now=datetime(2026, 6, 21, 10, tzinfo=UTC),
        )

        loaded = db.get_item(item.id)
        assert loaded is not None
        assert loaded.last_tier == EscalationTier.ACTIVE
        assert len(client.posts) == 2
    finally:
        db.close()


def test_escalation_dm_uses_minimal_content_for_private_non_member(tmp_path) -> None:
    clear_conversation_info_cache()
    clear_user_info_cache()
    db, registry = make_db(tmp_path)
    try:
        item = make_item(
            due_date="2026-06-20",
            owner_user_id="U1",
        )
        db.create_item(item)
        client = RecordingSlackClient(is_private=True, members=["U2"])

        run_scan(
            db=db,
            registry=registry,
            client=client,
            now=datetime(2026, 6, 20, 9, tzinfo=UTC),
        )

        assert client.members_calls == 1
        assert len(client.posts) == 1
        card_text = client.posts[0]["blocks"][1]["text"]["text"]
        assert "I will send the customer update." not in card_text
        assert "*Due/needed by:* Jun 20, 2026" in card_text
    finally:
        db.close()
        clear_conversation_info_cache()


def test_scan_continues_after_one_item_failure(monkeypatch, tmp_path) -> None:
    clear_user_info_cache()
    db, registry = make_db(tmp_path)
    try:
        db.create_item(make_item(item_id="item-1", due_date="2026-06-19", owner_user_id="U1"))
        db.create_item(make_item(item_id="item-2", due_date="2026-06-19", owner_user_id="U2"))
        original_fire_tier = escalation._fire_tier
        calls = {"count": 0}

        def flaky_fire_tier(*args, **kwargs) -> None:
            if calls["count"] == 0:
                calls["count"] += 1
                raise RuntimeError("item failed")
            calls["count"] += 1
            original_fire_tier(*args, **kwargs)

        monkeypatch.setattr(escalation, "_fire_tier", flaky_fire_tier)
        client = RecordingSlackClient()
        logger = Logger()

        run_scan(
            db=db,
            registry=registry,
            client=client,
            logger=logger,
            now=datetime(2026, 6, 21, 10, tzinfo=UTC),
        )

        assert any(record[0] == "exception" for record in logger.records)
        assert client.posts
        loaded_items = [db.get_item("item-1"), db.get_item("item-2")]
        assert any(item is not None and item.last_tier == EscalationTier.ACTIVE for item in loaded_items)
    finally:
        db.close()


def test_owner_timezone_uses_cached_users_info_per_scan(tmp_path) -> None:
    clear_user_info_cache()
    db, registry = make_db(tmp_path)
    try:
        db.create_item(make_item(item_id="item-1", due_date="2026-06-20", owner_user_id="U1"))
        db.create_item(make_item(item_id="item-2", due_date="2026-06-20", owner_user_id="U1"))
        client = RecordingSlackClient(tz="Asia/Dubai")

        run_scan(
            db=db,
            registry=registry,
            client=client,
            now=datetime(2026, 6, 20, 9, tzinfo=UTC),
        )

        assert client.users_info_calls == 1
    finally:
        db.close()


def test_start_scheduler_uses_configurable_interval(monkeypatch, tmp_path) -> None:
    FakeScheduler.instances.clear()
    monkeypatch.setattr(escalation, "BackgroundScheduler", FakeScheduler)
    db, registry = make_db(tmp_path)
    try:
        now = datetime(2026, 6, 20, 10, tzinfo=UTC)
        scheduler = start_scheduler(
            client=RecordingSlackClient(),
            db=db,
            registry=registry,
            default_timezone="UTC",
            logger=Logger(),
            interval_minutes=1,
            now_fn=lambda: now,
        )

        assert scheduler.started is True
        assert scheduler.jobs[0][1]["minutes"] == 1
        assert scheduler.jobs[0][1]["next_run_time"] == now
    finally:
        db.close()
