from __future__ import annotations

from config import Settings
from core.demo_seed import SCENARIOS, run_seed
from core.team_registry import TeamRegistry
from core.verifier import VerifySchema
from core.contradiction import ContradictionSchema
from core.detector import DetectSchema
from models.item import (
    Category,
    Confidence,
    Item,
    ItemKind,
    RiskLevel,
    Status,
    VerificationVerdict,
)
from store.db import SyncDB


def make_settings(**updates) -> Settings:
    values = {
        "llm_base_url": "http://localhost:1234/v1",
        "llm_api_key": "lm-studio",
        "llm_model": "local-model",
        "slack_bot_token": "xoxb",
        "slack_app_token": "xapp",
        "slack_signing_secret": "secret",
        "slack_user_token": "xoxp",
        "ledger_channel": "CLEDGER",
        "default_timezone": "UTC",
        "use_mocks": True,
        "demo_user_id": "UDEMO",
        "demo_deal_channel": "CDEAL",
        "demo_backend_channel": "CBACKEND",
        "demo_marketing_channel": "CMARKETING",
    }
    values.update(updates)
    return Settings(**values)


class RecordingClient:
    def __init__(
        self,
        *,
        valid_channels: set[str] | None = None,
        fail_post_channels: set[str] | None = None,
    ) -> None:
        self.valid_channels = valid_channels or {"CDEAL", "CBACKEND", "CMARKETING", "CLEDGER"}
        self.fail_post_channels = fail_post_channels or set()
        self.message_posts = []
        self.ephemeral_posts = []
        self.message_updates = []
        self.info_calls = []
        self.member_calls = []
        self.dm_opens = []
        self._next_ts = 1

    def conversations_info(self, channel: str) -> dict:
        self.info_calls.append(channel)
        if channel not in self.valid_channels:
            return {"ok": False, "error": "channel_not_found"}
        return {"ok": True, "channel": {"id": channel, "name": channel.lower(), "is_private": False}}

    def conversations_members(self, channel: str) -> dict:
        self.member_calls.append(channel)
        return {"ok": True, "members": ["UDEMO"]}

    def conversations_open(self, users: str) -> dict:
        self.dm_opens.append(users)
        return {"ok": True, "channel": {"id": f"D{users}"}}

    def chat_postMessage(self, **kwargs) -> dict:
        if kwargs["channel"] in self.fail_post_channels:
            return {"ok": False, "error": "not_in_channel"}
        ts = f"{1781856000 + self._next_ts}.000000"
        self._next_ts += 1
        self.message_posts.append({**kwargs, "ts": ts})
        return {"ok": True, "ts": ts}

    def chat_postEphemeral(self, **kwargs) -> dict:
        self.ephemeral_posts.append(kwargs)
        return {"ok": True}

    def chat_getPermalink(self, channel: str, message_ts: str) -> dict:
        return {"ok": True, "permalink": f"https://slack.example/{channel}/{message_ts}"}

    def chat_update(self, **kwargs) -> dict:
        self.message_updates.append(kwargs)
        return {"ok": True}

    def users_info(self, user: str) -> dict:
        return {"ok": True, "user": {"id": user, "tz": "Asia/Dubai"}}

    def canvases_edit(self, **kwargs) -> dict:
        return {"ok": True}


class UserClient:
    def api_call(self, *_args, **_kwargs) -> dict:
        return {"ok": True, "results": []}


class Logger:
    def __init__(self) -> None:
        self.records = []

    def info(self, message: str, *args) -> None:
        self.records.append(("info", message, args))

    def debug(self, message: str, *args) -> None:
        self.records.append(("debug", message, args))

    def warning(self, message: str, *args) -> None:
        self.records.append(("warning", message, args))

    def error(self, message: str, *args) -> None:
        self.records.append(("error", message, args))


def test_run_seed_resets_upserts_posts_and_handles_clean_forced_events(tmp_path) -> None:
    db = SyncDB(tmp_path / "sync.db")
    client = RecordingClient()
    handled = []
    ledger_updates = []
    try:
        db.create_item(
            Item(
                kind=ItemKind.COMMITMENT,
                category=Category.FOLLOW_UP,
                source_channel_id="COLD",
                source_message_ts="1.000",
                source_permalink="https://slack.example/old",
                author_user_id="UOLD",
                owner_user_id="UOLD",
                text_excerpt="old item",
                subject_tags=["old"],
                risk_level=RiskLevel.LOW,
                risk_types=[],
                confidence=Confidence.EXPLICIT,
                status=Status.DETECTED,
            )
        )

        def fake_handle_message(**kwargs) -> None:
            assert db.items_for_subject("old") == []
            event = kwargs["event"]
            assert not event["text"].startswith("(demo)")
            assert kwargs["force"] is True
            handled.append(event)

        result = run_seed(
            client,
            db,
            TeamRegistry(db, ledger_channel="CLEDGER"),
            make_settings(),
            Logger(),
            chat_json_fn=lambda *_args: None,
            handle_message_fn=fake_handle_message,
            update_ledger_fn=lambda *_args: ledger_updates.append("ledger"),
            create_user_client_fn=lambda _token: UserClient(),
        )

        assert [team.id for team in db.list_teams()] == [
            "demo-sales",
            "demo-backend",
            "demo-marketing",
        ]
        assert db.get_team("demo-sales").channel_ids == ["CDEAL"]
        assert db.get_team("demo-backend").channel_ids == ["CBACKEND"]
        assert db.get_team("demo-backend").github_repo == "acme/backend"
        assert db.get_team("demo-backend").jira_project_key == "BE"
        assert db.get_team("demo-backend").aliases == ["backend", "platform backend", "api"]
        assert db.get_team("demo-marketing").channel_ids == ["CMARKETING"]
        assert all(team.lead_user_id == "UDEMO" for team in db.list_teams())
        assert all(team.manager_user_id == "UDEMO" for team in db.list_teams())

        demo_posts = [post for post in client.message_posts if post["text"].startswith("(demo) ")]
        assert [post["text"] for post in demo_posts] == [f"(demo) {scenario.text}" for scenario in SCENARIOS]
        assert [event["text"] for event in handled] == [scenario.text for scenario in SCENARIOS]
        assert [event["ts"] for event in handled] == [post["ts"] for post in demo_posts]
        assert ledger_updates == ["ledger"]
        assert "Demo seed finished:" in result.summary_text()
    finally:
        db.close()


def test_run_seed_falls_back_to_ledger_and_reports_skips(tmp_path) -> None:
    db = SyncDB(tmp_path / "sync.db")
    client = RecordingClient(
        valid_channels={"CBACKEND", "CLEDGER"},
        fail_post_channels={"CBACKEND", "CLEDGER"},
    )
    handled = []
    try:
        result = run_seed(
            client,
            db,
            TeamRegistry(db, ledger_channel="CLEDGER"),
            make_settings(),
            Logger(),
            handle_message_fn=lambda **kwargs: handled.append(kwargs["event"]),
            update_ledger_fn=lambda *_args: None,
            create_user_client_fn=lambda _token: UserClient(),
        )

        assert db.get_team("demo-sales").channel_ids == ["CLEDGER"]
        assert db.get_team("demo-marketing").channel_ids == ["CLEDGER"]
        assert db.get_team("demo-backend").channel_ids == ["CBACKEND"]
        assert handled == []
        summary = result.summary_text()
        assert "fallback from <#CDEAL>" in summary
        assert "fallback from <#CMARKETING>" in summary
        assert "skipped" in summary
    finally:
        db.close()


def test_run_seed_skips_when_demo_user_id_is_missing(tmp_path) -> None:
    db = SyncDB(tmp_path / "sync.db")
    try:
        result = run_seed(
            RecordingClient(),
            db,
            TeamRegistry(db, ledger_channel="CLEDGER"),
            make_settings(demo_user_id=""),
            Logger(),
            update_ledger_fn=lambda *_args: None,
        )

        assert result.summary_text() == "Demo seed skipped: demo user id is not set"
        assert db.list_teams() == []
    finally:
        db.close()


def test_run_seed_through_pipeline_produces_verdict_dependency_and_contradiction(tmp_path) -> None:
    db = SyncDB(tmp_path / "sync.db")
    client = RecordingClient()
    try:
        result = run_seed(
            client,
            db,
            TeamRegistry(db, ledger_channel="CLEDGER"),
            make_settings(),
            Logger(),
            chat_json_fn=canned_chat_json,
            update_ledger_fn=lambda *_args: None,
            create_user_client_fn=lambda _token: UserClient(),
        )

        items = db.list_items()
        assert any(
            item.verification is not None
            and item.verification.verdict == VerificationVerdict.CONTRADICTED
            and "sso" in item.subject_tags
            for item in items
        )
        assert any(item.risk_level == RiskLevel.LOW and "meeting-notes" in item.subject_tags for item in items)
        assert any(item.status == Status.WAITING_ON_EXTERNAL_TEAM for item in items)
        contradictions = db.list_contradictions()
        assert len(contradictions) == 1
        assert contradictions[0].subject == "acme-launch-date"
        assert "dates don’t match" in contradictions[0].summary
        summary = result.summary_text()
        assert "SSO promise: posted in <#CDEAL>; found 1 item(s); verdict: Contradicted" in summary
        assert "Launch date, Backend: posted in <#CBACKEND>; found 1 item(s); verdict: none; conflicts: 1" in summary
    finally:
        db.close()


def canned_chat_json(prompt: str, schema_model):
    if schema_model is DetectSchema:
        return schema_model.model_validate(_detect_payload(prompt))
    if schema_model is VerifySchema:
        return schema_model.model_validate(
            {
                "verdict": "Supported",
                "summary": "The evidence appears to support this.",
                "evidence_used": [],
                "suggested_response": "This should be verified before promising a date.",
            }
        )
    if schema_model is ContradictionSchema:
        return schema_model.model_validate({"contradicts": False, "summary": ""})
    raise AssertionError(f"unexpected schema {schema_model}")


def _detect_payload(prompt: str) -> dict:
    if "Yes, we can support SSO for ACME by June 30." in prompt:
        return {
            "items": [
                {
                    "kind": "commitment",
                    "category": "Product promise",
                    "text_excerpt": "we can support SSO for ACME by June 30",
                    "claim": None,
                    "subject_tags": ["sso", "feature:sso"],
                    "owner": "author",
                    "due_date_raw": "the 30th",
                    "needs_team": None,
                    "needs_what": None,
                    "risk_level": "high",
                    "risk_types": ["Revenue risk", "Customer trust risk", "Deadline risk"],
                    "confidence": "Explicit",
                    "needs_verification": True,
                    "reasoning": "Customer-facing SSO promise.",
                }
            ]
        }
    if "We need the export feature from Backend before the campaign on June 20." in prompt:
        return {
            "items": [
                {
                    "kind": "dependency",
                    "category": "Dependency",
                    "text_excerpt": "We need the export feature from Backend before the campaign on June 20.",
                    "claim": None,
                    "subject_tags": ["feature:export"],
                    "owner": "author",
                    "due_date_raw": "the 20th",
                    "needs_team": "Backend",
                    "needs_what": "export feature",
                    "risk_level": "high",
                    "risk_types": ["Cross-team risk", "Deadline risk"],
                    "confidence": "Explicit",
                    "needs_verification": False,
                    "reasoning": "Cross-team dependency.",
                }
            ]
        }
    if "I will send the meeting notes tomorrow." in prompt:
        return {
            "items": [
                {
                    "kind": "commitment",
                    "category": "Follow-up",
                    "text_excerpt": "I will send the meeting notes tomorrow.",
                    "claim": None,
                    "subject_tags": ["meeting-notes"],
                    "owner": "author",
                    "due_date_raw": "tomorrow",
                    "needs_team": None,
                    "needs_what": None,
                    "risk_level": "low",
                    "risk_types": [],
                    "confidence": "Explicit",
                    "needs_verification": False,
                    "reasoning": "Low-risk follow-up.",
                }
            ]
        }
    if "The ACME launch date is June 30." in prompt:
        return {
            "items": [
                {
                    "kind": "commitment",
                    "category": "Deadline",
                    "text_excerpt": "The ACME launch date is June 30.",
                    "claim": "launch_date = 2026-06-30",
                    "subject_tags": ["acme-launch-date"],
                    "owner": "author",
                    "due_date_raw": "the 30th",
                    "needs_team": None,
                    "needs_what": None,
                    "risk_level": "medium",
                    "risk_types": ["Deadline risk"],
                    "confidence": "Explicit",
                    "needs_verification": False,
                    "reasoning": "Launch date statement.",
                }
            ]
        }
    if "The ACME launch date is July 15." in prompt:
        return {
            "items": [
                {
                    "kind": "commitment",
                    "category": "Deadline",
                    "text_excerpt": "The ACME launch date is July 15.",
                    "claim": "launch_date = 2026-07-15",
                    "subject_tags": ["acme-launch-date"],
                    "owner": "author",
                    "due_date_raw": "the 15th",
                    "needs_team": None,
                    "needs_what": None,
                    "risk_level": "medium",
                    "risk_types": ["Deadline risk"],
                    "confidence": "Explicit",
                    "needs_verification": False,
                    "reasoning": "Launch date statement.",
                }
            ]
        }
    return {"items": []}
