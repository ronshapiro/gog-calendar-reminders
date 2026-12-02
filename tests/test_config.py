"""Tests for YAML configuration parsing and validation."""

from __future__ import annotations

from pathlib import Path

import pytest

from calendar_reminders.config import (
    ConfigError,
    TitleFilterConfig,
    load_config,
    load_configs_from_paths,
)


def test_title_filter_matches_case_insensitively() -> None:
    title_filter = TitleFilterConfig(
        prefixes=("alarm", "plan clothes"),
        substrings=("[mute]",),
        exact=("lunch",),
        regexes=(r"^stand-?up\b",),
    )

    assert title_filter.matches("Alarm: wake up")
    assert title_filter.matches("PLAN CLOTHES for tomorrow")
    assert title_filter.matches("Dentist [MUTE] appointment")
    assert title_filter.matches("LUNCH")
    assert title_filter.matches("Stand-Up meeting")
    assert title_filter.matches("Standup sync")
    assert not title_filter.matches("Lunch with Alex")
    assert not title_filter.matches("Regular meeting")


def test_load_config_enables_both_modes(tmp_path: Path) -> None:
    config_file = tmp_path / "user.yaml"
    config_file.write_text(
        """
account: alice@example.com
timezone: America/New_York
ignore_calendars:
  - "Holidays"
daily_reminders:
  enabled: true
  lead_time_minutes: 7
  ignore_title_prefixes:
    - "alarm"
  ignore_title_substrings:
    - "optional"
alarm_notifications:
  enabled: true
  minutes_before: 2
  match_title_prefixes:
    - "alarm"
""",
        encoding="utf-8",
    )

    loaded = load_config(config_file)
    assert loaded.account == "alice@example.com"
    assert loaded.timezone == "America/New_York"
    assert loaded.ignore_calendars == ("Holidays",)
    assert loaded.daily_reminders.enabled is True
    assert loaded.daily_reminders.lead_time_minutes == 7
    assert loaded.daily_reminders.ignore_titles.prefixes == ("alarm",)
    assert loaded.daily_reminders.ignore_titles.substrings == ("optional",)
    assert loaded.alarm_notifications.enabled is True
    assert loaded.alarm_notifications.minutes_before == 2
    assert loaded.alarm_notifications.max_duration_minutes == 5
    assert loaded.alarm_notifications.match_titles.prefixes == ("alarm",)


def test_load_config_alarm_max_duration_variants(tmp_path: Path) -> None:
    custom_file = tmp_path / "custom.yaml"
    custom_file.write_text(
        """
account: custom@example.com
alarm_notifications:
  enabled: true
  max_duration_minutes: 3
  match_title_prefixes:
    - "alarm"
""",
        encoding="utf-8",
    )
    assert load_config(custom_file).alarm_notifications.max_duration_minutes == 3

    disabled_cap_file = tmp_path / "disabled_cap.yaml"
    disabled_cap_file.write_text(
        """
account: nocap@example.com
alarm_notifications:
  enabled: true
  max_duration_minutes: null
  match_title_prefixes:
    - "alarm"
""",
        encoding="utf-8",
    )
    assert load_config(disabled_cap_file).alarm_notifications.max_duration_minutes is None


def test_load_config_enables_only_one_mode(tmp_path: Path) -> None:
    daily_only_file = tmp_path / "daily.yaml"
    daily_only_file.write_text(
        """
account: daily@example.com
daily_reminders:
  ignore_title_prefixes:
    - "skip"
""",
        encoding="utf-8",
    )
    daily_config = load_config(daily_only_file)
    assert daily_config.daily_reminders.enabled is True
    assert daily_config.alarm_notifications.enabled is False

    alarm_only_file = tmp_path / "alarm.yaml"
    alarm_only_file.write_text(
        """
account: alarm@example.com
daily_reminders:
  enabled: false
alarm_notifications:
  enabled: true
  match_title_substrings:
    - "[alarm]"
""",
        encoding="utf-8",
    )
    alarm_config = load_config(alarm_only_file)
    assert alarm_config.daily_reminders.enabled is False
    assert alarm_config.alarm_notifications.enabled is True
    assert alarm_config.alarm_notifications.match_titles.substrings == ("[alarm]",)


def test_load_config_validation_errors(tmp_path: Path) -> None:
    missing_account = tmp_path / "missing_account.yaml"
    missing_account.write_text("daily_reminders:\n  enabled: true\n", encoding="utf-8")
    with pytest.raises(ConfigError, match="account"):
        load_config(missing_account)

    unknown_key = tmp_path / "unknown_key.yaml"
    unknown_key.write_text(
        "account: a@example.com\nignore_calendar:\n  - foo\n",
        encoding="utf-8",
    )
    with pytest.raises(ConfigError, match="Unknown key"):
        load_config(unknown_key)

    bad_timezone = tmp_path / "bad_timezone.yaml"
    bad_timezone.write_text(
        "account: a@example.com\ntimezone: Mars/Olympus\n",
        encoding="utf-8",
    )
    with pytest.raises(ConfigError, match="unknown timezone"):
        load_config(bad_timezone)

    empty_alarm_rules = tmp_path / "empty_alarm.yaml"
    empty_alarm_rules.write_text(
        "account: a@example.com\nalarm_notifications:\n  enabled: true\n",
        encoding="utf-8",
    )
    with pytest.raises(ConfigError, match="no match_title"):
        load_config(empty_alarm_rules)

    bad_regex = tmp_path / "bad_regex.yaml"
    bad_regex.write_text(
        """
account: a@example.com
daily_reminders:
  enabled: true
  ignore_title_regexes:
    - "[unclosed"
""",
        encoding="utf-8",
    )
    with pytest.raises(ConfigError, match="Invalid regex"):
        load_config(bad_regex)

    negative_max_duration = tmp_path / "negative_max_duration.yaml"
    negative_max_duration.write_text(
        """
account: a@example.com
alarm_notifications:
  enabled: true
  max_duration_minutes: -1
  match_title_prefixes:
    - "alarm"
""",
        encoding="utf-8",
    )
    with pytest.raises(ConfigError, match="max_duration_minutes"):
        load_config(negative_max_duration)

    bool_max_duration = tmp_path / "bool_max_duration.yaml"
    bool_max_duration.write_text(
        """
account: a@example.com
alarm_notifications:
  enabled: true
  max_duration_minutes: true
  match_title_prefixes:
    - "alarm"
""",
        encoding="utf-8",
    )
    with pytest.raises(ConfigError, match="max_duration_minutes"):
        load_config(bool_max_duration)


def test_load_configs_from_directory_skips_underscore_files(tmp_path: Path) -> None:
    (tmp_path / "b.yaml").write_text("account: b@example.com\n", encoding="utf-8")
    (tmp_path / "a.yml").write_text("account: a@example.com\n", encoding="utf-8")
    (tmp_path / "_template.yaml").write_text("account: template@example.com\n", encoding="utf-8")
    (tmp_path / "notes.txt").write_text("ignored", encoding="utf-8")

    configs = load_configs_from_paths([tmp_path])
    assert [config.account for config in configs] == ["a@example.com", "b@example.com"]
