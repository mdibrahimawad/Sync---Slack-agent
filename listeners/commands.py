from __future__ import annotations

import json
import logging
import re
from datetime import UTC, datetime

from pydantic import ValidationError
from slack_bolt import App

from config import Settings
from core.company_context import (
    parse_policy_lines,
    parse_vocabulary_lines,
    render_policy_lines,
    render_vocabulary_lines,
)
from core.audit import record_audit
from core.health import build_health_report, render_health
from core.history_scan import bot_user_id, run_history_scan
from core.mutes import MuteParseError, channel_key, item_key, parse_duration, topic_key
from core.prioritization import PriorityItem, prioritize
from core.redaction import redact_text
from core.router import slack_api_call
from core.team_registry import TeamRegistry
from core.trends import build_trends, generate_trend_headline, render_trends
from core.verifier import IntegrationSettings
from integrations.canvas import update_ledger
from integrations.slack_client import create_slack_web_client
from listeners.messages import enqueue_llm_job, handle_message
from llm import chat_json
from models.company import CompanyProfile
from models.item import Item, RiskLevel, Status, VerificationVerdict
from models.team import Team
from slack.display import friendly_date, friendly_datetime, risk_label, status_display
from slack.digest import build_digest
from store.db import SyncDB


SETUP_CALLBACK_ID = "sync_team_setup"
COMPANY_CALLBACK_ID = "sync_company_profile"
LINK_DENIED_TEXT = "Only the owner or a team manager can link these items."
LINK_USAGE_TEXT = "Try: `/sync link <item_id_a> <item_id_b>`"
SNOOZE_USAGE_TEXT = "Try: `/sync snooze <item_id> <30m|2h|3d|until YYYY-MM-DD>`"
MUTE_USAGE_TEXT = (
    "Try: `/sync mute channel <30m|2h|3d|until YYYY-MM-DD>`, "
    "`/sync mute <#channel|channel_id> <duration>`, or "
    "`/sync mute topic <subject_tag> <duration>`"
)
UNKNOWN_ITEM_TEXT = "I can’t find that item anymore."
COMPANY_DENIED_TEXT = "Only a configured team manager can edit company context."
HELP_TEXT = (
    "Try: `/sync status [topic]`, `/sync overdue`, `/sync risky`, `/sync mine`, "
    "`/sync digest`, `/sync trends`, `/sync priorities`, `/sync scan`, `/sync health`, `/sync audit`, "
    "`/sync snooze`, `/sync mute`, `/sync link`, `/sync company`, or `/sync setup`."
)
CHANNEL_MENTION_RE = re.compile(r"^<#([^>|]+)(?:\|[^>]+)?>$")


def _csv(value: str | None) -> list[str]:
    if value is None:
        return []
    return [part.strip() for part in value.split(",") if part.strip()]


def _plain_input(block_id: str, label: str, *, optional: bool = False) -> dict:
    return {
        "type": "input",
        "block_id": block_id,
        "optional": optional,
        "label": {"type": "plain_text", "text": label},
        "element": {"type": "plain_text_input", "action_id": "value"},
    }


def _user_select(block_id: str, label: str) -> dict:
    return {
        "type": "input",
        "block_id": block_id,
        "label": {"type": "plain_text", "text": label},
        "element": {"type": "users_select", "action_id": "value"},
    }


def _profile_input(
    block_id: str,
    label: str,
    *,
    initial_value: str = "",
    multiline: bool = False,
) -> dict:
    element = {
        "type": "plain_text_input",
        "action_id": "value",
        "multiline": multiline,
    }
    if initial_value:
        element["initial_value"] = initial_value[:3000]
    return {
        "type": "input",
        "block_id": block_id,
        "optional": True,
        "label": {"type": "plain_text", "text": label},
        "element": element,
    }


def build_setup_modal(channel_id: str | None = None) -> dict:
    metadata = {"channel_id": channel_id} if channel_id else {}
    return {
        "type": "modal",
        "callback_id": SETUP_CALLBACK_ID,
        "private_metadata": json.dumps(metadata, separators=(",", ":")),
        "title": {"type": "plain_text", "text": "Sync setup"},
        "submit": {"type": "plain_text", "text": "Save"},
        "close": {"type": "plain_text", "text": "Cancel"},
        "blocks": [
            _plain_input("id", "Team ID"),
            _plain_input("name", "Team name"),
            _plain_input("channel_ids", "Channel IDs"),
            _user_select("lead_user_id", "Lead"),
            _user_select("manager_user_id", "Manager"),
            _plain_input("user_group_id", "User group ID", optional=True),
            _plain_input("github_repo", "GitHub repo", optional=True),
            _plain_input("jira_project_key", "Jira project key", optional=True),
            _plain_input("aliases", "Aliases", optional=True),
        ],
    }


def build_company_modal(db: SyncDB, channel_id: str | None = None) -> dict:
    metadata = {"channel_id": channel_id} if channel_id else {}
    profile = db.get_company_profile()
    return {
        "type": "modal",
        "callback_id": COMPANY_CALLBACK_ID,
        "private_metadata": json.dumps(metadata, separators=(",", ":")),
        "title": {"type": "plain_text", "text": "Company context"},
        "submit": {"type": "plain_text", "text": "Save"},
        "close": {"type": "plain_text", "text": "Cancel"},
        "blocks": [
            _profile_input("company_name", "Company name", initial_value=profile.name),
            _profile_input(
                "company_description",
                "Business description",
                initial_value=profile.description,
                multiline=True,
            ),
            _profile_input(
                "company_vocabulary",
                "Vocabulary and aliases",
                initial_value=render_vocabulary_lines(profile.vocabulary),
                multiline=True,
            ),
            _profile_input(
                "company_policies",
                "Policy rules",
                initial_value=render_policy_lines(profile.policies),
                multiline=True,
            ),
        ],
    }


def _state_value(values: dict, block_id: str) -> str | None:
    block = values.get(block_id, {})
    action = block.get("value", {})
    if "selected_user" in action:
        return action["selected_user"]
    return action.get("value")


def team_from_setup_submission(view: dict) -> Team:
    values = view["state"]["values"]
    return Team(
        id=(_state_value(values, "id") or "").strip(),
        name=(_state_value(values, "name") or "").strip(),
        channel_ids=_csv(_state_value(values, "channel_ids")),
        lead_user_id=(_state_value(values, "lead_user_id") or "").strip(),
        manager_user_id=(_state_value(values, "manager_user_id") or "").strip(),
        user_group_id=(_state_value(values, "user_group_id") or "").strip() or None,
        github_repo=(_state_value(values, "github_repo") or "").strip() or None,
        jira_project_key=(_state_value(values, "jira_project_key") or "").strip() or None,
        aliases=_csv(_state_value(values, "aliases")),
    )


def save_team_from_setup_submission(db: SyncDB, view: dict) -> Team:
    team = team_from_setup_submission(view)
    db.upsert_team(team)
    return team


def company_profile_from_submission(view: dict, actor_id: str | None) -> CompanyProfile:
    values = view["state"]["values"]
    return CompanyProfile(
        name=(_state_value(values, "company_name") or "").strip(),
        description=(_state_value(values, "company_description") or "").strip(),
        vocabulary=parse_vocabulary_lines(_state_value(values, "company_vocabulary") or ""),
        policies=parse_policy_lines(_state_value(values, "company_policies") or ""),
        updated_at=datetime.now(UTC).isoformat(),
        updated_by=actor_id,
    )


def _metadata_channel(view: dict) -> str | None:
    raw = view.get("private_metadata") or "{}"
    try:
        value = json.loads(raw).get("channel_id")
    except json.JSONDecodeError:
        return None
    if isinstance(value, str) and value.strip():
        return value
    return None


def register(app: App, db: SyncDB, registry: TeamRegistry, settings: Settings, scheduler=None) -> None:
    user_client = create_slack_web_client(settings.slack_user_token)
    integration_settings = IntegrationSettings(
        use_mocks=settings.use_mocks,
        github_token=settings.github_token,
        jira_base_url=settings.jira_base_url,
        jira_email=settings.jira_email,
        jira_api_token=settings.jira_api_token,
    )

    @app.command("/sync")
    def on_sync_command(ack, body, client, respond, logger):
        ack()
        raw_text = (body.get("text") or "").strip()
        command, rest = _split_command(raw_text)
        if command == "company":
            if not _can_edit_company_context(db, body.get("user_id")):
                respond(text=COMPANY_DENIED_TEXT, response_type="ephemeral")
                return
            trigger_id = body.get("trigger_id")
            if not trigger_id:
                respond(text="I couldn’t open company context. Please try again.", response_type="ephemeral")
                return
            response = slack_api_call(
                client.views_open,
                logger,
                trigger_id=trigger_id,
                view=build_company_modal(db, body.get("channel_id")),
            )
            if response is None:
                respond(text="I couldn’t open company context. Please try again.", response_type="ephemeral")
            return
        if command not in {"", "setup"}:
            if command == "scan":
                handle_scan_command(
                    body=body,
                    client=client,
                    respond=respond,
                    logger=logger,
                    db=db,
                    registry=registry,
                    settings=settings,
                    user_client=user_client,
                    integration_settings=integration_settings,
                )
                return
            response_text = handle_sync_query(
                command=command,
                rest=rest,
                actor_id=body.get("user_id"),
                channel_id=body.get("channel_id"),
                db=db,
                registry=registry,
                client=client,
                logger=logger,
                settings=settings,
                scheduler=scheduler,
            )
            respond(text=response_text, response_type="ephemeral")
            return

        trigger_id = body.get("trigger_id")
        if not trigger_id:
            respond(text="I couldn’t open setup. Please try again.", response_type="ephemeral")
            return

        response = slack_api_call(
            client.views_open,
            logger,
            trigger_id=trigger_id,
            view=build_setup_modal(body.get("channel_id")),
        )
        if response is None:
            respond(text="I couldn’t open setup. Please try again.", response_type="ephemeral")

    @app.view(SETUP_CALLBACK_ID)
    def on_setup_submission(ack, body, view, client, logger):
        try:
            team = team_from_setup_submission(view)
        except (KeyError, ValidationError) as exc:
            ack(
                {
                    "response_action": "errors",
                    "errors": {"name": f"I couldn’t save this team: {exc}"},
                }
            )
            return

        team = save_team_from_setup_submission(db, view)
        ack()
        _post_setup_confirmation(client, body, view, team, logger)

    @app.view(COMPANY_CALLBACK_ID)
    def on_company_submission(ack, body, view, client, logger):
        actor_id = body.get("user", {}).get("id")
        if not _can_edit_company_context(db, actor_id):
            ack()
            _post_company_confirmation(client, body, view, COMPANY_DENIED_TEXT, logger)
            return
        try:
            profile = company_profile_from_submission(view, actor_id)
        except (KeyError, ValidationError) as exc:
            ack(
                {
                    "response_action": "errors",
                    "errors": {"company_name": f"I couldn’t save this profile: {exc}"},
                }
            )
            return

        db.set_company_profile(profile)
        ack()
        _post_company_confirmation(client, body, view, "Saved company context.", logger)


def _post_setup_confirmation(client, body: dict, view: dict, team: Team, logger: logging.Logger) -> None:
    channel_id = _metadata_channel(view)
    user_id = body.get("user", {}).get("id")
    if not channel_id or not user_id:
        return
    slack_api_call(
        client.chat_postEphemeral,
        logger,
        channel=channel_id,
        user=user_id,
        text=f"Saved `{team.name}`. Sync will use it for routing and ownership.",
    )


def _post_company_confirmation(client, body: dict, view: dict, text: str, logger: logging.Logger) -> None:
    channel_id = _metadata_channel(view)
    user_id = body.get("user", {}).get("id")
    if not channel_id or not user_id:
        return
    slack_api_call(
        client.chat_postEphemeral,
        logger,
        channel=channel_id,
        user=user_id,
        text=text,
    )

def handle_sync_query(
    *,
    command: str,
    rest: str,
    actor_id: str | None,
    db: SyncDB,
    registry: TeamRegistry,
    channel_id: str | None = None,
    client=None,
    logger: logging.Logger | None = None,
    settings: Settings | None = None,
    scheduler=None,
) -> str:
    if command == "status":
        return _status_response(db.list_items(), rest)
    if command == "overdue":
        return _items_response("Overdue", _overdue_items(db.list_items()))
    if command == "risky":
        return _items_response("Risky", _risky_items(db.list_items()))
    if command == "mine":
        return _items_response("Mine", _mine_items(db.list_items(), actor_id))
    if command == "digest":
        return build_digest(db.list_items(), db.list_contradictions())
    if command == "trends":
        return render_trends(
            build_trends(db, datetime.now(UTC), headline_fn=generate_trend_headline)
        )
    if command == "priorities":
        return _priorities_response(prioritize(db.list_items(), datetime.now(UTC)))
    if command == "link":
        response = _link_items(rest, actor_id, db, registry)
        if response.startswith("Linked") and client is not None and logger is not None:
            update_ledger(client, db, logger)
        return response
    if command == "snooze":
        return _snooze_item(rest, actor_id, db)
    if command == "mute":
        return _mute_target(rest, channel_id, actor_id, db)
    if command == "health":
        if settings is None or client is None or logger is None:
            return "Health is unavailable in this context."
        return render_health(
            build_health_report(
                settings=settings,
                db=db,
                client=client,
                logger=logger,
                scheduler=scheduler,
            )
        )
    if command == "audit":
        return _audit_response(rest, db)
    return HELP_TEXT


def handle_scan_command(
    *,
    body: dict,
    client,
    respond,
    logger,
    db: SyncDB,
    registry: TeamRegistry,
    settings: Settings,
    user_client=None,
    integration_settings: IntegrationSettings | None = None,
    enqueue_fn=enqueue_llm_job,
) -> None:
    channel_id = body.get("channel_id")
    if not isinstance(channel_id, str) or not channel_id:
        respond(text="Could not scan: missing channel.", response_type="ephemeral")
        return
    if not registry.is_monitored(channel_id):
        respond(text="Sync isn’t watching this channel yet.", response_type="ephemeral")
        return

    respond(text="I’ll check the latest 25 messages in this channel now.", response_type="ephemeral")
    active_integration_settings = integration_settings or IntegrationSettings(
        use_mocks=settings.use_mocks,
        github_token=settings.github_token,
        jira_base_url=settings.jira_base_url,
        jira_email=settings.jira_email,
        jira_api_token=settings.jira_api_token,
    )
    enqueue_fn(
        lambda: run_scan_job(
            channel_id=channel_id,
            client=client,
            respond=respond,
            logger=logger,
            db=db,
            registry=registry,
            settings=settings,
            user_client=user_client,
            integration_settings=active_integration_settings,
        ),
        logger,
        description=f"scan channel={channel_id}",
    )


def run_scan_job(
    *,
    channel_id: str,
    client,
    respond,
    logger,
    db: SyncDB,
    registry: TeamRegistry,
    settings: Settings,
    user_client=None,
    integration_settings: IntegrationSettings | None = None,
) -> None:
    active_integration_settings = integration_settings or IntegrationSettings(
        use_mocks=settings.use_mocks,
        github_token=settings.github_token,
        jira_base_url=settings.jira_base_url,
        jira_email=settings.jira_email,
        jira_api_token=settings.jira_api_token,
    )
    result = run_history_scan(
        channel_id=channel_id,
        client=client,
        logger=logger,
        db=db,
        registry=registry,
        default_timezone=settings.default_timezone,
        user_client=user_client,
        integration_settings=active_integration_settings,
        limit=25,
        own_bot_user_id=bot_user_id(client, logger),
        thread_context_limit=settings.thread_context_limit,
        chat_json_fn=chat_json,
        handle_message_fn=handle_message,
    )

    respond(
        text=(
            f"Scan finished: reviewed {result.reviewed}, skipped {result.skipped}, "
            f"found {result.detected}, updated {result.merged}."
        ),
        response_type="ephemeral",
    )


def _split_command(raw_text: str) -> tuple[str, str]:
    if not raw_text:
        return "", ""
    parts = raw_text.split(maxsplit=1)
    command = parts[0].casefold()
    rest = parts[1].strip() if len(parts) > 1 else ""
    return command, rest


def _snooze_item(rest: str, actor_id: str | None, db: SyncDB) -> str:
    parts = rest.split(maxsplit=1)
    if len(parts) != 2:
        return SNOOZE_USAGE_TEXT
    item = db.get_item(parts[0])
    if item is None:
        return UNKNOWN_ITEM_TEXT
    try:
        until = parse_duration(parts[1])
    except MuteParseError:
        return SNOOZE_USAGE_TEXT
    db.set_mute(item_key(item.id), until)
    record_audit(
        db,
        action="snoozed",
        actor_user_id=actor_id,
        item_id=item.id,
        channel_id=item.source_channel_id,
        detail=f"snoozed until {until}",
    )
    return f"Snoozed `{item.id}` until {friendly_datetime(until)}."


def _mute_target(rest: str, channel_id: str | None, actor_id: str | None, db: SyncDB) -> str:
    parts = rest.split(maxsplit=2)
    if len(parts) < 2:
        return MUTE_USAGE_TEXT

    if parts[0].casefold() == "channel":
        if not channel_id:
            return MUTE_USAGE_TEXT
        duration = rest[len(parts[0]) :].strip()
        return _set_mute(channel_key(channel_id), f"channel `{channel_id}`", duration, actor_id, db)

    if parts[0].casefold() == "topic":
        if len(parts) != 3:
            return MUTE_USAGE_TEXT
        key = topic_key(parts[1])
        return _set_mute(key, f"topic `{key.removeprefix('topic:')}`", parts[2], actor_id, db)

    channel_parts = rest.split(maxsplit=1)
    if len(channel_parts) != 2:
        return MUTE_USAGE_TEXT
    target_channel = _parse_channel_arg(channel_parts[0])
    if not target_channel:
        return MUTE_USAGE_TEXT
    return _set_mute(channel_key(target_channel), f"channel `{target_channel}`", channel_parts[1], actor_id, db)


def _set_mute(key: str, label: str, duration: str, actor_id: str | None, db: SyncDB) -> str:
    try:
        until = parse_duration(duration)
    except MuteParseError:
        return MUTE_USAGE_TEXT
    db.set_mute(key, until)
    record_audit(
        db,
        action="muted",
        actor_user_id=actor_id,
        item_id=None,
        channel_id=key.removeprefix("channel:") if key.startswith("channel:") else None,
        detail=f"{key} until {until}",
    )
    return f"Muted {label} until {friendly_datetime(until)}."


def _parse_channel_arg(value: str) -> str | None:
    match = CHANNEL_MENTION_RE.match(value.strip())
    if match:
        return match.group(1)
    clean = value.strip()
    return clean if clean.startswith(("C", "G")) and len(clean) >= 2 else None


def _status_response(items: list[Item], topic: str) -> str:
    if topic:
        matches = _topic_matches(items, topic)
        return _items_response(f"Items about `{topic}`", matches)
    status_counts = [f"{status_display(status)}: {sum(1 for item in items if item.status == status)}" for status in Status]
    active = [
        item
        for item in items
        if item.status not in {Status.COMPLETED, Status.CANCELLED}
    ][:5]
    return "\n".join(
        [
            "*Here’s the current Sync status*",
            " · ".join(count for count in status_counts if not count.endswith(": 0")) or "Nothing tracked yet.",
            *_item_lines(active),
        ]
    )


def _topic_matches(items: list[Item], topic: str) -> list[Item]:
    needle = topic.casefold()
    return [
        item
        for item in items
        if any(needle in subject.casefold() for subject in item.subject_tags)
        or needle in item.text_excerpt.casefold()
        or (item.claim is not None and needle in item.claim.casefold())
    ]


def _overdue_items(items: list[Item]) -> list[Item]:
    return sorted(
        [item for item in items if item.status == Status.OVERDUE],
        key=lambda item: (_deadline(item), _risk_sort(item)),
    )


def _risky_items(items: list[Item]) -> list[Item]:
    return sorted(
        [
            item
            for item in items
            if item.risk_level == RiskLevel.HIGH
            or (
                item.verification is not None
                and item.verification.verdict
                in {VerificationVerdict.CONTRADICTED, VerificationVerdict.UNSUPPORTED}
            )
        ],
        key=lambda item: (_risk_sort(item), _deadline(item), item.created_at),
    )


def _mine_items(items: list[Item], actor_id: str | None) -> list[Item]:
    if not actor_id:
        return []
    return [
        item
        for item in items
        if item.owner_user_id == actor_id or item.assigned_to == actor_id
    ]


def _items_response(title: str, items: list[Item]) -> str:
    if not items:
        return _empty_items_response(title)
    return "\n".join([f"*{title}:*", *_item_lines(items[:10])])


def _priorities_response(priorities: list[PriorityItem]) -> str:
    if not priorities:
        return "No open priorities right now. ✅"
    lines = ["*Priorities:*"]
    lines.extend(
        f"{index}. {_item_ref(priority.item)} — {priority.reason}"
        for index, priority in enumerate(priorities[:7], start=1)
    )
    return "\n".join(lines)


def _item_lines(items: list[Item]) -> list[str]:
    return [f"- {_item_ref(item)}" for item in items]


def _item_ref(item: Item) -> str:
    subject = redact_text(", ".join(item.subject_tags) or item.text_excerpt or item.id)
    due = friendly_date(item.needed_by or item.due_date)
    text = f"{subject} — {status_display(item.status)} · {risk_label(item.risk_level)} · due {due} · `{item.id}`"
    if item.source_permalink:
        return f"<{item.source_permalink}|{text}>"
    return text


def _deadline(item: Item) -> str:
    return item.needed_by or item.due_date or "9999-12-31"


def _risk_sort(item: Item) -> int:
    return {
        RiskLevel.HIGH: 0,
        RiskLevel.MEDIUM: 1,
        RiskLevel.LOW: 2,
    }[item.risk_level]


def _link_items(rest: str, actor_id: str | None, db: SyncDB, registry: TeamRegistry) -> str:
    parts = rest.split()
    if len(parts) != 2 or parts[0] == parts[1]:
        return LINK_USAGE_TEXT

    item_a = db.get_item(parts[0])
    item_b = db.get_item(parts[1])
    if item_a is None or item_b is None:
        return LINK_USAGE_TEXT

    if not (_can_link(actor_id, item_a, registry) or _can_link(actor_id, item_b, registry)):
        return LINK_DENIED_TEXT

    now = datetime.now(UTC).isoformat()
    linked_a = _with_linked_item(item_a, item_b.id, now)
    linked_b = _with_linked_item(item_b, item_a.id, now)
    db.update_item(linked_a)
    db.update_item(linked_b)
    record_audit(
        db,
        action="linked",
        actor_user_id=actor_id,
        item_id=item_a.id,
        channel_id=item_a.source_channel_id,
        detail=f"linked {item_a.id} {item_b.id}",
    )
    record_audit(
        db,
        action="linked",
        actor_user_id=actor_id,
        item_id=item_b.id,
        channel_id=item_b.source_channel_id,
        detail=f"linked {item_b.id} {item_a.id}",
    )
    return f"Linked `{item_a.id}` and `{item_b.id}`. They’ll now show up together."


def _audit_response(rest: str, db: SyncDB) -> str:
    item_id = rest.strip() or None
    entries = db.list_audit(item_id=item_id, limit=10)
    title = f"*Recent audit entries for `{item_id}`:*" if item_id else "*Recent audit entries:*"
    if not entries:
        return f"{title}\nNothing logged yet."
    lines = [title]
    for entry in entries:
        actor = entry["actor_user_id"] or "system"
        item = entry["item_id"] or "-"
        channel = entry["channel_id"] or "-"
        lines.append(
            f"- {friendly_datetime(entry['ts'])}: {entry['action']} · actor {actor} · "
            f"item `{item}` · channel `{channel}` · {entry['detail'] or ''}".rstrip()
        )
    return "\n".join(lines)


def _empty_items_response(title: str) -> str:
    if title == "Overdue":
        return "Nothing overdue right now. ✅"
    if title == "Risky":
        return "No risky items right now. ✅"
    if title == "Mine":
        return "Nothing assigned to you right now."
    if title.startswith("Items about"):
        return f"*{title}:* Nothing found."
    return f"*{title}:* Nothing here right now."


def _with_linked_item(item: Item, linked_id: str, updated_at: str) -> Item:
    linked = list(dict.fromkeys([*item.linked_item_ids, linked_id]))
    return item.model_copy(update={"linked_item_ids": linked, "updated_at": updated_at})


def _can_link(actor_id: str | None, item: Item, registry: TeamRegistry) -> bool:
    if actor_id is None:
        return False
    if actor_id == item.owner_user_id:
        return True
    team = registry.team_for_channel(item.source_channel_id)
    return bool(team is not None and team.manager_user_id and team.manager_user_id == actor_id)


def _can_edit_company_context(db: SyncDB, actor_id: str | None) -> bool:
    if not actor_id:
        return False
    teams = db.list_teams()
    if not teams:
        return True
    return any(team.manager_user_id == actor_id for team in teams if team.manager_user_id)
