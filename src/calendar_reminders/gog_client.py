"""Wrapper around the gogcli (`gog`) Calendar commands."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
import json
import logging
from pathlib import Path
import shutil
import subprocess
from typing import Any

LOGGER = logging.getLogger(__name__)

_FALLBACK_GOG_PATHS = (
    "/opt/homebrew/bin/gog",
    "/usr/local/bin/gog",
)


class GogCommandError(RuntimeError):
    """Raised when a gogcli subprocess command fails or returns invalid JSON."""

    def __init__(
        self,
        message: str,
        command: Sequence[str],
        returncode: int | None = None,
        stdout: str = "",
        stderr: str = "",
    ) -> None:
        super().__init__(message)
        self.command = list(command)
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = stderr


@dataclass(frozen=True)
class ReminderOverride:
    """A single Google Calendar event reminder override."""

    method: str
    minutes: int

    def format_for_gog(self) -> str:
        """Format as `gog calendar update --reminder` expects (e.g. popup:15m)."""
        return f"{self.method}:{self.minutes}m"


@dataclass(frozen=True)
class CalendarInfo:
    """Normalized metadata for a Google Calendar entry from `gog calendar calendars`."""

    calendar_id: str
    summary: str
    summary_override: str
    access_role: str
    is_primary: bool
    timezone: str

    @property
    def display_name(self) -> str:
        """Human-friendly display name for the calendar."""
        return self.summary_override or self.summary or self.calendar_id

    @property
    def is_writable(self) -> bool:
        """Return whether the account can modify events on this calendar."""
        return self.access_role in ("owner", "writer")


def resolve_gog_binary(configured_binary: str) -> str:
    """Resolve the gog executable path, checking standard macOS Homebrew fallbacks."""
    found = shutil.which(configured_binary)
    if found:
        return found
    if configured_binary == "gog":
        for fallback in _FALLBACK_GOG_PATHS:
            if Path(fallback).is_file():
                return fallback
    return configured_binary


class GogCalendarClient:
    """Executes read and update operations against Google Calendar via `gog`."""

    def __init__(
        self,
        account: str,
        gog_binary: str = "gog",
        gog_client: str | None = None,
        timeout_seconds: int = 120,
    ) -> None:
        self.account = account
        self.gog_binary = resolve_gog_binary(gog_binary)
        self.gog_client = gog_client
        self.timeout_seconds = timeout_seconds

    def _base_command(self, *subcommand: str) -> list[str]:
        command = [self.gog_binary, *subcommand, "-a", self.account, "--json", "--no-input"]
        if self.gog_client:
            command.extend(["--client", self.gog_client])
        return command

    def _run_json(self, command: Sequence[str]) -> dict[str, Any]:
        LOGGER.debug("Running command: %s", command)
        try:
            completed = subprocess.run(
                command,
                capture_output=True,
                text=True,
                timeout=self.timeout_seconds,
                check=False,
            )
        except FileNotFoundError as exc:
            raise GogCommandError(
                f"gog binary not found: {self.gog_binary}",
                command=command,
            ) from exc
        except subprocess.TimeoutExpired as exc:
            raise GogCommandError(
                f"gog command timed out after {self.timeout_seconds}s",
                command=command,
            ) from exc

        if completed.returncode != 0:
            error_detail = completed.stderr.strip() or completed.stdout.strip()
            raise GogCommandError(
                f"gog command failed (exit {completed.returncode}): {error_detail}",
                command=command,
                returncode=completed.returncode,
                stdout=completed.stdout,
                stderr=completed.stderr,
            )

        try:
            parsed = json.loads(completed.stdout)
        except json.JSONDecodeError as exc:
            raise GogCommandError(
                f"Failed to parse JSON output from gog: {exc}",
                command=command,
                returncode=completed.returncode,
                stdout=completed.stdout,
                stderr=completed.stderr,
            ) from exc

        if not isinstance(parsed, dict):
            raise GogCommandError(
                f"Expected JSON object from gog, got {type(parsed).__name__}",
                command=command,
                returncode=completed.returncode,
                stdout=completed.stdout,
                stderr=completed.stderr,
            )
        return parsed

    def list_calendars(self) -> list[CalendarInfo]:
        """List all calendars for the configured Google account."""
        command = self._base_command("calendar", "calendars")
        command.append("--all")
        payload = self._run_json(command)
        raw_calendars = payload.get("calendars") or []

        calendars: list[CalendarInfo] = []
        for entry in raw_calendars:
            calendars.append(
                CalendarInfo(
                    calendar_id=str(entry.get("id", "")),
                    summary=str(entry.get("summary", "")),
                    summary_override=str(entry.get("summaryOverride", "")),
                    access_role=str(entry.get("accessRole", "")),
                    is_primary=entry.get("primary") is True,
                    timezone=str(entry.get("timeZone", "")),
                )
            )
        return calendars

    def list_events(
        self,
        calendar_ids: Sequence[str],
        start_time: datetime,
        end_time: datetime,
    ) -> list[dict[str, Any]]:
        """List expanded event instances across the given calendars in [start_time, end_time)."""
        if not calendar_ids:
            return []

        command = self._base_command("calendar", "events")
        for calendar_id in calendar_ids:
            command.extend(["--cal", calendar_id])
        command.extend(
            [
                "--from",
                start_time.isoformat(),
                "--to",
                end_time.isoformat(),
                "--max",
                "250",
                "--all-pages",
            ]
        )
        payload = self._run_json(command)
        return list(payload.get("events") or [])

    def update_event(
        self,
        calendar_id: str,
        event_id: str,
        *,
        reminders: Sequence[ReminderOverride] | None = None,
        start_time: datetime | None = None,
        end_time: datetime | None = None,
        start_timezone: str | None = None,
        end_timezone: str | None = None,
    ) -> dict[str, Any]:
        """Update an event's reminders and/or start/end times via `gog calendar update`."""
        if reminders is None and start_time is None and end_time is None:
            raise ValueError("At least one update field must be provided")
        if start_timezone and start_time is None:
            raise ValueError("start_timezone requires start_time")
        if end_timezone and end_time is None:
            raise ValueError("end_timezone requires end_time")

        command = self._base_command("calendar", "update", calendar_id, event_id)
        if reminders is not None:
            if not reminders:
                command.append("--no-reminders")
            else:
                for reminder in reminders:
                    command.extend(["--reminder", reminder.format_for_gog()])
        if start_time is not None:
            command.extend(["--from", start_time.isoformat()])
            if start_timezone:
                command.extend(["--start-timezone", start_timezone])
        if end_time is not None:
            command.extend(["--to", end_time.isoformat()])
            if end_timezone:
                command.extend(["--end-timezone", end_timezone])
        command.extend(["--send-updates", "none"])
        return self._run_json(command)

    def update_event_reminders(
        self,
        calendar_id: str,
        event_id: str,
        reminders: Sequence[ReminderOverride],
    ) -> dict[str, Any]:
        """Replace an event's custom reminders via `gog calendar update`."""
        return self.update_event(calendar_id, event_id, reminders=reminders)
