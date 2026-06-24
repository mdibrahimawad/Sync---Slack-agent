from __future__ import annotations

from collections import Counter
from datetime import UTC, datetime

from core.prioritization import PriorityItem, prioritize
from core.redaction import redact_text
from core.trends import TrendResult, build_trends
from models.item import Item, RiskLevel, Status
from slack.display import risk_label, status_display
from store.db import SyncDB


SEED_DEMO_ACTION_ID = "seed_demo"
RESET_DEMO_ACTION_ID = "reset_demo"
PRIVACY_LINE = "Sync only watches channels it’s added to, and it never stores raw Slack search content."
MAX_HOME_ITEMS = 5


def build_home_view(db: SyncDB, *, trends: TrendResult | None = None) -> dict:
    items = db.list_items()
    status_counts = Counter(item.status for item in items)
    risk_counts = Counter(item.risk_level for item in items)
    notable = _top_priorities(items)
    active_trends = trends or build_trends(db, datetime.now(UTC))

    blocks = [
        {
            "type": "header",
            "text": {"type": "plain_text", "text": "Sync"},
        },
        {
            "type": "section",
            "text": {"type": "mrkdwn", "text": _status_counts_text(status_counts)},
        },
        {
            "type": "section",
            "text": {"type": "mrkdwn", "text": _risk_counts_text(risk_counts)},
        },
        {
            "type": "section",
            "text": {"type": "mrkdwn", "text": _notable_text(notable)},
        },
        {
            "type": "section",
            "text": {"type": "mrkdwn", "text": _trends_text(active_trends)},
        },
        {
            "type": "context",
            "elements": [{"type": "mrkdwn", "text": PRIVACY_LINE}],
        },
        {
            "type": "section",
            "text": {
                "type": "mrkdwn",
                "text": (
                    "*What Sync can and can’t see:* Sync only reads channels it has been added to. "
                    "It never stores raw Slack search content. Only the item owner or that team’s "
                    "manager can change tracked items, and every action is logged."
                ),
            },
        },
        {
            "type": "section",
            "text": {
                "type": "mrkdwn",
                "text": "Use `/sync setup` to tell Sync which teams and channels to watch.",
            },
        },
        {
            "type": "actions",
            "elements": [
                {
                    "type": "button",
                    "text": {"type": "plain_text", "text": "Seed demo data"},
                    "action_id": SEED_DEMO_ACTION_ID,
                    "value": "seed_demo",
                },
                {
                    "type": "button",
                    "style": "danger",
                    "text": {"type": "plain_text", "text": "Reset demo"},
                    "action_id": RESET_DEMO_ACTION_ID,
                    "value": "reset_demo",
                },
            ],
        },
    ]
    return {"type": "home", "blocks": blocks}


def _status_counts_text(counts: Counter[Status]) -> str:
    values = [f"{status_display(status)}: {counts[status]}" for status in Status if counts[status]]
    return "*What’s happening:* " + (" · ".join(values) if values else "Nothing tracked yet.")


def _risk_counts_text(counts: Counter[RiskLevel]) -> str:
    values = [f"{risk_label(risk)}: {counts[risk]}" for risk in RiskLevel if counts[risk]]
    return "*Risk level:* " + (" · ".join(values) if values else "Nothing tracked yet.")


def _top_priorities(items: list[Item]) -> list[PriorityItem]:
    return prioritize(items, datetime.now(UTC))[:MAX_HOME_ITEMS]


def _notable_text(priorities: list[PriorityItem]) -> str:
    if not priorities:
        return "*Needs attention first:* Nothing urgent right now. ✅"
    lines = ["*Needs attention first:*"]
    lines.extend(f"- {_item_link(priority.item)} — {priority.reason}" for priority in priorities)
    return "\n".join(lines)


def _trends_text(trends: TrendResult) -> str:
    lines = ["*Trends:*"]
    if trends.headline:
        lines.append(trends.headline)
    if trends.lines:
        lines.extend(f"- {line}" for line in trends.lines[:3])
    elif not trends.headline:
        lines.append("No trends yet")
    return "\n".join(lines)


def _item_link(item: Item) -> str:
    subject = redact_text(", ".join(item.subject_tags) or item.text_excerpt or item.id)
    text = f"{subject} · {status_display(item.status)} · {risk_label(item.risk_level)}"
    if item.source_permalink:
        return f"<{item.source_permalink}|{text}>"
    return text
