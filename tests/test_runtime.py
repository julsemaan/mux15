import importlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch

from mux15 import agent_requests, config, runtime, tmux
from mux15.discovery import SessionSnapshot, SourceSnapshot
from mux15.names import Target
from mux15.workspace import Session, Workspace, workspace_to_json


def workspace(name="work"):
    return Workspace((Session(Target("local", name), "$1", "/tmp/socket"),))


def wait_for(predicate):
    deadline = time.monotonic() + 2
    while not predicate():
        if time.monotonic() >= deadline:
            raise AssertionError("background operation did not finish")
        time.sleep(0.002)


class StatusPollerTests(unittest.TestCase):
    def test_missing_status_snapshot_keeps_previous_state(self):
        snapshot = SessionSnapshot(SourceSnapshot(True, (), frozenset()), {})
        discovery = Mock(snapshot=snapshot)
        target = Target("local", "work")
        poller = runtime.StatusPoller(discovery, target)
        self.addCleanup(poller.close)
        poller.current_agent = "agent"
        with patch.object(runtime.cockpit, "status_snapshot", return_value=None):
            result = poller._sample((), 0)
        self.assertIs(result.snapshot, snapshot)
        self.assertEqual(result.current_target, target)
        self.assertEqual(result.current_agent, "agent")
        self.assertFalse(result.sampled)
        discovery.tick.assert_not_called()

    def test_failure_sampling_rejects_stale_generation_after_same_target_navigation(self):
        target = Target("ssh", "work", "dev")
        discovery = Mock(snapshot=SessionSnapshot(SourceSnapshot(True, (), frozenset()), {}))
        poller = runtime.StatusPoller(discovery, target)
        self.addCleanup(poller.close)
        failure = (target, "123")
        status = runtime.cockpit.StatusSnapshot(target, None, None, True, failure)
        with patch.object(runtime.cockpit, "status_snapshot", return_value=status):
            poller.tick(0)
            wait_for(lambda: poller._future.done())
            self.assertEqual(poller._future.result().attachment_failure, failure)
            poller.observe(runtime.RuntimeUpdate("switch", Target("local", "other")))
            poller.observe(runtime.RuntimeUpdate("switch", target))
            poller.tick(0.01)
            self.assertIsNone(poller.attachment_failure)
            # A current sample carries the failure without a separate tmux poll.
            poller.tick(0.2)
            wait_for(lambda: poller._future.done())
            poller.tick(0.21)
            self.assertEqual(poller.attachment_failure, failure)
            poller.observe(runtime.RuntimeUpdate("switch", target, automatic=True))
            self.assertIsNone(poller.attachment_failure)

    def test_set_hosts_is_queued_and_applied_on_the_worker(self):
        discovery = Mock(snapshot=SessionSnapshot(SourceSnapshot(True, (), frozenset()), {}))
        poller = runtime.StatusPoller(discovery, None)
        self.addCleanup(poller.close)

        poller.set_hosts(("dev",))

        discovery.set_hosts.assert_not_called()
        self.assertEqual(poller._commands, [("set_hosts", ("dev",))])
        with patch.object(runtime.cockpit, "status_snapshot", return_value=None):
            poller.tick(0)
            wait_for(lambda: poller._future.done())
        discovery.set_hosts.assert_called_once_with(("dev",))

    def test_observe_uses_explicit_updates(self):
        discovery = Mock(snapshot=SessionSnapshot(SourceSnapshot(True, (), frozenset()), {}))
        target = Target("local", "work")
        renamed = Target("local", "renamed")
        poller = runtime.StatusPoller(discovery, target)
        self.addCleanup(poller.close)
        poller.observe(runtime.RuntimeUpdate("rename", target, renamed=renamed, stale=True))
        self.assertEqual(poller.current_target, target)
        poller.observe(runtime.RuntimeUpdate("rename", target, renamed=renamed))
        self.assertEqual(poller.current_target, renamed)
        self.assertTrue(poller.refresh_pending)
        poller.observe(runtime.RuntimeUpdate("save_favorites", renamed, removed=True))
        self.assertIsNone(poller.current_target)
        self.assertEqual(poller._generation, 2)


class WorkspaceTransportTests(unittest.TestCase):
    def test_blocked_publish_coalesces_latest_and_does_not_block_status(self):
        entered = threading.Event()
        release = threading.Event()
        writes = []

        def writer(payload):
            writes.append(payload)
            entered.set()
            release.wait(2)

        publisher = runtime.WorkspacePublisher(writer=writer)
        discovery = Mock(snapshot=SessionSnapshot(SourceSnapshot(True, (), frozenset()), {}))
        poller = runtime.StatusPoller(discovery, None)
        self.addCleanup(poller.close)
        self.addCleanup(release.set)
        self.addCleanup(publisher.close)
        publisher.publish(workspace("first"))
        self.assertTrue(entered.wait(1))
        start = time.monotonic()
        for index in range(100):
            publisher.publish(workspace(str(index)))
        self.assertLess(time.monotonic() - start, 0.1)
        status = runtime.cockpit.StatusSnapshot(None, None, None, True)
        with patch.object(runtime.cockpit, "status_snapshot", return_value=status):
            poller.tick(0)
            wait_for(lambda: poller._future.done())
            poller.tick(0.01)
            poller.tick(0.2)
            wait_for(lambda: poller._future.done())
            poller.tick(0.21)
        self.assertTrue(poller.status_sampled)
        self.assertEqual(discovery.tick.call_count, 2)
        self.assertEqual(len(writes), 1)
        release.set()
        wait_for(lambda: len(writes) == 2)
        self.assertEqual(writes[-1], workspace_to_json(workspace("99")))
        publisher.publish(workspace("99"))
        time.sleep(0.15)
        self.assertEqual(len(writes), 2)

    def test_publish_retries_failure_without_spinning(self):
        attempts = []

        def writer(payload):
            attempts.append(time.monotonic())
            if len(attempts) == 1:
                raise subprocess.CalledProcessError(1, "tmux")

        publisher = runtime.WorkspacePublisher(writer=writer)
        self.addCleanup(publisher.close)
        publisher.publish(workspace())
        wait_for(lambda: len(attempts) == 2)
        self.assertGreaterEqual(attempts[1] - attempts[0], 0.09)
        time.sleep(0.15)
        self.assertEqual(len(attempts), 2)

    def test_close_returns_immediately_with_blocked_io(self):
        for kind in ("reader", "writer"):
            with self.subTest(kind=kind):
                entered = threading.Event()
                release = threading.Event()

                def blocked(*args):
                    entered.set()
                    release.wait(2)
                    return ""

                if kind == "reader":
                    transport = runtime.WorkspaceReader(reader=blocked)
                else:
                    transport = runtime.WorkspacePublisher(writer=blocked)
                    transport.publish(workspace())
                try:
                    self.assertTrue(entered.wait(1))
                    self.assertTrue(transport._thread.daemon)
                    start = time.monotonic()
                    transport.close()
                    self.assertLess(time.monotonic() - start, 0.1)
                finally:
                    release.set()

    def test_read_is_nonblocking_and_keeps_latest_good_snapshot(self):
        entered = threading.Event()
        release = threading.Event()
        value = [workspace_to_json(workspace())]

        def reader():
            entered.set()
            release.wait(2)
            item = value[0]
            if isinstance(item, BaseException):
                raise item
            return item

        transport = runtime.WorkspaceReader(reader=reader)
        self.addCleanup(transport.close)
        self.addCleanup(release.set)
        self.assertTrue(entered.wait(1))
        start = time.monotonic()
        self.assertIsNone(transport.read())
        self.assertEqual(transport.current, Workspace(loading=True))
        self.assertLess(time.monotonic() - start, 0.1)
        release.set()
        wait_for(lambda: transport.current == workspace())
        self.assertEqual(transport.read(), workspace())
        self.assertIsNone(transport.read())
        # Whitespace changes do not create a semantic update.
        value[0] = json.dumps(json.loads(value[0]), indent=2)
        time.sleep(0.15)
        self.assertIsNone(transport.read())
        for invalid in ("", "{", '{"version":2}', SystemExit("missing option")):
            value[0] = invalid
            time.sleep(0.15)
            self.assertIsNone(transport.read())
            self.assertEqual(transport.current, workspace())
        value[0] = workspace_to_json(workspace("new"))
        wait_for(lambda: transport.current == workspace("new"))
        value[0] = workspace_to_json(workspace("latest"))
        wait_for(lambda: transport.current == workspace("latest"))
        self.assertEqual(transport.read(), workspace("latest"))
        self.assertIsNone(transport.read())

    def test_oversized_workspace_round_trip_uses_private_file_and_small_commands(self):
        calls = []
        option = [""]
        large = Workspace(tuple(
            Session(Target("local", f"work-{index}"), f"${index}", "/tmp/socket")
            for index in range(200)
        ))
        self.assertGreater(len(workspace_to_json(large).encode()), 16384)

        def run(command, **kwargs):
            calls.append(command)
            if sum(len(arg.encode()) + 1 for arg in command) >= 16384:
                raise subprocess.CalledProcessError(1, command, stderr="command too long")
            if "set-option" in command:
                option[0] = command[-1]
            return subprocess.CompletedProcess(command, 0, option[0], "")

        with patch.object(tmux, "SERVER", "named"), patch.object(tmux, "SOCKET", "mux15-named"), patch.object(
            tmux, "tmux_executable", return_value="tmux"
        ), patch.object(tmux.subprocess, "run", side_effect=run):
            publisher = runtime.WorkspacePublisher()
            reader = runtime.WorkspaceReader()
            try:
                publisher.publish(large)
                wait_for(lambda: reader.current == large)
                path = Path(option[0])
                self.assertEqual(path.read_text(encoding="utf-8"), workspace_to_json(large))
                self.assertEqual(path.parent.stat().st_mode & 0o777, 0o700)
                self.assertEqual(path.stat().st_mode & 0o777, 0o600)
                self.assertIn("mux15-named", path.parent.name)
                for invalid in ("{", ""):
                    path.write_text(invalid, encoding="utf-8")
                    time.sleep(0.15)
                    self.assertEqual(reader.current, large)
                path.unlink()
                time.sleep(0.15)
                self.assertEqual(reader.current, large)
                publisher.publish(workspace("new"))
                wait_for(lambda: reader.current == workspace("new"))
                self.assertEqual(option[0], str(path))
            finally:
                publisher.close()
                reader.close()
                publisher._thread.join(1)
                reader._thread.join(1)
        self.assertFalse(path.parent.exists())
        self.assertTrue(all(sum(len(arg.encode()) + 1 for arg in call) < 1024 for call in calls))
        self.assertEqual(runtime.WORKSPACE_OPTION, "@mux15_workspace")
        for call in calls:
            self.assertEqual(call[:3], ["tmux", "-L", "mux15-named"])
            self.assertIn(runtime.WORKSPACE_OPTION, call)
            self.assertIn(tmux.SESSION, call)
            self.assertIn(call[3], ("show-options", "set-option"))

    def test_failed_atomic_replacement_keeps_previous_file(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(tmux, "tmux") as command:
            path = Path(directory) / "workspace.json"
            previous = workspace_to_json(workspace())
            runtime._write_workspace(previous, path)
            command.reset_mock()
            with patch.object(Path, "replace", side_effect=OSError("replace failed")):
                with self.assertRaisesRegex(OSError, "replace failed"):
                    runtime._write_workspace(workspace_to_json(workspace("new")), path)
            self.assertEqual(path.read_text(encoding="utf-8"), previous)
            self.assertEqual(list(path.parent.iterdir()), [path])
            command.assert_not_called()

    def test_runtime_does_not_import_sidebar(self):
        result = subprocess.run(
            [sys.executable, "-c", "import sys; import mux15.runtime; assert 'mux15.sidebar' not in sys.modules"],
            capture_output=True, text=True, check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIs(importlib.import_module("mux15.runtime"), runtime)


class RequestServerTests(unittest.TestCase):
    ID = "a" * 32

    def receive(self, event, host=None, **run):
        """Run one event through a server and return the command it ran and its response."""
        link = Mock(host=host)
        result = run or {"return_value": Mock(returncode=0)}
        server = runtime.RequestServer("all")
        with patch.object(runtime.subprocess, "run", **result) as command:
            if request := server._parse(event, host):
                server._handle(link, *request)
        return command, link.call.call_args and link.call.call_args.kwargs["result"]

    def test_mode_selects_which_links_are_watched(self):
        for mode, local, remote in (("off", False, False), ("local", True, False), ("all", True, True)):
            for host, expected in ((None, local), ("dev", remote)):
                with self.subTest(mode=mode, host=host):
                    link = Mock(host=host)
                    runtime.RequestServer(mode).attach(link)
                    self.assertEqual(link.watch.called, expected)
                    if expected:
                        self.assertEqual(link.watch.call_args.args[0], "requests")
                        self.assertEqual(link.watch.call_args.kwargs, {"server": config.current_server()})

    def test_here_becomes_the_host_that_sent_the_request(self):
        for host, expected in ((None, "local:work"), ("me@dev", "ssh:me@dev:work")):
            with self.subTest(host=host):
                command, _ = self.receive({"id": self.ID, "argv": ["track", "here:work"]}, host)
                self.assertEqual(command.call_args.args[0], [
                    sys.executable, "-P", "-m", "mux15", "-L", config.current_server(), "track", expected])
                self.assertFalse(command.call_args.kwargs.get("shell"))
                # SSH must not be able to prompt in the sidebar's terminal.
                self.assertEqual(command.call_args.kwargs["stdin"], subprocess.DEVNULL)
                self.assertTrue(command.call_args.kwargs["start_new_session"])
                self.assertEqual(command.call_args.kwargs["env"]["SSH_ASKPASS_REQUIRE"], "never")

    def test_rejected_commands_never_run_and_get_an_answer(self):
        for argv in (None, [], "list", ["tmux", "kill-server"], ["init"], ["-L", "work", "list"], [["list"]],
                     ["list"] * 17, ["track", "x" * 257], ["track", "here:a\0b"], ["list", "\ud800"], ["track", 1]):
            with self.subTest(argv=argv):
                command, result = self.receive({"id": self.ID, "argv": argv})
                command.assert_not_called()
                self.assertEqual(result["code"], 2)

    def test_malformed_events_are_ignored(self):
        for event in (None, [], "x", {}, {"id": 1, "argv": ["list"]}, {"id": "../" + self.ID, "argv": ["list"]}):
            with self.subTest(event=event):
                command, result = self.receive(event)
                command.assert_not_called()
                self.assertIsNone(result)

    def test_output_is_captured_and_capped(self):
        def run(argv, *, stdout, stderr, **_):
            stdout.write(b"o" * (runtime.RequestServer.OUTPUT_LIMIT + 1))
            stderr.write(b"bad \xff")
            return Mock(returncode=5)

        _, result = self.receive({"id": self.ID, "argv": ["list"]}, side_effect=run)
        self.assertEqual(result, {"code": 5, "stdout": "o" * runtime.RequestServer.OUTPUT_LIMIT, "stderr": "bad \ufffd"})

    def test_timeout_is_reported(self):
        _, result = self.receive({"id": self.ID, "argv": ["list"]}, side_effect=subprocess.TimeoutExpired("x", 45))
        self.assertEqual(result["code"], 1)
        self.assertIn("list timed out after 45 seconds", result["stderr"])

    def test_requests_from_one_link_run_one_at_a_time_off_the_reader(self):
        link, running, order, release = Mock(host=None), [], [], threading.Event()

        def handle(self_, link_, key, argv):
            self.assertEqual(argv, ["list"])
            running.append(key)
            order.append(len(running))
            release.wait(2)
            running.remove(key)

        with patch.object(runtime.RequestServer, "_handle", handle), \
             patch.object(runtime.RequestServer, "MAX_PENDING", 2):
            runtime.RequestServer("local").attach(link)
            receive = link.watch.call_args.args[1]
            for key in ("a", "b", "c"):  # The third is over the limit.
                receive({"id": key * 32, "argv": ["list"], "junk": "x"})
            wait_for(lambda: order)
            release.set()
            wait_for(lambda: len(order) == 2 and not running)
        self.assertEqual(order, [1, 1])

    def test_submitted_command_runs_through_a_real_link(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(
            # The sidebar's own $TMUX names the outer server, so the child must not forward again.
            os.environ, PYTHONPATH=str(Path(runtime.__file__).parents[1]),
            MUX15_AGENTS_DIR=directory, MUX15_CONFIG_DIR=directory, TMUX="/tmp/none/mux15@v1,1,0",
        ):
            link = runtime.HostLink()
            try:
                runtime.RequestServer("local").attach(link)
                with patch.object(sys, "stdout"), patch.object(sys, "stderr"):
                    self.assertEqual(agent_requests.submit("default", ["host", "add", "dev"]), 0)
                self.assertEqual(config.load_hosts(), ["dev"])
            finally:
                link.close()
                link._thread.join(5)


if __name__ == "__main__":
    unittest.main()
