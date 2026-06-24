from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from config import Settings
from core.mutes import is_channel_muted
from core.router import slack_api_call
from core.team_registry import TeamRegistry
from models.contradiction import Contradiction
from models.item import Item
from models.team import Team
from slack.digest import build_digest
from store.db import SyncDB


VALID_CADENCES = {"off", "daily", "weekly"}
VALID_DAYS = {"mon", "tue", "wed", "thu", "fri", "sat", "sun"}
DIGEST_JOB_ID = "sync_scheduled_digest"


@dataclass(frozen=True)
class DigestScheduleConfig:
    cadence: str
    hour: int
    minute: int
    day: str
    timezone: ZoneInfo


def register_digest_job(
    scheduler,
    client,
    db: SyncDB,
    registry: TeamRegistry,
    settings: Settings,
    logger,
    now_fn=None,
) -> bool:
    config = _parse_config(settings, logger)
    if config is None:
        return False

    def run_digest() -> None:
        try:
            run_scheduled_team_digests(
                client=client,
                db=db,
                registry=registry,
                settings=settings,
                logger=logger,
                now=now_fn() if now_fn is not None else None,
            )
        except Exception as exc:
            logger.exception("Scheduled digest job failed: %s", exc)

    cron_kwargs = {
        "hour": config.hour,
        "minute": config.minute,
        "timezone": config.timezone,
    }
    if config.cadence == "weekly":
        cron_kwargs["day_of_week"] = config.day

    scheduler.add_job(
        run_digest,
        "cron",
        id=DIGEST_JOB_ID,
        max_instances=1,
        coalesce=True,
        replace_existing=True,
        **cron_kwargs,
    )
    logger.info(
        "Registered scheduled digest cadence=%s time=%02d:%02d timezone=%s",
        config.cadence,
        config.hour,
        config.minute,
        settings.default_timezone,
    )
    return True


def run_scheduled_team_digests(
    *,
    client,
    db: SyncDB,
    registry: TeamRegistry,
    settings: Settings,
    logger,
    now: datetime | None = None,
) -> None:
    config = _parse_config(settings, logger)
    if config is None:
        return

    local_now = _local_now(now, config.timezone)
    posted = 0
    skipped = 0
    for team in registry.all_teams():
        try:
            if _process_team_digest(
                client=client,
                db=db,
                team=team,
                settings=settings,
                config=config,
                logger=logger,
                local_now=local_now,
            ):
                posted += 1
            else:
                skipped += 1
        except Exception as exc:
            skipped += 1
            logger.exception("Scheduled digest team failed team_id=%s error=%s", team.id, exc)
    logger.info("Scheduled digest finished posted=%s skipped=%s", posted, skipped)


def _process_team_digest(
    *,
    client,
    db: SyncDB,
    team: Team,
    settings: Settings,
    config: DigestScheduleConfig,
    logger,
    local_now: datetime,
) -> bool:
    target_channel = team.channel_ids[0] if team.channel_ids else None
    if not target_channel:
        logger.info("Skipping scheduled digest team_id=%s reason=no_channel", team.id)
        return False
    if is_channel_muted(db, target_channel, local_now):
        logger.info("Skipping scheduled digest team_id=%s channel=%s reason=muted", team.id, target_channel)
        return False

    items = _team_items(db.list_items(), team)
    if not items:
        logger.info("Skipping scheduled digest team_id=%s reason=no_items", team.id)
        return False

    period_key = _period_key(config.cadence, team.id, local_now)
    if db.get_canvas_meta(period_key):
        logger.info("Skipping scheduled digest team_id=%s reason=already_posted key=%s", team.id, period_key)
        return False

    item_ids = {item.id for item in items}
    contradictions = _team_contradictions(db.list_contradictions(), item_ids)
    text = build_digest(items, contradictions, title=f"*Team digest: {team.name}*")
    response = slack_api_call(
        client.chat_postMessage,
        logger,
        channel=target_channel,
        text=text,
    )
    if response is None:
        logger.warning("Scheduled digest post failed team_id=%s channel=%s", team.id, target_channel)
        return False

    db.set_canvas_meta(period_key, datetime.now(UTC).isoformat())
    logger.info("Posted scheduled digest team_id=%s channel=%s items=%s", team.id, target_channel, len(items))
    return True


def _parse_config(settings: Settings, logger) -> DigestScheduleConfig | None:
    cadence = settings.digest_cadence.strip().casefold()
    if cadence == "off":
        logger.info("Scheduled digest disabled")
        return None
    if cadence not in VALID_CADENCES:
        logger.warning("Scheduled digest disabled: invalid cadence=%s", settings.digest_cadence)
        return None

    time_parts = settings.digest_time.strip().split(":")
    if len(time_parts) != 2:
        logger.warning("Scheduled digest disabled: invalid time=%s", settings.digest_time)
        return None
    try:
        hour = int(time_parts[0])
        minute = int(time_parts[1])
    except ValueError:
        logger.warning("Scheduled digest disabled: invalid time=%s", settings.digest_time)
        return None
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        logger.warning("Scheduled digest disabled: invalid time=%s", settings.digest_time)
        return None

    day = settings.digest_day.strip().casefold()
    if cadence == "weekly" and day not in VALID_DAYS:
        logger.warning("Scheduled digest disabled: invalid day=%s", settings.digest_day)
        return None

    try:
        timezone = ZoneInfo(settings.default_timezone)
    except ZoneInfoNotFoundError:
        logger.warning("Scheduled digest disabled: invalid timezone=%s", settings.default_timezone)
        return None

    return DigestScheduleConfig(cadence=cadence, hour=hour, minute=minute, day=day, timezone=timezone)


def _team_items(items: list[Item], team: Team) -> list[Item]:
    channel_ids = set(team.channel_ids)
    return [item for item in items if item.source_channel_id in channel_ids]


def _team_contradictions(contradictions: list[Contradiction], item_ids: set[str]) -> list[Contradiction]:
    deduped = []
    seen = set()
    for contradiction in contradictions:
        if contradiction.id in seen:
            continue
        if contradiction.item_a_id in item_ids or contradiction.item_b_id in item_ids:
            deduped.append(contradiction)
            seen.add(contradiction.id)
    return deduped


def _period_key(cadence: str, team_id: str, local_now: datetime) -> str:
    if cadence == "weekly":
        iso = local_now.isocalendar()
        period = f"{iso.year}-W{iso.week:02d}"
    else:
        period = local_now.date().isoformat()
    return f"scheduled_digest:{cadence}:{team_id}:{period}"


def _local_now(value: datetime | None, timezone: ZoneInfo) -> datetime:
    active = value or datetime.now(UTC)
    if active.tzinfo is None:
        active = active.replace(tzinfo=UTC)
    return active.astimezone(timezone)
