# gog-calendar-reminders

Configure daily Google Calendar push reminders and alarm notifications via [`gogcli`](https://github.com/steipete/gogcli) (`gog`) using per-user YAML configuration files.

## What it does

- **`daily_reminders`**: For each non-ignored event later today, adds a popup reminder scheduled `lead_time_minutes` (default `5`) in the future from now so Google Calendar syncs and pushes it immediately to mobile devices.
- **`alarm_notifications`**: For each event matching the alarm title filters (e.g., starting with `"alarm"`), replaces existing reminders with a single popup reminder `minutes_before` (default `1`) before the event starts and caps timed alarm events at `max_duration_minutes` (default `5`) from their start.

Each user has their own YAML file specifying their `gogcli` account, ignored calendars, title filters (prefixes, substrings, exact matches, or regexes), and which of the two features are enabled.

## Usage

Requires Python 3.11+ and `gog` authenticated for the configured Google account(s).

```bash
# Dry-run for one user
uv run calendar-reminders configs/user.yaml --dry-run -v

# Run all enabled modes for one user
uv run calendar-reminders configs/user.yaml

# Run all YAML configs in a directory (multi-user)
uv run calendar-reminders configs/

# Run only daily reminders (e.g. morning cron job) or only alarm notifications (e.g. frequent cron job)
uv run calendar-reminders configs/ --only daily
uv run calendar-reminders configs/ --only alarms

# Preview a specific date in dry-run mode
uv run calendar-reminders configs/user.yaml --date 2026-12-01 --dry-run -v
```

Note: `--only daily` and `--only alarms` still respect each user's `enabled: true/false` flags in their YAML file.

## Adding a new user

1. Authenticate their account with Calendar-only OAuth scopes:
   ```bash
   gog login <email> --services calendar
   ```
2. Copy `example.yaml` to `configs/<user>.yaml` (the `configs/` directory is gitignored) and edit `account`, `ignore_calendars`, title filters, and `enabled` flags.
3. Verify with `uv run calendar-reminders configs/<user>.yaml --dry-run -v`.

## macOS LaunchAgents & Auto-Updates

To keep `launchd` jobs always running the latest code from `main` (without interfering with feature branches in your working checkout):

```bash
# Install the deploy worktree, Git hooks, and 60-second GitHub auto-update poller
./scripts/install-service.sh

# Check deployed commit, LaunchAgent states, and recent auto-update logs
./scripts/status-service.sh

# Manually sync the deploy binary and restart/reload LaunchAgents
./scripts/restart-service.sh

# Stop and remove the auto-update poller LaunchAgent
./scripts/uninstall-service.sh
```

How it works:

- **Dedicated deploy worktree (`~/.local/share/gog-calendar-reminders/deploy`)**: LaunchAgents run `~/.local/share/gog-calendar-reminders/deploy/.venv/bin/calendar-reminders`, while per-user configs stay in `configs/` inside your main checkout. Existing `calendar-reminders` LaunchAgents in `~/Library/LaunchAgents/` are automatically migrated to the deployed binary.
- **GitHub polling (`com.<user>.gog-calendar-reminders-autoupdate`)**: Polls `origin/main` every 60 seconds. When new commits are merged on GitHub, it resets the deploy worktree, runs `uv sync --frozen`, restarts interval/run-at-load agents (such as alarms) via `launchctl kickstart -k`, and reloads calendar-scheduled daily agents via `launchctl bootout`/`bootstrap` without triggering an off-schedule daily run.
- **Git hooks (`post-commit`, `post-merge`, `post-rewrite`)**: Configured via `core.hooksPath` to immediately rebuild the deployed binary and restart/reload LaunchAgents whenever `main` is updated locally, leaving feature branches untouched.
- **Plist templates**: Generic LaunchAgent templates for alarms, daily reminders, and auto-updates live in `launchd/`.

## Development

```bash
uv run pytest
```
