from models.item import Category, Confidence, Item, ItemKind, RiskLevel, Surface
from core.router import (
    clear_conversation_info_cache,
    decide_surface_and_recipients,
    slack_api_call,
    should_use_minimal_content,
)
from store.db import SyncDB
from integrations.slack_client import SLACK_WEB_API_TIMEOUT_SECONDS, create_slack_web_client


def make_item(*, kind: ItemKind = ItemKind.COMMITMENT, risk_level: RiskLevel = RiskLevel.LOW) -> Item:
    return Item(
        id="item-1",
        kind=kind,
        category=Category.DECISION if kind == ItemKind.DECISION else Category.FOLLOW_UP,
        source_channel_id="C1",
        source_message_ts="123.456",
        thread_ts=None,
        source_permalink="https://slack.example/message",
        author_user_id="U1",
        owner_user_id="U1",
        text_excerpt="I will send notes tomorrow.",
        subject_tags=["notes"],
        due_date="2026-06-20",
        risk_level=risk_level,
        risk_types=[],
        confidence=Confidence.EXPLICIT,
    )


class PrivacyClient:
    def __init__(self, *, is_private: bool, members: list[str]):
        self.is_private = is_private
        self.members = members
        self.info_calls = 0
        self.members_calls = 0

    def conversations_info(self, channel: str) -> dict:
        self.info_calls += 1
        return {"ok": True, "channel": {"id": channel, "name": "private", "is_private": self.is_private}}

    def conversations_members(self, channel: str) -> dict:
        self.members_calls += 1
        return {"ok": True, "members": self.members}


class Logger:
    def __init__(self) -> None:
        self.records = []

    def warning(self, *_args) -> None:
        self.records.append(("warning", _args))

    def error(self, *_args) -> None:
        self.records.append(("error", _args))


def test_low_risk_commitment_and_decision_route_ephemeral_to_author() -> None:
    for kind in (ItemKind.COMMITMENT, ItemKind.DECISION):
        route = decide_surface_and_recipients(make_item(kind=kind, risk_level=RiskLevel.LOW), {"ts": "123.456"})
        assert route is not None
        assert route.surface == Surface.EPHEMERAL
        assert route.channel_id == "C1"
        assert route.user_id == "U1"
        assert route.minimal_content is False


def test_medium_and_high_commitment_decision_route_to_thread() -> None:
    for kind in (ItemKind.COMMITMENT, ItemKind.DECISION):
        for risk in (RiskLevel.MEDIUM, RiskLevel.HIGH):
            route = decide_surface_and_recipients(
                make_item(kind=kind, risk_level=risk),
                {"ts": "123.456", "thread_ts": "111.222"},
            )
            assert route is not None
            assert route.surface == Surface.THREAD_REPLY
            assert route.channel_id == "C1"
            assert route.thread_ts == "111.222"
            assert route.user_id is None


def test_dependency_route_is_deferred_in_phase_5() -> None:
    assert decide_surface_and_recipients(
        make_item(kind=ItemKind.DEPENDENCY, risk_level=RiskLevel.HIGH),
        {"ts": "123.456"},
    ) is None


def test_muted_item_channel_or_topic_suppresses_detection_route(tmp_path) -> None:
    cases = [
        ("item:item-1",),
        ("channel:C1",),
        ("topic:notes",),
    ]
    for index, (target,) in enumerate(cases):
        db = SyncDB(tmp_path / f"case-{index}.db")
        try:
            db.set_mute(target, "2099-01-01T00:00:00+00:00")
            assert decide_surface_and_recipients(make_item(risk_level=RiskLevel.HIGH), {"ts": "123.456"}, db=db) is None
        finally:
            db.close()


def test_expired_mute_does_not_suppress_detection_route(tmp_path) -> None:
    db = SyncDB(tmp_path / "sync.db")
    try:
        db.set_mute("topic:notes", "2000-01-01T00:00:00+00:00")
        route = decide_surface_and_recipients(make_item(risk_level=RiskLevel.HIGH), {"ts": "123.456"}, db=db)
        assert route is not None
    finally:
        db.close()


def test_privacy_minimal_content_for_private_non_member() -> None:
    clear_conversation_info_cache()
    client = PrivacyClient(is_private=True, members=["U2"])
    assert should_use_minimal_content(
        client=client,
        source_channel_id="C1",
        recipient_user_id="U1",
        logger=Logger(),
        membership_guaranteed=False,
    ) is True
    assert client.info_calls == 1
    assert client.members_calls == 1


def test_privacy_full_content_for_member_or_guaranteed_common_paths() -> None:
    clear_conversation_info_cache()
    client = PrivacyClient(is_private=True, members=["U1"])
    assert should_use_minimal_content(
        client=client,
        source_channel_id="C1",
        recipient_user_id="U1",
        logger=Logger(),
        membership_guaranteed=False,
    ) is False
    assert client.members_calls == 1

    guaranteed_client = PrivacyClient(is_private=True, members=[])
    assert should_use_minimal_content(
        client=guaranteed_client,
        source_channel_id="C2",
        recipient_user_id="U1",
        logger=Logger(),
        membership_guaranteed=True,
    ) is False
    assert guaranteed_client.info_calls == 0
    assert guaranteed_client.members_calls == 0


def test_public_channel_does_not_call_members_for_privacy() -> None:
    clear_conversation_info_cache()
    client = PrivacyClient(is_private=False, members=[])
    assert should_use_minimal_content(
        client=client,
        source_channel_id="C1",
        recipient_user_id="U1",
        logger=Logger(),
        membership_guaranteed=False,
    ) is False
    assert client.info_calls == 1
    assert client.members_calls == 0


def test_slack_api_call_logs_timeout_at_error() -> None:
    logger = Logger()

    def timeout_call():
        raise TimeoutError("timed out")

    assert slack_api_call(timeout_call, logger) is None
    assert logger.records[0][0] == "error"


def test_created_slack_client_has_web_api_timeout() -> None:
    client = create_slack_web_client("xoxb-test")

    assert client.timeout == SLACK_WEB_API_TIMEOUT_SECONDS
