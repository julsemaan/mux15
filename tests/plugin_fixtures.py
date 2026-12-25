"""Run the packaged Claude Code and Codex hooks the way those agents do."""

import json
import os
import subprocess
import sys
from pathlib import Path

from mux15 import agent_emitter

ROOT = Path(__file__).parents[1]
PLUGIN = ROOT / "integrations" / "plugin"


def hook_commands() -> dict[str, dict]:
    hooks = json.loads((PLUGIN / "hooks" / "hooks.json").read_text())["hooks"]
    return {name: groups[0]["hooks"][0] for name, groups in hooks.items()}


def run_hook(base: Path, event: dict, env: dict[str, str], *, installed: bool = True):
    """Run one hook in ``base``. Returns the process result and the events it queued."""
    binaries = base / "bin"
    binaries.mkdir()
    if installed:
        shim = binaries / "mux15"
        shim.write_text(
            f"#!{sys.executable} -P\nimport sys\nsys.path.insert(0, {str(ROOT)!r})\n"
            "from mux15.entrypoint import run_cli\nraise SystemExit(run_cli())\n"
        )
        shim.chmod(0o755)
    cwd = base / "project with spaces"
    cwd.mkdir()
    state = base / "state"
    result = subprocess.run(
        ["/bin/sh", "-c", hook_commands()[event["hook_event_name"]]["command"]],
        cwd=cwd, input=json.dumps(event), text=True, capture_output=True,
        env={**os.environ, "PATH": f"{binaries}:/usr/bin:/bin", "XDG_STATE_HOME": str(state), **env},
    )
    control = agent_emitter.control_dir(state / "mux15" / "hooks", event["session_id"])
    return result, [json.loads(path.read_text()) for path in control.glob("events/*.json")]
