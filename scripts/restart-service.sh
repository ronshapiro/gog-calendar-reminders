#!/usr/bin/env bash
# Updates the deploy worktree, syncs its Python virtual environment, and restarts/reloads
# all installed gog-calendar-reminders LaunchAgents.
set -euo pipefail

SCRIPT_DIRECTORY=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
source "$SCRIPT_DIRECTORY/common.sh"

clear_git_environment

if ! acquire_deploy_lock 30; then
    deploy_log "Error: another deploy is still in progress; timed out waiting for lock." >&2
    exit 1
fi

target_ref="${1:-}"
if [ -z "$target_ref" ]; then
    (cd "$REPOSITORY_DIRECTORY" && git fetch origin main --quiet 2>/dev/null || true)
    origin_main_hash=$(cd "$REPOSITORY_DIRECTORY" && git rev-parse origin/main 2>/dev/null || true)
    local_main_hash=$(cd "$REPOSITORY_DIRECTORY" && git rev-parse main 2>/dev/null || true)

    if [ -n "$origin_main_hash" ] && [ -n "$local_main_hash" ]; then
        if (cd "$REPOSITORY_DIRECTORY" && git merge-base --is-ancestor "$local_main_hash" "$origin_main_hash" 2>/dev/null); then
            target_ref="$origin_main_hash"
        else
            target_ref="$local_main_hash"
        fi
    elif [ -n "$origin_main_hash" ]; then
        target_ref="$origin_main_hash"
    elif [ -n "$local_main_hash" ]; then
        target_ref="$local_main_hash"
    else
        target_ref=$(cd "$REPOSITORY_DIRECTORY" && git rev-parse HEAD)
    fi
fi

deploy_log "Deploying $target_ref into $DEPLOY_DIRECTORY..."
reset_deploy_worktree "$target_ref"

if [ -f "$DEPLOY_DIRECTORY/scripts/common.sh" ]; then
    source "$DEPLOY_DIRECTORY/scripts/common.sh"
fi

sync_deploy_virtualenv
restart_calendar_reminder_services
deploy_log "Restart complete."
