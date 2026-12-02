#!/usr/bin/env bash
# Shared settings and helpers for gog-calendar-reminders launchd auto-updates and deploys.
# Sourced by scripts/*.sh; not intended to be executed directly.

clear_git_environment() {
    unset GIT_DIR GIT_WORK_TREE GIT_INDEX_FILE GIT_COMMON_DIR GIT_PREFIX
}

resolve_repository_directory() {
    if [ -n "${GOG_CALENDAR_REMINDERS_REPO_DIR:-}" ]; then
        printf '%s\n' "$GOG_CALENDAR_REMINDERS_REPO_DIR"
        return 0
    fi

    local script_directory
    script_directory=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)

    local git_common_directory
    git_common_directory=$(
        cd "$script_directory" &&
        env -u GIT_DIR -u GIT_WORK_TREE -u GIT_INDEX_FILE -u GIT_COMMON_DIR -u GIT_PREFIX \
            git rev-parse --path-format=absolute --git-common-dir 2>/dev/null || true
    )

    if [ -n "$git_common_directory" ]; then
        dirname "$git_common_directory"
    else
        dirname "$script_directory"
    fi
}

REPOSITORY_DIRECTORY=$(resolve_repository_directory)
DEPLOY_DIRECTORY="${GOG_CALENDAR_REMINDERS_DEPLOY_DIR:-$HOME/.local/share/gog-calendar-reminders/deploy}"
DEPLOY_BRANCH="${GOG_CALENDAR_REMINDERS_DEPLOY_BRANCH:-LOCAL_DEPLOY_BRANCH}"
DEPLOY_BINARY="$DEPLOY_DIRECTORY/.venv/bin/calendar-reminders"
DEPLOYED_COMMIT_MARKER="$DEPLOY_DIRECTORY/.venv/.deployed-commit"
LAUNCH_AGENTS_DIRECTORY="${GOG_CALENDAR_REMINDERS_LAUNCH_AGENTS_DIR:-$HOME/Library/LaunchAgents}"
LOG_DIRECTORY="${GOG_CALENDAR_REMINDERS_LOG_DIR:-$HOME/Library/Logs/gog-calendar-reminders}"
LABEL_PREFIX="${GOG_CALENDAR_REMINDERS_LABEL_PREFIX:-com.$(id -un).gog-calendar-reminders}"
AUTOUPDATE_LABEL="${LABEL_PREFIX}-autoupdate"
AUTOUPDATE_PLIST_PATH="$LAUNCH_AGENTS_DIRECTORY/${AUTOUPDATE_LABEL}.plist"
LOCK_DIRECTORY="${GOG_CALENDAR_REMINDERS_LOCK_DIR:-/tmp/gog-calendar-reminders-deploy.lock}"
PLIST_BUDDY="/usr/libexec/PlistBuddy"
STANDARD_PATH="$HOME/.local/bin:/opt/homebrew/bin:/opt/homebrew/sbin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"
LOCK_ACQUIRED="${LOCK_ACQUIRED:-0}"

export PATH="$PATH:$STANDARD_PATH"

deploy_log() {
    echo "$(date '+%Y-%m-%d %H:%M:%S') [Deploy] $*"
}

autoupdate_log() {
    echo "$(date '+%Y-%m-%d %H:%M:%S') [Auto-Update] $*"
}

release_deploy_lock() {
    if [ "${LOCK_ACQUIRED:-0}" -eq 1 ]; then
        rm -rf "$LOCK_DIRECTORY"
        LOCK_ACQUIRED=0
    fi
}

acquire_deploy_lock() {
    local max_wait_seconds="${1:-0}"
    local waited_seconds=0
    local lock_process_id=""

    while true; do
        if mkdir "$LOCK_DIRECTORY" 2>/dev/null; then
            printf '%s\n' "$$" > "$LOCK_DIRECTORY/pid"
            LOCK_ACQUIRED=1
            trap release_deploy_lock EXIT
            return 0
        fi

        if [ -f "$LOCK_DIRECTORY/pid" ]; then
            lock_process_id=$(cat "$LOCK_DIRECTORY/pid" 2>/dev/null || true)
            if [ -n "$lock_process_id" ] && ! kill -0 "$lock_process_id" 2>/dev/null; then
                rm -rf "$LOCK_DIRECTORY"
                continue
            fi
        fi

        if [ "$waited_seconds" -ge "$max_wait_seconds" ]; then
            return 1
        fi

        sleep 1
        waited_seconds=$((waited_seconds + 1))
    done
}

ensure_deploy_worktree() {
    local target_ref="${1:-origin/main}"
    clear_git_environment

    mkdir -p "$(dirname "$DEPLOY_DIRECTORY")"

    if [ ! -d "$DEPLOY_DIRECTORY" ] || [ ! -e "$DEPLOY_DIRECTORY/.git" ]; then
        rm -rf "$DEPLOY_DIRECTORY"
        (cd "$REPOSITORY_DIRECTORY" && git worktree prune 2>/dev/null || true)
        (cd "$REPOSITORY_DIRECTORY" && git worktree add -B "$DEPLOY_BRANCH" "$DEPLOY_DIRECTORY" "$target_ref" --quiet) || return 1
    fi
}

reset_deploy_worktree() {
    local target_ref="${1:-origin/main}"
    ensure_deploy_worktree "$target_ref" || return 1
    (
        cd "$DEPLOY_DIRECTORY" &&
        git reset --hard "$target_ref" --quiet &&
        git clean -fd --quiet
    ) || return 1
}

sync_deploy_virtualenv() {
    clear_git_environment
    if [ ! -d "$DEPLOY_DIRECTORY" ] || [ ! -e "$DEPLOY_DIRECTORY/.git" ]; then
        deploy_log "Error: $DEPLOY_DIRECTORY does not exist." >&2
        return 1
    fi

    local commit_hash
    commit_hash=$(cd "$DEPLOY_DIRECTORY" && git rev-parse HEAD) || return 1

    deploy_log "Syncing Python virtual environment at $commit_hash..."
    (cd "$DEPLOY_DIRECTORY" && uv sync --frozen --quiet) || return 1

    printf '%s\n' "$commit_hash" > "$DEPLOYED_COMMIT_MARKER" || return 1
}

is_service_loaded() {
    local label="$1"
    local user_id
    user_id=$(id -u)
    launchctl print "gui/$user_id/$label" >/dev/null 2>&1
}

reload_launch_agent() {
    local label="$1"
    local plist_path="$2"
    local user_id
    user_id=$(id -u)

    launchctl bootout "gui/$user_id/$label" 2>/dev/null || true
    if ! launchctl bootstrap "gui/$user_id" "$plist_path" 2>/dev/null; then
        sleep 1
        launchctl bootstrap "gui/$user_id" "$plist_path" || return 1
    fi
}

plist_value() {
    local key_path="$1"
    local plist_path="$2"
    "$PLIST_BUDDY" -c "Print :$key_path" "$plist_path" 2>/dev/null || true
}

list_calendar_reminder_plists() {
    if [ ! -d "$LAUNCH_AGENTS_DIRECTORY" ]; then
        return 0
    fi

    local plist_path
    local label
    local program_binary
    local binary_name

    for plist_path in "$LAUNCH_AGENTS_DIRECTORY"/*.plist; do
        [ -f "$plist_path" ] || continue

        label=$(plist_value "Label" "$plist_path")
        [ -n "$label" ] || continue
        [ "$label" = "$AUTOUPDATE_LABEL" ] && continue

        program_binary=$(plist_value "ProgramArguments:0" "$plist_path")
        [ -n "$program_binary" ] || continue
        binary_name=$(basename "$program_binary")

        if [ "$program_binary" = "$DEPLOY_BINARY" ] || [ "$program_binary" = "$REPOSITORY_DIRECTORY/.venv/bin/calendar-reminders" ]; then
            printf '%s\n' "$plist_path"
        elif [ "$binary_name" = "calendar-reminders" ]; then
            case "$label" in
                "$LABEL_PREFIX"*)
                    printf '%s\n' "$plist_path"
                    ;;
            esac
        fi
    done
}

should_kickstart_plist() {
    local plist_path="$1"
    local keep_alive
    local run_at_load
    local start_interval

    keep_alive=$(plist_value "KeepAlive" "$plist_path")
    run_at_load=$(plist_value "RunAtLoad" "$plist_path")
    start_interval=$(plist_value "StartInterval" "$plist_path")

    if [ "$keep_alive" = "true" ] || [ "$run_at_load" = "true" ] || [ -n "$start_interval" ]; then
        return 0
    fi
    return 1
}

migrate_plist_binary_if_needed() {
    local plist_path="$1"
    local program_binary
    program_binary=$(plist_value "ProgramArguments:0" "$plist_path")

    if [ "$program_binary" != "$DEPLOY_BINARY" ]; then
        "$PLIST_BUDDY" -c "Set :ProgramArguments:0 $DEPLOY_BINARY" "$plist_path" || return 2
        deploy_log "Updated $(basename "$plist_path") to execute $DEPLOY_BINARY"
        return 0
    fi
    return 1
}

any_plist_needs_migration() {
    local plist_path
    local program_binary

    while IFS= read -r plist_path; do
        [ -n "$plist_path" ] || continue
        program_binary=$(plist_value "ProgramArguments:0" "$plist_path")
        if [ "$program_binary" != "$DEPLOY_BINARY" ]; then
            return 0
        fi
    done < <(list_calendar_reminder_plists)

    return 1
}

restart_calendar_reminder_services() {
    local user_id
    user_id=$(id -u)
    local found_any=0
    local had_error=0
    local plist_path
    local label
    local plist_changed
    local migration_status
    local run_at_load

    while IFS= read -r plist_path; do
        [ -n "$plist_path" ] || continue
        found_any=1
        label=$(plist_value "Label" "$plist_path")
        plist_changed=0

        migration_status=0
        migrate_plist_binary_if_needed "$plist_path" || migration_status=$?
        if [ "$migration_status" -eq 0 ]; then
            plist_changed=1
        elif [ "$migration_status" -eq 2 ]; then
            deploy_log "Error: failed to update binary path in $plist_path" >&2
            had_error=1
            continue
        fi

        if ! is_service_loaded "$label"; then
            deploy_log "$label is not loaded in launchctl; skipping restart."
            continue
        fi

        if [ "$plist_changed" -eq 1 ]; then
            deploy_log "Reloading $label with updated binary path..."
            if ! reload_launch_agent "$label" "$plist_path"; then
                deploy_log "Error: failed to reload $label" >&2
                had_error=1
                continue
            fi
            run_at_load=$(plist_value "RunAtLoad" "$plist_path")
            if [ "$run_at_load" != "true" ] && should_kickstart_plist "$plist_path"; then
                deploy_log "Starting $label via launchctl kickstart..."
                if ! launchctl kickstart -k "gui/$user_id/$label"; then
                    deploy_log "Error: failed to kickstart $label" >&2
                    had_error=1
                fi
            fi
        elif should_kickstart_plist "$plist_path"; then
            deploy_log "Restarting $label via launchctl kickstart..."
            if ! launchctl kickstart -k "gui/$user_id/$label"; then
                deploy_log "Error: failed to kickstart $label" >&2
                had_error=1
            fi
        else
            deploy_log "Reloading scheduled agent $label via launchctl..."
            if ! reload_launch_agent "$label" "$plist_path"; then
                deploy_log "Error: failed to reload $label" >&2
                had_error=1
            fi
        fi
    done < <(list_calendar_reminder_plists)

    if [ "$found_any" -eq 0 ]; then
        deploy_log "No calendar-reminders LaunchAgents found in $LAUNCH_AGENTS_DIRECTORY."
    fi

    return "$had_error"
}

deploy_if_stale() {
    clear_git_environment
    local commit_hash
    commit_hash=$(cd "$DEPLOY_DIRECTORY" && git rev-parse HEAD 2>/dev/null) || return 1

    local deployed_commit
    deployed_commit=$(cat "$DEPLOYED_COMMIT_MARKER" 2>/dev/null || true)

    local virtualenv_stale=0
    if [ ! -x "$DEPLOY_BINARY" ] || [ "$deployed_commit" != "$commit_hash" ]; then
        virtualenv_stale=1
    fi

    local migration_needed=0
    if any_plist_needs_migration; then
        migration_needed=1
    fi

    if [ "$virtualenv_stale" -eq 0 ] && [ "$migration_needed" -eq 0 ]; then
        return 0
    fi

    if [ "$virtualenv_stale" -eq 1 ]; then
        sync_deploy_virtualenv || return 1
    fi

    restart_calendar_reminder_services || return 1
    deploy_log "Deploy finished at $commit_hash."
}

render_plist_template() {
    local template_path="$1"
    local output_path="$2"
    local autoupdate_script="$DEPLOY_DIRECTORY/scripts/auto-update.sh"
    local temporary_path="${output_path}.tmp.$$"

    mkdir -p "$(dirname "$output_path")"
    sed \
        -e "s|__AUTOUPDATE_LABEL__|${AUTOUPDATE_LABEL}|g" \
        -e "s|__AUTOUPDATE_SCRIPT__|${autoupdate_script}|g" \
        -e "s|__REPOSITORY_DIRECTORY__|${REPOSITORY_DIRECTORY}|g" \
        -e "s|__DEPLOY_DIRECTORY__|${DEPLOY_DIRECTORY}|g" \
        -e "s|__LOG_DIRECTORY__|${LOG_DIRECTORY}|g" \
        -e "s|__HOME__|${HOME}|g" \
        -e "s|__LABEL_PREFIX__|${LABEL_PREFIX}|g" \
        -e "s|__PATH__|${STANDARD_PATH}|g" \
        "$template_path" > "$temporary_path" || {
            rm -f "$temporary_path"
            return 1
        }

    mv "$temporary_path" "$output_path"
    chmod 644 "$output_path"
}
