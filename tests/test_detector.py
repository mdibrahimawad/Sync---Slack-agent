from __future__ import annotations

from core.detector import (
    DetectSchema,
    DetectorContext,
    detect_items,
    resolve_owner_user_id,
    server_needs_verification,
)
from core.team_registry import TeamRegistry
from listeners.messages import handle_message
from models.item import Category, Confidence, ItemKind, RiskLevel
from models.team import Team
from store.db import SyncDB


def context(*, known_team_names: list[str] | None = None) -> DetectorContext:
    return DetectorContext(
        message_datetime_iso="2026-06-19T08:00:00+00:00",
        author_tz="Asia/Dubai",
        channel_name="backend",
        channel_id="C1",
        known_team_names=known_team_names or [],
        author_user_id="U1",
        source_message_ts="1781856000.000000",
        thread_ts=None,
        source_permalink="https://slack.example/message",
    )


def fake_chat_json(payload: dict):
    def _fake(_prompt: str, schema_model: type[DetectSchema]) -> DetectSchema:
        return schema_model.model_validate(payload)

    return _fake


def test_detector_sso_commitment_example() -> None:
    detected = detect_items(
        "Yes, we can support SSO by the end of June.",
        context(),
        chat_json_fn=fake_chat_json(
            {
                "items": [
                    {
                        "kind": "commitment",
                        "category": "Product promise",
                        "text_excerpt": "we can support SSO by the end of June",
                        "claim": None,
                        "subject_tags": ["sso", "feature:sso", "deadline"],
                        "owner": "author",
                        "due_date_raw": "end of June",
                        "needs_team": None,
                        "needs_what": None,
                        "risk_level": "high",
                        "risk_types": ["Revenue risk", "Customer trust risk", "Deadline risk"],
                        "confidence": "Explicit",
                        "needs_verification": True,
                        "reasoning": "Customer-facing feature commitment with a deadline.",
                    }
                ]
            }
        ),
    )

    assert len(detected) == 1
    item = detected[0].item
    assert item.kind == ItemKind.COMMITMENT
    assert item.category == Category.PRODUCT_PROMISE
    assert item.owner_user_id == "U1"
    assert item.due_date == "2026-06-30"
    assert item.needed_by is None
    assert item.risk_level == RiskLevel.HIGH
    assert item.subject_tags == ["sso", "feature:sso", "deadline"]
    assert detected[0].needs_verification is True


def test_detector_postgres_decision_example() -> None:
    detected = detect_items(
        "We're going with Postgres for the new service.",
        context(),
        chat_json_fn=fake_chat_json(
            {
                "items": [
                    {
                        "kind": "decision",
                        "category": "Decision",
                        "text_excerpt": "We're going with Postgres for the new service.",
                        "claim": "db_choice = Postgres",
                        "subject_tags": ["db-choice"],
                        "owner": "author",
                        "due_date_raw": None,
                        "needs_team": None,
                        "needs_what": None,
                        "risk_level": "low",
                        "risk_types": [],
                        "confidence": "Explicit",
                        "needs_verification": False,
                        "reasoning": "Architecture decision.",
                    }
                ]
            }
        ),
    )

    assert len(detected) == 1
    item = detected[0].item
    assert item.kind == ItemKind.DECISION
    assert item.category == Category.DECISION
    assert item.claim == "db_choice = Postgres"
    assert item.subject_tags == ["db-choice"]
    assert detected[0].needs_verification is False


def test_detector_export_dependency_example() -> None:
    detected = detect_items(
        "We need the export feature from backend before the campaign on the 20th.",
        context(known_team_names=["Backend"]),
        chat_json_fn=fake_chat_json(
            {
                "items": [
                    {
                        "kind": "dependency",
                        "category": "Dependency",
                        "text_excerpt": "We need the export feature from backend before the campaign on the 20th.",
                        "claim": None,
                        "subject_tags": ["feature:export", "launch-date"],
                        "owner": "author",
                        "due_date_raw": "the 20th",
                        "needs_team": "Backend",
                        "needs_what": "export feature",
                        "risk_level": "high",
                        "risk_types": ["Cross-team risk", "Deadline risk"],
                        "confidence": "Explicit",
                        "needs_verification": False,
                        "reasoning": "Cross-team dependency before a campaign.",
                    }
                ]
            }
        ),
    )

    assert len(detected) == 1
    item = detected[0].item
    assert item.kind == ItemKind.DEPENDENCY
    assert item.category == Category.DEPENDENCY
    assert item.needs_team == "Backend"
    assert item.needs_what == "export feature"
    assert item.due_date is None
    assert item.needed_by == "2026-06-20"
    assert detected[0].needs_verification is True


def test_detector_lunch_non_item_example() -> None:
    detected = detect_items(
        "we should grab lunch",
        context(),
        chat_json_fn=fake_chat_json({"items": []}),
    )
    assert detected == []


def test_owner_resolution_uses_only_explicit_directed_mentions() -> None:
    assert resolve_owner_user_id("<@U2> can you finish the API by Friday?", "U1") == "U2"
    assert resolve_owner_user_id("I told <@U2> we will finish the API by Friday", "U1") == "U1"
    assert resolve_owner_user_id("<@U2> and <@U3> can you finish this?", "U1") == "U1"


def test_invalid_enum_values_do_not_crash_and_mark_human_review() -> None:
    detected = detect_items(
        "We will deliver the integration by Friday.",
        context(),
        chat_json_fn=fake_chat_json(
            {
                "items": [
                    {
                        "kind": "commitmnt",
                        "category": "Delivery promse",
                        "text_excerpt": "We will deliver the integration by Friday.",
                        "claim": None,
                        "subject_tags": ["Delivery Plan"],
                        "owner": "author",
                        "due_date_raw": "Friday",
                        "needs_team": None,
                        "needs_what": None,
                        "risk_level": "urgent",
                        "risk_types": ["Deadline risk", "Fake risk"],
                        "confidence": "Certain",
                        "needs_verification": False,
                        "reasoning": "Invalid enums.",
                    }
                ]
            }
        ),
    )

    assert len(detected) == 1
    assert detected[0].item.confidence == Confidence.NEEDS_HUMAN_REVIEW


def test_server_needs_verification_is_authoritative() -> None:
    assert server_needs_verification(
        kind=ItemKind.COMMITMENT,
        category=Category.PRODUCT_PROMISE,
        risk_level=RiskLevel.LOW,
        text="we can support SSO",
        llm_suggested=False,
    )
    assert server_needs_verification(
        kind=ItemKind.COMMITMENT,
        category=Category.FOLLOW_UP,
        risk_level=RiskLevel.LOW,
        text="tiny thing",
        llm_suggested=True,
    )


class RecordingClient:
    def __init__(self) -> None:
        self.message_posts = []
        self.ephemeral_posts = []

    def chat_getPermalink(self, channel: str, message_ts: str) -> dict:
        return {"permalink": f"https://slack.example/{channel}/{message_ts}"}

    def users_info(self, user: str) -> dict:
        return {"user": {"tz": "Asia/Dubai"}}

    def conversations_info(self, channel: str) -> dict:
        return {"channel": {"name": "backend", "is_private": False}}

    def chat_postMessage(self, **kwargs) -> dict:
        self.message_posts.append(kwargs)
        return {"ok": True}

    def chat_postEphemeral(self, **kwargs) -> dict:
        self.ephemeral_posts.append(kwargs)
        return {"ok": True}


class RecordingLogger:
    def __init__(self) -> None:
        self.messages = []

    def info(self, message: str, *args) -> None:
        self.messages.append(("info", message, args))

    def debug(self, message: str, *args) -> None:
        self.messages.append(("debug", message, args))

    def warning(self, message: str, *args) -> None:
        self.messages.append(("warning", message, args))

    def error(self, message: str, *args) -> None:
        self.messages.append(("error", message, args))


def test_message_handler_detects_persists_and_posts(tmp_path) -> None:
    db = SyncDB(tmp_path / "sync.db")
    try:
        db.upsert_team(
            Team(
                id="backend",
                name="Backend",
                channel_ids=["C1"],
                lead_user_id="ULEAD",
                manager_user_id="UMGR",
            )
        )
        registry = TeamRegistry(db)
        client = RecordingClient()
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
                {
                    "items": [
                        {
                            "kind": "commitment",
                            "category": "Product promise",
                            "text_excerpt": "we can support SSO by the end of June",
                            "claim": None,
                            "subject_tags": ["sso"],
                            "owner": "author",
                            "due_date_raw": "end of June",
                            "needs_team": None,
                            "needs_what": None,
                            "risk_level": "high",
                            "risk_types": ["Deadline risk"],
                            "confidence": "Explicit",
                            "needs_verification": True,
                            "reasoning": "Customer-facing feature commitment.",
                        }
                    ]
                }
            ),
        )

        persisted = db.items_for_subject("sso")
        assert len(persisted) == 1
        assert persisted[0].source_channel_id == "C1"
        assert persisted[0].source_permalink.startswith("https://slack.example/C1/")
        assert len(client.message_posts) == 1
    finally:
        db.close()


def test_message_handler_force_bypasses_prefilter_only(tmp_path) -> None:
    db = SyncDB(tmp_path / "sync.db")
    try:
        db.upsert_team(
            Team(
                id="backend",
                name="Backend",
                channel_ids=["C1"],
                lead_user_id="ULEAD",
                manager_user_id="UMGR",
            )
        )
        registry = TeamRegistry(db)
        client = RecordingClient()
        event = {
            "channel": "C1",
            "user": "U1",
            "ts": "1781856000.000000",
            "text": "lunch",
        }
        payload = {
            "items": [
                {
                    "kind": "commitment",
                    "category": "Follow-up",
                    "text_excerpt": "lunch",
                    "claim": None,
                    "subject_tags": ["forced-check"],
                    "owner": "author",
                    "due_date_raw": "tomorrow",
                    "needs_team": None,
                    "needs_what": None,
                    "risk_level": "low",
                    "risk_types": [],
                    "confidence": "Possible",
                    "needs_verification": False,
                    "reasoning": "Manual shortcut.",
                }
            ]
        }

        handle_message(
            event=event,
            client=client,
            logger=RecordingLogger(),
            db=db,
            registry=registry,
            default_timezone="UTC",
            chat_json_fn=fake_chat_json(payload),
            force=False,
        )
        assert db.items_for_subject("forced-check") == []

        handle_message(
            event=event,
            client=client,
            logger=RecordingLogger(),
            db=db,
            registry=registry,
            default_timezone="UTC",
            chat_json_fn=fake_chat_json(payload),
            force=True,
        )
        assert len(db.items_for_subject("forced-check")) == 1
    finally:
        db.close()
