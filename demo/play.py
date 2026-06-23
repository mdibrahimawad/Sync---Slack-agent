from __future__ import annotations

import argparse
import importlib
from typing import Sequence

from config import configure_logging, load_settings
from core.team_registry import TeamRegistry
from demo.player import DemoPlayer
from demo.script import SCRIPT
from demo.types import DemoScript, PlaybackOptions
from integrations.slack_client import create_slack_web_client
from store.db import SyncDB


def main(argv: Sequence[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    settings = load_settings()
    configure_logging(settings.log_level)
    script = _load_script(args.script)
    speed_multiplier = _speed_multiplier(args)
    options = PlaybackOptions(
        act=args.act,
        beat=args.beat,
        from_key=args.from_key,
        to_key=args.to_key,
        reset=args.reset,
        dry_run=args.dry_run,
        speed_multiplier=speed_multiplier,
        channel_map_override=args.channel_map,
    )

    db = SyncDB(settings.db_path)
    try:
        registry = TeamRegistry(db, ledger_channel=settings.ledger_channel)
        client = create_slack_web_client(settings.slack_bot_token)
        player = DemoPlayer(
            client=client,
            db=db,
            registry=registry,
            settings=settings,
            script=script,
            logger=_Logger(),
        )
        player.run(options)
    finally:
        db.close()
    return 0


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Play a paced Sync Slack demo script.")
    parser.add_argument("--act", help="Run a single act key.")
    parser.add_argument("--beat", help="Run a single beat key.")
    parser.add_argument("--from", dest="from_key", help="Start at this beat key.")
    parser.add_argument("--to", dest="to_key", help="Stop after this beat key.")
    parser.add_argument("--reset", action="store_true", help="Clear demo data before playback.")
    parser.add_argument("--dry-run", action="store_true", help="Print the plan without Slack or DB calls.")
    parser.add_argument("--fast", action="store_true", help="Run with short delays.")
    parser.add_argument("--slow", action="store_true", help="Run with longer delays.")
    parser.add_argument("--no-sleep", action="store_true", help="Run without delays.")
    parser.add_argument("--channel-map", help="JSON object or path mapping logical channel names to Slack IDs.")
    parser.add_argument("--script", default="demo.script:SCRIPT", help="Script object as module:attribute.")
    return parser


def _speed_multiplier(args) -> float:
    if args.no_sleep:
        return 0.0
    if args.fast:
        return 0.25
    if args.slow:
        return 2.0
    return 1.0


def _load_script(value: str) -> DemoScript:
    module_name, _, attr = value.partition(":")
    if not module_name:
        return SCRIPT
    module = importlib.import_module(module_name)
    script = getattr(module, attr or "SCRIPT")
    if not isinstance(script, DemoScript):
        raise TypeError("demo script must be a DemoScript")
    return script


class _Logger:
    def info(self, message: str, *args) -> None:
        print(message % args if args else message)

    def warning(self, message: str, *args) -> None:
        print("warning: " + (message % args if args else message))

    def error(self, message: str, *args) -> None:
        print("error: " + (message % args if args else message))

    def exception(self, message: str, *args) -> None:
        print("error: " + (message % args if args else message))


if __name__ == "__main__":
    raise SystemExit(main())
