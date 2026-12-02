#!/usr/bin/env bash
set -uo pipefail

SCRIPT_DIRECTORY=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
source "$SCRIPT_DIRECTORY/common.sh"

user_id=$(id -u)

echo "Stopping and uninstalling $AUTOUPDATE_LABEL..."
launchctl bootout "gui/$user_id/$AUTOUPDATE_LABEL" 2>/dev/null || true

if [ -f "$AUTOUPDATE_PLIST_PATH" ]; then
    rm -f "$AUTOUPDATE_PLIST_PATH"
    echo "Removed $AUTOUPDATE_PLIST_PATH"
fi

echo "Auto-update service uninstalled. User configs, logs, and calendar-reminders LaunchAgents were kept."
