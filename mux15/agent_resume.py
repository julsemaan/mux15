"""Save the command that reopens each coding agent's session, for the restore script to run.

The command is the one resurrect saved for the pane plus the agent's resume argument and the
session its status record reports. Sandboxed agents can write those records, so a record only
adds a plain session ID to a command that already runs that agent.
"""

from __future__ import annotations

from collections.abc import Callable
import datetime as dt
from pathlib import Path
import re
import subprocess

from . import agent_records, pane_log

# agent_name -> (program the pane's command must contain, argument that reopens a session)
_RESUME = {
    "claude-code": ("claude", "--resume"),
    "codex": ("codex", "resume"),
    "pi": ("pi", "--session"),
    "opencode": ("opencode", "--session"),
}
# No leading dash and no shell syntax, so the ID needs no quoting.
_SESSION = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")
_NO_START = dt.datetime.max.replace(tzinfo=dt.timezone.utc)


def _saved_commands(save_file: Path) -> dict[str, str]:
    """Map each saved pane's target to its command, which is empty when resurrect saved none."""
    commands = {}
    with save_file.open(errors="replace") as lines:
        for line in lines:
            fields = line.rstrip("\n").split("\t")
            if fields[0] == "pane":
                commands[f"{fields[1]}:{fields[2]}.{fields[5]}"] = fields[-1].removeprefix(":")
    return commands


def _owner_key(record: dict) -> tuple[dt.datetime, str]:
    # Same rule as discovery: the earliest-started agent owns the pane.
    started = record["runtime"].get("started_at")
    return agent_records.parse_timestamp(started) if started else _NO_START, record["agent_id"]


def _pane_owners() -> dict[str, dict]:
    """Map `socket<TAB>pane_id` to the record of the agent that owns the pane."""
    owners: dict[str, dict] = {}
    for record in sorted(agent_records.load_status_dir(agent_records.agents_dir()), key=_owner_key):
        if record["runtime"]["lifecycle"] == "running" and agent_records.derive_state(record) != "stale":
            meta = record.get("x_meta") or {}
            owners.setdefault(f"{meta.get('tmux_socket')}\t{meta.get('tmux_pane')}", record)
    return owners


def _resume_command(record: dict, command: str) -> str | None:
    session = (record.get("x_meta") or {}).get("session")
    if record["agent_name"] not in _RESUME or not isinstance(session, str) or not _SESSION.fullmatch(session):
        return None
    program, argument = _RESUME[record["agent_name"]]
    if not re.search(rf"(^|[/ ]){re.escape(program)}\b", command):
        return None
    # An earlier restore, or the agent's session picker, leaves its own resume argument at the end.
    # The lookbehind skips an escaped space, which is part of a prompt.
    command = re.sub(rf"(?:(?<!\\) {re.escape(argument)}(?: \S+)?)+$", "", command)
    return f"{command} {argument} {session}"


def save(run: Callable[..., subprocess.CompletedProcess], directory: Path) -> None:
    """Write `target<TAB>command` for every pane in the last save whose agent can be resumed."""
    path = directory / "agent_resume.tsv"
    # A failure below must not leave commands that belong to an older save.
    path.unlink(missing_ok=True)
    listing = run("list-panes", "-a", "-F",
                  "#{socket_path}\t#{pane_id}\t#{session_name}:#{window_index}.#{pane_index}")
    listing.check_returncode()
    commands = _saved_commands(directory / "last")
    owners = _pane_owners()
    lines = []
    for line in listing.stdout.splitlines():
        pane, target = line.rsplit("\t", 1)
        # Grouped sessions list a pane once per session, but resurrect saves it under one.
        if target not in commands or pane not in owners:
            continue
        if resume := _resume_command(owners.pop(pane), commands[target]):
            lines.append(f"{target}\t{resume}\n")
    if lines:
        pane_log.write_atomic(path, "".join(lines))
