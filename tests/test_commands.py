from config import Settings
from listeners import commands
from listeners.commands import (
    HELP_TEXT,
    LINK_DENIED_TEXT,
    LINK_USAGE_TEXT,
    MUTE_USAGE_TEXT,
    SNOOZE_USAGE_TEXT,
    UNKNOWN_ITEM_TEXT,
    handle_scan_command,
    handle_sync_query,
)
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
from models.team import Team
from core.team_registry import TeamRegistry
from store.db import SyncDB


def make_item(
    item_id: str,
    *,
    owner_user_id: str,
    status: Status,
    risk_level: RiskLevel,
    subject: str,
    assigned_to: str | None = None,
    verification: Verification | None = None,
) -> Item:
    return Item(
        id=item_id,
        kind=ItemKind.COMMITMENT,
        category=Category.PRODUCT_PROMISE,
        source_channel_id="C1",
        source_message_ts="123.456",
        source_permalink=f"https://slack.example/{item_id}",
        author_user_id=owner_user_id,
        owner_user_id=owner_user_id,
        assigned_to=assigned_to,
        text_excerpt=f"{subject} customer update",
        claim=f"{subject} claim",
        subject_tags=[subject],
        due_date="2026-06-30",
        risk_level=risk_level,
        risk_types=[],
        confidence=Confidence.EXPLICIT,
        status=status,
        verification=verification,
        created_at="2026-06-20T00:00:00+00:00",
        updated_at="2026-06-20T00:00:00+00:00",
    )


def setup_db(tmp_path) -> tuple[SyncDB, TeamRegistry]:
    db = SyncDB(tmp_path / "sync.db")
    db.upsert_team(
        Team(
            id="team-core",
            name="Core",
            channel_ids=["C1"],
            lead_user_id="ULEAD",
            manager_user_id="UMGR",
        )
    )
    db.create_item(
        make_item(
            "item-sso",
            owner_user_id="U1",
            status=Status.OVERDUE,
            risk_level=RiskLevel.HIGH,
            subject="sso",
        )
    )
    db.create_item(
        make_item(
            "item-export",
            owner_user_id="U2",
            assigned_to="U1",
            status=Status.BLOCKED,
            risk_level=RiskLevel.MEDIUM,
            subject="export",
            verification=Verification(
                verdict=VerificationVerdict.UNSUPPORTED,
                summary="No evidence.",
                suggested_response=None,
                checked_source="mock",
            ),
        )
    )
    return db, TeamRegistry(db)


def query(command: str, rest: str, actor_id: str, db: SyncDB, registry: TeamRegistry) -> str:
    return handle_sync_query(
        command=command,
        rest=rest,
        actor_id=actor_id,
        db=db,
        registry=registry,
        channel_id="C1",
    )


def make_settings() -> Settings:
    return Settings(
        llm_base_url="http://localhost:1234/v1",
        llm_api_key="test",
        llm_model="local",
        slack_bot_token="xoxb-test",
        slack_app_token="xapp-test",
        slack_signing_secret="secret",
        slack_user_token="xoxp-test",
        ledger_channel="CLEDGER",
    )


class RecordingClient:
    def __init__(self) -> None:
        self.history_calls = []

    def auth_test(self) -> dict:
        return {"ok": True, "user_id": "UBOT"}

    def conversations_history(self, **kwargs) -> dict:
        self.history_calls.append(kwargs)
        return {"ok": True, "messages": []}


class RecordingLogger:
    def info(self, *_args) -> None:
        pass

    def warning(self, *_args) -> None:
        pass

    def error(self, *_args) -> None:
        pass


class RecordingRespond:
    def __init__(self) -> None:
        self.calls = []

    def __call__(self, **kwargs) -> None:
        self.calls.append(kwargs)


def test_status_with_and_without_topic(tmp_path) -> None:
    db, registry = setup_db(tmp_path)
    try:
        summary = query("status", "", "U1", db, registry)
        topic = query("status", "sso", "U1", db, registry)

        assert "*Here’s the current Sync status*" in summary
        assert "🔴 Overdue: 1" in summary
        assert "sso" in topic
        assert "item-sso" in topic
        assert "export" not in topic
    finally:
        db.close()


def test_overdue_risky_mine_and_digest(tmp_path) -> None:
    db, registry = setup_db(tmp_path)
    try:
        overdue = query("overdue", "", "U1", db, registry)
        risky = query("risky", "", "U1", db, registry)
        mine = query("mine", "", "U1", db, registry)
        digest = query("digest", "", "U1", db, registry)

        assert "item-sso" in overdue
        assert "item-export" not in overdue
        assert "item-sso" in risky
        assert "item-export" in risky
        assert "item-sso" in mine
        assert "item-export" in mine
        assert "*Here’s what Sync is tracking*" in digest
    finally:
        db.close()


def test_trends_command_returns_ephemeral_compatible_text_without_live_llm(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(commands, "generate_trend_headline", lambda _payload: "Core has open overdue work.")
    db, registry = setup_db(tmp_path)
    try:
        trends = query("trends", "", "U1", db, registry)

        assert "*Trends:*" in trends
        assert "Core has open overdue work." in trends
        assert "Open by status" in trends
    finally:
        db.close()


def test_priorities_command_returns_ephemeral_compatible_top_7(tmp_path) -> None:
    db, registry = setup_db(tmp_path)
    try:
        for index in range(8):
            db.create_item(
                make_item(
                    f"item-extra-{index}",
                    owner_user_id="U1",
                    status=Status.DETECTED,
                    risk_level=RiskLevel.LOW,
                    subject=f"extra-{index}",
                )
            )

        priorities = query("priorities", "", "U1", db, registry)

        assert priorities.startswith("*Priorities:*")
        assert "1. " in priorities
        assert "7. " in priorities
        assert "8. " not in priorities
        assert "item-sso" in priorities
        assert "high risk" in priorities
    finally:
        db.close()


def test_unknown_command_returns_help(tmp_path) -> None:
    db, registry = setup_db(tmp_path)
    try:
        assert query("wat", "", "U1", db, registry) == HELP_TEXT
    finally:
        db.close()


def test_link_success_links_both_items_for_owner_or_manager(tmp_path) -> None:
    db, registry = setup_db(tmp_path)
    try:
        response = query("link", "item-sso item-export", "UMGR", db, registry)

        item_sso = db.get_item("item-sso")
        item_export = db.get_item("item-export")
        assert response == "Linked `item-sso` and `item-export`. They’ll now show up together."
        assert item_sso is not None
        assert item_export is not None
        assert item_sso.linked_item_ids == ["item-export"]
        assert item_export.linked_item_ids == ["item-sso"]
    finally:
        db.close()


def test_link_denies_without_permission_and_bad_ids_return_usage(tmp_path) -> None:
    db, registry = setup_db(tmp_path)
    try:
        denied = query("link", "item-sso item-export", "UOTHER", db, registry)
        usage = query("link", "item-sso missing", "U1", db, registry)

        assert denied == LINK_DENIED_TEXT
        assert usage == LINK_USAGE_TEXT
        item_sso = db.get_item("item-sso")
        assert item_sso is not None
        assert item_sso.linked_item_ids == []
    finally:
        db.close()


def test_snooze_success_unknown_item_and_bad_duration(tmp_path) -> None:
    db, registry = setup_db(tmp_path)
    try:
        success = query("snooze", "item-sso 30m", "U1", db, registry)
        unknown = query("snooze", "missing 30m", "U1", db, registry)
        bad = query("snooze", "item-sso nope", "U1", db, registry)

        assert success.startswith("Snoozed `item-sso` until ")
        assert db.get_mute("item:item-sso") is not None
        assert unknown == UNKNOWN_ITEM_TEXT
        assert bad == SNOOZE_USAGE_TEXT
    finally:
        db.close()


def test_mute_channel_mention_and_topic(tmp_path) -> None:
    db, registry = setup_db(tmp_path)
    try:
        current = query("mute", "channel 2h", "U1", db, registry)
        mentioned = query("mute", "<#COTHER|other> 30m", "U1", db, registry)
        topic = query("mute", "topic Feature_Export 3d", "U1", db, registry)
        bad = query("mute", "topic export nope", "U1", db, registry)

        assert current.startswith("Muted channel `C1` until ")
        assert mentioned.startswith("Muted channel `COTHER` until ")
        assert topic.startswith("Muted topic `feature-export` until ")
        assert db.get_mute("channel:C1") is not None
        assert db.get_mute("channel:COTHER") is not None
        assert db.get_mute("topic:feature-export") is not None
        assert bad == MUTE_USAGE_TEXT
    finally:
        db.close()


def test_scan_command_ack_response_and_queues_one_job(tmp_path) -> None:
    db, registry = setup_db(tmp_path)
    queued = []
    respond = RecordingRespond()
    try:
        handle_scan_command(
            body={"channel_id": "C1", "user_id": "U1"},
            client=RecordingClient(),
            respond=respond,
            logger=RecordingLogger(),
            db=db,
            registry=registry,
            settings=make_settings(),
            enqueue_fn=lambda job, _logger, *, description: queued.append((job, description)),
        )

        assert respond.calls == [
            {
                "text": "I’ll check the latest 25 messages in this channel now.",
                "response_type": "ephemeral",
            }
        ]
        assert len(queued) == 1
        assert queued[0][1] == "scan channel=C1"
    finally:
        db.close()


def test_scan_command_rejects_unmonitored_channel(tmp_path) -> None:
    db, registry = setup_db(tmp_path)
    respond = RecordingRespond()
    try:
        handle_scan_command(
            body={"channel_id": "CUNKNOWN", "user_id": "U1"},
            client=RecordingClient(),
            respond=respond,
            logger=RecordingLogger(),
            db=db,
            registry=registry,
            settings=make_settings(),
            enqueue_fn=lambda *_args, **_kwargs: None,
        )

        assert respond.calls == [
            {
                "text": "Sync isn’t watching this channel yet.",
                "response_type": "ephemeral",
            }
        ]
    finally:
        db.close()
