from __future__ import annotations

from pydantic import BaseModel, Field


class PolicyRule(BaseModel):
    id: str
    text: str


class RoadmapEntry(BaseModel):
    topic: str
    status: str
    timeframe: str
    ref: str
    aliases: list[str] = Field(default_factory=list)
    snippet: str | None = None


class CompanyProfile(BaseModel):
    name: str = ""
    description: str = ""
    vocabulary: dict[str, list[str]] = Field(default_factory=dict)
    policies: list[PolicyRule] = Field(default_factory=list)
    updated_at: str | None = None
    updated_by: str | None = None


class CompanyContext(BaseModel):
    profile: CompanyProfile = Field(default_factory=CompanyProfile)
    roadmap: list[RoadmapEntry] = Field(default_factory=list)
