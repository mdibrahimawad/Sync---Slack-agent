from __future__ import annotations

import json

import pytest

from config import Settings
from core.team_registry import TeamRegistry
from listeners import actions
from listeners.actions import (
    DRAFT_SAFER_CALLBACK_ID,
    DRAFT_SAFER_INPUT_ACTION,
    DRAFT_SAFER_INPUT_BLOCK,
    EDIT_CALLBACK_ID,
    EDIT_CATEGORY_ACTION,
    EDIT_CATEGORY_BLOCK,
    EDIT_DUE_ACTION,
    EDIT_DUE_BLOCK,
    EDIT_OWNER_ACTION,
    EDIT_OWNER_BLOCK,
    EDIT_STATUS_ACTION,
    EDIT_STATUS_BLOCK,
    PERMISSION_DENIED_TEXT,
    REASSIGN_CALLBACK_ID,
    REASSIGN_USER_ACTION,
    REASSIGN_USER_BLOCK,
    SET_STATUS_ACTION,
    SET_STATUS_BLOCK,
    SET_STATUS_CALLBACK_ID,
    UNKNOWN_ITEM_TEXT,
)
from models.item import (
    Category,
    Confidence,
    EscalationTier,
    Item,
    ItemKind,
    RiskLevel,
    Status,
    Verification,
    VerificationVerdict,
)
from models.team import Team
from slack.cards import (
    CONFIRM_ACTION_ID,
    CREATE_TICKET_ACTION_ID,
    DISMISS_ACTION_ID,
    EDIT_ACTION_ID,
    REASSIGN_ACTION_ID,
    SET_STATUS_ACTION_ID,
)
from store.db import SyncDB


def make_settings(*, use_mocks: bool = True) -> Settings:
    return Settings(
        llm_base_url="http://localhost:1234/v1",
        llm_api_key="lm-studio",
        llm_model="local-model",
        slack_bot_token="xoxb",
        slack_app_token="xapp",
        slack_signing_secret="secret",
        slack_user_token="xoxp",
        ledger_channel="CLEDGER",
        use_mocks=use_mocks,
    )


def make_item() -> Item:
    return Item(
        id="item-1",
        kind=ItemKind.COMMITMENT,
        category=Category.PRODUCT_PROMISE,
        source_channel_id="C1",
        source_message_ts="123.456",
        source_permalink="https://slack.example/message",
        author_user_id="UAUTHOR",
        owner_user_id="UAUTHOR",
        text_excerpt="We can support SSO by June.",
        subject_tags=["sso"],
        due_date="2026-06-30",
        risk_level=RiskLevel.HIGH,
        risk_types=[],
        confidence=Confidence.EXPLICIT,
        verification=Verification(
            verdict=VerificationVerdict.CONTRADICTED,
            summary="Roadmap says Q4.",
            suggested_response="I should confirm the SSO timeline first.",
            checked_source="mock",
        ),
    )


class RecordingClient:
    def __init__(self, order: list[str]) -> None:
        self.order = order
        self.views = []
        self.ephemeral_posts = []
        self.message_updates = []
        self.dm_opens = []
        self.message_posts = []

    def views_open(self, **kwargs) -> dict:
        self.order.append("views_open")
        self.views.append(kwargs)
        return {"ok": True}

    def chat_postEphemeral(self, **kwargs) -> dict:
        self.order.append("ephemeral")
        self.ephemeral_posts.append(kwargs)
        return {"ok": True}

    def chat_update(self, **kwargs) -> dict:
        self.order.append("chat_update")
        self.message_updates.append(kwargs)
        return {"ok": True}

    def conversations_open(self, **kwargs) -> dict:
        self.order.append("dm_open")
        self.dm_opens.append(kwargs)
        return {"ok": True, "channel": {"id": f"D-{kwargs['users']}"}}

    def chat_postMessage(self, **kwargs) -> dict:
        self.order.append("message")
        self.message_posts.append(kwargs)
        return {"ok": True, "ts": "999.000"}


class RecordingLogger:
    def __init__(self) -> None:
        self.records = []

    def warning(self, message: str, *args) -> None:
        self.records.append(("warning", message, args))

    def error(self, message: str, *args) -> None:
        self.records.append(("error", message, args))


def ack_recorder(order: list[str], calls: list[dict] | None = None):
    def _ack(*args, **kwargs) -> None:
        del args
        order.append("ack")
        if calls is not None:
            calls.append({"kwargs": kwargs})

    return _ack


def action_body(item_id: str = "item-1", *, user_id: str = "UAUTHOR") -> dict:
    return {
        "trigger_id": "TRIGGER",
        "user": {"id": user_id},
        "channel": {"id": "C1"},
        "container": {"channel_id": "C1", "message_ts": "166.100"},
        "message": {"ts": "166.100"},
        "actions": [{"value": item_id}],
    }


def view_body(*, user_id: str = "UAUTHOR") -> dict:
    return {"user": {"id": user_id}}


def setup_db(tmp_path, *, with_team: bool = True) -> tuple[SyncDB, TeamRegistry]:
    db = SyncDB(tmp_path / "sync.db")
    db.create_item(make_item())
    if with_team:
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


def metadata() -> str:
    return json.dumps(
        {"item_id": "item-1", "channel_id": "C1", "message_ts": "166.100"},
        separators=(",", ":"),
    )


def selected_option(value: str) -> dict:
    return {"selected_option": {"value": value}}


def patch_ledger(monkeypatch, order: list[str]) -> None:
    def _record_update_ledger(*_args, **_kwargs) -> None:
        order.append("ledger")

    monkeypatch.setattr(actions, "update_ledger", _record_update_ledger)


def test_draft_safer_ack_first_and_opens_modal(tmp_path) -> None:
    db, _registry = setup_db(tmp_path)
    order: list[str] = []
    client = RecordingClient(order)
    try:
        actions.handle_draft_safer_action(
            ack=ack_recorder(order),
            body=action_body(user_id="UCLICK"),
            client=client,
            logger=RecordingLogger(),
            db=db,
        )

        assert order[:2] == ["ack", "views_open"]
        assert client.views[0]["trigger_id"] == "TRIGGER"
        assert client.views[0]["view"]["callback_id"] == DRAFT_SAFER_CALLBACK_ID
    finally:
        db.close()


@pytest.mark.parametrize(
    ("action_id", "handler_name"),
    [
        (CONFIRM_ACTION_ID, "handle_confirm_action"),
        (EDIT_ACTION_ID, "handle_edit_action"),
        (REASSIGN_ACTION_ID, "handle_reassign_action"),
        (SET_STATUS_ACTION_ID, "handle_set_status_action"),
        (DISMISS_ACTION_ID, "handle_dismiss_action"),
        (CREATE_TICKET_ACTION_ID, "handle_create_ticket_action"),
        ("escalate", "handle_escalate_action"),
    ],
)
def test_permission_denied_blocks_each_restricted_action(
    monkeypatch,
    tmp_path,
    action_id: str,
    handler_name: str,
) -> None:
    db, registry = setup_db(tmp_path)
    order: list[str] = []
    client = RecordingClient(order)
    monkeypatch.setattr(actions, "force_urgent", lambda *_args, **_kwargs: order.append("force_urgent"))
    try:
        kwargs = {
            "ack": ack_recorder(order),
            "body": action_body(user_id="UOTHER"),
            "client": client,
            "logger": RecordingLogger(),
            "db": db,
        }
        if handler_name == "handle_create_ticket_action":
            kwargs["settings"] = make_settings()
        if handler_name != "handle_draft_safer_action":
            kwargs["registry"] = registry

        getattr(actions, handler_name)(**kwargs)

        item = db.get_item("item-1")
        assert item is not None
        assert item.status == Status.DETECTED
        assert item.owner_user_id == "UAUTHOR"
        assert order[:2] == ["ack", "ephemeral"]
        assert client.ephemeral_posts[0]["text"] == PERMISSION_DENIED_TEXT
        assert client.views == []
        assert client.message_updates == []
        assert "force_urgent" not in order
        assert action_id
    finally:
        db.close()


def test_unknown_action_item_posts_ephemeral(tmp_path) -> None:
    db, registry = setup_db(tmp_path)
    order: list[str] = []
    client = RecordingClient(order)
    try:
        actions.handle_confirm_action(
            ack=ack_recorder(order),
            body=action_body("missing"),
            client=client,
            logger=RecordingLogger(),
            db=db,
            registry=registry,
        )

        assert order[:2] == ["ack", "ephemeral"]
        assert client.ephemeral_posts[0]["text"] == UNKNOWN_ITEM_TEXT
    finally:
        db.close()


def test_manager_can_confirm_and_card_keeps_buttons(monkeypatch, tmp_path) -> None:
    db, registry = setup_db(tmp_path)
    order: list[str] = []
    patch_ledger(monkeypatch, order)
    client = RecordingClient(order)
    try:
        actions.handle_confirm_action(
            ack=ack_recorder(order),
            body=action_body(user_id="UMGR"),
            client=client,
            logger=RecordingLogger(),
            db=db,
            registry=registry,
        )

        item = db.get_item("item-1")
        assert item is not None
        assert item.status == Status.CONFIRMED
        assert order[0] == "ack"
        assert len(client.message_updates) == 1
        assert client.message_updates[0]["channel"] == "C1"
        assert client.message_updates[0]["ts"] == "166.100"
        actions_block = client.message_updates[0]["blocks"][4]
        assert actions_block["type"] == "actions"
        assert actions_block["elements"][0]["action_id"] == "draft_safer"
        assert "ledger" in order
    finally:
        db.close()


def test_owner_can_act_without_registered_team(monkeypatch, tmp_path) -> None:
    db, registry = setup_db(tmp_path, with_team=False)
    order: list[str] = []
    patch_ledger(monkeypatch, order)
    client = RecordingClient(order)
    try:
        actions.handle_confirm_action(
            ack=ack_recorder(order),
            body=action_body(user_id="UAUTHOR"),
            client=client,
            logger=RecordingLogger(),
            db=db,
            registry=registry,
        )

        item = db.get_item("item-1")
        assert item is not None
        assert item.status == Status.CONFIRMED
        assert client.message_updates
    finally:
        db.close()


def test_dismiss_cancels_and_updates_collapsed_card(monkeypatch, tmp_path) -> None:
    db, registry = setup_db(tmp_path)
    order: list[str] = []
    patch_ledger(monkeypatch, order)
    client = RecordingClient(order)
    try:
        actions.handle_dismiss_action(
            ack=ack_recorder(order),
            body=action_body(user_id="UAUTHOR"),
            client=client,
            logger=RecordingLogger(),
            db=db,
            registry=registry,
        )

        item = db.get_item("item-1")
        assert item is not None
        assert item.status == Status.CANCELLED
        blocks = client.message_updates[0]["blocks"]
        assert len(blocks) == 1
        assert blocks[0]["type"] == "section"
        assert "Dismissed" in blocks[0]["text"]["text"]
    finally:
        db.close()


def test_escalate_force_urgent_sets_tracking_fields(monkeypatch, tmp_path) -> None:
    db, registry = setup_db(tmp_path)
    order: list[str] = []
    patch_ledger(monkeypatch, order)
    called = []

    def fake_force_urgent(_client, item, _registry, _logger) -> None:
        order.append("force_urgent")
        called.append(item.id)

    monkeypatch.setattr(actions, "force_urgent", fake_force_urgent)
    client = RecordingClient(order)
    try:
        actions.handle_escalate_action(
            ack=ack_recorder(order),
            body=action_body(user_id="UAUTHOR"),
            client=client,
            logger=RecordingLogger(),
            db=db,
            registry=registry,
        )

        item = db.get_item("item-1")
        assert item is not None
        assert called == ["item-1"]
        assert item.last_tier == EscalationTier.URGENT
        assert item.last_pinged_at is not None
        assert client.message_updates
    finally:
        db.close()


def test_create_ticket_mocked_is_permission_gated_noop(tmp_path) -> None:
    db, registry = setup_db(tmp_path)
    order: list[str] = []
    client = RecordingClient(order)
    try:
        actions.handle_create_ticket_action(
            ack=ack_recorder(order),
            body=action_body(user_id="UAUTHOR"),
            client=client,
            logger=RecordingLogger(),
            db=db,
            settings=make_settings(use_mocks=True),
            registry=registry,
        )

        assert order[:2] == ["ack", "ephemeral"]
        assert "no GitHub or Jira ticket was created" in client.ephemeral_posts[0]["text"]
        assert client.views == []
        assert client.message_updates == []
    finally:
        db.close()


def test_draft_safer_submission_posts_ephemeral_to_author(tmp_path) -> None:
    db, _registry = setup_db(tmp_path)
    order: list[str] = []
    client = RecordingClient(order)
    view = {
        "private_metadata": '{"item_id":"item-1","channel_id":"C1"}',
        "state": {
            "values": {
                DRAFT_SAFER_INPUT_BLOCK: {
                    DRAFT_SAFER_INPUT_ACTION: {
                        "value": "Let me verify the SSO timeline first."
                    }
                }
            }
        },
    }
    try:
        actions.handle_draft_safer_submission(
            ack=ack_recorder(order),
            body={"user": {"id": "UCLICK"}},
            view=view,
            client=client,
            logger=RecordingLogger(),
            db=db,
        )

        assert order[:2] == ["ack", "ephemeral"]
        assert client.ephemeral_posts[0]["channel"] == "C1"
        assert client.ephemeral_posts[0]["user"] == "UAUTHOR"
        assert "Let me verify" in client.ephemeral_posts[0]["text"]
    finally:
        db.close()


def test_edit_modal_opens_with_prefilled_fields(tmp_path) -> None:
    db, registry = setup_db(tmp_path)
    order: list[str] = []
    client = RecordingClient(order)
    try:
        actions.handle_edit_action(
            ack=ack_recorder(order),
            body=action_body(user_id="UAUTHOR"),
            client=client,
            logger=RecordingLogger(),
            db=db,
            registry=registry,
        )

        view = client.views[0]["view"]
        parsed_metadata = json.loads(view["private_metadata"])
        assert order[:2] == ["ack", "views_open"]
        assert view["callback_id"] == EDIT_CALLBACK_ID
        assert parsed_metadata == {
            "item_id": "item-1",
            "channel_id": "C1",
            "message_ts": "166.100",
        }
        assert view["blocks"][0]["element"]["initial_date"] == "2026-06-30"
        assert view["blocks"][1]["element"]["initial_option"]["value"] == "Product promise"
        assert view["blocks"][2]["element"]["initial_user"] == "UAUTHOR"
        assert view["blocks"][3]["element"]["initial_option"]["value"] == "Detected"
    finally:
        db.close()


def test_edit_submission_applies_changes_and_updates_card(monkeypatch, tmp_path) -> None:
    db, registry = setup_db(tmp_path)
    order: list[str] = []
    patch_ledger(monkeypatch, order)
    client = RecordingClient(order)
    view = {
        "private_metadata": metadata(),
        "state": {
            "values": {
                EDIT_DUE_BLOCK: {EDIT_DUE_ACTION: {"selected_date": "2026-07-01"}},
                EDIT_CATEGORY_BLOCK: {
                    EDIT_CATEGORY_ACTION: selected_option("Bug-fix ETA")
                },
                EDIT_OWNER_BLOCK: {EDIT_OWNER_ACTION: {"selected_user": "UOWNER2"}},
                EDIT_STATUS_BLOCK: {
                    EDIT_STATUS_ACTION: selected_option("In progress")
                },
            }
        },
    }
    try:
        actions.handle_edit_submission(
            ack=ack_recorder(order),
            body=view_body(user_id="UAUTHOR"),
            view=view,
            client=client,
            logger=RecordingLogger(),
            db=db,
            registry=registry,
        )

        item = db.get_item("item-1")
        assert item is not None
        assert item.due_date == "2026-07-01"
        assert item.category == Category.BUG_FIX_ETA
        assert item.owner_user_id == "UOWNER2"
        assert item.status == Status.IN_PROGRESS
        assert order[0] == "ack"
        assert client.message_updates[0]["ts"] == "166.100"
        assert "ledger" in order
    finally:
        db.close()


def test_edit_bad_date_returns_errors_without_mutation(tmp_path) -> None:
    db, registry = setup_db(tmp_path)
    order: list[str] = []
    ack_calls: list[dict] = []
    client = RecordingClient(order)
    view = {
        "private_metadata": metadata(),
        "state": {
            "values": {
                EDIT_DUE_BLOCK: {EDIT_DUE_ACTION: {"selected_date": "bad-date"}},
            }
        },
    }
    try:
        actions.handle_edit_submission(
            ack=ack_recorder(order, ack_calls),
            body=view_body(user_id="UAUTHOR"),
            view=view,
            client=client,
            logger=RecordingLogger(),
            db=db,
            registry=registry,
        )

        item = db.get_item("item-1")
        assert item is not None
        assert item.due_date == "2026-06-30"
        assert ack_calls[0]["kwargs"]["response_action"] == "errors"
        assert EDIT_DUE_BLOCK in ack_calls[0]["kwargs"]["errors"]
        assert client.message_updates == []
    finally:
        db.close()


def test_reassign_modal_opens_and_missing_user_returns_error(tmp_path) -> None:
    db, registry = setup_db(tmp_path)
    order: list[str] = []
    client = RecordingClient(order)
    try:
        actions.handle_reassign_action(
            ack=ack_recorder(order),
            body=action_body(user_id="UAUTHOR"),
            client=client,
            logger=RecordingLogger(),
            db=db,
            registry=registry,
        )
        assert client.views[0]["view"]["callback_id"] == REASSIGN_CALLBACK_ID

        ack_calls: list[dict] = []
        actions.handle_reassign_submission(
            ack=ack_recorder(order, ack_calls),
            body=view_body(user_id="UAUTHOR"),
            view={"private_metadata": metadata(), "state": {"values": {}}},
            client=client,
            logger=RecordingLogger(),
            db=db,
            registry=registry,
        )

        item = db.get_item("item-1")
        assert item is not None
        assert item.owner_user_id == "UAUTHOR"
        assert ack_calls[0]["kwargs"] == {
            "response_action": "errors",
            "errors": {REASSIGN_USER_BLOCK: "Choose a person"},
        }
    finally:
        db.close()


def test_reassign_submission_assigns_and_dms_new_owner(monkeypatch, tmp_path) -> None:
    db, registry = setup_db(tmp_path)
    order: list[str] = []
    patch_ledger(monkeypatch, order)
    client = RecordingClient(order)
    view = {
        "private_metadata": metadata(),
        "state": {
            "values": {
                REASSIGN_USER_BLOCK: {
                    REASSIGN_USER_ACTION: {"selected_user": "UNEW"}
                }
            }
        },
    }
    try:
        actions.handle_reassign_submission(
            ack=ack_recorder(order),
            body=view_body(user_id="UAUTHOR"),
            view=view,
            client=client,
            logger=RecordingLogger(),
            db=db,
            registry=registry,
        )

        item = db.get_item("item-1")
        assert item is not None
        assert item.owner_user_id == "UNEW"
        assert item.assigned_to == "UNEW"
        assert item.status == Status.ASSIGNED
        assert client.dm_opens[0]["users"] == "UNEW"
        assert client.message_updates
        assert "ledger" in order
    finally:
        db.close()


def test_set_status_modal_and_submission_apply_exact_status(monkeypatch, tmp_path) -> None:
    db, registry = setup_db(tmp_path)
    order: list[str] = []
    patch_ledger(monkeypatch, order)
    client = RecordingClient(order)
    try:
        actions.handle_set_status_action(
            ack=ack_recorder(order),
            body=action_body(user_id="UAUTHOR"),
            client=client,
            logger=RecordingLogger(),
            db=db,
            registry=registry,
        )
        assert client.views[0]["view"]["callback_id"] == SET_STATUS_CALLBACK_ID

        view = {
            "private_metadata": metadata(),
            "state": {
                "values": {
                    SET_STATUS_BLOCK: {
                        SET_STATUS_ACTION: selected_option("Blocked")
                    }
                }
            },
        }
        actions.handle_set_status_submission(
            ack=ack_recorder(order),
            body=view_body(user_id="UAUTHOR"),
            view=view,
            client=client,
            logger=RecordingLogger(),
            db=db,
            registry=registry,
        )

        item = db.get_item("item-1")
        assert item is not None
        assert item.status == Status.BLOCKED
        assert client.message_updates[0]["ts"] == "166.100"
        assert "ledger" in order
    finally:
        db.close()
