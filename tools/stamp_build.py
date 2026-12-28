"""Record the commit, date, branch and release status of this build in the package."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
# Always first: an editable install may point at another checkout.
sys.path.insert(0, str(ROOT))

from mux15 import build_info  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--branch", help="branch name, when git can't tell")
    parser.add_argument("--release", action="store_true", help="mark a published release")
    args = parser.parse_args(argv)
    archival = (ROOT / ".git_archival.txt").read_text()
    if "$Format" in archival:
        info = build_info.from_git(ROOT)
    else:  # git archive filled in the placeholders
        commit, date = archival.splitlines()
        info = {"commit": commit, "date": date, "branch": ""}
    info["branch"] = args.branch or info["branch"]
    info["release"] = args.release
    build_info.STAMP.write_text(json.dumps(info) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
