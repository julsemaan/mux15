import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from mux15 import agent_resume
from mux15.agent_records import SCHEMA_VERSION, now_utc

SOCKET = "/tmp/tmux-1000/mux15.inner"
OLD = "2020-01-01T00:00:00Z"


class AgentResumeTest(unittest.TestCase):
    def setUp(self):
        tempdir = tempfile.TemporaryDirectory()
        self.addCleanup(tempdir.cleanup)
        self.directory = Path(tempdir.name)
        self.agents = self.directory / "agents"
        self.agents.mkdir()
        env = patch.dict(os.environ, {"MUX15_AGENTS_DIR": str(self.agents)})
        env.start()
        self.addCleanup(env.stop)
        self.tsv = self.directory / "agent_resume.tsv"

    def record(self, *, agent_id="a", name="pi", session="new-id", pane="%1", lifecycle="running",
               updated_at=None, started_at=None):
        runtime = {"lifecycle": lifecycle, "updated_at": updated_at or now_utc()}
        if started_at:
            runtime["started_at"] = started_at
        x_meta = {"tmux_socket": SOCKET, "tmux_pane": pane}
        if session is not None:
            x_meta["session"] = session
        (self.agents / f"{agent_id}.json").write_text(json.dumps({
            "schema_version": SCHEMA_VERSION, "agent_id": agent_id, "agent_name": name,
            "runtime": runtime, "x_meta": x_meta,
        }))

    def save(self, command="pi", *, panes=(("%1", "work:1.0"),), returncode=0):
        """Save one pane, work:1.0, running `command`, and return what was written."""
        fields = ("pane", "work", "1", "1", ":*", "0", "title", ":/home", "1", "node", f":{command}")
        save_file = self.directory / "resurrect.txt"
        save_file.write_text("\t".join(fields) + "\nwindow\twork\t1\nstate\twork\t\n")
        last = self.directory / "last"
        last.unlink(missing_ok=True)
        last.symlink_to(save_file.name)

        def run(*args, timeout=None):
            self.assertEqual(args[:3], ("list-panes", "-a", "-F"))
            listing = "".join(f"{SOCKET}\t{pane}\t{target}\n" for pane, target in panes)
            return subprocess.CompletedProcess(args, returncode, listing, "")

        agent_resume.save(run, self.directory)
        return self.tsv.read_text() if self.tsv.exists() else None

    def test_appends_each_agents_resume_argument(self):
        for name, command, expected in (
            ("claude-code", "claude --model opus", "claude --model opus --resume new-id"),
            ("codex", "node /usr/bin/codex.js", "node /usr/bin/codex.js resume new-id"),
            ("pi", "pi-unleashed-safely -x", "pi-unleashed-safely -x --session new-id"),
            ("opencode", "/opt/bin/opencode", "/opt/bin/opencode --session new-id"),
        ):
            with self.subTest(name=name):
                self.record(name=name)
                self.assertEqual(self.save(command), f"work:1.0\t{expected}\n")

    def test_replaces_trailing_resume_arguments(self):
        for name, command, expected in (
            ("pi", "pi -x --session old", "pi -x --session new-id"),
            ("pi", "pi --session older --session old", "pi --session new-id"),
            ("claude-code", "claude --resume", "claude --resume new-id"),
            ("codex", "codex resume", "codex resume new-id"),
            ("codex", "codex resume --last", "codex resume new-id"),
            ("codex", r"codex please\ resume", r"codex please\ resume resume new-id"),
        ):
            with self.subTest(command=command):
                self.record(name=name)
                self.assertEqual(self.save(command), f"work:1.0\t{expected}\n")

    def test_skips_panes_that_cannot_be_resumed(self):
        for label, record, command in (
            ("stale", {"updated_at": OLD}, "pi"),
            ("stopped", {"lifecycle": "stopped"}, "pi"),
            ("no session", {"session": None}, "pi"),
            ("option as session", {"session": "--flag"}, "pi"),
            ("shell in session", {"session": "x;id"}, "pi"),
            ("newline in session", {"session": "x\n"}, "pi"),
            ("session is not a string", {"session": ["x"]}, "pi"),
            ("pane is not a string", {"pane": ["%1"]}, "pi"),
            ("unknown agent", {"name": "other"}, "other"),
            ("no saved command", {}, ""),
            ("pip", {}, "pip install x"),
            ("another program", {}, "make deploy"),
            ("another pane", {"pane": "%2"}, "pi"),
        ):
            with self.subTest(label):
                self.record(**record)
                self.tsv.write_text("work:1.0\tpi --session stale\n")
                self.assertIsNone(self.save(command))

    def test_unreadable_record_is_ignored(self):
        self.record()
        (self.agents / "bad.json").write_bytes(b"\xff")
        (self.agents / "dangling.json").symlink_to("missing")
        self.assertEqual(self.save(), "work:1.0\tpi --session new-id\n")

    def test_earliest_started_record_owns_the_pane(self):
        self.record(agent_id="a", session="unknown-start")
        self.record(agent_id="b", session="child", started_at="2026-01-01T00:00:05Z")
        self.record(agent_id="c", session="parent", started_at="2026-01-01T00:00:00Z")
        self.assertEqual(self.save(), "work:1.0\tpi --session parent\n")

    def test_grouped_session_resumes_under_the_saved_target(self):
        self.record()
        self.assertEqual(self.save(panes=(("%1", "clone:1.0"), ("%1", "work:1.0"))), "work:1.0\tpi --session new-id\n")

    def test_failed_listing_leaves_no_old_commands(self):
        self.tsv.write_text("work:1.0\tpi --session stale\n")
        with self.assertRaises(subprocess.CalledProcessError):
            self.save(returncode=1)
        self.assertFalse(self.tsv.exists())


if __name__ == "__main__":
    unittest.main()
