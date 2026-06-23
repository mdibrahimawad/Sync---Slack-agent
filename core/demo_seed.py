from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from config import Settings
from core.verifier import IntegrationSettings
from integrations.canvas import update_ledger
from integrations.slack_client import create_slack_web_client
from llm import chat_json
from models.item import Item
from models.team import Team
from store.db import SyncDB


DEMO_PREFIX = "(demo) "


@dataclass(frozen=True)
class SeedScenario:
    key: str
    label: str
    team_key: str
    text: str


@dataclass(frozen=True)
class ResolvedChannel:
    requested_channel_id: str
    channel_id: str | None
    fallback_from: str | None = None
    skip_reason: str | None = None


@dataclass(frozen=True)
class SeedScenarioOutcome:
    label: str
    requested_channel_id: str
    channel_id: str | None
    fallback_from: str | None
    skipped_reason: str | None
    item_count: int = 0
    verdicts: tuple[str, ...] = ()
    contradiction_count: int = 0

    def summary_line(self) -> str:
        if self.channel_id is None:
            reason = self.skipped_reason or "no usable channel found"
            if self.fallback_from:
                reason = f"{reason}; fallback from {_channel_label(self.fallback_from)}"
            return f"- {self.label}: skipped — {reason}"
        destination = _channel_label(self.channel_id)
        if self.fallback_from:
            destination = f"{destination} (fallback from {_channel_label(self.fallback_from)})"
        verdict = ", ".join(self.verdicts) if self.verdicts else "none"
        return (
            f"- {self.label}: posted in {destination}; found {self.item_count} item(s); "
            f"verdict: {verdict}; conflicts: {self.contradiction_count}"
        )


@dataclass(frozen=True)
class SeedResult:
    outcomes: tuple[SeedScenarioOutcome, ...]
    skipped_reason: str | None = None

    def summary_text(self) -> str:
        if self.skipped_reason:
            return f"Demo seed skipped: {self.skipped_reason}"
        lines = ["Demo seed finished:"]
        lines.extend(outcome.summary_line() for outcome in self.outcomes)
        return "\n".join(lines)


SCENARIOS = (
    SeedScenario(
        key="sso",
        label="SSO promise",
        team_key="sales",
        text="Yes, we can support SSO for ACME by June 30.",
    ),
    SeedScenario(
        key="export",
        label="Export dependency",
        team_key="marketing",
        text="We need the export feature from Backend before the campaign on June 20.",
    ),
    SeedScenario(
        key="notes",
        label="Low-risk follow-up",
        team_key="marketing",
        text="I will send the meeting notes tomorrow.",
    ),
    SeedScenario(
        key="launch-deal",
        label="Launch date, Sales",
        team_key="sales",
        text="The ACME launch date is June 30.",
    ),
    SeedScenario(
        key="launch-backend",
        label="Launch date, Backend",
        team_key="backend",
        text="The ACME launch date is July 15.",
    ),
)


def run_seed(
    client,
    db: SyncDB,
    registry,
    settings: Settings,
    logger,
    *,
    chat_json_fn=chat_json,
    handle_message_fn=None,
    update_ledger_fn=update_ledger,
    create_user_client_fn=create_slack_web_client,
) -> SeedResult:
    db.reset_demo_data()
    if handle_message_fn is None:
        from listeners.messages import handle_message

        handle_message_fn = handle_message

    if not settings.demo_user_id:
        result = SeedResult(outcomes=(), skipped_reason="demo user id is not set")
        update_ledger_fn(client, db, logger)
        return result

    channel_map = _resolve_channels(client, settings, logger)
    _upsert_seed_teams(db, settings.demo_user_id, channel_map)

    user_client = create_user_client_fn(settings.slack_user_token)
    integration_settings = IntegrationSettings(
        use_mocks=settings.use_mocks,
        github_token=settings.github_token,
        jira_base_url=settings.jira_base_url,
        jira_email=settings.jira_email,
        jira_api_token=settings.jira_api_token,
    )

    outcomes = []
    for scenario in SCENARIOS:
        resolved = channel_map[scenario.team_key]
        outcome, channel_map = _run_scenario(
            scenario,
            resolved=resolved,
            client=client,
            db=db,
            registry=registry,
            settings=settings,
            logger=logger,
            user_client=user_client,
            integration_settings=integration_settings,
            chat_json_fn=chat_json_fn,
            handle_message_fn=handle_message_fn,
            channel_map=channel_map,
        )
        outcomes.append(outcome)

    update_ledger_fn(client, db, logger)
    return SeedResult(outcomes=tuple(outcomes))


def _resolve_channels(client, settings: Settings, logger) -> dict[str, ResolvedChannel]:
    return {
        "sales": _resolve_channel(client, settings.demo_deal_channel, settings.ledger_channel, logger),
        "backend": _resolve_channel(client, settings.demo_backend_channel, settings.ledger_channel, logger),
        "marketing": _resolve_channel(client, settings.demo_marketing_channel, settings.ledger_channel, logger),
    }


def _resolve_channel(client, requested_channel_id: str, ledger_channel: str, logger) -> ResolvedChannel:
    requested = requested_channel_id.strip()
    ledger = ledger_channel.strip()
    if requested and _channel_exists(client, requested, logger):
        return ResolvedChannel(requested_channel_id=requested, channel_id=requested)

    if ledger and ledger != requested and _channel_exists(client, ledger, logger):
        return ResolvedChannel(
            requested_channel_id=requested,
            channel_id=ledger,
            fallback_from=requested or None,
        )

    reason = "no usable channel found"
    if requested:
        reason = f"channel {_channel_label(requested)} unavailable"
    if ledger and ledger != requested:
        reason = f"{reason}; ledger fallback unavailable"
    return ResolvedChannel(
        requested_channel_id=requested,
        channel_id=None,
        fallback_from=None,
        skip_reason=reason,
    )


def _channel_exists(client, channel_id: str, logger) -> bool:
    from core.router import slack_api_call

    response = slack_api_call(client.conversations_info, logger, channel=channel_id)
    return response is not None


def _run_scenario(
    scenario: SeedScenario,
    *,
    resolved: ResolvedChannel,
    client,
    db: SyncDB,
    registry,
    settings: Settings,
    logger,
    user_client,
    integration_settings: IntegrationSettings,
    chat_json_fn,
    handle_message_fn,
    channel_map: dict[str, ResolvedChannel],
) -> tuple[SeedScenarioOutcome, dict[str, ResolvedChannel]]:
    if resolved.channel_id is None:
        return (
            SeedScenarioOutcome(
                label=scenario.label,
                requested_channel_id=resolved.requested_channel_id,
                channel_id=None,
                fallback_from=None,
                skipped_reason=resolved.skip_reason,
            ),
            channel_map,
        )

    before_items = _items_by_id(db.list_items())
    before_contradictions = {contradiction.id for contradiction in db.list_contradictions()}

    post = _post_seed_message(
        client,
        logger,
        channel_id=resolved.channel_id,
        ledger_channel=settings.ledger_channel,
        text=scenario.text,
    )
    if post.channel_id is None or post.message_ts is None:
        return (
            SeedScenarioOutcome(
                label=scenario.label,
                requested_channel_id=resolved.requested_channel_id,
                channel_id=None,
                fallback_from=post.fallback_from or resolved.fallback_from,
                skipped_reason=post.skip_reason,
            ),
            channel_map,
        )

    if post.fallback_from:
        updated_resolution = ResolvedChannel(
            requested_channel_id=resolved.requested_channel_id,
            channel_id=post.channel_id,
            fallback_from=post.fallback_from,
        )
        channel_map = {**channel_map, scenario.team_key: updated_resolution}
        _upsert_seed_teams(db, settings.demo_user_id, channel_map)

    handle_message_fn(
        event={
            "channel": post.channel_id,
            "user": settings.demo_user_id,
            "ts": post.message_ts,
            "text": scenario.text,
        },
        client=client,
        logger=logger,
        db=db,
        registry=registry,
        default_timezone=settings.default_timezone,
        chat_json_fn=chat_json_fn,
        user_client=user_client,
        integration_settings=integration_settings,
        verification_chat_json_fn=chat_json_fn,
        contradiction_chat_json_fn=chat_json_fn,
        force=True,
    )

    after_items = _items_by_id(db.list_items())
    after_contradictions = {contradiction.id for contradiction in db.list_contradictions()}
    new_items = [
        item
        for item_id, item in after_items.items()
        if item_id not in before_items
    ]
    verdicts = tuple(
        item.verification.verdict.value
        for item in new_items
        if item.verification is not None
    )
    return (
        SeedScenarioOutcome(
            label=scenario.label,
            requested_channel_id=resolved.requested_channel_id,
            channel_id=post.channel_id,
            fallback_from=post.fallback_from or resolved.fallback_from,
            skipped_reason=None,
            item_count=len(new_items),
            verdicts=verdicts,
            contradiction_count=len(after_contradictions - before_contradictions),
        ),
        channel_map,
    )


@dataclass(frozen=True)
class _PostResult:
    channel_id: str | None
    message_ts: str | None
    fallback_from: str | None = None
    skip_reason: str | None = None


def _post_seed_message(client, logger, *, channel_id: str, ledger_channel: str, text: str) -> _PostResult:
    response = _post_message(client, logger, channel_id=channel_id, text=text)
    message_ts = _response_ts(response)
    if message_ts:
        return _PostResult(channel_id=channel_id, message_ts=message_ts)

    ledger = ledger_channel.strip()
    if ledger and ledger != channel_id:
        fallback_response = _post_message(client, logger, channel_id=ledger, text=text)
        fallback_ts = _response_ts(fallback_response)
        if fallback_ts:
            return _PostResult(channel_id=ledger, message_ts=fallback_ts, fallback_from=channel_id)

    return _PostResult(
        channel_id=None,
        message_ts=None,
        fallback_from=channel_id if ledger and ledger != channel_id else None,
        skip_reason=f"couldn’t post to {_channel_label(channel_id)}",
    )


def _post_message(client, logger, *, channel_id: str, text: str) -> Any | None:
    from core.router import slack_api_call

    return slack_api_call(
        client.chat_postMessage,
        logger,
        channel=channel_id,
        text=f"{DEMO_PREFIX}{text}",
    )


def _upsert_seed_teams(
    db: SyncDB,
    demo_user_id: str,
    channel_map: dict[str, ResolvedChannel],
) -> None:
    db.upsert_team(
        Team(
            id="demo-sales",
            name="Sales",
            channel_ids=_team_channels(channel_map["sales"]),
            lead_user_id=demo_user_id,
            manager_user_id=demo_user_id,
            aliases=["sales", "deal team", "account team"],
        )
    )
    db.upsert_team(
        Team(
            id="demo-backend",
            name="Backend",
            channel_ids=_team_channels(channel_map["backend"]),
            lead_user_id=demo_user_id,
            manager_user_id=demo_user_id,
            github_repo="acme/backend",
            jira_project_key="BE",
            aliases=["backend", "platform backend", "api"],
        )
    )
    db.upsert_team(
        Team(
            id="demo-marketing",
            name="Marketing",
            channel_ids=_team_channels(channel_map["marketing"]),
            lead_user_id=demo_user_id,
            manager_user_id=demo_user_id,
            aliases=["marketing", "campaigns"],
        )
    )


def _team_channels(resolved: ResolvedChannel) -> list[str]:
    return [resolved.channel_id] if resolved.channel_id else []


def _items_by_id(items: list[Item]) -> dict[str, Item]:
    return {item.id: item for item in items}


def _response_ts(response: Any) -> str | None:
    value = _response_get(response, "ts")
    if value:
        return str(value)
    message = _response_get(response, "message")
    if isinstance(message, dict):
        value = message.get("ts")
        return str(value) if value else None
    return None


def _response_get(response: Any, key: str) -> Any:
    if response is None:
        return None
    if isinstance(response, dict):
        return response.get(key)
    try:
        return response.get(key)
    except AttributeError:
        data = getattr(response, "data", None)
        if isinstance(data, dict):
            return data.get(key)
    return None


def _channel_label(channel_id: str) -> str:
    if not channel_id:
        return "unknown channel"
    return f"<#{channel_id}>"
