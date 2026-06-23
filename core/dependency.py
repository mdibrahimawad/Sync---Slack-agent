from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime

from core.team_registry import TeamRegistry
from models.item import Category, Item, ItemKind, Status
from models.team import Team
from store.db import SyncDB


@dataclass(frozen=True)
class DependencyResult:
    requester_item: Item
    handoff_item: Item | None
    team: Team | None
    unresolved: bool = False


def process_dependency(item: Item, *, db: SyncDB, registry: TeamRegistry) -> DependencyResult | None:
    if item.kind != ItemKind.DEPENDENCY:
        return None

    team = registry.match_team(item.needs_team)
    if team is None:
        return DependencyResult(
            requester_item=item,
            handoff_item=None,
            team=None,
            unresolved=True,
        )

    handoff = _build_handoff_item(item, team)
    db.create_item(handoff)

    linked = list(item.linked_item_ids)
    if handoff.id not in linked:
        linked.append(handoff.id)
    requester = item.model_copy(
        update={
            "needs_team": team.name,
            "status": Status.WAITING_ON_EXTERNAL_TEAM,
            "linked_item_ids": linked,
            "updated_at": datetime.now(UTC).isoformat(),
        }
    )
    db.update_item(requester)
    return DependencyResult(
        requester_item=requester,
        handoff_item=handoff,
        team=team,
        unresolved=False,
    )


def _build_handoff_item(item: Item, team: Team) -> Item:
    return Item(
        kind=ItemKind.DEPENDENCY,
        category=Category.DEPENDENCY,
        source_channel_id=item.source_channel_id,
        source_message_ts=item.source_message_ts,
        thread_ts=item.thread_ts,
        source_permalink=item.source_permalink,
        author_user_id=item.author_user_id,
        owner_user_id=team.lead_user_id,
        text_excerpt=item.text_excerpt,
        claim=item.claim,
        subject_tags=item.subject_tags,
        due_date=None,
        due_date_raw=item.due_date_raw,
        needs_team=team.name,
        needs_what=item.needs_what,
        needed_by=item.needed_by,
        risk_level=item.risk_level,
        risk_types=item.risk_types,
        confidence=item.confidence,
        status=Status.WAITING_ON_EXTERNAL_TEAM,
        evidence=item.evidence,
        linked_item_ids=[item.id],
        created_at=datetime.now(UTC).isoformat(),
        updated_at=datetime.now(UTC).isoformat(),
    )
