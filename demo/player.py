from __future__ import annotations

import json
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from slack_sdk.errors import SlackApiError

import core.escalation as escalation
from config import Settings
from core.router import is_timeout_error
from core.team_registry import TeamRegistry
from core.verifier import IntegrationSettings
from integrations.canvas import update_ledger
from integrations.slack_client import create_slack_web_client
from listeners.events import handle_reaction_added
from listeners.messages import handle_message, update_item_card
from llm import chat_json
from models.item import EscalationTier, Item
from models.team import Team
from store.db import SyncDB

from demo.types import (
    Act,
    Beat,
    BeatOutcome,
    BeatType,
    DemoScript,
    PlaybackOptions,
    PlaybackResult,
    PlaybackState,
    PostedRef,
    ResolvedChannel,
)


DEFAULT_DELAYS = {
    BeatType.CHATTER: 2.0,
    BeatType.TRACK: 4.0,
    BeatType.ESCALATE: 3.0,
    BeatType.REACT: 2.0,
}
CUSTOMIZE_ERRORS = {"missing_scope", "not_allowed_token_type", "invalid_arguments"}


@dataclass(frozen=True)
class _FlatBeat:
    act: Act
    beat: Beat


@dataclass(frozen=True)
class _PostResult:
    channel_id: str | None
    message_ts: str | None
    fallback_from: str | None = None
    skip_reason: str | None = None


class DemoPlayer:
    def __init__(
        self,
        *,
        client,
        db: SyncDB,
        registry: TeamRegistry,
        settings: Settings,
        script: DemoScript,
        logger,
        user_client=None,
        chat_json_fn=chat_json,
        handle_message_fn=handle_message,
        update_ledger_fn=update_ledger,
        create_user_client_fn=create_slack_web_client,
        sleeper: Callable[[float], None] = time.sleep,
        print_fn: Callable[[str], None] = print,
        now_fn: Callable[[], datetime] | None = None,
        escalation_fn: Callable[[Any, Item, EscalationTier, TeamRegistry, Any], None] | None = None,
        reaction_handler=handle_reaction_added,
    ) -> None:
        self.client = client
        self.db = db
        self.registry = registry
        self.settings = settings
        self.script = script
        self.logger = logger
        self.user_client = user_client
        self.chat_json_fn = chat_json_fn
        self.handle_message_fn = handle_message_fn
        self.update_ledger_fn = update_ledger_fn
        self.create_user_client_fn = create_user_client_fn
        self.sleeper = sleeper
        self.print = print_fn
        self.now_fn = now_fn or (lambda: datetime.now(UTC))
        self.escalation_fn = escalation_fn or _fire_existing_tier
        self.reaction_handler = reaction_handler

    def run(self, options: PlaybackOptions | None = None) -> PlaybackResult:
        active_options = options or PlaybackOptions()
        flat_beats = _select_beats(_flatten(self.script), active_options)
        if active_options.dry_run:
            return self._dry_run(flat_beats, active_options)

        state = PlaybackState()
        if active_options.reset:
            self.db.reset_demo_data()

        if not self.settings.demo_user_id:
            outcomes = tuple(
                BeatOutcome(
                    act_key=flat.act.key,
                    beat_key=flat.beat.key,
                    beat_type=flat.beat.type,
                    status="skipped",
                    message="demo user id is not set",
                )
                for flat in flat_beats
            )
            self._print_summary(outcomes)
            return PlaybackResult(outcomes=outcomes)

        user_client = self.user_client or self.create_user_client_fn(self.settings.slack_user_token)
        integration_settings = IntegrationSettings(
            use_mocks=self.settings.use_mocks,
            github_token=self.settings.github_token,
            jira_base_url=self.settings.jira_base_url,
            jira_email=self.settings.jira_email,
            jira_api_token=self.settings.jira_api_token,
        )
        channel_map = self._resolve_channels(active_options)
        self._upsert_teams(channel_map)

        outcomes = []
        total = len(flat_beats)
        for index, flat in enumerate(flat_beats, start=1):
            self._print_beat_start(index, total, flat, channel_map)
            try:
                outcome = self._play_beat(
                    flat,
                    state=state,
                    channel_map=channel_map,
                    user_client=user_client,
                    integration_settings=integration_settings,
                )
            except Exception as exc:
                self.logger.exception("Demo beat failed beat_key=%s error=%s", flat.beat.key, exc)
                outcome = BeatOutcome(
                    act_key=flat.act.key,
                    beat_key=flat.beat.key,
                    beat_type=flat.beat.type,
                    status="failed",
                    message=str(exc),
                )
            outcomes.append(outcome)
            self.print(f"  -> {outcome.status}: {outcome.message}")
            self._sleep_for(flat.beat, active_options)

        self.update_ledger_fn(self.client, self.db, self.logger)
        result = PlaybackResult(outcomes=tuple(outcomes))
        self._print_summary(result.outcomes)
        return result

    def _dry_run(self, flat_beats: list[_FlatBeat], options: PlaybackOptions) -> PlaybackResult:
        planned_map = _configured_channel_map(self.settings, options.channel_map_override)
        outcomes = []
        total = len(flat_beats)
        self.print("Dry run: no Slack or database calls will be made.")
        for index, flat in enumerate(flat_beats, start=1):
            channel = flat.beat.channel or "-"
            requested = planned_map.get(channel) or self.settings.ledger_channel or "-"
            persona = self._persona_name(flat.beat)
            self.print(
                f"[{index}/{total}] {flat.act.key}/{flat.beat.key} "
                f"{flat.beat.type.value} #{channel} as {persona} -> would use {requested}"
            )
            outcomes.append(
                BeatOutcome(
                    act_key=flat.act.key,
                    beat_key=flat.beat.key,
                    beat_type=flat.beat.type,
                    status="skipped",
                    message="dry run",
                    channel_id=requested if requested != "-" else None,
                )
            )
        return PlaybackResult(outcomes=tuple(outcomes))

    def _resolve_channels(self, options: PlaybackOptions) -> dict[str, ResolvedChannel]:
        configured = _configured_channel_map(self.settings, options.channel_map_override)
        resolved = {}
        for key in self.script.channels:
            requested = configured.get(key) or self.settings.ledger_channel
            resolved[key] = self._resolve_channel(key, requested)
        return resolved

    def _resolve_channel(self, key: str, requested_channel_id: str) -> ResolvedChannel:
        requested = requested_channel_id.strip()
        ledger = self.settings.ledger_channel.strip()
        if requested and self._channel_exists(requested):
            return ResolvedChannel(key=key, requested_channel_id=requested, channel_id=requested)
        if ledger and ledger != requested and self._channel_exists(ledger):
            return ResolvedChannel(
                key=key,
                requested_channel_id=requested,
                channel_id=ledger,
                fallback_from=requested or None,
            )
        reason = "no usable channel found"
        if requested:
            reason = f"channel {requested} unavailable"
        if ledger and ledger != requested:
            reason = f"{reason}; ledger fallback unavailable"
        return ResolvedChannel(
            key=key,
            requested_channel_id=requested,
            channel_id=None,
            skip_reason=reason,
        )

    def _channel_exists(self, channel_id: str) -> bool:
        response, error = _call_slack(self.client.conversations_info, logger=self.logger, channel=channel_id)
        return response is not None and error is None

    def _upsert_teams(self, channel_map: dict[str, ResolvedChannel]) -> None:
        for spec in self.script.teams:
            resolved = channel_map.get(spec.channel)
            self.db.upsert_team(
                Team(
                    id=spec.id,
                    name=spec.name,
                    channel_ids=[resolved.channel_id] if resolved and resolved.channel_id else [],
                    lead_user_id=self.settings.demo_user_id,
                    manager_user_id=self.settings.demo_user_id,
                    user_group_id=spec.user_group_id,
                    github_repo=spec.github_repo,
                    jira_project_key=spec.jira_project_key,
                    aliases=list(spec.aliases),
                )
            )

    def _play_beat(
        self,
        flat: _FlatBeat,
        *,
        state: PlaybackState,
        channel_map: dict[str, ResolvedChannel],
        user_client,
        integration_settings: IntegrationSettings,
    ) -> BeatOutcome:
        beat = flat.beat
        if beat.type in {BeatType.CHATTER, BeatType.TRACK}:
            return self._play_message_beat(
                flat,
                state=state,
                channel_map=channel_map,
                user_client=user_client,
                integration_settings=integration_settings,
            )
        if beat.type == BeatType.ESCALATE:
            return self._play_escalate_beat(flat, state=state)
        if beat.type == BeatType.REACT:
            return self._play_react_beat(flat, state=state)
        return BeatOutcome(flat.act.key, beat.key, beat.type, "skipped", "unknown beat type")

    def _play_message_beat(
        self,
        flat: _FlatBeat,
        *,
        state: PlaybackState,
        channel_map: dict[str, ResolvedChannel],
        user_client,
        integration_settings: IntegrationSettings,
    ) -> BeatOutcome:
        beat = flat.beat
        if beat.channel is None or beat.persona is None:
            return BeatOutcome(flat.act.key, beat.key, beat.type, "skipped", "missing channel or persona")
        resolved = channel_map.get(beat.channel)
        if resolved is None or resolved.channel_id is None:
            reason = resolved.skip_reason if resolved is not None else "channel is not configured"
            return BeatOutcome(flat.act.key, beat.key, beat.type, "skipped", reason)

        post = self._post_with_fallback(
            beat,
            resolved=resolved,
            state=state,
        )
        if post.channel_id is None or post.message_ts is None:
            return BeatOutcome(
                flat.act.key,
                beat.key,
                beat.type,
                "skipped",
                post.skip_reason or "could not post",
                channel_id=post.channel_id,
            )

        state.posted_refs[beat.key] = PostedRef(channel_id=post.channel_id, message_ts=post.message_ts)
        item_ids: tuple[str, ...] = ()
        if beat.type == BeatType.TRACK:
            before_ids = {item.id for item in self.db.list_items()}
            self.handle_message_fn(
                event={
                    "channel": post.channel_id,
                    "user": self.settings.demo_user_id,
                    "ts": post.message_ts,
                    "text": beat.text,
                },
                client=self.client,
                logger=self.logger,
                db=self.db,
                registry=self.registry,
                default_timezone=self.settings.default_timezone,
                chat_json_fn=self.chat_json_fn,
                user_client=user_client,
                integration_settings=integration_settings,
                verification_chat_json_fn=self.chat_json_fn,
                contradiction_chat_json_fn=self.chat_json_fn,
                force=True,
            )
            item_ids = self._tracked_item_ids(post.channel_id, post.message_ts, before_ids)
            state.item_refs[beat.key] = item_ids

        message = "posted"
        if beat.type == BeatType.TRACK:
            message = f"tracked {len(item_ids)} item(s)"
        if post.fallback_from:
            message = f"{message}; fallback from {post.fallback_from}"
        return BeatOutcome(
            flat.act.key,
            beat.key,
            beat.type,
            "succeeded",
            message,
            channel_id=post.channel_id,
            message_ts=post.message_ts,
            item_ids=item_ids,
        )

    def _post_with_fallback(self, beat: Beat, *, resolved: ResolvedChannel, state: PlaybackState) -> _PostResult:
        post = self._post_message(resolved.channel_id, beat, state)
        if post.message_ts:
            return post
        ledger = self.settings.ledger_channel.strip()
        if ledger and ledger != resolved.channel_id and self._channel_exists(ledger):
            fallback = self._post_message(ledger, beat, state)
            if fallback.message_ts:
                return _PostResult(channel_id=ledger, message_ts=fallback.message_ts, fallback_from=resolved.channel_id)
        return _PostResult(
            channel_id=None,
            message_ts=None,
            fallback_from=resolved.channel_id,
            skip_reason=post.skip_reason or f"could not post to {resolved.channel_id}",
        )

    def _post_message(self, channel_id: str, beat: Beat, state: PlaybackState) -> _PostResult:
        persona = self.script.personas[beat.persona or ""]
        if state.customize_supported is not False:
            response, error = _call_slack(
                self.client.chat_postMessage,
                logger=self.logger,
                channel=channel_id,
                text=beat.text,
                username=persona.username,
                icon_emoji=persona.icon_emoji,
            )
            if response is not None:
                return _PostResult(channel_id=channel_id, message_ts=_response_ts(response))
            if error in CUSTOMIZE_ERRORS:
                state.customize_supported = False
                self.print(f"  persona fallback: Slack customize unavailable ({error})")
            elif error == "not_in_channel":
                return _PostResult(channel_id=None, message_ts=None, skip_reason="bot is not in channel")
            else:
                return _PostResult(channel_id=None, message_ts=None, skip_reason=error or "post failed")

        fallback_text = f"*{persona.username}:* {beat.text}"
        response, error = _call_slack(
            self.client.chat_postMessage,
            logger=self.logger,
            channel=channel_id,
            text=fallback_text,
        )
        if response is not None:
            return _PostResult(channel_id=channel_id, message_ts=_response_ts(response))
        if error == "not_in_channel":
            return _PostResult(channel_id=None, message_ts=None, skip_reason="bot is not in channel")
        return _PostResult(channel_id=None, message_ts=None, skip_reason=error or "post failed")

    def _tracked_item_ids(self, channel_id: str, message_ts: str, before_ids: set[str]) -> tuple[str, ...]:
        source_items = self.db.items_for_source_message(channel_id, message_ts)
        if source_items:
            return tuple(item.id for item in source_items)
        after_ids = {item.id for item in self.db.list_items()}
        return tuple(sorted(after_ids - before_ids))

    def _play_escalate_beat(self, flat: _FlatBeat, *, state: PlaybackState) -> BeatOutcome:
        beat = flat.beat
        item = self._item_for_ref(beat.ref, state)
        if item is None:
            return BeatOutcome(flat.act.key, beat.key, beat.type, "skipped", f"no tracked item for ref {beat.ref}")
        updated = self._make_escalation_item(item, beat)
        self.db.update_item(updated)
        self.escalation_fn(self.client, updated, beat.tier, self.registry, self.logger)
        now = self.now_fn().astimezone(UTC).isoformat()
        updated = updated.model_copy(
            update={
                "last_tier": beat.tier,
                "last_pinged_at": now,
                "updated_at": now,
            }
        )
        self.db.update_item(updated)
        update_item_card(self.client, self.logger, updated)
        return BeatOutcome(
            flat.act.key,
            beat.key,
            beat.type,
            "succeeded",
            f"fired {beat.tier.value}",
            item_ids=(updated.id,),
        )

    def _make_escalation_item(self, item: Item, beat: Beat) -> Item:
        if not beat.set_due_past:
            return item
        past = (self.now_fn().astimezone(UTC).date() - timedelta(days=1)).isoformat()
        updates: dict[str, Any] = {"updated_at": self.now_fn().astimezone(UTC).isoformat()}
        if item.needed_by:
            updates["needed_by"] = past
        else:
            updates["due_date"] = past
        return item.model_copy(update=updates)

    def _play_react_beat(self, flat: _FlatBeat, *, state: PlaybackState) -> BeatOutcome:
        beat = flat.beat
        posted = state.posted_refs.get(beat.ref or "")
        if posted is None:
            return BeatOutcome(flat.act.key, beat.key, beat.type, "skipped", f"no posted message for ref {beat.ref}")

        response, error = _call_slack(
            self.client.reactions_add,
            logger=self.logger,
            channel=posted.channel_id,
            timestamp=posted.message_ts,
            name=beat.reaction,
        )
        visible = response is not None
        if error == "missing_scope":
            self.print(f"  visible reaction skipped: missing reactions:write for {beat.key}")
        elif error and response is None:
            self.print(f"  visible reaction skipped: {error}")

        self.reaction_handler(
            event={
                "reaction": beat.reaction,
                "item": {
                    "type": "message",
                    "channel": posted.channel_id,
                    "ts": posted.message_ts,
                },
                "user": self.settings.demo_user_id,
            },
            client=self.client,
            logger=self.logger,
            db=self.db,
            registry=self.registry,
        )
        message = "reacted and completed" if visible else "completed without visible reaction"
        return BeatOutcome(
            flat.act.key,
            beat.key,
            beat.type,
            "succeeded",
            message,
            channel_id=posted.channel_id,
            message_ts=posted.message_ts,
        )

    def _item_for_ref(self, ref: str | None, state: PlaybackState) -> Item | None:
        if not ref:
            return None
        for item_id in state.item_refs.get(ref, ()):
            item = self.db.get_item(item_id)
            if item is not None:
                return item
        return None

    def _sleep_for(self, beat: Beat, options: PlaybackOptions) -> None:
        delay = beat.delay if beat.delay is not None else DEFAULT_DELAYS[beat.type]
        actual = delay * options.speed_multiplier
        if actual > 0:
            self.sleeper(actual)

    def _print_beat_start(
        self,
        index: int,
        total: int,
        flat: _FlatBeat,
        channel_map: dict[str, ResolvedChannel],
    ) -> None:
        beat = flat.beat
        channel = beat.channel or "-"
        resolved = channel_map.get(channel)
        channel_label = resolved.channel_id if resolved and resolved.channel_id else channel
        self.print(
            f"[{index}/{total}] {flat.act.key}/{beat.key} "
            f"{beat.type.value} #{channel_label} as {self._persona_name(beat)}"
        )

    def _persona_name(self, beat: Beat) -> str:
        if not beat.persona:
            return "-"
        persona = self.script.personas.get(beat.persona)
        return persona.username if persona is not None else beat.persona

    def _print_summary(self, outcomes: tuple[BeatOutcome, ...]) -> None:
        result = PlaybackResult(outcomes=outcomes)
        self.print(
            f"Demo playback summary: succeeded={result.succeeded} "
            f"failed={result.failed} skipped={result.skipped}"
        )
        failures = [outcome for outcome in outcomes if outcome.status == "failed"]
        if failures:
            self.print("Failures:")
            for outcome in failures:
                self.print(f"- {outcome.beat_key}: {outcome.message}")


def _fire_existing_tier(client, item: Item, tier: EscalationTier, registry: TeamRegistry, logger) -> None:
    if tier == EscalationTier.URGENT:
        escalation.force_urgent(client, item, registry, logger)
        return
    escalation._fire_tier(client, item, tier, registry, logger)


def _flatten(script: DemoScript) -> list[_FlatBeat]:
    return [_FlatBeat(act=act, beat=beat) for act in script.acts for beat in act.beats]


def _select_beats(flat_beats: list[_FlatBeat], options: PlaybackOptions) -> list[_FlatBeat]:
    selected = flat_beats
    if options.act:
        selected = [flat for flat in selected if flat.act.key == options.act]
    if options.beat:
        selected = [flat for flat in selected if flat.beat.key == options.beat]
    if options.from_key:
        selected = _slice_from(selected, options.from_key)
    if options.to_key:
        selected = _slice_to(selected, options.to_key)
    return selected


def _slice_from(flat_beats: list[_FlatBeat], key: str) -> list[_FlatBeat]:
    for index, flat in enumerate(flat_beats):
        if flat.beat.key == key:
            return flat_beats[index:]
    return []


def _slice_to(flat_beats: list[_FlatBeat], key: str) -> list[_FlatBeat]:
    for index, flat in enumerate(flat_beats):
        if flat.beat.key == key:
            return flat_beats[: index + 1]
    return flat_beats


def _configured_channel_map(settings: Settings, override: str | None) -> dict[str, str]:
    configured = _parse_channel_map(override or settings.demo_channel_map_json)
    fallback = {
        "deal": settings.demo_deal_channel,
        "backend": settings.demo_backend_channel,
        "marketing": settings.demo_marketing_channel,
    }
    for key, value in fallback.items():
        if value and key not in configured:
            configured[key] = value
    return configured


def _parse_channel_map(raw: str | None) -> dict[str, str]:
    if not raw:
        return {}
    value = raw.strip()
    if not value:
        return {}
    path = Path(value)
    if path.exists():
        payload = path.read_text(encoding="utf-8")
    else:
        payload = value
    parsed = json.loads(payload)
    if not isinstance(parsed, dict):
        raise ValueError("channel map must be a JSON object")
    return {str(key): str(channel_id) for key, channel_id in parsed.items() if str(channel_id).strip()}


def _call_slack(call, *, logger, **kwargs) -> tuple[Any | None, str | None]:
    try:
        response = call(**kwargs)
    except SlackApiError as exc:
        error = _response_error(exc.response)
        logger.error("Slack API error error=%s response=%s", error, _response_body(exc.response))
        return None, error
    except Exception as exc:
        if is_timeout_error(exc):
            logger.error("Slack call timed out error=%s", exc)
            return None, "timeout"
        logger.error("Slack call failed error=%s", exc)
        return None, str(exc)
    error = _response_error(response)
    ok = _response_get(response, "ok")
    if ok is False or error:
        logger.error("Slack API error error=%s response=%s", error, _response_body(response))
        return None, error
    return response, None


def _response_error(response: Any) -> str | None:
    if response is None:
        return None
    data = getattr(response, "data", None)
    if isinstance(data, dict):
        value = data.get("error")
        return str(value) if value else None
    if isinstance(response, dict):
        value = response.get("error")
        return str(value) if value else None
    try:
        value = response.get("error")
    except AttributeError:
        return None
    return str(value) if value else None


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


def _response_body(response: Any) -> Any:
    if response is None:
        return None
    data = getattr(response, "data", None)
    if data is not None:
        return data
    return response


def _response_ts(response: Any) -> str | None:
    value = _response_get(response, "ts")
    if value:
        return str(value)
    message = _response_get(response, "message")
    if isinstance(message, dict):
        value = message.get("ts")
        return str(value) if value else None
    return None
