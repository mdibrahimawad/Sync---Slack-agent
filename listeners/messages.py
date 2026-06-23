from __future__ import annotations

import queue
import threading
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Callable

from slack_bolt import App

from config import Settings
from core.audit import record_audit
from core.company_context import render_detector_company_context
from core.contradiction import ContradictionSchema, find_and_record_contradictions
from core.dedupe import dedupe_or_prepare_create, merge_item
from core.dependency import process_dependency
from core.detector import DetectSchema, DetectedItem, DetectorContext, detect_items
from core.prefilter import looks_relevant
from core.redaction import redact_text
from core.router import (
    decide_surface_and_recipients,
    get_conversation_info,
    get_user_timezone,
    post_contradiction_routes,
    post_dependency_routes,
    post_route,
    slack_api_call,
)
from core.team_registry import TeamRegistry
from core.verifier import IntegrationSettings, VerifySchema, verify_item
from integrations.canvas import update_ledger
from integrations.slack_client import create_slack_web_client
from llm import chat_json
from models.item import Item, Status
from slack.cards import build_detection_card, fallback_text
from store.db import SyncDB


IGNORED_SUBTYPES = {
    "bot_message",
    "channel_join",
    "channel_leave",
    "channel_topic",
    "channel_purpose",
    "channel_name",
    "thread_broadcast",
}
_LLM_JOB_QUEUE: queue.Queue[tuple[str, Callable[[], None]]] = queue.Queue()
_LLM_WORKER_LOCK = threading.Lock()
_LLM_WORKER_STARTED = False
MESSAGE_PROCESSING_TIMEOUT_SECONDS = 90


class MessageJobTimeoutError(TimeoutError):
    pass


@dataclass(frozen=True)
class ProcessedDetection:
    detected: DetectedItem
    item: Item
    route: Any | None
    post_response: Any | None
    merged: bool = False


def _no_verification_llm(_prompt: str, _schema_model: type[VerifySchema]) -> None:
    return None


def _no_contradiction_llm(_prompt: str, _schema_model: type[ContradictionSchema]) -> None:
    return None


def _ensure_llm_worker(logger) -> None:
    global _LLM_WORKER_STARTED
    with _LLM_WORKER_LOCK:
        if _LLM_WORKER_STARTED:
            return

        def worker() -> None:
            while True:
                description, job = _LLM_JOB_QUEUE.get()
                started = time.monotonic()
                logger.info(
                    "Background worker picked up message job %s queue_size=%s",
                    description,
                    _LLM_JOB_QUEUE.qsize(),
                )
                try:
                    _run_message_job_with_timeout(job)
                except MessageJobTimeoutError:
                    logger.error(
                        "Background message job timed out %s timeout_seconds=%s queue_size=%s",
                        description,
                        MESSAGE_PROCESSING_TIMEOUT_SECONDS,
                        _LLM_JOB_QUEUE.qsize(),
                    )
                except Exception as exc:
                    logger.exception("Background LLM job failed %s: %s", description, exc)
                finally:
                    elapsed_ms = int((time.monotonic() - started) * 1000)
                    logger.info(
                        "Background worker finished message job %s elapsed_ms=%s queue_size=%s",
                        description,
                        elapsed_ms,
                        _LLM_JOB_QUEUE.qsize(),
                    )
                    _LLM_JOB_QUEUE.task_done()

        threading.Thread(target=worker, name="sync-llm-worker", daemon=True).start()
        _LLM_WORKER_STARTED = True


def _enqueue_llm_job(job: Callable[[], None], logger, *, description: str = "message") -> None:
    _ensure_llm_worker(logger)
    _LLM_JOB_QUEUE.put((description, job))


def enqueue_llm_job(job: Callable[[], None], logger, *, description: str = "message") -> None:
    _enqueue_llm_job(job, logger, description=description)


def _run_message_job_with_timeout(job: Callable[[], None]) -> None:
    errors: list[BaseException] = []

    def target() -> None:
        try:
            job()
        except BaseException as exc:
            errors.append(exc)

    thread = threading.Thread(target=target, name="sync-message-job", daemon=True)
    thread.start()
    thread.join(MESSAGE_PROCESSING_TIMEOUT_SECONDS)
    if thread.is_alive():
        raise MessageJobTimeoutError
    if errors:
        raise errors[0]


def _message_datetime_iso(ts: str | None) -> str:
    if ts:
        try:
            return datetime.fromtimestamp(float(ts), UTC).isoformat()
        except ValueError:
            pass
    return datetime.now(UTC).isoformat()


def _safe_permalink(client, channel: str | None, ts: str | None, logger) -> str:
    if not channel or not ts:
        return ""
    response = slack_api_call(client.chat_getPermalink, logger, channel=channel, message_ts=ts)
    if response is not None:
        return response.get("permalink", "")
    return ""


def _safe_author_tz(client, user_id: str | None, default_timezone: str, logger) -> str:
    if not user_id:
        return default_timezone
    return get_user_timezone(client, user_id, default_timezone, logger)


def _safe_channel_name(client, channel: str | None, logger) -> str:
    if not channel:
        return ""
    info = get_conversation_info(client, channel, logger)
    if info is not None:
        return info.get("name") or channel
    return channel


def _detector_context(
    event: dict,
    client,
    registry: TeamRegistry,
    default_timezone: str,
    logger,
    *,
    db: SyncDB | None = None,
    thread_context_limit: int = 0,
) -> DetectorContext:
    channel = event.get("channel") or ""
    ts = event.get("ts") or event.get("event_ts") or ""
    author_user_id = event.get("user") or ""
    return DetectorContext(
        message_datetime_iso=_message_datetime_iso(ts),
        author_tz=_safe_author_tz(client, author_user_id, default_timezone, logger),
        channel_name=_safe_channel_name(client, channel, logger),
        channel_id=channel,
        known_team_names=[team.name for team in registry.all_teams()],
        author_user_id=author_user_id,
        source_message_ts=ts,
        thread_ts=event.get("thread_ts"),
        source_permalink=_safe_permalink(client, channel, ts, logger),
        thread_context=_safe_thread_context(client, event, logger, limit=thread_context_limit),
        company_context=render_detector_company_context(db) if db is not None else "",
    )


def _safe_thread_context(client, event: dict, logger, *, limit: int) -> str:
    if limit <= 0:
        return ""
    channel = event.get("channel")
    thread_ts = event.get("thread_ts")
    ts = event.get("ts") or event.get("event_ts")
    if not channel or not thread_ts or not ts or thread_ts == ts:
        return ""
    response = slack_api_call(client.conversations_replies, logger, channel=channel, ts=thread_ts, limit=limit)
    messages = response.get("messages", []) if isinstance(response, dict) else []
    if not isinstance(messages, list):
        return ""
    try:
        current_ts = float(ts)
    except (TypeError, ValueError):
        current_ts = None
    lines = []
    for message in messages:
        if not isinstance(message, dict):
            continue
        message_ts = str(message.get("ts") or "")
        if message_ts == str(ts) or message.get("bot_id"):
            continue
        if current_ts is not None:
            try:
                if float(message_ts) > current_ts:
                    continue
            except ValueError:
                pass
        text = redact_text(message.get("text") or "")
        if text:
            lines.append(f"- user={message.get('user') or 'unknown'} ts={message_ts}: {text}")
    return "\n".join(lines[-limit:])


def update_item_card(client, logger, item: Item, *, transient_evidence=None) -> bool:
    if not item.card_channel_id or not item.card_message_ts:
        logger.info("Skipping item card update item_id=%s reason=no_card_ref", item.id)
        return False
    card = build_detection_card(
        item,
        minimal_content=False,
        transient_evidence=transient_evidence,
        include_actions=True,
    )
    response = slack_api_call(
        client.chat_update,
        logger,
        channel=item.card_channel_id,
        ts=item.card_message_ts,
        text=fallback_text(item, minimal_content=False),
        blocks=card["blocks"],
    )
    if response is None:
        logger.error(
            "Stored card update failed item_id=%s channel=%s ts=%s",
            item.id,
            item.card_channel_id,
            item.card_message_ts,
        )
        return False
    return True


def _record_card_ref(
    *,
    db: SyncDB,
    item: Item,
    route,
    post_response,
    logger,
) -> Item:
    if route is None or route.surface.value != "thread_reply":
        return item
    message_ts = _post_response_ts(post_response)
    if not message_ts:
        return item
    try:
        db.set_item_card_ref(item.id, route.channel_id, message_ts)
    except Exception as exc:
        logger.error("Failed to record card ref item_id=%s error=%s", item.id, exc)
        return item
    return item.model_copy(update={"card_channel_id": route.channel_id, "card_message_ts": message_ts})


def _cancel_item(item: Item) -> Item:
    return item.model_copy(
        update={
            "status": Status.CANCELLED,
            "updated_at": datetime.now(UTC).isoformat(),
        }
    )


def handle_message(
    *,
    event: dict,
    client,
    logger,
    db: SyncDB,
    registry: TeamRegistry,
    default_timezone: str,
    chat_json_fn: Callable[[str, type[DetectSchema]], object] = chat_json,
    user_client=None,
    integration_settings: IntegrationSettings | None = None,
    verification_chat_json_fn: Callable[[str, type[VerifySchema]], object] = _no_verification_llm,
    contradiction_chat_json_fn: Callable[[str, type[ContradictionSchema]], object] = _no_contradiction_llm,
    verify_item_fn=verify_item,
    force: bool = False,
    bot_user_id: str | None = None,
    thread_context_limit: int = 0,
) -> None:
    subtype = event.get("subtype")
    channel = event.get("channel")
    ts = event.get("ts") or event.get("event_ts")

    if subtype == "message_changed":
        _handle_message_changed(
            event=event,
            client=client,
            logger=logger,
            db=db,
            registry=registry,
            default_timezone=default_timezone,
            chat_json_fn=chat_json_fn,
            user_client=user_client,
            integration_settings=integration_settings,
            verification_chat_json_fn=verification_chat_json_fn,
            contradiction_chat_json_fn=contradiction_chat_json_fn,
            verify_item_fn=verify_item_fn,
        )
        return
    if subtype == "message_deleted":
        _handle_message_deleted(event=event, client=client, logger=logger, db=db)
        return

    if event.get("bot_id") or (bot_user_id and event.get("user") == bot_user_id) or subtype in IGNORED_SUBTYPES:
        logger.debug(
            "Ignored message event channel=%s ts=%s subtype=%s bot=%s",
            channel,
            ts,
            subtype,
            bool(event.get("bot_id") or (bot_user_id and event.get("user") == bot_user_id)),
        )
        return

    if not registry.is_monitored(channel):
        logger.debug("Ignored unmonitored message event channel=%s ts=%s", channel, ts)
        return

    raw_text = event.get("text") or ""
    if not raw_text:
        logger.debug("Ignored file-only message channel=%s ts=%s", channel, ts)
        return
    text = redact_text(raw_text)

    logger.info(
        "Received message event channel=%s user=%s ts=%s thread_ts=%s text_chars=%s",
        channel,
        event.get("user"),
        ts,
        event.get("thread_ts"),
        min(len(text), 4000),
    )

    if not force and not looks_relevant(text):
        logger.debug("Ignored irrelevant message channel=%s ts=%s", channel, ts)
        return

    ctx = _detector_context(
        event,
        client,
        registry,
        default_timezone,
        logger,
        db=db,
        thread_context_limit=thread_context_limit,
    )
    detected_items = detect_items(text, ctx, registry=registry, chat_json_fn=chat_json_fn)
    _process_detected_items(
        detected_items=detected_items,
        event=event,
        client=client,
        logger=logger,
        db=db,
        registry=registry,
        user_client=user_client,
        integration_settings=integration_settings,
        verification_chat_json_fn=verification_chat_json_fn,
        contradiction_chat_json_fn=contradiction_chat_json_fn,
        verify_item_fn=verify_item_fn,
    )


def _process_detected_items(
    *,
    detected_items: list[DetectedItem],
    event: dict,
    client,
    logger,
    db: SyncDB,
    registry: TeamRegistry,
    user_client,
    integration_settings: IntegrationSettings | None,
    verification_chat_json_fn: Callable[[str, type[VerifySchema]], object],
    contradiction_chat_json_fn: Callable[[str, type[ContradictionSchema]], object],
    verify_item_fn,
) -> None:
    channel = event.get("channel")
    ts = event.get("ts") or event.get("event_ts")
    processed_items: list[ProcessedDetection] = []
    for detected in detected_items:
        dedupe_result = dedupe_or_prepare_create(detected.item, db=db, logger=logger)
        item = dedupe_result.item
        route = None
        post_response = None
        if dedupe_result.merged:
            db.update_item(item)
            update_item_card(client, logger, item)
        else:
            db.create_item(item)
            record_audit(
                db,
                action="item_flagged",
                actor_user_id=event.get("user"),
                item_id=item.id,
                channel_id=item.source_channel_id,
                detail=f"{item.kind.value} {item.text_excerpt}",
            )
            route = decide_surface_and_recipients(item, event, db=db)
            if route is not None:
                include_actions = route.surface.value == "thread_reply" and not route.minimal_content
                card = build_detection_card(
                    item,
                    minimal_content=route.minimal_content,
                    include_actions=include_actions,
                )
                post_response = post_route(
                    client,
                    route,
                    card,
                    fallback_text(item, minimal_content=route.minimal_content),
                    logger,
                    db=db,
                    item=item,
                )
                item = _record_card_ref(
                    db=db,
                    item=item,
                    route=route,
                    post_response=post_response,
                    logger=logger,
                )
        processed_items.append(
            ProcessedDetection(
                detected=detected,
                item=item,
                route=route,
                post_response=post_response,
                merged=dedupe_result.merged,
            )
        )

    if processed_items:
        update_ledger(client, db, logger)
        logger.info(
            "Persisted detected items channel=%s ts=%s item_ids=%s",
            channel,
            ts,
            ",".join(processed.item.id for processed in processed_items),
        )

    _run_post_detection_steps(
        processed_items=processed_items,
        event=event,
        client=client,
        logger=logger,
        db=db,
        registry=registry,
        user_client=user_client,
        integration_settings=integration_settings,
        verification_chat_json_fn=verification_chat_json_fn,
        contradiction_chat_json_fn=contradiction_chat_json_fn,
        verify_item_fn=verify_item_fn,
    )


def _run_post_detection_steps(
    *,
    processed_items: list[ProcessedDetection],
    event: dict,
    client,
    logger,
    db: SyncDB,
    registry: TeamRegistry,
    user_client,
    integration_settings: IntegrationSettings | None,
    verification_chat_json_fn: Callable[[str, type[VerifySchema]], object],
    contradiction_chat_json_fn: Callable[[str, type[ContradictionSchema]], object],
    verify_item_fn,
) -> None:
    verified_any = False
    active_integration_settings = integration_settings or IntegrationSettings()
    for processed in processed_items:
        if not processed.detected.needs_verification:
            continue
        try:
            result = verify_item_fn(
                processed.item,
                db=db,
                user_client=user_client,
                logger=logger,
                settings=active_integration_settings,
                chat_json_fn=verification_chat_json_fn,
            )
        except Exception as exc:
            logger.warning("Verification failed item_id=%s error=%s", processed.item.id, exc)
            continue

        verdict = result.item.verification.verdict.value if result.item.verification else "none"
        logger.info("Verification completed item_id=%s verdict=%s", result.item.id, verdict)
        db.update_item(result.item)
        record_audit(
            db,
            action="verdict_recorded",
            item_id=result.item.id,
            channel_id=result.item.source_channel_id,
            detail=verdict,
        )
        if result.item.status == Status.COMPLETED and processed.item.status != Status.COMPLETED:
            record_audit(
                db,
                action="completed",
                item_id=result.item.id,
                channel_id=result.item.source_channel_id,
                detail="closed ticket evidence",
            )
        verified_any = True
        _update_posted_card_after_verification(
            client=client,
            logger=logger,
            route=processed.route,
            post_response=processed.post_response,
            item=result.item,
            transient_evidence=result.transient_evidence,
        )

    if verified_any:
        update_ledger(client, db, logger)

    phase8_changed = False
    for processed in processed_items:
        current_item = db.get_item(processed.item.id)
        if current_item is None:
            continue

        dependency_result = process_dependency(current_item, db=db, registry=registry)
        if dependency_result is not None:
            post_dependency_routes(client, dependency_result, event, logger, db=db)
            if dependency_result.handoff_item is not None:
                phase8_changed = True
                current_item = dependency_result.requester_item

        contradiction_results = find_and_record_contradictions(
            current_item,
            db=db,
            logger=logger,
            chat_json_fn=contradiction_chat_json_fn,
        )
        for contradiction_result in contradiction_results:
            post_contradiction_routes(client, contradiction_result, event, logger, db=db)
        if contradiction_results:
            phase8_changed = True

    if phase8_changed:
        update_ledger(client, db, logger)


def _handle_message_changed(
    *,
    event: dict,
    client,
    logger,
    db: SyncDB,
    registry: TeamRegistry,
    default_timezone: str,
    chat_json_fn: Callable[[str, type[DetectSchema]], object],
    user_client,
    integration_settings: IntegrationSettings | None,
    verification_chat_json_fn: Callable[[str, type[VerifySchema]], object],
    contradiction_chat_json_fn: Callable[[str, type[ContradictionSchema]], object],
    verify_item_fn,
) -> None:
    message = event.get("message") if isinstance(event.get("message"), dict) else {}
    previous = event.get("previous_message") if isinstance(event.get("previous_message"), dict) else {}
    channel = event.get("channel") or message.get("channel") or previous.get("channel")
    source_ts = message.get("ts") or previous.get("ts")
    if not channel or not source_ts:
        logger.warning("message_changed missing channel/source_ts")
        return
    if not registry.is_monitored(channel):
        logger.debug("Ignored message_changed for unmonitored channel=%s ts=%s", channel, source_ts)
        return

    existing_items = db.items_for_source_message(str(channel), str(source_ts))
    if not existing_items:
        logger.info("message_changed had no tracked items channel=%s ts=%s", channel, source_ts)
        return

    text = str(message.get("text") or "")
    detection_event = {
        "channel": channel,
        "user": message.get("user") or previous.get("user") or existing_items[0].author_user_id,
        "ts": source_ts,
        "thread_ts": message.get("thread_ts") or previous.get("thread_ts"),
        "text": text,
    }
    detected_items = []
    if text:
        ctx = _detector_context(detection_event, client, registry, default_timezone, logger, db=db)
        detected_items = detect_items(text, ctx, registry=registry, chat_json_fn=chat_json_fn)

    used_existing: set[str] = set()
    matched: list[ProcessedDetection] = []
    unmatched: list[DetectedItem] = []
    for detected in detected_items:
        existing = _match_existing_for_edit(
            existing_items=existing_items,
            used_existing=used_existing,
            incoming=detected.item,
            detected_count=len(detected_items),
            logger=logger,
        )
        if existing is None:
            unmatched.append(detected)
            continue
        used_existing.add(existing.id)
        updated = merge_item(existing, detected.item)
        db.update_item(updated)
        record_audit(
            db,
            action="item_updated_from_edit",
            actor_user_id=message.get("user") or previous.get("user"),
            item_id=updated.id,
            channel_id=updated.source_channel_id,
            detail="message changed",
        )
        update_item_card(client, logger, updated)
        matched.append(
            ProcessedDetection(
                detected=detected,
                item=updated,
                route=None,
                post_response=None,
                merged=True,
            )
        )

    cancelled_any = False
    for item in existing_items:
        if item.id in used_existing:
            continue
        cancelled = _cancel_item(item)
        db.update_item(cancelled)
        record_audit(
            db,
            action="item_cancelled_from_edit",
            actor_user_id=message.get("user") or previous.get("user"),
            item_id=cancelled.id,
            channel_id=cancelled.source_channel_id,
            detail="message edit no longer detected",
        )
        update_item_card(client, logger, cancelled)
        cancelled_any = True

    if matched:
        update_ledger(client, db, logger)
        _run_post_detection_steps(
            processed_items=matched,
            event=detection_event,
            client=client,
            logger=logger,
            db=db,
            registry=registry,
            user_client=user_client,
            integration_settings=integration_settings,
            verification_chat_json_fn=verification_chat_json_fn,
            contradiction_chat_json_fn=contradiction_chat_json_fn,
            verify_item_fn=verify_item_fn,
        )
    if cancelled_any:
        update_ledger(client, db, logger)
    if unmatched:
        _process_detected_items(
            detected_items=unmatched,
            event=detection_event,
            client=client,
            logger=logger,
            db=db,
            registry=registry,
            user_client=user_client,
            integration_settings=integration_settings,
            verification_chat_json_fn=verification_chat_json_fn,
            contradiction_chat_json_fn=contradiction_chat_json_fn,
            verify_item_fn=verify_item_fn,
        )


def _handle_message_deleted(*, event: dict, client, logger, db: SyncDB) -> None:
    channel = event.get("channel")
    deleted_ts = event.get("deleted_ts")
    if not channel or not deleted_ts:
        logger.warning("message_deleted missing channel/deleted_ts")
        return
    items = db.items_for_source_message(str(channel), str(deleted_ts))
    if not items:
        logger.info("message_deleted had no tracked items channel=%s ts=%s", channel, deleted_ts)
        return
    for item in items:
        cancelled = _cancel_item(item)
        db.update_item(cancelled)
        record_audit(
            db,
            action="item_cancelled_from_delete",
            item_id=cancelled.id,
            channel_id=cancelled.source_channel_id,
            detail="source message deleted",
        )
        update_item_card(client, logger, cancelled)
    update_ledger(client, db, logger)


def _match_existing_for_edit(
    *,
    existing_items: list[Item],
    used_existing: set[str],
    incoming: Item,
    detected_count: int,
    logger,
) -> Item | None:
    available = [item for item in existing_items if item.id not in used_existing]
    matches = [
        item
        for item in available
        if item.kind == incoming.kind and set(item.subject_tags).intersection(incoming.subject_tags)
    ]
    if len(matches) == 1:
        return matches[0]
    if len(matches) > 1:
        logger.warning(
            "message_changed ambiguous existing match incoming_item_id=%s candidate_ids=%s",
            incoming.id,
            ",".join(item.id for item in matches),
        )
        return None
    if detected_count == 1 and len(available) == 1:
        return available[0]
    return None


def _update_posted_card_after_verification(
    *,
    client,
    logger,
    route,
    post_response,
    item,
    transient_evidence,
) -> None:
    if route is None:
        update_item_card(client, logger, item, transient_evidence=transient_evidence)
        return
    if route.surface.value != "thread_reply":
        logger.info(
            "Skipping verified card update item_id=%s reason=no_thread_route",
            item.id,
        )
        return
    message_ts = _post_response_ts(post_response)
    if not message_ts:
        update_item_card(client, logger, item, transient_evidence=transient_evidence)
        return
    card = build_detection_card(
        item,
        minimal_content=route.minimal_content,
        transient_evidence=transient_evidence,
        include_actions=True,
    )
    logger.info(
        "Updating verified card item_id=%s channel=%s ts=%s verdict=%s",
        item.id,
        route.channel_id,
        message_ts,
        item.verification.verdict.value if item.verification else "none",
    )
    response = slack_api_call(
        client.chat_update,
        logger,
        channel=route.channel_id,
        ts=message_ts,
        text=fallback_text(item, minimal_content=route.minimal_content),
        blocks=card["blocks"],
    )
    if response is None:
        logger.error(
            "Verified card update failed item_id=%s channel=%s ts=%s",
            item.id,
            route.channel_id,
            message_ts,
        )
        return
    logger.info(
        "Verified card update succeeded item_id=%s channel=%s ts=%s",
        item.id,
        route.channel_id,
        message_ts,
    )


def _post_response_ts(response: Any) -> str | None:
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


def _response_body(response: Any) -> Any:
    if response is None:
        return None
    data = getattr(response, "data", None)
    if data is not None:
        return data
    return response


def _processed_event_key(event: dict) -> str | None:
    channel = event.get("channel")
    event_ts = event.get("event_ts") or event.get("ts")
    if not channel or not event_ts:
        return None
    return f"{channel}:{event_ts}"


def _integration_settings(settings: Settings) -> IntegrationSettings:
    return IntegrationSettings(
        use_mocks=settings.use_mocks,
        github_token=settings.github_token,
        jira_base_url=settings.jira_base_url,
        jira_email=settings.jira_email,
        jira_api_token=settings.jira_api_token,
    )


def register(
    app: App,
    db: SyncDB,
    registry: TeamRegistry,
    settings: Settings,
    *,
    bot_user_id: str | None = None,
) -> None:
    user_client = create_slack_web_client(settings.slack_user_token)

    @app.event("message")
    def on_message(event, client, logger):
        event_key = _processed_event_key(event)
        if event_key and db.has_processed_event(event_key):
            logger.debug("Ignored duplicate message event key=%s", event_key)
            return
        if event_key:
            db.mark_processed_event(event_key, datetime.now(UTC).isoformat())

        _enqueue_llm_job(
            lambda: handle_message(
                event=event,
                client=client,
                logger=logger,
                db=db,
                registry=registry,
                default_timezone=settings.default_timezone,
                user_client=user_client,
                integration_settings=_integration_settings(settings),
                verification_chat_json_fn=chat_json,
                contradiction_chat_json_fn=chat_json,
                bot_user_id=bot_user_id,
                thread_context_limit=settings.thread_context_limit,
            ),
            logger,
            description=f"channel={event.get('channel')} ts={event.get('ts') or event.get('event_ts')}",
        )
