from __future__ import annotations

import socket
import time
import urllib.error
from dataclasses import dataclass
from typing import Any, Callable

from slack_sdk.errors import SlackApiError

from core.contradiction import ContradictionResult
from core.dependency import DependencyResult
from core.mutes import is_channel_muted, is_item_muted
from models.item import Confidence, Item, ItemKind, RiskLevel, Surface
from models.team import Team
from slack.cards import (
    build_contradiction_card,
    build_dependency_ack_card,
    build_dependency_owner_question_card,
    build_dependency_team_card,
    contradiction_fallback_text,
    dependency_ack_text,
)


CONVERSATION_INFO_TTL_SECONDS = 300
_CONVERSATION_INFO_CACHE: dict[str, tuple[float, dict[str, Any]]] = {}
USER_INFO_TTL_SECONDS = 300
_USER_INFO_CACHE: dict[str, tuple[float, dict[str, Any]]] = {}
LOW_CONFIDENCE_VALUES = {
    Confidence.POSSIBLE,
    Confidence.UNSUPPORTED_CLAIM,
    Confidence.CONFLICTING_EVIDENCE,
    Confidence.NEEDS_HUMAN_REVIEW,
}


@dataclass(frozen=True)
class RouteDecision:
    surface: Surface
    channel_id: str
    user_id: str | None = None
    thread_ts: str | None = None
    minimal_content: bool = False


def clear_conversation_info_cache() -> None:
    _CONVERSATION_INFO_CACHE.clear()


def clear_user_info_cache() -> None:
    _USER_INFO_CACHE.clear()


def _response_error(response: Any) -> str | None:
    if response is None:
        return None
    if isinstance(response, dict):
        value = response.get("error")
        return str(value) if value else None
    try:
        value = response.get("error")
    except AttributeError:
        return None
    return str(value) if value else None


def _response_status(response: Any) -> int | None:
    value = getattr(response, "status_code", None)
    if isinstance(value, int):
        return value
    if isinstance(response, dict):
        raw = response.get("status_code")
        return raw if isinstance(raw, int) else None
    return None


def _response_retry_after(response: Any) -> float | None:
    headers = getattr(response, "headers", None)
    if headers is None and isinstance(response, dict):
        headers = response.get("headers")
    if not headers:
        return None
    value = headers.get("Retry-After") or headers.get("retry-after")
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _response_body(response: Any) -> Any:
    if response is None:
        return None
    data = getattr(response, "data", None)
    if data is not None:
        return data
    return response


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


def is_timeout_error(exc: BaseException) -> bool:
    if isinstance(exc, TimeoutError | socket.timeout):
        return True
    if isinstance(exc, urllib.error.URLError):
        reason = getattr(exc, "reason", None)
        if isinstance(reason, TimeoutError | socket.timeout):
            return True
    class_name = exc.__class__.__name__.casefold()
    message = str(exc).casefold()
    return "timeout" in class_name or "timed out" in message


def slack_api_call(
    call: Callable[..., Any],
    logger,
    *args,
    sleep: Callable[[float], None] = time.sleep,
    max_retries: int = 3,
    **kwargs,
) -> Any | None:
    for attempt in range(max_retries):
        try:
            response = call(*args, **kwargs)
            if isinstance(response, dict) and response.get("ok") is False:
                logger.warning("Slack call returned error=%s", response.get("error"))
                return None
            return response
        except SlackApiError as exc:
            error = _response_error(exc.response)
            status = _response_status(exc.response)
            response_body = getattr(exc.response, "data", None)
            if response_body is None:
                response_body = str(exc.response)
            if error == "not_in_channel":
                logger.error("Slack API error error=%s response=%s", error, response_body)
                return None
            if status == 429:
                delay = _response_retry_after(exc.response) or 1.0
                if attempt < max_retries - 1:
                    sleep(delay)
                    continue
            if status is not None and 500 <= status <= 599 and attempt < max_retries - 1:
                sleep(0.5 * (2**attempt))
                continue
            logger.error(
                "Slack API error error=%s status=%s response=%s",
                error,
                status,
                response_body,
            )
            return None
        except Exception as exc:
            if is_timeout_error(exc):
                logger.error("Slack call timed out error=%s", exc)
                return None
            error = _response_error(getattr(exc, "response", None))
            if error == "not_in_channel":
                logger.warning("Slack call failed: not_in_channel")
            else:
                logger.warning("Slack call failed: %s", exc)
            return None
    return None


def get_conversation_info(client, channel_id: str, logger, *, now: float | None = None) -> dict[str, Any] | None:
    current = time.monotonic() if now is None else now
    cached = _CONVERSATION_INFO_CACHE.get(channel_id)
    if cached and current - cached[0] < CONVERSATION_INFO_TTL_SECONDS:
        return cached[1]

    response = slack_api_call(client.conversations_info, logger, channel=channel_id)
    if response is None:
        return None
    channel = response.get("channel", response)
    if isinstance(channel, dict):
        _CONVERSATION_INFO_CACHE[channel_id] = (current, channel)
        return channel
    return None


def get_user_info(client, user_id: str, logger, *, now: float | None = None) -> dict[str, Any] | None:
    current = time.monotonic() if now is None else now
    cached = _USER_INFO_CACHE.get(user_id)
    if cached and current - cached[0] < USER_INFO_TTL_SECONDS:
        return cached[1]

    response = slack_api_call(client.users_info, logger, user=user_id)
    if response is None:
        return None
    user = response.get("user", response)
    if isinstance(user, dict):
        _USER_INFO_CACHE[user_id] = (current, user)
        return user
    return None


def get_user_timezone(client, user_id: str, default_timezone: str, logger) -> str:
    info = get_user_info(client, user_id, logger)
    if info is not None:
        value = info.get("tz")
        if isinstance(value, str) and value.strip():
            return value.strip()
    return default_timezone


def is_private_channel(client, channel_id: str, logger) -> bool:
    info = get_conversation_info(client, channel_id, logger)
    return bool(info and info.get("is_private"))


def recipient_is_member(client, source_channel_id: str, user_id: str, logger) -> bool:
    response = slack_api_call(client.conversations_members, logger, channel=source_channel_id)
    if response is None:
        return False
    return user_id in response.get("members", [])


def should_use_minimal_content(
    *,
    client,
    source_channel_id: str,
    recipient_user_id: str | None,
    logger,
    membership_guaranteed: bool,
) -> bool:
    if membership_guaranteed or recipient_user_id is None:
        return False
    if not is_private_channel(client, source_channel_id, logger):
        return False
    return not recipient_is_member(client, source_channel_id, recipient_user_id, logger)


def decide_surface_and_recipients(item: Item, event: dict, db=None) -> RouteDecision | None:
    if _muted_item(db, item):
        return None

    if item.confidence in LOW_CONFIDENCE_VALUES:
        return RouteDecision(
            surface=Surface.EPHEMERAL,
            channel_id=item.source_channel_id,
            user_id=item.author_user_id,
            minimal_content=False,
        )

    if item.kind not in {ItemKind.COMMITMENT, ItemKind.DECISION}:
        return None

    channel_id = item.source_channel_id
    thread_ts = event.get("thread_ts") or event.get("ts") or item.source_message_ts
    if item.risk_level == RiskLevel.LOW:
        return RouteDecision(
            surface=Surface.EPHEMERAL,
            channel_id=channel_id,
            user_id=item.author_user_id,
            minimal_content=False,
        )

    return RouteDecision(
        surface=Surface.THREAD_REPLY,
        channel_id=channel_id,
        thread_ts=thread_ts,
        minimal_content=False,
    )


def post_route(
    client,
    route: RouteDecision,
    card: dict,
    fallback_text: str,
    logger,
    *,
    db=None,
    item: Item | None = None,
) -> Any | None:
    if item is not None and _muted_item(db, item):
        _log_route_suppressed(logger, item_id=item.id, target_channel_id=route.channel_id)
        return None
    if _muted_channel(db, route.channel_id):
        _log_route_suppressed(
            logger,
            item_id=item.id if item is not None else "unknown",
            target_channel_id=route.channel_id,
        )
        return None

    if route.surface == Surface.EPHEMERAL:
        if route.user_id is None:
            logger.warning("Cannot post ephemeral route without user_id")
            return
        return slack_api_call(
            client.chat_postEphemeral,
            logger,
            channel=route.channel_id,
            user=route.user_id,
            text=fallback_text,
            blocks=card["blocks"],
        )

    if route.surface == Surface.THREAD_REPLY:
        return slack_api_call(
            client.chat_postMessage,
            logger,
            channel=route.channel_id,
            thread_ts=route.thread_ts,
            text=fallback_text,
            blocks=card["blocks"],
        )
    if route.surface == Surface.DM:
        if route.user_id is None:
            logger.warning("Cannot post DM route without user_id")
            return None
        return post_dm(client, route.user_id, card, fallback_text, logger)
    return None


def post_dependency_unresolved(client, item: Item, event: dict, logger, db=None) -> None:
    if _muted_item(db, item):
        _log_route_suppressed(logger, item_id=item.id, target_channel_id=item.source_channel_id)
        return
    route = RouteDecision(
        surface=Surface.THREAD_REPLY,
        channel_id=item.source_channel_id,
        thread_ts=event.get("thread_ts") or event.get("ts") or item.source_message_ts,
    )
    card = build_dependency_owner_question_card(item)
    post_route(
        client,
        route,
        card,
        f"Sync found a dependency, but I’m not sure which team owns {item.needs_team or 'the requested team'}.",
        logger,
        db=db,
        item=item,
    )


def post_dependency_routes(client, result: DependencyResult, event: dict, logger, db=None) -> None:
    if result.handoff_item is None or result.team is None:
        post_dependency_unresolved(client, result.requester_item, event, logger, db=db)
        return

    requester = result.requester_item
    handoff = result.handoff_item
    if _muted_item(db, requester):
        _log_route_suppressed(logger, item_id=requester.id, target_channel_id=requester.source_channel_id)
        return
    source_route = RouteDecision(
        surface=Surface.THREAD_REPLY,
        channel_id=requester.source_channel_id,
        thread_ts=event.get("thread_ts") or event.get("ts") or requester.source_message_ts,
    )
    ack_card = build_dependency_ack_card(requester, team=result.team)
    post_route(
        client,
        source_route,
        ack_card,
        dependency_ack_text(requester),
        logger,
        db=db,
        item=requester,
    )

    target_channel = _primary_team_channel(result.team)
    if _muted_item(db, handoff) or (target_channel is not None and _muted_channel(db, target_channel)):
        _log_route_suppressed(
            logger,
            item_id=handoff.id,
            target_channel_id=target_channel or "none",
        )
        return
    minimal = False
    if target_channel and target_channel != requester.source_channel_id:
        minimal = should_use_minimal_content(
            client=client,
            source_channel_id=requester.source_channel_id,
            recipient_user_id=result.team.lead_user_id,
            logger=logger,
            membership_guaranteed=False,
        )
    mention = _team_mention(result.team)
    team_card = build_dependency_team_card(
        requester,
        handoff,
        result.team,
        mention=mention,
        minimal_content=minimal,
    )
    text = dependency_ack_text(handoff, minimal_content=minimal)
    post_team_channel_or_fallback(
        client,
        channel_id=target_channel,
        fallback_user_id=result.team.lead_user_id,
        card=team_card,
        text=text,
        logger=logger,
    )


def post_contradiction_routes(client, result: ContradictionResult, event: dict, logger, db=None) -> None:
    newer = result.new_item
    other = result.existing_item
    if _muted_item(db, newer) or _muted_item(db, other):
        _log_route_suppressed(logger, item_id=newer.id, target_channel_id=newer.source_channel_id)
        return
    thread_minimal = _thread_reply_needs_minimal_content(client, newer, other, logger)
    thread_card = build_contradiction_card(
        result.contradiction,
        newer,
        other,
        minimal_content=thread_minimal,
    )
    thread_route = RouteDecision(
        surface=Surface.THREAD_REPLY,
        channel_id=newer.source_channel_id,
        thread_ts=event.get("thread_ts") or event.get("ts") or newer.source_message_ts,
        minimal_content=thread_minimal,
    )
    post_route(
        client,
        thread_route,
        thread_card,
        contradiction_fallback_text(result.contradiction, minimal_content=thread_minimal),
        logger,
        db=db,
        item=newer,
    )

    for owner_id in dict.fromkeys([newer.owner_user_id, other.owner_user_id]):
        minimal = _dm_needs_minimal_content(client, newer, other, owner_id, logger)
        dm_card = build_contradiction_card(
            result.contradiction,
            newer,
            other,
            minimal_content=minimal,
        )
        post_dm(
            client,
            owner_id,
            dm_card,
            contradiction_fallback_text(result.contradiction, minimal_content=minimal),
            logger,
        )


def _muted_item(db, item: Item) -> bool:
    return bool(db is not None and is_item_muted(db, item))


def _muted_channel(db, channel_id: str | None) -> bool:
    return bool(db is not None and channel_id and is_channel_muted(db, channel_id))


def _log_route_suppressed(logger, *, item_id: str, target_channel_id: str) -> None:
    info = getattr(logger, "info", None)
    if callable(info):
        info("Route suppressed by mute item_id=%s target_channel=%s", item_id, target_channel_id)


def post_dm(client, user_id: str, card: dict, text: str, logger) -> Any | None:
    response = slack_api_call(client.conversations_open, logger, users=user_id)
    channel = _response_get(response, "channel")
    channel_id = channel.get("id") if isinstance(channel, dict) else None
    if not channel_id:
        logger.error("Cannot open DM for user_id=%s response=%s", user_id, _response_body(response))
        return None
    return slack_api_call(
        client.chat_postMessage,
        logger,
        channel=channel_id,
        text=text,
        blocks=card["blocks"],
    )


def post_team_channel_or_fallback(
    client,
    *,
    channel_id: str | None,
    fallback_user_id: str,
    card: dict,
    text: str,
    logger,
) -> Any | None:
    if not channel_id:
        fallback_text = f"{text}\n\nNo team channel is set yet. Invite Sync to the right channel when ready."
        return post_dm(client, fallback_user_id, card, fallback_text, logger)

    response, error = _chat_post_message_with_error(
        client,
        logger,
        channel=channel_id,
        text=text,
        blocks=card["blocks"],
    )
    if error == "not_in_channel":
        channel_label = _channel_label(client, channel_id, logger)
        fallback_text = f"{text}\n\nInvite Sync to {channel_label} so I can post there next time."
        return post_dm(client, fallback_user_id, card, fallback_text, logger)
    if error:
        logger.error("Team-channel post failed channel=%s error=%s", channel_id, error)
        return None
    return response


def _chat_post_message_with_error(client, logger, **kwargs) -> tuple[Any | None, str | None]:
    try:
        response = client.chat_postMessage(**kwargs)
    except SlackApiError as exc:
        error = _response_error(exc.response)
        logger.error("Slack API error error=%s response=%s", error, _response_body(exc.response))
        return None, error
    except Exception as exc:
        if is_timeout_error(exc):
            logger.error("Slack post timed out error=%s", exc)
            return None, None
        logger.error("Slack post failed: %s", exc)
        return None, None
    error = _response_error(response)
    ok = _response_get(response, "ok")
    if ok is False or error:
        logger.error("Slack API error error=%s response=%s", error, _response_body(response))
        return None, error
    return response, None


def _primary_team_channel(team: Team) -> str | None:
    return team.channel_ids[0] if team.channel_ids else None


def _team_mention(team: Team) -> str:
    if team.user_group_id:
        return f"<!subteam^{team.user_group_id}>"
    return f"<@{team.lead_user_id}>"


def _channel_label(client, channel_id: str, logger) -> str:
    info = get_conversation_info(client, channel_id, logger)
    if info and info.get("name"):
        return f"#{info['name']}"
    return f"#{channel_id}"


def _thread_reply_needs_minimal_content(client, source_item: Item, other_item: Item, logger) -> bool:
    if source_item.source_channel_id == other_item.source_channel_id:
        return False
    return is_private_channel(client, other_item.source_channel_id, logger)


def _dm_needs_minimal_content(client, item_a: Item, item_b: Item, owner_id: str, logger) -> bool:
    return should_use_minimal_content(
        client=client,
        source_channel_id=item_a.source_channel_id,
        recipient_user_id=owner_id,
        logger=logger,
        membership_guaranteed=False,
    ) or should_use_minimal_content(
        client=client,
        source_channel_id=item_b.source_channel_id,
        recipient_user_id=owner_id,
        logger=logger,
        membership_guaranteed=False,
    )
