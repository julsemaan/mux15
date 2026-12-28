import contextlib
import io
import os
from pathlib import Path
import stat
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from mux15 import config, pane_log, sessions
from mux15.__main__ import main
from tests import use_bare_inner_tmux


def setUpModule():
    use_bare_inner_tmux()


class MigrateLeteeTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.home = Path(directory.name)
        self.old, self.new = self.home / ".config/letee", self.home / ".config/mux15"
        self.old_saves = self.home / ".local/state/letee/resurrect"
        self.new_saves = self.home / ".local/state/mux15/resurrect"
        environment = patch.dict(os.environ, {"HOME": str(self.home)})
        environment.start()
        self.addCleanup(environment.stop)
        del os.environ["MUX15_CONFIG_DIR"]
        config.load_timing.cache_clear()
        self.addCleanup(config.load_timing.cache_clear)

        self.write(self.old / "config.toml", 'hosts = ["dev", "old", "down", "busy"]\n')
        for name in ("wrapper.tmux.conf", "sessions", "servers/work/sessions", "sessions.operations",
                     "sessions.lock", "remote-tmux.json", "open_file.py", "paste/image"):
            self.write(self.old / name, name)
        self.write(self.old_saves / "save.txt", "saved")
        self.write(self.old_saves / "panes/state.json", '{"server": "1 2", "panes": {"%1": {"limit": 9, "target": "a:0.0"}}}')
        self.write(self.old_saves / "panes/%1.log", "history\n")
        self.write(self.old_saves / ".lock", "")
        (self.old_saves / "last").symlink_to("save.txt")

        self.running = False
        self.letee = "/bin/letee"
        self.save_status = 0
        self.commands = []

    @staticmethod
    def write(path, text):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    def fake_run(self, argv, **kwargs):
        self.commands.append(argv)
        if argv[0] == "tmux":
            return subprocess.CompletedProcess(argv, 0 if self.running else 1)
        if argv[0] == self.letee:
            return subprocess.CompletedProcess(argv, self.save_status)
        self.assertEqual(argv[0], "ssh")
        status, out, err = {"dev": (0, "motd\nsessions migrated\n", ""), "old": (127, "", "not found"),
                            "down": (255, "", "timed out"), "busy": (1, "", "mux15: already running\n")}[argv[-2]]
        return subprocess.CompletedProcess(argv, status, out, err)

    def migrate(self, *args):
        out = io.StringIO()
        with patch("subprocess.run", side_effect=self.fake_run), patch("shutil.which", return_value=self.letee), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            status = main(["migrate-letee", *args])
        return status, out.getvalue()

    def test_copies_settings_and_saves_and_reports_each_host(self):
        status, output = self.migrate()
        self.assertEqual(status, 1)  # not every host worked
        copied = sorted(str(path.relative_to(self.new)) for path in self.new.rglob("*") if path.is_file())
        self.assertEqual(copied, ["config.toml", "servers/work/sessions", "sessions", "wrapper.tmux.conf"])
        self.assertEqual(os.readlink(self.new_saves / "last"), "save.txt")
        self.assertEqual(stat.S_IMODE(self.new_saves.stat().st_mode), 0o700)
        self.assertFalse((self.new_saves / ".lock").exists())
        for line in ("local: sessions migrated", "dev: sessions migrated", f"old: {sessions.install_hint('old')}",
                     "down: unreachable", "busy: mux15: already running"):
            self.assertIn(line + "\n", output)
        self.assertTrue(self.old_saves.exists())

        # A new server has another identity, which must not stop the scrollback from being replayed.
        pane_log.prepare_restore(self.new_saves)
        self.assertIn("history", (self.new_saves / "restore/pane_contents/pane-a:0.0").read_text())

    def test_uses_the_existing_save_when_letee_cannot_save(self):
        for letee, save_status in ((None, 0), ("/bin/letee", 1)):
            with self.subTest(letee=letee):
                self.letee, self.save_status = letee, save_status
                status, output = self.migrate("--sessions-only", "--force")
                self.assertEqual(status, 0)
                self.assertIn("letee's last save", output)
                self.assertTrue((self.new_saves / "last").exists())
                self.assertFalse(self.new.exists())

    def test_reports_a_machine_without_saved_sessions(self):
        (self.old_saves / "last").unlink()
        self.assertEqual(self.migrate("--sessions-only"), (0, "no saved letee sessions\n"))
        self.assertFalse(self.new_saves.exists())

    def test_pane_contents_setting_reaches_every_save(self):
        self.write(self.old / "config.toml", 'hosts = ["dev"]\nsession_restore_pane_contents = false\n')
        self.assertEqual(self.migrate()[0], 0)
        saves = [argv for argv in self.commands if argv[0] in (self.letee, "ssh")]
        self.assertEqual(len(saves), 2)
        for argv in saves:
            self.assertIn("--no-pane-contents", argv[-1])

    def test_session_restore_off_copies_settings_only(self):
        self.write(self.old / "config.toml", 'hosts = ["dev"]\nsession_restore = false\n')
        status, output = self.migrate()
        self.assertEqual(status, 0)
        self.assertIn("sessions: skipped", output)
        self.assertFalse(self.new_saves.exists())

    def test_refuses_without_letee(self):
        self.old.rename(self.home / "gone")
        status, output = self.migrate()
        self.assertEqual(status, 1)
        self.assertIn("nothing to migrate", output)
        self.assertFalse(self.new.exists())

    def test_refuses_existing_settings_unless_forced(self):
        self.write(self.new / "sessions", "mine")
        status, output = self.migrate()
        self.assertEqual(status, 1)
        self.assertIn("--force", output)
        self.assertEqual((self.new / "sessions").read_text(), "mine")
        self.migrate("--force")
        self.assertEqual((self.new / "sessions").read_text(), "sessions")

    def test_refuses_existing_saves_unless_forced(self):
        self.write(self.new_saves / "last", "mine")
        self.assertEqual(self.migrate("--sessions-only")[0], 1)
        self.assertEqual((self.new_saves / "last").read_text(), "mine")
        self.assertEqual(self.migrate("--sessions-only", "--force")[0], 0)
        self.assertEqual((self.new_saves / "last").read_text(), "saved")

    def test_force_does_not_override_a_running_server(self):
        self.running = True
        for args in (("--force",), ("--force", "--sessions-only")):
            with self.subTest(args=args):
                status, output = self.migrate(*args)
                self.assertEqual(status, 1)
                self.assertIn("already running", output)
                self.assertFalse(self.new.exists())
                self.assertFalse(self.new_saves.exists())


if __name__ == "__main__":
    unittest.main()
