from __future__ import annotations

from slack_bolt import App

from config import Settings
from core.team_registry import TeamRegistry
from listeners import actions, commands, events, home, messages, shortcuts
from store.db import SyncDB


def register_listeners(
    app: App,
    db: SyncDB,
    registry: TeamRegistry,
    settings: Settings,
    *,
    scheduler=None,
    bot_user_id: str | None = None,
) -> None:
    messages.register(
        app,
        db=db,
        registry=registry,
        settings=settings,
        bot_user_id=bot_user_id,
    )
    commands.register(app, db=db, registry=registry, settings=settings, scheduler=scheduler)
    actions.register(app, db=db, settings=settings, registry=registry)
    home.register(app, db=db, registry=registry, settings=settings)
    shortcuts.register(app, db=db, registry=registry, settings=settings)
    events.register(app, db=db, registry=registry, settings=settings, bot_user_id=bot_user_id)
