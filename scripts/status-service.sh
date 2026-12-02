#!/usr/bin/env bash
set -uo pipefail

SCRIPT_DIRECTORY=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
source "$SCRIPT_DIRECTORY/common.sh"

clear_git_environment

user_id=$(id -u)
deployed_commit=$(cat "$DEPLOYED_COMMIT_MARKER" 2>/dev/null || echo "none")
origin_main_commit=$(cd "$REPOSITORY_DIRECTORY" && git rev-parse origin/main 2>/dev/null || echo "unknown")
local_main_commit=$(cd "$REPOSITORY_DIRECTORY" && git rev-parse main 2>/dev/null || echo "unknown")

echo "--- Deploy Status ---"
echo "Repository       : $REPOSITORY_DIRECTORY"
echo "Deploy Worktree  : $DEPLOY_DIRECTORY"
echo "Deployed Commit  : $deployed_commit"
echo "origin/main      : $origin_main_commit"
echo "local main       : $local_main_commit"
echo "Git core.hooksPath: $(cd "$REPOSITORY_DIRECTORY" && git config --get core.hooksPath 2>/dev/null || echo "(unset)")"

echo ""
echo "--- Calendar Reminder LaunchAgents ---"
found_any=0
while IFS= read -r plist_path; do
    [ -n "$plist_path" ] || continue
    found_any=1
    label=$(plist_value "Label" "$plist_path")
    program_binary=$(plist_value "ProgramArguments:0" "$plist_path")
    echo "Label : $label"
    echo "Binary: $program_binary"
    if is_service_loaded "$label"; then
        launchctl print "gui/$user_id/$label" 2>/dev/null | grep -E '^[[:space:]]*(state|pid|last exit code) =' || true
        echo "Status: Loaded"
    else
        echo "Status: Not loaded"
    fi
done < <(list_calendar_reminder_plists)

if [ "$found_any" -eq 0 ]; then
    echo "No calendar-reminders LaunchAgents found in $LAUNCH_AGENTS_DIRECTORY."
fi

echo ""
echo "--- Auto-Update Poller ---"
if is_service_loaded "$AUTOUPDATE_LABEL"; then
    launchctl print "gui/$user_id/$AUTOUPDATE_LABEL" 2>/dev/null | grep -E '^[[:space:]]*(state|pid|last exit code) =' || true
    echo "Auto-Update Poller: Active (Polls origin/main every 60s)"
else
    echo "Auto-Update Poller: Inactive (Not loaded in launchctl)"
fi

for log_file in "$LOG_DIRECTORY/autoupdate.log" "$LOG_DIRECTORY/autoupdate.err.log"; do
    if [ -s "$log_file" ]; then
        echo ""
        echo "--- $(basename "$log_file") (last 10 lines) ---"
        tail -n 10 "$log_file"
    fi
done
