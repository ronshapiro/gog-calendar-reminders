#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIRECTORY=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
source "$SCRIPT_DIRECTORY/common.sh"

clear_git_environment

echo "========================================================"
echo "Installing gog-calendar-reminders Auto-Update & Hooks"
echo "========================================================"

mkdir -p "$LOG_DIRECTORY" "$LAUNCH_AGENTS_DIRECTORY"

if ! acquire_deploy_lock 30; then
    echo "Error: another deploy is in progress; timed out waiting for lock." >&2
    exit 1
fi

echo "[1/4] Preparing deploy worktree at $DEPLOY_DIRECTORY..."
(cd "$REPOSITORY_DIRECTORY" && git fetch origin main --quiet 2>/dev/null || true)

target_ref="${1:-}"
if [ -z "$target_ref" ]; then
    if (cd "$REPOSITORY_DIRECTORY" && git cat-file -e "origin/main:scripts/auto-update.sh" 2>/dev/null); then
        target_ref="origin/main"
    elif (cd "$REPOSITORY_DIRECTORY" && git cat-file -e "main:scripts/auto-update.sh" 2>/dev/null); then
        target_ref="main"
    else
        target_ref=$(cd "$SCRIPT_DIRECTORY/.." && git rev-parse HEAD)
        echo "Note: origin/main does not yet contain scripts/auto-update.sh; deploying current commit $target_ref."
    fi
fi

reset_deploy_worktree "$target_ref"
sync_deploy_virtualenv

echo "[2/4] Installing Git hooks..."
"$DEPLOY_DIRECTORY/scripts/install-hooks.sh"

echo "[3/4] Migrating and reloading calendar-reminders LaunchAgents..."
restart_calendar_reminder_services

echo "[4/4] Registering auto-update LaunchAgent ($AUTOUPDATE_LABEL)..."
template_path="$DEPLOY_DIRECTORY/launchd/com.user.gog-calendar-reminders-autoupdate.plist.template"
if [ ! -f "$template_path" ]; then
    template_path="$SCRIPT_DIRECTORY/../launchd/com.user.gog-calendar-reminders-autoupdate.plist.template"
fi

render_plist_template "$template_path" "$AUTOUPDATE_PLIST_PATH"
reload_launch_agent "$AUTOUPDATE_LABEL" "$AUTOUPDATE_PLIST_PATH"

release_deploy_lock

echo "========================================================"
echo "Auto-update service installed and running!"
echo "Deploy Worktree   : $DEPLOY_DIRECTORY"
echo "Auto-Update Label : $AUTOUPDATE_LABEL"
echo "Auto-Update Logs  : $LOG_DIRECTORY/autoupdate.log"
echo "========================================================"
"$DEPLOY_DIRECTORY/scripts/status-service.sh"
