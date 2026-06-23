from __future__ import annotations

from typing import Any

from slack_sdk.errors import SlackApiError

from core.router import is_timeout_error
from models.item import Evidence, EvidenceSource, EvidenceType


def _response_body(response: Any) -> Any:
    data = getattr(response, "data", None)
    if data is not None:
        return data
    if isinstance(response, dict):
        return response
    return str(response)


def _response_data(response: Any) -> dict[str, Any] | None:
    if isinstance(response, dict):
        return response
    data = getattr(response, "data", None)
    return data if isinstance(data, dict) else None


def _response_error(response: Any) -> str | None:
    if isinstance(response, dict):
        error = response.get("error")
        return str(error) if error else None
    try:
        error = response.get("error")
    except AttributeError:
        return None
    return str(error) if error else None


def _candidate_results(response: dict[str, Any]) -> list[dict[str, Any]]:
    for key in ("results", "messages", "contexts"):
        value = response.get(key)
        if isinstance(value, list):
            return [entry for entry in value if isinstance(entry, dict)]
    return []


def _first_text(entry: dict[str, Any], keys: tuple[str, ...]) -> str:
    for key in keys:
        value = entry.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


def _entry_ref(entry: dict[str, Any]) -> str:
    message = entry.get("message")
    if isinstance(message, dict):
        value = _first_text(message, ("permalink", "url", "link"))
        if value:
            return value
    return _first_text(entry, ("permalink", "url", "link", "ref")) or "rts"


def _entry_snippet(entry: dict[str, Any]) -> str | None:
    message = entry.get("message")
    if isinstance(message, dict):
        value = _first_text(message, ("text", "snippet", "content"))
        if value:
            return value[:500]
    value = _first_text(entry, ("text", "snippet", "content", "title"))
    return value[:500] if value else None


def rts_search(query: str, user_client, logger, action_token: str | None = None) -> list[Evidence]:
    if user_client is None or not query.strip():
        return []

    kwargs = {
        "query": query[:500],
        "include_context_messages": True,
        "limit": 5,
    }
    if action_token:
        kwargs["action_token"] = action_token

    try:
        response = user_client.api_call("assistant.search.context", params=kwargs)
    except SlackApiError as exc:
        logger.error(
            "RTS Slack API error error=%s response=%s",
            _response_error(exc.response),
            _response_body(exc.response),
        )
        return []
    except Exception as exc:
        if is_timeout_error(exc):
            logger.error("RTS Slack call timed out error=%s response=%s", exc, _response_body(getattr(exc, "response", None)))
            return []
        response = getattr(exc, "response", None)
        logger.error(
            "RTS Slack call failed error=%s response=%s",
            exc,
            _response_body(response),
        )
        return []

    response_data = _response_data(response)
    if response_data is None:
        return []
    if response_data.get("ok") is False:
        logger.error(
            "RTS Slack API error error=%s response=%s",
            response_data.get("error"),
            response_data,
        )
        return []

    evidence = []
    for entry in _candidate_results(response_data)[:5]:
        evidence.append(
            Evidence(
                type=EvidenceType.PREVIOUS_SIMILAR_ITEM,
                ref=_entry_ref(entry),
                snippet=_entry_snippet(entry),
                source=EvidenceSource.RTS,
                transient=True,
            )
        )
    return evidence
