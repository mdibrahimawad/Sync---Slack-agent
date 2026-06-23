from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum

from models.item import EscalationTier


class BeatType(str, Enum):
    CHATTER = "chatter"
    TRACK = "track"
    ESCALATE = "escalate"
    REACT = "react"


@dataclass(frozen=True)
class Persona:
    username: str
    icon_emoji: str


@dataclass(frozen=True)
class ChannelSpec:
    key: str
    label: str


@dataclass(frozen=True)
class TeamSpec:
    id: str
    name: str
    channel: str
    aliases: tuple[str, ...] = ()
    user_group_id: str | None = None
    github_repo: str | None = None
    jira_project_key: str | None = None


@dataclass(frozen=True)
class Beat:
    key: str
    type: BeatType
    channel: str | None = None
    persona: str | None = None
    text: str = ""
    delay: float | None = None
    ref: str | None = None
    tier: EscalationTier = EscalationTier.URGENT
    reaction: str = "white_check_mark"
    set_due_past: bool = True


@dataclass(frozen=True)
class Act:
    key: str
    title: str
    beats: tuple[Beat, ...]


@dataclass(frozen=True)
class DemoScript:
    personas: dict[str, Persona]
    channels: dict[str, ChannelSpec]
    teams: tuple[TeamSpec, ...]
    acts: tuple[Act, ...]


@dataclass(frozen=True)
class PlaybackOptions:
    act: str | None = None
    beat: str | None = None
    from_key: str | None = None
    to_key: str | None = None
    reset: bool = False
    dry_run: bool = False
    speed_multiplier: float = 1.0
    channel_map_override: str | None = None


@dataclass(frozen=True)
class ResolvedChannel:
    key: str
    requested_channel_id: str
    channel_id: str | None
    fallback_from: str | None = None
    skip_reason: str | None = None


@dataclass(frozen=True)
class PostedRef:
    channel_id: str
    message_ts: str


@dataclass(frozen=True)
class BeatOutcome:
    act_key: str
    beat_key: str
    beat_type: BeatType
    status: str
    message: str
    channel_id: str | None = None
    message_ts: str | None = None
    item_ids: tuple[str, ...] = ()


@dataclass
class PlaybackState:
    posted_refs: dict[str, PostedRef] = field(default_factory=dict)
    item_refs: dict[str, tuple[str, ...]] = field(default_factory=dict)
    customize_supported: bool | None = None


@dataclass(frozen=True)
class PlaybackResult:
    outcomes: tuple[BeatOutcome, ...]

    @property
    def succeeded(self) -> int:
        return sum(1 for outcome in self.outcomes if outcome.status == "succeeded")

    @property
    def failed(self) -> int:
        return sum(1 for outcome in self.outcomes if outcome.status == "failed")

    @property
    def skipped(self) -> int:
        return sum(1 for outcome in self.outcomes if outcome.status == "skipped")
