from __future__ import annotations

from datetime import UTC, datetime

from config import Settings
from core.team_registry import TeamRegistry
from demo.player import DemoPlayer
from demo.types import Act, Beat, BeatType, ChannelSpec, DemoScript, Persona, PlaybackOptions, TeamSpec
from models.item import Category, Confidence, EscalationTier, Item, ItemKind, RiskLevel, Status
from store.db import SyncDB


class Logger:
    def __init__(self) -> None:
        self.records = []

    def info(self, message: str, *args) -> None:
        self.records.append(("info", message, args))

    def warning(self, message: str, *args) -> None:
        self.records.append(("warning", message, args))

    def error(self, message: str, *args) -> None:
        self.records.append(("error", message, args))

    def exception(self, message: str, *args) -> None:
        self.records.append(("exception", message, args))


class RecordingClient:
    def __init__(
        self,
        *,
        channels: set[str] | None = None,
        missing_customize_scope: bool = False,
        missing_reaction_scope: bool = False,
    ) -> None:
        self.channels = channels if channels is not None else {"CDEAL", "CBACKEND", "CMARKETING", "CLEDGER"}
        self.missing_customize_scope = missing_customize_scope
        self.missing_reaction_scope = missing_reaction_scope
        self.info_calls = []
        self.posts = []
        self.reactions = []
        self.next_ts = 1

    def conversations_info(self, channel: str) -> dict:
        self.info_calls.append(channel)
        if channel not in self.channels:
            return {"ok": False, "error": "channel_not_found"}
        return {"ok": True, "channel": {"id": channel, "name": channel.lower()}}

    def chat_postMessage(self, **kwargs) -> dict:
        if self.missing_customize_scope and "username" in kwargs:
            return {"ok": False, "error": "missing_scope"}
        if kwargs["channel"] not in self.channels:
            return {"ok": False, "error": "not_in_channel"}
        ts = f"{self.next_ts}.000"
        self.next_ts += 1
        self.posts.append({**kwargs, "ts": ts})
        return {"ok": True, "channel": kwargs["channel"], "ts": ts}

    def reactions_add(self, **kwargs) -> dict:
        self.reactions.append(kwargs)
        if self.missing_reaction_scope:
            return {"ok": False, "error": "missing_scope"}
        return {"ok": True}


def make_settings(*, channel_map: str = '{"deal":"CDEAL","backend":"CBACKEND","marketing":"CMARKETING"}') -> Settings:
    return Settings(
        llm_base_url="http://localhost:1234/v1",
        llm_api_key="test",
        llm_model="local",
        slack_bot_token="xoxb-test",
        slack_app_token="xapp-test",
        slack_signing_secret="secret",
        slack_user_token="xoxp-test",
        ledger_channel="CLEDGER",
        demo_user_id="UDEMO",
        demo_channel_map_json=channel_map,
    )


def make_script(beats: tuple[Beat, ...], *, second_act: bool = False) -> DemoScript:
    acts = [Act(key="act-1", title="Act 1", beats=beats)]
    if second_act:
        acts.append(
            Act(
                key="act-2",
                title="Act 2",
                beats=(
                    Beat(
                        key="act-2-chat",
                        type=BeatType.CHATTER,
                        channel="backend",
                        persona="sam",
                        text="Backend note.",
                    ),
                ),
            )
        )
    return DemoScript(
        personas={
            "maya": Persona(username="Maya Chen", icon_emoji=":woman-office-worker:"),
            "sam": Persona(username="Sam Rivera", icon_emoji=":technologist:"),
        },
        channels={
            "deal": ChannelSpec(key="deal", label="Deal"),
            "backend": ChannelSpec(key="backend", label="Backend"),
            "marketing": ChannelSpec(key="marketing", label="Marketing"),
        },
        teams=(
            TeamSpec(id="sales", name="Sales", channel="deal", aliases=("deal team",)),
            TeamSpec(id="backend", name="Backend", channel="backend", aliases=("api",), github_repo="acme/backend"),
        ),
        acts=tuple(acts),
    )


def make_item(*, item_id: str, channel: str, ts: str, owner: str = "UDEMO") -> Item:
    return Item(
        id=item_id,
        kind=ItemKind.COMMITMENT,
        category=Category.FOLLOW_UP,
        source_channel_id=channel,
        source_message_ts=ts,
        source_permalink=f"https://slack.example/{channel}/{ts}",
        author_user_id=owner,
        owner_user_id=owner,
        text_excerpt="Tracked promise",
        subject_tags=["demo"],
        due_date="2026-06-30",
        risk_level=RiskLevel.MEDIUM,
        risk_types=[],
        confidence=Confidence.EXPLICIT,
        status=Status.DETECTED,
    )


def make_player(tmp_path, script: DemoScript, client: RecordingClient, *, handle_message_fn=None, escalation_fn=None):
    tmp_path.mkdir(parents=True, exist_ok=True)
    db = SyncDB(tmp_path / "sync.db")
    registry = TeamRegistry(db, ledger_channel="CLEDGER")
    sleeps = []
    prints = []
    player = DemoPlayer(
        client=client,
        db=db,
        registry=registry,
        settings=make_settings(),
        script=script,
        logger=Logger(),
        user_client=object(),
        handle_message_fn=handle_message_fn or (lambda **_kwargs: None),
        update_ledger_fn=lambda *_args: None,
        sleeper=lambda seconds: sleeps.append(seconds),
        print_fn=lambda text: prints.append(text),
        now_fn=lambda: datetime(2026, 6, 22, 12, tzinfo=UTC),
        escalation_fn=escalation_fn,
    )
    return player, db, sleeps, prints


def test_beats_post_in_order_and_track_uses_demo_owner(tmp_path) -> None:
    calls = []
    script = make_script(
        (
            Beat(key="chat", type=BeatType.CHATTER, channel="deal", persona="maya", text="Hello."),
            Beat(key="track", type=BeatType.TRACK, channel="deal", persona="maya", text="I will follow up."),
        )
    )
    client = RecordingClient()

    def fake_handle_message(**kwargs) -> None:
        calls.append(kwargs)
        event = kwargs["event"]
        kwargs["db"].create_item(make_item(item_id="item-1", channel=event["channel"], ts=event["ts"]))

    player, db, sleeps, _prints = make_player(tmp_path, script, client, handle_message_fn=fake_handle_message)
    try:
        result = player.run(PlaybackOptions(speed_multiplier=0))

        assert [post["text"] for post in client.posts] == ["Hello.", "I will follow up."]
        assert len(calls) == 1
        assert calls[0]["force"] is True
        assert calls[0]["event"]["user"] == "UDEMO"
        assert result.outcomes[1].item_ids == ("item-1",)
        assert sleeps == []
    finally:
        db.close()


def test_persona_customize_and_missing_scope_fallback(tmp_path) -> None:
    script = make_script((Beat(key="chat", type=BeatType.CHATTER, channel="deal", persona="maya", text="Hello."),))
    client = RecordingClient(missing_customize_scope=True)
    player, db, _sleeps, prints = make_player(tmp_path, script, client)
    try:
        player.run(PlaybackOptions(speed_multiplier=0))

        assert client.posts == [{"channel": "CDEAL", "text": "*Maya Chen:* Hello.", "ts": "1.000"}]
        assert any("persona fallback" in line for line in prints)
    finally:
        db.close()


def test_channel_resolution_fallback_skip_and_teams(tmp_path) -> None:
    script = make_script((Beat(key="chat", type=BeatType.CHATTER, channel="deal", persona="maya", text="Hello."),))
    fallback_client = RecordingClient(channels={"CLEDGER"})
    fallback_player, fallback_db, _sleeps, _prints = make_player(tmp_path / "fallback", script, fallback_client)
    try:
        result = fallback_player.run(PlaybackOptions(speed_multiplier=0))

        assert result.outcomes[0].channel_id == "CLEDGER"
        assert fallback_client.posts[0]["channel"] == "CLEDGER"
        assert fallback_db.get_team("sales").channel_ids == ["CLEDGER"]
        assert fallback_db.get_team("sales").lead_user_id == "UDEMO"
        assert fallback_db.get_team("sales").manager_user_id == "UDEMO"
    finally:
        fallback_db.close()

    skip_client = RecordingClient(channels=set())
    skip_player, skip_db, _sleeps, _prints = make_player(tmp_path / "skip", script, skip_client)
    try:
        result = skip_player.run(PlaybackOptions(speed_multiplier=0))

        assert result.skipped == 1
        assert skip_client.posts == []
    finally:
        skip_db.close()


def test_escalate_resolves_prior_item_and_fires_tier(tmp_path) -> None:
    calls = []
    script = make_script(
        (
            Beat(key="track", type=BeatType.TRACK, channel="deal", persona="maya", text="I will follow up."),
            Beat(key="active", type=BeatType.ESCALATE, ref="track", tier=EscalationTier.ACTIVE),
        )
    )
    client = RecordingClient()

    def fake_handle_message(**kwargs) -> None:
        event = kwargs["event"]
        kwargs["db"].create_item(make_item(item_id="item-1", channel=event["channel"], ts=event["ts"]))

    def fake_escalation(_client, item, tier, _registry, _logger) -> None:
        calls.append((item.id, tier))

    player, db, _sleeps, _prints = make_player(
        tmp_path,
        script,
        client,
        handle_message_fn=fake_handle_message,
        escalation_fn=fake_escalation,
    )
    try:
        player.run(PlaybackOptions(speed_multiplier=0))

        assert calls == [("item-1", EscalationTier.ACTIVE)]
        loaded = db.get_item("item-1")
        assert loaded is not None
        assert loaded.last_tier == EscalationTier.ACTIVE
        assert loaded.due_date == "2026-06-21"
    finally:
        db.close()


def test_react_adds_visible_reaction_and_missing_scope_still_completes(tmp_path) -> None:
    script = make_script(
        (
            Beat(key="track", type=BeatType.TRACK, channel="deal", persona="maya", text="I will follow up."),
            Beat(key="done", type=BeatType.REACT, ref="track"),
        )
    )
    client = RecordingClient(missing_reaction_scope=True)

    def fake_handle_message(**kwargs) -> None:
        event = kwargs["event"]
        kwargs["db"].create_item(make_item(item_id="item-1", channel=event["channel"], ts=event["ts"]))

    player, db, _sleeps, prints = make_player(tmp_path, script, client, handle_message_fn=fake_handle_message)
    try:
        result = player.run(PlaybackOptions(speed_multiplier=0))

        assert client.reactions == [{"channel": "CDEAL", "timestamp": "1.000", "name": "white_check_mark"}]
        loaded = db.get_item("item-1")
        assert loaded is not None
        assert loaded.status == Status.COMPLETED
        assert result.outcomes[1].message == "completed without visible reaction"
        assert any("missing reactions:write" in line for line in prints)
    finally:
        db.close()


def test_resilience_continues_after_failed_beat(tmp_path) -> None:
    script = make_script(
        (
            Beat(key="bad", type=BeatType.TRACK, channel="deal", persona="maya", text="Bad."),
            Beat(key="good", type=BeatType.CHATTER, channel="deal", persona="maya", text="Good."),
        )
    )
    client = RecordingClient()

    def failing_handle_message(**_kwargs) -> None:
        raise RuntimeError("detector failed")

    player, db, _sleeps, _prints = make_player(tmp_path, script, client, handle_message_fn=failing_handle_message)
    try:
        result = player.run(PlaybackOptions(speed_multiplier=0))

        assert result.failed == 1
        assert result.succeeded == 1
        assert [post["text"] for post in client.posts] == ["Bad.", "Good."]
    finally:
        db.close()


def test_dry_run_makes_no_slack_or_db_calls_and_act_filter(tmp_path) -> None:
    script = make_script(
        (Beat(key="chat", type=BeatType.CHATTER, channel="deal", persona="maya", text="Hello."),),
        second_act=True,
    )
    client = RecordingClient()
    player, db, _sleeps, prints = make_player(tmp_path, script, client)
    try:
        result = player.run(PlaybackOptions(dry_run=True, act="act-2"))

        assert result.skipped == 1
        assert client.info_calls == []
        assert client.posts == []
        assert db.list_teams() == []
        assert any("act-2/act-2-chat" in line for line in prints)
        assert all("act-1/chat" not in line for line in prints)
    finally:
        db.close()
