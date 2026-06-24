import json
import threading

from models.contradiction import Contradiction
from models.item import (
    Category,
    Confidence,
    Evidence,
    EvidenceSource,
    EvidenceType,
    Item,
    ItemKind,
    RiskLevel,
    RiskType,
    Status,
    Verification,
    VerificationVerdict,
)
from models.team import Team
from store.db import SyncDB


def make_item() -> Item:
    return Item(
        id="item-1",
        kind=ItemKind.COMMITMENT,
        category=Category.PRODUCT_PROMISE,
        source_channel_id="C1",
        source_message_ts="123.456",
        thread_ts="123.456",
        source_permalink="https://slack.example/message",
        author_user_id="U1",
        owner_user_id="U1",
        text_excerpt="We can support SSO by the end of June.",
        claim=None,
        subject_tags=["sso", "feature:sso"],
        due_date="2026-06-30",
        due_date_raw="end of June",
        needs_team=None,
        needs_what=None,
        needed_by=None,
        risk_level=RiskLevel.HIGH,
        risk_types=[RiskType.CUSTOMER_TRUST_RISK, RiskType.DEADLINE_RISK],
        confidence=Confidence.EXPLICIT,
        verification=Verification(
            verdict=VerificationVerdict.CONTRADICTED,
            summary="Roadmap says Q4.",
            suggested_response="I will confirm the SSO timeline.",
            checked_source="mock",
        ),
        evidence=[
            Evidence(
                type=EvidenceType.ROADMAP_REFERENCE,
                ref="roadmap#sso",
                snippet="SSO planned Q4 2026",
                source=EvidenceSource.MOCK,
            ),
            Evidence(
                type=EvidenceType.PREVIOUS_SIMILAR_ITEM,
                ref="https://slack.example/thread",
                snippet="prior thread",
                source=EvidenceSource.RTS,
                transient=True,
            ),
        ],
        linked_item_ids=["item-2"],
        created_at="2026-06-20T00:00:00+00:00",
        updated_at="2026-06-20T00:00:00+00:00",
    )


def test_init_creates_all_tables_indexes_and_wal(tmp_path) -> None:
    db = SyncDB(tmp_path / "sync.db")
    try:
        journal_mode = db.conn.execute("PRAGMA journal_mode").fetchone()[0]
        assert journal_mode == "wal"

        table_rows = db.conn.execute(
            """
            SELECT name
            FROM sqlite_master
            WHERE type = ?
            """,
            ("table",),
        ).fetchall()
        assert {row["name"] for row in table_rows} >= {
            "items",
            "item_subjects",
            "teams",
            "contradictions",
            "processed_events",
            "mutes",
            "canvas_meta",
        }

        index_rows = db.conn.execute(
            """
            SELECT name
            FROM sqlite_master
            WHERE type = ?
            """,
            ("index",),
        ).fetchall()
        assert {row["name"] for row in index_rows} >= {
            "idx_items_status",
            "idx_subjects",
        }
    finally:
        db.close()


def test_create_read_and_update_item_round_trip(tmp_path) -> None:
    db = SyncDB(tmp_path / "sync.db")
    try:
        item = make_item()
        db.create_item(item)

        loaded = db.get_item(item.id)
        assert loaded is not None
        assert loaded.id == item.id
        assert loaded.subject_tags == ["sso", "feature:sso"]
        assert loaded.risk_types == [
            RiskType.CUSTOMER_TRUST_RISK,
            RiskType.DEADLINE_RISK,
        ]
        assert loaded.verification == item.verification
        assert loaded.linked_item_ids == ["item-2"]

        assert [entry.source for entry in loaded.evidence] == [EvidenceSource.MOCK]
        stored_evidence = db.conn.execute(
            """
            SELECT evidence
            FROM items
            WHERE id = ?
            """,
            (item.id,),
        ).fetchone()["evidence"]
        assert [entry["source"] for entry in json.loads(stored_evidence)] == ["mock"]

        subjects = db.conn.execute(
            """
            SELECT subject
            FROM item_subjects
            WHERE item_id = ?
            ORDER BY subject
            """,
            (item.id,),
        ).fetchall()
        assert [row["subject"] for row in subjects] == ["feature:sso", "sso"]
        assert [subject_item.id for subject_item in db.items_for_subject("sso")] == [item.id]

        updated = item.model_copy(
            update={
                "status": Status.CONFIRMED,
                "subject_tags": ["sso"],
                "updated_at": "2026-06-20T01:00:00+00:00",
            }
        )
        db.update_item(updated)

        loaded_updated = db.get_item(item.id)
        assert loaded_updated is not None
        assert loaded_updated.status == Status.CONFIRMED
        assert loaded_updated.subject_tags == ["sso"]
        assert loaded_updated.updated_at == "2026-06-20T01:00:00+00:00"

        updated_subjects = db.conn.execute(
            """
            SELECT subject
            FROM item_subjects
            WHERE item_id = ?
            """,
            (item.id,),
        ).fetchall()
        assert [row["subject"] for row in updated_subjects] == ["sso"]
    finally:
        db.close()


def test_team_contradiction_and_support_tables(tmp_path) -> None:
    db = SyncDB(tmp_path / "sync.db")
    try:
        team = Team(
            id="team-backend",
            name="Backend",
            channel_ids=["CBE", "CAPI"],
            lead_user_id="ULEAD",
            manager_user_id="UMGR",
            user_group_id="SBE",
            github_repo="acme/backend",
            jira_project_key="BE",
            aliases=["backend team", "api"],
        )
        db.upsert_team(team)
        assert db.get_team(team.id) == team

        changed_team = team.model_copy(update={"aliases": ["backend"]})
        db.upsert_team(changed_team)
        assert db.get_team(team.id) == changed_team

        contradiction = Contradiction(
            id="contradiction-1",
            item_a_id="item-1",
            item_b_id="item-2",
            subject="launch-date",
            summary="The launch dates conflict.",
            created_at="2026-06-20T00:00:00+00:00",
        )
        db.create_contradiction(contradiction)
        assert db.get_contradiction(contradiction.id) == contradiction

        db.mark_processed_event("C1:123.456", "2026-06-20T00:00:00+00:00")
        assert db.has_processed_event("C1:123.456") is True
        assert db.has_processed_event("C1:999.000") is False

        db.set_mute("channel:C1", "2026-06-21T00:00:00+00:00")
        assert db.get_mute("channel:C1") == "2026-06-21T00:00:00+00:00"
        assert db.get_mute("channel:C2") is None

        db.set_canvas_meta("ledger_canvas_id", "F123")
        assert db.get_canvas_meta("ledger_canvas_id") == "F123"
        assert db.get_canvas_meta("missing") is None
        assert db.get_canvas_id() == "F123"

        db.set_canvas_id("F456")
        assert db.get_canvas_id() == "F456"
    finally:
        db.close()


def test_reset_demo_data_clears_items_and_preserves_teams_and_canvas(tmp_path) -> None:
    db = SyncDB(tmp_path / "sync.db")
    try:
        team = Team(
            id="team-backend",
            name="Backend",
            channel_ids=["CBE"],
            lead_user_id="ULEAD",
            manager_user_id="UMGR",
            aliases=[],
        )
        db.upsert_team(team)
        item = make_item()
        db.create_item(item)
        db.create_contradiction(
            Contradiction(
                id="contradiction-1",
                item_a_id="item-1",
                item_b_id="item-2",
                subject="sso",
                summary="Conflict",
                created_at="2026-06-20T00:00:00+00:00",
            )
        )
        db.mark_processed_event("C1:123.456", "2026-06-20T00:00:00+00:00")
        db.set_mute("channel:C1", "2026-06-21T00:00:00+00:00")
        db.set_canvas_id("FLEDGER")

        db.reset_demo_data()

        assert db.list_items() == []
        assert db.items_for_subject("sso") == []
        assert db.list_contradictions() == []
        assert db.has_processed_event("C1:123.456") is False
        assert db.get_mute("channel:C1") is None
        assert db.get_team("team-backend") == team
        assert db.get_canvas_id() == "FLEDGER"
    finally:
        db.close()


def test_upsert_team_works_from_worker_threads(tmp_path) -> None:
    db = SyncDB(tmp_path / "sync.db")
    errors: list[BaseException] = []

    def write_team(index: int) -> None:
        try:
            db.upsert_team(
                Team(
                    id=f"team-{index}",
                    name=f"Team {index}",
                    channel_ids=[f"C{index}"],
                    lead_user_id=f"ULEAD{index}",
                    manager_user_id=f"UMGR{index}",
                    user_group_id=f"S{index}",
                    github_repo=f"acme/team-{index}",
                    jira_project_key=f"T{index}",
                    aliases=[f"team {index}"],
                )
            )
        except BaseException as exc:
            errors.append(exc)

    try:
        threads = [threading.Thread(target=write_team, args=(index,)) for index in range(5)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()

        assert errors == []
        assert sorted(team.id for team in db.list_teams()) == [
            "team-0",
            "team-1",
            "team-2",
            "team-3",
            "team-4",
        ]
    finally:
        db.close()


def test_list_audit_since_returns_all_in_window_entries_without_cap(tmp_path) -> None:
    db = SyncDB(tmp_path / "sync.db")
    try:
        db.append_audit(action="completed", item_id="old", ts="2026-05-01T00:00:00+00:00")
        for index in range(125):
            db.append_audit(
                action="completed" if index % 2 == 0 else "edited",
                item_id=f"item-{index}",
                ts=f"2026-06-20T00:{index % 60:02d}:00+00:00",
            )

        all_entries = db.list_audit_since("2026-06-01T00:00:00+00:00")
        completed_entries = db.list_audit_since("2026-06-01T00:00:00+00:00", action="completed")

        assert len(all_entries) == 125
        assert len(completed_entries) == 63
        assert all(entry["action"] == "completed" for entry in completed_entries)
    finally:
        db.close()
