"""Private-server right-pane death regression, optionally using TMUX_TEST_BIN."""
import os
from pathlib import Path
import signal
import subprocess
import tempfile
import time
import unittest
from unittest.mock import patch

from mux15 import cockpit, tmux as tmux_module
from mux15.names import Target


TMUX_TEST_BIN = os.environ.get("TMUX_TEST_BIN") or tmux_module.bundled_tmux_path()
TARGET = Target("local", "work")


@unittest.skipUnless(TMUX_TEST_BIN, "bundled tmux not available")
class PaneDeathHookTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        argv = [str(TMUX_TEST_BIN), "-S", str(Path(directory.name) / "sock")]
        env = {**os.environ, "TMUX_TMPDIR": directory.name, "MUX15_DEBUG_LOG": ""}
        env.pop("TMUX", None)

        def tmux(*args, **_kwargs):
            return subprocess.run([*argv, *args], env=env, check=True,
                                  capture_output=True, text=True, timeout=5)

        self.tmux = tmux
        self.left = self.out("-f", "/dev/null", "new-session", "-d", "-P", "-F", "#{pane_id}",
                             "-s", "mux15", "-n", "cockpit", "exec cat")
        self.addCleanup(tmux, "kill-server")
        self.right = self.out("split-window", "-h", "-P", "-F", "#{pane_id}", "exec cat")
        # {right} now names this pane, as it can name a floating popup on tmux next-3.9.
        self.out("split-window", "-h", "-t", self.right, "exec cat")
        # Every cockpit tmux call goes to the scratch socket, never the user's server.
        for patcher in (
            patch.dict(os.environ, {"MUX15_DEBUG_LOG": ""}),
            patch.object(cockpit.tmux, "tmux", tmux),
            patch.object(cockpit.tmux, "out", self.out),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.set(cockpit.RIGHT_PANE_OPTION, self.right)
        self.set(cockpit.CURRENT_TARGET_OPTION, TARGET.format())
        cockpit._install_right_pane_reset(self.left, self.right, "C-x")

    def out(self, *args, **_kwargs):
        return self.tmux(*args).stdout.strip()

    def set(self, option, value):
        self.tmux("set-option", "-t", "mux15", option, value)

    def read(self, field):
        return self.out("display-message", "-p", "-t", self.right, f"#{{{field}}}")

    def wait_for(self, field, text):
        deadline = time.monotonic() + 5
        while text not in (value := self.read(field)):
            self.assertLess(time.monotonic(), deadline, f"{field} is {value!r}, expected {text!r}")
            time.sleep(0.02)

    def failure(self):
        return (self.read(cockpit.ATTACHMENT_FAILURE_TARGET_OPTION),
                self.read(cockpit.ATTACHMENT_FAILURE_GENERATION_OPTION))

    def test_attachment_exit_records_failure(self):
        for status in (0, 1):
            with self.subTest(status=status):
                generation = cockpit._respawn_attachment(self.right, f"exit {status}", TARGET)
                self.assertTrue(generation.isdecimal())
                self.wait_for("pane_start_command", "Active session is unavailable")
                self.assertEqual(self.failure(), (TARGET.format(), generation))

    def test_placeholder_exit_is_not_an_attachment_failure(self):
        cockpit._respawn_attachment(self.right, "exec cat", TARGET)
        with (
            patch.object(cockpit, "_require_right_pane", return_value=self.right),
            patch.object(cockpit, "_reconnecting_command", return_value="exit 0"),
        ):
            cockpit.show_reconnecting(TARGET)
        self.wait_for("pane_start_command", "Active session is unavailable")
        self.assertEqual(self.failure(), ("", ""))

    def test_expected_kill_shows_help_without_failure(self):
        for resolve_first in (False, True):
            with self.subTest(resolve_first=resolve_first):
                self.set(cockpit.SIDEBAR_PANE_OPTION, self.left)
                self.set(cockpit.CURRENT_TARGET_OPTION, TARGET.format())
                generation = cockpit._respawn_attachment(self.right, "exec cat", TARGET)
                cockpit.set_expected_right_pane_death(TARGET)
                with patch.object(cockpit, "load_prefix", return_value="C-x"):
                    if resolve_first:
                        cockpit.resolve_expected_right_pane_death(TARGET, True)
                        os.kill(int(generation), signal.SIGTERM)
                    else:
                        os.kill(int(generation), signal.SIGTERM)
                        self.wait_for(cockpit.EXPECTED_RIGHT_PANE_DEATH_OPTION, "consumed")
                        cockpit.resolve_expected_right_pane_death(TARGET, True)
                self.wait_for("pane_start_command", "tail -f /dev/null")
                self.assertEqual(self.read(cockpit.ATTACHMENT_LAUNCH_GENERATION_OPTION), "")
                self.assertEqual(self.failure(), ("", ""))

    def test_help_key_binds_respawn_and_generation_clear_together(self):
        cockpit._install_bindings("C-x", self.left, self.right, {})
        binding = self.out("list-keys", "-T", "prefix", "?")
        self.assertIn("respawn-pane", binding)
        self.assertIn(cockpit.ATTACHMENT_LAUNCH_GENERATION_OPTION, binding)
