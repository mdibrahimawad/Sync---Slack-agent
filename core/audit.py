from __future__ import annotations

from core.redaction import redact_text
from store.db import SyncDB


def record_audit(
    db: SyncDB,
    *,
    action: str,
    actor_user_id: str | None = None,
    item_id: str | None = None,
    channel_id: str | None = None,
    detail: str = "",
) -> None:
    db.append_audit(
        action=action,
        actor_user_id=actor_user_id,
        item_id=item_id,
        channel_id=channel_id,
        detail=redact_text(detail)[:500],
    )
