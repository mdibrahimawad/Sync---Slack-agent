from __future__ import annotations

from slack_sdk import WebClient


SLACK_WEB_API_TIMEOUT_SECONDS = 15


def create_slack_web_client(token: str) -> WebClient:
    return WebClient(token=token, timeout=SLACK_WEB_API_TIMEOUT_SECONDS)
