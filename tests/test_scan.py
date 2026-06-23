from __future__ import annotations

import listeners.commands as commands
from config import Settings
from core.team_registry import TeamRegistry
from models.team import Team
from store.db import SyncDB


def make_settings() -> Settings:
    return Settings(
        llm_base_url="http://localhost:1234/v1",
        llm_api_key="test",
        llm_model="local",
        slack_bot_token="xoxb-test",
        slack_app_token="xapp-test",
        slack_signing_secret="secret",
        slack_user_token="xoxp-test",
        ledger_channel="CLEDGER",
    )


class RecordingClient:
    def __init__(self) -> None:
        self.history_calls = []

    def auth_test(self) -> dict:
        return {"ok": True, "user_id": "UBOT"}

    def conversations_history(self, **kwargs) -> dict:
        self.history_calls.append(kwargs)
        return {
            "ok": True,
            "messages": [
                {"ts": "1.0", "user": "U1", "text": "I will send notes tomorrow."},
                {"ts": "2.0", "user": "UBOT", "text": "own bot message"},
                {"ts": "3.0", "user": "U1", "text": ""},
                {"ts": "4.0", "user": "U1", "text": "joined", "subtype": "channel_join"},
                {"ts": "5.0", "bot_id": "B1", "text": "bot message"},
                {"ts": "6.0", "user": "U2", "text": "We decided to ship."},
            ],
        }


class RecordingRespond:
    def __init__(self) -> None:
        self.calls = []

    def __call__(self, **kwargs) -> None:
        self.calls.append(kwargs)


class Logger:
    def info(self, *_args) -> None:
        pass

    def warning(self, *_args) -> None:
        pass

    def error(self, *_args) -> None:
        pass


def setup_db(tmp_path) -> tuple[SyncDB, TeamRegistry]:
    db = SyncDB(tmp_path / "sync.db")
    db.upsert_team(Team(id="team", name="Team", channel_ids=["C1"], lead_user_id="ULEAD", manager_user_id="UMGR"))
    return db, TeamRegistry(db)


def test_scan_history_filters_and_calls_handle_message_force_true(monkeypatch, tmp_path) -> None:
    db, registry = setup_db(tmp_path)
    client = RecordingClient()
    respond = RecordingRespond()
    calls = []

    def fake_handle_message(**kwargs) -> None:
        calls.append(kwargs)

    monkeypatch.setattr(commands, "handle_message", fake_handle_message)
    try:
        commands.run_scan_job(
            channel_id="C1",
            client=client,
            respond=respond,
            logger=Logger(),
            db=db,
            registry=registry,
            settings=make_settings(),
        )

        assert client.history_calls == [{"channel": "C1", "limit": 25}]
        assert [call["event"]["ts"] for call in calls] == ["6.0", "1.0"]
        assert all(call["force"] is True for call in calls)
        assert respond.calls == [
            {
                "text": "Scan finished: reviewed 6, skipped 4, found 0, updated 0.",
                "response_type": "ephemeral",
            }
        ]
    finally:
        db.close()
