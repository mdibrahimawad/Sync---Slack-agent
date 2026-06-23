from __future__ import annotations

from integrations.canvas import (
    ensure_ledger,
    fetch_existing_canvas_id,
    render_ledger_markdown,
    render_ledger_markdown_with_contradictions,
    update_ledger,
)
from models.contradiction import Contradiction
from models.item import Category, Confidence, Item, ItemKind, RiskLevel, Status
from store.db import SyncDB


def make_item(
    *,
    item_id: str,
    status: Status = Status.DETECTED,
    risk_level: RiskLevel = RiskLevel.LOW,
    text_excerpt: str = "I will send notes tomorrow.",
    due_date: str | None = "2026-06-20",
    needed_by: str | None = None,
) -> Item:
    return Item(
        id=item_id,
        kind=ItemKind.COMMITMENT,
        category=Category.FOLLOW_UP,
        source_channel_id="C1",
        source_message_ts="123.456",
        source_permalink=f"https://slack.example/{item_id}",
        author_user_id="U1",
        owner_user_id="U1",
        text_excerpt=text_excerpt,
        subject_tags=["notes"],
        due_date=due_date,
        needed_by=needed_by,
        risk_level=risk_level,
        risk_types=[],
        confidence=Confidence.EXPLICIT,
        status=status,
        created_at=f"2026-06-20T00:00:{int(item_id.split('-')[-1] or 0):02d}+00:00"
        if item_id.startswith("item-") and item_id.split("-")[-1].isdigit()
        else "2026-06-20T00:00:00+00:00",
        updated_at="2026-06-20T01:00:00+00:00",
    )


class RecordingLogger:
    def __init__(self) -> None:
        self.records = []

    def info(self, message: str, *args) -> None:
        self.records.append(("info", message, args))

    def warning(self, message: str, *args) -> None:
        self.records.append(("warning", message, args))

    def error(self, message: str, *args) -> None:
        self.records.append(("error", message, args))


class CanvasClient:
    def __init__(self) -> None:
        self.created = []
        self.edits = []
        self.info_response = {"ok": True, "channel": {"canvas": {"id": "FEXISTING"}}}
        self.create_response = {"ok": True, "canvas_id": "FNEW"}
        self.edit_response = {"ok": True}

    def conversations_canvases_create(self, **kwargs) -> dict:
        self.created.append(kwargs)
        return self.create_response

    def conversations_info(self, **kwargs) -> dict:
        return self.info_response

    def canvases_edit(self, **kwargs) -> dict:
        self.edits.append(kwargs)
        return self.edit_response


def test_render_ledger_markdown_sections_rows_and_no_evidence() -> None:
    items = [
        make_item(item_id="item-1", risk_level=RiskLevel.LOW),
        make_item(item_id="item-2", status=Status.WAITING_ON_OWNER),
        make_item(item_id="item-3", risk_level=RiskLevel.HIGH),
        make_item(item_id="item-4", status=Status.OVERDUE),
        make_item(item_id="item-5", status=Status.COMPLETED),
        make_item(item_id="item-6", status=Status.CANCELLED, text_excerpt="cancelled detail"),
    ]

    markdown = render_ledger_markdown(items)

    assert "# Sync Ledger — what needs attention" in markdown
    assert "## 🟢 Active" in markdown
    assert "## ⏳ Waiting or blocked" in markdown
    assert "## ⚠️ Worth checking" in markdown
    assert "## 🔴 Overdue" in markdown
    assert "## ⚠️ Conflicts" in markdown
    assert "## ✅ Done" in markdown
    assert "[I will send notes tomorrow.](https://slack.example/item-1) — <@U1>" in markdown
    assert "low-risk promise · 🆕 New" in markdown
    assert "high-risk promise · 🆕 New" in markdown
    assert "cancelled detail" not in markdown
    assert "Evidence:" not in markdown
    assert "rts" not in markdown


def test_render_ledger_caps_each_section() -> None:
    items = [make_item(item_id=f"item-{index}") for index in range(30)]

    markdown = render_ledger_markdown(items)
    active_section = markdown.split("## 🟢 Active", 1)[1].split("## ⏳ Waiting or blocked", 1)[0]

    assert active_section.count("- 🟢") == 25


def test_render_ledger_populates_contradictions_section() -> None:
    item_a = make_item(item_id="item-1", text_excerpt="Launch is Friday.")
    item_b = make_item(item_id="item-2", text_excerpt="Launch is next week.")
    contradiction = Contradiction(
        id="contradiction-1",
        item_a_id=item_a.id,
        item_b_id=item_b.id,
        subject="launch-date",
        summary="Launch dates conflict.",
        created_at="2026-06-20T00:00:00+00:00",
    )

    markdown = render_ledger_markdown_with_contradictions(
        [item_a, item_b],
        [(contradiction, item_a, item_b)],
    )

    contradiction_section = markdown.split("## ⚠️ Conflicts", 1)[1].split("## ✅ Done", 1)[0]
    assert "launch-date" in contradiction_section
    assert "Launch dates conflict." in contradiction_section
    assert "_Nothing here right now._" not in contradiction_section


def test_ensure_ledger_creates_and_stores_canvas_id(tmp_path) -> None:
    db = SyncDB(tmp_path / "sync.db")
    client = CanvasClient()
    try:
        canvas_id = ensure_ledger(client, db, "CLEDGER", RecordingLogger())

        assert canvas_id == "FNEW"
        assert db.get_canvas_id() == "FNEW"
        assert client.created[0]["channel_id"] == "CLEDGER"
        assert client.created[0]["document_content"]["type"] == "markdown"
    finally:
        db.close()


def test_ensure_ledger_does_not_recreate_when_stored(tmp_path) -> None:
    db = SyncDB(tmp_path / "sync.db")
    db.set_canvas_id("FSTORED")
    client = CanvasClient()
    try:
        assert ensure_ledger(client, db, "CLEDGER", RecordingLogger()) == "FSTORED"
        assert client.created == []
    finally:
        db.close()


def test_ensure_ledger_recovers_existing_canvas_id_from_conversation_info(tmp_path) -> None:
    db = SyncDB(tmp_path / "sync.db")
    client = CanvasClient()
    client.create_response = {"ok": False, "error": "channel_canvas_already_exists"}
    try:
        canvas_id = ensure_ledger(client, db, "CLEDGER", RecordingLogger())

        assert canvas_id == "FEXISTING"
        assert db.get_canvas_id() == "FEXISTING"
    finally:
        db.close()


def test_fetch_existing_canvas_id_logs_full_response_when_shape_unknown() -> None:
    client = CanvasClient()
    client.info_response = {"ok": True, "channel": {"id": "CLEDGER", "name": "sync"}}
    logger = RecordingLogger()

    assert fetch_existing_canvas_id(client, "CLEDGER", logger) is None
    assert logger.records[-1][0] == "error"
    assert logger.records[-1][2][0] == client.info_response


def test_update_ledger_applies_single_markdown_replace(tmp_path) -> None:
    db = SyncDB(tmp_path / "sync.db")
    client = CanvasClient()
    db.set_canvas_id("FLEDGER")
    db.create_item(make_item(item_id="item-1"))
    try:
        update_ledger(client, db, RecordingLogger())

        assert len(client.edits) == 1
        edit = client.edits[0]
        assert edit["canvas_id"] == "FLEDGER"
        assert len(edit["changes"]) == 1
        assert edit["changes"][0]["operation"] == "replace"
        assert edit["changes"][0]["document_content"]["type"] == "markdown"
        assert "I will send notes tomorrow." in edit["changes"][0]["document_content"]["markdown"]
    finally:
        db.close()
