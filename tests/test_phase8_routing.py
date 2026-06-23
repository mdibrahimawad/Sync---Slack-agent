from __future__ import annotations

from core.contradiction import ContradictionResult
from core.router import post_contradiction_routes
from models.contradiction import Contradiction
from models.item import Category, Confidence, Item, ItemKind, RiskLevel, Status
from store.db import SyncDB


def make_item(
    *,
    item_id: str,
    channel_id: str,
    owner_id: str,
    text: str,
) -> Item:
    return Item(
        id=item_id,
        kind=ItemKind.COMMITMENT,
        category=Category.DELIVERY_PROMISE,
        source_channel_id=channel_id,
        source_message_ts=f"{item_id}.123",
        source_permalink=f"https://slack.example/{item_id}",
        author_user_id=owner_id,
        owner_user_id=owner_id,
        text_excerpt=text,
        subject_tags=["launch-date"],
        due_date="2026-06-30",
        risk_level=RiskLevel.HIGH,
        risk_types=[],
        confidence=Confidence.EXPLICIT,
        status=Status.CONTRADICTED,
    )


class RecordingClient:
    def __init__(self, *, private_channels: set[str] | None = None, members: dict[str, list[str]] | None = None) -> None:
        self.private_channels = private_channels or set()
        self.members = members or {}
        self.message_posts = []
        self.dm_opens = []

    def conversations_info(self, channel: str) -> dict:
        return {
            "ok": True,
            "channel": {
                "id": channel,
                "name": channel.lower(),
                "is_private": channel in self.private_channels,
            },
        }

    def conversations_members(self, channel: str) -> dict:
        return {"ok": True, "members": self.members.get(channel, [])}

    def conversations_open(self, users: str) -> dict:
        self.dm_opens.append(users)
        return {"ok": True, "channel": {"id": f"D{users}"}}

    def chat_postMessage(self, **kwargs) -> dict:
        self.message_posts.append(kwargs)
        return {"ok": True, "ts": f"{len(self.message_posts)}.000"}


class Logger:
    def warning(self, *_args) -> None:
        pass

    def error(self, *_args) -> None:
        pass


def make_result(*, other_channel: str = "C2", other_text: str = "Launch is next week.") -> ContradictionResult:
    newer = make_item(
        item_id="new",
        channel_id="C1",
        owner_id="U1",
        text="Launch is Friday.",
    )
    other = make_item(
        item_id="old",
        channel_id=other_channel,
        owner_id="U2",
        text=other_text,
    )
    contradiction = Contradiction(
        id="contra-1",
        item_a_id=other.id,
        item_b_id=newer.id,
        subject="launch-date",
        summary="Launch dates conflict.",
        created_at="2000-01-01T00:00:00+00:00",
    )
    return ContradictionResult(
        contradiction=contradiction,
        new_item=newer,
        existing_item=other,
    )


def test_contradiction_routes_thread_and_dm_each_owner() -> None:
    client = RecordingClient()

    post_contradiction_routes(client, make_result(), {"ts": "123.456"}, Logger())

    assert client.message_posts[0]["channel"] == "C1"
    assert client.message_posts[0]["thread_ts"] == "123.456"
    assert client.dm_opens == ["U1", "U2"]
    assert client.message_posts[1]["channel"] == "DU1"
    assert client.message_posts[2]["channel"] == "DU2"


def test_contradiction_private_cross_channel_uses_minimal_content() -> None:
    client = RecordingClient(private_channels={"CPRIVATE"}, members={"CPRIVATE": []})
    result = make_result(other_channel="CPRIVATE", other_text="secret customer launch detail")

    post_contradiction_routes(client, result, {"ts": "123.456"}, Logger())

    thread_text = client.message_posts[0]["blocks"][1]["text"]["text"]
    dm_text = client.message_posts[1]["blocks"][1]["text"]["text"]
    assert "secret customer launch detail" not in thread_text
    assert "secret customer launch detail" not in dm_text
    assert "*Due/needed by:*" in thread_text


def test_contradiction_muted_target_channel_suppresses_posts(tmp_path) -> None:
    db = SyncDB(tmp_path / "sync.db")
    client = RecordingClient()
    try:
        db.set_mute("channel:C1", "2099-01-01T00:00:00+00:00")

        post_contradiction_routes(client, make_result(), {"ts": "123.456"}, Logger(), db=db)

        assert client.message_posts == []
        assert client.dm_opens == []
    finally:
        db.close()
