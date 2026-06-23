from listeners import home
from config import Settings
from models.item import Category, Confidence, Item, ItemKind, RiskLevel, Status
from store.db import SyncDB


class Client:
    def __init__(self, order: list[str]) -> None:
        self.order = order
        self.published = []
        self.ephemeral = []

    def views_publish(self, **kwargs) -> dict:
        self.order.append("publish")
        self.published.append(kwargs)
        return {"ok": True}

    def chat_postEphemeral(self, **kwargs) -> dict:
        self.order.append("ephemeral")
        self.ephemeral.append(kwargs)
        return {"ok": True}


class Logger:
    def info(self, *_args) -> None:
        return

    def warning(self, *_args) -> None:
        return


def ack(order: list[str]):
    def _ack() -> None:
        order.append("ack")

    return _ack


def body() -> dict:
    return {"user": {"id": "UOP"}, "channel": {"id": "COPS"}}


def make_settings() -> Settings:
    return Settings(
        llm_base_url="http://localhost:1234/v1",
        llm_api_key="lm-studio",
        llm_model="local-model",
        slack_bot_token="xoxb",
        slack_app_token="xapp",
        slack_signing_secret="secret",
        slack_user_token="xoxp",
        ledger_channel="CLEDGER",
        default_timezone="UTC",
        demo_user_id="UDEMO",
    )


def make_item() -> Item:
    return Item(
        id="item-1",
        kind=ItemKind.COMMITMENT,
        category=Category.FOLLOW_UP,
        source_channel_id="C1",
        source_message_ts="123.456",
        source_permalink="https://slack.example/item-1",
        author_user_id="U1",
        owner_user_id="U1",
        text_excerpt="Follow up",
        subject_tags=["follow-up"],
        due_date="2026-06-30",
        risk_level=RiskLevel.LOW,
        risk_types=[],
        confidence=Confidence.EXPLICIT,
        status=Status.DETECTED,
    )


def test_reset_demo_action_acks_clears_updates_home_and_posts_ephemeral(monkeypatch, tmp_path) -> None:
    db = SyncDB(tmp_path / "sync.db")
    order: list[str] = []
    client = Client(order)
    ledger_calls = []
    monkeypatch.setattr(home, "update_ledger", lambda *_args: ledger_calls.append("ledger"))
    try:
        db.create_item(make_item())

        home.handle_reset_demo_action(
            ack=ack(order),
            body=body(),
            client=client,
            logger=Logger(),
            db=db,
            fallback_channel="CLEDGER",
        )

        assert order[:4] == ["ack", "publish", "ephemeral"]
        assert db.list_items() == []
        assert ledger_calls == ["ledger"]
        assert client.published[0]["user_id"] == "UOP"
        assert client.ephemeral[0]["channel"] == "COPS"
        assert "cleared items" in client.ephemeral[0]["text"]
    finally:
        db.close()


class SeedResult:
    def summary_text(self) -> str:
        return "seed summary"


def test_seed_demo_action_acks_first_enqueues_and_job_updates_home(tmp_path) -> None:
    order: list[str] = []
    client = Client(order)
    db = SyncDB(tmp_path / "sync.db")
    jobs = []

    def enqueue_fn(job, logger, *, description: str) -> None:
        del logger
        assert description == "seed_demo"
        order.append("enqueue")
        jobs.append(job)

    def seed_runner(client_arg, db_arg, registry_arg, settings_arg, logger_arg) -> SeedResult:
        del logger_arg
        assert client_arg is client
        assert db_arg is db
        assert registry_arg == "registry"
        assert settings_arg == make_settings()
        order.append("seed")
        return SeedResult()

    try:
        home.handle_seed_demo_action(
            ack=ack(order),
            body=body(),
            client=client,
            logger=Logger(),
            db=db,
            registry="registry",
            settings=make_settings(),
            fallback_channel="CLEDGER",
            enqueue_fn=enqueue_fn,
            seed_runner=seed_runner,
        )

        assert order == ["ack", "enqueue"]
        assert client.ephemeral == []

        jobs[0]()

        assert order == ["ack", "enqueue", "seed", "publish", "ephemeral"]
        assert client.published[0]["user_id"] == "UOP"
        assert client.ephemeral[0]["text"] == "seed summary"
    finally:
        db.close()
