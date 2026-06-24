from __future__ import annotations

from collections import Counter

from core.redaction import redact_text
from models.contradiction import Contradiction
from models.item import Item, RiskLevel, Status, VerificationVerdict
from slack.display import friendly_date, risk_label, status_display


MAX_NOTABLE_ITEMS = 5


def build_digest(
    items: list[Item],
    contradictions: list[Contradiction],
    *,
    title: str = "*Here’s what Sync is tracking*",
) -> str:
    status_counts = Counter(item.status for item in items)
    risk_counts = Counter(item.risk_level for item in items)
    lines = [
        title,
        _count_line("By status", [(status_display(status), status_counts[status]) for status in Status]),
        _count_line("By risk", [(risk_label(risk), risk_counts[risk]) for risk in RiskLevel]),
        f"*Possible conflicts:* {len(contradictions)}",
    ]

    lines.extend(_section("Overdue", _items_with_status(items, Status.OVERDUE)))
    lines.extend(_section("Risky", _risky_items(items)))
    lines.extend(_section("Conflicts", _contradicted_items(items)))
    lines.extend(_section("Waiting or blocked", _waiting_blocked_items(items)))
    return "\n".join(lines)


def _count_line(label: str, counts: list[tuple[str, int]]) -> str:
    active = [f"{name}: {count}" for name, count in counts if count]
    if not active:
        return f"*{label}:* none"
    return f"*{label}:* " + " · ".join(active)


def _section(title: str, items: list[Item]) -> list[str]:
    if not items:
        return [f"*{title}:* {_empty_text(title)}"]
    lines = [f"*{title}:*"]
    lines.extend(f"- {_item_ref(item)}" for item in items[:MAX_NOTABLE_ITEMS])
    return lines


def _items_with_status(items: list[Item], status: Status) -> list[Item]:
    return sorted(
        [item for item in items if item.status == status],
        key=lambda item: (_deadline(item), item.created_at),
    )


def _risky_items(items: list[Item]) -> list[Item]:
    return sorted(
        [item for item in items if item.risk_level == RiskLevel.HIGH],
        key=lambda item: (_deadline(item), item.created_at),
    )


def _contradicted_items(items: list[Item]) -> list[Item]:
    return sorted(
        [
            item
            for item in items
            if item.status == Status.CONTRADICTED
            or (
                item.verification is not None
                and item.verification.verdict
                in {VerificationVerdict.CONTRADICTED, VerificationVerdict.UNSUPPORTED}
            )
        ],
        key=lambda item: (_deadline(item), item.created_at),
    )


def _waiting_blocked_items(items: list[Item]) -> list[Item]:
    waiting_statuses = {
        Status.WAITING_ON_OWNER,
        Status.WAITING_ON_EXTERNAL_TEAM,
        Status.BLOCKED,
    }
    return sorted(
        [item for item in items if item.status in waiting_statuses],
        key=lambda item: (_deadline(item), item.created_at),
    )


def _deadline(item: Item) -> str:
    return item.needed_by or item.due_date or "9999-12-31"


def _item_ref(item: Item) -> str:
    subject = redact_text(", ".join(item.subject_tags) or item.text_excerpt or item.id)
    due = friendly_date(item.needed_by or item.due_date)
    text = f"{subject} — {status_display(item.status)} · {risk_label(item.risk_level)} · due {due}"
    if item.source_permalink:
        return f"<{item.source_permalink}|{text}>"
    return text


def _empty_text(title: str) -> str:
    if title == "Overdue":
        return "Nothing overdue right now. ✅"
    if title == "Risky":
        return "No risky items right now. ✅"
    if title == "Conflicts":
        return "No conflicts found right now. ✅"
    if title == "Waiting or blocked":
        return "Nothing waiting or blocked right now. ✅"
    return "Nothing here right now."
