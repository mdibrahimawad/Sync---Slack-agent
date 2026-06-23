from __future__ import annotations

from core.dependency import process_dependency
from core.router import clear_conversation_info_cache, post_dependency_routes
from core.team_registry import TeamRegistry
from models.item import Category, Confidence, Item, ItemKind, RiskLevel, RiskType, Status
from models.team import Team
from store.db import SyncDB


def make_team(
    *,
    team_id: str,
    name: str,
    channel_ids: list[str],
    aliases: list[str] | None = None,
    user_group_id: str | None = None,
) -> Team:
    return Team(
        id=team_id,
        name=name,
        channel_ids=channel_ids,
        lead_user_id=f"U{team_id}LEAD",
        manager_user_id=f"U{team_id}MGR",
        user_group_id=user_group_id,
        aliases=aliases or [],
    )


def make_dependency(*, needs_team: str = "Backend") -> Item:
    return Item(
        id="dep-1",
        kind=ItemKind.DEPENDENCY,
        category=Category.DEPENDENCY,
        source_channel_id="C1",
        source_message_ts="123.456",
        thread_ts="123.456",
        source_permalink="https://slack.example/dep-1",
        author_user_id="UREQUESTER",
        owner_user_id="UREQUESTER",
        text_excerpt="We need export from backend before the 20th.",
        subject_tags=["feature:export"],
        due_date_raw="the 20th",
        needs_team=needs_team,
        needs_what="export feature",
        needed_by="2026-06-20",
        risk_level=RiskLevel.HIGH,
        risk_types=[RiskType.CROSS_TEAM_RISK],
        confidence=Confidence.EXPLICIT,
        created_at="2000-01-01T00:00:00+00:00",
        updated_at="2000-01-01T00:00:00+00:00",
    )


class RecordingLogger:
    def __init__(self) -> None:
        self.records = []

    def warning(self, message: str, *args) -> None:
        self.records.append(("warning", message, args))

    def error(self, message: str, *args) -> None:
        self.records.append(("error", message, args))


class RecordingClient:
    def __init__(
        self,
        *,
        source_private: bool = False,
        source_members: list[str] | None = None,
        fail_team_channel: bool = False,
    ) -> None:
        self.source_private = source_private
        self.source_members = source_members or []
        self.fail_team_channel = fail_team_channel
        self.message_posts = []
        self.dm_opens = []
        self.info_calls = 0
        self.members_calls = 0

    def conversations_info(self, channel: str) -> dict:
        self.info_calls += 1
        if channel == "C1":
            return {"ok": True, "channel": {"id": channel, "name": "source", "is_private": self.source_private}}
        return {"ok": True, "channel": {"id": channel, "name": "backend", "is_private": False}}

    def conversations_members(self, channel: str) -> dict:
        self.members_calls += 1
        return {"ok": True, "members": self.source_members}

    def conversations_open(self, users: str) -> dict:
        self.dm_opens.append(users)
        return {"ok": True, "channel": {"id": f"D{users}"}}

    def chat_postMessage(self, **kwargs) -> dict:
        if kwargs["channel"] == "CBACKEND" and self.fail_team_channel:
            return {"ok": False, "error": "not_in_channel"}
        self.message_posts.append(kwargs)
        return {"ok": True, "ts": f"{len(self.message_posts)}.000"}


def setup_db(tmp_path) -> tuple[SyncDB, TeamRegistry]:
    db = SyncDB(tmp_path / "sync.db")
    db.upsert_team(
        make_team(
            team_id="backend",
            name="Backend",
            channel_ids=["CBACKEND"],
            aliases=["api team"],
            user_group_id="SBACKEND",
        )
    )
    return db, TeamRegistry(db)


def test_dependency_handoff_creation_exact_alias_and_fuzzy(tmp_path) -> None:
    for index, requested_name in enumerate(("Backend", "api team", "backend group")):
        case_dir = tmp_path / f"case-{index}"
        case_dir.mkdir()
        db, registry = setup_db(case_dir)
        try:
            item = make_dependency(needs_team=requested_name)
            db.create_item(item)

            result = process_dependency(item, db=db, registry=registry)

            assert result is not None
            assert result.team is not None
            assert result.team.name == "Backend"
            assert result.handoff_item is not None
            assert result.handoff_item.owner_user_id == "UbackendLEAD"
            assert result.handoff_item.status == Status.WAITING_ON_EXTERNAL_TEAM
            assert result.handoff_item.linked_item_ids == [item.id]
            assert db.get_item(result.handoff_item.id) is not None
            assert db.get_item(item.id).linked_item_ids == [result.handoff_item.id]
        finally:
            db.close()


def test_dependency_unresolved_for_zero_or_ambiguous_matches(tmp_path) -> None:
    db = SyncDB(tmp_path / "sync.db")
    try:
        db.upsert_team(make_team(team_id="platform-ops", name="Platform Ops", channel_ids=["COPS"]))
        db.upsert_team(make_team(team_id="platform-support", name="Platform Support", channel_ids=["CSUPPORT"]))
        registry = TeamRegistry(db)

        missing = make_dependency(needs_team="Sales")
        ambiguous = make_dependency(needs_team="platform").model_copy(update={"id": "dep-2"})

        assert process_dependency(missing, db=db, registry=registry).unresolved is True
        assert process_dependency(ambiguous, db=db, registry=registry).unresolved is True
    finally:
        db.close()


def test_dependency_routing_posts_ack_and_team_channel_with_usergroup(tmp_path) -> None:
    db, registry = setup_db(tmp_path)
    client = RecordingClient()
    try:
        item = make_dependency()
        db.create_item(item)
        result = process_dependency(item, db=db, registry=registry)

        post_dependency_routes(client, result, {"ts": "123.456"}, RecordingLogger())

        assert len(client.message_posts) == 2
        assert client.message_posts[0]["channel"] == "C1"
        assert client.message_posts[0]["thread_ts"] == "123.456"
        assert client.message_posts[1]["channel"] == "CBACKEND"
        team_text = client.message_posts[1]["blocks"][1]["text"]["text"]
        assert "<!subteam^SBACKEND>" in team_text
        assert "export feature" in team_text
    finally:
        db.close()


def test_dependency_private_source_minimal_content_for_non_member(tmp_path) -> None:
    clear_conversation_info_cache()
    db, registry = setup_db(tmp_path)
    client = RecordingClient(source_private=True, source_members=["UOTHER"])
    try:
        item = make_dependency()
        db.create_item(item)
        result = process_dependency(item, db=db, registry=registry)

        post_dependency_routes(client, result, {"ts": "123.456"}, RecordingLogger())

        team_text = client.message_posts[1]["blocks"][1]["text"]["text"]
        assert "export feature" not in team_text
        assert "*Topic:* feature:export" in team_text
        assert client.members_calls == 1
    finally:
        db.close()


def test_dependency_not_in_channel_falls_back_to_lead_dm(tmp_path) -> None:
    db, registry = setup_db(tmp_path)
    client = RecordingClient(fail_team_channel=True)
    try:
        item = make_dependency()
        db.create_item(item)
        result = process_dependency(item, db=db, registry=registry)

        post_dependency_routes(client, result, {"ts": "123.456"}, RecordingLogger())

        assert client.dm_opens == ["UbackendLEAD"]
        assert client.message_posts[-1]["channel"] == "DUbackendLEAD"
        assert "Invite Sync to #backend" in client.message_posts[-1]["text"]
    finally:
        db.close()


def test_dependency_muted_target_channel_suppresses_team_post(tmp_path) -> None:
    db, registry = setup_db(tmp_path)
    client = RecordingClient()
    try:
        item = make_dependency()
        db.create_item(item)
        result = process_dependency(item, db=db, registry=registry)
        db.set_mute("channel:CBACKEND", "2099-01-01T00:00:00+00:00")

        post_dependency_routes(client, result, {"ts": "123.456"}, RecordingLogger(), db=db)

        assert len(client.message_posts) == 1
        assert client.message_posts[0]["channel"] == "C1"
    finally:
        db.close()


def test_dependency_muted_topic_suppresses_all_posts(tmp_path) -> None:
    db, registry = setup_db(tmp_path)
    client = RecordingClient()
    try:
        item = make_dependency()
        db.create_item(item)
        result = process_dependency(item, db=db, registry=registry)
        db.set_mute("topic:feature:export", "2099-01-01T00:00:00+00:00")

        post_dependency_routes(client, result, {"ts": "123.456"}, RecordingLogger(), db=db)

        assert client.message_posts == []
    finally:
        db.close()
