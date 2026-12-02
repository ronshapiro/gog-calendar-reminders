"""Core daily reminder and alarm notification scheduling logic."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
import logging
from typing import Any, Literal, Protocol
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from calendar_reminders.config import (
    AlarmNotificationsConfig,
    DailyRemindersConfig,
    MAX_GOOGLE_REMINDER_MINUTES,
    UserConfig,
)
from calendar_reminders.gog_client import (
    CalendarInfo,
    GogCalendarClient,
    GogCommandError,
    ReminderOverride,
)

LOGGER = logging.getLogger(__name__)

MAX_GOOGLE_REMINDER_COUNT = 5

RunMode = Literal["daily", "alarms"]
ActionStatus = Literal["updated", "dry_run", "already_configured", "skipped", "error"]

_ACCESS_ROLE_PRIORITY = {
    "owner": 1,
    "writer": 2,
    "reader": 3,
    "freeBusyReader": 4,
}


class CalendarClientProtocol(Protocol):
    """Protocol for calendar client implementations (real gogcli or test fakes)."""

    def list_calendars(self) -> list[CalendarInfo]: ...

    def list_events(
        self,
        calendar_ids: Sequence[str],
        start_time: datetime,
        end_time: datetime,
    ) -> list[dict[str, Any]]: ...

    def update_event_reminders(
        self,
        calendar_id: str,
        event_id: str,
        reminders: Sequence[ReminderOverride],
    ) -> dict[str, Any]: ...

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
    ) -> dict[str, Any]: ...


@dataclass(frozen=True)
class ReminderAction:
    """Record of what happened for a single event under a reminder mode."""

    mode: RunMode
    calendar_name: str
    calendar_id: str
    event_id: str
    title: str
    status: ActionStatus
    reason: str = ""
    reminders: tuple[ReminderOverride, ...] = ()
    end_time: datetime | None = None


@dataclass
class RunSummary:
    """Aggregated outcome of running reminder configuration for one user."""

    account: str
    timezone_name: str
    target_date: date
    calendars_considered: list[str] = field(default_factory=list)
    events_fetched: int = 0
    actions: list[ReminderAction] = field(default_factory=list)

    @property
    def error_count(self) -> int:
        return sum(1 for action in self.actions if action.status == "error")

    @property
    def updated_count(self) -> int:
        return sum(1 for action in self.actions if action.status in ("updated", "dry_run"))


def _calendar_sort_key(calendar: CalendarInfo, index: int) -> tuple[int, int, int]:
    primary_rank = 0 if calendar.is_primary else 1
    role_rank = _ACCESS_ROLE_PRIORITY.get(calendar.access_role, 99)
    return (primary_rank, role_rank, index)


def select_calendars(
    calendars: Sequence[CalendarInfo],
    ignore_calendars: Sequence[str],
    only_writable_calendars: bool = True,
) -> list[CalendarInfo]:
    """Filter ignored/read-only calendars and sort primary/writable calendars first."""
    ignored_normalized = {name.strip().lower() for name in ignore_calendars if name.strip()}

    selected: list[tuple[int, CalendarInfo]] = []
    for index, calendar in enumerate(calendars):
        candidates = {
            calendar.calendar_id.strip().lower(),
            calendar.summary.strip().lower(),
            calendar.summary_override.strip().lower(),
        }
        if candidates & ignored_normalized:
            LOGGER.debug("Ignoring calendar %r (matched ignore_calendars)", calendar.display_name)
            continue
        if only_writable_calendars and not calendar.is_writable:
            LOGGER.debug(
                "Skipping non-writable calendar %r (accessRole=%s)",
                calendar.display_name,
                calendar.access_role,
            )
            continue
        selected.append((index, calendar))

    selected.sort(key=lambda pair: _calendar_sort_key(pair[1], pair[0]))
    return [calendar for _, calendar in selected]


def resolve_timezone(
    config: UserConfig,
    calendars: Sequence[CalendarInfo],
) -> tuple[ZoneInfo | Any, str]:
    """Determine the timezone from YAML config, primary calendar, or local system clock."""
    if config.timezone:
        return ZoneInfo(config.timezone), config.timezone

    for calendar in calendars:
        if calendar.is_primary and calendar.timezone:
            try:
                return ZoneInfo(calendar.timezone), calendar.timezone
            except ZoneInfoNotFoundError:
                LOGGER.warning(
                    "Primary calendar timezone %r is not a valid IANA zone; falling back to local",
                    calendar.timezone,
                )

    local_timezone = datetime.now().astimezone().tzinfo
    return local_timezone, str(local_timezone)


def _event_deduplication_key(event: dict[str, Any]) -> tuple[str, str]:
    event_uid = str(event.get("iCalUID") or "").strip()
    original_start = event.get("originalStartTime") or event.get("start") or {}
    start_marker = str(
        original_start.get("dateTime") or original_start.get("date") or ""
    ).strip()
    if event_uid:
        return (event_uid, start_marker)
    return (str(event.get("id") or ""), start_marker)


def deduplicate_events(
    events: Sequence[dict[str, Any]],
    ordered_calendars: Sequence[CalendarInfo],
) -> list[tuple[CalendarInfo, dict[str, Any]]]:
    """Deduplicate events across shared calendars, keeping the highest-priority calendar copy."""
    calendar_by_id = {calendar.calendar_id: calendar for calendar in ordered_calendars}
    priority_by_id = {
        calendar.calendar_id: index for index, calendar in enumerate(ordered_calendars)
    }

    indexed_events: list[tuple[int, int, CalendarInfo, dict[str, Any]]] = []
    for index, event in enumerate(events):
        if event.get("status") == "cancelled":
            continue
        calendar_id = str(event.get("CalendarID") or "")
        calendar = calendar_by_id.get(calendar_id)
        if calendar is None:
            continue
        indexed_events.append((priority_by_id[calendar_id], index, calendar, event))

    indexed_events.sort(key=lambda item: (item[0], item[1]))

    seen_keys: set[tuple[str, str]] = set()
    deduplicated: list[tuple[CalendarInfo, dict[str, Any]]] = []
    for _, _, calendar, event in indexed_events:
        deduplication_key = _event_deduplication_key(event)
        if deduplication_key in seen_keys:
            LOGGER.debug(
                "Skipping duplicate event %r on calendar %r",
                event.get("summary", ""),
                calendar.display_name,
            )
            continue
        seen_keys.add(deduplication_key)
        deduplicated.append((calendar, event))

    return deduplicated


def is_user_declined(event: dict[str, Any], account: str) -> bool:
    """Return whether the configured user declined the event invitation."""
    attendees = event.get("attendees") or []
    account_lower = account.lower()
    for attendee in attendees:
        if attendee.get("self"):
            return attendee.get("responseStatus") == "declined"
    for attendee in attendees:
        if str(attendee.get("email") or "").lower() == account_lower:
            return attendee.get("responseStatus") == "declined"
    return False


def _parse_event_boundary(
    boundary: dict[str, Any] | None,
    default_timezone: Any,
) -> tuple[datetime | None, bool, str | None]:
    """Parse a Google Calendar start/end dict into (timestamp, is_all_day, iana_timezone)."""
    boundary_object = boundary or {}
    raw_timezone = str(boundary_object.get("timeZone") or "").strip() or None
    raw_datetime = boundary_object.get("dateTime")
    if isinstance(raw_datetime, str) and raw_datetime:
        parsed_datetime = datetime.fromisoformat(raw_datetime)
        if parsed_datetime.tzinfo is None:
            parsed_datetime = parsed_datetime.replace(tzinfo=default_timezone)
        return parsed_datetime, False, raw_timezone

    raw_date = boundary_object.get("date")
    if isinstance(raw_date, str) and raw_date:
        parsed_date = date.fromisoformat(raw_date)
        return datetime.combine(parsed_date, time.min, tzinfo=default_timezone), True, None

    return None, False, None


def parse_event_start(
    event: dict[str, Any],
    default_timezone: Any,
) -> tuple[datetime | None, bool]:
    """Parse an event's start timestamp and indicate whether it is an all-day event."""
    parsed_start, is_all_day, _ = _parse_event_boundary(event.get("start"), default_timezone)
    return parsed_start, is_all_day


def extract_reminders(event: dict[str, Any]) -> tuple[bool, list[ReminderOverride]]:
    """Return (use_default, explicit_overrides) from a Google Calendar event JSON dict."""
    reminders_object = event.get("reminders") or {}
    use_default = reminders_object.get("useDefault") is True
    overrides: list[ReminderOverride] = []
    for raw_override in reminders_object.get("overrides") or []:
        method = str(raw_override.get("method") or "popup")
        minutes = int(raw_override.get("minutes", 0))
        overrides.append(ReminderOverride(method=method, minutes=minutes))
    return use_default, overrides


def _apply_daily_reminder(
    calendar: CalendarInfo,
    event: dict[str, Any],
    daily_config: DailyRemindersConfig,
    account: str,
    current_time: datetime,
    default_timezone: Any,
    client: CalendarClientProtocol,
    dry_run: bool,
) -> ReminderAction:
    event_id = str(event.get("id") or "")
    title = str(event.get("summary") or "")

    if daily_config.ignore_declined and is_user_declined(event, account):
        return ReminderAction(
            mode="daily",
            calendar_name=calendar.display_name,
            calendar_id=calendar.calendar_id,
            event_id=event_id,
            title=title,
            status="skipped",
            reason="declined",
        )

    start_time, is_all_day = parse_event_start(event, default_timezone)
    if start_time is None:
        return ReminderAction(
            mode="daily",
            calendar_name=calendar.display_name,
            calendar_id=calendar.calendar_id,
            event_id=event_id,
            title=title,
            status="skipped",
            reason="missing start time",
        )

    if daily_config.ignore_all_day and is_all_day:
        return ReminderAction(
            mode="daily",
            calendar_name=calendar.display_name,
            calendar_id=calendar.calendar_id,
            event_id=event_id,
            title=title,
            status="skipped",
            reason="all-day event",
        )

    if daily_config.ignore_titles.matches(title):
        return ReminderAction(
            mode="daily",
            calendar_name=calendar.display_name,
            calendar_id=calendar.calendar_id,
            event_id=event_id,
            title=title,
            status="skipped",
            reason="title matched ignore filter",
        )

    raw_reminder_minutes = (
        (start_time - current_time).total_seconds() / 60.0
        - daily_config.lead_time_minutes
    )
    if raw_reminder_minutes < 0:
        return ReminderAction(
            mode="daily",
            calendar_name=calendar.display_name,
            calendar_id=calendar.calendar_id,
            event_id=event_id,
            title=title,
            status="skipped",
            reason="reminder time is in the past",
        )

    reminder_minutes = int(raw_reminder_minutes)
    if reminder_minutes > MAX_GOOGLE_REMINDER_MINUTES:
        return ReminderAction(
            mode="daily",
            calendar_name=calendar.display_name,
            calendar_id=calendar.calendar_id,
            event_id=event_id,
            title=title,
            status="skipped",
            reason=f"reminder {reminder_minutes}m exceeds Google Calendar maximum",
        )

    target_reminder = ReminderOverride(method="popup", minutes=reminder_minutes)
    use_default, existing_overrides = extract_reminders(event)

    if not use_default and target_reminder in existing_overrides:
        return ReminderAction(
            mode="daily",
            calendar_name=calendar.display_name,
            calendar_id=calendar.calendar_id,
            event_id=event_id,
            title=title,
            status="already_configured",
            reason=f"already has {target_reminder.format_for_gog()}",
            reminders=tuple(existing_overrides),
        )

    updated_overrides = list(existing_overrides)
    if target_reminder not in updated_overrides:
        if len(updated_overrides) >= MAX_GOOGLE_REMINDER_COUNT:
            return ReminderAction(
                mode="daily",
                calendar_name=calendar.display_name,
                calendar_id=calendar.calendar_id,
                event_id=event_id,
                title=title,
                status="error",
                reason=f"event already has {len(updated_overrides)} reminders (Google maximum is {MAX_GOOGLE_REMINDER_COUNT})",
                reminders=tuple(updated_overrides),
            )
        updated_overrides.append(target_reminder)

    if dry_run:
        return ReminderAction(
            mode="daily",
            calendar_name=calendar.display_name,
            calendar_id=calendar.calendar_id,
            event_id=event_id,
            title=title,
            status="dry_run",
            reason=f"would add {target_reminder.format_for_gog()}",
            reminders=tuple(updated_overrides),
        )

    try:
        client.update_event_reminders(calendar.calendar_id, event_id, updated_overrides)
    except GogCommandError as exc:
        LOGGER.error("Error processing daily reminder for %r: %s", title, exc)
        return ReminderAction(
            mode="daily",
            calendar_name=calendar.display_name,
            calendar_id=calendar.calendar_id,
            event_id=event_id,
            title=title,
            status="error",
            reason=str(exc),
            reminders=tuple(updated_overrides),
        )

    return ReminderAction(
        mode="daily",
        calendar_name=calendar.display_name,
        calendar_id=calendar.calendar_id,
        event_id=event_id,
        title=title,
        status="updated",
        reason=f"added {target_reminder.format_for_gog()}",
        reminders=tuple(updated_overrides),
    )


@dataclass(frozen=True)
class _AlarmDurationCap:
    """Target start/end bounds when capping an alarm event's duration."""

    start_time: datetime
    end_time: datetime
    start_timezone: str | None
    end_timezone: str | None


def _resolve_iana_timezone(raw_timezone: str | None) -> str | None:
    if not raw_timezone:
        return None
    try:
        ZoneInfo(raw_timezone)
    except ZoneInfoNotFoundError:
        return None
    return raw_timezone


def _compute_capped_alarm_bounds(
    event: dict[str, Any],
    max_duration_minutes: int | None,
    default_timezone: Any,
) -> _AlarmDurationCap | None:
    """Return capped start/end bounds when a timed alarm event exceeds max_duration_minutes."""
    if max_duration_minutes is None:
        return None

    start_time, start_is_all_day, raw_start_timezone = _parse_event_boundary(
        event.get("start"),
        default_timezone,
    )
    end_time, end_is_all_day, raw_end_timezone = _parse_event_boundary(
        event.get("end"),
        default_timezone,
    )
    if start_time is None or end_time is None or start_is_all_day or end_is_all_day:
        return None

    max_duration = timedelta(minutes=max_duration_minutes)
    if end_time - start_time <= max_duration:
        return None

    start_timezone = _resolve_iana_timezone(raw_start_timezone)
    end_timezone = _resolve_iana_timezone(raw_end_timezone) or start_timezone
    normalized_start_time = (
        start_time.astimezone(ZoneInfo(start_timezone))
        if start_timezone is not None
        else start_time
    )
    capped_end_time = start_time + max_duration
    if end_timezone is not None:
        capped_end_time = capped_end_time.astimezone(ZoneInfo(end_timezone))
    elif end_time.tzinfo is not None:
        capped_end_time = capped_end_time.astimezone(end_time.tzinfo)

    return _AlarmDurationCap(
        start_time=normalized_start_time,
        end_time=capped_end_time,
        start_timezone=start_timezone,
        end_timezone=end_timezone,
    )


def _format_alarm_change_reason(
    desired_overrides: Sequence[ReminderOverride],
    reminders_need_update: bool,
    duration_cap: _AlarmDurationCap | None,
    max_duration_minutes: int | None,
    is_dry_run: bool,
) -> str:
    change_parts: list[str] = []
    if reminders_need_update:
        formatted_reminders = ", ".join(item.format_for_gog() for item in desired_overrides)
        change_parts.append(f"set reminders to {formatted_reminders}")
    if duration_cap is not None:
        formatted_end_time = (
            duration_cap.end_time.strftime("%H:%M:%S")
            if duration_cap.end_time.second
            else duration_cap.end_time.strftime("%H:%M")
        )
        verb = "cap" if is_dry_run else "capped"
        change_parts.append(
            f"{verb} end time to {formatted_end_time} (max {max_duration_minutes}m)"
        )
    joined = " and ".join(change_parts)
    return f"would {joined}" if is_dry_run else joined


def _apply_alarm_notification(
    calendar: CalendarInfo,
    event: dict[str, Any],
    alarm_config: AlarmNotificationsConfig,
    account: str,
    default_timezone: Any,
    client: CalendarClientProtocol,
    dry_run: bool,
) -> ReminderAction:
    event_id = str(event.get("id") or "")
    title = str(event.get("summary") or "")

    if not alarm_config.match_titles.matches(title):
        return ReminderAction(
            mode="alarms",
            calendar_name=calendar.display_name,
            calendar_id=calendar.calendar_id,
            event_id=event_id,
            title=title,
            status="skipped",
            reason="title did not match alarm filter",
        )

    if alarm_config.ignore_declined and is_user_declined(event, account):
        return ReminderAction(
            mode="alarms",
            calendar_name=calendar.display_name,
            calendar_id=calendar.calendar_id,
            event_id=event_id,
            title=title,
            status="skipped",
            reason="declined",
        )

    _, is_all_day = parse_event_start(event, default_timezone)
    if alarm_config.ignore_all_day and is_all_day:
        return ReminderAction(
            mode="alarms",
            calendar_name=calendar.display_name,
            calendar_id=calendar.calendar_id,
            event_id=event_id,
            title=title,
            status="skipped",
            reason="all-day event",
        )

    target_reminder = ReminderOverride(method="popup", minutes=alarm_config.minutes_before)
    use_default, existing_overrides = extract_reminders(event)

    if alarm_config.replace_existing_reminders:
        desired_overrides = [target_reminder]
    else:
        desired_overrides = list(existing_overrides)
        if target_reminder not in desired_overrides:
            if len(desired_overrides) >= MAX_GOOGLE_REMINDER_COUNT:
                return ReminderAction(
                    mode="alarms",
                    calendar_name=calendar.display_name,
                    calendar_id=calendar.calendar_id,
                    event_id=event_id,
                    title=title,
                    status="error",
                    reason=f"event already has {len(desired_overrides)} reminders (Google maximum is {MAX_GOOGLE_REMINDER_COUNT})",
                    reminders=tuple(desired_overrides),
                )
            desired_overrides.append(target_reminder)

    reminders_need_update = use_default or existing_overrides != desired_overrides
    duration_cap = _compute_capped_alarm_bounds(
        event=event,
        max_duration_minutes=alarm_config.max_duration_minutes,
        default_timezone=default_timezone,
    )

    if not reminders_need_update and duration_cap is None:
        return ReminderAction(
            mode="alarms",
            calendar_name=calendar.display_name,
            calendar_id=calendar.calendar_id,
            event_id=event_id,
            title=title,
            status="already_configured",
            reason=f"already set to {', '.join(item.format_for_gog() for item in desired_overrides)}",
            reminders=tuple(desired_overrides),
        )

    capped_end_time = duration_cap.end_time if duration_cap is not None else None
    if dry_run:
        return ReminderAction(
            mode="alarms",
            calendar_name=calendar.display_name,
            calendar_id=calendar.calendar_id,
            event_id=event_id,
            title=title,
            status="dry_run",
            reason=_format_alarm_change_reason(
                desired_overrides=desired_overrides,
                reminders_need_update=reminders_need_update,
                duration_cap=duration_cap,
                max_duration_minutes=alarm_config.max_duration_minutes,
                is_dry_run=True,
            ),
            reminders=tuple(desired_overrides),
            end_time=capped_end_time,
        )

    try:
        client.update_event(
            calendar.calendar_id,
            event_id,
            reminders=desired_overrides if reminders_need_update else None,
            start_time=duration_cap.start_time if duration_cap is not None else None,
            end_time=capped_end_time,
            start_timezone=duration_cap.start_timezone if duration_cap is not None else None,
            end_timezone=duration_cap.end_timezone if duration_cap is not None else None,
        )
    except GogCommandError as exc:
        LOGGER.error("Error processing alarm notification for %r: %s", title, exc)
        return ReminderAction(
            mode="alarms",
            calendar_name=calendar.display_name,
            calendar_id=calendar.calendar_id,
            event_id=event_id,
            title=title,
            status="error",
            reason=str(exc),
            reminders=tuple(desired_overrides),
            end_time=capped_end_time,
        )

    return ReminderAction(
        mode="alarms",
        calendar_name=calendar.display_name,
        calendar_id=calendar.calendar_id,
        event_id=event_id,
        title=title,
        status="updated",
        reason=_format_alarm_change_reason(
            desired_overrides=desired_overrides,
            reminders_need_update=reminders_need_update,
            duration_cap=duration_cap,
            max_duration_minutes=alarm_config.max_duration_minutes,
            is_dry_run=False,
        ),
        reminders=tuple(desired_overrides),
        end_time=capped_end_time,
    )


def run_for_user(
    config: UserConfig,
    client: CalendarClientProtocol | None = None,
    only_mode: RunMode | None = None,
    target_date: date | None = None,
    current_time: datetime | None = None,
    dry_run: bool = False,
) -> RunSummary:
    """Execute configured daily reminders and/or alarm notifications for a single user."""
    run_daily = config.daily_reminders.enabled and only_mode in (None, "daily")
    run_alarms = config.alarm_notifications.enabled and only_mode in (None, "alarms")

    if not run_daily and not run_alarms:
        fallback_date = target_date or date.today()
        return RunSummary(
            account=config.account,
            timezone_name=config.timezone or "local",
            target_date=fallback_date,
        )

    active_client = client or GogCalendarClient(
        account=config.account,
        gog_binary=config.gog_binary,
        gog_client=config.gog_client,
    )

    all_calendars = active_client.list_calendars()
    resolved_timezone, timezone_name = resolve_timezone(config, all_calendars)
    selected_calendars = select_calendars(
        all_calendars,
        ignore_calendars=config.ignore_calendars,
        only_writable_calendars=config.only_writable_calendars,
    )

    now = (
        current_time.astimezone(resolved_timezone)
        if current_time is not None
        else datetime.now(tz=resolved_timezone)
    )
    resolved_date = target_date or now.date()

    day_start = datetime.combine(resolved_date, time.min, tzinfo=resolved_timezone)
    day_end = day_start + timedelta(days=1)

    raw_events = active_client.list_events(
        calendar_ids=[calendar.calendar_id for calendar in selected_calendars],
        start_time=day_start,
        end_time=day_end,
    )
    deduplicated_events = deduplicate_events(raw_events, selected_calendars)

    summary = RunSummary(
        account=config.account,
        timezone_name=timezone_name,
        target_date=resolved_date,
        calendars_considered=[calendar.display_name for calendar in selected_calendars],
        events_fetched=len(deduplicated_events),
    )

    if run_daily:
        for calendar, event in deduplicated_events:
            action = _apply_daily_reminder(
                calendar=calendar,
                event=event,
                daily_config=config.daily_reminders,
                account=config.account,
                current_time=now,
                default_timezone=resolved_timezone,
                client=active_client,
                dry_run=dry_run,
            )
            summary.actions.append(action)

    if run_alarms:
        for calendar, event in deduplicated_events:
            action = _apply_alarm_notification(
                calendar=calendar,
                event=event,
                alarm_config=config.alarm_notifications,
                account=config.account,
                default_timezone=resolved_timezone,
                client=active_client,
                dry_run=dry_run,
            )
            summary.actions.append(action)

    return summary
