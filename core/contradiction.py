from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Callable

from pydantic import BaseModel, ValidationError

import llm
from core.audit import record_audit
from models.contradiction import Contradiction
from models.item import Item, Status
from slack.display import friendly_date
from store.db import SyncDB


PROMPT_PATH = Path(__file__).resolve().parents[1] / "prompts" / "contradiction.txt"
CLAIM_ASSIGNMENT_RE = re.compile(r"^\s*([a-zA-Z0-9 _.-]+)\s*(?:=|:)\s*(.+?)\s*$")


class ContradictionSchema(BaseModel):
    contradicts: bool
    summary: str = ""


@dataclass(frozen=True)
class ContradictionResult:
    contradiction: Contradiction
    new_item: Item
    existing_item: Item


def find_and_record_contradictions(
    item: Item,
    *,
    db: SyncDB,
    logger,
    chat_json_fn: Callable[[str, type[ContradictionSchema]], object] = llm.chat_json,
) -> list[ContradictionResult]:
    results = []
    since = _candidate_since(item)
    for candidate in db.contradiction_candidates(item, since):
        if db.contradiction_exists_between(item.id, candidate.id):
            continue

        judgment = _deterministic_judgment(item, candidate)
        if judgment is None:
            judgment = _llm_judgment(item, candidate, chat_json_fn, logger)
        if judgment is None or not judgment.contradicts:
            continue

        subject = _shared_subject(item, candidate) or (item.subject_tags[0] if item.subject_tags else "")
        contradiction = Contradiction(
            item_a_id=candidate.id,
            item_b_id=item.id,
            subject=subject,
            summary=judgment.summary or "These two tracked items appear to say different things.",
        )
        db.create_contradiction(contradiction)

        updated_new = _mark_contradicted(item, candidate.id)
        updated_existing = _mark_contradicted(candidate, item.id)
        db.update_item(updated_existing)
        db.update_item(updated_new)
        record_audit(
            db,
            action="contradiction_recorded",
            item_id=updated_existing.id,
            channel_id=updated_existing.source_channel_id,
            detail=contradiction.summary,
        )
        record_audit(
            db,
            action="contradiction_recorded",
            item_id=updated_new.id,
            channel_id=updated_new.source_channel_id,
            detail=contradiction.summary,
        )
        item = updated_new
        results.append(
            ContradictionResult(
                contradiction=contradiction,
                new_item=updated_new,
                existing_item=updated_existing,
            )
        )
    return results


def render_contradiction_prompt(item_a: Item, item_b: Item) -> str:
    template = PROMPT_PATH.read_text(encoding="utf-8")
    a_json = json.dumps(item_a.model_dump(mode="json"), separators=(",", ":"))
    b_json = json.dumps(item_b.model_dump(mode="json"), separators=(",", ":"))
    return template.replace("{a_json}", a_json).replace("{b_json}", b_json)


def _candidate_since(item: Item) -> str:
    try:
        created = datetime.fromisoformat(item.created_at)
    except ValueError:
        created = datetime.now(UTC)
    if created.tzinfo is None:
        created = created.replace(tzinfo=UTC)
    return (created - timedelta(days=90)).isoformat()


def _deterministic_judgment(item_a: Item, item_b: Item) -> ContradictionSchema | None:
    subject = _shared_subject(item_a, item_b)
    if subject is None:
        return None

    if item_a.due_date and item_b.due_date and item_a.due_date != item_b.due_date:
        return ContradictionSchema(
            contradicts=True,
            summary=(
                f"Both items are about {subject}, but the dates don’t match: "
                f"{friendly_date(item_b.due_date)} vs {friendly_date(item_a.due_date)}."
            ),
        )

    claim_a = _structured_claim(item_a.claim)
    claim_b = _structured_claim(item_b.claim)
    if claim_a is None or claim_b is None:
        return None
    key_a, value_a = claim_a
    key_b, value_b = claim_b
    if key_a == key_b and value_a != value_b:
        return ContradictionSchema(
            contradicts=True,
            summary=f"Both items mention {key_a}, but they give different answers.",
        )
    return None


def _llm_judgment(
    item_a: Item,
    item_b: Item,
    chat_json_fn: Callable[[str, type[ContradictionSchema]], object],
    logger,
) -> ContradictionSchema | None:
    try:
        raw = chat_json_fn(render_contradiction_prompt(item_a, item_b), ContradictionSchema)
        if raw is None:
            return None
        return raw if isinstance(raw, ContradictionSchema) else ContradictionSchema.model_validate(raw)
    except (TypeError, ValueError, ValidationError) as exc:
        logger.warning(
            "Contradiction LLM output invalid item_a=%s item_b=%s error=%s",
            item_a.id,
            item_b.id,
            exc,
        )
        return None
    except Exception as exc:
        logger.warning(
            "Contradiction LLM call failed item_a=%s item_b=%s error=%s",
            item_a.id,
            item_b.id,
            exc,
        )
        return None


def _mark_contradicted(item: Item, linked_item_id: str) -> Item:
    linked = list(item.linked_item_ids)
    if linked_item_id not in linked:
        linked.append(linked_item_id)
    return item.model_copy(
        update={
            "status": Status.CONTRADICTED,
            "linked_item_ids": linked,
            "updated_at": datetime.now(UTC).isoformat(),
        }
    )


def _shared_subject(item_a: Item, item_b: Item) -> str | None:
    subjects_b = set(item_b.subject_tags)
    for subject in item_a.subject_tags:
        if subject in subjects_b:
            return subject
    return None


def _structured_claim(claim: str | None) -> tuple[str, str] | None:
    if not claim:
        return None
    match = CLAIM_ASSIGNMENT_RE.match(claim)
    if match is None:
        return None
    key = _normalize_claim_token(match.group(1))
    value = _normalize_claim_token(match.group(2))
    if not key or not value:
        return None
    return key, value


def _normalize_claim_token(value: str) -> str:
    lowered = value.casefold().strip()
    lowered = re.sub(r"\b(the|a|an)\b", " ", lowered)
    lowered = re.sub(r"[^a-z0-9]+", " ", lowered)
    return " ".join(lowered.split())
