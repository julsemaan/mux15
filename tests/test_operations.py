import io
import os
import shlex
import subprocess
import sys
import tempfile
import threading
import unittest
from contextlib import contextmanager
from dataclasses import replace
from unittest.mock import patch

from tests import disable_session_restore, use_bare_inner_tmux
from mux15 import config, cockpit, errors, operations
from mux15.names import PaneTarget, Target, WindowTarget



def setUpModule():
    use_bare_inner_tmux()
    disable_session_restore()

class OperationsTest(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.env = patch.dict(os.environ, MUX15_CONFIG_DIR=self.directory.name)
        self.env.start()
        self.addCleanup(self.directory.cleanup)
        self.addCleanup(self.env.stop)
        self.remote_state = operations.sessions.remote_state
        readiness = patch.object(operations.sessions, "remote_state", return_value=operations.sessions.RemoteState())
        self.ready = readiness.start()
        self.addCleanup(readiness.stop)
        self.work = Target("local", "work")
        config.save_sessions([self.work])

    def test_latest_remote_selection_supersedes_running_and_queued_navigation(self):
        from mux15 import sidebar

        entered, release = threading.Event(), threading.Event()
        remote = Target("ssh", "remote", "dev")
        queued = Target("local", "queued")
        runner = sidebar.EffectRunner()
        perform = sidebar._perform_effect

        def blocked_perform(effect, favorites):
            if effect.target == self.work:
                entered.set()
                self.assertTrue(release.wait(2))
            return perform(effect, favorites)

        with patch.object(config, "load_session_restore", return_value=True), \
             patch.object(sidebar, "_perform_effect", side_effect=blocked_perform), \
             patch.object(operations.sessions, "restore_remote"), \
             patch.object(operations.sessions, "ensure_created"), \
             patch.object(operations.sessions, "attach_command", return_value="attach"), \
             patch.object(cockpit, "switch_reconnecting"), \
             patch.object(cockpit, "switch") as switch:
            try:
                self.assertTrue(runner.submit(operations.Effect("switch", self.work), ()))
                self.assertTrue(entered.wait(1))
                self.assertTrue(runner.submit(operations.Effect("switch", queued), ()))
                self.assertTrue(runner.submit(operations.Effect("switch", remote), ()))
                runner._recoveries[remote].result(timeout=2)
                self.assertEqual(runner.poll().effect.target, remote)
                release.set()
                runner._future.result(timeout=2)
                self.assertTrue(runner.poll().stale_navigation)
                self.assertFalse(runner.busy)
                self.assertIsNone(runner._pending_navigation)
                self.assertEqual([call.args[0] for call in switch.call_args_list], [remote])
            finally:
                release.set()
                runner.close()

    def test_explicit_remote_switch_does_not_wait_for_background_restores(self):
        from mux15 import sidebar

        release = threading.Event()
        restoring = [Target("ssh", f"work{index}", "a") for index in range(8)]
        ready = Target("ssh", "ready", "b")
        runner = sidebar.EffectRunner()
        perform = sidebar._perform_effect

        def blocked_perform(effect, favorites):
            if effect.target.host == "a":
                self.assertTrue(release.wait(5))
            return perform(effect, favorites)

        with patch.object(config, "load_session_restore", return_value=True), \
             patch.object(sidebar, "_perform_effect", side_effect=blocked_perform), \
             patch.object(operations.sessions, "attach_command", return_value="attach"), \
             patch.object(cockpit, "switch") as switch:
            try:
                for target in restoring:
                    self.assertTrue(runner.submit(operations.Effect("ensure_created", target, automatic=True), ()))
                self.assertTrue(runner.submit(operations.Effect("switch", ready), ()))
                runner._recoveries[ready].result(timeout=2)
                self.assertFalse(release.is_set())
                self.assertEqual([call.args[0] for call in switch.call_args_list], [ready])
            finally:
                release.set()
                runner.close()

    def test_explicit_remote_switch_has_no_preflight_commands(self):
        config.add_host("dev")
        target = Target("ssh", "work", "dev")
        for kind in ("switch", "add_switch"):
            with self.subTest(kind=kind), \
                 patch.object(config, "load_session_restore", return_value=True), \
                 patch.object(operations.sessions, "_run") as run, \
                 patch.object(operations.sessions, "restore_remote") as restore, \
                 patch.object(operations.sessions, "ensure_created") as ensure, \
                 patch.object(operations.sessions, "attach_command", return_value="guarded-attach") as attach, \
                 patch.object(cockpit, "switch_reconnecting") as progress, \
                 patch.object(cockpit, "switch") as switch:
                result = operations.perform(operations.Effect(kind, target))
                self.assertFalse(result.error)
                self.ready.assert_not_called()
                run.assert_not_called()
                restore.assert_not_called()
                ensure.assert_not_called()
                progress.assert_not_called()
                attach.assert_called_once_with(target, attach_only=True, require_ready=True)
                switch.assert_called_once()

    def test_inline_attach_failure_runs_existing_automatic_recovery(self):
        target = Target("ssh", "work", "dev")
        config.save_sessions([target])
        with patch.object(config, "load_session_restore", return_value=True), \
             patch.object(operations.sessions, "ensure_created") as ensure, \
             patch.object(operations.sessions, "restore_remote", return_value=None) as restore, \
             patch.object(operations.sessions, "attach_command", return_value="attach") as attach, \
             patch.object(cockpit, "current_target", return_value=target), \
             patch.object(cockpit, "startup_deadline", return_value=float("inf")), \
             patch.object(cockpit, "attachment_failed", return_value=True), \
             patch.object(cockpit, "show_reconnecting") as progress, \
             patch.object(cockpit, "switch"):
            launched = operations.perform(operations.Effect("switch", target))
            self.assertFalse(launched.error)
            self.ready.assert_not_called()
            recovered = operations.perform(operations.Effect("switch", target, automatic=True))
            self.assertFalse(recovered.error)
            self.assertFalse(recovered.stale_navigation)
            self.ready.assert_called_once_with(target)
            restore.assert_called_once_with(target)
            ensure.assert_called_once_with(target)
            progress.assert_called_once_with(target, "restoring…")
            self.assertEqual(attach.call_args.kwargs, {"attach_only": True})
            self.assertNotEqual(launched.launch_id, recovered.launch_id)

    def test_existing_ready_remote_attaches_without_creation(self):
        config.add_host("dev")
        target = Target("ssh", "work", "dev")
        self.ready.return_value = operations.sessions.RemoteState(ready=True, session_exists=True)
        for kind in ("switch_pane", "create", "ensure_created"):
            with self.subTest(kind=kind), \
                 patch.object(config, "load_session_restore", return_value=True), \
                 patch.object(operations.sessions, "ensure_created") as ensure, \
                 patch.object(operations.sessions, "restore_remote") as restore, \
                 patch.object(operations.sessions, "attach_command", return_value="attach") as attach, \
                 patch.object(cockpit, "switch_reconnecting") as progress, \
                 patch.object(cockpit, "switch") as switch:
                result = operations.perform(operations.Effect(kind, target))
                self.assertFalse(result.error)
                ensure.assert_not_called()
                restore.assert_not_called()
                progress.assert_not_called()
                if kind != "ensure_created":
                    attach.assert_called_once_with(target, attach_only=True)
                    switch.assert_called_once()

    def test_existing_ready_remote_uses_inline_check_without_preflight_ssh(self):
        target = Target("ssh", "work", "dev")
        self.ready.side_effect = self.remote_state
        with patch.object(config, "load_session_restore", return_value=True), \
             patch.object(operations.sessions, "load_tmux_config_overlay", return_value=True), \
             patch.object(operations.sessions, "_run", return_value="1\n1\n") as run, \
             patch.object(cockpit, "switch") as switch:
            result = operations.perform(operations.Effect("switch", target))
            self.assertFalse(result.error)
            run.assert_not_called()
            self.ready.assert_not_called()
            command = switch.call_args.args[1]
            self.assertIn("attach-session", command)
            self.assertNotIn("new-session", command)
            self.assertIn("@mux15-resurrect-ready", command)
            self.assertNotIn("resurrect restore", command)

    def test_ready_remote_skips_restore_and_progress_without_caching(self):
        config.add_host("dev")
        target = Target("ssh", "work", "dev")
        self.ready.side_effect = [operations.sessions.RemoteState(True, True), operations.sessions.RemoteState()]
        with patch.object(config, "load_session_restore", return_value=True), \
             patch.object(operations.sessions, "restore_remote", return_value=None) as restore, \
             patch.object(operations.sessions, "ensure_created") as ensure, \
             patch.object(operations.sessions, "attach_command", return_value="attach"), \
             patch.object(cockpit, "switch_reconnecting") as progress, \
             patch.object(cockpit, "switch") as switch:
            result = operations.perform(operations.Effect("create", target))
            self.assertFalse(result.error)
            progress.assert_not_called()
            restore.assert_not_called()
            switch.assert_called_once()
            ensure.assert_not_called()
            operations.perform(operations.Effect("create", target))
            progress.assert_called_once()
            restore.assert_called_once_with(target)
            ensure.assert_called_once_with(target)

    def test_ready_remote_with_missing_session_still_prepares_creation(self):
        config.add_host("dev")
        target = Target("ssh", "work", "dev")
        self.ready.return_value = operations.sessions.RemoteState(ready=True)
        with patch.object(config, "load_session_restore", return_value=True), \
             patch.object(operations.sessions, "ensure_created") as ensure, \
             patch.object(operations.sessions, "restore_remote") as restore, \
             patch.object(operations.sessions, "attach_command", return_value="attach") as attach, \
             patch.object(cockpit, "switch_reconnecting") as progress, \
             patch.object(cockpit, "switch"):
            result = operations.perform(operations.Effect("create", target))
            self.assertFalse(result.error)
            ensure.assert_called_once_with(target)
            attach.assert_called_once_with(target, attach_only=True)
            restore.assert_not_called()
            progress.assert_not_called()

    def test_ready_automatic_recovery_skips_progress_and_restore(self):
        target = Target("ssh", "work", "dev")
        config.save_sessions([target])
        self.ready.return_value = operations.sessions.RemoteState(ready=True)
        with patch.object(config, "load_session_restore", return_value=True), \
             patch.object(operations.sessions, "restore_remote") as restore, \
             patch.object(operations.sessions, "ensure_created") as ensure, \
             patch.object(operations.sessions, "attach_command", return_value="attach"), \
             patch.object(cockpit, "current_target", return_value=target), \
             patch.object(cockpit, "startup_deadline", return_value=None), \
             patch.object(cockpit, "show_reconnecting") as progress, \
             patch.object(cockpit, "switch"):
            result = operations.perform(operations.Effect("switch", target, automatic=True))
            self.assertFalse(result.error)
            self.assertFalse(result.stale_navigation)
            progress.assert_not_called()
            restore.assert_not_called()
            ensure.assert_called_once_with(target)

    def test_probe_runs_outside_lock_and_stale_probe_does_not_show_progress(self):
        target = Target("ssh", "work", "dev")
        def probe(_target):
            with config.sessions_lock(blocking=False) as acquired:
                self.assertTrue(acquired)
                operations._advance(config.load_operations(), explicit=self.work)
            return operations.sessions.RemoteState(ready=True, session_exists=True)
        self.ready.side_effect = probe
        with patch.object(config, "load_session_restore", return_value=True), \
             patch.object(operations.sessions, "restore_remote") as restore, \
             patch.object(cockpit, "switch_reconnecting") as progress, \
             patch.object(cockpit, "switch") as switch:
            result = operations.perform(operations.Effect("create", target))
            self.assertTrue(result.stale_navigation)
            progress.assert_not_called()
            restore.assert_not_called()
            switch.assert_not_called()

    def test_restore_failure_is_reported_after_fallback(self):
        config.add_host("dev")
        target = Target("ssh", "work", "dev")
        with patch.object(config, "load_session_restore", return_value=True), \
             patch.object(operations.sessions, "_run", side_effect=RuntimeError("restore broke")), \
             patch.object(operations.sessions, "ensure_created") as ensure, \
             patch.object(operations.sessions, "attach_command", return_value="attach"), \
             patch.object(cockpit, "switch_reconnecting"), \
             patch.object(cockpit, "switch") as switch:
            result = operations.perform(operations.Effect("create", target))
        ensure.assert_called_once_with(target)
        switch.assert_called_once()
        self.assertIn("restore broke", result.error)
        self.assertTrue(result.partial_success)

    def test_cli_recovery_warns_about_restore_failure_after_fallback(self):
        target = Target("ssh", "work", "dev")
        calls = {
            "navigate": lambda: operations.navigate(PaneTarget(target, "@1", "%2", "/tmp/test.sock")),
            "create_and_switch": lambda: operations.create_and_switch(target),
        }
        for name, call in calls.items():
            with self.subTest(name), \
                 patch.object(config, "load_session_restore", return_value=True), \
                 patch.object(operations.sessions, "restore_remote",
                              return_value=operations.sessions.RestoreOutcome("boom")), \
                 patch.object(operations.sessions, "ensure_created"), \
                 patch.object(operations.sessions, "attach_command", return_value="attach"), \
                 patch.object(cockpit, "require_cockpit"), \
                 patch.object(cockpit, "switch_reconnecting"), \
                 patch.object(cockpit, "switch") as switch, \
                 patch("sys.stderr", new_callable=io.StringIO) as stderr:
                call()
                switch.assert_called_once()
                self.assertIn("mux15: Remote restore failed: boom", stderr.getvalue())

    def test_effect_error_keeps_only_the_reason(self):
        remote = Target("ssh", "work", "dev")
        pane = PaneTarget(remote, "@1", "%1", "/tmp/tmux")
        stderr = "@ REMOTE HOST IDENTIFICATION HAS CHANGED! @\nHost key verification failed."
        for kind, target, error, reason in (
            ("create", remote, SystemExit("create ssh:dev:work failed: auth failed"), "auth failed"),
            ("switch", remote, SystemExit("find ssh:dev:work failed: target no longer exists"), "target no longer exists"),
            ("kill_agent", pane, SystemExit("kill agent ssh:dev:work failed: no foreground process"), "no foreground process"),
            ("kill_agent", pane, SystemExit("kill agent ssh:dev:work timed out"), "timed out"),
            ("kill", remote, SystemExit("kill ssh:dev:work timed out"), "kill ssh:dev:work timed out"),
            ("switch", remote, operations.sessions.RemoteUnreachable(stderr), "host key changed"),
            ("switch", remote, SystemExit("Could not update config: Permission denied"),
             "Could not update config: Permission denied"),
        ):
            with self.subTest(kind=kind, reason=reason):
                self.assertEqual(operations.effect_error(operations.Effect(kind, target), error), reason)

    def test_navigate_reports_busy_lock_as_transient(self):
        with config.sessions_lock(), patch.object(cockpit, "switch") as switch:
            with self.assertRaisesRegex(errors.TransientError, "busy"):
                operations.navigate(self.work, blocking=False)
        switch.assert_not_called()

    def test_transient_failure_after_publication_is_final(self):
        with patch.object(cockpit, "require_cockpit"), \
             patch.object(cockpit, "switch", side_effect=errors.TransientError("switch timed out")):
            with self.assertRaisesRegex(SystemExit, "switch timed out") as raised:
                operations.navigate(self.work, attach_command="attach")
        self.assertNotIsInstance(raised.exception, errors.TransientError)

    def test_pane_switch_requires_remote_recovery(self):
        pane = PaneTarget(Target("ssh", "work", "dev"), "@1", "%2", "/tmp/test.sock")
        with patch.object(config, "load_session_restore", return_value=True):
            self.assertTrue(operations.needs_remote_recovery(operations.Effect("switch_pane", pane)))

    def test_remote_restore_runs_outside_lock_and_stale_completion_does_not_switch(self):
        target = Target("ssh", "work", "dev")
        entered, finish = threading.Event(), threading.Event()
        results = []
        def restore(_target):
            entered.set()
            self.assertTrue(finish.wait(2))
        with patch.object(config, "load_session_restore", return_value=True), \
             patch.object(operations.sessions, "restore_remote", side_effect=restore), \
             patch.object(cockpit, "switch_reconnecting"), \
             patch.object(cockpit, "switch") as switch:
            worker = threading.Thread(target=lambda: results.append(operations.perform(operations.Effect("create", target))))
            worker.start()
            try:
                self.assertTrue(entered.wait(2))
                with config.sessions_lock(blocking=False) as acquired:
                    self.assertTrue(acquired)
                    operations._advance(config.load_operations(), explicit=self.work)
            finally:
                finish.set()
                worker.join(3)
            self.assertFalse(worker.is_alive())
            self.assertTrue(results[0].stale_navigation)
            switch.assert_not_called()

    def test_automatic_remote_recovery_uses_restore_before_create(self):
        target = Target("ssh", "work", "dev")
        config.save_sessions([target])
        for kind in ("switch", "ensure_created"):
            order = []
            with self.subTest(kind=kind), \
                 patch.object(config, "load_session_restore", return_value=True), \
                 patch.object(operations.sessions, "restore_remote", side_effect=lambda _: order.append("restore")), \
                 patch.object(operations.sessions, "ensure_created", side_effect=lambda _: order.append("create")), \
                 patch.object(cockpit, "current_target", return_value=target), \
                 patch.object(cockpit, "startup_deadline", return_value=None), \
                 patch.object(cockpit, "show_reconnecting") as progress, \
                 patch.object(cockpit, "switch"):
                result = operations.perform(operations.Effect(kind, target, automatic=True))
                self.assertFalse(result.error)
                self.assertFalse(result.stale_navigation)
                self.assertEqual(order, ["restore", "create"])
                progress.assert_called_once_with(target, "restoring…")

    def test_same_host_requests_share_inflight_restore(self):
        sessions = operations.sessions
        target = Target("ssh", "one", "dev")
        entered, release, waiting = threading.Event(), threading.Event(), threading.Event()
        def restore(_target):
            entered.set()
            release.wait(2)
            raise RuntimeError("shared restore failure")
        with patch.object(sessions, "_restore_remote", side_effect=restore) as restore_mock:
            owner = threading.Thread(target=sessions.restore_remote, args=(target,))
            owner.start()
            self.assertTrue(entered.wait(1))
            with sessions._remote_restores_lock:
                future = sessions._remote_restores["dev"]
            original = future.result
            def wait():
                waiting.set()
                return original()
            with patch.object(future, "result", side_effect=wait):
                follower = threading.Thread(target=sessions.restore_remote, args=(Target("ssh", "two", "dev"),))
                follower.start()
                try:
                    self.assertTrue(waiting.wait(1))
                    self.assertTrue(sessions.remote_restoring(target))
                    self.assertFalse(sessions.remote_restoring(Target("ssh", "other", "prod")))
                finally:
                    release.set()
                    owner.join(2)
                    follower.join(2)
            restore_mock.assert_called_once_with(target)
            self.assertEqual(original().error, "shared restore failure")
            self.assertFalse(owner.is_alive())
            self.assertFalse(follower.is_alive())
            self.assertFalse(sessions.remote_restoring(target))

    def test_remote_restore_precedes_creation_and_attaches_only(self):
        config.add_host("dev")
        target = Target("ssh", "work", "dev")
        order = []
        with patch.object(config, "load_session_restore", return_value=True), \
             patch.object(operations.sessions, "restore_remote", side_effect=lambda _: order.append("restore")), \
             patch.object(operations.sessions, "ensure_created", side_effect=lambda _: order.append("create")), \
             patch.object(cockpit, "switch_reconnecting"), \
             patch.object(cockpit, "switch") as switch:
            result = operations.perform(operations.Effect("create", target))
            self.assertFalse(result.error)
            self.assertEqual(order, ["restore", "create"])
            self.assertIn("attach-session", switch.call_args.args[1])
            self.assertNotIn("new-session", switch.call_args.args[1])

    def test_failed_remote_recovery_create_does_not_save_favorite(self):
        target = Target("ssh", "work", "dev")
        with patch.object(config, "load_session_restore", return_value=True), \
             patch.object(operations.sessions, "restore_remote"), \
             patch.object(operations.sessions, "ensure_created", side_effect=SystemExit("ssh failed")), \
             patch.object(cockpit, "switch_reconnecting"), \
             patch.object(cockpit, "switch") as switch:
            result = operations.perform(operations.Effect("create", target))
        self.assertTrue(result.error)
        self.assertNotIn(target, config.load_sessions())
        switch.assert_not_called()

    def test_existing_legacy_navigation_uses_attach_only(self):
        config.add_host("dev")
        for kind in ("switch", "add_switch"):
            for target in (Target("local", "work.one"), Target("ssh", "work.one", "dev")):
                with self.subTest(kind=kind, target=target):
                    config.save_sessions([self.work])
                    with patch.object(operations.sessions, "_run", return_value="") as probe, \
                         patch.object(operations.sessions, "load_tmux_config_overlay", return_value=False), \
                         patch.object(cockpit, "switch") as switch:
                        result = operations.perform(operations.Effect(kind, target))
                        self.assertFalse(result.error)
                        command = switch.call_args.args[1]
                        command = command() if callable(command) else command
                    self.assertIn("attach-session", command)
                    self.assertNotIn("new-session", command)
                    probe.assert_called_once()
                    query = probe.call_args.args[2]
                    if target.kind == "local":
                        self.assertEqual(query[-3:], ("has-session", "-t", "=work.one"))
                    else:
                        self.assertIn("has-session -t =work.one", query[-1])
                    expected = [self.work, target] if kind == "add_switch" else [self.work]
                    self.assertEqual(config.load_sessions(), expected)

    def test_missing_legacy_navigation_keeps_favorites_and_operation_state(self):
        for kind in ("switch", "add_switch"):
            for target in (Target("local", "work.one"), Target("ssh", "work.one", "dev")):
                with self.subTest(kind=kind, target=target):
                    state = config.load_operations()
                    with patch.object(operations.sessions, "_run", side_effect=SystemExit("missing session")), \
                         patch.object(cockpit, "switch") as switch:
                        result = operations.perform(operations.Effect(kind, target))
                    self.assertEqual(result.error, "missing session")
                    self.assertEqual(result.favorites, (self.work,))
                    self.assertEqual(config.load_sessions(), [self.work])
                    self.assertEqual(config.load_operations(), state)
                    switch.assert_not_called()

    def test_create_rejects_legacy_names_before_side_effects(self):
        for target in (Target("local", "work.one"), Target("ssh", "work.one", "dev")):
            with self.subTest(target=target):
                state = config.load_operations()
                with patch.object(operations.sessions, "_run") as command, \
                     patch.object(cockpit, "switch") as switch:
                    result = operations.perform(operations.Effect("create", target))
                self.assertIn("Invalid session", result.error)
                self.assertEqual(config.load_sessions(), [self.work])
                self.assertEqual(config.load_operations(), state)
                command.assert_not_called()
                switch.assert_not_called()

    def test_legacy_navigation_allows_explicit_attach_and_pane_targets(self):
        target = Target("local", "work.one")
        pane = PaneTarget(target, "@1", "%2", "/tmp/inner.sock")
        effects = (
            operations.Effect("switch", target, attach_command="attach-only"),
            operations.Effect("switch_pane", pane),
        )
        for effect in effects:
            with self.subTest(effect=effect):
                with patch.object(cockpit, "switch") as switch:
                    result = operations.perform(effect)
                self.assertFalse(result.error)
                switch.assert_called_once()
                command = switch.call_args.args[1]
                if effect.attach_command is not None:
                    self.assertEqual(command, "attach-only")
                else:
                    self.assertIn("attach-session", command())

    def test_attachment_failure_is_launch_scoped_and_allows_retry_during_startup(self):
        launch = operations.launch_identity()
        marker = f"{self.work.format()}:{launch}"
        with patch.object(cockpit, "_option", return_value=marker), \
             patch.object(cockpit, "current_target", return_value=self.work), \
             patch.object(cockpit, "status_snapshot", return_value=cockpit.StatusSnapshot(self.work, None, None, True)), \
             patch.object(cockpit, "startup_deadline", return_value=float("inf")), \
             patch.object(operations.sessions, "ensure_created") as ensure, \
             patch.object(operations.sessions, "attach_command", return_value="attach"), \
             patch.object(cockpit, "switch") as switch:
            self.assertTrue(operations.sample_target()[1].attachment_failed)
            result = operations.perform(operations.Effect("switch", self.work, automatic=True))
            self.assertFalse(result.error)
            self.assertFalse(result.stale_navigation)
            ensure.assert_called_once_with(self.work)
            switch.assert_called_once()
            self.assertNotEqual(launch, result.launch_id)
            self.assertFalse(operations.sample_target()[1].attachment_failed)
            queued = operations.perform(operations.Effect("switch", self.work, automatic=True))
            self.assertTrue(queued.stale_navigation)
            self.assertEqual(switch.call_count, 1)

    def test_remove_invalidates_queued_restore_but_explicit_navigation_is_allowed(self):
        restore = operations.capture(operations.Effect("switch", self.work, automatic=True))
        with patch.object(cockpit, "current_target", return_value=self.work), patch.object(cockpit, "reset_to_help"), patch.object(cockpit, "switch") as switch:
            removed = operations.perform(operations.Effect("save_favorites", self.work), ())
            self.assertFalse(removed.error)
            self.assertTrue(operations.perform(restore, ()).stale_navigation)
            with patch.object(operations.sessions, "attach_command", return_value="attach"):
                self.assertFalse(operations.perform(operations.Effect("switch", self.work), ()).error)
            switch.assert_called_once()

    def test_remove_host_untracks_only_its_sessions(self):
        active, other = Target("ssh", "work", "dev"), Target("ssh", "docs", "dev")
        kept = Target("ssh", "work", "prod")
        config.add_host("dev")
        config.add_host("prod")
        config.save_sessions([self.work, active, kept, other])
        with patch.object(cockpit, "current_target", return_value=active), \
             patch.object(cockpit, "reset_to_help") as reset, \
             patch.object(operations.parking, "invalidate"), \
             patch.object(operations.sessions, "kill") as kill:
            operations.remove_host("dev")
            with self.assertRaisesRegex(SystemExit, "not configured"):
                operations.remove_host("dev")

        self.assertEqual(config.load_hosts(), ["prod"])
        self.assertEqual(config.load_sessions(), [self.work, kept])
        reset.assert_called_once_with(active)
        kill.assert_not_called()

    def test_remove_host_keeps_tracking_when_the_host_is_not_configured(self):
        tracked = [self.work, Target("ssh", "work", "gone")]
        config.save_sessions(tracked)
        with patch.object(cockpit, "current_target", return_value=None), \
             patch.object(operations.parking, "invalidate"), \
             self.assertRaisesRegex(SystemExit, "^Host not configured: gone$"):
            operations.remove_host("gone")
        self.assertEqual(config.load_sessions(), tracked)

    def test_remove_host_holds_the_shared_config_lock_while_untracking(self):
        config.add_host("dev")
        config.save_sessions([Target("ssh", "work", "dev")])
        acquired = []

        def current_target(*_args, **_kwargs):
            with config.file_lock(config.paths()[0].with_suffix(".lock"), blocking=False) as held:
                acquired.append(held)

        with patch.object(cockpit, "current_target", side_effect=current_target), \
             patch.object(operations.parking, "invalidate"):
            operations.remove_host("dev")
        self.assertTrue(acquired)
        self.assertFalse(any(acquired))

    def test_remove_host_can_be_retried_after_untracking_fails(self):
        remote = Target("ssh", "work", "dev")
        config.add_host("dev")
        config.save_sessions([self.work, remote])
        with patch.object(cockpit, "current_target", side_effect=subprocess.CalledProcessError(1, "tmux")), \
             self.assertRaises(SystemExit):
            operations.remove_host("dev")
        self.assertEqual(config.load_hosts(), ["dev"])

        with patch.object(cockpit, "current_target", return_value=None), \
             patch.object(operations.parking, "invalidate"):
            operations.remove_host("dev")
        self.assertEqual(config.load_hosts(), [])
        self.assertEqual(config.load_sessions(), [self.work])

    def test_remove_probe_failure_keeps_tracking_and_operation_state(self):
        state = config.load_operations()
        with patch.object(cockpit, "current_target", side_effect=OSError("probe failed")), \
             patch.object(cockpit, "reset_to_help") as reset:
            result = operations.perform(operations.Effect("save_favorites", self.work))

        self.assertEqual(result.error, "probe failed")
        self.assertEqual(result.favorites, (self.work,))
        self.assertEqual(config.load_sessions(), [self.work])
        self.assertEqual(config.load_operations(), state)
        self.assertFalse(result.partial_success)
        reset.assert_not_called()

    def test_reconnecting_overlays_receive_target_status(self):
        target = Target("ssh", "work", "dev")
        config.save_sessions([target])
        with patch.object(cockpit, "current_target", return_value=target), \
             patch.object(cockpit, "startup_deadline", return_value=None), \
             patch.object(cockpit, "show_reconnecting") as show, \
             patch.object(cockpit, "switch_reconnecting") as switch:
            automatic = operations.perform(operations.capture(
                operations.Effect("show_reconnecting", target, automatic=True, message="mux15 missing")), ())
            explicit = operations.perform(operations.Effect("show_reconnecting", target, message="mux15 missing"), ())
        self.assertFalse(automatic.error or explicit.error)
        show.assert_called_once_with(target, "mux15 missing")
        self.assertEqual(switch.call_args.args, (target, "mux15 missing"))

    def test_create_on_mux15_missing_host_only_tracks_and_shows_install_screen(self):
        config.add_host("dev")
        target = Target("ssh", "new", "dev")
        with patch.object(config, "load_session_restore", return_value=True), \
             patch.object(operations.sessions, "create") as create, \
             patch.object(operations.sessions, "remote_state") as remote_state, \
             patch.object(operations.sessions, "restore_remote") as restore_remote, \
             patch.object(cockpit, "switch") as switch, \
             patch.object(cockpit, "switch_reconnecting") as switch_reconnecting:
            result = operations.perform(operations.Effect("create", target, message=operations.sessions.MUX15_MISSING), ())
        self.assertFalse(result.error)
        for mock in (create, remote_state, restore_remote, switch):
            mock.assert_not_called()
        self.assertEqual(config.load_sessions(), [self.work, target])
        self.assertEqual(switch_reconnecting.call_args.args, (target, "mux15 missing"))
        self.assertEqual(switch_reconnecting.call_args.kwargs, {"launch_id": result.launch_id})

    def test_same_target_relaunch_invalidates_old_overlay(self):
        with patch.object(cockpit, "current_target", return_value=self.work), patch.object(cockpit, "switch"), patch.object(cockpit, "show_unavailable") as overlay:
            first = operations.perform(operations.Effect("switch", self.work), ())
            delayed = operations.capture(operations.Effect("show_unavailable", self.work, automatic=True))
            second = operations.perform(operations.Effect("switch", self.work), ())
            self.assertNotEqual(first.launch_id, second.launch_id)
            self.assertTrue(operations.perform(delayed, ()).stale_navigation)
            overlay.assert_not_called()

    def test_automatic_probe_failure_keeps_identity_after_same_target_relaunch(self):
        for probe in ("current_target", "startup_deadline"):
            with self.subTest(probe=probe):
                old_launch = operations.launch_identity()
                sessions_lock = config.sessions_lock
                relaunched = []

                @contextmanager
                def relaunch_after_unlock():
                    try:
                        with sessions_lock() as acquired:
                            yield acquired
                    finally:
                        with patch.object(config, "sessions_lock", sessions_lock), \
                             patch.object(cockpit, "current_target", return_value=self.work), \
                             patch.object(cockpit, "startup_deadline", return_value=None), \
                             patch.object(cockpit, "switch"):
                            relaunched.append(operations.perform(operations.Effect("switch", self.work)))

                with patch.object(config, "sessions_lock", relaunch_after_unlock), \
                     patch.object(cockpit, "current_target", return_value=self.work), \
                     patch.object(cockpit, "startup_deadline", return_value=None), \
                     patch.object(cockpit, probe, side_effect=OSError("probe failed")):
                    result = operations.perform(operations.Effect("show_unavailable", self.work, automatic=True))

                self.assertEqual(result.error, "probe failed")
                self.assertFalse(relaunched[0].error)
                self.assertNotEqual(old_launch, relaunched[0].launch_id)
                self.assertEqual(result.launch_id, old_launch)
                self.assertFalse(operations.is_current(result))

    def test_other_process_mutations_reject_queued_restoration(self):
        script = """
import sys
from unittest.mock import patch
from mux15 import cockpit, operations
from mux15.names import Target
work = Target('local', 'work')
with patch.object(cockpit, 'current_target', return_value=None), \\
     patch.object(cockpit, 'reset_to_help'), \\
     patch.object(cockpit, 'rename_target'), \\
     patch.object(operations.sessions, 'kill'), \\
     patch.object(operations.sessions, 'rename'):
    result = operations.perform(operations.Effect(sys.argv[1], work, message='renamed'))
    assert not result.error, result.error
"""
        for kind in ("kill", "save_favorites", "rename"):
            with self.subTest(kind=kind):
                config.save_sessions([self.work])
                with config.sessions_lock():
                    config.save_operations({"launch": kind, "invalidated": []})
                queued = operations.capture(operations.Effect("ensure_created", self.work, automatic=True))
                subprocess.run([sys.executable, "-c", script, kind], check=True, timeout=5)
                with patch.object(operations.sessions, "ensure_created") as create:
                    self.assertTrue(operations.perform(queued).stale_navigation)
                create.assert_not_called()

    def test_concurrent_add_intents_reload_tracking(self):
        other = Target("local", "other")
        barrier = threading.Barrier(3)
        results = []
        def add(target):
            barrier.wait()
            results.append(operations.perform(operations.Effect("add_switch", target), ()))
        with patch.object(cockpit, "switch"):
            workers = [threading.Thread(target=add, args=(target,)) for target in (self.work, other)]
            for worker in workers:
                worker.start()
            barrier.wait()
            for worker in workers:
                worker.join(2)
                self.assertFalse(worker.is_alive())
        self.assertTrue(all(not result.error for result in results))
        self.assertCountEqual(config.load_sessions(), [self.work, other])

    def test_obsolete_completion_releases_only_its_own_pending_work(self):
        from mux15.sidebar import SessionReconciler
        from mux15.discovery import SessionSnapshot, SourceSnapshot
        from unittest.mock import Mock

        reconciler = SessionReconciler()
        submit = Mock(return_value=True)
        snapshot = SessionSnapshot(SourceSnapshot(True, (), frozenset()), {})
        reconciler.reconcile((self.work,), None, snapshot, submit, 0)
        old = submit.call_args.args[0]
        with patch.object(operations, "is_current", return_value=False):
            reconciler.observe(operations.EffectResult(old, (self.work,), launch_id="old"))
        self.assertNotIn(self.work, reconciler._pending)
        self.assertFalse(reconciler._awaiting_discovery)

        reconciler.reconcile((self.work,), None, snapshot, submit, 1)
        newer = submit.call_args.args[0]
        self.assertNotEqual(old.request_id, newer.request_id)
        with patch.object(operations, "is_current", return_value=False):
            reconciler.observe(operations.EffectResult(old, (self.work,), launch_id="old"))
        self.assertEqual(reconciler._pending[self.work][0], newer.request_id)
        reconciler.observe(operations.EffectResult(newer, (self.work,)))
        self.assertNotIn(self.work, reconciler._pending)
        self.assertIs(reconciler._completed[self.work], snapshot.local)

    def test_slow_attachment_preparation_keeps_transaction_off_ui_thread(self):
        from mux15.sidebar import EffectRunner

        entered, release, removed = threading.Event(), threading.Event(), threading.Event()
        def prepare(target):
            entered.set()
            self.assertTrue(release.wait(2))
            return "attach"

        def switch(target, command, **kwargs):
            self.assertEqual(command(), "attach")

        runner = EffectRunner()
        def remove():
            operations.perform(operations.Effect("save_favorites", self.work))
            removed.set()

        remover = threading.Thread(target=remove)
        try:
            with patch.object(operations.sessions, "attach_command", side_effect=prepare), \
                 patch.object(cockpit, "switch", side_effect=switch), \
                 patch.object(cockpit, "current_target", return_value=None):
                self.assertTrue(runner.submit(operations.Effect("switch", self.work), (self.work,)))
                self.assertTrue(entered.wait(1))
                self.assertIsNone(runner.poll())
                with config.sessions_lock(blocking=False) as acquired:
                    self.assertFalse(acquired)
                remover.start()
                self.assertFalse(removed.wait(0.05))
                release.set()
                remover.join(2)
                self.assertTrue(removed.is_set())
                runner._future.result(timeout=2)
            self.assertEqual(config.load_sessions(), [])
        finally:
            release.set()
            if remover.ident is not None:
                remover.join(2)
            runner.close()

    @patch("mux15.sidebar.load_timing", return_value=config.Timing(ssh_auth_timeout=10))
    @patch.object(operations, "clear_startup")
    def test_observed_launch_keeps_completion_based_discovery_wait(self, _clear, _timing):
        from mux15.sidebar import SessionReconciler
        from mux15.discovery import SessionSnapshot, SourceSnapshot
        from unittest.mock import Mock

        remote = Target("ssh", "work", "dev")
        reconciler = SessionReconciler()
        effect = operations.Effect("switch", remote)
        with patch.object(cockpit, "switch"):
            result = operations.perform(effect)
        reconciler.observe(replace(result, completed_at=10))
        submit = Mock(return_value=True)
        snapshot = SessionSnapshot(SourceSnapshot(True, (), frozenset()), {
            "dev": SourceSnapshot(True, (), frozenset()),
        })
        # Shared deadline starts before slow preparation; local wait starts at completion.
        reconciler.reconcile((remote,), remote, snapshot, submit, 16, 15, result.launch_id)
        for worker, _ in reconciler._startup_clears.values():
            worker.join(1)
        submit.assert_not_called()

    def test_delayed_automatic_attachment_does_not_recreate_renamed_remote_session(self):
        target = Target("ssh", "work", "dev")
        renamed = Target("ssh", "other", "dev")
        config.save_sessions([target])
        remote_sessions = {"work"}
        launched = []
        ensured = []

        def run(operation, target, command, **kwargs):
            with config.sessions_lock(blocking=False) as acquired:
                self.assertFalse(acquired)
            tokens = shlex.split(command[-1])
            if operation == "create" and "new-session" in tokens:
                ensured.append(target)
                if target.session in remote_sessions:
                    error = subprocess.CalledProcessError(1, command, stderr="duplicate session: work")
                    raise SystemExit("create ssh:dev:work failed: duplicate session: work") from error
                remote_sessions.add(target.session)
            elif operation == "rename":
                remote_sessions.remove(target.session)
                remote_sessions.add(tokens[-1])
            return ""

        with patch.object(cockpit, "current_target", return_value=target), \
             patch.object(cockpit, "startup_deadline", return_value=None), \
             patch.object(cockpit, "switch", side_effect=lambda target, command, **kwargs: launched.append((target, command() if callable(command) else command, kwargs["launch_id"]))), \
             patch.object(cockpit, "rename_target"), \
             patch.object(operations.sessions, "load_tmux_config_overlay", return_value=False), \
             patch.object(operations.sessions, "_run", side_effect=run):
            result = operations.perform(operations.Effect("switch", target, automatic=True))
            self.assertFalse(result.error)
            operations.rename(target, renamed.session)

        # Execute delayed remote commands against the renamed remote state.
        def attach(command):
            tokens = shlex.split(shlex.split(command)[-1])
            if "new-session" in tokens:
                remote_sessions.add(tokens[tokens.index("-s") + 1])
            self.assertIn("attach-session", tokens)
            session = tokens[tokens.index("-t") + 1].removeprefix("=")
            return session if session in remote_sessions else None

        self.assertIsNone(attach(launched[0][1]))
        self.assertEqual(len(launched), 2)
        self.assertEqual(launched[1][0], renamed)
        self.assertEqual(attach(launched[1][1]), renamed.session)
        self.assertNotEqual(launched[0][2], launched[1][2])
        self.assertEqual(launched[1][2], operations.launch_identity())
        self.assertEqual(remote_sessions, {"other"})
        self.assertEqual(ensured, [target])
        self.assertIn(target.format(), config.load_operations()["invalidated"])

    def test_rename_preparation_failure_retries_even_when_renamed_session_is_present(self):
        from mux15.discovery import SessionSnapshot, SourceSnapshot
        from mux15.sidebar import SessionReconciler
        from unittest.mock import Mock

        renamed = Target("local", "other")
        calls = []
        failure = OSError("preparation failed")

        def prepare(target, **kwargs):
            self.assertEqual(target, renamed)
            self.assertIn(f"set-option -t mux15 {cockpit.STARTUP_LAUNCH_OPTION} {operations.launch_identity()}", calls[0][-1])
            raise failure

        with patch.object(cockpit, "current_target", return_value=self.work), \
             patch.object(cockpit, "right_pane", return_value="%2"), \
             patch.object(cockpit.tmux, "tmux", side_effect=lambda *args, **kwargs: calls.append(args)), \
             patch.object(cockpit, "rename_target"), \
             patch.object(operations.sessions, "rename"), \
             patch.object(operations.sessions, "attach_command", side_effect=prepare):
            result = operations.perform(operations.Effect("rename", self.work, message="other"))

        self.assertEqual(result.error, "preparation failed")
        self.assertTrue(result.partial_success)
        self.assertEqual(config.load_sessions(), [renamed])
        self.assertIn(self.work.format(), config.load_operations()["invalidated"])
        marker = f"{renamed.format()}:{result.launch_id}"
        self.assertTrue(any(cockpit.ATTACHMENT_FAILURE_OPTION in str(call) and marker in str(call)
                            for call in calls))
        with patch.object(cockpit, "_option", return_value=marker), \
             patch.object(cockpit, "status_snapshot", return_value=cockpit.StatusSnapshot(renamed, None, None, True)), \
             patch.object(cockpit, "startup_deadline", return_value=None):
            launch, status, active, deadline = operations.sample_target()
        submit = Mock(return_value=True)
        data = SessionSnapshot(SourceSnapshot(True, (renamed,), frozenset()), {})
        reconciler = SessionReconciler()
        for now in (100, 200):
            reconciler.reconcile((renamed,), active or status.current_target, data, submit,
                                 now, deadline, launch, attachment_failed=status.attachment_failed)
        self.assertEqual(submit.call_args.args[0].kind, "switch")
        with patch.object(cockpit, "current_target", return_value=renamed), \
             patch.object(cockpit, "startup_deadline", return_value=None), \
             patch.object(operations.sessions, "ensure_created"), \
             patch.object(operations.sessions, "attach_command", return_value="attach"), \
             patch.object(cockpit, "switch") as switch:
            retry = operations.perform(submit.call_args.args[0])
        self.assertFalse(retry.error)
        switch.assert_called_once()

    def test_rename_probe_failure_prevents_mutation(self):
        state = config.load_operations()
        with patch.object(cockpit, "current_target", side_effect=OSError("probe failed")), \
             patch.object(operations.sessions, "rename") as rename, \
             patch.object(cockpit, "rename_target") as rename_target:
            result = operations.perform(operations.Effect("rename", self.work, message="other"))

        self.assertEqual(result.error, "probe failed")
        self.assertFalse(result.partial_success)
        self.assertEqual(config.load_sessions(), [self.work])
        self.assertEqual(config.load_operations(), state)
        rename.assert_not_called()
        rename_target.assert_not_called()

    def test_rename_marker_failure_still_invalidates_old_active_target(self):
        renamed = Target("local", "other")
        with patch.object(cockpit, "current_target", side_effect=[self.work, OSError("probe failed")]) as probe, \
             patch.object(operations.sessions, "rename") as rename, \
             patch.object(cockpit, "rename_target", side_effect=OSError("marker cleanup failed")):
            result = operations.perform(operations.Effect("rename", self.work, message="other"))

        self.assertEqual(result.error, "marker cleanup failed")
        self.assertTrue(result.partial_success)
        rename.assert_called_once_with(self.work, "other")
        probe.assert_called_once_with()
        self.assertEqual(config.load_sessions(), [renamed])
        self.assertIn(self.work.format(), config.load_operations()["invalidated"])
        with patch.object(cockpit, "current_target", return_value=self.work), \
             patch.object(operations.sessions, "ensure_created") as ensure:
            restore = operations.perform(operations.Effect("ensure_created", self.work, automatic=True))
        self.assertTrue(restore.stale_navigation)
        ensure.assert_not_called()

    def test_rename_back_allows_fresh_restoration_not_old_queued_work(self):
        queued = operations.capture(operations.Effect("ensure_created", self.work, automatic=True))
        with patch.object(cockpit, "current_target", return_value=None), \
             patch.object(cockpit, "rename_target"), \
             patch.object(operations.sessions, "rename"), \
             patch.object(operations.sessions, "ensure_created") as ensure:
            operations.rename(self.work, "other")
            operations.rename(Target("local", "other"), "work")
            self.assertTrue(operations.perform(queued).stale_navigation)
            current = operations.perform(operations.Effect("ensure_created", self.work, automatic=True))
        self.assertFalse(current.stale_navigation)
        self.assertFalse(current.error)
        ensure.assert_called_once_with(self.work)

    def test_create_cancelled_during_create_does_not_track_or_switch(self):
        target = Target("local", "new")
        closed = []
        with patch.object(operations.sessions, "create", side_effect=lambda _: closed.append(True)), \
             patch.object(config, "save_sessions", wraps=config.save_sessions) as save, \
             patch.object(cockpit, "switch") as switch:
            result = operations.perform(operations.Effect("create", target, navigation_current=lambda: not closed))
        self.assertTrue(result.stale_navigation)
        self.assertEqual(result.favorites, (self.work,))
        save.assert_not_called()
        switch.assert_not_called()
        self.assertEqual(config.load_sessions(), [self.work])

    def test_cancelled_remote_create_resets_only_its_own_restoring_placeholder(self):
        target = Target("ssh", "new", "dev")
        for cancel_in, superseded, resets in (
            ("restore", False, True), ("create", False, True), ("restore", True, False),
        ):
            with self.subTest(cancel_in=cancel_in, superseded=superseded):
                closed = []

                def step(name):
                    if name == cancel_in:
                        closed.append(True)
                        if superseded:
                            operations._advance(config.load_operations(), explicit=target)

                with patch.object(config, "load_session_restore", return_value=True), \
                     patch.object(operations.sessions, "restore_remote", side_effect=lambda _: step("restore")), \
                     patch.object(operations.sessions, "ensure_created", side_effect=lambda _: step("create")) as ensure, \
                     patch.object(cockpit, "switch_reconnecting") as placeholder, \
                     patch.object(cockpit, "reset_to_help") as reset, \
                     patch.object(cockpit, "switch") as switch:
                    result = operations.perform(operations.Effect("create", target, navigation_current=lambda: not closed))
                self.assertTrue(result.stale_navigation)
                placeholder.assert_called_once()
                self.assertEqual(ensure.called, cancel_in == "create")
                switch.assert_not_called()
                self.assertEqual([call.args for call in reset.call_args_list], [(target,)] if resets else [])
                self.assertEqual(config.load_sessions(), [self.work])

        for cancelled in (True, False):
            for error in (subprocess.TimeoutExpired("ssh", 1), errors.TransientError("busy")):
                for raise_errors in (True, False):
                    with self.subTest(cancelled=cancelled, error=error, raise_errors=raise_errors):
                        closed = []

                        def fail(_):
                            if cancelled:
                                closed.append(True)
                            raise error

                        with patch.object(config, "load_session_restore", return_value=True), \
                             patch.object(operations.sessions, "restore_remote", return_value=None), \
                             patch.object(operations.sessions, "ensure_created", side_effect=fail), \
                             patch.object(cockpit, "switch_reconnecting"), \
                             patch.object(cockpit, "reset_to_help") as reset, \
                             patch.object(cockpit, "current_target", side_effect=lambda: None if reset.called else target), \
                             patch.object(cockpit, "show_unavailable") as unavailable:
                            effect = operations.Effect("create", target, navigation_current=lambda: not closed)
                            if raise_errors:
                                with self.assertRaises(type(error)):
                                    operations.perform(effect, raise_errors=True)
                            else:
                                self.assertTrue(operations.perform(effect).error)
                        self.assertEqual([call.args for call in reset.call_args_list], [(target,)] if cancelled else [])
                        if not cancelled:
                            unavailable.assert_called_once_with(target, operations.effect_error(effect, error))
                        elif raise_errors:
                            unavailable.assert_not_called()

    def test_cancel_after_remote_create_attached_keeps_the_new_session(self):
        config.add_host("dev")
        target = Target("ssh", "new", "dev")
        closed = []
        with patch.object(config, "load_session_restore", return_value=True), \
             patch.object(operations.sessions, "restore_remote", return_value=None), \
             patch.object(operations.sessions, "ensure_created"), \
             patch.object(operations.sessions, "attach_command", return_value="attach"), \
             patch.object(cockpit, "switch_reconnecting") as placeholder, \
             patch.object(cockpit, "reset_to_help") as reset, \
             patch.object(cockpit, "switch", side_effect=lambda *_, **__: closed.append(True)) as switch:
            result = operations.perform(operations.Effect("create", target, navigation_current=lambda: not closed))
        self.assertFalse(result.stale_navigation)
        placeholder.assert_called_once()
        switch.assert_called_once()
        reset.assert_not_called()

    def test_cli_create_does_not_track(self):
        with patch.object(operations.sessions, "create"), patch.object(cockpit, "require_cockpit"), patch.object(cockpit, "switch"):
            operations.create_and_switch(Target("local", "new"))
        self.assertEqual(config.load_sessions(), [self.work])

    def test_cli_remote_create_does_not_track(self):
        target = Target("ssh", "new", "dev")
        with patch.object(config, "load_session_restore", return_value=True), \
             patch.object(operations.sessions, "restore_remote", return_value=operations.sessions.RestoreOutcome()), \
             patch.object(operations.sessions, "ensure_created") as ensure, \
             patch.object(operations.sessions, "attach_command", return_value="attach"), \
             patch.object(cockpit, "require_cockpit"), \
             patch.object(cockpit, "switch_reconnecting"), \
             patch.object(cockpit, "switch"):
            operations.create_and_switch(target)
        ensure.assert_called_once_with(target)
        self.assertEqual(config.load_sessions(), [self.work])

    def test_track_rejects_an_unconfigured_host(self):
        config.add_host("dev")
        with patch.object(operations.sessions, "ensure_created") as ensure, \
             self.assertRaisesRegex(SystemExit, "^Host not configured: prod$"):
            operations.track(Target("ssh", "new", "prod"))
        ensure.assert_not_called()
        self.assertEqual(config.load_sessions(), [self.work])

    def test_track_creates_and_appends_without_touching_the_right_pane(self):
        config.add_host("dev")
        launch = operations.launch_identity()
        for restore in (False, True):
            for target in (Target("local", f"new-{restore}"), Target("ssh", f"new-{restore}", "dev")):
                with self.subTest(target=target, restore=restore), \
                     patch.object(config, "load_session_restore", return_value=restore), \
                     patch.object(operations.sessions, "remote_state", return_value=operations.sessions.RemoteState()), \
                     patch.object(operations.sessions, "restore_remote", return_value=operations.sessions.RestoreOutcome()), \
                     patch.object(operations.sessions, "ensure_created") as ensure, \
                     patch.object(cockpit, "current_target", return_value=self.work), \
                     patch.object(cockpit, "show_reconnecting") as overlay, \
                     patch.object(cockpit, "switch") as switch:
                    operations.track(target)
                    operations.track(target)
                self.assertEqual(config.load_sessions().count(target), 1)
                self.assertEqual(config.load_sessions()[-1], target)
                ensure.assert_called_with(target)
                switch.assert_not_called()
                overlay.assert_not_called()
        # A new launch would discard the active attachment's failure and startup state.
        self.assertEqual(operations.launch_identity(), launch)

    def test_track_survives_navigation_elsewhere_during_remote_restore(self):
        config.add_host("dev")
        target = Target("ssh", "new", "dev")

        def navigate_away(_target):
            with config.sessions_lock():
                operations._advance(operations._state(), explicit=self.work)
            return operations.sessions.RestoreOutcome()

        with patch.object(config, "load_session_restore", return_value=True), \
             patch.object(operations.sessions, "restore_remote", side_effect=navigate_away), \
             patch.object(operations.sessions, "ensure_created") as ensure:
            operations.track(target)
        ensure.assert_called_once_with(target)
        self.assertEqual(config.load_sessions(), [self.work, target])

    def test_track_survives_navigation_to_the_same_target_during_remote_restore(self):
        config.add_host("dev")
        target = Target("ssh", "new", "dev")

        def navigate_to_target(_target):
            with config.sessions_lock():
                operations._advance(operations._state(), explicit=target)
            return operations.sessions.RestoreOutcome()

        with patch.object(config, "load_session_restore", return_value=True), \
             patch.object(operations.sessions, "restore_remote", side_effect=navigate_to_target), \
             patch.object(operations.sessions, "ensure_created") as ensure:
            operations.track(target)
        ensure.assert_called_once_with(target)
        self.assertEqual(config.load_sessions(), [self.work, target])

    def test_track_aborts_when_the_target_is_invalidated_during_remote_restore(self):
        config.add_host("dev")
        target = Target("ssh", "new", "dev")

        def invalidate(_target):
            with config.sessions_lock():
                operations._advance(operations._state(), invalidated=target)
            return operations.sessions.RestoreOutcome()

        with patch.object(config, "load_session_restore", return_value=True), \
             patch.object(operations.sessions, "restore_remote", side_effect=invalidate), \
             patch.object(operations.sessions, "ensure_created") as ensure, \
             self.assertRaisesRegex(SystemExit, "changed while it was being created"):
            operations.track(target)
        ensure.assert_not_called()
        self.assertEqual(config.load_sessions(), [self.work])

    def test_track_aborts_when_its_host_is_removed_during_remote_restore(self):
        config.add_host("dev")

        def remove_host(_target):
            operations.remove_host("dev")
            return operations.sessions.RestoreOutcome()

        with patch.object(config, "load_session_restore", return_value=True), \
             patch.object(cockpit, "current_target", return_value=None), \
             patch.object(operations.parking, "invalidate"), \
             patch.object(operations.sessions, "restore_remote", side_effect=remove_host), \
             patch.object(operations.sessions, "ensure_created") as ensure, \
             self.assertRaisesRegex(SystemExit, "^Host not configured: dev$"):
            operations.track(Target("ssh", "new", "dev"))
        ensure.assert_not_called()
        self.assertEqual(config.load_sessions(), [self.work])
        self.assertEqual(config.load_hosts(), [])

    def test_track_aborts_when_another_cockpit_removes_its_host_during_creation(self):
        config.add_host("dev")
        # Another cockpit holds its own sessions lock, so only the config lock is shared.
        with patch.object(operations.sessions, "ensure_created", side_effect=lambda _target: config.remove_host("dev")) as ensure, \
             self.assertRaisesRegex(SystemExit, "^Host not configured: dev$"):
            operations.track(Target("ssh", "new", "dev"))
        ensure.assert_called_once()
        self.assertEqual(config.load_sessions(), [self.work])

    def test_tracked_create_fails_when_its_host_is_removed_during_remote_restore(self):
        config.add_host("dev")

        def remove_host(_target):
            operations.remove_host("dev")
            return operations.sessions.RestoreOutcome()

        with patch.object(config, "load_session_restore", return_value=True), \
             patch.object(cockpit, "current_target", return_value=None), \
             patch.object(operations.sessions, "restore_remote", side_effect=remove_host), \
             patch.object(operations.sessions, "ensure_created"), \
             patch.object(cockpit, "switch_reconnecting"), \
             patch.object(cockpit, "switch") as switch:
            result = operations.perform(operations.Effect("create", Target("ssh", "new", "dev")))
        self.assertEqual(result.error, "Host not configured: dev")
        switch.assert_not_called()
        self.assertEqual(config.load_sessions(), [self.work])

    def test_track_aborts_when_navigation_follows_an_untrack_during_remote_restore(self):
        config.add_host("dev")
        target = Target("ssh", "new", "dev")

        def untrack_then_switch(_target):
            with config.sessions_lock():
                operations._advance(operations._state(), invalidated=target)
                operations._advance(operations._state(), explicit=target)
            return operations.sessions.RestoreOutcome()

        with patch.object(config, "load_session_restore", return_value=True), \
             patch.object(operations.sessions, "restore_remote", side_effect=untrack_then_switch), \
             patch.object(operations.sessions, "ensure_created") as ensure, \
             self.assertRaisesRegex(SystemExit, "changed while it was being created"):
            operations.track(target)
        ensure.assert_not_called()
        self.assertEqual(config.load_sessions(), [self.work])

    def test_track_does_not_cancel_a_concurrent_create_of_the_same_target(self):
        config.add_host("dev")
        target = Target("ssh", "new", "dev")
        restores = []

        def track_during_create(_target):
            restores.append(_target)
            if len(restores) == 1:
                operations.track(target)
            return operations.sessions.RestoreOutcome()

        with patch.object(config, "load_session_restore", return_value=True), \
             patch.object(operations.sessions, "remote_state", return_value=operations.sessions.RemoteState()), \
             patch.object(operations.sessions, "restore_remote", side_effect=track_during_create), \
             patch.object(operations.sessions, "ensure_created"), \
             patch.object(operations.sessions, "attach_command", return_value="attach"), \
             patch.object(cockpit, "switch_reconnecting"), \
             patch.object(cockpit, "switch") as switch:
            result = operations.perform(operations.Effect("create", target, track=False), raise_errors=True)
        self.assertEqual(len(restores), 2)
        self.assertFalse(result.stale_navigation)
        switch.assert_called_once()
        self.assertEqual(config.load_sessions(), [self.work, target])

    def test_track_allows_recreation_again_after_untrack(self):
        with patch.object(operations.sessions, "ensure_created"), \
             patch.object(cockpit, "current_target", return_value=None):
            operations.untrack(self.work)
            self.assertEqual(config.load_sessions(), [])
            operations.track(self.work)
            recreated = operations.perform(operations.Effect("ensure_created", self.work, automatic=True))
        self.assertFalse(recreated.stale_navigation)

    def test_track_does_not_undo_a_kill_that_follows_creation(self):
        perform = operations.perform

        def kill_after_creation(effect, *args, **kwargs):
            result = perform(effect, *args, **kwargs)
            perform(operations.Effect("kill", self.work), raise_errors=True)
            return result

        with patch.object(operations.sessions, "ensure_created"), \
             patch.object(operations.sessions, "kill"), \
             patch.object(cockpit, "current_target", return_value=None), \
             patch.object(cockpit, "reset_to_help", return_value=False), \
             patch.object(operations, "perform", side_effect=kill_after_creation):
            operations.track(self.work)
        self.assertNotIn(self.work, config.load_sessions())
        self.assertIn(self.work.format(), operations._state()["invalidated"])

    def test_failed_track_does_not_save_the_target(self):
        with patch.object(operations.sessions, "ensure_created", side_effect=SystemExit("create failed")), \
             self.assertRaisesRegex(SystemExit, "create failed"):
            operations.track(Target("local", "new"))
        self.assertEqual(config.load_sessions(), [self.work])

    def test_failed_track_of_the_active_target_keeps_the_right_pane(self):
        config.add_host("dev")
        target = Target("ssh", "new", "dev")
        with patch.object(config, "load_session_restore", return_value=True), \
             patch.object(operations.sessions, "restore_remote", return_value=operations.sessions.RestoreOutcome()), \
             patch.object(operations.sessions, "ensure_created", side_effect=SystemExit("create failed")), \
             patch.object(cockpit, "current_target", return_value=target), \
             patch.object(cockpit, "show_unavailable") as show_unavailable:
            with self.subTest("raised error"):
                with self.assertRaisesRegex(SystemExit, "create failed"):
                    operations.track(target)
                show_unavailable.assert_not_called()
            show_unavailable.reset_mock()
            with self.subTest("error result"):
                result = operations.perform(operations.Effect("ensure_created", target))
                self.assertEqual(result.error, "create failed")
                show_unavailable.assert_not_called()
        self.assertEqual(config.load_sessions(), [self.work])

    def test_move_places_the_target_in_the_requested_slot(self):
        a, b, c = targets = [Target("local", name) for name in "abc"]
        for target, slot, expected in ((a, 3, [b, c, a]), (c, 1, [c, a, b]), (a, 2, [b, a, c]), (b, 2, [a, b, c])):
            with self.subTest(target=target, slot=slot):
                config.save_sessions(targets)
                operations.move(target, slot)
                self.assertEqual(config.load_sessions(), expected)
        for slot in (0, 4):
            with self.subTest(slot=slot), self.assertRaisesRegex(SystemExit, "^Slot must be from 1 to 3$"):
                operations.move(a, slot)

    def test_move_resolves_the_slot_under_the_lock(self):
        a, b, c = [Target("local", name) for name in "abc"]
        config.save_sessions([a, b, c])
        sessions_lock = config.sessions_lock

        @contextmanager
        def lock_after_reorder(*, blocking=True):
            with sessions_lock(blocking=blocking) as acquired:
                config.save_sessions([a, c, b])
                yield acquired

        with patch.object(config, "sessions_lock", lock_after_reorder):
            operations.move(a, 2)
        self.assertEqual(config.load_sessions(), [c, a, b])

    def test_untrack_checks_membership_under_the_lock(self):
        sessions_lock = config.sessions_lock

        @contextmanager
        def lock_after_untrack(*, blocking=True):
            with sessions_lock(blocking=blocking) as acquired:
                config.save_sessions([])
                yield acquired

        with patch.object(config, "sessions_lock", lock_after_untrack), \
             patch.object(operations.cockpit, "current_target", return_value=self.work), \
             patch.object(operations.cockpit, "reset_to_help") as reset, \
             self.assertRaisesRegex(SystemExit, "^Session not tracked: local:work$"):
            operations.untrack(self.work)
        reset.assert_not_called()
        self.assertNotIn(self.work.format(), operations._state()["invalidated"])

    def test_untracked_targets_cannot_be_untracked_or_moved(self):
        other = Target("local", "other")
        for action in (lambda: operations.untrack(other), lambda: operations.move(other, 1)):
            with self.assertRaisesRegex(SystemExit, "^Session not tracked: local:other$"):
                action()
        self.assertEqual(config.load_sessions(), [self.work])

    def test_exact_window_and_pane_resolve_on_the_targets_own_host(self):
        for target in (self.work, Target("ssh", "work", "dev")):
            panes = (
                PaneTarget(Target("local", "decoy"), "@2", "%5", "/tmp/inner", session_id="$1"),
                PaneTarget(target, "@2", "%4", "/tmp/inner", session_id="$3"),
                PaneTarget(target, "@2", "%5", "/tmp/inner", session_id="$3"),
            )
            with self.subTest(target=target), \
                 patch.object(operations.discovery, "live_panes", return_value=panes) as live_panes, \
                 patch.object(operations.sessions, "validate_destination") as validate, \
                 patch.object(operations.sessions, "existing_pane_attach_command", return_value="pane") as pane_command, \
                 patch.object(operations.sessions, "window_attach_command", return_value="window") as window_command, \
                 patch.object(operations.parking, "candidate", return_value=False), \
                 patch.object(operations.sessions, "kill_agent") as kill_agent, \
                 patch.object(cockpit, "require_cockpit"), \
                 patch.object(cockpit, "switch") as switch:
                operations.switch_exact(target, pane_id="%5")
                pane_command.assert_called_once_with(panes[2])
                self.assertEqual(switch.call_args.args[:2], (target, "pane"))
                validate.assert_called_with(target, session_id="$3", socket_path="/tmp/inner", window_id="@2", pane_id="%5")
                operations.switch_exact(target, window_id="@2")
                window_command.assert_called_once_with(WindowTarget(target, "$3", "@2", "/tmp/inner"))
                self.assertEqual(switch.call_args.args[:2], (target, "window"))
                operations.kill_agent(target, "%5")
                kill_agent.assert_called_once_with(panes[2])
                with self.assertRaisesRegex(SystemExit, "^%9 not found in "):
                    operations.kill_agent(target, "%9")
                live_panes.assert_called_with(target)

    def test_exact_navigation_reports_an_unavailable_host(self):
        with patch.object(operations.discovery, "live_panes", side_effect=SystemExit("find ssh:dev:work timed out")), \
             self.assertRaisesRegex(SystemExit, "^find ssh:dev:work timed out$"):
            operations.switch_exact(Target("ssh", "work", "dev"), window_id="@1")
