from config import Settings
from listeners.shortcuts import SHORTCUT_CALLBACK_ID, handle_shortcut, synthetic_event_from_shortcut


def make_settings() -> Settings:
    return Settings(
        llm_base_url="http://localhost:1234/v1",
        llm_api_key="lm-studio",
        llm_model="local-model",
        slack_bot_token="xoxb",
        slack_app_token="xapp",
        slack_signing_secret="secret",
        slack_user_token="xoxp",
        default_timezone="UTC",
    )


def shortcut_body() -> dict:
    return {
        "type": "message_action",
        "callback_id": SHORTCUT_CALLBACK_ID,
        "user": {"id": "UINVOKER"},
        "channel": {"id": "C1"},
        "message": {
            "user": "UAUTHOR",
            "ts": "123.456",
            "thread_ts": "111.222",
            "text": "Can you track this?",
        },
    }


class Logger:
    def info(self, *_args) -> None:
        return

    def warning(self, *_args) -> None:
        return

    def error(self, *_args) -> None:
        return


def test_synthetic_event_uses_message_author_not_invoker() -> None:
    event = synthetic_event_from_shortcut(shortcut_body())

    assert event == {
        "channel": "C1",
        "ts": "123.456",
        "user": "UAUTHOR",
        "text": "Can you track this?",
        "thread_ts": "111.222",
    }


def test_shortcut_acks_first_and_enqueues_forced_message_handling() -> None:
    order = []
    handled = {}

    def ack() -> None:
        order.append("ack")

    def enqueue_fn(job, logger, *, description: str) -> None:
        del logger
        order.append("enqueue")
        assert "shortcut channel=C1 ts=123.456" == description
        job()

    def handle_message_fn(**kwargs) -> None:
        order.append("handle")
        handled.update(kwargs)

    handle_shortcut(
        ack=ack,
        body=shortcut_body(),
        client="client",
        logger=Logger(),
        db="db",
        registry="registry",
        settings=make_settings(),
        enqueue_fn=enqueue_fn,
        handle_message_fn=handle_message_fn,
    )

    assert order == ["ack", "enqueue", "handle"]
    assert handled["event"]["user"] == "UAUTHOR"
    assert handled["event"]["channel"] == "C1"
    assert handled["force"] is True
    assert handled["client"] == "client"
    assert handled["db"] == "db"
    assert handled["registry"] == "registry"
