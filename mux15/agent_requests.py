"""Cockpit commands typed inside a mux15 session, handed to the cockpit through files.

submit() writes <id>.json. The cockpit's link claims it as <id>.claimed, runs the command and
writes <id>.result. Stdlib-only: remote hosts import this for `mux15 link`.
"""
from __future__ import annotations

from collections.abc import Iterator
import json
import os
from pathlib import Path
import re
import stat
import sys
import time
from uuid import uuid4

from . import link
from .agent_records import agents_dir
from .names import INNER_SERVER_SOCKET

FORWARDED = frozenset({
    "list", "switch", "switch-session", "create", "kill", "rename",
    "track", "untrack", "move", "kill-agent", "host",
})
ID_RE = re.compile(r"[a-f0-9]{32}")
_FILE_RE = re.compile(ID_RE.pattern + r"\.(json|claimed|result|tmp)")
CLAIM_SECONDS = 5
TOTAL_SECONDS = 60
POLL_SECONDS = 0.05
_MAX_REQUEST = 65536


def inside_session() -> bool:
    socket_path = os.environ.get("TMUX", "").rsplit(",", 2)[0]
    return os.path.basename(socket_path) == INNER_SERVER_SOCKET


def requests_dir() -> Path:
    # Agent discovery reads *.json in the parent only, so it never sees these.
    return agents_dir() / "requests"


def _paths(key: str) -> tuple[Path, Path, Path]:
    return tuple(requests_dir() / f"{key}.{suffix}" for suffix in ("json", "claimed", "result"))


def _publish(path: Path, payload: object) -> None:
    temporary = path.with_suffix(".tmp")
    with open(os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600), "w") as output:
        json.dump(payload, output)
    os.replace(temporary, path)


def submit(server: str, argv: list[str]) -> int:
    """Have the named cockpit run a command, print its output and return its exit code."""
    requests_dir().mkdir(mode=0o700, parents=True, exist_ok=True)
    key = uuid4().hex
    request, claimed, result = _paths(key)
    try:
        _publish(request, {"v": 1, "id": key, "server": server, "argv": argv})
        started = time.monotonic()
        while not result.exists():
            elapsed = time.monotonic() - started
            if elapsed >= TOTAL_SECONDS:
                raise SystemExit(f"No answer after {TOTAL_SECONDS} seconds. The command may still complete.")
            if elapsed >= CLAIM_SECONDS:
                try:
                    request.unlink()
                except FileNotFoundError:
                    pass  # Claimed, so an answer is coming.
                else:
                    raise SystemExit(
                        f"Cockpit {server} did not pick up the command. Its sidebar must be running, "
                        "and its agent_commands setting must allow this host."
                    )
            time.sleep(POLL_SECONDS)
        reply = json.loads(result.read_text())
        sys.stdout.write(reply["stdout"])
        sys.stderr.write(reply["stderr"])
        return reply["code"]
    finally:
        for path in (request, claimed, result):
            path.unlink(missing_ok=True)


def _claim(path: Path, server: str) -> dict | None:
    """Take a request addressed to server. Only one cockpit wins the rename."""
    with open(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as source:
        info = os.fstat(source.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_size > _MAX_REQUEST:
            return None
        request = json.loads(source.read(_MAX_REQUEST))
    if not isinstance(request, dict) or request.get("v") != 1 or request.get("server") != server:
        return None
    path.rename(path.with_suffix(".claimed"))
    return {"id": path.stem, "argv": request.get("argv")}


@link.feed("requests")
def requests_feed(server: str) -> link.Poll:
    def poll() -> Iterator[dict]:
        try:
            paths = list(requests_dir().iterdir())
        except FileNotFoundError:
            return
        now = time.time()
        for path in paths:
            # A sandbox can point this directory at another one. Never touch files that aren't ours.
            if not _FILE_RE.fullmatch(path.name):
                continue
            unclaimed = path.suffix == ".json"
            try:
                # A killed requester cannot withdraw its request. Never run one it would have given up on.
                if now - path.lstat().st_mtime > (2 * CLAIM_SECONDS if unclaimed else TOTAL_SECONDS):
                    path.unlink()
                elif unclaimed and (request := _claim(path, server)):
                    yield request
            except (OSError, ValueError, RecursionError):
                continue

    return poll


@link.op("respond")
def respond(request: str, result: dict) -> None:
    if not ID_RE.fullmatch(request):
        raise ValueError("Invalid request ID")
    _, claimed, output = _paths(request)
    if not claimed.exists():
        raise ValueError("Unknown request")
    _publish(output, result)
    claimed.unlink(missing_ok=True)
