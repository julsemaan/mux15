from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import json
import os
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from mux15 import agent_requests

ID = "a" * 32


class AgentRequestsTest(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, MUX15_AGENTS_DIR=str(root)))
        self.directory = root / "requests"
        self.poll = agent_requests.requests_feed("default")

    def write(self, name=f"{ID}.json", *, age=0, **fields):
        self.directory.mkdir(exist_ok=True)
        path = self.directory / name
        path.write_text(json.dumps({"v": 1, "id": ID, "server": "default", "argv": ["list"], **fields}))
        os.utime(path, (time.time() - age,) * 2)
        return path

    def files(self):
        return sorted(path.name for path in self.directory.iterdir())

    def test_only_the_inner_socket_counts_as_a_session(self):
        for value, expected in (("/tmp/tmux-1/mux15.inner,1,0", True), ("/a,b/mux15.inner,1,0", True),
                                ("/tmp/tmux-1/mux15@v1,1,0", False), ("", False)):
            with self.subTest(value=value), patch.dict(os.environ, TMUX=value):
                self.assertEqual(agent_requests.inside_session(), expected)

    def test_round_trip_returns_output_and_code_and_leaves_no_files(self):
        seen = []

        def cockpit():
            deadline = time.monotonic() + 5
            while not seen and time.monotonic() < deadline:
                for event in self.poll():
                    seen.append(event)
                    self.assertEqual(self.directory.stat().st_mode & 0o777, 0o700)
                    claimed = self.directory / f"{event['id']}.claimed"
                    self.assertEqual(claimed.stat().st_mode & 0o777, 0o600)
                    agent_requests.respond(event["id"], {"code": 3, "stdout": "out\n", "stderr": "err\n"})
                time.sleep(.01)

        worker = threading.Thread(target=cockpit)
        worker.start()
        output, errors = StringIO(), StringIO()
        with redirect_stdout(output), redirect_stderr(errors):
            code = agent_requests.submit("default", ["track", "here:work"])
        worker.join()
        self.assertEqual((code, output.getvalue(), errors.getvalue()), (3, "out\n", "err\n"))
        self.assertEqual(seen[0]["argv"], ["track", "here:work"])
        self.assertEqual(self.files(), [])

    def test_unclaimed_request_is_withdrawn_and_names_the_cockpit(self):
        with patch.object(agent_requests, "CLAIM_SECONDS", .1), \
             self.assertRaisesRegex(SystemExit, "Cockpit work did not pick up"):
            agent_requests.submit("work", ["list"])
        self.assertEqual(self.files(), [])

    def test_claimed_request_waits_for_the_total_limit(self):
        with patch.object(agent_requests, "CLAIM_SECONDS", .2), patch.object(agent_requests, "TOTAL_SECONDS", .6):
            claimer = threading.Timer(.05, lambda: list(self.poll()))
            claimer.start()
            with self.assertRaisesRegex(SystemExit, "may still complete"):
                agent_requests.submit("default", ["list"])
            claimer.join()
        self.assertEqual(self.files(), [])

    def test_feed_claims_each_request_for_its_server_once(self):
        self.assertEqual(list(self.poll()), [])  # No directory yet.
        self.write()
        self.write(f"{'b' * 32}.json", server="work")
        self.assertEqual(list(self.poll()), [{"id": ID, "argv": ["list"]}])
        self.assertEqual(list(self.poll()), [])
        self.assertEqual(self.files(), [f"{ID}.claimed", f"{'b' * 32}.json"])

    def test_feed_skips_unsafe_files(self):
        self.write("short.json")
        self.write(f"{'c' * 32}.json", argv=["x" * 70000])
        self.write(f"{'d' * 32}.json", v=2)
        (self.directory / f"{'e' * 32}.json").write_text("[" * 50000)
        (self.directory / f"{'f' * 32}.json").symlink_to(self.write("target"))
        os.mkfifo(self.directory / f"{'0' * 32}.json")
        (self.directory / f"{'1' * 32}.json").mkdir()
        self.assertEqual(list(self.poll()), [])
        self.write()
        with patch.object(agent_requests.os, "getuid", return_value=os.getuid() + 1):
            self.assertEqual(list(self.poll()), [])

    def test_feed_leaves_other_files_alone_when_the_directory_is_swapped(self):
        victim = Path(self.enterContext(tempfile.TemporaryDirectory()))
        names = ["id_ed25519", "notes.json", "b" * 32, "b" * 32 + ".json.bak", "b" * 32 + ".json\n"]
        for name in names:
            (victim / name).write_text("keep")
            os.utime(victim / name, (0, 0))
        self.directory.symlink_to(victim)
        self.assertEqual(list(self.poll()), [])
        self.assertEqual(self.files(), sorted(names))

    def test_feed_removes_stale_files_without_running_them(self):
        self.write(age=11)  # Its requester gave up after 5 seconds.
        self.write(f"{ID}.claimed", age=61)
        self.write(f"{ID}.result", age=61)
        self.write(f"{'b' * 32}.claimed", age=30)
        self.assertEqual(list(self.poll()), [])
        self.assertEqual(self.files(), [f"{'b' * 32}.claimed"])

    def test_respond_needs_a_claimed_request(self):
        self.write()
        for key in (ID, "b" * 32, "../" + ID, ID + "\n", ""):
            with self.subTest(key=key), self.assertRaises(ValueError):
                agent_requests.respond(key, {})
        self.assertEqual(self.files(), [f"{ID}.json"])


if __name__ == "__main__":
    unittest.main()
