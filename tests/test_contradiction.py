from __future__ import annotations

from core.contradiction import ContradictionSchema, find_and_record_contradictions
from models.item import Category, Confidence, Item, ItemKind, RiskLevel, Status
from store.db import SyncDB


def make_item(
    *,
    item_id: str,
    subject_tags: list[str] | None = None,
    due_date: str | None = None,
    due_date_raw: str | None = None,
    claim: str | None = None,
    status: Status = Status.DETECTED,
    created_at: str = "2026-06-20T00:00:00+00:00",
    text_excerpt: str = "Launch date is set.",
) -> Item:
    return Item(
        id=item_id,
        kind=ItemKind.COMMITMENT,
        category=Category.DELIVERY_PROMISE,
        source_channel_id="C1",
        source_message_ts=f"{item_id}.123",
        source_permalink=f"https://slack.example/{item_id}",
        author_user_id=f"U{item_id}",
        owner_user_id=f"U{item_id}",
        text_excerpt=text_excerpt,
        claim=claim,
        subject_tags=subject_tags or ["launch-date"],
        due_date=due_date,
        due_date_raw=due_date_raw,
        risk_level=RiskLevel.MEDIUM,
        risk_types=[],
        confidence=Confidence.EXPLICIT,
        status=status,
        created_at=created_at,
        updated_at=created_at,
    )


class Logger:
    def warning(self, *_args) -> None:
        pass


def no_llm(_prompt: str, _schema_model: type[ContradictionSchema]):
    return None


def fake_llm(payload: dict):
    def _fake(_prompt: str, schema_model: type[ContradictionSchema]) -> ContradictionSchema:
        return schema_model.model_validate(payload)

    return _fake


def test_deterministic_date_conflict_uses_resolved_due_date(tmp_path) -> None:
    db = SyncDB(tmp_path / "sync.db")
    try:
        existing = make_item(
            item_id="old",
            due_date="2026-06-30",
            due_date_raw="end of June",
            created_at="2026-06-10T00:00:00+00:00",
        )
        new = make_item(
            item_id="new",
            due_date="2026-07-03",
            due_date_raw="next Friday",
        )
        db.create_item(existing)
        db.create_item(new)

        results = find_and_record_contradictions(new, db=db, logger=Logger(), chat_json_fn=no_llm)

        assert len(results) == 1
        assert results[0].contradiction.subject == "launch-date"
        assert db.get_item(existing.id).status == Status.CONTRADICTED
        assert db.get_item(new.id).status == Status.CONTRADICTED
        assert db.get_item(existing.id).linked_item_ids == [new.id]
        assert db.get_item(new.id).linked_item_ids == [existing.id]
    finally:
        db.close()


def test_same_resolved_dates_do_not_trigger_deterministic_shortcut(tmp_path) -> None:
    db = SyncDB(tmp_path / "sync.db")
    try:
        existing = make_item(
            item_id="old",
            due_date="2026-06-30",
            due_date_raw="end of June",
            created_at="2026-06-10T00:00:00+00:00",
        )
        new = make_item(
            item_id="new",
            due_date="2026-06-30",
            due_date_raw="June 30th",
        )
        db.create_item(existing)
        db.create_item(new)

        assert find_and_record_contradictions(new, db=db, logger=Logger(), chat_json_fn=no_llm) == []
        assert db.list_contradictions() == []
    finally:
        db.close()


def test_structured_claim_conflict_is_deterministic_but_unstructured_falls_to_llm(tmp_path) -> None:
    db = SyncDB(tmp_path / "sync.db")
    try:
        db.create_item(
            make_item(
                item_id="old",
                claim="launch_date = 2026-06-30",
                created_at="2026-06-10T00:00:00+00:00",
            )
        )
        new = make_item(item_id="new", claim="launch date: 2026-07-03")
        db.create_item(new)

        results = find_and_record_contradictions(new, db=db, logger=Logger(), chat_json_fn=no_llm)

        assert len(results) == 1
        assert "different answers" in results[0].contradiction.summary
    finally:
        db.close()


def test_llm_path_and_dedup_both_orderings(tmp_path) -> None:
    db = SyncDB(tmp_path / "sync.db")
    try:
        existing = make_item(
            item_id="old",
            claim="The launch is probably fine.",
            created_at="2026-06-10T00:00:00+00:00",
        )
        new = make_item(item_id="new", claim="The launch is blocked.")
        db.create_item(existing)
        db.create_item(new)

        results = find_and_record_contradictions(
            new,
            db=db,
            logger=Logger(),
            chat_json_fn=fake_llm(
                {
                    "contradicts": True,
                    "summary": "One item says launch is fine and the other says it is blocked.",
                }
            ),
        )

        assert len(results) == 1
        assert len(db.list_contradictions()) == 1
        assert find_and_record_contradictions(new, db=db, logger=Logger(), chat_json_fn=no_llm) == []
        assert db.contradiction_exists_between(new.id, existing.id) is True
    finally:
        db.close()


def test_candidate_query_filters_cancelled_old_unrelated_and_self(tmp_path) -> None:
    db = SyncDB(tmp_path / "sync.db")
    try:
        new = make_item(item_id="new", created_at="2026-06-20T00:00:00+00:00")
        valid = make_item(item_id="valid", created_at="2026-06-01T00:00:00+00:00")
        cancelled = make_item(item_id="cancelled", status=Status.CANCELLED)
        old = make_item(item_id="old", created_at="2026-02-01T00:00:00+00:00")
        unrelated = make_item(item_id="other", subject_tags=["other-subject"])
        for item in (new, valid, cancelled, old, unrelated):
            db.create_item(item)

        candidates = db.contradiction_candidates(new, "2026-03-22T00:00:00+00:00")

        assert [item.id for item in candidates] == ["valid"]
    finally:
        db.close()
