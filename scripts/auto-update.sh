#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIRECTORY=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
source "$SCRIPT_DIRECTORY/common.sh"

clear_git_environment

if ! acquire_deploy_lock 0; then
    exit 0
fi

if [ ! -d "$REPOSITORY_DIRECTORY/.git" ] && [ ! -f "$REPOSITORY_DIRECTORY/.git" ]; then
    autoupdate_log "Error: $REPOSITORY_DIRECTORY is not a git repository." >&2
    exit 1
fi

# Fetch origin/main quietly from GitHub; exit cleanly if offline or unreachable.
if ! (cd "$REPOSITORY_DIRECTORY" && git fetch origin main --quiet 2>/dev/null); then
    exit 0
fi

remote_hash=$(cd "$REPOSITORY_DIRECTORY" && git rev-parse origin/main 2>/dev/null || true)
if [ -z "$remote_hash" ]; then
    exit 0
fi

ensure_deploy_worktree "origin/main"

local_hash=$(cd "$DEPLOY_DIRECTORY" && git rev-parse HEAD 2>/dev/null || true)

# If deploy worktree already contains origin/main (either equal or ahead from a local main commit),
# only run recovery/sync if the venv or plists are stale.
if [ "$local_hash" = "$remote_hash" ] || (cd "$DEPLOY_DIRECTORY" && git merge-base --is-ancestor "$remote_hash" "$local_hash" 2>/dev/null); then
    deploy_if_stale
    exit 0
fi

new_commits_count=$(cd "$DEPLOY_DIRECTORY" && git rev-list --count HEAD..origin/main 2>/dev/null || echo "0")
if [ "$new_commits_count" -gt 0 ]; then
    autoupdate_log "Found $new_commits_count new commit(s) on origin/main ($local_hash..$remote_hash)."
else
    autoupdate_log "Updating deploy worktree to origin/main ($local_hash -> $remote_hash)."
fi

reset_deploy_worktree "origin/main"

# Re-source common.sh from the updated deploy worktree so helper changes apply immediately.
if [ -f "$DEPLOY_DIRECTORY/scripts/common.sh" ]; then
    source "$DEPLOY_DIRECTORY/scripts/common.sh"
fi

if ! deploy_if_stale; then
    autoupdate_log "Deploy failed; will retry on the next poll." >&2
    exit 1
fi

autoupdate_log "Auto-update finished successfully."
