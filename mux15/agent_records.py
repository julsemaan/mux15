"""The JSON status files coding agents write: schema, location, reading and writing.

Stdlib-only: agent hooks import this on every event.
"""

from __future__ import annotations

import datetime as dt
import json
import os
import tempfile
from pathlib import Path
from typing import Any

from .state import state_dir

SCHEMA_VERSION = "mux15/v1alpha1"
AGENTS_DIR_ENV = "MUX15_AGENTS_DIR"
AGENTS_SUBDIR = "agents"
AGENT_STALE_SECONDS = 60
PRUNE_SECONDS = 24 * 60 * 60
RUNTIME_LIFECYCLES = {"running", "stopped", "unknown"}
TASK_STATES = {
    "submitted",
    "working",
    "input-required",
    "auth-required",
    "completed",
    "canceled",
    "rejected",
    "failed",
    "unknown",
}


def human_age(updated_at: str, now: dt.datetime) -> str:
    delta = (now - parse_timestamp(updated_at)).total_seconds()
    if delta < 60:
        return f"{int(delta)}s ago"
    if delta < 3600:
        return f"{int(delta / 60)}m ago"
    if delta < 86400:
        return f"{int(delta / 3600)}h ago"
    return f"{int(delta / 86400)}d ago"


class ValidationError(Exception):
    pass


def now_utc() -> str:
    return dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def parse_timestamp(value: str) -> dt.datetime:
    if not isinstance(value, str) or not value:
        raise ValidationError("timestamp must be non-empty string")
    normalized = value.replace("Z", "+00:00")
    try:
        parsed = dt.datetime.fromisoformat(normalized)
    except ValueError as exc:
        raise ValidationError(f"invalid timestamp: {value}") from exc
    if parsed.tzinfo is None:
        raise ValidationError(f"timestamp must include timezone: {value}")
    return parsed.astimezone(dt.timezone.utc)


def agents_dir() -> Path:
    if value := os.environ.get(AGENTS_DIR_ENV):
        return Path(value).expanduser()
    return state_dir() / AGENTS_SUBDIR


def validate_payload(payload: Any) -> list[str]:
    errors: list[str] = []
    if not isinstance(payload, dict):
        return ["payload must be object"]

    def require_string(obj: dict[str, Any], key: str, path: str) -> Any:
        value = obj.get(key)
        if value is None:
            errors.append(f"missing required field: {path}")
            return None
        if not isinstance(value, str) or not value:
            errors.append(f"field must be non-empty string: {path}")
            return None
        return value

    schema_version = require_string(payload, "schema_version", "schema_version")
    if schema_version and schema_version != SCHEMA_VERSION:
        errors.append(f"unsupported schema_version: {schema_version}")

    require_string(payload, "agent_id", "agent_id")
    require_string(payload, "agent_name", "agent_name")

    runtime = payload.get("runtime")
    if not isinstance(runtime, dict):
        errors.append("missing or invalid object: runtime")
        runtime = None
    if runtime:
        lifecycle = require_string(runtime, "lifecycle", "runtime.lifecycle")
        if lifecycle and lifecycle not in RUNTIME_LIFECYCLES:
            errors.append(f"invalid runtime.lifecycle: {lifecycle}")
        updated_at = require_string(runtime, "updated_at", "runtime.updated_at")
        if updated_at:
            try:
                parse_timestamp(updated_at)
            except ValidationError as exc:
                errors.append(str(exc))
        for field in ["started_at", "last_activity_at"]:
            if field in runtime:
                try:
                    parse_timestamp(runtime[field])
                except ValidationError as exc:
                    errors.append(f"runtime.{field}: {exc}")
        if "pid" in runtime and not isinstance(runtime["pid"], int):
            errors.append("runtime.pid must be integer")
        if "workspace" in runtime and not isinstance(runtime["workspace"], str):
            errors.append("runtime.workspace must be string")

    goal = payload.get("goal")
    if goal is not None:
        if not isinstance(goal, dict):
            errors.append("goal must be object")
        else:
            require_string(goal, "summary", "goal.summary")
            updated_at = require_string(goal, "updated_at", "goal.updated_at")
            source = require_string(goal, "source", "goal.source")
            if updated_at:
                try:
                    parse_timestamp(updated_at)
                except ValidationError as exc:
                    errors.append(f"goal.updated_at: {exc}")
            if source is not None:
                if source != "initial-prompt":
                    errors.append(f"invalid goal.source: {source}")

    task = payload.get("task")
    if task is not None:
        if not isinstance(task, dict):
            errors.append("task must be object")
        else:
            state = task.get("state")
            if state is not None:
                if not isinstance(state, str) or not state:
                    errors.append("task.state must be non-empty string")
                elif state not in TASK_STATES:
                    errors.append(f"invalid task.state: {state}")
            for key in ["id", "context_id", "summary"]:
                if key in task and not isinstance(task[key], str):
                    errors.append(f"task.{key} must be string")
            if "status_timestamp" in task:
                try:
                    parse_timestamp(task["status_timestamp"])
                except ValidationError as exc:
                    errors.append(f"task.status_timestamp: {exc}")

    a2a = payload.get("a2a")
    if a2a is not None:
        if not isinstance(a2a, dict):
            errors.append("a2a must be object")
        else:
            for key in ["agent_card_url", "service_url"]:
                if key in a2a and not isinstance(a2a[key], str):
                    errors.append(f"a2a.{key} must be string")

    x_meta = payload.get("x_meta")
    if x_meta is not None and not isinstance(x_meta, dict):
        errors.append("x_meta must be object")

    return errors


def atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    data = json.dumps(payload, indent=2, sort_keys=True) + "\n"
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, path)
    finally:
        if tmp_path.exists():
            tmp_path.unlink()


def load_status_file(path: Path, warnings: list[str] | None = None) -> dict[str, Any] | None:
    try:
        payload = json.loads(path.read_text())
    except json.JSONDecodeError as exc:
        if warnings is not None:
            warnings.append(f"warning: ignored invalid JSON {path}: {exc}")
        return None
    except (OSError, UnicodeError) as exc:
        if warnings is not None:
            warnings.append(f"warning: ignored unreadable status {path}: {exc}")
        return None
    errors = validate_payload(payload)
    if errors:
        if warnings is not None:
            warnings.append(f"warning: ignored invalid status {path}: {'; '.join(errors)}")
        return None
    payload["_path"] = str(path)
    return payload


def derive_state(record: dict[str, Any], now: dt.datetime | None = None) -> str:
    now = now or dt.datetime.now(dt.timezone.utc)
    runtime = record["runtime"]
    updated_at = parse_timestamp(runtime["updated_at"])
    if (now - updated_at).total_seconds() > AGENT_STALE_SECONDS:
        return "stale"
    if runtime["lifecycle"] == "running" and not record.get("task"):
        return "idle"
    task = record.get("task") or {}
    return task.get("state") or runtime["lifecycle"]


def display_sort_key(
    record: dict[str, Any],
    now: dt.datetime | None = None,
) -> tuple[int, float, str]:
    state = derive_state(record, now=now)
    bucket = 1 if state in {"idle", "stale", "stopped", "unknown", "canceled"} else 0
    if bucket == 0:
        return (0, 0, record["agent_id"])
    runtime = record["runtime"]
    if runtime.get("last_activity_at"):
        sort_ts = parse_timestamp(runtime["last_activity_at"])
    else:
        sort_ts = parse_timestamp(runtime["updated_at"])
    return (1, -sort_ts.timestamp(), record["agent_id"])


def load_status_dir(status_dir: Path, warnings: list[str] | None = None) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    if not status_dir.exists():
        return records
    for path in sorted(status_dir.glob("*.json")):
        record = load_status_file(path, warnings=warnings)
        if record is not None:
            records.append(record)
    records.sort(key=lambda item: parse_timestamp(item["runtime"]["updated_at"]), reverse=True)
    return records


def prune_status_dir(status_dir: Path, now: dt.datetime | None = None) -> list[Path]:
    """Delete records nobody has updated for a day, and return their paths."""
    now = now or dt.datetime.now(dt.timezone.utc)
    removed = []
    for record in load_status_dir(status_dir):
        if (now - parse_timestamp(record["runtime"]["updated_at"])).total_seconds() > PRUNE_SECONDS:
            path = Path(record["_path"])
            path.unlink(missing_ok=True)
            removed.append(path)
    return removed
