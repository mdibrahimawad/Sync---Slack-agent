from __future__ import annotations

import queue
import threading
from dataclasses import dataclass
from typing import Callable

from openai import OpenAI

from config import Settings
from core.router import slack_api_call
from store.db import SyncDB


LLM_HEALTH_TIMEOUT_SECONDS = 0.75


@dataclass(frozen=True)
class HealthReport:
    llm: str
    db: str
    scheduler: str
    mocks: str
    open_items: int
    ledger: str


def check_llm(settings: Settings, *, timeout: float = LLM_HEALTH_TIMEOUT_SECONDS) -> str:
    try:
        client = OpenAI(
            base_url=settings.llm_base_url,
            api_key=settings.llm_api_key,
            timeout=timeout,
        )
        client.models.list()
    except Exception as exc:
        return f"unreachable/slow ({exc.__class__.__name__})"
    return "reachable"


def build_health_report(
    *,
    settings: Settings,
    db: SyncDB,
    client,
    logger,
    scheduler=None,
    llm_check_fn: Callable[[Settings], str] | None = None,
) -> HealthReport:
    llm_status = _run_with_deadline(
        lambda: llm_check_fn(settings) if llm_check_fn is not None else check_llm(settings),
        timeout=LLM_HEALTH_TIMEOUT_SECONDS,
        fallback="unreachable/slow",
    )
    db_status = _safe_status(lambda: _db_status(db), "error")
    scheduler_status = _safe_status(lambda: _scheduler_status(scheduler), "unknown")
    open_items = _safe_count(lambda: len(db.list_open_items()))
    ledger_status = _safe_status(lambda: _ledger_status(settings, db, client, logger), "unknown")
    return HealthReport(
        llm=llm_status,
        db=db_status,
        scheduler=scheduler_status,
        mocks="on" if settings.use_mocks else "off",
        open_items=open_items,
        ledger=ledger_status,
    )


def render_health(report: HealthReport) -> str:
    return "\n".join(
        [
            "*Sync health*",
            f"- LM Studio: {report.llm}",
            f"- DB: {report.db}",
            f"- Scheduler: {report.scheduler}",
            f"- Mock mode: {report.mocks}",
            f"- Open items: {report.open_items}",
            f"- Ledger canvas: {report.ledger}",
        ]
    )


def _db_status(db: SyncDB) -> str:
    try:
        db.conn.execute("SELECT 1").fetchone()
    except Exception as exc:
        return f"error ({exc.__class__.__name__})"
    return "ok"


def _scheduler_status(scheduler) -> str:
    if scheduler is None:
        return "not configured"
    running = getattr(scheduler, "running", None)
    if running is True:
        return "running"
    if callable(getattr(scheduler, "get_jobs", None)):
        try:
            return "running" if scheduler.get_jobs() else "no jobs"
        except Exception:
            return "unknown"
    return "stopped"


def _ledger_status(settings: Settings, db: SyncDB, client, logger) -> str:
    canvas_id = db.get_canvas_id()
    if not canvas_id:
        return "missing canvas id"
    if not settings.ledger_channel:
        return "missing channel"
    response = slack_api_call(client.conversations_info, logger, channel=settings.ledger_channel, max_retries=1)
    if response is None:
        return "channel unreachable"
    return "ok"


def _run_with_deadline(call: Callable[[], str], *, timeout: float, fallback: str) -> str:
    result_queue: queue.Queue[str] = queue.Queue(maxsize=1)

    def target() -> None:
        try:
            result_queue.put(call() or fallback)
        except Exception:
            result_queue.put(fallback)

    thread = threading.Thread(target=target, name="sync-health-check", daemon=True)
    thread.start()
    try:
        return result_queue.get(timeout=timeout)
    except queue.Empty:
        return fallback


def _safe_status(call: Callable[[], str], fallback: str) -> str:
    try:
        return call()
    except Exception as exc:
        return f"{fallback} ({exc.__class__.__name__})"


def _safe_count(call: Callable[[], int]) -> int:
    try:
        return call()
    except Exception:
        return 0
