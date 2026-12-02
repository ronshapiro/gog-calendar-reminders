"""YAML configuration loading and validation for per-user reminder setups."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
import re
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import yaml

MAX_GOOGLE_REMINDER_MINUTES = 40320

_ALLOWED_TOP_LEVEL_KEYS = frozenset(
    {
        "account",
        "timezone",
        "ignore_calendars",
        "only_writable_calendars",
        "gog_binary",
        "gog_client",
        "daily_reminders",
        "alarm_notifications",
    }
)

_ALLOWED_DAILY_KEYS = frozenset(
    {
        "enabled",
        "lead_time_minutes",
        "ignore_declined",
        "ignore_all_day",
        "ignore_title_prefixes",
        "ignore_title_substrings",
        "ignore_title_exact",
        "ignore_title_regexes",
    }
)

_ALLOWED_ALARM_KEYS = frozenset(
    {
        "enabled",
        "minutes_before",
        "max_duration_minutes",
        "ignore_declined",
        "ignore_all_day",
        "replace_existing_reminders",
        "match_title_prefixes",
        "match_title_substrings",
        "match_title_exact",
        "match_title_regexes",
    }
)


class ConfigError(ValueError):
    """Raised when a YAML configuration file is invalid."""


@dataclass(frozen=True)
class TitleFilterConfig:
    """Case-insensitive matching rules for event titles."""

    prefixes: tuple[str, ...] = ()
    substrings: tuple[str, ...] = ()
    exact: tuple[str, ...] = ()
    regexes: tuple[str, ...] = ()
    _compiled_regexes: tuple[re.Pattern[str], ...] = field(
        default=(),
        init=False,
        repr=False,
        compare=False,
    )

    def __post_init__(self) -> None:
        compiled: list[re.Pattern[str]] = []
        for pattern in self.regexes:
            try:
                compiled.append(re.compile(pattern, re.IGNORECASE))
            except re.error as exc:
                raise ConfigError(f"Invalid regex pattern {pattern!r}: {exc}") from exc
        object.__setattr__(self, "_compiled_regexes", tuple(compiled))

    def is_empty(self) -> bool:
        """Return whether no matching rules are configured."""
        return not (self.prefixes or self.substrings or self.exact or self.regexes)

    def matches(self, title: str) -> bool:
        """Return whether the title matches any configured rule (case-insensitive)."""
        normalized = title.lower()
        if any(normalized.startswith(prefix.lower()) for prefix in self.prefixes):
            return True
        if any(substring.lower() in normalized for substring in self.substrings):
            return True
        if any(normalized == exact_title.lower() for exact_title in self.exact):
            return True
        if any(pattern.search(title) for pattern in self._compiled_regexes):
            return True
        return False


@dataclass(frozen=True)
class DailyRemindersConfig:
    """Configuration for immediate push reminders for upcoming daily events."""

    enabled: bool = False
    lead_time_minutes: int = 5
    ignore_declined: bool = True
    ignore_all_day: bool = True
    ignore_titles: TitleFilterConfig = field(default_factory=TitleFilterConfig)


@dataclass(frozen=True)
class AlarmNotificationsConfig:
    """Configuration for alarm event popup reminders and duration capping."""

    enabled: bool = False
    minutes_before: int = 1
    max_duration_minutes: int | None = 5
    ignore_declined: bool = False
    ignore_all_day: bool = False
    replace_existing_reminders: bool = True
    match_titles: TitleFilterConfig = field(default_factory=TitleFilterConfig)


@dataclass(frozen=True)
class UserConfig:
    """Top-level configuration for a single Google account."""

    account: str
    timezone: str | None = None
    ignore_calendars: tuple[str, ...] = ()
    only_writable_calendars: bool = True
    gog_binary: str = "gog"
    gog_client: str | None = None
    daily_reminders: DailyRemindersConfig = field(default_factory=DailyRemindersConfig)
    alarm_notifications: AlarmNotificationsConfig = field(
        default_factory=AlarmNotificationsConfig
    )
    source_path: Path | None = None


def _reject_unknown_keys(
    mapping: dict[str, Any],
    allowed_keys: frozenset[str],
    section_name: str,
) -> None:
    unknown_keys = sorted(set(mapping.keys()) - allowed_keys)
    if unknown_keys:
        raise ConfigError(
            f"Unknown key(s) in {section_name}: {', '.join(unknown_keys)}"
        )


def _parse_string_tuple(value: Any, field_name: str) -> tuple[str, ...]:
    if value is None:
        return ()
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise ConfigError(f"{field_name} must be a list of strings")
    return tuple(item for item in value if item)


def _parse_bool(value: Any, field_name: str) -> bool:
    if not isinstance(value, bool):
        raise ConfigError(f"{field_name} must be a boolean")
    return value


def _parse_int(
    value: Any,
    field_name: str,
    minimum: int = 0,
    maximum: int | None = None,
) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ConfigError(f"{field_name} must be an integer")
    if value < minimum:
        raise ConfigError(f"{field_name} must be >= {minimum}")
    if maximum is not None and value > maximum:
        raise ConfigError(f"{field_name} must be <= {maximum}")
    return value


def _parse_daily_reminders(raw_section: Any) -> DailyRemindersConfig:
    if raw_section is None:
        return DailyRemindersConfig(enabled=False)
    if not isinstance(raw_section, dict):
        raise ConfigError("daily_reminders must be a mapping")
    _reject_unknown_keys(raw_section, _ALLOWED_DAILY_KEYS, "daily_reminders")

    enabled = _parse_bool(raw_section.get("enabled", True), "daily_reminders.enabled")
    lead_time_minutes = _parse_int(
        raw_section.get("lead_time_minutes", 5),
        "daily_reminders.lead_time_minutes",
        minimum=0,
        maximum=MAX_GOOGLE_REMINDER_MINUTES,
    )
    ignore_declined = _parse_bool(
        raw_section.get("ignore_declined", True),
        "daily_reminders.ignore_declined",
    )
    ignore_all_day = _parse_bool(
        raw_section.get("ignore_all_day", True),
        "daily_reminders.ignore_all_day",
    )
    ignore_titles = TitleFilterConfig(
        prefixes=_parse_string_tuple(
            raw_section.get("ignore_title_prefixes"),
            "daily_reminders.ignore_title_prefixes",
        ),
        substrings=_parse_string_tuple(
            raw_section.get("ignore_title_substrings"),
            "daily_reminders.ignore_title_substrings",
        ),
        exact=_parse_string_tuple(
            raw_section.get("ignore_title_exact"),
            "daily_reminders.ignore_title_exact",
        ),
        regexes=_parse_string_tuple(
            raw_section.get("ignore_title_regexes"),
            "daily_reminders.ignore_title_regexes",
        ),
    )

    return DailyRemindersConfig(
        enabled=enabled,
        lead_time_minutes=lead_time_minutes,
        ignore_declined=ignore_declined,
        ignore_all_day=ignore_all_day,
        ignore_titles=ignore_titles,
    )


def _parse_alarm_notifications(raw_section: Any) -> AlarmNotificationsConfig:
    if raw_section is None:
        return AlarmNotificationsConfig(enabled=False)
    if not isinstance(raw_section, dict):
        raise ConfigError("alarm_notifications must be a mapping")
    _reject_unknown_keys(raw_section, _ALLOWED_ALARM_KEYS, "alarm_notifications")

    enabled = _parse_bool(
        raw_section.get("enabled", True),
        "alarm_notifications.enabled",
    )
    minutes_before = _parse_int(
        raw_section.get("minutes_before", 1),
        "alarm_notifications.minutes_before",
        minimum=0,
        maximum=MAX_GOOGLE_REMINDER_MINUTES,
    )
    raw_max_duration = raw_section.get("max_duration_minutes", 5)
    max_duration_minutes = (
        None
        if raw_max_duration is None
        else _parse_int(
            raw_max_duration,
            "alarm_notifications.max_duration_minutes",
            minimum=0,
        )
    )
    ignore_declined = _parse_bool(
        raw_section.get("ignore_declined", False),
        "alarm_notifications.ignore_declined",
    )
    ignore_all_day = _parse_bool(
        raw_section.get("ignore_all_day", False),
        "alarm_notifications.ignore_all_day",
    )
    replace_existing_reminders = _parse_bool(
        raw_section.get("replace_existing_reminders", True),
        "alarm_notifications.replace_existing_reminders",
    )
    match_titles = TitleFilterConfig(
        prefixes=_parse_string_tuple(
            raw_section.get("match_title_prefixes"),
            "alarm_notifications.match_title_prefixes",
        ),
        substrings=_parse_string_tuple(
            raw_section.get("match_title_substrings"),
            "alarm_notifications.match_title_substrings",
        ),
        exact=_parse_string_tuple(
            raw_section.get("match_title_exact"),
            "alarm_notifications.match_title_exact",
        ),
        regexes=_parse_string_tuple(
            raw_section.get("match_title_regexes"),
            "alarm_notifications.match_title_regexes",
        ),
    )
    if enabled and match_titles.is_empty():
        raise ConfigError(
            "alarm_notifications is enabled but no match_title_* rules are configured"
        )

    return AlarmNotificationsConfig(
        enabled=enabled,
        minutes_before=minutes_before,
        max_duration_minutes=max_duration_minutes,
        ignore_declined=ignore_declined,
        ignore_all_day=ignore_all_day,
        replace_existing_reminders=replace_existing_reminders,
        match_titles=match_titles,
    )


def load_config(path: Path) -> UserConfig:
    """Load and validate a single user YAML configuration file."""
    if not path.is_file():
        raise ConfigError(f"Config file not found: {path}")

    try:
        raw_data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        raise ConfigError(f"Failed to parse YAML in {path}: {exc}") from exc

    if not isinstance(raw_data, dict):
        raise ConfigError(f"Config file {path} must contain a top-level YAML mapping")

    _reject_unknown_keys(raw_data, _ALLOWED_TOP_LEVEL_KEYS, f"root of {path}")

    account = raw_data.get("account")
    if not isinstance(account, str) or not account.strip():
        raise ConfigError(f"{path}: 'account' must be a non-empty string")

    timezone_name = raw_data.get("timezone")
    if timezone_name is not None:
        if not isinstance(timezone_name, str) or not timezone_name.strip():
            raise ConfigError(f"{path}: 'timezone' must be a non-empty string")
        timezone_name = timezone_name.strip()
        try:
            ZoneInfo(timezone_name)
        except ZoneInfoNotFoundError as exc:
            raise ConfigError(
                f"{path}: unknown timezone {timezone_name!r}"
            ) from exc

    gog_binary = raw_data.get("gog_binary", "gog")
    if not isinstance(gog_binary, str) or not gog_binary.strip():
        raise ConfigError(f"{path}: 'gog_binary' must be a non-empty string")

    gog_client = raw_data.get("gog_client")
    if gog_client is not None:
        if not isinstance(gog_client, str) or not gog_client.strip():
            raise ConfigError(f"{path}: 'gog_client' must be a non-empty string")
        gog_client = gog_client.strip()

    only_writable_calendars = _parse_bool(
        raw_data.get("only_writable_calendars", True),
        "only_writable_calendars",
    )

    return UserConfig(
        account=account.strip(),
        timezone=timezone_name,
        ignore_calendars=_parse_string_tuple(
            raw_data.get("ignore_calendars"),
            "ignore_calendars",
        ),
        only_writable_calendars=only_writable_calendars,
        gog_binary=gog_binary.strip(),
        gog_client=gog_client,
        daily_reminders=_parse_daily_reminders(raw_data.get("daily_reminders")),
        alarm_notifications=_parse_alarm_notifications(
            raw_data.get("alarm_notifications")
        ),
        source_path=path,
    )


def load_configs_from_paths(paths: Sequence[Path]) -> list[UserConfig]:
    """Load configs from individual YAML files and/or directories of YAML files."""
    resolved_files: list[Path] = []
    for path in paths:
        if path.is_dir():
            directory_files = sorted(
                candidate
                for candidate in path.iterdir()
                if candidate.is_file()
                and candidate.suffix.lower() in (".yaml", ".yml")
                and not candidate.name.startswith("_")
            )
            if not directory_files:
                raise ConfigError(f"No YAML config files found in directory: {path}")
            resolved_files.extend(directory_files)
        else:
            resolved_files.append(path)

    return [load_config(file_path) for file_path in resolved_files]
