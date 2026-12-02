"""End-to-end tests for launchd auto-update polling, deploy worktree, and Git hooks."""

from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path
import plistlib
import shutil
import stat
import subprocess

import pytest

REPOSITORY_ROOT = Path(__file__).resolve().parent.parent
PLIST_BUDDY_PATH = Path("/usr/libexec/PlistBuddy")

pytestmark = pytest.mark.skipif(
    not PLIST_BUDDY_PATH.exists(),
    reason="macOS PlistBuddy is required for launchd plist scripts",
)


@dataclass
class AutoUpdateEnvironment:
    """Isolated test environment with a bare origin repo, local checkout, and stub CLIs."""

    origin_directory: Path
    repository_directory: Path
    deploy_directory: Path
    launch_agents_directory: Path
    log_directory: Path
    lock_directory: Path
    launchctl_log: Path
    uv_log: Path
    loaded_labels_file: Path
    base_environment: dict[str, str]
    label_prefix: str = "com.testuser.gog-calendar-reminders"

    def run_command(
        self,
        arguments: list[str],
        working_directory: Path | None = None,
        check: bool = True,
    ) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            arguments,
            cwd=working_directory or self.repository_directory,
            env=self.base_environment,
            capture_output=True,
            text=True,
            check=check,
        )

    def git(
        self,
        arguments: list[str],
        working_directory: Path | None = None,
    ) -> str:
        result = self.run_command(
            ["git", *arguments],
            working_directory=working_directory or self.repository_directory,
        )
        return result.stdout.strip()

    def clear_logs(self) -> None:
        self.launchctl_log.write_text("", encoding="utf-8")
        self.uv_log.write_text("", encoding="utf-8")

    def launchctl_calls(self) -> list[str]:
        if not self.launchctl_log.exists():
            return []
        return [
            line
            for line in self.launchctl_log.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]

    def uv_calls(self) -> list[str]:
        if not self.uv_log.exists():
            return []
        return [
            line
            for line in self.uv_log.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]

    def deployed_commit(self) -> str:
        marker_path = self.deploy_directory / ".venv" / ".deployed-commit"
        return marker_path.read_text(encoding="utf-8").strip()


def _write_executable(path: Path, content: str) -> None:
    path.write_text(content, encoding="utf-8")
    current_mode = path.stat().st_mode
    path.chmod(current_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


def _write_plist(path: Path, payload: dict[str, object]) -> None:
    with path.open("wb") as file_handle:
        plistlib.dump(payload, file_handle)


def _read_plist(path: Path) -> dict[str, object]:
    with path.open("rb") as file_handle:
        return plistlib.load(file_handle)


def _create_environment(temporary_path: Path) -> AutoUpdateEnvironment:
    origin_directory = temporary_path / "origin.git"
    repository_directory = temporary_path / "repo"
    deploy_directory = temporary_path / "deploy"
    launch_agents_directory = temporary_path / "LaunchAgents"
    log_directory = temporary_path / "logs"
    lock_directory = temporary_path / "deploy.lock"
    fake_bin_directory = temporary_path / "fake-bin"
    launchctl_log = temporary_path / "launchctl.log"
    uv_log = temporary_path / "uv.log"
    loaded_labels_file = temporary_path / "loaded_labels.txt"

    launch_agents_directory.mkdir(parents=True)
    log_directory.mkdir(parents=True)
    fake_bin_directory.mkdir(parents=True)
    launchctl_log.write_text("", encoding="utf-8")
    uv_log.write_text("", encoding="utf-8")
    loaded_labels_file.write_text("", encoding="utf-8")

    # Stub `uv` that logs invocations and creates an executable calendar-reminders script.
    _write_executable(
        fake_bin_directory / "uv",
        f"""#!/usr/bin/env bash
set -euo pipefail
printf '%s %s\\n' "$PWD" "$*" >> "{uv_log}"
mkdir -p "$PWD/.venv/bin"
cat <<'EOF' > "$PWD/.venv/bin/calendar-reminders"
#!/usr/bin/env bash
exit 0
EOF
chmod +x "$PWD/.venv/bin/calendar-reminders"
""",
    )

    # Stub `launchctl` that tracks loaded labels and records all subcommands.
    _write_executable(
        fake_bin_directory / "launchctl",
        f"""#!/usr/bin/env bash
set -euo pipefail
subcommand="${{1:-}}"
printf '%s\\n' "$*" >> "{launchctl_log}"
loaded_file="{loaded_labels_file}"

case "$subcommand" in
    print)
        target="${{2:-}}"
        label="${{target##*/}}"
        if grep -Fxq "$label" "$loaded_file" 2>/dev/null; then
            echo "    state = waiting"
            echo "    last exit code = 0"
            exit 0
        fi
        exit 113
        ;;
    bootout)
        target="${{2:-}}"
        label="${{target##*/}}"
        if [ -f "$loaded_file" ]; then
            grep -Fxv "$label" "$loaded_file" > "$loaded_file.tmp" || true
            mv "$loaded_file.tmp" "$loaded_file"
        fi
        exit 0
        ;;
    bootstrap)
        plist_path="${{3:-}}"
        label=$(/usr/libexec/PlistBuddy -c "Print :Label" "$plist_path")
        if ! grep -Fxq "$label" "$loaded_file" 2>/dev/null; then
            printf '%s\\n' "$label" >> "$loaded_file"
        fi
        exit 0
        ;;
    kickstart)
        exit 0
        ;;
    *)
        exit 0
        ;;
esac
""",
    )

    base_environment = os.environ.copy()
    for git_variable in (
        "GIT_DIR",
        "GIT_WORK_TREE",
        "GIT_INDEX_FILE",
        "GIT_COMMON_DIR",
        "GIT_PREFIX",
    ):
        base_environment.pop(git_variable, None)

    label_prefix = "com.testuser.gog-calendar-reminders"
    base_environment.update(
        {
            "PATH": f"{fake_bin_directory}:{base_environment.get('PATH', '')}",
            "GOG_CALENDAR_REMINDERS_REPO_DIR": str(repository_directory),
            "GOG_CALENDAR_REMINDERS_DEPLOY_DIR": str(deploy_directory),
            "GOG_CALENDAR_REMINDERS_LAUNCH_AGENTS_DIR": str(launch_agents_directory),
            "GOG_CALENDAR_REMINDERS_LOG_DIR": str(log_directory),
            "GOG_CALENDAR_REMINDERS_LOCK_DIR": str(lock_directory),
            "GOG_CALENDAR_REMINDERS_LABEL_PREFIX": label_prefix,
        }
    )

    # Create bare remote and local checkout with real scripts/ and launchd/.
    subprocess.run(
        ["git", "init", "--bare", "--initial-branch=main", str(origin_directory)],
        env=base_environment,
        check=True,
        capture_output=True,
    )
    subprocess.run(
        ["git", "init", "--initial-branch=main", str(repository_directory)],
        env=base_environment,
        check=True,
        capture_output=True,
    )
    subprocess.run(
        ["git", "config", "user.name", "Test User"],
        cwd=repository_directory,
        env=base_environment,
        check=True,
    )
    subprocess.run(
        ["git", "config", "user.email", "test@example.com"],
        cwd=repository_directory,
        env=base_environment,
        check=True,
    )
    subprocess.run(
        ["git", "remote", "add", "origin", str(origin_directory)],
        cwd=repository_directory,
        env=base_environment,
        check=True,
    )

    shutil.copytree(REPOSITORY_ROOT / "scripts", repository_directory / "scripts")
    shutil.copytree(REPOSITORY_ROOT / "launchd", repository_directory / "launchd")
    (repository_directory / ".gitignore").write_text(".venv/\nconfigs/\n", encoding="utf-8")
    (repository_directory / "README.md").write_text("initial version\n", encoding="utf-8")

    subprocess.run(
        ["git", "add", "."],
        cwd=repository_directory,
        env=base_environment,
        check=True,
    )
    subprocess.run(
        ["git", "commit", "-m", "Initial commit"],
        cwd=repository_directory,
        env=base_environment,
        check=True,
        capture_output=True,
    )
    subprocess.run(
        ["git", "push", "-u", "origin", "main"],
        cwd=repository_directory,
        env=base_environment,
        check=True,
        capture_output=True,
    )

    # Create existing alarms and daily LaunchAgents pointing to the main repo venv.
    alarms_label = f"{label_prefix}-alarms"
    daily_label = f"{label_prefix}-daily"
    _write_plist(
        launch_agents_directory / f"{alarms_label}.plist",
        {
            "Label": alarms_label,
            "ProgramArguments": [
                str(repository_directory / ".venv" / "bin" / "calendar-reminders"),
                str(repository_directory / "configs"),
                "--only",
                "alarms",
            ],
            "StartInterval": 900,
            "RunAtLoad": True,
        },
    )
    _write_plist(
        launch_agents_directory / f"{daily_label}.plist",
        {
            "Label": daily_label,
            "ProgramArguments": [
                str(repository_directory / ".venv" / "bin" / "calendar-reminders"),
                str(repository_directory / "configs" / "user.yaml"),
                "--only",
                "daily",
            ],
            "StartCalendarInterval": {"Hour": 5, "Minute": 45},
            "RunAtLoad": False,
        },
    )
    loaded_labels_file.write_text(f"{alarms_label}\n{daily_label}\n", encoding="utf-8")

    return AutoUpdateEnvironment(
        origin_directory=origin_directory,
        repository_directory=repository_directory,
        deploy_directory=deploy_directory,
        launch_agents_directory=launch_agents_directory,
        log_directory=log_directory,
        lock_directory=lock_directory,
        launchctl_log=launchctl_log,
        uv_log=uv_log,
        loaded_labels_file=loaded_labels_file,
        base_environment=base_environment,
        label_prefix=label_prefix,
    )


def _push_remote_commit(
    environment: AutoUpdateEnvironment,
    temporary_path: Path,
    filename: str,
    content: str,
    message: str,
) -> str:
    contributor_clone = temporary_path / "contributor"
    if not contributor_clone.exists():
        environment.run_command(
            ["git", "clone", str(environment.origin_directory), str(contributor_clone)],
            working_directory=temporary_path,
        )
        environment.git(["config", "user.name", "Remote Contributor"], contributor_clone)
        environment.git(["config", "user.email", "remote@example.com"], contributor_clone)

    (contributor_clone / filename).write_text(content, encoding="utf-8")
    environment.git(["add", filename], contributor_clone)
    environment.git(["commit", "-m", message], contributor_clone)
    environment.git(["push", "origin", "main"], contributor_clone)
    return environment.git(["rev-parse", "HEAD"], contributor_clone)


def test_install_service_migrates_plists_configures_hooks_and_loads_autoupdate(
    tmp_path: Path,
) -> None:
    environment = _create_environment(tmp_path)
    initial_commit = environment.git(["rev-parse", "main"])

    environment.run_command(["./scripts/install-service.sh"])

    assert environment.deployed_commit() == initial_commit
    assert not environment.lock_directory.exists()

    expected_binary = str(environment.deploy_directory / ".venv" / "bin" / "calendar-reminders")
    alarms_plist = _read_plist(
        environment.launch_agents_directory / f"{environment.label_prefix}-alarms.plist"
    )
    daily_plist = _read_plist(
        environment.launch_agents_directory / f"{environment.label_prefix}-daily.plist"
    )
    autoupdate_plist = _read_plist(
        environment.launch_agents_directory / f"{environment.label_prefix}-autoupdate.plist"
    )

    assert alarms_plist["ProgramArguments"][0] == expected_binary
    assert daily_plist["ProgramArguments"][0] == expected_binary
    assert autoupdate_plist["Label"] == f"{environment.label_prefix}-autoupdate"
    assert autoupdate_plist["StartInterval"] == 60
    assert autoupdate_plist["RunAtLoad"] is True
    assert autoupdate_plist["ProgramArguments"] == [
        "/bin/bash",
        str(environment.deploy_directory / "scripts" / "auto-update.sh"),
    ]

    hooks_path = environment.git(["config", "--get", "core.hooksPath"])
    assert hooks_path == str(environment.deploy_directory / "scripts" / "hooks")


def test_auto_update_polls_origin_main_and_restarts_services_correctly(
    tmp_path: Path,
) -> None:
    environment = _create_environment(tmp_path)
    environment.run_command(["./scripts/install-service.sh"])
    environment.clear_logs()

    # Poll when already up-to-date should be a quiet no-op.
    environment.run_command([str(environment.deploy_directory / "scripts" / "auto-update.sh")])
    assert environment.uv_calls() == []
    assert not any(
        call.startswith(("kickstart", "bootout", "bootstrap"))
        for call in environment.launchctl_calls()
    )

    # Switch main checkout to a feature branch so we verify auto-update never touches it.
    environment.git(["checkout", "-b", "feature-work"])
    (environment.repository_directory / "untracked.txt").write_text("wip\n", encoding="utf-8")

    # Simulate a PR merge on GitHub advancing origin/main.
    new_remote_commit = _push_remote_commit(
        environment,
        tmp_path,
        "README.md",
        "updated from github\n",
        "Update README via pull request",
    )

    environment.clear_logs()
    environment.run_command([str(environment.deploy_directory / "scripts" / "auto-update.sh")])

    assert environment.deployed_commit() == new_remote_commit
    assert len(environment.uv_calls()) == 1
    assert "sync --frozen --quiet" in environment.uv_calls()[0]
    assert not environment.lock_directory.exists()

    # Main repo branch and files must be completely untouched.
    assert environment.git(["branch", "--show-current"]) == "feature-work"
    assert (environment.repository_directory / "untracked.txt").read_text(encoding="utf-8") == "wip\n"

    calls = environment.launchctl_calls()
    alarms_label = f"{environment.label_prefix}-alarms"
    daily_label = f"{environment.label_prefix}-daily"

    # Alarms job (StartInterval/RunAtLoad) should be kickstarted.
    assert any(
        call.startswith("kickstart -k ") and call.endswith(f"/{alarms_label}")
        for call in calls
    )
    # Daily job (StartCalendarInterval, RunAtLoad=false) should be reloaded, never kickstarted.
    assert not any(
        call.startswith("kickstart") and daily_label in call
        for call in calls
    )
    assert any(
        call.startswith("bootout ") and call.endswith(f"/{daily_label}")
        for call in calls
    )
    assert any(
        call.startswith("bootstrap ") and f"{daily_label}.plist" in call
        for call in calls
    )


def test_auto_update_recovers_when_deploy_worktree_is_deleted(tmp_path: Path) -> None:
    environment = _create_environment(tmp_path)
    environment.run_command(["./scripts/install-service.sh"])
    expected_commit = environment.git(["rev-parse", "origin/main"])

    shutil.rmtree(environment.deploy_directory)
    environment.clear_logs()

    environment.run_command(["./scripts/auto-update.sh"])

    assert environment.deployed_commit() == expected_commit
    assert len(environment.uv_calls()) == 1
    assert any(
        call.startswith("kickstart -k ") and call.endswith(f"/{environment.label_prefix}-alarms")
        for call in environment.launchctl_calls()
    )


def test_git_hooks_deploy_on_main_and_ignore_feature_branches(tmp_path: Path) -> None:
    environment = _create_environment(tmp_path)
    environment.run_command(["./scripts/install-service.sh"])
    initial_commit = environment.deployed_commit()
    environment.clear_logs()

    # Committing on a feature branch must not trigger deploy or LaunchAgent restart.
    environment.git(["checkout", "-b", "feature-branch"])
    (environment.repository_directory / "feature.txt").write_text("feature\n", encoding="utf-8")
    environment.git(["add", "feature.txt"])
    environment.git(["commit", "-m", "Add feature work"])

    assert environment.deployed_commit() == initial_commit
    assert environment.uv_calls() == []
    assert environment.launchctl_calls() == []

    # Committing directly on main must immediately deploy and restart LaunchAgents.
    environment.git(["checkout", "main"])
    (environment.repository_directory / "main_change.txt").write_text("main\n", encoding="utf-8")
    environment.git(["add", "main_change.txt"])
    environment.git(["commit", "-m", "Update main directly"])
    local_main_commit = environment.git(["rev-parse", "main"])

    assert environment.deployed_commit() == local_main_commit
    assert len(environment.uv_calls()) == 1
    assert any(
        call.startswith("kickstart -k ") and call.endswith(f"/{environment.label_prefix}-alarms")
        for call in environment.launchctl_calls()
    )

    # Auto-update poll before pushing local main must not downgrade deploy back to origin/main.
    environment.clear_logs()
    environment.run_command([str(environment.deploy_directory / "scripts" / "auto-update.sh")])
    assert environment.deployed_commit() == local_main_commit
    assert environment.uv_calls() == []

    # Merging a feature branch into main must trigger post-merge deploy and restart.
    environment.clear_logs()
    environment.git(["merge", "--no-ff", "feature-branch", "-m", "Merge feature branch"])
    merge_commit = environment.git(["rev-parse", "main"])

    assert environment.deployed_commit() == merge_commit
    assert len(environment.uv_calls()) == 1
    assert any(
        call.startswith("kickstart -k ") and call.endswith(f"/{environment.label_prefix}-alarms")
        for call in environment.launchctl_calls()
    )


def test_uninstall_service_removes_only_autoupdate_agent(tmp_path: Path) -> None:
    environment = _create_environment(tmp_path)
    environment.run_command(["./scripts/install-service.sh"])

    autoupdate_plist_path = (
        environment.launch_agents_directory / f"{environment.label_prefix}-autoupdate.plist"
    )
    alarms_plist_path = (
        environment.launch_agents_directory / f"{environment.label_prefix}-alarms.plist"
    )
    daily_plist_path = (
        environment.launch_agents_directory / f"{environment.label_prefix}-daily.plist"
    )
    assert autoupdate_plist_path.exists()

    environment.run_command(["./scripts/uninstall-service.sh"])

    assert not autoupdate_plist_path.exists()
    assert alarms_plist_path.exists()
    assert daily_plist_path.exists()
