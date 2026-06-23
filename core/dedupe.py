from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from models.item import Item, Status
from store.db import SyncDB


DEDUPE_WINDOW = timedelta(days=14)
CLAIM_ASSIGNMENT_RE = re.compile(r"^\s*([a-zA-Z0-9 _.-]+)\s*(?:=|:)\s*(.+?)\s*$")
WORKFLOW_STATUSES = {
    Status.NEEDS_CONFIRMATION,
    Status.CONFIRMED,
    Status.ASSIGNED,
    Status.IN_PROGRESS,
    Status.WAITING_ON_OWNER,
    Status.WAITING_ON_EXTERNAL_TEAM,
    Status.BLOCKED,
    Status.COMPLETED,
    Status.OVERDUE,
    Status.CONTRADICTED,
    Status.APPROVED_EXCEPTION,
}


@dataclass(frozen=True)
class DedupeResult:
    item: Item
    merged: bool
    candidates: int
    compatible: int


def dedupe_or_prepare_create(item: Item, *, db: SyncDB, logger) -> DedupeResult:
    candidates = db.dedupe_candidates(
        owner_user_id=item.owner_user_id,
        subject_tags=item.subject_tags,
        since_created_at=_since_created_at(item),
    )
    compatible = [candidate for candidate in candidates if _compatible(candidate, item)]
    if len(compatible) != 1:
        if len(compatible) > 1:
            logger.warning(
                "Dedupe ambiguous incoming_item_id=%s candidate_ids=%s",
                item.id,
                ",".join(candidate.id for candidate in compatible),
            )
        return DedupeResult(
            item=item,
            merged=False,
            candidates=len(candidates),
            compatible=len(compatible),
        )

    existing = compatible[0]
    merged = merge_item(existing, item)
    return DedupeResult(
        item=merged,
        merged=True,
        candidates=len(candidates),
        compatible=1,
    )


def merge_item(existing: Item, incoming: Item) -> Item:
    status = existing.status if existing.status in WORKFLOW_STATUSES else incoming.status
    return existing.model_copy(
        update={
            "kind": incoming.kind,
            "category": incoming.category,
            "source_channel_id": incoming.source_channel_id,
            "source_message_ts": incoming.source_message_ts,
            "thread_ts": incoming.thread_ts,
            "source_permalink": incoming.source_permalink,
            "author_user_id": incoming.author_user_id,
            "owner_user_id": incoming.owner_user_id,
            "text_excerpt": incoming.text_excerpt,
            "claim": incoming.claim,
            "subject_tags": incoming.subject_tags,
            "due_date": incoming.due_date,
            "due_date_raw": incoming.due_date_raw,
            "needs_team": incoming.needs_team,
            "needs_what": incoming.needs_what,
            "needed_by": incoming.needed_by,
            "risk_level": incoming.risk_level,
            "risk_types": incoming.risk_types,
            "confidence": incoming.confidence,
            "status": status,
            "verification": incoming.verification,
            "evidence": incoming.evidence,
            "updated_at": incoming.updated_at,
        }
    )


def _compatible(existing: Item, incoming: Item) -> bool:
    if existing.kind != incoming.kind:
        return False
    if _conflicting_deadline(existing, incoming):
        return False
    if _conflicting_structured_claim(existing.claim, incoming.claim):
        return False
    return (
        existing.source_channel_id == incoming.source_channel_id
        and existing.source_message_ts == incoming.source_message_ts
    ) or _normalized_claim(existing.claim) == _normalized_claim(incoming.claim) != "" or (
        _normalized_text(existing.text_excerpt) == _normalized_text(incoming.text_excerpt)
    )


def _conflicting_deadline(existing: Item, incoming: Item) -> bool:
    existing_deadline = existing.needed_by or existing.due_date
    incoming_deadline = incoming.needed_by or incoming.due_date
    return bool(existing_deadline and incoming_deadline and existing_deadline != incoming_deadline)


def _conflicting_structured_claim(existing_claim: str | None, incoming_claim: str | None) -> bool:
    existing = _structured_claim(existing_claim)
    incoming = _structured_claim(incoming_claim)
    if existing is None or incoming is None:
        return False
    return existing[0] == incoming[0] and existing[1] != incoming[1]


def _structured_claim(claim: str | None) -> tuple[str, str] | None:
    if not claim:
        return None
    match = CLAIM_ASSIGNMENT_RE.match(claim)
    if match is None:
        return None
    key = _normalize_token(match.group(1))
    value = _normalize_token(match.group(2))
    if not key or not value:
        return None
    return key, value


def _normalized_claim(claim: str | None) -> str:
    structured = _structured_claim(claim)
    if structured is not None:
        return f"{structured[0]}={structured[1]}"
    return _normalized_text(claim or "")


def _normalized_text(value: str) -> str:
    return _normalize_token(value)


def _normalize_token(value: str) -> str:
    lowered = value.casefold().strip()
    lowered = re.sub(r"\b(the|a|an)\b", " ", lowered)
    lowered = re.sub(r"[^a-z0-9]+", " ", lowered)
    return " ".join(lowered.split())


def _since_created_at(item: Item) -> str:
    try:
        created = datetime.fromisoformat(item.created_at)
    except ValueError:
        created = datetime.now(UTC)
    if created.tzinfo is None:
        created = created.replace(tzinfo=UTC)
    return (created - DEDUPE_WINDOW).isoformat()
