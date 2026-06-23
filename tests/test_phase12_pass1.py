from __future__ import annotations

from core.detector import DetectSchema
from core.team_registry import TeamRegistry
from listeners.events import handle_reaction_added
from listeners.messages import handle_message
from models.item import Category, Confidence, Item, ItemKind, RiskLevel, Status
from models.team import Team
from store.db import SyncDB


class RecordingClient:
    def __init__(self) -> None:
        self.message_posts = []
        self.ephemeral_posts = []
        self.message_updates = []
        self.dm_opens = []
        self.canvas_edits = []
        self._post_index = 0

    def chat_getPermalink(self, channel: str, message_ts: str) -> dict:
        return {"ok": True, "permalink": f"https://slack.example/{channel}/{message_ts}"}

    def users_info(self, user: str) -> dict:
        return {"ok": True, "user": {"id": user, "tz": "Asia/Dubai"}}

    def conversations_info(self, channel: str) -> dict:
        return {"ok": True, "channel": {"id": channel, "name": channel, "is_private": False}}

    def conversations_members(self, channel: str) -> dict:
        return {"ok": True, "members": ["U1", "UMGR"]}

    def conversations_open(self, users: str) -> dict:
        self.dm_opens.append({"users": users})
        return {"ok": True, "channel": {"id": f"D{users}"}}

    def chat_postMessage(self, **kwargs) -> dict:
        self._post_index += 1
        response = {"ok": True, "ts": f"posted.{self._post_index}"}
        self.message_posts.append({**kwargs, **response})
        return response

    def chat_postEphemeral(self, **kwargs) -> dict:
        self.ephemeral_posts.append(kwargs)
        return {"ok": True}

    def chat_update(self, **kwargs) -> dict:
        self.message_updates.append(kwargs)
        return {"ok": True}

    def canvases_edit(self, **kwargs) -> dict:
        self.canvas_edits.append(kwargs)
        return {"ok": True}


class Logger:
    def __init__(self) -> None:
        self.records = []

    def info(self, message: str, *args) -> None:
        self.records.append(("info", message, args))

    def debug(self, message: str, *args) -> None:
        self.records.append(("debug", message, args))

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
            id="team-core",
            name="Core",
            channel_ids=["C1"],
            lead_user_id="ULEAD",
            manager_user_id="UMGR",
        )
    )
    return db, TeamRegistry(db)


def fake_chat_json(payload: dict):
    def _fake(_prompt: str, schema_model: type[DetectSchema]) -> DetectSchema:
        return schema_model.model_validate(payload)

    return _fake


def payload(
    *,
    text: str = "I will send notes tomorrow.",
    subject: str = "notes",
    due_raw: str | None = "tomorrow",
    claim: str | None = None,
    risk_level: str = "medium",
    confidence: str = "Explicit",
    category: str = "Follow-up",
) -> dict:
    return {
        "items": [
            {
                "kind": "commitment",
                "category": category,
                "text_excerpt": text,
                "claim": claim,
                "subject_tags": [subject],
                "owner": "author",
                "due_date_raw": due_raw,
                "needs_team": None,
                "needs_what": None,
                "risk_level": risk_level,
                "risk_types": [],
                "confidence": confidence,
                "needs_verification": False,
                "reasoning": "test",
            }
        ]
    }


def event(*, ts: str = "123.456", text: str = "I will send notes tomorrow.") -> dict:
    return {"channel": "C1", "user": "U1", "ts": ts, "text": text}


def test_same_source_redetection_merges_and_does_not_post_second_card(tmp_path) -> None:
    db, registry = setup_db(tmp_path)
    client = RecordingClient()
    try:
        kwargs = {
            "event": event(),
            "client": client,
            "logger": Logger(),
            "db": db,
            "registry": registry,
            "default_timezone": "UTC",
            "chat_json_fn": fake_chat_json(payload()),
        }
        handle_message(**kwargs)
        handle_message(**kwargs)

        assert len(db.items_for_subject("notes")) == 1
        assert len(client.message_posts) == 1
        assert len(client.message_updates) == 1
    finally:
        db.close()


def test_same_owner_subject_with_different_resolved_dates_does_not_merge(tmp_path) -> None:
    db, registry = setup_db(tmp_path)
    client = RecordingClient()
    try:
        handle_message(
            event=event(ts="111.111", text="The ACME launch date is June 30."),
            client=client,
            logger=Logger(),
            db=db,
            registry=registry,
            default_timezone="UTC",
            chat_json_fn=fake_chat_json(
                payload(
                    text="The ACME launch date is June 30.",
                    subject="acme-launch-date",
                    due_raw="the 30th",
                    claim="launch_date = 2026-06-30",
                )
            ),
        )
        handle_message(
            event=event(ts="222.222", text="The ACME launch date is July 15."),
            client=client,
            logger=Logger(),
            db=db,
            registry=registry,
            default_timezone="UTC",
            chat_json_fn=fake_chat_json(
                payload(
                    text="The ACME launch date is July 15.",
                    subject="acme-launch-date",
                    due_raw="the 15th",
                    claim="launch_date = 2026-07-15",
                )
            ),
        )

        assert len(db.items_for_subject("acme-launch-date")) == 2
        assert len(db.list_contradictions()) == 1
    finally:
        db.close()


def test_multiple_compatible_dedupe_candidates_create_new_item_and_log(tmp_path) -> None:
    db, registry = setup_db(tmp_path)
    client = RecordingClient()
    logger = Logger()
    try:
        for item_id, ts in (("item-a", "100.000"), ("item-b", "101.000")):
            db.create_item(
                Item(
                    id=item_id,
                    kind=ItemKind.COMMITMENT,
                    category=Category.FOLLOW_UP,
                    source_channel_id="C1",
                    source_message_ts=ts,
                    source_permalink=f"https://slack.example/{ts}",
                    author_user_id="U1",
                    owner_user_id="U1",
                    text_excerpt="I will send notes tomorrow.",
                    claim="notes = sent",
                    subject_tags=["notes"],
                    due_date=None,
                    due_date_raw=None,
                    risk_level=RiskLevel.MEDIUM,
                    risk_types=[],
                    confidence=Confidence.EXPLICIT,
                    created_at="2026-06-19T00:00:00+00:00",
                    updated_at="2026-06-19T00:00:00+00:00",
                )
            )

        handle_message(
            event=event(ts="102.000"),
            client=client,
            logger=logger,
            db=db,
            registry=registry,
            default_timezone="UTC",
            chat_json_fn=fake_chat_json(payload(claim="notes = sent", due_raw=None)),
        )

        assert len(db.items_for_subject("notes")) == 3
        assert any(record[0] == "warning" and "Dedupe ambiguous" in record[1] for record in logger.records)
    finally:
        db.close()


def test_merge_preserves_identity_and_refreshes_detector_fields(tmp_path) -> None:
    db, registry = setup_db(tmp_path)
    client = RecordingClient()
    try:
        handle_message(
            event=event(),
            client=client,
            logger=Logger(),
            db=db,
            registry=registry,
            default_timezone="UTC",
            chat_json_fn=fake_chat_json(payload(category="Follow-up", risk_level="medium")),
        )
        original = db.items_for_subject("notes")[0]

        handle_message(
            event=event(text="I will send notes tomorrow."),
            client=client,
            logger=Logger(),
            db=db,
            registry=registry,
            default_timezone="UTC",
            chat_json_fn=fake_chat_json(
                payload(
                    text="I will send notes tomorrow.",
                    category="Customer commitment",
                    risk_level="high",
                )
            ),
        )
        loaded = db.get_item(original.id)

        assert loaded is not None
        assert loaded.id == original.id
        assert loaded.created_at == original.created_at
        assert loaded.category == Category.CUSTOMER_COMMITMENT
        assert loaded.risk_level == RiskLevel.HIGH
    finally:
        db.close()


def test_card_ref_recorded_on_thread_post_and_failure_does_not_break_posting(monkeypatch, tmp_path) -> None:
    db, registry = setup_db(tmp_path)
    client = RecordingClient()
    try:
        handle_message(
            event=event(),
            client=client,
            logger=Logger(),
            db=db,
            registry=registry,
            default_timezone="UTC",
            chat_json_fn=fake_chat_json(payload()),
        )
        item = db.items_for_subject("notes")[0]
        assert item.card_channel_id == "C1"
        assert item.card_message_ts == "posted.1"
    finally:
        db.close()

    failure_dir = tmp_path / "failure-db"
    failure_dir.mkdir()
    db, registry = setup_db(failure_dir)
    client = RecordingClient()
    monkeypatch.setattr(db, "set_item_card_ref", lambda *_args: (_ for _ in ()).throw(RuntimeError("boom")))
    try:
        handle_message(
            event=event(),
            client=client,
            logger=Logger(),
            db=db,
            registry=registry,
            default_timezone="UTC",
            chat_json_fn=fake_chat_json(payload()),
        )
        assert len(client.message_posts) == 1
        assert len(db.items_for_subject("notes")) == 1
    finally:
        db.close()


def test_message_changed_updates_existing_item_and_card(tmp_path) -> None:
    db, registry = setup_db(tmp_path)
    client = RecordingClient()
    try:
        handle_message(
            event=event(),
            client=client,
            logger=Logger(),
            db=db,
            registry=registry,
            default_timezone="UTC",
            chat_json_fn=fake_chat_json(payload()),
        )
        handle_message(
            event={
                "subtype": "message_changed",
                "channel": "C1",
                "message": {"channel": "C1", "user": "U1", "ts": "123.456", "text": "I will send customer notes tomorrow."},
                "previous_message": {"channel": "C1", "user": "U1", "ts": "123.456", "text": "I will send notes tomorrow."},
            },
            client=client,
            logger=Logger(),
            db=db,
            registry=registry,
            default_timezone="UTC",
            chat_json_fn=fake_chat_json(payload(text="I will send customer notes tomorrow.")),
        )

        item = db.items_for_subject("notes")[0]
        assert item.text_excerpt == "I will send customer notes tomorrow."
        assert client.message_updates[-1]["ts"] == "posted.1"
    finally:
        db.close()


def test_message_changed_with_no_detection_cancels_old_item(tmp_path) -> None:
    db, registry = setup_db(tmp_path)
    client = RecordingClient()
    try:
        handle_message(
            event=event(),
            client=client,
            logger=Logger(),
            db=db,
            registry=registry,
            default_timezone="UTC",
            chat_json_fn=fake_chat_json(payload()),
        )
        handle_message(
            event={
                "subtype": "message_changed",
                "channel": "C1",
                "message": {"channel": "C1", "user": "U1", "ts": "123.456", "text": "never mind"},
                "previous_message": {"channel": "C1", "user": "U1", "ts": "123.456", "text": "I will send notes tomorrow."},
            },
            client=client,
            logger=Logger(),
            db=db,
            registry=registry,
            default_timezone="UTC",
            chat_json_fn=fake_chat_json({"items": []}),
        )

        item = db.items_for_source_message("C1", "123.456")[0]
        assert item.status == Status.CANCELLED
        assert "Dismissed" in client.message_updates[-1]["blocks"][0]["text"]["text"]
    finally:
        db.close()


def test_message_deleted_cancels_and_collapses_item(tmp_path) -> None:
    db, registry = setup_db(tmp_path)
    client = RecordingClient()
    try:
        handle_message(
            event=event(),
            client=client,
            logger=Logger(),
            db=db,
            registry=registry,
            default_timezone="UTC",
            chat_json_fn=fake_chat_json(payload()),
        )
        handle_message(
            event={"subtype": "message_deleted", "channel": "C1", "deleted_ts": "123.456"},
            client=client,
            logger=Logger(),
            db=db,
            registry=registry,
            default_timezone="UTC",
            chat_json_fn=fake_chat_json({"items": []}),
        )

        item = db.items_for_source_message("C1", "123.456")[0]
        assert item.status == Status.CANCELLED
        assert "Dismissed" in client.message_updates[-1]["blocks"][0]["text"]["text"]
    finally:
        db.close()


def test_checkmark_reaction_completes_only_for_owner_or_manager(tmp_path) -> None:
    db, registry = setup_db(tmp_path)
    client = RecordingClient()
    try:
        handle_message(
            event=event(),
            client=client,
            logger=Logger(),
            db=db,
            registry=registry,
            default_timezone="UTC",
            chat_json_fn=fake_chat_json(payload()),
        )
        handle_reaction_added(
            event={"reaction": "white_check_mark", "user": "UNAUTHORIZED", "item": {"type": "message", "channel": "C1", "ts": "123.456"}},
            client=client,
            logger=Logger(),
            db=db,
            registry=registry,
        )
        assert db.items_for_source_message("C1", "123.456")[0].status == Status.DETECTED

        handle_reaction_added(
            event={"reaction": "white_check_mark", "user": "UMGR", "item": {"type": "message", "channel": "C1", "ts": "123.456"}},
            client=client,
            logger=Logger(),
            db=db,
            registry=registry,
        )
        assert db.items_for_source_message("C1", "123.456")[0].status == Status.COMPLETED
        assert client.ephemeral_posts == []
    finally:
        db.close()


def test_low_confidence_medium_high_routes_ephemeral_without_buttons(tmp_path) -> None:
    db, registry = setup_db(tmp_path)
    client = RecordingClient()
    try:
        handle_message(
            event=event(),
            client=client,
            logger=Logger(),
            db=db,
            registry=registry,
            default_timezone="UTC",
            chat_json_fn=fake_chat_json(payload(risk_level="high", confidence="Possible")),
        )

        assert client.message_posts == []
        assert len(client.ephemeral_posts) == 1
        assert client.ephemeral_posts[0]["user"] == "U1"
        assert all(block["type"] != "actions" for block in client.ephemeral_posts[0]["blocks"])
    finally:
        db.close()
