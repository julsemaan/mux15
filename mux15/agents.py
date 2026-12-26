"""Install the mux15 plugin into coding agents, and inspect the status files they write."""

from __future__ import annotations

import datetime as dt
import json
import os
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from .agent_records import agents_dir, derive_state, display_sort_key, human_age, load_status_dir, prune_status_dir

MARKETPLACE = "julsemaan/mux15"
MARKETPLACE_NAME = "mux15"
PLUGIN = f"mux15@{MARKETPLACE_NAME}"
PI_PACKAGE = "npm:mux15-pi"
OPENCODE_PLUGIN = "mux15-opencode"
OPENCODE_SCHEMA = "https://opencode.ai/config.json"
# OpenCode 2 also reads the 1.x "plugin" key; listing the plugin under both errors with a duplicate plugin ID.
OPENCODE_KEYS = ("plugins", "plugin")


class InstallError(Exception):
    """An install step failed. The message is shown to the user."""


class Agent:
    name: str
    executable: str
    note: str = ""

    def installed(self) -> bool:
        raise NotImplementedError

    def install(self) -> None:
        raise NotImplementedError


def _run(command: tuple[str, ...]) -> subprocess.CompletedProcess[str]:
    # Output is captured, so a prompt would be invisible. Without stdin it fails instead of waiting.
    return subprocess.run(command, text=True, capture_output=True, stdin=subprocess.DEVNULL, check=False)


@dataclass(frozen=True)
class CommandAgent(Agent):
    """An agent whose own CLI lists and installs plugins.

    Every install command is safe to re-run, so a failed or unparseable
    listing just means the install runs again.
    """

    name: str
    executable: str
    list_command: tuple[str, ...]
    listed: Callable[[str], bool]
    install_commands: tuple[tuple[str, ...], ...]
    note: str = ""

    def installed(self) -> bool:
        result = _run(self.list_command)
        if result.returncode != 0:
            return False
        try:
            return self.listed(result.stdout)
        except (ValueError, KeyError, TypeError, AttributeError):
            return False

    def install(self) -> None:
        for command in self.install_commands:
            result = _run(command)
            if result.returncode != 0:
                reason = (result.stderr or result.stdout).strip() or f"exit status {result.returncode}"
                raise InstallError(f"{' '.join(command)}: {reason}")


def _claude_listed(output: str) -> bool:
    return any(entry["id"] == PLUGIN and entry["scope"] == "user" for entry in json.loads(output))


def _codex_listed(output: str) -> bool:
    return any(entry["pluginId"] == PLUGIN for entry in json.loads(output)["installed"])


def _pi_listed(output: str) -> bool:
    user_section = output.split("Project packages:")[0]
    entries = (line.strip().removesuffix(" (filtered)") for line in user_section.splitlines())
    return any(entry == PI_PACKAGE or entry.startswith(f"{PI_PACKAGE}@") for entry in entries)


def _opencode_listed(entry: str | list | dict) -> bool:
    if isinstance(entry, list):
        entry = entry[0]
    specifier = entry.get("package", "") if isinstance(entry, dict) else entry
    return specifier == OPENCODE_PLUGIN or specifier.startswith(f"{OPENCODE_PLUGIN}@")


class OpenCodeAgent(Agent):
    """OpenCode installs plugins listed in its global config on start."""

    name = "opencode"
    executable = "opencode"

    @staticmethod
    def config_dir() -> Path:
        return Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "opencode"

    def _manual(self, reason: str) -> InstallError:
        return InstallError(f"{reason}; add \"{OPENCODE_PLUGIN}\" to \"plugins\" in it by hand")

    def _load(self) -> tuple[Path, dict]:
        path = self.config_dir() / "opencode.json"
        if not path.exists():
            jsonc = path.with_suffix(".jsonc")
            if jsonc.exists():
                raise self._manual(f"{jsonc} is JSONC")
            return path, {"$schema": OPENCODE_SCHEMA, "plugins": []}
        try:
            config = json.loads(path.read_text())
        except ValueError:
            raise self._manual(f"{path} is not valid JSON") from None
        if not isinstance(config, dict) or not all(isinstance(config.get(key, []), list) for key in OPENCODE_KEYS):
            raise self._manual(f"{path} has an unexpected layout")
        return path, config

    def installed(self) -> bool:
        try:
            _, config = self._load()
        except InstallError:
            return False
        return any(_opencode_listed(entry) for key in OPENCODE_KEYS for entry in config.get(key, []))

    def install(self) -> None:
        path, config = self._load()
        config.setdefault("plugins", []).append(OPENCODE_PLUGIN)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(config, indent=2) + "\n")


AGENTS: tuple[Agent, ...] = (
    CommandAgent(
        name="claude",
        executable="claude",
        list_command=("claude", "plugin", "list", "--json"),
        listed=_claude_listed,
        install_commands=(
            ("claude", "plugin", "marketplace", "add", MARKETPLACE),
            ("claude", "plugin", "install", PLUGIN),
        ),
    ),
    CommandAgent(
        name="codex",
        executable="codex",
        # Without --marketplace, Codex first downloads its whole remote catalog, which can take minutes.
        list_command=("codex", "plugin", "list", "--json", "--marketplace", MARKETPLACE_NAME),
        listed=_codex_listed,
        install_commands=(
            ("codex", "plugin", "marketplace", "add", MARKETPLACE),
            ("codex", "plugin", "add", PLUGIN),
        ),
        note="open /hooks in Codex and trust the mux15 hooks",
    ),
    CommandAgent(
        name="pi",
        executable="pi",
        list_command=("pi", "list"),
        listed=_pi_listed,
        install_commands=(("pi", "install", PI_PACKAGE),),
    ),
    OpenCodeAgent(),
)


def _install_one(agent: Agent) -> tuple[str, bool]:
    """Install the plugin into one agent. Returns its status line and whether it failed."""
    if shutil.which(agent.executable) is None:
        return "not found, skipped", False
    try:
        if agent.installed():
            return "already installed", False
        agent.install()
    except (InstallError, OSError) as error:
        return f"failed: {error}", True
    return f"installed; {agent.note}" if agent.note else "installed", False


def install(agents: tuple[Agent, ...] = AGENTS) -> int:
    if not any(shutil.which(agent.executable) for agent in agents):
        names = ", ".join(agent.executable for agent in agents)
        print(f"No supported coding agent found on PATH ({names}).")
        return 0
    failed = False
    for agent in agents:
        print(f"{agent.name}: ", end="", flush=True)
        status, agent_failed = _install_one(agent)
        print(status, flush=True)
        failed |= agent_failed
    return 1 if failed else 0


def list_agents() -> int:
    warnings: list[str] = []
    records = load_status_dir(agents_dir(), warnings)
    for warning in warnings:
        print(warning, file=sys.stderr)
    now = dt.datetime.now(dt.timezone.utc)
    for record in sorted(records, key=lambda record: display_sort_key(record, now)):
        runtime = record["runtime"]
        summary = (record.get("task") or {}).get("summary") or (record.get("goal") or {}).get("summary") or "-"
        print(
            f"{derive_state(record, now):<15} {record['agent_name']:<12} "
            f"{human_age(runtime['updated_at'], now):<8} {runtime.get('workspace', '-')}  {summary}"
        )
    return 0


def prune() -> int:
    for path in prune_status_dir(agents_dir()):
        print(path)
    return 0
