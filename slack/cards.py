from __future__ import annotations

from models.contradiction import Contradiction
from models.item import EscalationTier, Evidence, Item, ItemKind, RiskLevel, Status
from models.team import Team
from core.redaction import redact_text
from slack.display import (
    due_text,
    kind_label,
    risk_display,
    risk_label,
    status_display,
    tier_label,
    verdict_frame,
)


MAX_EXCERPT_CHARS = 200
MAX_SECTION_TEXT_CHARS = 3000
MAX_EVIDENCE_CHIPS = 5
DRAFT_SAFER_ACTION_ID = "draft_safer"
ESCALATE_ACTION_ID = "escalate"
CREATE_TICKET_ACTION_ID = "create_ticket"
CONFIRM_ACTION_ID = "confirm_item"
EDIT_ACTION_ID = "edit_item"
REASSIGN_ACTION_ID = "reassign_item"
SET_STATUS_ACTION_ID = "set_status_item"
DISMISS_ACTION_ID = "dismiss_item"


def _truncate(value: str, limit: int) -> str:
    value = redact_text(value)
    if len(value) <= limit:
        return value
    return value[: limit - 1].rstrip() + "…"


def _owner_mention(user_id: str) -> str:
    return f"<@{user_id}>"


def _due_text(item: Item) -> str:
    return due_text(item.needed_by or item.due_date)


def _header_text(item: Item) -> str:
    if item.risk_level == RiskLevel.HIGH:
        return "⚠️ A promise worth a second look"
    if item.kind == ItemKind.DEPENDENCY:
        return "🔗 Waiting on another team"
    return "📝 Tracked by Sync"


def why_flagged(item: Item) -> str:
    if item.risk_level == RiskLevel.HIGH:
        if item.kind == ItemKind.DECISION:
            return "A high-stakes decision was made here — worth checking before it slips"
        return "Someone made a high-stakes promise here — worth checking before it slips"
    if item.risk_level == RiskLevel.MEDIUM:
        return "This looks important enough to keep visible"
    return "Sync noticed something that may be worth tracking"


def fallback_text(item: Item, *, minimal_content: bool = False) -> str:
    subject = ", ".join(item.subject_tags) or "no subject"
    due = _due_text(item)
    if minimal_content:
        return f"Sync is tracking this {kind_label(item.kind)}: {subject} due {due}"
    return f"Sync is tracking this {kind_label(item.kind)}: {_truncate(item.text_excerpt, MAX_EXCERPT_CHARS)}"


def dependency_ack_text(item: Item, *, minimal_content: bool = False) -> str:
    subject = ", ".join(item.subject_tags) or "dependency"
    if minimal_content:
        return f"Sync is tracking this dependency: {subject} needed by {_due_text(item)}"
    return f"Sync is tracking this dependency: {_truncate(item.needs_what or item.text_excerpt, MAX_EXCERPT_CHARS)}"


def contradiction_fallback_text(contradiction: Contradiction, *, minimal_content: bool = False) -> str:
    if minimal_content:
        return f"Sync found a possible conflict about {contradiction.subject}"
    return f"Sync found a possible conflict: {_truncate(contradiction.summary, MAX_EXCERPT_CHARS)}"


def escalation_fallback_text(item: Item, *, tier: EscalationTier) -> str:
    subject = _subject_text(item)
    due = _due_text(item)
    return f"Sync reminder: {subject} is due {due} ({tier_label(tier)})"


def build_detection_card(
    item: Item,
    *,
    minimal_content: bool = False,
    transient_evidence: list[Evidence] | None = None,
    include_actions: bool = False,
) -> dict:
    if item.status == Status.CANCELLED:
        return _cancelled_detection_card(item)

    fields = [
        {"type": "mrkdwn", "text": f"*Owner:*\n{_owner_mention(item.owner_user_id)}"},
        {"type": "mrkdwn", "text": f"*Due by:*\n{_due_text(item)}"},
        {"type": "mrkdwn", "text": f"*Type:*\n{kind_label(item.kind)} · {item.category.value}"},
        {"type": "mrkdwn", "text": f"*Risk:*\n{risk_display(item.risk_level)}"},
        {"type": "mrkdwn", "text": f"*Confidence:*\n{item.confidence.value}"},
        {"type": "mrkdwn", "text": f"*Status:*\n{status_display(item.status)}"},
    ]

    subject = ", ".join(item.subject_tags) or "none"
    lines = [
        f"*Why flagged:* {why_flagged(item)}.",
        f"*Topic:* {subject}",
    ]
    if item.source_permalink:
        lines.append(f"*Source:* <{item.source_permalink}|original message>")

    if minimal_content:
        lines.append(f"*Due/needed by:* {_due_text(item)}")
    else:
        excerpt = _truncate(item.text_excerpt, MAX_EXCERPT_CHARS)
        lines.append(f"*What was said:* {excerpt}")

    if item.verification is not None:
        lines.append(
            f"{verdict_frame(item.verification.verdict)} "
            f"{_truncate(item.verification.summary, 600)}"
        )
        if item.verification.suggested_response:
            lines.append(f"💬 *A safer way to say it:* {_truncate(item.verification.suggested_response, 600)}")

    section_text = _truncate("\n".join(lines), MAX_SECTION_TEXT_CHARS)
    evidence = "Checked: Nothing checked yet"
    all_evidence = [*item.evidence, *(transient_evidence or [])]
    if all_evidence:
        chips = [
            f"{entry.type.value} · <{redact_text(entry.ref)}|ref>"
            if entry.ref.startswith("http")
            else f"{entry.type.value} · {redact_text(entry.ref)}"
            for entry in all_evidence[:MAX_EVIDENCE_CHIPS]
        ]
        evidence = "Checked: " + " · ".join(chips)

    blocks = [
        {
            "type": "header",
            "text": {"type": "plain_text", "text": _truncate(_header_text(item), 150)},
        },
        {"type": "section", "fields": fields},
        {"type": "section", "text": {"type": "mrkdwn", "text": section_text}},
        {"type": "context", "elements": [{"type": "mrkdwn", "text": evidence}]},
    ]

    if _should_include_actions(item, minimal_content=minimal_content, include_actions=include_actions):
        action_elements = [
            {
                "type": "button",
                "text": {"type": "plain_text", "text": "✅ Confirm"},
                "action_id": CONFIRM_ACTION_ID,
                "value": item.id,
            },
            {
                "type": "button",
                "text": {"type": "plain_text", "text": "✏️ Edit"},
                "action_id": EDIT_ACTION_ID,
                "value": item.id,
            },
            {
                "type": "button",
                "text": {"type": "plain_text", "text": "👤 Reassign"},
                "action_id": REASSIGN_ACTION_ID,
                "value": item.id,
            },
            {
                "type": "button",
                "text": {"type": "plain_text", "text": "Set status"},
                "action_id": SET_STATUS_ACTION_ID,
                "value": item.id,
            },
            {
                "type": "button",
                "text": {"type": "plain_text", "text": "🚨 Escalate"},
                "action_id": ESCALATE_ACTION_ID,
                "value": item.id,
            },
            {
                "type": "button",
                "text": {"type": "plain_text", "text": "Create ticket"},
                "action_id": CREATE_TICKET_ACTION_ID,
                "value": item.id,
            },
            {
                "type": "button",
                "style": "danger",
                "text": {"type": "plain_text", "text": "🚫 Dismiss"},
                "action_id": DISMISS_ACTION_ID,
                "value": item.id,
            },
        ]
        if item.verification and item.verification.suggested_response:
            action_elements.insert(
                0,
                {
                    "type": "button",
                    "style": "primary",
                    "text": {"type": "plain_text", "text": "💬 Draft safer response"},
                    "action_id": DRAFT_SAFER_ACTION_ID,
                    "value": item.id,
                },
            )
        blocks.append({"type": "actions", "elements": action_elements})

    return {
        "blocks": [
            *blocks,
        ]
    }


def _should_include_actions(
    item: Item,
    *,
    minimal_content: bool,
    include_actions: bool,
) -> bool:
    return (
        include_actions
        and not minimal_content
        and item.kind in {ItemKind.COMMITMENT, ItemKind.DECISION}
        and item.risk_level in {RiskLevel.MEDIUM, RiskLevel.HIGH}
    )


def _cancelled_detection_card(item: Item) -> dict:
    subject = _subject_text(item)
    if item.source_permalink:
        subject = f"<{item.source_permalink}|{subject}>"
    return {
        "blocks": [
            {
                "type": "section",
                "text": {
                    "type": "mrkdwn",
                    "text": _truncate(f"🚫 Dismissed — {subject}", MAX_SECTION_TEXT_CHARS),
                },
            }
        ]
    }


def build_dependency_ack_card(
    item: Item,
    *,
    team: Team | None,
    minimal_content: bool = False,
) -> dict:
    team_text = team.name if team is not None else "Unresolved"
    lines = [
        "🔗 Got it — Sync is tracking this dependency.",
        f"*Team:* {team_text}",
        f"*Topic:* {_subject_text(item)}",
        f"*Needed by:* {_due_text(item)}",
    ]
    if item.source_permalink:
        lines.append(f"*Source:* <{item.source_permalink}|original message>")
    if not minimal_content:
        lines.append(f"*What’s needed:* {_truncate(item.needs_what or item.text_excerpt, MAX_EXCERPT_CHARS)}")
    return _simple_card("🔗 Waiting on another team", lines)


def build_dependency_team_card(
    requester_item: Item,
    handoff_item: Item,
    team: Team,
    *,
    mention: str,
    minimal_content: bool = False,
) -> dict:
    lines = [
        f"{mention} 👋 Another team needs something from you.",
        f"*Topic:* {_subject_text(handoff_item)}",
        f"*Needed by:* {_due_text(handoff_item)}",
    ]
    if requester_item.source_permalink:
        lines.append(f"*Source:* <{requester_item.source_permalink}|original message>")
    if not minimal_content:
        lines.extend(
            [
                f"*Requester:* {_owner_mention(requester_item.owner_user_id)}",
                f"*What’s needed:* {_truncate(handoff_item.needs_what or handoff_item.text_excerpt, MAX_EXCERPT_CHARS)}",
                f"*Owning team:* {team.name}",
            ]
        )
    return _simple_card("🔗 Dependency for your team", lines)


def build_dependency_owner_question_card(item: Item) -> dict:
    lines = [
        "*Who should own this dependency?*",
        f"*Requested team:* {item.needs_team or 'Unknown'}",
        f"*Topic:* {_subject_text(item)}",
        f"*Needed by:* {_due_text(item)}",
    ]
    if item.source_permalink:
        lines.append(f"*Source:* <{item.source_permalink}|original message>")
    return _simple_card("🔗 Dependency owner needed", lines)


def build_contradiction_card(
    contradiction: Contradiction,
    newer_item: Item,
    other_item: Item,
    *,
    minimal_content: bool = False,
) -> dict:
    lines = [
        f"*Topic:* {contradiction.subject or _subject_text(newer_item)}",
        f"*Status:* {status_display(newer_item.status)}",
    ]
    if newer_item.source_permalink:
        lines.append(f"*New message:* <{newer_item.source_permalink}|original message>")
    if other_item.source_permalink:
        lines.append(f"*Earlier message:* <{other_item.source_permalink}|original message>")
    if minimal_content:
        lines.append(f"*Due/needed by:* {_due_text(newer_item)}")
    else:
        lines.extend(
            [
                f"*Why this may conflict:* {_truncate(contradiction.summary, 700)}",
                f"*New message:* {_truncate(newer_item.text_excerpt, MAX_EXCERPT_CHARS)}",
                f"*Earlier message:* {_truncate(other_item.text_excerpt, MAX_EXCERPT_CHARS)}",
            ]
        )
    return _simple_card("⚠️ Possible conflict found", lines)


def build_escalation_card(
    item: Item,
    *,
    tier: EscalationTier,
    mention: str | None = None,
    minimal_content: bool = False,
) -> dict:
    header = {
        EscalationTier.REMINDER: "🔔 Friendly reminder",
        EscalationTier.ACTIVE: "⚠️ Needs attention",
        EscalationTier.URGENT: "🚨 Urgent: needs help now",
    }.get(tier, "📝 Sync update")
    lines = [
        f"*Tier:* {tier_label(tier)}",
        f"*Owner:* {_owner_mention(item.owner_user_id)}",
        f"*Topic:* {_subject_text(item)}",
        f"*Due/needed by:* {_due_text(item)}",
        f"*Type/Risk:* {kind_label(item.kind)} · {risk_label(item.risk_level)}",
        f"*Status:* {status_display(item.status)}",
    ]
    if mention:
        lines.insert(0, mention)
    if item.source_permalink:
        lines.append(f"*Source:* <{item.source_permalink}|original message>")
    if not minimal_content:
        lines.append(f"*What was said:* {_truncate(item.text_excerpt, MAX_EXCERPT_CHARS)}")
    return _simple_card(header, lines)


def _simple_card(header: str, lines: list[str]) -> dict:
    return {
        "blocks": [
            {
                "type": "header",
                "text": {"type": "plain_text", "text": _truncate(header, 150)},
            },
            {
                "type": "section",
                "text": {"type": "mrkdwn", "text": _truncate("\n".join(lines), MAX_SECTION_TEXT_CHARS)},
            },
        ]
    }


def _subject_text(item: Item) -> str:
    return ", ".join(item.subject_tags) or "none"
