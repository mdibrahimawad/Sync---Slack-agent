from __future__ import annotations

import json
import sqlite3
import threading
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

from core.redaction import redact_obj, redact_text
from models.company import CompanyProfile, RoadmapEntry
from models.contradiction import Contradiction
from models.item import EvidenceSource, Item
from models.team import Team


SCHEMA_SQL = """
PRAGMA journal_mode=WAL;
CREATE TABLE IF NOT EXISTS items (
  id TEXT PRIMARY KEY, kind TEXT, category TEXT,
  source_channel_id TEXT, source_message_ts TEXT, thread_ts TEXT, source_permalink TEXT,
  author_user_id TEXT, owner_user_id TEXT, assigned_to TEXT,
  text_excerpt TEXT, claim TEXT,
  subject_tags TEXT,
  due_date TEXT, due_date_raw TEXT,
  needs_team TEXT, needs_what TEXT, needed_by TEXT,
  risk_level TEXT, risk_types TEXT,
  confidence TEXT, status TEXT,
  verification TEXT,
  evidence TEXT,
  linked_item_ids TEXT,
  last_tier TEXT, last_pinged_at TEXT,
  card_channel_id TEXT, card_message_ts TEXT,
  created_at TEXT, updated_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_items_status ON items(status);
CREATE TABLE IF NOT EXISTS item_subjects (item_id TEXT, subject TEXT);
CREATE INDEX IF NOT EXISTS idx_subjects ON item_subjects(subject);
CREATE TABLE IF NOT EXISTS teams (
  id TEXT PRIMARY KEY, name TEXT, channel_ids TEXT, lead_user_id TEXT,
  manager_user_id TEXT, user_group_id TEXT, github_repo TEXT, jira_project_key TEXT, aliases TEXT
);
CREATE TABLE IF NOT EXISTS contradictions (
  id TEXT PRIMARY KEY, item_a_id TEXT, item_b_id TEXT, subject TEXT, summary TEXT, created_at TEXT
);
CREATE TABLE IF NOT EXISTS processed_events (key TEXT PRIMARY KEY, seen_at TEXT);
CREATE TABLE IF NOT EXISTS mutes (target TEXT PRIMARY KEY, until TEXT);
CREATE TABLE IF NOT EXISTS canvas_meta (k TEXT PRIMARY KEY, v TEXT);
CREATE TABLE IF NOT EXISTS audit_log (
  id TEXT PRIMARY KEY,
  ts TEXT,
  actor_user_id TEXT,
  action TEXT,
  item_id TEXT,
  channel_id TEXT,
  detail TEXT
);
CREATE INDEX IF NOT EXISTS idx_audit_item_ts ON audit_log(item_id, ts);
CREATE INDEX IF NOT EXISTS idx_audit_ts ON audit_log(ts);
CREATE TABLE IF NOT EXISTS company_profile (
  id TEXT PRIMARY KEY,
  name TEXT,
  description TEXT,
  vocabulary TEXT,
  policies TEXT,
  updated_at TEXT,
  updated_by TEXT
);
CREATE TABLE IF NOT EXISTS company_roadmap (
  topic TEXT PRIMARY KEY,
  status TEXT,
  timeframe TEXT,
  ref TEXT,
  aliases TEXT,
  snippet TEXT
);
"""


ITEM_COLUMNS = (
    "id",
    "kind",
    "category",
    "source_channel_id",
    "source_message_ts",
    "thread_ts",
    "source_permalink",
    "author_user_id",
    "owner_user_id",
    "assigned_to",
    "text_excerpt",
    "claim",
    "subject_tags",
    "due_date",
    "due_date_raw",
    "needs_team",
    "needs_what",
    "needed_by",
    "risk_level",
    "risk_types",
    "confidence",
    "status",
    "verification",
    "evidence",
    "linked_item_ids",
    "last_tier",
    "last_pinged_at",
    "card_channel_id",
    "card_message_ts",
    "created_at",
    "updated_at",
)


def _dumps(value: Any) -> str:
    return json.dumps(value, separators=(",", ":"))


def _loads(value: str | None, default: Any) -> Any:
    if value is None or value == "":
        return default
    return json.loads(value)


def _filter_persisted_evidence(evidence: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [entry for entry in evidence if entry.get("source") != EvidenceSource.RTS.value]


def _item_values(item: Item) -> tuple[Any, ...]:
    data = redact_obj(item.model_dump(mode="json"))
    data["subject_tags"] = _dumps(data["subject_tags"])
    data["risk_types"] = _dumps(data["risk_types"])
    data["verification"] = None if data["verification"] is None else _dumps(data["verification"])
    data["evidence"] = _dumps(_filter_persisted_evidence(data["evidence"]))
    data["linked_item_ids"] = _dumps(data["linked_item_ids"])
    return tuple(data[column] for column in ITEM_COLUMNS)


def _row_to_item(row: sqlite3.Row) -> Item:
    data = dict(row)
    data["subject_tags"] = _loads(data["subject_tags"], [])
    data["risk_types"] = _loads(data["risk_types"], [])
    data["verification"] = _loads(data["verification"], None)
    data["evidence"] = _loads(data["evidence"], [])
    data["linked_item_ids"] = _loads(data["linked_item_ids"], [])
    return Item.model_validate(data)


class SyncDB:
    def __init__(self, path: str | Path):
        self.path = str(path)
        self._write_lock = threading.Lock()
        self.conn = sqlite3.connect(self.path, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.executescript(SCHEMA_SQL)
        self._ensure_item_columns()
        self._ensure_audit_schema()
        self._ensure_company_context_schema()

    def close(self) -> None:
        with self._write_lock:
            self.conn.close()

    def _ensure_item_columns(self) -> None:
        rows = self.conn.execute("PRAGMA table_info(items)").fetchall()
        existing = {row["name"] for row in rows}
        with self._write_lock, self.conn:
            if "card_channel_id" not in existing:
                self.conn.execute("ALTER TABLE items ADD COLUMN card_channel_id TEXT")
            if "card_message_ts" not in existing:
                self.conn.execute("ALTER TABLE items ADD COLUMN card_message_ts TEXT")

    def _ensure_audit_schema(self) -> None:
        with self._write_lock, self.conn:
            self.conn.execute(
                """
                CREATE TABLE IF NOT EXISTS audit_log (
                  id TEXT PRIMARY KEY,
                  ts TEXT,
                  actor_user_id TEXT,
                  action TEXT,
                  item_id TEXT,
                  channel_id TEXT,
                  detail TEXT
                )
                """
            )
            self.conn.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_audit_item_ts
                ON audit_log(item_id, ts)
                """
            )
            self.conn.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_audit_ts
                ON audit_log(ts)
                """
            )

    def _ensure_company_context_schema(self) -> None:
        with self._write_lock, self.conn:
            self.conn.execute(
                """
                CREATE TABLE IF NOT EXISTS company_profile (
                  id TEXT PRIMARY KEY,
                  name TEXT,
                  description TEXT,
                  vocabulary TEXT,
                  policies TEXT,
                  updated_at TEXT,
                  updated_by TEXT
                )
                """
            )
            self.conn.execute(
                """
                CREATE TABLE IF NOT EXISTS company_roadmap (
                  topic TEXT PRIMARY KEY,
                  status TEXT,
                  timeframe TEXT,
                  ref TEXT,
                  aliases TEXT,
                  snippet TEXT
                )
                """
            )

    def create_item(self, item: Item) -> None:
        with self._write_lock, self.conn:
            self.conn.execute(
                """
                INSERT INTO items (
                  id, kind, category,
                  source_channel_id, source_message_ts, thread_ts, source_permalink,
                  author_user_id, owner_user_id, assigned_to,
                  text_excerpt, claim,
                  subject_tags,
                  due_date, due_date_raw,
                  needs_team, needs_what, needed_by,
                  risk_level, risk_types,
                  confidence, status,
                  verification,
                  evidence,
                  linked_item_ids,
                  last_tier, last_pinged_at,
                  card_channel_id, card_message_ts,
                  created_at, updated_at
                ) VALUES (
                  ?, ?, ?,
                  ?, ?, ?, ?,
                  ?, ?, ?,
                  ?, ?,
                  ?,
                  ?, ?,
                  ?, ?, ?,
                  ?, ?,
                  ?, ?,
                  ?,
                  ?,
                  ?,
                  ?, ?,
                  ?, ?,
                  ?, ?
                )
                """,
                _item_values(item),
            )
            self._replace_item_subjects(item)

    def update_item(self, item: Item) -> None:
        with self._write_lock, self.conn:
            self.conn.execute(
                """
                UPDATE items
                SET kind = ?,
                    category = ?,
                    source_channel_id = ?,
                    source_message_ts = ?,
                    thread_ts = ?,
                    source_permalink = ?,
                    author_user_id = ?,
                    owner_user_id = ?,
                    assigned_to = ?,
                    text_excerpt = ?,
                    claim = ?,
                    subject_tags = ?,
                    due_date = ?,
                    due_date_raw = ?,
                    needs_team = ?,
                    needs_what = ?,
                    needed_by = ?,
                    risk_level = ?,
                    risk_types = ?,
                    confidence = ?,
                    status = ?,
                    verification = ?,
                    evidence = ?,
                    linked_item_ids = ?,
                    last_tier = ?,
                    last_pinged_at = ?,
                    card_channel_id = ?,
                    card_message_ts = ?,
                    created_at = ?,
                    updated_at = ?
                WHERE id = ?
                """,
                _item_values(item)[1:] + (item.id,),
            )
            self._replace_item_subjects(item)

    def get_item(self, item_id: str) -> Item | None:
        row = self.conn.execute(
            """
            SELECT id, kind, category,
                   source_channel_id, source_message_ts, thread_ts, source_permalink,
                   author_user_id, owner_user_id, assigned_to,
                   text_excerpt, claim,
                   subject_tags,
                   due_date, due_date_raw,
                   needs_team, needs_what, needed_by,
                   risk_level, risk_types,
                   confidence, status,
                   verification,
                   evidence,
                   linked_item_ids,
                   last_tier, last_pinged_at,
                   card_channel_id, card_message_ts,
                   created_at, updated_at
            FROM items
            WHERE id = ?
            """,
            (item_id,),
        ).fetchone()
        if row is None:
            return None
        return _row_to_item(row)

    def items_for_source_message(self, channel_id: str, source_message_ts: str) -> list[Item]:
        rows = self.conn.execute(
            """
            SELECT *
            FROM items
            WHERE source_channel_id = ?
              AND source_message_ts = ?
            ORDER BY created_at DESC
            """,
            (channel_id, source_message_ts),
        ).fetchall()
        return [_row_to_item(row) for row in rows]

    def dedupe_candidates(
        self,
        *,
        owner_user_id: str,
        subject_tags: list[str],
        since_created_at: str,
    ) -> list[Item]:
        candidates: dict[str, Item] = {}
        for subject in subject_tags:
            rows = self.conn.execute(
                """
                SELECT items.*
                FROM items
                INNER JOIN item_subjects ON item_subjects.item_id = items.id
                WHERE item_subjects.subject = ?
                  AND items.status != ?
                  AND items.owner_user_id = ?
                  AND items.created_at >= ?
                ORDER BY items.created_at DESC
                """,
                (subject, "Cancelled", owner_user_id, since_created_at),
            ).fetchall()
            for row in rows:
                item = _row_to_item(row)
                candidates[item.id] = item
        return list(candidates.values())

    def set_item_card_ref(self, item_id: str, channel_id: str, message_ts: str) -> None:
        with self._write_lock, self.conn:
            self.conn.execute(
                """
                UPDATE items
                SET card_channel_id = ?,
                    card_message_ts = ?
                WHERE id = ?
                """,
                (channel_id, message_ts, item_id),
            )

    def items_for_subject(self, subject: str) -> list[Item]:
        rows = self.conn.execute(
            """
            SELECT items.id, items.kind, items.category,
                   items.source_channel_id, items.source_message_ts, items.thread_ts,
                   items.source_permalink,
                   items.author_user_id, items.owner_user_id, items.assigned_to,
                   items.text_excerpt, items.claim,
                   items.subject_tags,
                   items.due_date, items.due_date_raw,
                   items.needs_team, items.needs_what, items.needed_by,
                   items.risk_level, items.risk_types,
                   items.confidence, items.status,
                   items.verification,
                   items.evidence,
                   items.linked_item_ids,
                   items.last_tier, items.last_pinged_at,
                   items.card_channel_id, items.card_message_ts,
                   items.created_at, items.updated_at
            FROM items
            INNER JOIN item_subjects ON item_subjects.item_id = items.id
            WHERE item_subjects.subject = ?
            """,
            (subject,),
        ).fetchall()
        return [_row_to_item(row) for row in rows]

    def contradiction_candidates(self, item: Item, since_created_at: str) -> list[Item]:
        candidates: dict[str, Item] = {}
        for subject in item.subject_tags:
            rows = self.conn.execute(
                """
                SELECT items.id, items.kind, items.category,
                       items.source_channel_id, items.source_message_ts, items.thread_ts,
                       items.source_permalink,
                       items.author_user_id, items.owner_user_id, items.assigned_to,
                       items.text_excerpt, items.claim,
                       items.subject_tags,
                       items.due_date, items.due_date_raw,
                       items.needs_team, items.needs_what, items.needed_by,
                       items.risk_level, items.risk_types,
                       items.confidence, items.status,
                       items.verification,
                       items.evidence,
                       items.linked_item_ids,
                       items.last_tier, items.last_pinged_at,
                       items.card_channel_id, items.card_message_ts,
                       items.created_at, items.updated_at
                FROM items
                INNER JOIN item_subjects ON item_subjects.item_id = items.id
                WHERE item_subjects.subject = ?
                  AND items.status != ?
                  AND items.id != ?
                  AND items.created_at >= ?
                ORDER BY items.created_at DESC
                """,
                (subject, "Cancelled", item.id, since_created_at),
            ).fetchall()
            for row in rows:
                candidate = _row_to_item(row)
                candidates[candidate.id] = candidate
        return list(candidates.values())

    def list_items(self) -> list[Item]:
        rows = self.conn.execute(
            """
            SELECT id, kind, category,
                   source_channel_id, source_message_ts, thread_ts, source_permalink,
                   author_user_id, owner_user_id, assigned_to,
                   text_excerpt, claim,
                   subject_tags,
                   due_date, due_date_raw,
                   needs_team, needs_what, needed_by,
                   risk_level, risk_types,
                   confidence, status,
                   verification,
                   evidence,
                   linked_item_ids,
                   last_tier, last_pinged_at,
                   card_channel_id, card_message_ts,
                   created_at, updated_at
            FROM items
            ORDER BY created_at DESC
            """
        ).fetchall()
        return [_row_to_item(row) for row in rows]

    def list_open_items(self) -> list[Item]:
        rows = self.conn.execute(
            """
            SELECT id, kind, category,
                   source_channel_id, source_message_ts, thread_ts, source_permalink,
                   author_user_id, owner_user_id, assigned_to,
                   text_excerpt, claim,
                   subject_tags,
                   due_date, due_date_raw,
                   needs_team, needs_what, needed_by,
                   risk_level, risk_types,
                   confidence, status,
                   verification,
                   evidence,
                   linked_item_ids,
                   last_tier, last_pinged_at,
                   card_channel_id, card_message_ts,
                   created_at, updated_at
            FROM items
            WHERE status != ?
              AND status != ?
            ORDER BY created_at DESC
            """,
            ("Completed", "Cancelled"),
        ).fetchall()
        return [_row_to_item(row) for row in rows]

    def reset_demo_data(self) -> None:
        with self._write_lock, self.conn:
            self.conn.execute("DELETE FROM item_subjects")
            self.conn.execute("DELETE FROM items")
            self.conn.execute("DELETE FROM contradictions")
            self.conn.execute("DELETE FROM mutes")
            self.conn.execute("DELETE FROM processed_events")
            self.conn.execute("DELETE FROM audit_log")

    def get_company_profile(self) -> CompanyProfile:
        row = self.conn.execute(
            """
            SELECT name, description, vocabulary, policies, updated_at, updated_by
            FROM company_profile
            WHERE id = ?
            """,
            ("default",),
        ).fetchone()
        if row is None:
            return CompanyProfile()
        data = dict(row)
        data["vocabulary"] = _loads(data["vocabulary"], {})
        data["policies"] = _loads(data["policies"], [])
        return CompanyProfile.model_validate(data)

    def set_company_profile(self, profile: CompanyProfile) -> None:
        data = profile.model_dump(mode="json")
        with self._write_lock, self.conn:
            self.conn.execute(
                """
                INSERT INTO company_profile (
                  id, name, description, vocabulary, policies, updated_at, updated_by
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                  name = excluded.name,
                  description = excluded.description,
                  vocabulary = excluded.vocabulary,
                  policies = excluded.policies,
                  updated_at = excluded.updated_at,
                  updated_by = excluded.updated_by
                """,
                (
                    "default",
                    data["name"],
                    data["description"],
                    _dumps(data["vocabulary"]),
                    _dumps(data["policies"]),
                    data["updated_at"],
                    data["updated_by"],
                ),
            )

    def replace_company_roadmap(self, entries: list[RoadmapEntry]) -> None:
        with self._write_lock, self.conn:
            self.conn.execute("DELETE FROM company_roadmap")
            self.conn.executemany(
                """
                INSERT INTO company_roadmap (topic, status, timeframe, ref, aliases, snippet)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                [
                    (
                        entry.topic,
                        entry.status,
                        entry.timeframe,
                        entry.ref,
                        _dumps(entry.aliases),
                        entry.snippet,
                    )
                    for entry in entries
                ],
            )

    def list_company_roadmap(self) -> list[RoadmapEntry]:
        rows = self.conn.execute(
            """
            SELECT topic, status, timeframe, ref, aliases, snippet
            FROM company_roadmap
            ORDER BY topic
            """
        ).fetchall()
        entries = []
        for row in rows:
            data = dict(row)
            data["aliases"] = _loads(data["aliases"], [])
            entries.append(RoadmapEntry.model_validate(data))
        return entries

    def _replace_item_subjects(self, item: Item) -> None:
        self.conn.execute(
            """
            DELETE FROM item_subjects
            WHERE item_id = ?
            """,
            (item.id,),
        )
        self.conn.executemany(
            """
            INSERT INTO item_subjects (item_id, subject)
            VALUES (?, ?)
            """,
            [(item.id, subject) for subject in item.subject_tags],
        )

    def upsert_team(self, team: Team) -> None:
        data = team.model_dump(mode="json")
        with self._write_lock, self.conn:
            self.conn.execute(
                """
                INSERT INTO teams (
                  id, name, channel_ids, lead_user_id,
                  manager_user_id, user_group_id, github_repo, jira_project_key, aliases
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                  name = excluded.name,
                  channel_ids = excluded.channel_ids,
                  lead_user_id = excluded.lead_user_id,
                  manager_user_id = excluded.manager_user_id,
                  user_group_id = excluded.user_group_id,
                  github_repo = excluded.github_repo,
                  jira_project_key = excluded.jira_project_key,
                  aliases = excluded.aliases
                """,
                (
                    data["id"],
                    data["name"],
                    _dumps(data["channel_ids"]),
                    data["lead_user_id"],
                    data["manager_user_id"],
                    data["user_group_id"],
                    data["github_repo"],
                    data["jira_project_key"],
                    _dumps(data["aliases"]),
                ),
            )

    def get_team(self, team_id: str) -> Team | None:
        row = self.conn.execute(
            """
            SELECT id, name, channel_ids, lead_user_id,
                   manager_user_id, user_group_id, github_repo, jira_project_key, aliases
            FROM teams
            WHERE id = ?
            """,
            (team_id,),
        ).fetchone()
        if row is None:
            return None
        data = dict(row)
        data["channel_ids"] = _loads(data["channel_ids"], [])
        data["aliases"] = _loads(data["aliases"], [])
        return Team.model_validate(data)

    def list_teams(self) -> list[Team]:
        rows = self.conn.execute(
            """
            SELECT id, name, channel_ids, lead_user_id,
                   manager_user_id, user_group_id, github_repo, jira_project_key, aliases
            FROM teams
            """
        ).fetchall()
        teams = []
        for row in rows:
            data = dict(row)
            data["channel_ids"] = _loads(data["channel_ids"], [])
            data["aliases"] = _loads(data["aliases"], [])
            teams.append(Team.model_validate(data))
        return teams

    def team_for_channel(self, channel_id: str) -> Team | None:
        rows = self.conn.execute(
            """
            SELECT id, name, channel_ids, lead_user_id,
                   manager_user_id, user_group_id, github_repo, jira_project_key, aliases
            FROM teams
            WHERE channel_ids LIKE ?
            """,
            (f'%"{channel_id}"%',),
        ).fetchall()
        matches = []
        for row in rows:
            data = dict(row)
            data["channel_ids"] = _loads(data["channel_ids"], [])
            data["aliases"] = _loads(data["aliases"], [])
            team = Team.model_validate(data)
            if channel_id in team.channel_ids:
                matches.append(team)
        if len(matches) != 1:
            return None
        return matches[0]

    def create_contradiction(self, contradiction: Contradiction) -> None:
        data = redact_obj(contradiction.model_dump(mode="json"))
        with self._write_lock, self.conn:
            self.conn.execute(
                """
                INSERT INTO contradictions (id, item_a_id, item_b_id, subject, summary, created_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    data["id"],
                    data["item_a_id"],
                    data["item_b_id"],
                    data["subject"],
                    data["summary"],
                    data["created_at"],
                ),
            )

    def get_contradiction(self, contradiction_id: str) -> Contradiction | None:
        row = self.conn.execute(
            """
            SELECT id, item_a_id, item_b_id, subject, summary, created_at
            FROM contradictions
            WHERE id = ?
            """,
            (contradiction_id,),
        ).fetchone()
        if row is None:
            return None
        return Contradiction.model_validate(dict(row))

    def contradiction_exists_between(self, item_a_id: str, item_b_id: str) -> bool:
        row = self.conn.execute(
            """
            SELECT id
            FROM contradictions
            WHERE (item_a_id = ? AND item_b_id = ?)
               OR (item_a_id = ? AND item_b_id = ?)
            """,
            (item_a_id, item_b_id, item_b_id, item_a_id),
        ).fetchone()
        return row is not None

    def list_contradictions(self) -> list[Contradiction]:
        rows = self.conn.execute(
            """
            SELECT id, item_a_id, item_b_id, subject, summary, created_at
            FROM contradictions
            ORDER BY created_at DESC
            """
        ).fetchall()
        return [Contradiction.model_validate(dict(row)) for row in rows]

    def mark_processed_event(self, key: str, seen_at: str) -> None:
        with self._write_lock, self.conn:
            self.conn.execute(
                """
                INSERT OR REPLACE INTO processed_events (key, seen_at)
                VALUES (?, ?)
                """,
                (key, seen_at),
            )

    def has_processed_event(self, key: str) -> bool:
        row = self.conn.execute(
            """
            SELECT key
            FROM processed_events
            WHERE key = ?
            """,
            (key,),
        ).fetchone()
        return row is not None

    def set_mute(self, target: str, until: str) -> None:
        with self._write_lock, self.conn:
            self.conn.execute(
                """
                INSERT OR REPLACE INTO mutes (target, until)
                VALUES (?, ?)
                """,
                (target, until),
            )

    def get_mute(self, target: str) -> str | None:
        row = self.conn.execute(
            """
            SELECT until
            FROM mutes
            WHERE target = ?
            """,
            (target,),
        ).fetchone()
        if row is None:
            return None
        return str(row["until"])

    def list_mutes(self) -> dict[str, str]:
        rows = self.conn.execute(
            """
            SELECT target, until
            FROM mutes
            """
        ).fetchall()
        return {str(row["target"]): str(row["until"]) for row in rows}

    def append_audit(
        self,
        *,
        action: str,
        actor_user_id: str | None = None,
        item_id: str | None = None,
        channel_id: str | None = None,
        detail: str = "",
        ts: str | None = None,
    ) -> str:
        audit_id = str(uuid4())
        created_at = ts or datetime.now(UTC).isoformat()
        with self._write_lock, self.conn:
            self.conn.execute(
                """
                INSERT INTO audit_log (id, ts, actor_user_id, action, item_id, channel_id, detail)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (audit_id, created_at, actor_user_id, action, item_id, channel_id, redact_text(detail)[:500]),
            )
        return audit_id

    def list_audit(self, item_id: str | None = None, limit: int = 20) -> list[dict[str, str | None]]:
        capped_limit = max(1, min(limit, 100))
        if item_id:
            rows = self.conn.execute(
                """
                SELECT id, ts, actor_user_id, action, item_id, channel_id, detail
                FROM audit_log
                WHERE item_id = ?
                ORDER BY ts DESC
                LIMIT ?
                """,
                (item_id, capped_limit),
            ).fetchall()
        else:
            rows = self.conn.execute(
                """
                SELECT id, ts, actor_user_id, action, item_id, channel_id, detail
                FROM audit_log
                ORDER BY ts DESC
                LIMIT ?
                """,
                (capped_limit,),
            ).fetchall()
        return [
            {
                "id": row["id"],
                "ts": row["ts"],
                "actor_user_id": row["actor_user_id"],
                "action": row["action"],
                "item_id": row["item_id"],
                "channel_id": row["channel_id"],
                "detail": row["detail"],
            }
            for row in rows
        ]

    def list_audit_since(self, since_ts: str, action: str | None = None) -> list[dict[str, str | None]]:
        if action:
            rows = self.conn.execute(
                """
                SELECT id, ts, actor_user_id, action, item_id, channel_id, detail
                FROM audit_log
                WHERE ts >= ?
                  AND action = ?
                ORDER BY ts DESC
                """,
                (since_ts, action),
            ).fetchall()
        else:
            rows = self.conn.execute(
                """
                SELECT id, ts, actor_user_id, action, item_id, channel_id, detail
                FROM audit_log
                WHERE ts >= ?
                ORDER BY ts DESC
                """,
                (since_ts,),
            ).fetchall()
        return [
            {
                "id": row["id"],
                "ts": row["ts"],
                "actor_user_id": row["actor_user_id"],
                "action": row["action"],
                "item_id": row["item_id"],
                "channel_id": row["channel_id"],
                "detail": row["detail"],
            }
            for row in rows
        ]

    def set_canvas_meta(self, key: str, value: str) -> None:
        with self._write_lock, self.conn:
            self.conn.execute(
                """
                INSERT OR REPLACE INTO canvas_meta (k, v)
                VALUES (?, ?)
                """,
                (key, value),
            )

    def get_canvas_meta(self, key: str) -> str | None:
        row = self.conn.execute(
            """
            SELECT v
            FROM canvas_meta
            WHERE k = ?
            """,
            (key,),
        ).fetchone()
        if row is None:
            return None
        return str(row["v"])

    def set_canvas_id(self, canvas_id: str) -> None:
        self.set_canvas_meta("ledger_canvas_id", canvas_id)

    def get_canvas_id(self) -> str | None:
        return self.get_canvas_meta("ledger_canvas_id")
