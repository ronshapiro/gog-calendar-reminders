"""Tests for daily reminders and alarm notification logic."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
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


@dataclass(frozen=True)
class RecordedEventUpdate:
    """Captured arguments from FakeCalendarClient.update_event."""

    calendar_id: str
    event_id: str
    reminders: list[ReminderOverride] | None
    start_time: datetime | None
    end_time: datetime | None
    start_timezone: str | None
    end_timezone: str | None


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
        self.event_updates: list[RecordedEventUpdate] = []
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
        return self.update_event(calendar_id, event_id, reminders=reminders)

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
        if event_id in self.failing_event_ids:
            raise GogCommandError("simulated API error", command=["gog"])
        reminder_list = list(reminders) if reminders is not None else None
        if reminder_list is not None:
            self.updates.append((calendar_id, event_id, reminder_list))
        self.event_updates.append(
            RecordedEventUpdate(
                calendar_id=calendar_id,
                event_id=event_id,
                reminders=reminder_list,
                start_time=start_time,
                end_time=end_time,
                start_timezone=start_timezone,
                end_timezone=end_timezone,
            )
        )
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
        # Alarm event with default reminders and 1h duration -> sets popup:1m and caps end to +5m
        {
            "CalendarID": "user@example.com",
            "id": "event_alarm_new",
            "iCalUID": "alarm1@google.com",
            "summary": "Alarm: catch train",
            "start": {"dateTime": "2026-11-30T15:00:00-05:00", "timeZone": "America/New_York"},
            "end": {"dateTime": "2026-11-30T16:00:00-05:00", "timeZone": "America/New_York"},
            "reminders": {"useDefault": True},
        },
        # Alarm event already set to popup:1m and 5m duration -> idempotent, no API call
        {
            "CalendarID": "user@example.com",
            "id": "event_alarm_done",
            "iCalUID": "alarm2@google.com",
            "summary": "Alarm: take pills",
            "start": {"dateTime": "2026-11-30T16:00:00-05:00"},
            "end": {"dateTime": "2026-11-30T16:05:00-05:00"},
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
    assert client.event_updates[-1] == RecordedEventUpdate(
        calendar_id="user@example.com",
        event_id="event_alarm_new",
        reminders=[ReminderOverride("popup", 1)],
        start_time=datetime(2026, 11, 30, 15, 0, tzinfo=timezone),
        end_time=datetime(2026, 11, 30, 15, 5, tzinfo=timezone),
        start_timezone="America/New_York",
        end_timezone="America/New_York",
    )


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


def test_alarm_duration_capping_edge_cases() -> None:
    timezone = ZoneInfo("America/New_York")
    now = datetime(2026, 11, 1, 0, 0, tzinfo=timezone)

    events = [
        # Reminder already configured, but duration is 30m -> caps end time only
        {
            "CalendarID": "user@example.com",
            "id": "alarm_long_only",
            "iCalUID": "a1@google.com",
            "summary": "Alarm: shorten only",
            "start": {"dateTime": "2026-11-01T09:00:00-05:00"},
            "end": {"dateTime": "2026-11-01T09:30:00-05:00"},
            "reminders": {"overrides": [{"method": "popup", "minutes": 1}]},
        },
        # Shorter than 5m (3m) with default reminders -> updates reminders only
        {
            "CalendarID": "user@example.com",
            "id": "alarm_short",
            "iCalUID": "a2@google.com",
            "summary": "Alarm: already short",
            "start": {"dateTime": "2026-11-01T10:00:00-05:00"},
            "end": {"dateTime": "2026-11-01T10:03:00-05:00"},
            "reminders": {"useDefault": True},
        },
        # Crosses DST fall-back boundary -> capped end preserves America/New_York offset
        {
            "CalendarID": "user@example.com",
            "id": "alarm_dst",
            "iCalUID": "a3@google.com",
            "summary": "Alarm: fall back",
            "start": {"dateTime": "2026-11-01T01:58:00-04:00", "timeZone": "America/New_York"},
            "end": {"dateTime": "2026-11-01T02:30:00-05:00", "timeZone": "America/New_York"},
            "reminders": {"useDefault": True},
        },
        # All-day alarm event -> reminder updated, duration not capped
        {
            "CalendarID": "user@example.com",
            "id": "alarm_allday",
            "iCalUID": "a4@google.com",
            "summary": "Alarm: all day",
            "start": {"date": "2026-11-01"},
            "end": {"date": "2026-11-02"},
            "reminders": {"useDefault": True},
        },
    ]

    config = UserConfig(
        account="user@example.com",
        alarm_notifications=AlarmNotificationsConfig(
            enabled=True,
            minutes_before=1,
            max_duration_minutes=5,
            ignore_all_day=False,
            match_titles=TitleFilterConfig(prefixes=("alarm",)),
        ),
    )

    client = FakeCalendarClient(_sample_calendars(), events)
    summary = run_for_user(config, client=client, only_mode="alarms", current_time=now)

    assert summary.error_count == 0
    assert [action.status for action in summary.actions] == [
        "updated",
        "updated",
        "updated",
        "updated",
    ]
    assert client.event_updates == [
        RecordedEventUpdate(
            calendar_id="user@example.com",
            event_id="alarm_long_only",
            reminders=None,
            start_time=datetime(2026, 11, 1, 9, 0, tzinfo=timezone),
            end_time=datetime(2026, 11, 1, 9, 5, tzinfo=timezone),
            start_timezone=None,
            end_timezone=None,
        ),
        RecordedEventUpdate(
            calendar_id="user@example.com",
            event_id="alarm_short",
            reminders=[ReminderOverride("popup", 1)],
            start_time=None,
            end_time=None,
            start_timezone=None,
            end_timezone=None,
        ),
        RecordedEventUpdate(
            calendar_id="user@example.com",
            event_id="alarm_dst",
            reminders=[ReminderOverride("popup", 1)],
            start_time=datetime(2026, 11, 1, 1, 58, tzinfo=timezone),
            end_time=datetime(2026, 11, 1, 1, 3, fold=1, tzinfo=timezone),
            start_timezone="America/New_York",
            end_timezone="America/New_York",
        ),
        RecordedEventUpdate(
            calendar_id="user@example.com",
            event_id="alarm_allday",
            reminders=[ReminderOverride("popup", 1)],
            start_time=None,
            end_time=None,
            start_timezone=None,
            end_timezone=None,
        ),
    ]
    assert client.event_updates[2].start_time is not None
    assert client.event_updates[2].end_time is not None
    assert client.event_updates[2].start_time.isoformat() == "2026-11-01T01:58:00-04:00"
    assert client.event_updates[2].end_time.isoformat() == "2026-11-01T01:03:00-05:00"


def test_alarm_duration_cap_can_be_disabled_and_supports_dry_run() -> None:
    timezone = ZoneInfo("America/New_York")
    now = datetime(2026, 11, 30, 6, 0, tzinfo=timezone)

    events = [
        {
            "CalendarID": "user@example.com",
            "id": "alarm_long",
            "iCalUID": "a1@google.com",
            "summary": "Alarm: long",
            "start": {"dateTime": "2026-11-30T15:00:00-05:00"},
            "end": {"dateTime": "2026-11-30T16:00:00-05:00"},
            "reminders": {"overrides": [{"method": "popup", "minutes": 1}]},
        }
    ]

    disabled_config = UserConfig(
        account="user@example.com",
        alarm_notifications=AlarmNotificationsConfig(
            enabled=True,
            minutes_before=1,
            max_duration_minutes=None,
            match_titles=TitleFilterConfig(prefixes=("alarm",)),
        ),
    )
    client = FakeCalendarClient(_sample_calendars(), events)
    disabled_summary = run_for_user(disabled_config, client=client, only_mode="alarms", current_time=now)
    assert disabled_summary.actions[0].status == "already_configured"
    assert client.event_updates == []

    capped_config = UserConfig(
        account="user@example.com",
        alarm_notifications=AlarmNotificationsConfig(
            enabled=True,
            minutes_before=1,
            max_duration_minutes=5,
            match_titles=TitleFilterConfig(prefixes=("alarm",)),
        ),
    )
    dry_run_summary = run_for_user(
        capped_config,
        client=client,
        only_mode="alarms",
        current_time=now,
        dry_run=True,
    )
    assert dry_run_summary.actions[0].status == "dry_run"
    assert dry_run_summary.actions[0].end_time == datetime(2026, 11, 30, 15, 5, tzinfo=timezone)
    assert "cap end time to 15:05 (max 5m)" in dry_run_summary.actions[0].reason
    assert client.event_updates == []
