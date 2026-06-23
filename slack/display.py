from __future__ import annotations

from datetime import UTC, date, datetime

from models.item import EscalationTier, ItemKind, RiskLevel, Status, VerificationVerdict


MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")

STATUS_EMOJI = {
    Status.DETECTED: "🆕",
    Status.NEEDS_CONFIRMATION: "❓",
    Status.CONFIRMED: "✅",
    Status.ASSIGNED: "👤",
    Status.IN_PROGRESS: "🔧",
    Status.WAITING_ON_OWNER: "⏳",
    Status.WAITING_ON_EXTERNAL_TEAM: "⏳",
    Status.BLOCKED: "🚧",
    Status.COMPLETED: "✅",
    Status.OVERDUE: "🔴",
    Status.CONTRADICTED: "⚠️",
    Status.CANCELLED: "🚫",
    Status.APPROVED_EXCEPTION: "☑️",
}
STATUS_LABEL = {
    Status.DETECTED: "New",
    Status.NEEDS_CONFIRMATION: "Needs confirming",
    Status.CONFIRMED: "Confirmed",
    Status.ASSIGNED: "Assigned",
    Status.IN_PROGRESS: "In progress",
    Status.WAITING_ON_OWNER: "Waiting on owner",
    Status.WAITING_ON_EXTERNAL_TEAM: "Waiting on another team",
    Status.BLOCKED: "Blocked",
    Status.COMPLETED: "Done",
    Status.OVERDUE: "Overdue",
    Status.CONTRADICTED: "Conflict",
    Status.CANCELLED: "Dismissed",
    Status.APPROVED_EXCEPTION: "Exception approved",
}
RISK_LABEL = {
    RiskLevel.LOW: "low risk",
    RiskLevel.MEDIUM: "medium risk",
    RiskLevel.HIGH: "high risk",
}
RISK_COMPACT_LABEL = {
    RiskLevel.LOW: "low-risk",
    RiskLevel.MEDIUM: "medium-risk",
    RiskLevel.HIGH: "high-risk",
}
RISK_EMOJI = {
    RiskLevel.LOW: "🟢",
    RiskLevel.MEDIUM: "🟡",
    RiskLevel.HIGH: "⚠️",
}
KIND_LABEL = {
    ItemKind.COMMITMENT: "promise",
    ItemKind.DECISION: "decision",
    ItemKind.DEPENDENCY: "dependency",
}
VERDICT_FRAME = {
    VerificationVerdict.SUPPORTED: "✅ *Matches what’s on record.*",
    VerificationVerdict.UNSUPPORTED: "❓ *Couldn't find anything backing this up.*",
    VerificationVerdict.CONTRADICTED: "⚠️ *Doesn’t match what’s on record.*",
    VerificationVerdict.UNKNOWN: "❓ *Not enough evidence yet.*",
}
TIER_LABEL = {
    EscalationTier.GENTLE: "gentle",
    EscalationTier.REMINDER: "friendly reminder",
    EscalationTier.ACTIVE: "needs attention",
    EscalationTier.URGENT: "urgent",
}


def status_emoji(status: Status) -> str:
    return STATUS_EMOJI[status]


def status_label(status: Status) -> str:
    return STATUS_LABEL[status]


def status_display(status: Status) -> str:
    return f"{status_emoji(status)} {status_label(status)}"


def risk_label(risk: RiskLevel) -> str:
    return RISK_LABEL[risk]


def risk_compact_label(risk: RiskLevel) -> str:
    return RISK_COMPACT_LABEL[risk]


def risk_emoji(risk: RiskLevel) -> str:
    return RISK_EMOJI[risk]


def risk_display(risk: RiskLevel) -> str:
    return f"{risk_emoji(risk)} {risk_label(risk)}"


def kind_label(kind: ItemKind) -> str:
    return KIND_LABEL[kind]


def verdict_frame(verdict: VerificationVerdict) -> str:
    return VERDICT_FRAME[verdict]


def tier_label(tier: EscalationTier) -> str:
    return TIER_LABEL[tier]


def friendly_date(value: str | None) -> str:
    parsed = _parse_date_or_datetime(value)
    if parsed is None:
        return "No date set"
    return _format_date(parsed.date() if isinstance(parsed, datetime) else parsed)


def friendly_datetime(value: str | None) -> str:
    parsed = _parse_date_or_datetime(value)
    if parsed is None:
        return "No date set"
    if isinstance(parsed, date) and not isinstance(parsed, datetime):
        return _format_date(parsed)
    active = parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=UTC)
    active = active.astimezone(UTC)
    return f"{_format_date(active.date())}, {active.hour:02d}:{active.minute:02d} UTC"


def due_text(value: str | None) -> str:
    return friendly_date(value)


def _parse_date_or_datetime(value: str | None) -> date | datetime | None:
    if not value:
        return None
    clean = value.strip()
    try:
        if "T" in clean:
            return datetime.fromisoformat(clean)
        return date.fromisoformat(clean)
    except ValueError:
        return None


def _format_date(value: date) -> str:
    return f"{MONTHS[value.month - 1]} {value.day}, {value.year}"
