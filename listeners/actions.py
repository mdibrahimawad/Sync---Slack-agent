from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import UTC, date, datetime
from typing import Any

from slack_bolt import App

from config import Settings
from core.audit import record_audit
from core.escalation import force_urgent
from core.router import post_dm, slack_api_call
from core.team_registry import TeamRegistry
from integrations.canvas import update_ledger
from models.item import Category, EscalationTier, Item, Status
from slack.cards import (
    CONFIRM_ACTION_ID,
    CREATE_TICKET_ACTION_ID,
    DISMISS_ACTION_ID,
    DRAFT_SAFER_ACTION_ID,
    EDIT_ACTION_ID,
    ESCALATE_ACTION_ID,
    REASSIGN_ACTION_ID,
    SET_STATUS_ACTION_ID,
    build_detection_card,
    fallback_text,
)
from store.db import SyncDB


DRAFT_SAFER_CALLBACK_ID = "sync_draft_safer"
DRAFT_SAFER_INPUT_BLOCK = "draft_safer_text"
DRAFT_SAFER_INPUT_ACTION = "value"
EDIT_CALLBACK_ID = "sync_edit_item"
REASSIGN_CALLBACK_ID = "sync_reassign_item"
SET_STATUS_CALLBACK_ID = "sync_set_status"
EDIT_DUE_BLOCK = "edit_due_date"
EDIT_DUE_ACTION = "value"
EDIT_CATEGORY_BLOCK = "edit_category"
EDIT_CATEGORY_ACTION = "value"
EDIT_OWNER_BLOCK = "edit_owner"
EDIT_OWNER_ACTION = "value"
EDIT_STATUS_BLOCK = "edit_status"
EDIT_STATUS_ACTION = "value"
REASSIGN_USER_BLOCK = "reassign_user"
REASSIGN_USER_ACTION = "value"
SET_STATUS_BLOCK = "set_status"
SET_STATUS_ACTION = "value"
UNKNOWN_ITEM_TEXT = "I can’t find that item anymore."
PERMISSION_DENIED_TEXT = "Only the owner or a team manager can change this."


@dataclass(frozen=True)
class SourceMessageRef:
    channel_id: str | None
    message_ts: str | None


def register(app: App, db: SyncDB, settings: Settings, registry: TeamRegistry) -> None:
    @app.action(DRAFT_SAFER_ACTION_ID)
    def on_draft_safer(ack, body, client, logger):
        handle_draft_safer_action(ack=ack, body=body, client=client, logger=logger, db=db)

    @app.view(DRAFT_SAFER_CALLBACK_ID)
    def on_draft_safer_submission(ack, body, view, client, logger):
        handle_draft_safer_submission(
            ack=ack,
            body=body,
            view=view,
            client=client,
            logger=logger,
            db=db,
        )

    @app.action(CONFIRM_ACTION_ID)
    def on_confirm(ack, body, client, logger):
        handle_confirm_action(
            ack=ack,
            body=body,
            client=client,
            logger=logger,
            db=db,
            registry=registry,
        )

    @app.action(EDIT_ACTION_ID)
    def on_edit(ack, body, client, logger):
        handle_edit_action(
            ack=ack,
            body=body,
            client=client,
            logger=logger,
            db=db,
            registry=registry,
        )

    @app.view(EDIT_CALLBACK_ID)
    def on_edit_submission(ack, body, view, client, logger):
        handle_edit_submission(
            ack=ack,
            body=body,
            view=view,
            client=client,
            logger=logger,
            db=db,
            registry=registry,
        )

    @app.action(REASSIGN_ACTION_ID)
    def on_reassign(ack, body, client, logger):
        handle_reassign_action(
            ack=ack,
            body=body,
            client=client,
            logger=logger,
            db=db,
            registry=registry,
        )

    @app.view(REASSIGN_CALLBACK_ID)
    def on_reassign_submission(ack, body, view, client, logger):
        handle_reassign_submission(
            ack=ack,
            body=body,
            view=view,
            client=client,
            logger=logger,
            db=db,
            registry=registry,
        )

    @app.action(SET_STATUS_ACTION_ID)
    def on_set_status(ack, body, client, logger):
        handle_set_status_action(
            ack=ack,
            body=body,
            client=client,
            logger=logger,
            db=db,
            registry=registry,
        )

    @app.view(SET_STATUS_CALLBACK_ID)
    def on_set_status_submission(ack, body, view, client, logger):
        handle_set_status_submission(
            ack=ack,
            body=body,
            view=view,
            client=client,
            logger=logger,
            db=db,
            registry=registry,
        )

    @app.action(DISMISS_ACTION_ID)
    def on_dismiss(ack, body, client, logger):
        handle_dismiss_action(
            ack=ack,
            body=body,
            client=client,
            logger=logger,
            db=db,
            registry=registry,
        )

    @app.action(ESCALATE_ACTION_ID)
    def on_escalate(ack, body, client, logger):
        handle_escalate_action(
            ack=ack,
            body=body,
            client=client,
            logger=logger,
            db=db,
            registry=registry,
        )

    @app.action(CREATE_TICKET_ACTION_ID)
    def on_create_ticket(ack, body, client, logger):
        handle_create_ticket_action(
            ack=ack,
            body=body,
            client=client,
            logger=logger,
            db=db,
            settings=settings,
            registry=registry,
        )


def handle_draft_safer_action(*, ack, body: dict, client, logger, db: SyncDB) -> None:
    ack()
    item_id = _action_value(body)
    try:
        item = db.get_item(item_id)
        if item is None:
            _post_unknown_item(client, body, logger)
            return
        trigger_id = body.get("trigger_id")
        if not trigger_id:
            _post_ephemeral(client, body, logger, "I couldn’t open that preview. Please try again.")
            return
        slack_api_call(
            client.views_open,
            logger,
            trigger_id=trigger_id,
            view=build_draft_safer_modal(item),
        )
    except Exception as exc:
        logger.error("action failed action_id=%s item_id=%s error=%s", DRAFT_SAFER_ACTION_ID, item_id, exc)


def handle_draft_safer_submission(
    *,
    ack,
    body: dict,
    view: dict,
    client,
    logger,
    db: SyncDB,
) -> None:
    ack()
    metadata = _metadata(view)
    item_id = metadata.get("item_id", "")
    try:
        item = db.get_item(item_id)
        if item is None:
            _post_ephemeral_to(
                client,
                logger,
                channel_id=metadata.get("channel_id"),
                user_id=_body_user_id(body),
                text=UNKNOWN_ITEM_TEXT,
            )
            return
        text = _view_text(view).strip()
        if not text:
            text = item.verification.suggested_response if item.verification else ""
        _post_ephemeral_to(
            client,
            logger,
            channel_id=item.source_channel_id,
            user_id=item.author_user_id,
            text=f"Here’s a safer version you can copy:\n```{text}```",
        )
    except Exception as exc:
        logger.error("view submission failed callback_id=%s item_id=%s error=%s", DRAFT_SAFER_CALLBACK_ID, item_id, exc)


def handle_confirm_action(*, ack, body: dict, client, logger, db: SyncDB, registry: TeamRegistry) -> None:
    _handle_status_action(
        ack=ack,
        body=body,
        client=client,
        logger=logger,
        db=db,
        registry=registry,
        action_id=CONFIRM_ACTION_ID,
        status=Status.CONFIRMED,
    )


def handle_dismiss_action(*, ack, body: dict, client, logger, db: SyncDB, registry: TeamRegistry) -> None:
    _handle_status_action(
        ack=ack,
        body=body,
        client=client,
        logger=logger,
        db=db,
        registry=registry,
        action_id=DISMISS_ACTION_ID,
        status=Status.CANCELLED,
    )


def _handle_status_action(
    *,
    ack,
    body: dict,
    client,
    logger,
    db: SyncDB,
    registry: TeamRegistry,
    action_id: str,
    status: Status,
) -> None:
    ack()
    item_id = _action_value(body)
    try:
        item = _authorized_item_for_action(
            client=client,
            body=body,
            logger=logger,
            db=db,
            registry=registry,
            item_id=item_id,
        )
        if item is None:
            return
        updated = _bump(item, status=status)
        _persist_update_card_and_ledger(
            client=client,
            logger=logger,
            db=db,
            item=updated,
            source_ref=_source_ref_from_body(body),
        )
        record_audit(
            db,
            action="status_mutated",
            actor_user_id=_body_user_id(body),
            item_id=updated.id,
            channel_id=updated.source_channel_id,
            detail=f"status={status.value}",
        )
    except Exception as exc:
        logger.error("action failed action_id=%s item_id=%s error=%s", action_id, item_id, exc)


def handle_edit_action(*, ack, body: dict, client, logger, db: SyncDB, registry: TeamRegistry) -> None:
    _handle_modal_open_action(
        ack=ack,
        body=body,
        client=client,
        logger=logger,
        db=db,
        registry=registry,
        action_id=EDIT_ACTION_ID,
        modal_builder=build_edit_modal,
    )


def handle_reassign_action(*, ack, body: dict, client, logger, db: SyncDB, registry: TeamRegistry) -> None:
    _handle_modal_open_action(
        ack=ack,
        body=body,
        client=client,
        logger=logger,
        db=db,
        registry=registry,
        action_id=REASSIGN_ACTION_ID,
        modal_builder=build_reassign_modal,
    )


def handle_set_status_action(*, ack, body: dict, client, logger, db: SyncDB, registry: TeamRegistry) -> None:
    _handle_modal_open_action(
        ack=ack,
        body=body,
        client=client,
        logger=logger,
        db=db,
        registry=registry,
        action_id=SET_STATUS_ACTION_ID,
        modal_builder=build_set_status_modal,
    )


def _handle_modal_open_action(
    *,
    ack,
    body: dict,
    client,
    logger,
    db: SyncDB,
    registry: TeamRegistry,
    action_id: str,
    modal_builder,
) -> None:
    ack()
    item_id = _action_value(body)
    try:
        item = _authorized_item_for_action(
            client=client,
            body=body,
            logger=logger,
            db=db,
            registry=registry,
            item_id=item_id,
        )
        if item is None:
            return
        trigger_id = body.get("trigger_id")
        if not trigger_id:
            _post_ephemeral(client, body, logger, "I couldn’t open that form. Please try again.")
            return
        metadata = _source_metadata(item, _source_ref_from_body(body))
        slack_api_call(
            client.views_open,
            logger,
            trigger_id=trigger_id,
            view=modal_builder(item, metadata),
        )
    except Exception as exc:
        logger.error("action failed action_id=%s item_id=%s error=%s", action_id, item_id, exc)


def handle_edit_submission(
    *,
    ack,
    body: dict,
    view: dict,
    client,
    logger,
    db: SyncDB,
    registry: TeamRegistry,
) -> None:
    metadata = _metadata(view)
    item_id = metadata.get("item_id", "")
    acked = False
    try:
        item, error_text = _item_for_view(db=db, registry=registry, metadata=metadata, actor_id=_body_user_id(body))
        if error_text:
            ack()
            acked = True
            _post_ephemeral_to(
                client,
                logger,
                channel_id=metadata.get("channel_id"),
                user_id=_body_user_id(body),
                text=error_text,
            )
            return
        updates, errors = _edit_updates(view)
        if errors:
            ack(response_action="errors", errors=errors)
            acked = True
            return
        ack()
        acked = True
        updated = _bump(item, **updates)
        _persist_update_card_and_ledger(
            client=client,
            logger=logger,
            db=db,
            item=updated,
            source_ref=_source_ref_from_metadata(metadata),
        )
        record_audit(
            db,
            action="edited",
            actor_user_id=_body_user_id(body),
            item_id=updated.id,
            channel_id=updated.source_channel_id,
            detail="item edited",
        )
    except Exception as exc:
        if not acked:
            ack()
        logger.error("view submission failed callback_id=%s item_id=%s error=%s", EDIT_CALLBACK_ID, item_id, exc)


def handle_reassign_submission(
    *,
    ack,
    body: dict,
    view: dict,
    client,
    logger,
    db: SyncDB,
    registry: TeamRegistry,
) -> None:
    metadata = _metadata(view)
    item_id = metadata.get("item_id", "")
    acked = False
    try:
        item, error_text = _item_for_view(db=db, registry=registry, metadata=metadata, actor_id=_body_user_id(body))
        if error_text:
            ack()
            acked = True
            _post_ephemeral_to(
                client,
                logger,
                channel_id=metadata.get("channel_id"),
                user_id=_body_user_id(body),
                text=error_text,
            )
            return
        selected_user = _selected_user(view, REASSIGN_USER_BLOCK, REASSIGN_USER_ACTION)
        if not selected_user:
            ack(response_action="errors", errors={REASSIGN_USER_BLOCK: "Choose a person"})
            acked = True
            return
        ack()
        acked = True
        updated = _bump(
            item,
            owner_user_id=selected_user,
            assigned_to=selected_user,
            status=Status.ASSIGNED,
        )
        db.update_item(updated)
        post_dm(
            client,
            selected_user,
            build_detection_card(updated, minimal_content=True),
            fallback_text(updated, minimal_content=True),
            logger,
        )
        _update_source_card(client, logger, updated, _source_ref_from_metadata(metadata))
        update_ledger(client, db, logger)
        record_audit(
            db,
            action="reassigned",
            actor_user_id=_body_user_id(body),
            item_id=updated.id,
            channel_id=updated.source_channel_id,
            detail=f"assigned_to={selected_user}",
        )
    except Exception as exc:
        if not acked:
            ack()
        logger.error("view submission failed callback_id=%s item_id=%s error=%s", REASSIGN_CALLBACK_ID, item_id, exc)


def handle_set_status_submission(
    *,
    ack,
    body: dict,
    view: dict,
    client,
    logger,
    db: SyncDB,
    registry: TeamRegistry,
) -> None:
    metadata = _metadata(view)
    item_id = metadata.get("item_id", "")
    acked = False
    try:
        item, error_text = _item_for_view(db=db, registry=registry, metadata=metadata, actor_id=_body_user_id(body))
        if error_text:
            ack()
            acked = True
            _post_ephemeral_to(
                client,
                logger,
                channel_id=metadata.get("channel_id"),
                user_id=_body_user_id(body),
                text=error_text,
            )
            return
        status_value = _selected_option_value(view, SET_STATUS_BLOCK, SET_STATUS_ACTION)
        status = _status_or_none(status_value)
        if status is None:
            ack(response_action="errors", errors={SET_STATUS_BLOCK: "Choose a status"})
            acked = True
            return
        ack()
        acked = True
        updated = _bump(item, status=status)
        _persist_update_card_and_ledger(
            client=client,
            logger=logger,
            db=db,
            item=updated,
            source_ref=_source_ref_from_metadata(metadata),
        )
        record_audit(
            db,
            action="set_status",
            actor_user_id=_body_user_id(body),
            item_id=updated.id,
            channel_id=updated.source_channel_id,
            detail=f"status={status.value}",
        )
    except Exception as exc:
        if not acked:
            ack()
        logger.error("view submission failed callback_id=%s item_id=%s error=%s", SET_STATUS_CALLBACK_ID, item_id, exc)


def handle_escalate_action(*, ack, body: dict, client, logger, db: SyncDB, registry: TeamRegistry) -> None:
    ack()
    item_id = _action_value(body)
    try:
        item = _authorized_item_for_action(
            client=client,
            body=body,
            logger=logger,
            db=db,
            registry=registry,
            item_id=item_id,
        )
        if item is None:
            return
        force_urgent(client, item, registry, logger)
        now = _now_iso()
        updated = item.model_copy(
            update={
                "last_tier": EscalationTier.URGENT,
                "last_pinged_at": now,
                "updated_at": now,
            }
        )
        _persist_update_card_and_ledger(
            client=client,
            logger=logger,
            db=db,
            item=updated,
            source_ref=_source_ref_from_body(body),
        )
        record_audit(
            db,
            action="escalated",
            actor_user_id=_body_user_id(body),
            item_id=updated.id,
            channel_id=updated.source_channel_id,
            detail="forced urgent",
        )
    except Exception as exc:
        logger.error("action failed action_id=%s item_id=%s error=%s", ESCALATE_ACTION_ID, item_id, exc)


def handle_create_ticket_action(
    *,
    ack,
    body: dict,
    client,
    logger,
    db: SyncDB,
    settings: Settings,
    registry: TeamRegistry,
) -> None:
    ack()
    item_id = _action_value(body)
    try:
        item = _authorized_item_for_action(
            client=client,
            body=body,
            logger=logger,
            db=db,
            registry=registry,
            item_id=item_id,
        )
        if item is None:
            return
        if settings.use_mocks:
            _post_ephemeral(
                client,
                body,
                logger,
                "Got it — this is a demo, so no GitHub or Jira ticket was created.",
            )
            record_audit(
                db,
                action="create_ticket",
                actor_user_id=_body_user_id(body),
                item_id=item.id,
                channel_id=item.source_channel_id,
                detail="mock no-op",
            )
            return
        _post_ephemeral(
            client,
            body,
            logger,
            "Ticket creation isn’t enabled for live work yet.",
        )
        record_audit(
            db,
            action="create_ticket",
            actor_user_id=_body_user_id(body),
            item_id=item.id,
            channel_id=item.source_channel_id,
            detail="live writes disabled",
        )
    except Exception as exc:
        logger.error("action failed action_id=%s item_id=%s error=%s", CREATE_TICKET_ACTION_ID, item_id, exc)


def build_draft_safer_modal(item: Item) -> dict[str, Any]:
    suggested = ""
    if item.verification is not None and item.verification.suggested_response:
        suggested = item.verification.suggested_response
    metadata = {
        "item_id": item.id,
        "channel_id": item.source_channel_id,
    }
    return {
        "type": "modal",
        "callback_id": DRAFT_SAFER_CALLBACK_ID,
        "private_metadata": json.dumps(metadata, separators=(",", ":")),
        "title": {"type": "plain_text", "text": "Safer response"},
        "submit": {"type": "plain_text", "text": "Show preview"},
        "close": {"type": "plain_text", "text": "Cancel"},
        "blocks": [
            {
                "type": "input",
                "block_id": DRAFT_SAFER_INPUT_BLOCK,
                "label": {"type": "plain_text", "text": "Suggested wording"},
                "element": {
                    "type": "plain_text_input",
                    "action_id": DRAFT_SAFER_INPUT_ACTION,
                    "multiline": True,
                    "initial_value": suggested[:3000],
                },
            }
        ],
    }


def build_edit_modal(item: Item, metadata: str) -> dict[str, Any]:
    due_element: dict[str, Any] = {
        "type": "datepicker",
        "action_id": EDIT_DUE_ACTION,
        "placeholder": {"type": "plain_text", "text": "Keep current"},
    }
    if item.due_date and _valid_iso_date(item.due_date):
        due_element["initial_date"] = item.due_date

    return {
        "type": "modal",
        "callback_id": EDIT_CALLBACK_ID,
        "private_metadata": metadata,
        "title": {"type": "plain_text", "text": "Edit item"},
        "submit": {"type": "plain_text", "text": "Save"},
        "close": {"type": "plain_text", "text": "Cancel"},
        "blocks": [
            {
                "type": "input",
                "block_id": EDIT_DUE_BLOCK,
                "optional": True,
                "label": {"type": "plain_text", "text": "Due date"},
                "element": due_element,
            },
            {
                "type": "input",
                "block_id": EDIT_CATEGORY_BLOCK,
                "optional": True,
                "label": {"type": "plain_text", "text": "Category"},
                "element": {
                    "type": "static_select",
                    "action_id": EDIT_CATEGORY_ACTION,
                    "options": [_option(category.value) for category in Category],
                    "initial_option": _option(item.category.value),
                },
            },
            {
                "type": "input",
                "block_id": EDIT_OWNER_BLOCK,
                "optional": True,
                "label": {"type": "plain_text", "text": "Owner"},
                "element": {
                    "type": "users_select",
                    "action_id": EDIT_OWNER_ACTION,
                    "initial_user": item.owner_user_id,
                },
            },
            {
                "type": "input",
                "block_id": EDIT_STATUS_BLOCK,
                "optional": True,
                "label": {"type": "plain_text", "text": "Status"},
                "element": {
                    "type": "static_select",
                    "action_id": EDIT_STATUS_ACTION,
                    "options": [_option(status.value) for status in Status],
                    "initial_option": _option(item.status.value),
                },
            },
        ],
    }


def build_reassign_modal(item: Item, metadata: str) -> dict[str, Any]:
    return {
        "type": "modal",
        "callback_id": REASSIGN_CALLBACK_ID,
        "private_metadata": metadata,
        "title": {"type": "plain_text", "text": "Reassign"},
        "submit": {"type": "plain_text", "text": "Assign"},
        "close": {"type": "plain_text", "text": "Cancel"},
        "blocks": [
            {
                "type": "input",
                "block_id": REASSIGN_USER_BLOCK,
                "label": {"type": "plain_text", "text": "New owner"},
                "element": {
                    "type": "users_select",
                    "action_id": REASSIGN_USER_ACTION,
                    "initial_user": item.assigned_to or item.owner_user_id,
                },
            }
        ],
    }


def build_set_status_modal(item: Item, metadata: str) -> dict[str, Any]:
    return {
        "type": "modal",
        "callback_id": SET_STATUS_CALLBACK_ID,
        "private_metadata": metadata,
        "title": {"type": "plain_text", "text": "Set status"},
        "submit": {"type": "plain_text", "text": "Save"},
        "close": {"type": "plain_text", "text": "Cancel"},
        "blocks": [
            {
                "type": "input",
                "block_id": SET_STATUS_BLOCK,
                "label": {"type": "plain_text", "text": "Status"},
                "element": {
                    "type": "static_select",
                    "action_id": SET_STATUS_ACTION,
                    "options": [_option(status.value) for status in Status],
                    "initial_option": _option(item.status.value),
                },
            }
        ],
    }


def _authorized_item_for_action(
    *,
    client,
    body: dict,
    logger,
    db: SyncDB,
    registry: TeamRegistry,
    item_id: str,
) -> Item | None:
    item = db.get_item(item_id)
    if item is None:
        _post_unknown_item(client, body, logger)
        return None
    if not _can_mutate(item, _body_user_id(body), registry):
        _post_ephemeral(client, body, logger, PERMISSION_DENIED_TEXT)
        return None
    return item


def _item_for_view(
    *,
    db: SyncDB,
    registry: TeamRegistry,
    metadata: dict[str, str],
    actor_id: str | None,
) -> tuple[Item | None, str | None]:
    item = db.get_item(metadata.get("item_id", ""))
    if item is None:
        return None, UNKNOWN_ITEM_TEXT
    if not _can_mutate(item, actor_id, registry):
        return item, PERMISSION_DENIED_TEXT
    return item, None


def _can_mutate(item: Item, actor_id: str | None, registry: TeamRegistry) -> bool:
    if actor_id is None:
        return False
    if actor_id == item.owner_user_id:
        return True
    team = registry.team_for_channel(item.source_channel_id)
    return bool(team is not None and team.manager_user_id and team.manager_user_id == actor_id)


def _persist_update_card_and_ledger(
    *,
    client,
    logger,
    db: SyncDB,
    item: Item,
    source_ref: SourceMessageRef,
) -> None:
    db.update_item(item)
    _update_source_card(client, logger, item, source_ref)
    update_ledger(client, db, logger)


def _update_source_card(client, logger, item: Item, source_ref: SourceMessageRef) -> None:
    if not source_ref.channel_id or not source_ref.message_ts:
        logger.warning("Cannot update source card item_id=%s reason=missing_source_ref", item.id)
        return
    card = build_detection_card(item, minimal_content=False, include_actions=True)
    slack_api_call(
        client.chat_update,
        logger,
        channel=source_ref.channel_id,
        ts=source_ref.message_ts,
        text=fallback_text(item, minimal_content=False),
        blocks=card["blocks"],
    )


def _edit_updates(view: dict) -> tuple[dict[str, Any], dict[str, str]]:
    updates: dict[str, Any] = {}
    errors: dict[str, str] = {}

    due_date = _selected_date(view, EDIT_DUE_BLOCK, EDIT_DUE_ACTION)
    if due_date:
        if not _valid_iso_date(due_date):
                errors[EDIT_DUE_BLOCK] = "Use YYYY-MM-DD"
        else:
            updates["due_date"] = due_date

    category_value = _selected_option_value(view, EDIT_CATEGORY_BLOCK, EDIT_CATEGORY_ACTION)
    if category_value:
        category = _category_or_none(category_value)
        if category is None:
            errors[EDIT_CATEGORY_BLOCK] = "Choose a category"
        else:
            updates["category"] = category

    owner_user_id = _selected_user(view, EDIT_OWNER_BLOCK, EDIT_OWNER_ACTION)
    if owner_user_id:
        updates["owner_user_id"] = owner_user_id

    status_value = _selected_option_value(view, EDIT_STATUS_BLOCK, EDIT_STATUS_ACTION)
    if status_value:
        status = _status_or_none(status_value)
        if status is None:
            errors[EDIT_STATUS_BLOCK] = "Choose a status"
        else:
            updates["status"] = status

    return updates, errors


def _action_value(body: dict) -> str:
    actions = body.get("actions") or []
    if not actions:
        return ""
    value = actions[0].get("value")
    return str(value) if value is not None else ""


def _body_user_id(body: dict) -> str | None:
    user = body.get("user")
    if isinstance(user, dict):
        value = user.get("id")
        return str(value) if value else None
    return None


def _body_channel_id(body: dict) -> str | None:
    channel = body.get("channel")
    if isinstance(channel, dict):
        value = channel.get("id")
        return str(value) if value else None
    return None


def _source_ref_from_body(body: dict) -> SourceMessageRef:
    container = body.get("container")
    channel_id = None
    message_ts = None
    if isinstance(container, dict):
        channel_id = container.get("channel_id")
        message_ts = container.get("message_ts")
    if not channel_id:
        channel_id = _body_channel_id(body)
    if not message_ts:
        message = body.get("message")
        if isinstance(message, dict):
            message_ts = message.get("ts")
    return SourceMessageRef(
        channel_id=str(channel_id) if channel_id else None,
        message_ts=str(message_ts) if message_ts else None,
    )


def _source_ref_from_metadata(metadata: dict[str, str]) -> SourceMessageRef:
    return SourceMessageRef(
        channel_id=metadata.get("channel_id"),
        message_ts=metadata.get("message_ts"),
    )


def _source_metadata(item: Item, source_ref: SourceMessageRef) -> str:
    payload = {
        "item_id": item.id,
        "channel_id": source_ref.channel_id or item.source_channel_id,
        "message_ts": source_ref.message_ts or item.source_message_ts,
    }
    return json.dumps(payload, separators=(",", ":"))


def _metadata(view: dict) -> dict[str, str]:
    raw = view.get("private_metadata") or "{}"
    try:
        value = json.loads(raw)
    except json.JSONDecodeError:
        return {}
    return value if isinstance(value, dict) else {}


def _view_text(view: dict) -> str:
    values = view.get("state", {}).get("values", {})
    block = values.get(DRAFT_SAFER_INPUT_BLOCK, {})
    action = block.get(DRAFT_SAFER_INPUT_ACTION, {})
    value = action.get("value")
    return str(value) if value is not None else ""


def _selected_action(view: dict, block_id: str, action_id: str) -> dict:
    values = view.get("state", {}).get("values", {})
    block = values.get(block_id, {})
    action = block.get(action_id, {})
    return action if isinstance(action, dict) else {}


def _selected_date(view: dict, block_id: str, action_id: str) -> str | None:
    value = _selected_action(view, block_id, action_id).get("selected_date")
    return str(value) if value else None


def _selected_user(view: dict, block_id: str, action_id: str) -> str | None:
    value = _selected_action(view, block_id, action_id).get("selected_user")
    return str(value) if value else None


def _selected_option_value(view: dict, block_id: str, action_id: str) -> str | None:
    option = _selected_action(view, block_id, action_id).get("selected_option")
    if not isinstance(option, dict):
        return None
    value = option.get("value")
    return str(value) if value else None


def _status_or_none(value: str | None) -> Status | None:
    if not value:
        return None
    try:
        return Status(value)
    except ValueError:
        return None


def _category_or_none(value: str | None) -> Category | None:
    if not value:
        return None
    try:
        return Category(value)
    except ValueError:
        return None


def _valid_iso_date(value: str) -> bool:
    try:
        date.fromisoformat(value)
    except ValueError:
        return False
    return True


def _option(value: str) -> dict[str, Any]:
    return {
        "text": {"type": "plain_text", "text": value[:75]},
        "value": value,
    }


def _bump(item: Item, **updates) -> Item:
    return item.model_copy(update={**updates, "updated_at": _now_iso()})


def _now_iso() -> str:
    return datetime.now(UTC).isoformat()


def _post_unknown_item(client, body: dict, logger) -> None:
    _post_ephemeral(client, body, logger, UNKNOWN_ITEM_TEXT)


def _post_ephemeral(client, body: dict, logger, text: str) -> None:
    _post_ephemeral_to(
        client,
        logger,
        channel_id=_body_channel_id(body),
        user_id=_body_user_id(body),
        text=text,
    )


def _post_ephemeral_to(client, logger, *, channel_id: str | None, user_id: str | None, text: str) -> None:
    if not channel_id or not user_id:
        logger.warning("Cannot post action response without channel_id/user_id")
        return
    slack_api_call(
        client.chat_postEphemeral,
        logger,
        channel=channel_id,
        user=user_id,
        text=text,
    )
