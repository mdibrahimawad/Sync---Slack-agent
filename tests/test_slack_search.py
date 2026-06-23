from __future__ import annotations

from slack_sdk.errors import SlackApiError

from integrations.slack_search import rts_search
from models.item import EvidenceSource


class RecordingLogger:
    def __init__(self) -> None:
        self.records = []

    def error(self, message: str, *args) -> None:
        self.records.append(("error", message, args))


class UserClient:
    def api_call(self, api_method: str, *, params: dict) -> dict:
        assert api_method == "assistant.search.context"
        assert params["limit"] == 5
        return {
            "ok": True,
            "results": [
                {"permalink": f"https://slack.example/{index}", "text": f"result {index}"}
                for index in range(10)
            ],
        }


class FailingUserClient:
    def api_call(self, api_method: str, *, params: dict) -> dict:
        del api_method, params
        return {
            "ok": False,
            "error": "method_not_found",
            "needed": "search:read.public",
        }


def test_rts_search_maps_at_most_five_transient_results() -> None:
    evidence = rts_search("sso", UserClient(), RecordingLogger())

    assert len(evidence) == 5
    assert all(entry.source == EvidenceSource.RTS for entry in evidence)
    assert all(entry.transient for entry in evidence)


def test_rts_search_logs_full_error_response() -> None:
    logger = RecordingLogger()
    evidence = rts_search("sso", FailingUserClient(), logger)

    assert evidence == []
    assert logger.records
    level, message, args = logger.records[0]
    assert level == "error"
    assert "RTS Slack API error" in message
    assert args[0] == "method_not_found"
    assert args[1]["needed"] == "search:read.public"


def test_rts_search_logs_slack_api_error_response() -> None:
    class SlackApiFailingClient:
        def api_call(self, api_method: str, *, params: dict) -> dict:
            del api_method, params
            raise SlackApiError(
                message="failed",
                response={"ok": False, "error": "invalid_auth", "body": "full"},
            )

    logger = RecordingLogger()
    evidence = rts_search("sso", SlackApiFailingClient(), logger)

    assert evidence == []
    assert logger.records[0][2][0] == "invalid_auth"
