from listeners.commands import (
    COMPANY_CALLBACK_ID,
    SETUP_CALLBACK_ID,
    _can_edit_company_context,
    build_company_modal,
    build_setup_modal,
    company_profile_from_submission,
    save_team_from_setup_submission,
    team_from_setup_submission,
)
from models.team import Team
from store.db import SyncDB


class RecordingDB:
    def __init__(self) -> None:
        self.teams = []

    def upsert_team(self, team) -> None:
        self.teams.append(team)


def setup_view() -> dict:
    return {
        "state": {
            "values": {
                "id": {"value": {"value": "team-backend"}},
                "name": {"value": {"value": "Backend"}},
                "channel_ids": {"value": {"value": "CBACKEND, CAPI"}},
                "lead_user_id": {"value": {"selected_user": "ULEAD"}},
                "manager_user_id": {"value": {"selected_user": "UMGR"}},
                "user_group_id": {"value": {"value": "SBACKEND"}},
                "github_repo": {"value": {"value": "acme/backend"}},
                "jira_project_key": {"value": {"value": "BE"}},
                "aliases": {"value": {"value": "api team, platform backend"}},
            }
        }
    }


def company_view(
    *,
    name: str = "Vela",
    description: str = "B2B SaaS platform",
    vocabulary: str = "sso: single sign-on, enterprise login",
    policies: str = "Never guarantee uptime above 99.9%",
) -> dict:
    return {
        "state": {
            "values": {
                "company_name": {"value": {"value": name}},
                "company_description": {"value": {"value": description}},
                "company_vocabulary": {"value": {"value": vocabulary}},
                "company_policies": {"value": {"value": policies}},
            }
        }
    }


def test_setup_modal_contains_team_fields() -> None:
    modal = build_setup_modal(channel_id="CSETUP")

    assert modal["callback_id"] == SETUP_CALLBACK_ID
    assert modal["private_metadata"] == '{"channel_id":"CSETUP"}'
    assert [block["block_id"] for block in modal["blocks"]] == [
        "id",
        "name",
        "channel_ids",
        "lead_user_id",
        "manager_user_id",
        "user_group_id",
        "github_repo",
        "jira_project_key",
        "aliases",
    ]


def test_setup_submission_parses_team_and_calls_upsert() -> None:
    view = setup_view()
    team = team_from_setup_submission(view)

    assert team.id == "team-backend"
    assert team.name == "Backend"
    assert team.channel_ids == ["CBACKEND", "CAPI"]
    assert team.lead_user_id == "ULEAD"
    assert team.manager_user_id == "UMGR"
    assert team.user_group_id == "SBACKEND"
    assert team.github_repo == "acme/backend"
    assert team.jira_project_key == "BE"
    assert team.aliases == ["api team", "platform backend"]

    db = RecordingDB()
    saved = save_team_from_setup_submission(db, view)
    assert saved == team
    assert db.teams == [team]


def test_company_modal_contains_current_profile_and_submission_parses_clearable_profile(tmp_path) -> None:
    db = SyncDB(tmp_path / "sync.db")
    try:
        profile = company_profile_from_submission(company_view(), "UMGR")
        db.set_company_profile(profile)

        modal = build_company_modal(db, channel_id="CSETUP")
        assert modal["callback_id"] == COMPANY_CALLBACK_ID
        assert modal["private_metadata"] == '{"channel_id":"CSETUP"}'
        assert [block["block_id"] for block in modal["blocks"]] == [
            "company_name",
            "company_description",
            "company_vocabulary",
            "company_policies",
        ]
        assert modal["blocks"][0]["element"]["initial_value"] == "Vela"

        cleared = company_profile_from_submission(
            company_view(name="", description="", vocabulary="", policies=""),
            "UMGR",
        )
        assert cleared.name == ""
        assert cleared.description == ""
        assert cleared.vocabulary == {}
        assert cleared.policies == []
    finally:
        db.close()


def test_company_context_permission_allows_bootstrap_or_configured_manager(tmp_path) -> None:
    db = SyncDB(tmp_path / "sync.db")
    try:
        assert _can_edit_company_context(db, "UANY") is True

        db.upsert_team(
            Team(
                id="team-backend",
                name="Backend",
                channel_ids=["CBE"],
                lead_user_id="ULEAD",
                manager_user_id="UMGR",
            )
        )

        assert _can_edit_company_context(db, "UMGR") is True
        assert _can_edit_company_context(db, "UOTHER") is False
    finally:
        db.close()
