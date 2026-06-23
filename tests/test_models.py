import pytest
from pydantic import ValidationError

from models.contradiction import Contradiction
from models.item import (
    Category,
    Confidence,
    EscalationTier,
    Evidence,
    EvidenceSource,
    EvidenceType,
    Item,
    ItemKind,
    RiskLevel,
    RiskType,
    Status,
    Surface,
    Verification,
    VerificationVerdict,
)
from models.team import Team


def test_enum_values_match_glossary() -> None:
    assert [value.value for value in ItemKind] == [
        "commitment",
        "decision",
        "dependency",
    ]
    assert [value.value for value in Category] == [
        "Follow-up",
        "Delivery promise",
        "Product promise",
        "Bug-fix ETA",
        "Customer commitment",
        "Pricing commitment",
        "Legal/security claim",
        "Approval request",
        "Handoff",
        "Deadline",
        "Blocker",
        "Decision",
        "Dependency",
    ]
    assert [value.value for value in RiskLevel] == ["low", "medium", "high"]
    assert [value.value for value in RiskType] == [
        "Revenue risk",
        "Churn risk",
        "Legal risk",
        "Security risk",
        "SLA risk",
        "Reputation risk",
        "Executive visibility",
        "Compliance risk",
        "Deadline risk",
        "Customer trust risk",
        "Cross-team risk",
    ]
    assert [value.value for value in Status] == [
        "Detected",
        "Needs confirmation",
        "Confirmed",
        "Assigned",
        "In progress",
        "Waiting on owner",
        "Waiting on external team",
        "Blocked",
        "Completed",
        "Overdue",
        "Contradicted",
        "Cancelled",
        "Approved exception",
    ]
    assert [value.value for value in Confidence] == [
        "Explicit",
        "Implied",
        "Possible",
        "Unsupported claim",
        "Conflicting evidence",
        "Needs human review",
    ]
    assert [value.value for value in EvidenceType] == [
        "Source message",
        "Thread permalink",
        "Related file",
        "Related canvas",
        "Jira ticket",
        "GitHub issue",
        "GitHub PR",
        "Roadmap reference",
        "Previous similar item",
        "Support ticket",
    ]
    assert [value.value for value in EvidenceSource] == [
        "rts",
        "github",
        "jira",
        "docs",
        "mock",
    ]
    assert [value.value for value in VerificationVerdict] == [
        "Supported",
        "Unsupported",
        "Contradicted",
        "Unknown",
    ]
    assert [value.value for value in EscalationTier] == [
        "gentle",
        "reminder",
        "active",
        "urgent",
    ]
    assert [value.value for value in Surface] == [
        "thread_reply",
        "ephemeral",
        "dm",
        "team_channel",
        "ledger",
    ]


def test_bad_enum_values_fail_validation() -> None:
    with pytest.raises(ValidationError):
        Item.model_validate(
            {
                "kind": "promise",
                "category": "Product promise",
                "source_channel_id": "C1",
                "source_message_ts": "123.456",
                "source_permalink": "https://slack.example/message",
                "author_user_id": "U1",
                "owner_user_id": "U1",
                "text_excerpt": "We can support SSO by the end of June.",
                "risk_level": "high",
                "risk_types": ["Deadline risk"],
                "confidence": "Explicit",
            }
        )


def test_models_serialize_and_deserialize() -> None:
    evidence = Evidence(
        type=EvidenceType.ROADMAP_REFERENCE,
        ref="roadmap#sso",
        snippet="SSO planned Q4 2026",
        source=EvidenceSource.MOCK,
    )
    rts_evidence = Evidence(
        type=EvidenceType.PREVIOUS_SIMILAR_ITEM,
        ref="https://slack.example/thread",
        snippet="prior thread",
        source=EvidenceSource.RTS,
        transient=True,
    )
    verification = Verification(
        verdict=VerificationVerdict.CONTRADICTED,
        summary="Roadmap says Q4.",
        suggested_response="I will confirm the SSO timeline.",
        checked_source="mock",
    )
    item = Item(
        kind=ItemKind.COMMITMENT,
        category=Category.PRODUCT_PROMISE,
        source_channel_id="C1",
        source_message_ts="123.456",
        thread_ts=None,
        source_permalink="https://slack.example/message",
        author_user_id="U1",
        owner_user_id="U1",
        text_excerpt="We can support SSO by the end of June.",
        subject_tags=["sso", "feature:sso"],
        due_date="2026-06-30",
        due_date_raw="end of June",
        risk_level=RiskLevel.HIGH,
        risk_types=[RiskType.CUSTOMER_TRUST_RISK, RiskType.DEADLINE_RISK],
        confidence=Confidence.EXPLICIT,
        verification=verification,
        evidence=[evidence, rts_evidence],
        linked_item_ids=["item-2"],
        last_tier=EscalationTier.ACTIVE,
        last_pinged_at="2026-06-20T08:00:00+00:00",
    )

    assert item.status == Status.DETECTED
    dumped = item.model_dump(mode="json")
    loaded = Item.model_validate(dumped)
    assert loaded == item
    assert loaded.evidence[1].source == EvidenceSource.RTS
    assert loaded.evidence[1].transient is True

    team = Team(
        id="team-backend",
        name="Backend",
        channel_ids=["CBE"],
        lead_user_id="ULEAD",
        manager_user_id="UMGR",
        user_group_id="SBE",
        github_repo="acme/backend",
        jira_project_key="BE",
        aliases=["backend team"],
    )
    assert Team.model_validate(team.model_dump(mode="json")) == team

    contradiction = Contradiction(
        item_a_id="item-1",
        item_b_id="item-2",
        subject="launch-date",
        summary="The launch dates conflict.",
    )
    assert Contradiction.model_validate(contradiction.model_dump(mode="json")) == contradiction

