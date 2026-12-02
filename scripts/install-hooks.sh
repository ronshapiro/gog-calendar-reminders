#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIRECTORY=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
source "$SCRIPT_DIRECTORY/common.sh"

clear_git_environment

if [ -d "$DEPLOY_DIRECTORY/scripts/hooks" ]; then
    hooks_directory="$DEPLOY_DIRECTORY/scripts/hooks"
    scripts_root="$DEPLOY_DIRECTORY/scripts"
else
    hooks_directory="$SCRIPT_DIRECTORY/hooks"
    scripts_root="$SCRIPT_DIRECTORY"
fi

echo "[Hooks] Configuring Git hooks for repository at $REPOSITORY_DIRECTORY..."
chmod +x "$scripts_root"/*.sh "$hooks_directory"/* 2>/dev/null || true
(cd "$REPOSITORY_DIRECTORY" && git config core.hooksPath "$hooks_directory")
echo "[Hooks] Git hooks configured (core.hooksPath = $hooks_directory)."
