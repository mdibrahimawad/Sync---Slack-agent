from __future__ import annotations

import re
from dataclasses import dataclass
from difflib import get_close_matches
from pathlib import Path
from typing import Callable, TypeVar

from pydantic import BaseModel, Field, ValidationError

import llm
from core.dates import resolve_due
from core.redaction import redact_text
from core.team_registry import TeamRegistry
from models.item import (
    Category,
    Confidence,
    Item,
    ItemKind,
    RiskLevel,
    RiskType,
)


PROMPT_PATH = Path(__file__).resolve().parents[1] / "prompts" / "detect.txt"
CHECKABLE_STATUS_RE = re.compile(r"\b(done|merged|fixed|shipped)\b", re.IGNORECASE)
MENTION_RE = re.compile(r"<@([A-Z0-9]+)>")
DIRECTIVE_RE = re.compile(
    r"<@[A-Z0-9]+>\s*(?:can you|could you|please|pls|will you|would you|"
    r"finish|fix|send|ship|follow up|take|handle|own|do|complete|support|update)\b",
    re.IGNORECASE,
)
VERIFY_CATEGORIES = {
    Category.PRODUCT_PROMISE,
    Category.PRICING_COMMITMENT,
    Category.LEGAL_SECURITY_CLAIM,
    Category.BUG_FIX_ETA,
    Category.CUSTOMER_COMMITMENT,
}


EnumT = TypeVar("EnumT")


class DetectItemSchema(BaseModel):
    kind: str
    category: str
    text_excerpt: str
    claim: str | None = None
    subject_tags: list[str] = Field(default_factory=list)
    owner: str | None = None
    due_date_raw: str | None = None
    needs_team: str | None = None
    needs_what: str | None = None
    risk_level: str
    risk_types: list[str] = Field(default_factory=list)
    confidence: str
    needs_verification: bool = False
    reasoning: str = ""


class DetectSchema(BaseModel):
    items: list[DetectItemSchema] = Field(default_factory=list)


@dataclass(frozen=True)
class DetectorContext:
    message_datetime_iso: str
    author_tz: str
    channel_name: str
    channel_id: str
    known_team_names: list[str]
    author_user_id: str
    source_message_ts: str
    thread_ts: str | None
    source_permalink: str
    thread_context: str = ""
    company_context: str = ""


@dataclass(frozen=True)
class DetectedItem:
    item: Item
    needs_verification: bool
    reasoning: str


def normalize_subject_tag(tag: str) -> str:
    value = tag.strip().lower()
    feature_prefix = ""
    if value.startswith("feature:"):
        feature_prefix = "feature:"
        value = value[len("feature:") :]
    value = re.sub(r"[\s_]+", "-", value)
    value = re.sub(r"[^a-z0-9-]+", "", value)
    value = re.sub(r"-{2,}", "-", value).strip("-")
    if not value:
        return ""
    return f"{feature_prefix}{value}"


def normalize_subject_tags(tags: list[str]) -> list[str]:
    normalized = []
    seen = set()
    for tag in tags:
        clean = normalize_subject_tag(tag)
        if clean and clean not in seen:
            normalized.append(clean)
            seen.add(clean)
        if len(normalized) == 4:
            break
    return normalized


def render_detect_prompt(message_text: str, ctx: DetectorContext) -> str:
    template = PROMPT_PATH.read_text(encoding="utf-8")
    replacements = {
        "{known_team_names}": ", ".join(ctx.known_team_names),
        "{message_datetime_iso}": ctx.message_datetime_iso,
        "{author_tz}": ctx.author_tz,
        "{channel_name}": ctx.channel_name,
        "{message_text}": redact_text(message_text)[:4000],
    }
    prompt = template
    for placeholder, value in replacements.items():
        prompt = prompt.replace(placeholder, value)
    if ctx.company_context:
        prompt = prompt.replace(
            "KNOWN_TEAMS:",
            f"COMPANY_CONTEXT:\n{ctx.company_context}\n\nKNOWN_TEAMS:",
            1,
        )
    if ctx.thread_context:
        prompt = prompt.replace(
            "<message>\n",
            f"<thread_context>\n{redact_text(ctx.thread_context)[:4000]}\n</thread_context>\n\n<message>\n",
            1,
        )
    return prompt


def resolve_owner_user_id(message_text: str, author_user_id: str) -> str:
    mentions = MENTION_RE.findall(message_text)
    unique_mentions = list(dict.fromkeys(mentions))
    if len(unique_mentions) != 1:
        return author_user_id
    if DIRECTIVE_RE.search(message_text):
        return unique_mentions[0]
    return author_user_id


def server_needs_verification(
    *,
    kind: ItemKind,
    category: Category,
    risk_level: RiskLevel,
    text: str,
    llm_suggested: bool,
) -> bool:
    required = (
        risk_level == RiskLevel.HIGH
        or category in VERIFY_CATEGORIES
        or CHECKABLE_STATUS_RE.search(text) is not None
        or kind == ItemKind.DEPENDENCY
    )
    return required or llm_suggested


def detect_items(
    message_text: str,
    ctx: DetectorContext,
    *,
    registry: TeamRegistry | None = None,
    chat_json_fn: Callable[[str, type[DetectSchema]], object] = llm.chat_json,
) -> list[DetectedItem]:
    message_text = redact_text(message_text)
    prompt = render_detect_prompt(message_text, ctx)
    try:
        raw_result = chat_json_fn(prompt, DetectSchema)
        if raw_result is None:
            return []
        result = (
            raw_result
            if isinstance(raw_result, DetectSchema)
            else DetectSchema.model_validate(raw_result)
        )
    except (TypeError, ValidationError, ValueError):
        return []

    detected = []
    for raw_item in result.items:
        try:
            item = _build_item(raw_item, message_text, ctx, registry)
        except (TypeError, ValueError, ValidationError):
            continue
        if item is None:
            continue
        detected.append(item)
    return detected


def _build_item(
    raw: DetectItemSchema,
    message_text: str,
    ctx: DetectorContext,
    registry: TeamRegistry | None,
) -> DetectedItem | None:
    needs_review = False

    kind, changed = _coerce_enum(ItemKind, raw.kind, ItemKind.COMMITMENT)
    needs_review = needs_review or changed

    category_default = {
        ItemKind.COMMITMENT: Category.FOLLOW_UP,
        ItemKind.DECISION: Category.DECISION,
        ItemKind.DEPENDENCY: Category.DEPENDENCY,
    }[kind]
    if kind == ItemKind.DECISION:
        category = Category.DECISION
    elif kind == ItemKind.DEPENDENCY:
        category = Category.DEPENDENCY
    else:
        category, changed = _coerce_enum(Category, raw.category, category_default)
        needs_review = needs_review or changed

    risk_level, changed = _coerce_enum(RiskLevel, raw.risk_level, RiskLevel.LOW)
    needs_review = needs_review or changed

    confidence, changed = _coerce_enum(
        Confidence,
        raw.confidence,
        Confidence.NEEDS_HUMAN_REVIEW,
    )
    needs_review = needs_review or changed

    risk_types = []
    for value in raw.risk_types:
        risk_type, changed = _coerce_enum(RiskType, value, None)
        if risk_type is not None:
            risk_types.append(risk_type)
        needs_review = needs_review or changed

    subject_tags = normalize_subject_tags(raw.subject_tags)
    owner_user_id = resolve_owner_user_id(message_text, ctx.author_user_id)
    due_date_raw = redact_text(raw.due_date_raw) if raw.due_date_raw is not None else None
    due_or_needed_by = resolve_due(due_date_raw, ctx.message_datetime_iso, ctx.author_tz)

    needs_team, team_changed = _resolve_needs_team(
        redact_text(raw.needs_team) if raw.needs_team is not None else None,
        ctx,
        registry,
    )
    needs_review = needs_review or team_changed

    if needs_review:
        confidence = Confidence.NEEDS_HUMAN_REVIEW

    item = Item(
        kind=kind,
        category=category,
        source_channel_id=ctx.channel_id,
        source_message_ts=ctx.source_message_ts,
        thread_ts=ctx.thread_ts,
        source_permalink=ctx.source_permalink,
        author_user_id=ctx.author_user_id,
        owner_user_id=owner_user_id,
        text_excerpt=redact_text(raw.text_excerpt),
        claim=redact_text(raw.claim) if raw.claim is not None else None,
        subject_tags=subject_tags,
        due_date=due_or_needed_by if kind != ItemKind.DEPENDENCY else None,
        due_date_raw=due_date_raw,
        needs_team=needs_team,
        needs_what=redact_text(raw.needs_what) if raw.needs_what is not None else None,
        needed_by=due_or_needed_by if kind == ItemKind.DEPENDENCY else None,
        risk_level=risk_level,
        risk_types=risk_types,
        confidence=confidence,
    )
    return DetectedItem(
        item=item,
        needs_verification=server_needs_verification(
            kind=kind,
            category=category,
            risk_level=risk_level,
            text=f"{message_text}\n{raw.text_excerpt}",
            llm_suggested=raw.needs_verification,
        ),
        reasoning=raw.reasoning,
    )


def _coerce_enum(enum_cls, value: str, default):
    values = [entry.value for entry in enum_cls]
    if value in values:
        return enum_cls(value), False

    lowered = str(value).strip().casefold()
    for entry in enum_cls:
        if entry.value.casefold() == lowered:
            return entry, False

    close = get_close_matches(str(value), values, n=1, cutoff=0.86)
    if close:
        return enum_cls(close[0]), True

    return default, True


def _resolve_needs_team(
    raw_needs_team: str | None,
    ctx: DetectorContext,
    registry: TeamRegistry | None,
) -> tuple[str | None, bool]:
    if raw_needs_team is None or raw_needs_team.strip() == "":
        return None, False

    raw = raw_needs_team.strip()
    if registry is not None:
        match = registry.match_team(raw)
        if match is None:
            return raw, True
        return match.name, False

    for team_name in ctx.known_team_names:
        if team_name.casefold() == raw.casefold():
            return team_name, False
    return raw, True
