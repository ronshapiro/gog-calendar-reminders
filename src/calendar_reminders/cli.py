"""Command-line interface for running daily reminders and alarm notifications."""

from __future__ import annotations

import argparse
from collections.abc import Sequence
from datetime import date
import logging
from pathlib import Path
import sys

from calendar_reminders.config import ConfigError, load_configs_from_paths
from calendar_reminders.gog_client import GogCommandError
from calendar_reminders.reminders import RunSummary, run_for_user


def _parse_iso_date(raw_value: str) -> date:
    try:
        return date.fromisoformat(raw_value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(
            f"Invalid date {raw_value!r}; expected YYYY-MM-DD"
        ) from exc


def build_parser() -> argparse.ArgumentParser:
    """Create the CLI argument parser."""
    parser = argparse.ArgumentParser(
        prog="calendar-reminders",
        description=(
            "Configure daily Google Calendar push reminders and alarm notifications "
            "via gogcli using per-user YAML config files."
        ),
    )
    parser.add_argument(
        "configs",
        nargs="+",
        type=Path,
        help="One or more YAML config files or directories containing YAML config files.",
    )
    parser.add_argument(
        "--only",
        choices=("daily", "alarms"),
        default=None,
        help=(
            "Run only daily reminders or only alarm notifications "
            "(still respects each config file's enabled flags)."
        ),
    )
    parser.add_argument(
        "--date",
        type=_parse_iso_date,
        default=None,
        help="Target date in YYYY-MM-DD format (defaults to today in the account's timezone).",
    )
    parser.add_argument(
        "-n",
        "--dry-run",
        action="store_true",
        help="Show planned reminder updates without modifying Google Calendar.",
    )
    parser.add_argument(
        "-v",
        "--verbose",
        action="store_true",
        help="Show detailed logs including skipped events.",
    )
    return parser


def _print_summary(summary: RunSummary, verbose: bool) -> None:
    print(
        f"[{summary.account}] date={summary.target_date.isoformat()} "
        f"timezone={summary.timezone_name} "
        f"calendars={len(summary.calendars_considered)} "
        f"events={summary.events_fetched}"
    )

    if not summary.actions:
        print("  (no enabled actions for this run)")
        return

    for action in summary.actions:
        if action.status == "skipped" and not verbose:
            continue
        event_label = action.title or "(no title)"
        print(
            f"  [{action.mode}] {action.status}: {event_label!r} "
            f"(calendar={action.calendar_name!r}) - {action.reason}"
        )


def main(raw_arguments: Sequence[str] | None = None) -> int:
    """CLI entrypoint."""
    parser = build_parser()
    arguments = parser.parse_args(raw_arguments)

    logging.basicConfig(
        level=logging.DEBUG if arguments.verbose else logging.WARNING,
        format="%(levelname)s: %(message)s",
    )

    try:
        user_configs = load_configs_from_paths(arguments.configs)
    except ConfigError as exc:
        print(f"Configuration error: {exc}", file=sys.stderr)
        return 1

    had_error = False
    for user_config in user_configs:
        try:
            summary = run_for_user(
                config=user_config,
                only_mode=arguments.only,
                target_date=arguments.date,
                dry_run=arguments.dry_run,
            )
        except GogCommandError as exc:
            had_error = True
            print(f"[{user_config.account}] gogcli error: {exc}", file=sys.stderr)
            continue

        _print_summary(summary, verbose=arguments.verbose)
        if summary.error_count > 0:
            had_error = True

    return 1 if had_error else 0


if __name__ == "__main__":
    raise SystemExit(main())
