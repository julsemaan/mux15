#!/usr/bin/env python3
"""Check or bump the release version in every version file.

Usage:
    version.py check           Print the version, or fail if files disagree.
    version.py bump [X.Y.Z]    Set every file to X.Y.Z (default: next patch).
"""

import json
import re
import sys
from pathlib import Path

SEMVER = re.compile(r"\d+\.\d+\.\d+")

# (file, where the version is): a regex for text files, or a JSON key path.
VERSION_FILES = [
    ("pyproject.toml", re.compile(r'(?m)^(version = ")([^"]+)')),
    ("mux15/__init__.py", re.compile(r'(?m)^(__version__ = ")([^"]+)')),
    ("package.json", ("version",)),
    ("package-lock.json", ("version",)),
    ("package-lock.json", ("packages", "", "version")),
    ("package-lock.json", ("packages", "integrations/opencode", "version")),
    ("package-lock.json", ("packages", "integrations/pi", "version")),
    ("integrations/opencode/package.json", ("version",)),
    ("integrations/pi/package.json", ("version",)),
    ("integrations/plugin/.claude-plugin/plugin.json", ("version",)),
    ("integrations/plugin/.codex-plugin/plugin.json", ("version",)),
    (".claude-plugin/marketplace.json", ("plugins", 0, "version")),
]


def label(path, where):
    if isinstance(where, re.Pattern) or len(where) == 1:
        return path
    return f"{path} {''.join(f'[{json.dumps(key)}]' for key in where)}"


def read_versions():
    versions = {}
    for path, where in VERSION_FILES:
        text = Path(path).read_text()
        if isinstance(where, re.Pattern):
            versions[label(path, where)] = where.search(text)[2]
            continue
        node = json.loads(text)
        for key in where:
            node = node[key]
        versions[label(path, where)] = node
    return versions


def check():
    versions = read_versions()
    if len(set(versions.values())) != 1:
        lines = "\n".join(f"  {name}: {version}" for name, version in versions.items())
        sys.exit(f"Version drift:\n{lines}")
    return next(iter(versions.values()))


def write_version(version):
    for path, where in VERSION_FILES:
        file = Path(path)
        text = file.read_text()
        if isinstance(where, re.Pattern):
            file.write_text(where.sub(rf"\g<1>{version}", text, count=1))
            continue
        data = json.loads(text)
        node = data
        for key in where[:-1]:
            node = node[key]
        node[where[-1]] = version
        file.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n")


def bump(version=None):
    current = check()
    if not version:
        major, minor, patch = map(int, current.split("."))
        version = f"{major}.{minor}.{patch + 1}"
    if not SEMVER.fullmatch(version):
        sys.exit(f"Version must be X.Y.Z: {version!r}")
    write_version(version)
    return version


def main(argv):
    if argv[:1] == ["check"] and len(argv) == 1:
        print(check())
    elif argv[:1] == ["bump"] and len(argv) <= 2:
        print(bump(*argv[1:]))
    else:
        sys.exit(__doc__)


if __name__ == "__main__":
    main(sys.argv[1:])
