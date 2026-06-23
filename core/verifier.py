from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any, Callable

from pydantic import BaseModel, Field, ValidationError

import llm
from core.company_context import (
    lookup_roadmap_entry,
    normalize_roadmap_topic,
    policy_evidence_for_item,
    render_verifier_company_context,
    roadmap_availability_date,
)
from core.redaction import redact_obj, redact_text
from integrations import github, jira
from integrations.slack_search import rts_search
from mocks import knowledge
from models.item import (
    Confidence,
    Evidence,
    EvidenceSource,
    EvidenceType,
    Item,
    Status,
    Verification,
    VerificationVerdict,
)
from slack.display import friendly_date
from store.db import SyncDB


PROMPT_PATH = Path(__file__).resolve().parents[1] / "prompts" / "verify.txt"
JIRA_KEY_RE = re.compile(r"\b[A-Z][A-Z0-9]+-\d+\b")
JIRA_URL_RE = re.compile(r"/browse/([A-Z][A-Z0-9]+-\d+)\b")
GITHUB_NUMBER_RE = re.compile(r"(?<!\w)#(\d+)\b")
GITHUB_URL_RE = re.compile(
    r"github\.com/([^/\s]+)/([^/\s]+)/(pull|issues)/(\d+)",
    re.IGNORECASE,
)
COMPLETED_JIRA_STATUSES = {"done", "closed", "resolved"}


class EvidenceUsedSchema(BaseModel):
    type: str
    ref: str
    snippet: str | None = None


class VerifySchema(BaseModel):
    verdict: VerificationVerdict
    summary: str
    evidence_used: list[EvidenceUsedSchema] = Field(default_factory=list)
    suggested_response: str | None = None


@dataclass(frozen=True)
class VerificationResult:
    item: Item
    transient_evidence: list[Evidence]


@dataclass(frozen=True)
class IntegrationSettings:
    use_mocks: bool = True
    github_token: str = ""
    jira_base_url: str = ""
    jira_email: str = ""
    jira_api_token: str = ""


def render_verify_prompt(
    item: Item,
    evidence: list[Evidence],
    company_context_json: str = "{}",
) -> str:
    template = PROMPT_PATH.read_text(encoding="utf-8")
    item_json = json.dumps(redact_obj(item.model_dump(mode="json")), separators=(",", ":"))
    evidence_json = json.dumps(
        redact_obj([entry.model_dump(mode="json") for entry in evidence]),
        separators=(",", ":"),
    )
    return (
        template.replace("{item_json}", item_json)
        .replace("{evidence_json}", evidence_json)
        .replace("{company_context_json}", company_context_json)
    )


def verify_item(
    item: Item,
    *,
    db: SyncDB,
    user_client,
    logger,
    settings: IntegrationSettings | None = None,
    chat_json_fn: Callable[[str, type[VerifySchema]], object] = llm.chat_json,
) -> VerificationResult:
    active_settings = settings or IntegrationSettings()
    transient_evidence, persistent_evidence, checked_sources, completion_found = gather_evidence(
        item,
        db=db,
        user_client=user_client,
        logger=logger,
        settings=active_settings,
    )
    all_evidence = [*transient_evidence, *persistent_evidence]
    logger.info(
        "Verification evidence gathered item_id=%s persistent=%s transient_rts=%s checked_sources=%s",
        item.id,
        len(persistent_evidence),
        len(transient_evidence),
        ",".join(checked_sources) if checked_sources else "none",
    )

    forced = _date_roadmap_contradiction(item, persistent_evidence, db=db)
    if not all_evidence and forced is None:
        return VerificationResult(
            item=_apply_verification(
                item,
                verdict=VerificationVerdict.UNKNOWN,
                summary="no confident evidence found",
                suggested_response=None,
                checked_sources=checked_sources or ["none"],
                persistent_evidence=[],
                completion_found=False,
            ),
            transient_evidence=[],
        )

    parsed = _call_verify_llm(item, all_evidence, db, chat_json_fn, logger)
    if parsed is None:
        verdict = VerificationVerdict.UNKNOWN
        summary = "no confident evidence found"
        suggested_response = None
    else:
        verdict = parsed.verdict
        summary = parsed.summary
        suggested_response = parsed.suggested_response

    if forced is not None:
        verdict = VerificationVerdict.CONTRADICTED
        summary = forced["summary"]
        suggested_response = forced["suggested_response"]

    logger.info(
        "Verification result item_id=%s verdict=%s forced_roadmap=%s",
        item.id,
        verdict.value,
        forced is not None,
    )
    return VerificationResult(
        item=_apply_verification(
            item,
            verdict=verdict,
            summary=summary,
            suggested_response=suggested_response,
            checked_sources=checked_sources or ["none"],
            persistent_evidence=persistent_evidence,
            completion_found=completion_found,
        ),
        transient_evidence=transient_evidence,
    )


def gather_evidence(
    item: Item,
    *,
    db: SyncDB,
    user_client,
    logger,
    settings: IntegrationSettings,
) -> tuple[list[Evidence], list[Evidence], list[str], bool]:
    checked_sources: list[str] = []
    transient: list[Evidence] = []
    persistent: list[Evidence] = []
    completion_found = False
    query = _keyword_query(item)

    try:
        rts_evidence = rts_search(query, user_client, logger)
    except Exception as exc:
        logger.error("RTS evidence gathering failed error=%s", exc)
        rts_evidence = []
    if rts_evidence:
        checked_sources.append(EvidenceSource.RTS.value)
        transient.extend(rts_evidence[:5])

    team = db.team_for_channel(item.source_channel_id)
    repo = team.github_repo if team is not None else None
    jira_project = team.jira_project_key if team is not None else None
    targets = resolve_targets(item)

    try:
        roadmap = _lookup_roadmap(item, db)
        if roadmap is not None:
            checked_sources.append(EvidenceSource.DOCS.value)
            persistent.append(roadmap)
    except Exception as exc:
        logger.warning("Roadmap lookup failed item_id=%s error=%s", item.id, exc)

    try:
        policy_evidence = _lookup_policy_evidence(item, db)
        if policy_evidence:
            checked_sources.append(EvidenceSource.DOCS.value)
            persistent.extend(policy_evidence)
    except Exception as exc:
        logger.warning("Policy lookup failed item_id=%s error=%s", item.id, exc)

    try:
        jira_evidence, jira_completed = _lookup_jira_evidence(
            item,
            targets=targets,
            project_key=jira_project,
            settings=settings,
        )
        if jira_evidence is not None:
            checked_sources.append(EvidenceSource.MOCK.value if settings.use_mocks else EvidenceSource.JIRA.value)
            persistent.append(jira_evidence)
            completion_found = completion_found or jira_completed
    except Exception as exc:
        logger.warning("Jira lookup failed item_id=%s error=%s", item.id, exc)

    try:
        github_evidence, github_completed = _lookup_github_evidence(
            item,
            targets=targets,
            repo=repo,
            settings=settings,
        )
        if github_evidence is not None:
            checked_sources.append(EvidenceSource.MOCK.value if settings.use_mocks else EvidenceSource.GITHUB.value)
            persistent.append(github_evidence)
            completion_found = completion_found or github_completed
    except Exception as exc:
        logger.warning("GitHub lookup failed item_id=%s error=%s", item.id, exc)

    return transient, _dedupe_evidence(persistent), _dedupe_strings(checked_sources), completion_found


def resolve_targets(item: Item) -> dict[str, Any]:
    text = "\n".join(
        part
        for part in [
            item.text_excerpt,
            item.claim or "",
            " ".join(item.subject_tags),
            item.source_permalink,
        ]
        if part
    )
    jira_keys = [*JIRA_URL_RE.findall(text), *JIRA_KEY_RE.findall(text)]
    github_urls = GITHUB_URL_RE.findall(text)
    github_numbers = [int(value) for value in GITHUB_NUMBER_RE.findall(text)]
    return {
        "jira_key": jira_keys[0] if jira_keys else None,
        "github_url": github_urls[0] if github_urls else None,
        "github_number": github_numbers[0] if github_numbers else None,
    }


def _call_verify_llm(
    item: Item,
    evidence: list[Evidence],
    db: SyncDB,
    chat_json_fn: Callable[[str, type[VerifySchema]], object],
    logger,
) -> VerifySchema | None:
    prompt = render_verify_prompt(item, evidence, render_verifier_company_context(db))
    try:
        raw = chat_json_fn(prompt, VerifySchema)
        if raw is None:
            return None
        return raw if isinstance(raw, VerifySchema) else VerifySchema.model_validate(raw)
    except (TypeError, ValueError, ValidationError) as exc:
        logger.warning("Verification LLM output invalid item_id=%s error=%s", item.id, exc)
        return None
    except Exception as exc:
        logger.warning("Verification LLM call failed item_id=%s error=%s", item.id, exc)
        return None


def _apply_verification(
    item: Item,
    *,
    verdict: VerificationVerdict,
    summary: str,
    suggested_response: str | None,
    checked_sources: list[str],
    persistent_evidence: list[Evidence],
    completion_found: bool,
) -> Item:
    status = item.status
    confidence = item.confidence
    if verdict == VerificationVerdict.CONTRADICTED:
        status = Status.CONTRADICTED
        confidence = Confidence.CONFLICTING_EVIDENCE

    existing_persistent = [
        entry for entry in item.evidence if entry.source != EvidenceSource.RTS
    ]
    evidence = _dedupe_evidence([*existing_persistent, *persistent_evidence])
    if completion_found:
        status = Status.COMPLETED
    return item.model_copy(
        update={
            "verification": Verification(
                verdict=verdict,
                summary=summary,
                suggested_response=suggested_response,
                checked_source=",".join(_dedupe_strings(checked_sources)),
            ),
            "evidence": evidence,
            "status": status,
            "confidence": confidence,
            "updated_at": datetime.now(UTC).isoformat(),
        }
    )


def _keyword_query(item: Item) -> str:
    pieces = [
        item.claim or "",
        item.text_excerpt,
        " ".join(item.subject_tags),
    ]
    return " ".join(piece for piece in pieces if piece).strip()[:500]


def _lookup_roadmap(item: Item, db: SyncDB) -> Evidence | None:
    for subject in _roadmap_lookup_terms(item):
        entry = lookup_roadmap_entry(db, subject)
        if entry is not None:
            return Evidence(
                type=EvidenceType.ROADMAP_REFERENCE,
                ref=redact_text(entry.ref),
                snippet=redact_text(entry.snippet or f"{entry.topic} — {entry.status} {entry.timeframe}"),
                source=EvidenceSource.DOCS,
                transient=False,
            )
    return None


def _lookup_policy_evidence(item: Item, db: SyncDB) -> list[Evidence]:
    text = _keyword_query(item)
    return [
        Evidence(
            type=EvidenceType.RELATED_FILE,
            ref=redact_text(result["ref"]),
            snippet=redact_text(result["snippet"]),
            source=EvidenceSource.DOCS,
            transient=False,
        )
        for result in policy_evidence_for_item(db, text)
    ]


def _lookup_jira_evidence(
    item: Item,
    *,
    targets: dict[str, Any],
    project_key: str | None,
    settings: IntegrationSettings,
) -> tuple[Evidence | None, bool]:
    if not project_key and not settings.use_mocks:
        return None, False
    lookup = knowledge.lookup_jira if settings.use_mocks else jira.lookup_jira
    query = targets.get("jira_key") or _keyword_query(item)
    if not query:
        return None, False
    result = lookup(
        query,
        project_key=project_key,
        base_url=settings.jira_base_url,
        email=settings.jira_email,
        api_token=settings.jira_api_token,
    )
    return (
        _evidence_from_result(
            result,
            source=EvidenceSource.MOCK if settings.use_mocks else EvidenceSource.JIRA,
        ),
        bool(targets.get("jira_key")) and _jira_result_is_closed(result),
    )


def _lookup_github_evidence(
    item: Item,
    *,
    targets: dict[str, Any],
    repo: str | None,
    settings: IntegrationSettings,
) -> tuple[Evidence | None, bool]:
    if not repo and not settings.use_mocks:
        return None, False
    lookup = knowledge.lookup_github if settings.use_mocks else github.lookup_github
    github_url = targets.get("github_url")
    pull_number = None
    issue_number = None
    if github_url is not None:
        _owner, _repo, kind, number = github_url
        if kind.lower() == "pull":
            pull_number = int(number)
        else:
            issue_number = int(number)
    elif targets.get("github_number") is not None:
        issue_number = targets["github_number"]

    result = lookup(
        _keyword_query(item),
        repo=repo,
        token=settings.github_token,
        issue_number=issue_number,
        pull_number=pull_number,
    )
    explicit_target = github_url is not None or targets.get("github_number") is not None
    return (
        _evidence_from_result(
            result,
            source=EvidenceSource.MOCK if settings.use_mocks else EvidenceSource.GITHUB,
        ),
        explicit_target and _github_result_is_closed(result),
    )


def _evidence_from_result(result: dict[str, Any], *, source: EvidenceSource) -> Evidence | None:
    if not result.get("found"):
        return None
    source_type = str(result.get("source_type") or "")
    evidence_type = {
        "roadmap": EvidenceType.ROADMAP_REFERENCE,
        "jira": EvidenceType.JIRA_TICKET,
        "github": EvidenceType.GITHUB_PR,
        "github_pr": EvidenceType.GITHUB_PR,
        "github_issue": EvidenceType.GITHUB_ISSUE,
    }.get(source_type, EvidenceType.ROADMAP_REFERENCE)
    return Evidence(
        type=evidence_type,
        ref=redact_text(str(result.get("ref") or source_type or source.value)),
        snippet=redact_text(result.get("snippet")) if result.get("snippet") is not None else None,
        source=source,
        transient=False,
    )


def _jira_result_is_closed(result: dict[str, Any]) -> bool:
    if not result.get("found"):
        return False
    return str(result.get("status") or "").casefold() in COMPLETED_JIRA_STATUSES


def _github_result_is_closed(result: dict[str, Any]) -> bool:
    if not result.get("found"):
        return False
    if result.get("merged") is True:
        return True
    source_type = str(result.get("source_type") or "").casefold()
    status = str(result.get("status") or "").casefold()
    return source_type == "github_issue" and status == "closed"


def _date_roadmap_contradiction(
    item: Item,
    evidence: list[Evidence],
    *,
    db: SyncDB,
) -> dict[str, str] | None:
    promised = _parse_iso_date(item.due_date or item.needed_by)
    if promised is None:
        return None
    for subject in _roadmap_lookup_terms(item):
        entry = lookup_roadmap_entry(db, subject)
        if entry is None:
            continue
        available = roadmap_availability_date(entry, default_year=promised.year)
        if available is None:
            continue
        if promised < available and any(evidence_entry.ref == entry.ref for evidence_entry in evidence):
            label = normalize_roadmap_topic(subject) or entry.topic
            return {
                "summary": (
                    f"Roadmap lists {label} for {entry.timeframe}, "
                    f"later than the promised {friendly_date(promised.isoformat())}."
                ),
                "suggested_response": (
                    f"{label} is on the roadmap; I should confirm the exact "
                    "timeline before committing to a date."
                ),
            }
    return None


def _roadmap_lookup_terms(item: Item) -> list[str]:
    terms = []
    for value in [*item.subject_tags, item.text_excerpt, item.claim or ""]:
        for term in _roadmap_terms_from_text(value):
            if term and term not in terms:
                terms.append(term)
    return terms


def _roadmap_terms_from_text(value: str) -> list[str]:
    clean = _clean_roadmap_term(value)
    terms = [clean] if clean else []
    for token in re.split(r"[^a-z0-9]+", clean):
        if token and token not in terms:
            terms.append(token)
    return terms


def _clean_roadmap_term(value: str) -> str:
    clean = value.casefold().strip()
    clean = clean.replace("feature:", "")
    clean = re.sub(r"[\s_]+", "-", clean)
    clean = re.sub(r"[^a-z0-9-]+", "-", clean)
    clean = re.sub(r"-{2,}", "-", clean).strip("-")
    return clean


def _parse_iso_date(value: str | None) -> date | None:
    if not value:
        return None
    try:
        return date.fromisoformat(value)
    except ValueError:
        return None


def _dedupe_evidence(evidence: list[Evidence]) -> list[Evidence]:
    deduped = []
    seen = set()
    for entry in evidence:
        if entry.source == EvidenceSource.RTS:
            continue
        key = (entry.source.value, entry.type.value, entry.ref)
        if key in seen:
            continue
        seen.add(key)
        deduped.append(entry)
    return deduped


def _dedupe_strings(values: list[str]) -> list[str]:
    deduped = []
    seen = set()
    for value in values:
        if value in seen:
            continue
        seen.add(value)
        deduped.append(value)
    return deduped
