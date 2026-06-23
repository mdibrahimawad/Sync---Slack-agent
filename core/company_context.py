from __future__ import annotations

import json
import re
from datetime import date
from pathlib import Path
from typing import Any

from core.redaction import redact_obj, redact_text
from models.company import CompanyContext, PolicyRule, RoadmapEntry
from store.db import SyncDB


FALLBACK_ROADMAP = (
    RoadmapEntry(
        topic="sso",
        status="planned",
        timeframe="Q4 2026",
        ref="roadmap#sso",
        aliases=["single sign-on", "enterprise login", "feature:sso"],
        snippet="SSO — planned Q4 2026",
    ),
)
QUARTER_END_MONTH_DAY = {
    "Q1": (3, 31),
    "Q2": (6, 30),
    "Q3": (9, 30),
    "Q4": (12, 31),
}


def normalize_roadmap_topic(value: str) -> str:
    clean = value.casefold().strip()
    if ":" in clean:
        clean = clean.split(":", 1)[1]
    clean = re.sub(r"[\s_]+", "-", clean)
    clean = re.sub(r"[^a-z0-9-]+", "-", clean)
    clean = re.sub(r"-{2,}", "-", clean).strip("-")
    return clean


def load_roadmap_entries(path: str | Path) -> list[RoadmapEntry]:
    config_path = Path(path)
    if not config_path.exists():
        return []
    try:
        raw = json.loads(config_path.read_text(encoding="utf-8").strip() or "{}")
    except (OSError, json.JSONDecodeError, TypeError, ValueError):
        return []
    entries = _roadmap_payload(raw)
    return [entry for entry in (_roadmap_entry_from_raw(key, value) for key, value in entries) if entry is not None]


def load_company_roadmap_from_config(db: SyncDB, path: str | Path, logger) -> int:
    entries = load_roadmap_entries(path)
    if not entries:
        entries = list(FALLBACK_ROADMAP)
        logger.info("Loaded built-in company roadmap fallback count=%s", len(entries))
    else:
        logger.info("Loaded company roadmap config path=%s count=%s", path, len(entries))
    db.replace_company_roadmap(entries)
    return len(entries)


def company_context(db: SyncDB) -> CompanyContext:
    roadmap = db.list_company_roadmap()
    if not roadmap:
        roadmap = list(FALLBACK_ROADMAP)
    return CompanyContext(profile=db.get_company_profile(), roadmap=roadmap)


def lookup_roadmap_entry(db: SyncDB, subject: str) -> RoadmapEntry | None:
    needle = normalize_roadmap_topic(subject)
    if not needle:
        return None
    for entry in company_context(db).roadmap:
        candidates = [entry.topic, *entry.aliases]
        if any(normalize_roadmap_topic(candidate) == needle for candidate in candidates):
            return entry
    return None


def roadmap_availability_date(entry: RoadmapEntry, *, default_year: int) -> date | None:
    timeframe = entry.timeframe.strip()
    try:
        return date.fromisoformat(timeframe)
    except ValueError:
        pass

    match = re.search(r"\b(Q[1-4])(?:\s+(\d{4}))?\b", timeframe, re.IGNORECASE)
    if match is None:
        return None
    quarter = match.group(1).upper()
    year = int(match.group(2)) if match.group(2) else default_year
    month_day = QUARTER_END_MONTH_DAY[quarter]
    return date(year, month_day[0], month_day[1])


def render_detector_company_context(db: SyncDB) -> str:
    context = company_context(db)
    profile = context.profile
    payload = {
        "company_name": profile.name,
        "description": profile.description,
        "vocabulary": profile.vocabulary,
    }
    return json.dumps(redact_obj(payload), separators=(",", ":"))


def render_verifier_company_context(db: SyncDB) -> str:
    context = company_context(db)
    profile = context.profile
    payload = {
        "company_name": profile.name,
        "description": profile.description,
        "vocabulary": profile.vocabulary,
        "policies": [policy.model_dump(mode="json") for policy in profile.policies],
        "roadmap": [entry.model_dump(mode="json") for entry in context.roadmap],
    }
    return json.dumps(redact_obj(payload), separators=(",", ":"))


def policy_evidence_for_item(db: SyncDB, text: str) -> list[dict[str, str]]:
    profile = db.get_company_profile()
    item_tokens = _tokens(text)
    evidence = []
    for policy in profile.policies:
        policy_tokens = _tokens(policy.text)
        if item_tokens and policy_tokens and item_tokens & policy_tokens:
            evidence.append(
                {
                    "ref": f"policy:{policy.id}",
                    "snippet": redact_text(policy.text),
                }
            )
    return evidence


def parse_vocabulary_lines(value: str) -> dict[str, list[str]]:
    vocabulary: dict[str, list[str]] = {}
    for line in value.splitlines():
        clean = line.strip()
        if not clean:
            continue
        if ":" in clean:
            term, aliases = clean.split(":", 1)
            vocabulary[term.strip()] = [part.strip() for part in aliases.split(",") if part.strip()]
        else:
            vocabulary[clean] = []
    return vocabulary


def render_vocabulary_lines(vocabulary: dict[str, list[str]]) -> str:
    lines = []
    for term, aliases in vocabulary.items():
        if aliases:
            lines.append(f"{term}: {', '.join(aliases)}")
        else:
            lines.append(term)
    return "\n".join(lines)


def parse_policy_lines(value: str) -> list[PolicyRule]:
    policies = []
    for index, line in enumerate((line.strip() for line in value.splitlines() if line.strip()), start=1):
        policies.append(PolicyRule(id=f"policy-{index}", text=line))
    return policies


def render_policy_lines(policies: list[PolicyRule]) -> str:
    return "\n".join(policy.text for policy in policies)


def _roadmap_payload(raw: Any) -> list[tuple[str, Any]]:
    if isinstance(raw, dict):
        roadmap = raw.get("roadmap", raw)
        if isinstance(roadmap, dict):
            return list(roadmap.items())
        if isinstance(roadmap, list):
            return [(str(index), entry) for index, entry in enumerate(roadmap)]
    if isinstance(raw, list):
        return [(str(index), entry) for index, entry in enumerate(raw)]
    return []


def _roadmap_entry_from_raw(key: str, value: Any) -> RoadmapEntry | None:
    if not isinstance(value, dict):
        return None
    topic = normalize_roadmap_topic(str(value.get("topic") or key))
    if not topic:
        return None
    status = str(value.get("status") or "").strip()
    timeframe = str(value.get("timeframe") or value.get("quarter") or "").strip()
    if not status or not timeframe:
        return None
    aliases = value.get("aliases") or []
    if not isinstance(aliases, list):
        aliases = []
    return RoadmapEntry(
        topic=topic,
        status=status,
        timeframe=timeframe,
        ref=str(value.get("ref") or f"roadmap:{topic}"),
        aliases=[str(alias) for alias in aliases if str(alias).strip()],
        snippet=str(value.get("snippet") or f"{topic} — {status} {timeframe}"),
    )


def _tokens(value: str) -> set[str]:
    return {
        token
        for token in re.split(r"[^a-z0-9]+", value.casefold())
        if len(token) >= 3
    }
