from __future__ import annotations

from slack_bolt import App

from config import Settings
from core.verifier import IntegrationSettings
from integrations.slack_client import create_slack_web_client
from listeners.messages import enqueue_llm_job, handle_message
from llm import chat_json
from store.db import SyncDB


SHORTCUT_CALLBACK_ID = "check_this"


def register(app: App, db: SyncDB, registry, settings: Settings) -> None:
    user_client = create_slack_web_client(settings.slack_user_token)
    integration_settings = IntegrationSettings(
        use_mocks=settings.use_mocks,
        github_token=settings.github_token,
        jira_base_url=settings.jira_base_url,
        jira_email=settings.jira_email,
        jira_api_token=settings.jira_api_token,
    )

    @app.shortcut(SHORTCUT_CALLBACK_ID)
    def on_check_track_this(ack, body, client, logger):
        handle_shortcut(
            ack=ack,
            body=body,
            client=client,
            logger=logger,
            db=db,
            registry=registry,
            settings=settings,
            user_client=user_client,
            integration_settings=integration_settings,
        )


def handle_shortcut(
    *,
    ack,
    body: dict,
    client,
    logger,
    db: SyncDB,
    registry,
    settings: Settings,
    user_client=None,
    integration_settings: IntegrationSettings | None = None,
    enqueue_fn=enqueue_llm_job,
    handle_message_fn=handle_message,
) -> None:
    ack()
    event = synthetic_event_from_shortcut(body)
    active_integration_settings = integration_settings or IntegrationSettings(
        use_mocks=settings.use_mocks,
        github_token=settings.github_token,
        jira_base_url=settings.jira_base_url,
        jira_email=settings.jira_email,
        jira_api_token=settings.jira_api_token,
    )

    enqueue_fn(
        lambda: handle_message_fn(
            event=event,
            client=client,
            logger=logger,
            db=db,
            registry=registry,
            default_timezone=settings.default_timezone,
            user_client=user_client,
            integration_settings=active_integration_settings,
            verification_chat_json_fn=chat_json,
            contradiction_chat_json_fn=chat_json,
            force=True,
        ),
        logger,
        description=f"shortcut channel={event.get('channel')} ts={event.get('ts')}",
    )


def synthetic_event_from_shortcut(body: dict) -> dict:
    message = body.get("message") if isinstance(body.get("message"), dict) else {}
    channel = body.get("channel") if isinstance(body.get("channel"), dict) else {}
    return {
        "channel": channel.get("id"),
        "ts": message.get("ts"),
        "user": message.get("user"),
        "text": message.get("text", ""),
        "thread_ts": message.get("thread_ts"),
    }
