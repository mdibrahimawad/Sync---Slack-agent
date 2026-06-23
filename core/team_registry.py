from __future__ import annotations

import json
from pathlib import Path

from models.team import Team
from store.db import SyncDB


def _normalized(value: str) -> str:
    return value.strip().casefold()


def _single_or_none(matches: list[Team]) -> Team | None:
    if len(matches) == 1:
        return matches[0]
    return None


class TeamRegistry:
    def __init__(self, db: SyncDB, ledger_channel: str = ""):
        self.db = db
        self.ledger_channel = ledger_channel.strip()

    def all_teams(self) -> list[Team]:
        return self.db.list_teams()

    def team_for_channel(self, channel_id: str) -> Team | None:
        return self.db.team_for_channel(channel_id)

    def is_monitored(self, channel_id: str | None) -> bool:
        if not channel_id:
            return False
        if self.ledger_channel and channel_id == self.ledger_channel:
            return True
        return self.db.team_for_channel(channel_id) is not None

    def match_team(self, needs_team: str | None) -> Team | None:
        if needs_team is None or needs_team.strip() == "":
            return None

        needle = _normalized(needs_team)
        teams = self.db.list_teams()

        name_matches = [team for team in teams if _normalized(team.name) == needle]
        matched = _single_or_none(name_matches)
        if matched is not None or name_matches:
            return matched

        alias_matches = [
            team
            for team in teams
            if any(_normalized(alias) == needle for alias in team.aliases)
        ]
        matched = _single_or_none(alias_matches)
        if matched is not None or alias_matches:
            return matched

        fuzzy_matches = []
        for team in teams:
            candidates = [team.name, *team.aliases]
            if any(_contains_match(needle, candidate) for candidate in candidates):
                fuzzy_matches.append(team)
        return _single_or_none(fuzzy_matches)


def _contains_match(needle: str, candidate: str) -> bool:
    haystack = _normalized(candidate)
    return needle in haystack or haystack in needle


def load_seed_teams(path: str | Path) -> list[Team]:
    seed_path = Path(path)
    if not seed_path.exists():
        return []

    with seed_path.open(encoding="utf-8") as handle:
        payload = json.load(handle)

    entries = payload["teams"] if isinstance(payload, dict) else payload
    return [Team.model_validate(entry) for entry in entries]


def seed_teams(db: SyncDB, teams: list[Team]) -> int:
    for team in teams:
        db.upsert_team(team)
    return len(teams)


def seed_teams_from_config(db: SyncDB, path: str | Path) -> int:
    return seed_teams(db, load_seed_teams(path))

