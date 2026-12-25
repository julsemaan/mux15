"""Where mux15 keeps runtime state. Stdlib-only: agent hooks import this."""

import os
from pathlib import Path

STATE_HOME_DEFAULT = "~/.local/state"
STATE_NAME = "mux15"


def state_dir() -> Path:
    base = os.environ.get("XDG_STATE_HOME") or STATE_HOME_DEFAULT
    return Path(base).expanduser() / STATE_NAME
