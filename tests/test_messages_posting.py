from __future__ import annotations

from core.detector import DetectSchema
from core.team_registry import TeamRegistry
from core.verifier import VerificationResult
from listeners.messages import handle_message
from models.item import Verification, VerificationVerdict
from models.team import Team
from slack.cards import CONFIRM_ACTION_ID
from store.db import SyncDB


def fake_chat_json(payload: dict):
    def _fake(_prompt: str, schema_model: type[DetectSchema]) -> DetectSchema:
        return schema_model.model_validate(payload)

    return _fake


def payload(*, risk_level: str, category: str = "Follow-up") -> dict:
    return {
        "items": [
            {
                "kind": "commitment",
                "category": category,
                "text_excerpt": "I will send notes tomorrow.",
                "claim": None,
                "subject_tags": ["notes"],
                "owner": "author",
                "due_date_raw": "tomorrow",
                "needs_team": None,
                "needs_what": None,
                "risk_level": risk_level,
                "risk_types": [],
                "confidence": "Explicit",
                "needs_verification": False,
                "reasoning": "Follow-up commitment.",
            }
        ]
    }


class RecordingClient:
    def __init__(self, *, fail_post_message: bool = False, response_object: bool = False) -> None:
        self.fail_post_message = fail_post_message
        self.response_object = response_object
        self.ephemeral_posts = []
        self.message_posts = []
        self.message_updates = []
        self.canvas_edits = []
        self.fail_canvas_edit = False
        self.members_calls = 0
        self.info_calls = 0

    def chat_getPermalink(self, channel: str, message_ts: str) -> dict:
        return {"ok": True, "permalink": f"https://slack.example/{channel}/{message_ts}"}

    def users_info(self, user: str) -> dict:
        return {"ok": True, "user": {"tz": "Asia/Dubai"}}

    def conversations_info(self, channel: str) -> dict:
        self.info_calls += 1
        return {"ok": True, "channel": {"id": channel, "name": "backend", "is_private": False}}

    def conversations_members(self, channel: str) -> dict:
        self.members_calls += 1
        return {"ok": True, "members": ["U1"]}

    def chat_postEphemeral(self, **kwargs) -> dict:
        self.ephemeral_posts.append(kwargs)
        return {"ok": True}

    def chat_postMessage(self, **kwargs) -> dict:
        if self.fail_post_message:
            return {"ok": False, "error": "not_in_channel"}
        self.message_posts.append(kwargs)
        if self.response_object:
            return SlackResponseLike({"ok": True, "ts": "posted.1"})
        return {"ok": True, "ts": "posted.1"}

    def chat_update(self, **kwargs) -> dict:
        self.message_updates.append(kwargs)
        return {"ok": True}

    def canvases_edit(self, **kwargs) -> dict:
        if self.fail_canvas_edit:
            return {"ok": False, "error": "canvas_write_failed"}
        self.canvas_edits.append(kwargs)
        return {"ok": True}


class RecordingLogger:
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


class SlackResponseLike:
    def __init__(self, data: dict) -> None:
        self.data = data

    def get(self, key: str, default=None):
        return self.data.get(key, default)


def setup_db(tmp_path) -> tuple[SyncDB, TeamRegistry]:
    db = SyncDB(tmp_path / "sync.db")
    db.upsert_team(
        Team(
            id="backend",
            name="Backend",
            channel_ids=["C1"],
            lead_user_id="ULEAD",
            manager_user_id="UMGR",
        )
    )
    return db, TeamRegistry(db)


def test_low_risk_detection_posts_ephemeral_to_author(tmp_path) -> None:
    db, registry = setup_db(tmp_path)
    client = RecordingClient()
    try:
        handle_message(
            event={
                "channel": "C1",
                "user": "U1",
                "ts": "1781856000.000000",
                "text": "I will send notes tomorrow.",
            },
            client=client,
            logger=RecordingLogger(),
            db=db,
            registry=registry,
            default_timezone="UTC",
            chat_json_fn=fake_chat_json(payload(risk_level="low")),
        )

        assert len(db.items_for_subject("notes")) == 1
        assert len(client.ephemeral_posts) == 1
        assert client.ephemeral_posts[0]["channel"] == "C1"
        assert client.ephemeral_posts[0]["user"] == "U1"
        assert all(block["type"] != "actions" for block in client.ephemeral_posts[0]["blocks"])
        assert client.message_posts == []
        assert client.members_calls == 0
    finally:
        db.close()


def test_medium_high_detection_posts_to_thread(tmp_path) -> None:
    db, registry = setup_db(tmp_path)
    client = RecordingClient()
    try:
        handle_message(
            event={
                "channel": "C1",
                "user": "U1",
                "ts": "1781856000.000000",
                "thread_ts": "111.222",
                "text": "I will send notes tomorrow.",
            },
            client=client,
            logger=RecordingLogger(),
            db=db,
            registry=registry,
            default_timezone="UTC",
            chat_json_fn=fake_chat_json(payload(risk_level="medium")),
        )

        assert len(client.message_posts) == 1
        assert client.message_posts[0]["channel"] == "C1"
        assert client.message_posts[0]["thread_ts"] == "111.222"
        actions = [
            block for block in client.message_posts[0]["blocks"] if block["type"] == "actions"
        ]
        assert actions
        assert actions[0]["elements"][0]["action_id"] == CONFIRM_ACTION_ID
        assert client.ephemeral_posts == []
        assert client.members_calls == 0
    finally:
        db.close()


def test_not_in_channel_post_failure_is_logged_and_swallowed(tmp_path) -> None:
    db, registry = setup_db(tmp_path)
    client = RecordingClient(fail_post_message=True)
    logger = RecordingLogger()
    try:
        handle_message(
            event={
                "channel": "C1",
                "user": "U1",
                "ts": "1781856000.000000",
                "text": "I will send notes tomorrow.",
            },
            client=client,
            logger=logger,
            db=db,
            registry=registry,
            default_timezone="UTC",
            chat_json_fn=fake_chat_json(payload(risk_level="medium")),
        )

        assert len(db.items_for_subject("notes")) == 1
        assert any(record[0] == "warning" for record in logger.records)
    finally:
        db.close()


def test_detection_updates_ledger_after_persisting_and_posting(tmp_path) -> None:
    db, registry = setup_db(tmp_path)
    db.set_canvas_id("FLEDGER")
    client = RecordingClient()
    try:
        handle_message(
            event={
                "channel": "C1",
                "user": "U1",
                "ts": "1781856000.000000",
                "text": "I will send notes tomorrow.",
            },
            client=client,
            logger=RecordingLogger(),
            db=db,
            registry=registry,
            default_timezone="UTC",
            chat_json_fn=fake_chat_json(payload(risk_level="low")),
        )

        assert len(db.items_for_subject("notes")) == 1
        assert len(client.ephemeral_posts) == 1
        assert len(client.canvas_edits) == 1
        assert client.canvas_edits[0]["canvas_id"] == "FLEDGER"
        assert client.canvas_edits[0]["changes"][0]["operation"] == "replace"
    finally:
        db.close()


def test_canvas_update_failure_does_not_crash_message_pipeline(tmp_path) -> None:
    db, registry = setup_db(tmp_path)
    db.set_canvas_id("FLEDGER")
    client = RecordingClient()
    client.fail_canvas_edit = True
    logger = RecordingLogger()
    try:
        handle_message(
            event={
                "channel": "C1",
                "user": "U1",
                "ts": "1781856000.000000",
                "text": "I will send notes tomorrow.",
            },
            client=client,
            logger=logger,
            db=db,
            registry=registry,
            default_timezone="UTC",
            chat_json_fn=fake_chat_json(payload(risk_level="low")),
        )

        assert len(db.items_for_subject("notes")) == 1
        assert len(client.ephemeral_posts) == 1
        assert any(record[0] == "error" for record in logger.records)
    finally:
        db.close()


def test_verification_updates_card_after_initial_thread_post(tmp_path) -> None:
    db, registry = setup_db(tmp_path)
    client = RecordingClient(response_object=True)

    def fake_verify(item, **kwargs) -> VerificationResult:
        del kwargs
        assert len(client.message_posts) == 1
        verified = item.model_copy(
            update={
                "verification": Verification(
                    verdict=VerificationVerdict.CONTRADICTED,
                    summary="Roadmap lists SSO for Q4 2026.",
                    suggested_response="I should confirm the SSO timeline first.",
                    checked_source="mock",
                )
            }
        )
        return VerificationResult(item=verified, transient_evidence=[])

    try:
        handle_message(
            event={
                "channel": "C1",
                "user": "U1",
                "ts": "1781856000.000000",
                "text": "Yes, we can support SSO by the end of June.",
            },
            client=client,
            logger=RecordingLogger(),
            db=db,
            registry=registry,
            default_timezone="UTC",
            chat_json_fn=fake_chat_json(
                payload(risk_level="high", category="Product promise")
            ),
            verify_item_fn=fake_verify,
        )

        assert len(client.message_posts) == 1
        assert len(client.message_updates) == 1
        assert client.message_updates[0]["ts"] == "posted.1"
        updated_text = client.message_updates[0]["blocks"][2]["text"]["text"]
        assert "⚠️ *Doesn’t match what’s on record.*" in updated_text
    finally:
        db.close()


def test_dependency_detection_creates_handoff_and_routes(tmp_path) -> None:
    db = SyncDB(tmp_path / "dependency.db")
    db.upsert_team(
        Team(
            id="source",
            name="Source",
            channel_ids=["C1"],
            lead_user_id="USOURCELEAD",
            manager_user_id="USOURCEMGR",
        )
    )
    db.upsert_team(
        Team(
            id="backend",
            name="Backend",
            channel_ids=["CBACKEND"],
            lead_user_id="UBACKENDLEAD",
            manager_user_id="UBACKENDMGR",
            user_group_id="SBACKEND",
            aliases=["api team"],
        )
    )
    registry = TeamRegistry(db)
    client = RecordingClient()
    try:
        handle_message(
            event={
                "channel": "C1",
                "user": "U1",
                "ts": "1781856000.000000",
                "text": "We need the export feature from backend before the campaign on the 20th.",
            },
            client=client,
            logger=RecordingLogger(),
            db=db,
            registry=registry,
            default_timezone="UTC",
            chat_json_fn=fake_chat_json(
                {
                    "items": [
                        {
                            "kind": "dependency",
                            "category": "Dependency",
                            "text_excerpt": "We need the export feature from backend before the campaign on the 20th.",
                            "claim": None,
                            "subject_tags": ["feature:export"],
                            "owner": "author",
                            "due_date_raw": "the 20th",
                            "needs_team": "Backend",
                            "needs_what": "export feature",
                            "risk_level": "high",
                            "risk_types": ["Cross-team risk"],
                            "confidence": "Explicit",
                            "needs_verification": False,
                            "reasoning": "Cross-team dependency.",
                        }
                    ]
                }
            ),
        )

        items = db.list_items()
        assert len(items) == 2
        assert any(item.owner_user_id == "UBACKENDLEAD" for item in items)
        assert len(client.message_posts) == 2
        assert client.message_posts[0]["channel"] == "C1"
        assert client.message_posts[1]["channel"] == "CBACKEND"
    finally:
        db.close()
