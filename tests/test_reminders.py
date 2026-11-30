"""Tests for daily reminders and alarm notification logic."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

from calendar_reminders.config import (
    AlarmNotificationsConfig,
    DailyRemindersConfig,
    TitleFilterConfig,
    UserConfig,
)
from calendar_reminders.gog_client import (
    CalendarInfo,
    GogCommandError,
    ReminderOverride,
)
from calendar_reminders.reminders import (
    deduplicate_events,
    run_for_user,
    select_calendars,
)


class FakeCalendarClient:
    """In-memory test double for GogCalendarClient."""

    def __init__(
        self,
        calendars: list[CalendarInfo],
        events: list[dict[str, Any]],
        failing_event_ids: set[str] | None = None,
    ) -> None:
        self.calendars = calendars
        self.events = events
        self.failing_event_ids = failing_event_ids or set()
        self.updates: list[tuple[str, str, list[ReminderOverride]]] = []
        self.queried_calendar_ids: list[str] = []

    def list_calendars(self) -> list[CalendarInfo]:
        return list(self.calendars)

    def list_events(
        self,
        calendar_ids: Sequence[str],
        start_time: datetime,
        end_time: datetime,
    ) -> list[dict[str, Any]]:
        self.queried_calendar_ids = list(calendar_ids)
        allowed = set(calendar_ids)
        return [
            event for event in self.events if event.get("CalendarID") in allowed
        ]

    def update_event_reminders(
        self,
        calendar_id: str,
        event_id: str,
        reminders: Sequence[ReminderOverride],
    ) -> dict[str, Any]:
        if event_id in self.failing_event_ids:
            raise GogCommandError("simulated API error", command=["gog"])
        self.updates.append((calendar_id, event_id, list(reminders)))
        return {"event": {"id": event_id}}


def _sample_calendars() -> list[CalendarInfo]:
    return [
        CalendarInfo(
            calendar_id="work@example.com",
            summary="Work",
            summary_override="Work calendar",
            access_role="freeBusyReader",
            is_primary=False,
            timezone="America/New_York",
        ),
        CalendarInfo(
            calendar_id="holidays@group.v.calendar.google.com",
            summary="Holidays",
            summary_override="",
            access_role="owner",
            is_primary=False,
            timezone="America/New_York",
        ),
        CalendarInfo(
            calendar_id="shared@group.calendar.google.com",
            summary="Family",
            summary_override="",
            access_role="owner",
            is_primary=False,
            timezone="America/New_York",
        ),
        CalendarInfo(
            calendar_id="user@example.com",
            summary="Personal",
            summary_override="",
            access_role="owner",
            is_primary=True,
            timezone="America/New_York",
        ),
    ]


def test_select_calendars_filters_and_prioritizes_primary() -> None:
    selected = select_calendars(
        _sample_calendars(),
        ignore_calendars=("Holidays",),
        only_writable_calendars=True,
    )
    assert [calendar.calendar_id for calendar in selected] == [
        "user@example.com",
        "shared@group.calendar.google.com",
    ]


def test_deduplicate_events_keeps_higher_priority_and_distinct_instances() -> None:
    calendars = select_calendars(
        _sample_calendars(),
        ignore_calendars=("Holidays",),
        only_writable_calendars=True,
    )
    events = [
        {
            "CalendarID": "shared@group.calendar.google.com",
            "id": "shared_event_1",
            "iCalUID": "shared-uid@google.com",
            "summary": "Dinner",
            "start": {"dateTime": "2026-11-30T19:00:00-05:00"},
            "status": "confirmed",
        },
        {
            "CalendarID": "user@example.com",
            "id": "primary_event_1",
            "iCalUID": "shared-uid@google.com",
            "summary": "Dinner",
            "start": {"dateTime": "2026-11-30T19:00:00-05:00"},
            "status": "confirmed",
        },
        {
            "CalendarID": "user@example.com",
            "id": "rec_1",
            "iCalUID": "recurring-uid@google.com",
            "summary": "Take meds",
            "originalStartTime": {"dateTime": "2026-11-30T08:00:00-05:00"},
            "start": {"dateTime": "2026-11-30T08:00:00-05:00"},
            "status": "confirmed",
        },
        {
            "CalendarID": "user@example.com",
            "id": "rec_2",
            "iCalUID": "recurring-uid@google.com",
            "summary": "Take meds",
            "originalStartTime": {"dateTime": "2026-11-30T20:00:00-05:00"},
            "start": {"dateTime": "2026-11-30T20:00:00-05:00"},
            "status": "confirmed",
        },
    ]

    deduplicated = deduplicate_events(events, calendars)
    assert [(calendar.calendar_id, event["id"]) for calendar, event in deduplicated] == [
        ("user@example.com", "primary_event_1"),
        ("user@example.com", "rec_1"),
        ("user@example.com", "rec_2"),
    ]


def test_run_for_user_daily_and_alarms() -> None:
    timezone = ZoneInfo("America/New_York")
    now = datetime(2026, 11, 30, 6, 0, tzinfo=timezone)

    events = [
        # Normal future event using default reminders -> adds popup:115m (8:00 - 6:00 - 5m)
        {
            "CalendarID": "user@example.com",
            "id": "event_doctor",
            "iCalUID": "doctor@google.com",
            "summary": "Doctor appointment",
            "start": {"dateTime": "2026-11-30T08:00:00-05:00"},
            "reminders": {"useDefault": True},
        },
        # Event with an existing custom reminder -> preserves it and appends popup:175m
        {
            "CalendarID": "shared@group.calendar.google.com",
            "id": "event_school",
            "iCalUID": "school@google.com",
            "summary": "School pickup",
            "start": {"dateTime": "2026-11-30T09:00:00-05:00"},
            "reminders": {"overrides": [{"method": "popup", "minutes": 15}]},
        },
        # Event starting in 4m30s -> raw reminder is -0.5m -> MUST be skipped (not truncated to 0)
        {
            "CalendarID": "user@example.com",
            "id": "event_too_soon",
            "iCalUID": "soon@google.com",
            "summary": "Too soon",
            "start": {"dateTime": "2026-11-30T06:04:30-05:00"},
            "reminders": {"useDefault": True},
        },
        # Declined event -> skipped by daily_reminders
        {
            "CalendarID": "user@example.com",
            "id": "event_declined",
            "iCalUID": "declined@google.com",
            "summary": "Optional sync",
            "start": {"dateTime": "2026-11-30T10:00:00-05:00"},
            "attendees": [{"email": "user@example.com", "self": True, "responseStatus": "declined"}],
            "reminders": {"useDefault": True},
        },
        # Ignored prefix -> skipped by daily_reminders
        {
            "CalendarID": "user@example.com",
            "id": "event_clothes",
            "iCalUID": "clothes@google.com",
            "summary": "Plan clothes",
            "start": {"dateTime": "2026-11-30T21:00:00-05:00"},
            "reminders": {"useDefault": True},
        },
        # Ignored substring -> skipped by daily_reminders
        {
            "CalendarID": "user@example.com",
            "id": "event_muted",
            "iCalUID": "muted@google.com",
            "summary": "Dentist [silent]",
            "start": {"dateTime": "2026-11-30T12:00:00-05:00"},
            "reminders": {"useDefault": True},
        },
        # All-day event -> skipped by daily_reminders
        {
            "CalendarID": "user@example.com",
            "id": "event_allday",
            "iCalUID": "allday@google.com",
            "summary": "Birthday",
            "start": {"date": "2026-11-30"},
            "reminders": {"useDefault": True},
        },
        # Alarm event with default reminders -> skipped by daily, updated by alarms to popup:1m
        {
            "CalendarID": "user@example.com",
            "id": "event_alarm_new",
            "iCalUID": "alarm1@google.com",
            "summary": "Alarm: catch train",
            "start": {"dateTime": "2026-11-30T15:00:00-05:00"},
            "reminders": {"useDefault": True},
        },
        # Alarm event already set to popup:1m -> idempotent, no API call
        {
            "CalendarID": "user@example.com",
            "id": "event_alarm_done",
            "iCalUID": "alarm2@google.com",
            "summary": "Alarm: take pills",
            "start": {"dateTime": "2026-11-30T16:00:00-05:00"},
            "reminders": {"overrides": [{"method": "popup", "minutes": 1}]},
        },
    ]

    config = UserConfig(
        account="user@example.com",
        ignore_calendars=("Holidays",),
        daily_reminders=DailyRemindersConfig(
            enabled=True,
            lead_time_minutes=5,
            ignore_declined=True,
            ignore_all_day=True,
            ignore_titles=TitleFilterConfig(
                prefixes=("alarm", "plan clothes"),
                substrings=("[silent]",),
            ),
        ),
        alarm_notifications=AlarmNotificationsConfig(
            enabled=True,
            minutes_before=1,
            replace_existing_reminders=True,
            match_titles=TitleFilterConfig(prefixes=("alarm",)),
        ),
    )

    client = FakeCalendarClient(_sample_calendars(), events)
    summary = run_for_user(config, client=client, current_time=now, dry_run=False)

    assert summary.error_count == 0
    assert client.updates == [
        ("user@example.com", "event_doctor", [ReminderOverride("popup", 115)]),
        (
            "shared@group.calendar.google.com",
            "event_school",
            [ReminderOverride("popup", 15), ReminderOverride("popup", 175)],
        ),
        ("user@example.com", "event_alarm_new", [ReminderOverride("popup", 1)]),
    ]


def test_run_for_user_dry_run_makes_no_updates() -> None:
    timezone = ZoneInfo("America/New_York")
    now = datetime(2026, 11, 30, 6, 0, tzinfo=timezone)

    events = [
        {
            "CalendarID": "user@example.com",
            "id": "event_1",
            "iCalUID": "e1@google.com",
            "summary": "Morning sync",
            "start": {"dateTime": "2026-11-30T08:00:00-05:00"},
            "reminders": {"useDefault": True},
        }
    ]
    config = UserConfig(
        account="user@example.com",
        daily_reminders=DailyRemindersConfig(enabled=True),
    )
    client = FakeCalendarClient(_sample_calendars(), events)
    summary = run_for_user(config, client=client, current_time=now, dry_run=True)

    assert client.updates == []
    assert summary.updated_count == 1
    assert summary.actions[0].status == "dry_run"


def test_run_for_user_only_mode_respects_yaml_enabled() -> None:
    timezone = ZoneInfo("America/New_York")
    now = datetime(2026, 11, 30, 6, 0, tzinfo=timezone)

    events = [
        {
            "CalendarID": "user@example.com",
            "id": "event_alarm",
            "iCalUID": "alarm@google.com",
            "summary": "Alarm: test",
            "start": {"dateTime": "2026-11-30T08:00:00-05:00"},
            "reminders": {"useDefault": True},
        }
    ]
    config = UserConfig(
        account="user@example.com",
        daily_reminders=DailyRemindersConfig(enabled=True),
        alarm_notifications=AlarmNotificationsConfig(
            enabled=False,
            match_titles=TitleFilterConfig(prefixes=("alarm",)),
        ),
    )
    client = FakeCalendarClient(_sample_calendars(), events)

    summary = run_for_user(config, client=client, only_mode="alarms", current_time=now)
    assert summary.actions == []
    assert client.updates == []


def test_run_for_user_continues_after_single_event_error() -> None:
    timezone = ZoneInfo("America/New_York")
    now = datetime(2026, 11, 30, 6, 0, tzinfo=timezone)

    events = [
        {
            "CalendarID": "user@example.com",
            "id": "event_fail",
            "iCalUID": "fail@google.com",
            "summary": "Failing event",
            "start": {"dateTime": "2026-11-30T08:00:00-05:00"},
            "reminders": {"useDefault": True},
        },
        {
            "CalendarID": "user@example.com",
            "id": "event_ok",
            "iCalUID": "ok@google.com",
            "summary": "Good event",
            "start": {"dateTime": "2026-11-30T09:00:00-05:00"},
            "reminders": {"useDefault": True},
        },
    ]
    config = UserConfig(
        account="user@example.com",
        daily_reminders=DailyRemindersConfig(enabled=True),
    )
    client = FakeCalendarClient(
        _sample_calendars(),
        events,
        failing_event_ids={"event_fail"},
    )
    summary = run_for_user(config, client=client, current_time=now)

    assert summary.error_count == 1
    assert client.updates == [
        ("user@example.com", "event_ok", [ReminderOverride("popup", 175)])
    ]
