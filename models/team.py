from __future__ import annotations

from pydantic import BaseModel, Field


class Team(BaseModel):
    id: str
    name: str
    channel_ids: list[str] = Field(default_factory=list)
    lead_user_id: str
    manager_user_id: str
    user_group_id: str | None = None
    github_repo: str | None = None
    jira_project_key: str | None = None
    aliases: list[str] = Field(default_factory=list)

