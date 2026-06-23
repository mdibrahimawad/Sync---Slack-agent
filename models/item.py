from __future__ import annotations

from datetime import UTC, datetime
from enum import Enum
from uuid import uuid4

from pydantic import BaseModel, Field


def utc_now_iso() -> str:
    return datetime.now(UTC).isoformat()


class ItemKind(str, Enum):
    COMMITMENT = "commitment"
    DECISION = "decision"
    DEPENDENCY = "dependency"


class Category(str, Enum):
    FOLLOW_UP = "Follow-up"
    DELIVERY_PROMISE = "Delivery promise"
    PRODUCT_PROMISE = "Product promise"
    BUG_FIX_ETA = "Bug-fix ETA"
    CUSTOMER_COMMITMENT = "Customer commitment"
    PRICING_COMMITMENT = "Pricing commitment"
    LEGAL_SECURITY_CLAIM = "Legal/security claim"
    APPROVAL_REQUEST = "Approval request"
    HANDOFF = "Handoff"
    DEADLINE = "Deadline"
    BLOCKER = "Blocker"
    DECISION = "Decision"
    DEPENDENCY = "Dependency"


class RiskLevel(str, Enum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"


class RiskType(str, Enum):
    REVENUE_RISK = "Revenue risk"
    CHURN_RISK = "Churn risk"
    LEGAL_RISK = "Legal risk"
    SECURITY_RISK = "Security risk"
    SLA_RISK = "SLA risk"
    REPUTATION_RISK = "Reputation risk"
    EXECUTIVE_VISIBILITY = "Executive visibility"
    COMPLIANCE_RISK = "Compliance risk"
    DEADLINE_RISK = "Deadline risk"
    CUSTOMER_TRUST_RISK = "Customer trust risk"
    CROSS_TEAM_RISK = "Cross-team risk"


class Status(str, Enum):
    DETECTED = "Detected"
    NEEDS_CONFIRMATION = "Needs confirmation"
    CONFIRMED = "Confirmed"
    ASSIGNED = "Assigned"
    IN_PROGRESS = "In progress"
    WAITING_ON_OWNER = "Waiting on owner"
    WAITING_ON_EXTERNAL_TEAM = "Waiting on external team"
    BLOCKED = "Blocked"
    COMPLETED = "Completed"
    OVERDUE = "Overdue"
    CONTRADICTED = "Contradicted"
    CANCELLED = "Cancelled"
    APPROVED_EXCEPTION = "Approved exception"


class Confidence(str, Enum):
    EXPLICIT = "Explicit"
    IMPLIED = "Implied"
    POSSIBLE = "Possible"
    UNSUPPORTED_CLAIM = "Unsupported claim"
    CONFLICTING_EVIDENCE = "Conflicting evidence"
    NEEDS_HUMAN_REVIEW = "Needs human review"


class EvidenceType(str, Enum):
    SOURCE_MESSAGE = "Source message"
    THREAD_PERMALINK = "Thread permalink"
    RELATED_FILE = "Related file"
    RELATED_CANVAS = "Related canvas"
    JIRA_TICKET = "Jira ticket"
    GITHUB_ISSUE = "GitHub issue"
    GITHUB_PR = "GitHub PR"
    ROADMAP_REFERENCE = "Roadmap reference"
    PREVIOUS_SIMILAR_ITEM = "Previous similar item"
    SUPPORT_TICKET = "Support ticket"


class EvidenceSource(str, Enum):
    RTS = "rts"
    GITHUB = "github"
    JIRA = "jira"
    DOCS = "docs"
    MOCK = "mock"


class VerificationVerdict(str, Enum):
    SUPPORTED = "Supported"
    UNSUPPORTED = "Unsupported"
    CONTRADICTED = "Contradicted"
    UNKNOWN = "Unknown"


class EscalationTier(str, Enum):
    GENTLE = "gentle"
    REMINDER = "reminder"
    ACTIVE = "active"
    URGENT = "urgent"


class Surface(str, Enum):
    THREAD_REPLY = "thread_reply"
    EPHEMERAL = "ephemeral"
    DM = "dm"
    TEAM_CHANNEL = "team_channel"
    LEDGER = "ledger"


class Evidence(BaseModel):
    type: EvidenceType
    ref: str
    snippet: str | None = None
    source: EvidenceSource
    transient: bool = False


class Verification(BaseModel):
    verdict: VerificationVerdict
    summary: str
    suggested_response: str | None = None
    checked_source: str


class Item(BaseModel):
    id: str = Field(default_factory=lambda: str(uuid4()))
    kind: ItemKind
    category: Category
    source_channel_id: str
    source_message_ts: str
    thread_ts: str | None = None
    source_permalink: str
    author_user_id: str
    owner_user_id: str
    text_excerpt: str
    claim: str | None = None
    subject_tags: list[str] = Field(default_factory=list)
    due_date: str | None = None
    due_date_raw: str | None = None
    needs_team: str | None = None
    needs_what: str | None = None
    needed_by: str | None = None
    risk_level: RiskLevel
    risk_types: list[RiskType] = Field(default_factory=list)
    confidence: Confidence
    status: Status = Status.DETECTED
    assigned_to: str | None = None
    verification: Verification | None = None
    evidence: list[Evidence] = Field(default_factory=list)
    linked_item_ids: list[str] = Field(default_factory=list)
    last_tier: EscalationTier | None = None
    last_pinged_at: str | None = None
    card_channel_id: str | None = None
    card_message_ts: str | None = None
    created_at: str = Field(default_factory=utc_now_iso)
    updated_at: str = Field(default_factory=utc_now_iso)
