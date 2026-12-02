"""Tests for the gogcli subprocess wrapper."""

from __future__ import annotations

from datetime import datetime
import json
import subprocess
from typing import Any
from zoneinfo import ZoneInfo

import pytest

from calendar_reminders.gog_client import (
    GogCalendarClient,
    GogCommandError,
    ReminderOverride,
)


def test_list_calendars_builds_expected_command(monkeypatch: pytest.MonkeyPatch) -> None:
    captured_commands: list[list[str]] = []

    def fake_run(command: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        captured_commands.append(list(command))
        payload = {
            "calendars": [
                {
                    "id": "user@example.com",
                    "summary": "Personal",
                    "accessRole": "owner",
                    "primary": True,
                    "timeZone": "America/New_York",
                },
                {
                    "id": "work@example.com",
                    "summary": "Work",
                    "summaryOverride": "Work calendar",
                    "accessRole": "freeBusyReader",
                    "timeZone": "America/New_York",
                },
            ]
        }
        return subprocess.CompletedProcess(command, 0, stdout=json.dumps(payload), stderr="")

    monkeypatch.setattr(subprocess, "run", fake_run)

    client = GogCalendarClient(
        account="user@example.com",
        gog_binary="/usr/bin/gog",
        gog_client="personal",
    )
    calendars = client.list_calendars()

    assert captured_commands == [
        [
            "/usr/bin/gog",
            "calendar",
            "calendars",
            "-a",
            "user@example.com",
            "--json",
            "--no-input",
            "--client",
            "personal",
            "--all",
        ]
    ]
    assert len(calendars) == 2
    assert calendars[0].is_primary is True
    assert calendars[0].is_writable is True
    assert calendars[1].display_name == "Work calendar"
    assert calendars[1].is_writable is False


def test_list_events_and_update_reminders(monkeypatch: pytest.MonkeyPatch) -> None:
    captured_commands: list[list[str]] = []

    def fake_run(command: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        captured_commands.append(list(command))
        return subprocess.CompletedProcess(command, 0, stdout='{"events": []}', stderr="")

    monkeypatch.setattr(subprocess, "run", fake_run)

    client = GogCalendarClient(account="user@example.com", gog_binary="/usr/bin/gog")
    timezone = ZoneInfo("America/New_York")
    start_time = datetime(2026, 11, 30, 0, 0, tzinfo=timezone)
    end_time = datetime(2026, 12, 1, 0, 0, tzinfo=timezone)

    events = client.list_events(["cal1", "cal2"], start_time, end_time)
    assert events == []

    client.update_event_reminders(
        "cal1",
        "event123_20261130T080000Z",
        [ReminderOverride("popup", 10), ReminderOverride("popup", 120)],
    )

    assert captured_commands[0] == [
        "/usr/bin/gog",
        "calendar",
        "events",
        "-a",
        "user@example.com",
        "--json",
        "--no-input",
        "--cal",
        "cal1",
        "--cal",
        "cal2",
        "--from",
        "2026-11-30T00:00:00-05:00",
        "--to",
        "2026-12-01T00:00:00-05:00",
        "--max",
        "250",
        "--all-pages",
    ]
    assert captured_commands[1] == [
        "/usr/bin/gog",
        "calendar",
        "update",
        "cal1",
        "event123_20261130T080000Z",
        "-a",
        "user@example.com",
        "--json",
        "--no-input",
        "--reminder",
        "popup:10m",
        "--reminder",
        "popup:120m",
        "--send-updates",
        "none",
    ]


def test_gog_command_failure_raises_error(monkeypatch: pytest.MonkeyPatch) -> None:
    def fake_run(command: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(command, 6, stdout="", stderr="permission denied")

    monkeypatch.setattr(subprocess, "run", fake_run)

    client = GogCalendarClient(account="user@example.com", gog_binary="/usr/bin/gog")
    with pytest.raises(GogCommandError, match="permission denied"):
        client.list_calendars()


def test_update_event_with_times_and_reminders(monkeypatch: pytest.MonkeyPatch) -> None:
    captured_commands: list[list[str]] = []

    def fake_run(command: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        captured_commands.append(list(command))
        return subprocess.CompletedProcess(command, 0, stdout='{"event": {"id": "evt1"}}', stderr="")

    monkeypatch.setattr(subprocess, "run", fake_run)

    client = GogCalendarClient(account="user@example.com", gog_binary="/usr/bin/gog")
    timezone = ZoneInfo("America/New_York")
    start_time = datetime(2026, 11, 30, 15, 0, tzinfo=timezone)
    end_time = datetime(2026, 11, 30, 15, 5, tzinfo=timezone)

    client.update_event(
        "cal1",
        "evt1",
        reminders=[ReminderOverride("popup", 1)],
        start_time=start_time,
        end_time=end_time,
        start_timezone="America/New_York",
        end_timezone="America/New_York",
    )
    client.update_event(
        "cal1",
        "evt2",
        start_time=start_time,
        end_time=end_time,
    )

    assert captured_commands[0] == [
        "/usr/bin/gog",
        "calendar",
        "update",
        "cal1",
        "evt1",
        "-a",
        "user@example.com",
        "--json",
        "--no-input",
        "--reminder",
        "popup:1m",
        "--from",
        "2026-11-30T15:00:00-05:00",
        "--start-timezone",
        "America/New_York",
        "--to",
        "2026-11-30T15:05:00-05:00",
        "--end-timezone",
        "America/New_York",
        "--send-updates",
        "none",
    ]
    assert captured_commands[1] == [
        "/usr/bin/gog",
        "calendar",
        "update",
        "cal1",
        "evt2",
        "-a",
        "user@example.com",
        "--json",
        "--no-input",
        "--from",
        "2026-11-30T15:00:00-05:00",
        "--to",
        "2026-11-30T15:05:00-05:00",
        "--send-updates",
        "none",
    ]


def test_update_event_validates_arguments() -> None:
    client = GogCalendarClient(account="user@example.com", gog_binary="/usr/bin/gog")
    with pytest.raises(ValueError, match="At least one update field"):
        client.update_event("cal1", "evt1")
    with pytest.raises(ValueError, match="start_timezone requires start_time"):
        client.update_event("cal1", "evt1", reminders=[], start_timezone="UTC")
    with pytest.raises(ValueError, match="end_timezone requires end_time"):
        client.update_event("cal1", "evt1", reminders=[], end_timezone="UTC")
