from __future__ import annotations

import time
from typing import Any, Callable

from slack_sdk.errors import SlackApiError

from core.redaction import redact_text
from core.router import is_timeout_error
from models.contradiction import Contradiction
from models.item import Item, RiskLevel, Status
from slack.display import friendly_date, kind_label, risk_compact_label, risk_emoji, status_display
from store.db import SyncDB


SECTION_LIMIT = 25
LEDGER_TITLE = "Sync Ledger — what needs attention"
EMPTY_LEDGER = "# Sync Ledger — what needs attention\n"
SECTION_LABELS = {
    "Active": "🟢 Active",
    "Waiting/Blocked": "⏳ Waiting or blocked",
    "Risky": "⚠️ Worth checking",
    "Overdue": "🔴 Overdue",
    "Contradictions": "⚠️ Conflicts",
    "Done": "✅ Done",
}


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


def _response_body(response: Any) -> Any:
    if response is None:
        return None
    data = getattr(response, "data", None)
    if data is not None:
        return data
    return response


def _retry_after(response: Any) -> float | None:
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


def _canvas_call(
    call: Callable[..., Any],
    logger,
    *args,
    sleep: Callable[[float], None] = time.sleep,
    max_retries: int = 3,
    **kwargs,
) -> tuple[Any | None, str | None]:
    for attempt in range(max_retries):
        try:
            response = call(*args, **kwargs)
            if isinstance(response, dict) and response.get("ok") is False:
                error = response.get("error")
                logger.error("Slack Canvas API error error=%s response=%s", error, response)
                return None, str(error) if error else None
            return response, None
        except SlackApiError as exc:
            error = _response_error(exc.response)
            status = _response_status(exc.response)
            body = _response_body(exc.response)
            if status == 429 and attempt < max_retries - 1:
                sleep(_retry_after(exc.response) or 1.0)
                continue
            if status is not None and 500 <= status <= 599 and attempt < max_retries - 1:
                sleep(0.5 * (2**attempt))
                continue
            logger.error(
                "Slack Canvas API error error=%s status=%s response=%s",
                error,
                status,
                body,
            )
            return None, error
        except Exception as exc:
            if is_timeout_error(exc):
                logger.error("Slack Canvas call timed out error=%s", exc)
                return None, None
            logger.error("Slack Canvas call failed: %s", exc)
            return None, None
    return None, None


def _extract_canvas_id_from_conversation(response: dict[str, Any]) -> str | None:
    channel = response.get("channel", response)
    if not isinstance(channel, dict):
        return None

    expected_paths = (
        ("canvas", "id"),
        ("canvas", "canvas_id"),
        ("properties", "canvas", "id"),
        ("properties", "canvas", "canvas_id"),
        ("properties", "canvas_id"),
        ("canvas_id",),
    )
    for path in expected_paths:
        current: Any = channel
        for key in path:
            if not isinstance(current, dict) or key not in current:
                current = None
                break
            current = current[key]
        if isinstance(current, str) and current:
            return current
    return None


def fetch_existing_canvas_id(client, ledger_channel: str, logger) -> str | None:
    response, _error = _canvas_call(client.conversations_info, logger, channel=ledger_channel)
    if response is None:
        return None
    canvas_id = _extract_canvas_id_from_conversation(response)
    if canvas_id is None:
        logger.error("Could not find channel canvas id in conversations.info response=%s", response)
        return None
    return canvas_id


def ensure_ledger(client, db: SyncDB, ledger_channel: str, logger) -> str | None:
    stored_canvas_id = db.get_canvas_id()
    if stored_canvas_id:
        return stored_canvas_id

    if not ledger_channel:
        logger.error("SYNC_LEDGER_CHANNEL is not configured; cannot ensure ledger canvas")
        return None

    response, error = _canvas_call(
        client.conversations_canvases_create,
        logger,
        channel_id=ledger_channel,
        title=LEDGER_TITLE,
        document_content={"type": "markdown", "markdown": EMPTY_LEDGER},
    )
    if response is not None:
        canvas_id = response.get("canvas_id") or response.get("canvas", {}).get("id")
        if canvas_id:
            db.set_canvas_id(canvas_id)
            return canvas_id
        logger.error("Canvas create response did not include canvas id response=%s", response)
        return None

    if error == "channel_canvas_already_exists":
        canvas_id = fetch_existing_canvas_id(client, ledger_channel, logger)
        if canvas_id:
            db.set_canvas_id(canvas_id)
            return canvas_id
    return None


def _escape_markdown_text(value: str) -> str:
    value = redact_text(value)
    return value.replace("[", "\\[").replace("]", "\\]").replace("\n", " ")


def _truncate(value: str, limit: int) -> str:
    clean = redact_text(value).strip().replace("\n", " ")
    if len(clean) <= limit:
        return clean
    return clean[: limit - 1].rstrip() + "…"


def _date_sort_value(item: Item) -> str:
    return item.needed_by or item.due_date or "9999-12-31"


def _updated_sort_value(item: Item) -> str:
    return item.updated_at or item.created_at


def _row(item: Item) -> str:
    owner = f"<@{item.owner_user_id}>"
    excerpt = _escape_markdown_text(_truncate(item.text_excerpt, 120))
    if item.source_permalink:
        excerpt_value = f"[{excerpt}]({item.source_permalink})"
    else:
        excerpt_value = excerpt
    due = friendly_date(item.needed_by or item.due_date)
    return (
        f"- {risk_emoji(item.risk_level)} {excerpt_value} — {owner}, due {due} · "
        f"{risk_compact_label(item.risk_level)} {kind_label(item.kind)} · {status_display(item.status)}"
    )


def _section_lines(title: str, items: list[Item]) -> list[str]:
    lines = [f"## {SECTION_LABELS[title]}"]
    if not items:
        lines.append("_Nothing here right now._")
        return lines
    lines.extend(_row(item) for item in items[:SECTION_LIMIT])
    return lines


def _contradiction_lines(
    contradictions: list[tuple[Contradiction, Item | None, Item | None]],
) -> list[str]:
    lines = [f"## {SECTION_LABELS['Contradictions']}"]
    if not contradictions:
        lines.append("_Nothing here right now._")
        return lines
    for contradiction, item_a, item_b in contradictions[:SECTION_LIMIT]:
        left = _contradiction_ref(item_a, contradiction.item_a_id)
        right = _contradiction_ref(item_b, contradiction.item_b_id)
        summary = _escape_markdown_text(_truncate(contradiction.summary, 160))
        lines.append(
            f"- ⚠️ {contradiction.subject} — {left} conflicts with {right} · {summary}"
        )
    return lines


def _contradiction_ref(item: Item | None, fallback_id: str) -> str:
    if item is None:
        return fallback_id
    excerpt = _escape_markdown_text(_truncate(item.text_excerpt, 80))
    if item.source_permalink:
        return f"[{excerpt}]({item.source_permalink})"
    return excerpt


def _sectioned_items(items: list[Item]) -> dict[str, list[Item]]:
    sections = {
        "Active": [],
        "Waiting/Blocked": [],
        "Risky": [],
        "Overdue": [],
        "Done": [],
    }
    waiting_statuses = {
        Status.WAITING_ON_OWNER,
        Status.WAITING_ON_EXTERNAL_TEAM,
        Status.BLOCKED,
    }
    for item in items:
        if item.status == Status.CANCELLED:
            continue
        if item.status == Status.COMPLETED:
            sections["Done"].append(item)
        elif item.status == Status.OVERDUE:
            sections["Overdue"].append(item)
        elif item.status in waiting_statuses:
            sections["Waiting/Blocked"].append(item)
        elif item.risk_level == RiskLevel.HIGH:
            sections["Risky"].append(item)
        else:
            sections["Active"].append(item)

    for name in ("Active", "Waiting/Blocked", "Risky", "Overdue"):
        sections[name].sort(key=lambda item: (_date_sort_value(item), item.created_at))
    sections["Done"].sort(key=_updated_sort_value, reverse=True)
    return sections


def render_ledger_markdown(items: list[Item]) -> str:
    return render_ledger_markdown_with_contradictions(items, [])


def render_ledger_markdown_with_contradictions(
    items: list[Item],
    contradictions: list[tuple[Contradiction, Item | None, Item | None]],
) -> str:
    sections = _sectioned_items(items)
    lines = ["# Sync Ledger — what needs attention"]
    for title in ("Active", "Waiting/Blocked", "Risky", "Overdue"):
        lines.extend(["", *_section_lines(title, sections[title])])
    lines.extend(["", *_contradiction_lines(contradictions)])
    lines.extend(["", *_section_lines("Done", sections["Done"])])
    return "\n".join(lines) + "\n"


def update_ledger(client, db: SyncDB, logger) -> None:
    canvas_id = db.get_canvas_id()
    if not canvas_id:
        logger.warning("Ledger canvas id is not set; skipping ledger update")
        return

    contradictions = [
        (contradiction, db.get_item(contradiction.item_a_id), db.get_item(contradiction.item_b_id))
        for contradiction in db.list_contradictions()
    ]
    markdown = render_ledger_markdown_with_contradictions(db.list_items(), contradictions)
    _canvas_call(
        client.canvases_edit,
        logger,
        canvas_id=canvas_id,
        changes=[
            {
                "operation": "replace",
                "document_content": {
                    "type": "markdown",
                    "markdown": markdown,
                },
            }
        ],
    )
