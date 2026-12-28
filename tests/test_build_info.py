import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from mux15 import build_info
from tools import stamp_build

GIT = {"commit": "abc", "date": "2026-01-02T03:04:05Z", "branch": "topic"}
STAMPED = {"commit": "def", "date": "2025-01-02T03:04:05Z", "branch": "main", "release": True}


def fake_git(command, **kwargs):
    output = f"{GIT['commit']}\n{GIT['date']}\n" if "log" in command else f"{GIT['branch']}\n"
    return subprocess.CompletedProcess(command, 0, stdout=output)


class BuildInfoTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        package = self.root / "mux15"
        package.mkdir()
        self.stamp = package / "_build_info.json"
        for patcher in (
            patch.object(build_info, "PACKAGE", package),
            patch.object(build_info, "STAMP", self.stamp),
            patch.object(stamp_build, "ROOT", self.root),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)
        run = patch("mux15.build_info.subprocess.run", side_effect=fake_git)
        self.git = run.start()
        self.addCleanup(run.stop)

    def test_checkout_beats_stamp(self):
        (self.root / ".git").write_text("gitdir: elsewhere\n")  # a worktree has a file here
        self.stamp.write_text(json.dumps(STAMPED))
        self.assertEqual(build_info.read(), GIT | {"release": False})
        self.assertIn("--no-show-signature", self.git.call_args_list[0].args[0])

    def test_stamp_is_read_without_checkout(self):
        self.stamp.write_text(json.dumps(STAMPED))
        self.assertEqual(build_info.read(), STAMPED)
        self.git.assert_not_called()

    def test_unknown_build_is_empty(self):
        self.assertEqual(build_info.read(), {})

    def test_git_failure_is_empty(self):
        (self.root / ".git").mkdir()
        for error in (FileNotFoundError("git"), subprocess.CalledProcessError(128, "git")):
            with self.subTest(error=error):
                self.git.side_effect = error
                self.assertEqual(build_info.read(), {})

    def test_stamp_build(self):
        archived = {"commit": "123", "date": "2024-01-02T03:04:05Z", "branch": ""}
        placeholder = "$Format:%H$\n$Format:%cI$\n"
        substituted = f"{archived['commit']}\n{archived['date']}\n"
        cases = (
            (placeholder, [], GIT | {"release": False}),
            (placeholder, ["--release", "--branch", "main"], GIT | {"branch": "main", "release": True}),
            (substituted, [], archived | {"release": False}),
            (substituted, ["--branch", "fix/x"], archived | {"branch": "fix/x", "release": False}),
        )
        for archival, args, expected in cases:
            with self.subTest(archival=archival, args=args):
                (self.root / ".git_archival.txt").write_text(archival)
                self.assertEqual(stamp_build.main(args), 0)
                self.assertEqual(json.loads(self.stamp.read_text()), expected)


if __name__ == "__main__":
    unittest.main()
