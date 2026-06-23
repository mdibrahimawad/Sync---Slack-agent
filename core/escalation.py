from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Callable

from apscheduler.schedulers.background import BackgroundScheduler

from core.audit import record_audit
from core.mutes import is_item_muted
from core.risk import escalation_tier, is_overdue_at, item_deadline_end_utc, owner_now
from core.router import (
    get_user_timezone,
    post_dm,
    post_team_channel_or_fallback,
    should_use_minimal_content,
    slack_api_call,
)
from core.team_registry import TeamRegistry
from integrations.canvas import update_ledger
from models.item import EscalationTier, Item, ItemKind, Status
from slack.cards import build_escalation_card, escalation_fallback_text
from store.db import SyncDB


DEFAULT_ESCALATION_INTERVAL_MINUTES = 5
PING_COOLDOWN = timedelta(hours=24)


def force_urgent(client, item: Item, registry: TeamRegistry, logger) -> None:
    _fire_tier(client, item, EscalationTier.URGENT, registry, logger)


def start_scheduler(
    *,
    client,
    db: SyncDB,
    registry: TeamRegistry,
    default_timezone: str,
    logger,
    interval_minutes: int = DEFAULT_ESCALATION_INTERVAL_MINUTES,
    now_fn: Callable[[], datetime] | None = None,
) -> BackgroundScheduler:
    scheduler = BackgroundScheduler(timezone="UTC")
    booted_at = _now_utc(now_fn)
    first_scan = {"value": True}

    def run_scan() -> None:
        try:
            scan(
                client=client,
                db=db,
                registry=registry,
                default_timezone=default_timezone,
                logger=logger,
                now=_now_utc(now_fn),
                first_scan=first_scan["value"],
                booted_at=booted_at,
            )
        except Exception as exc:
            logger.exception("Escalation scan failed: %s", exc)
        finally:
            first_scan["value"] = False

    scheduler.add_job(
        run_scan,
        "interval",
        minutes=interval_minutes,
        id="sync_escalation_scan",
        max_instances=1,
        coalesce=True,
        next_run_time=booted_at,
    )
    scheduler.start()
    logger.info("Started escalation scheduler interval_minutes=%s", interval_minutes)
    return scheduler


def scan(
    *,
    client,
    db: SyncDB,
    registry: TeamRegistry,
    default_timezone: str,
    logger,
    now: datetime | None = None,
    first_scan: bool = False,
    booted_at: datetime | None = None,
) -> None:
    active_now = _as_utc(now or datetime.now(UTC))
    active_booted_at = _as_utc(booted_at or active_now)
    changed = False

    for item in db.list_open_items():
        try:
            item_changed, fired = _process_item(
                item,
                client=client,
                db=db,
                registry=registry,
                default_timezone=default_timezone,
                logger=logger,
                now=active_now,
                first_scan=first_scan,
                booted_at=active_booted_at,
            )
            changed = changed or item_changed or fired
        except Exception as exc:
            logger.exception("Escalation item processing failed item_id=%s error=%s", item.id, exc)

    if changed:
        update_ledger(client, db, logger)


def _process_item(
    item: Item,
    *,
    client,
    db: SyncDB,
    registry: TeamRegistry,
    default_timezone: str,
    logger,
    now: datetime,
    first_scan: bool,
    booted_at: datetime,
) -> tuple[bool, bool]:
    owner_tz = get_user_timezone(client, item.owner_user_id, default_timezone, logger)
    updated = item
    changed = False

    already_overdue_before_boot = _already_overdue_before_boot(item, owner_tz, booted_at)
    if is_overdue_at(item, now, owner_tz) and item.status not in {Status.COMPLETED, Status.CANCELLED}:
        if item.status != Status.OVERDUE:
            updated = updated.model_copy(
                update={
                    "status": Status.OVERDUE,
                    "updated_at": now.isoformat(),
                }
            )
            changed = True

    tier = escalation_tier(updated, owner_now(now, owner_tz))
    if tier == EscalationTier.GENTLE:
        if changed:
            db.update_item(updated)
        return changed, False

    if is_item_muted(db, updated, now):
        if changed:
            db.update_item(updated)
        return changed, False

    suppress_startup = first_scan and already_overdue_before_boot
    if suppress_startup:
        logger.info("Suppressing startup escalation item_id=%s tier=%s", updated.id, tier.value)
        if changed:
            db.update_item(updated)
        return changed, False

    if not _should_fire(updated, tier, now):
        if changed:
            db.update_item(updated)
        return changed, False

    _fire_tier(client, updated, tier, registry, logger)
    record_audit(
        db,
        action="escalation_fired",
        item_id=updated.id,
        channel_id=updated.source_channel_id,
        detail=f"tier={tier.value}",
    )
    updated = updated.model_copy(
        update={
            "last_tier": tier,
            "last_pinged_at": now.isoformat(),
            "updated_at": now.isoformat(),
        }
    )
    db.update_item(updated)
    return True, True


def _fire_tier(client, item: Item, tier: EscalationTier, registry: TeamRegistry, logger) -> None:
    if tier == EscalationTier.REMINDER:
        _post_owner_dm(client, item, tier, logger)
        return

    if tier == EscalationTier.ACTIVE:
        _post_active(client, item, registry, logger)
        _post_owner_dm(client, item, tier, logger)
        return

    if tier == EscalationTier.URGENT:
        _post_owner_dm(client, item, tier, logger)
        _post_urgent_manager_thread(client, item, registry, logger)


def _post_owner_dm(client, item: Item, tier: EscalationTier, logger) -> None:
    minimal = should_use_minimal_content(
        client=client,
        source_channel_id=item.source_channel_id,
        recipient_user_id=item.owner_user_id,
        logger=logger,
        membership_guaranteed=False,
    )
    card = build_escalation_card(item, tier=tier, minimal_content=minimal)
    post_dm(client, item.owner_user_id, card, escalation_fallback_text(item, tier=tier), logger)


def _post_active(client, item: Item, registry: TeamRegistry, logger) -> None:
    if item.kind == ItemKind.DEPENDENCY and item.needs_team:
        team = registry.match_team(item.needs_team)
        if team is not None:
            target_channel = team.channel_ids[0] if team.channel_ids else None
            minimal = False
            if target_channel and target_channel != item.source_channel_id:
                minimal = should_use_minimal_content(
                    client=client,
                    source_channel_id=item.source_channel_id,
                    recipient_user_id=team.lead_user_id,
                    logger=logger,
                    membership_guaranteed=False,
                )
            mention = _team_mention(team)
            card = build_escalation_card(
                item,
                tier=EscalationTier.ACTIVE,
                mention=mention,
                minimal_content=minimal,
            )
            post_team_channel_or_fallback(
                client,
                channel_id=target_channel,
                fallback_user_id=team.lead_user_id,
                card=card,
                text=escalation_fallback_text(item, tier=EscalationTier.ACTIVE),
                logger=logger,
            )
            return

    mention = f"<@{item.owner_user_id}>"
    card = build_escalation_card(item, tier=EscalationTier.ACTIVE, mention=mention)
    slack_api_call(
        client.chat_postMessage,
        logger,
        channel=item.source_channel_id,
        thread_ts=item.thread_ts or item.source_message_ts,
        text=escalation_fallback_text(item, tier=EscalationTier.ACTIVE),
        blocks=card["blocks"],
    )


def _post_urgent_manager_thread(client, item: Item, registry: TeamRegistry, logger) -> None:
    team = registry.team_for_channel(item.source_channel_id)
    if team is None or not team.manager_user_id:
        logger.warning("Cannot route urgent manager ping item_id=%s; no manager found", item.id)
        return
    mention = f"<@{team.manager_user_id}>"
    card = build_escalation_card(item, tier=EscalationTier.URGENT, mention=mention)
    slack_api_call(
        client.chat_postMessage,
        logger,
        channel=item.source_channel_id,
        thread_ts=item.thread_ts or item.source_message_ts,
        text=escalation_fallback_text(item, tier=EscalationTier.URGENT),
        blocks=card["blocks"],
    )


def _should_fire(item: Item, tier: EscalationTier, now: datetime) -> bool:
    if tier == EscalationTier.REMINDER:
        return item.last_tier != EscalationTier.REMINDER

    if tier in {EscalationTier.ACTIVE, EscalationTier.URGENT}:
        if item.last_tier != tier or not item.last_pinged_at:
            return True
        last_pinged = _parse_datetime(item.last_pinged_at)
        if last_pinged is None:
            return True
        return _as_utc(now) - last_pinged >= PING_COOLDOWN

    return False


def _already_overdue_before_boot(item: Item, owner_tz: str, booted_at: datetime) -> bool:
    deadline_end = item_deadline_end_utc(item, owner_tz)
    if deadline_end is None:
        return False
    return deadline_end < _as_utc(booted_at)


def _parse_datetime(value: str) -> datetime | None:
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    return _as_utc(parsed)


def _team_mention(team) -> str:
    if team.user_group_id:
        return f"<!subteam^{team.user_group_id}>"
    return f"<@{team.lead_user_id}>"


def _now_utc(now_fn: Callable[[], datetime] | None) -> datetime:
    return _as_utc(now_fn() if now_fn is not None else datetime.now(UTC))


def _as_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)
