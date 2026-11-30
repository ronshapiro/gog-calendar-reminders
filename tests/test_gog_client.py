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
