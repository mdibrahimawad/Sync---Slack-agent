from __future__ import annotations

from datetime import UTC, datetime
from uuid import uuid4

from pydantic import BaseModel, Field


def utc_now_iso() -> str:
    return datetime.now(UTC).isoformat()


class Contradiction(BaseModel):
    id: str = Field(default_factory=lambda: str(uuid4()))
    item_a_id: str
    item_b_id: str
    subject: str
    summary: str
    created_at: str = Field(default_factory=utc_now_iso)

