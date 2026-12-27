"""Copy letee's settings and saved sessions into mux15. letee itself is left alone."""

from __future__ import annotations

from pathlib import Path
import shutil
import subprocess

from . import config, resurrect, sessions
from .state import state_dir

_OLD = "letee"
# The rest of the config dir is caches, locks, live launch state and deployed helpers.
_CONFIG_FILES = ("config.toml", "wrapper.tmux.conf", "sessions", "servers/*/sessions")
_COMMAND_NOT_FOUND = 127
_SSH_FAILED = 255


class MigrationError(Exception):
    """Nothing was copied. The message is shown to the user."""


def _mux15_running() -> bool:
    # Not resurrect._tmux: it loads the config, which creates the directory we check for.
    probe = sessions.inner_argv(None, "list-sessions")
    return subprocess.run(probe, check=False, capture_output=True, env=sessions._inner_server_env()).returncode == 0


def _save_letee(pane_contents: bool) -> bool:
    executable = shutil.which(_OLD)
    if executable is None:
        return False
    flag = () if pane_contents else ("--no-pane-contents",)
    return subprocess.run((executable, "resurrect", "save", *flag), check=False, capture_output=True).returncode == 0


def migrate_sessions(*, force: bool, pane_contents: bool) -> str:
    """Copy this machine's saved sessions. Returns the line to report."""
    if _mux15_running():
        raise MigrationError("mux15 is already running here, quit it and end its sessions first")
    source = state_dir().with_name(_OLD) / "resurrect"
    target = resurrect.state_dir()
    if (target / "last").exists() and not force:
        raise MigrationError("mux15 already has saved sessions here, pass --force to replace them")
    saved = _save_letee(pane_contents)
    if not (source / "last").exists():
        return "no saved letee sessions"
    # A running letee keeps saving, so hold its lock while copying.
    with config.file_lock(source / ".lock"):
        shutil.rmtree(target, ignore_errors=True)
        shutil.copytree(source, target, symlinks=True, ignore=shutil.ignore_patterns("*.lock"))
    target.chmod(0o700)
    return "sessions migrated" if saved else "sessions migrated from letee's last save, a new save was not possible"


def _copy_config(source: Path, target: Path) -> None:
    for pattern in _CONFIG_FILES:
        for path in source.glob(pattern):
            copy = target / path.relative_to(source)
            copy.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(path, copy)


def _migrate_host(host: str, flags: tuple[str, ...]) -> tuple[str, bool]:
    """Run the session copy on a remote host. Returns its report and whether it worked."""
    command = sessions.remote_mux15_command("migrate-letee", "--sessions-only", *flags)
    # A persistent master would keep the captured pipes open after the command ends.
    result = subprocess.run(sessions.ssh_command(host, command, persistent_ssh=False),
                            check=False, capture_output=True, text=True)
    if result.returncode == _SSH_FAILED:
        return "unreachable", False
    if result.returncode == _COMMAND_NOT_FOUND:
        return sessions.install_hint(host), False
    lines = (result.stdout if result.returncode == 0 else result.stderr).strip().splitlines()
    return lines[-1] if lines else f"failed with exit status {result.returncode}", result.returncode == 0


def migrate(*, force: bool) -> int:
    source = Path.home() / ".config" / _OLD
    target = config.config_dir()
    if not source.is_dir():
        raise MigrationError(f"{source} does not exist, nothing to migrate")
    if target.exists() and not force:
        raise MigrationError(f"{target} already exists, pass --force to replace its settings")
    if _mux15_running():
        raise MigrationError("mux15 is already running here, quit it and end its sessions first")

    _copy_config(source, target)
    print(f"settings: copied to {target}")
    failed = False
    if config.load_session_restore():
        pane_contents = config.load_session_restore_pane_contents()
        try:
            print(f"local: {migrate_sessions(force=force, pane_contents=pane_contents)}")
        except MigrationError as error:
            print(f"local: {error}")
            failed = True
        flags = (("--force",) if force else ()) + (() if pane_contents else ("--no-pane-contents",))
        for host in config.load_hosts():
            report, migrated = _migrate_host(host, flags)
            print(f"{host}: {report}", flush=True)
            failed |= not migrated
    else:
        print("sessions: skipped, session_restore is off in your config")
    print("""
Next:
  1. Run mux15. Restored panes are new shells. The originals keep running in letee.
  2. Run mux15 agents install on every machine, then restart your agents.
  3. Once you have moved over, quit letee, end its sessions and uninstall it.""")
    return 1 if failed else 0
