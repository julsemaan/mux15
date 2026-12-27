"""Keep remote helpers independent of the full CLI imports."""
from __future__ import annotations

import sys


def run_warm(argv: list[str]) -> int | None:
    if not argv or argv[0] not in ("warm-attach", "warm-control", "link"):
        return None
    import subprocess
    try:
        if argv == ["warm-control"]:
            from .broker import serve
            return serve()
        if argv == ["link"]:
            from . import agent_requests  # noqa: F401  Registers its feed and op.
            from .link import serve
            return serve()
        if len(argv) == 6 and argv[0] == "warm-attach" and argv[-1] in ("0", "1"):
            from .warm_remote import attach
            return attach(*argv[1:])
    except (OSError, ValueError, subprocess.SubprocessError):
        pass
    print(f"mux15: {argv[0]} helper failed", file=sys.stderr)
    return 1


def run_cli(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if (status := run_warm(argv)) is not None:
        return status
    if argv[:1] == ["agent-hook"]:
        from .agent_emitter import main as emitter
        return emitter(["hook", *argv[1:]])
    if len(argv) == 4 and argv[:2] == ["paste-bridge", "prepare"]:
        from .paste_paths import prepare
        try:
            print(prepare(argv[2], argv[3]))
            return 0
        except (OSError, ValueError):
            print("mux15: image paste bridge failed. Check private directories and concurrent attachments.", file=sys.stderr)
            return 1
    from .__main__ import run_cli as full_cli
    return full_cli(argv)
