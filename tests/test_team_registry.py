import json

from core.team_registry import TeamRegistry, load_seed_teams, seed_teams_from_config
from models.team import Team
from store.db import SyncDB


def make_team(
    *,
    team_id: str,
    name: str,
    channel_ids: list[str],
    aliases: list[str] | None = None,
) -> Team:
    return Team(
        id=team_id,
        name=name,
        channel_ids=channel_ids,
        lead_user_id=f"U{team_id}LEAD",
        manager_user_id=f"U{team_id}MGR",
        user_group_id=f"S{team_id}",
        github_repo=f"acme/{team_id}",
        jira_project_key=team_id.upper(),
        aliases=aliases or [],
    )


def test_is_monitored_reads_store_dynamically_and_ledger_channel(tmp_path) -> None:
    db = SyncDB(tmp_path / "sync.db")
    try:
        registry = TeamRegistry(db, ledger_channel="CLEDGER")

        assert registry.is_monitored("CLEDGER") is True
        assert registry.is_monitored("CUNKNOWN") is False
        assert TeamRegistry(db, ledger_channel="").is_monitored("CLEDGER") is False

        db.upsert_team(
            make_team(
                team_id="backend",
                name="Backend",
                channel_ids=["CBACKEND"],
            )
        )
        assert registry.is_monitored("CBACKEND") is True
        assert registry.team_for_channel("CBACKEND").name == "Backend"
        assert registry.is_monitored(None) is False
    finally:
        db.close()


def test_team_for_channel_returns_none_for_ambiguous_channel(tmp_path) -> None:
    db = SyncDB(tmp_path / "sync.db")
    try:
        db.upsert_team(make_team(team_id="backend", name="Backend", channel_ids=["CSHARED"]))
        db.upsert_team(make_team(team_id="frontend", name="Frontend", channel_ids=["CSHARED"]))

        registry = TeamRegistry(db)
        assert registry.team_for_channel("CSHARED") is None
        assert registry.is_monitored("CSHARED") is False
    finally:
        db.close()


def test_match_team_order_and_none_cases(tmp_path) -> None:
    db = SyncDB(tmp_path / "sync.db")
    try:
        db.upsert_team(
            make_team(
                team_id="backend",
                name="Backend",
                channel_ids=["CBACKEND"],
                aliases=["api team"],
            )
        )
        db.upsert_team(
            make_team(
                team_id="marketing",
                name="Marketing",
                channel_ids=["CMARKETING"],
                aliases=["growth"],
            )
        )
        registry = TeamRegistry(db)

        assert registry.match_team("backend").id == "backend"
        assert registry.match_team("API TEAM").id == "backend"
        assert registry.match_team("backend group").id == "backend"
        assert registry.match_team("sales") is None

        db.upsert_team(
            make_team(
                team_id="platform-ops",
                name="Platform Ops",
                channel_ids=["COPS"],
                aliases=["ops"],
            )
        )
        db.upsert_team(
            make_team(
                team_id="platform-support",
                name="Platform Support",
                channel_ids=["CSUPPORT"],
                aliases=["support"],
            )
        )
        assert registry.match_team("platform") is None
    finally:
        db.close()


def test_seed_config_loads_and_writes_through_upsert(tmp_path) -> None:
    seed_path = tmp_path / "teams.json"
    seed_payload = {
        "teams": [
            {
                "id": "team-backend",
                "name": "Backend",
                "channel_ids": ["CBACKEND"],
                "lead_user_id": "ULEAD",
                "manager_user_id": "UMGR",
                "user_group_id": "SBACKEND",
                "github_repo": "acme/backend",
                "jira_project_key": "BE",
                "aliases": ["api team"],
            }
        ]
    }
    seed_path.write_text(json.dumps(seed_payload), encoding="utf-8")

    teams = load_seed_teams(seed_path)
    assert [team.name for team in teams] == ["Backend"]

    db = SyncDB(tmp_path / "sync.db")
    try:
        assert seed_teams_from_config(db, seed_path) == 1
        loaded = db.get_team("team-backend")
        assert loaded is not None
        assert loaded.channel_ids == ["CBACKEND"]
        assert loaded.aliases == ["api team"]

        seed_payload["teams"][0]["aliases"] = ["backend"]
        seed_path.write_text(json.dumps(seed_payload), encoding="utf-8")
        assert seed_teams_from_config(db, seed_path) == 1
        assert db.get_team("team-backend").aliases == ["backend"]
    finally:
        db.close()
