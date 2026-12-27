import importlib
import json
import os
import subprocess
import tempfile
import unittest
from contextlib import contextmanager, redirect_stdout
from io import StringIO
from pathlib import Path
from unittest.mock import patch

import mux15.sessions as sessions
from mux15 import __version__, diagnostics
from mux15.__main__ import _tmux_socket_dir, main
from mux15.discovery import SessionSnapshot, SourceSnapshot
from mux15.names import Target
from mux15.workspace import Session, Workspace, workspace_to_json
from tests import disable_session_restore


def setUpModule():
    disable_session_restore()
    for name, value in (("_attach_features", "clipboard"), ("load_ssh_image_paste", False)):
        patcher = patch.object(sessions, name, return_value=value)
        patcher.start()
        unittest.addModuleCleanup(patcher.stop)


MAIN_MODULE = importlib.import_module("mux15.__main__")


class MainTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.environment = patch.dict(os.environ, MUX15_CONFIG_DIR=directory.name)
        self.environment.start()
        self.addCleanup(self.environment.stop)

    def tearDown(self):
        from mux15 import config, tmux

        config.set_server(None)
        tmux.set_server(None)

    def test_attachment_exit_callback_records_captured_state_without_tmux_queries(self):
        with (
            patch.object(MAIN_MODULE.diagnostics, "log") as log,
            patch.object(MAIN_MODULE.tmux, "tmux") as tmux_call,
        ):
            result = main([
                "-L", "work", "attachment-exited", "%2", "attachment-1", "42",
                "ssh:dev:work", "agent-1", "switch-1", "255", "", "1",
            ])
        self.assertEqual(result, 0)
        tmux_call.assert_not_called()
        log.assert_called_once_with(
            "attachment_exited", right_pane="%2", attachment_id="attachment-1",
            generation=42, target="ssh:dev:work", agent_id="agent-1",
            switch_id="switch-1", exit_status=255, exit_signal=None, expected_death="1",
            parent_run_id=None, intentional=True,
        )

    def test_attachment_exit_callback_preserves_dash_prefixed_agent_ids(self):
        for agent_id in ("-agent", "--help"):
            with self.subTest(agent_id=agent_id), patch.object(MAIN_MODULE.diagnostics, "log") as log:
                self.assertEqual(main([
                    "attachment-exited", "--parent-run-id", "old-run", "--",
                    "%2", "old-id", "123", "local:work", agent_id, "old-switch",
                    "0", "", "",
                ]), 0)
            self.assertEqual(log.call_args.args, ("attachment_exited",))
            self.assertEqual(log.call_args.kwargs["agent_id"], agent_id)
            self.assertEqual(log.call_args.kwargs["parent_run_id"], "old-run")

    def test_unknown_attachment_exit_keeps_generation_without_old_identity(self):
        with (
            patch.object(MAIN_MODULE.diagnostics, "log") as log,
            patch.object(MAIN_MODULE.tmux, "tmux") as command,
        ):
            self.assertEqual(main([
                "attachment-exited", "%2", "", "234", "", "", "", "0", "", "",
                "--parent-run-id", "",
            ]), 0)
        command.assert_not_called()
        fields = log.call_args.kwargs
        self.assertEqual(fields["generation"], 234)
        for field in ("attachment_id", "target", "agent_id", "switch_id", "parent_run_id"):
            self.assertIsNone(fields[field])
        self.assertFalse(fields["intentional"])

    def test_attachment_signal_callback_correlates_parent_and_unexpected_death(self):
        with patch.object(MAIN_MODULE.diagnostics, "log") as log:
            self.assertEqual(main([
                "-L", "work", "attachment-exited", "%2", "old-id", "123",
                "local:work", "", "old-switch", "", "TERM", "",
                "--parent-run-id", "old-run",
            ]), 0)
        self.assertEqual(log.call_args.kwargs["exit_signal"], 15)
        self.assertIsNone(log.call_args.kwargs["exit_status"])
        self.assertEqual(log.call_args.kwargs["parent_run_id"], "old-run")
        self.assertFalse(log.call_args.kwargs["intentional"])

    def test_cli_reports_and_audits_os_error_without_changing_message(self):
        error = FileNotFoundError(2, "No such file", "tmux")
        output = StringIO()
        with (
            patch.object(MAIN_MODULE, "main", side_effect=error),
            patch.object(MAIN_MODULE.diagnostics, "error") as audit,
            patch.object(MAIN_MODULE.sys, "stderr", output),
        ):
            self.assertEqual(MAIN_MODULE.run_cli([]), 1)
        self.assertEqual(output.getvalue(), "mux15: tmux: No such file\n")
        audit.assert_called_once_with(error, handling="reported", operation="cli")

    def test_successful_help_exit_is_not_reported_as_failure(self):
        error = SystemExit(0)
        with patch.object(MAIN_MODULE, "main", side_effect=error), patch.object(MAIN_MODULE.diagnostics, "log") as log, patch.object(MAIN_MODULE.diagnostics, "error") as audit:
            with self.assertRaises(SystemExit) as raised:
                MAIN_MODULE.run_cli([])
        self.assertIs(raised.exception, error)
        log.assert_called_once_with("cli_exit", outcome="completed", exit_code=0)
        audit.assert_not_called()

    def test_cli_audits_propagated_errors_without_replacing_them(self):
        for error in (SystemExit(2), RuntimeError("private detail")):
            with (
                self.subTest(error=type(error).__name__),
                patch.object(MAIN_MODULE, "main", side_effect=error),
                patch.object(MAIN_MODULE.diagnostics, "error") as audit,
                self.assertRaises(type(error)) as raised,
            ):
                MAIN_MODULE.run_cli([])
            self.assertIs(raised.exception, error)
            audit.assert_called_once_with(error, handling="propagate", operation="cli")

    def test_nonzero_server_probes_are_audited_without_output(self):
        failure = subprocess.CompletedProcess([], 7, "private stdout", "private stderr")
        with (
            patch.object(MAIN_MODULE, "_run_server_tmux", return_value=failure),
            patch.object(MAIN_MODULE.diagnostics, "error") as audit,
        ):
            self.assertIsNone(MAIN_MODULE._server_attached("work"))
        audit.assert_called_once_with(
            handling="fallback", operation="server_marker_probe", returncode=7, server="work",
        )

    def test_nonzero_client_probe_is_audited(self):
        verified = subprocess.CompletedProcess([], 0, "1\n", "")
        failure = subprocess.CompletedProcess([], 9, "private stdout", "private stderr")
        with (
            patch.object(MAIN_MODULE, "_run_server_tmux", side_effect=[verified, failure]),
            patch.object(MAIN_MODULE.diagnostics, "error") as audit,
        ):
            self.assertIsNone(MAIN_MODULE._server_attached("work"))
        audit.assert_called_once_with(
            handling="fallback", operation="server_clients_probe", returncode=9, server="work",
        )

    def test_tmux_passthrough_runs_on_the_target_host(self):
        remote = sessions.ssh_command("dev", sessions.shell_join(
            ("/opt/mux15/tmux", "-L", "mux15.inner", "send-keys", "-t", "%12", "make test", "Enter")), batch=True)
        self.assertIn("'make test'", remote[-1])
        cases = (
            (["--target", "ssh:dev:work", "send-keys", "-t", "%12", "make test", "Enter"], remote),
            (["--target", "here:work", "list-panes", "-a"], ("tmux", "-L", "mux15.inner", "list-panes", "-a")),
            (["-L", "mux15.inner", "ls"], ["tmux", "-L", "mux15.inner", "ls"]),
            (["--target"], None),
        )
        for arguments, expected in cases:
            with (
                self.subTest(arguments=arguments),
                patch.object(MAIN_MODULE.os, "execvpe", side_effect=SystemExit(0)) as execute,
                patch.object(sessions, "remote_tmux", return_value="/opt/mux15/tmux"),
                patch("mux15.tmux.tmux_executable", return_value="tmux"),
                self.assertRaises(SystemExit) as raised,
            ):
                main(["tmux", *arguments])
            if expected is None:
                execute.assert_not_called()
                self.assertIn("Usage: mux15 tmux --target", str(raised.exception))
            else:
                execute.assert_called_once()
                self.assertEqual(execute.call_args.args[:2], (expected[0], expected))

    def test_targeted_tmux_passthrough_rejects_socket_options(self):
        cases = (
            ("-L x ls", "always uses mux15.inner"),
            ("-Lx ls", "always uses mux15.inner"),
            ("-S /p ls", "always uses mux15.inner"),
            ("-S/p ls", "always uses mux15.inner"),
            ("-uLx ls", "always uses mux15.inner"),
            ("-c sh -S /p ls", "always uses mux15.inner"),
            ("-f /dev/null -L x ls", "always uses mux15.inner"),
            ("-Z -L x ls", "option -Z not recognized"),
            ("capture-pane -p -t %12 -S -100", None),
            ("-f /dev/null -T clipboard ls", None),
            ("-c -L ls", None),
            ("-- ls", None),
        )
        for arguments, error in cases:
            with (
                self.subTest(arguments=arguments),
                patch.object(MAIN_MODULE.os, "execvpe", side_effect=SystemExit(0)) as execute,
                patch("mux15.tmux.tmux_executable", return_value="tmux"),
                self.assertRaises(SystemExit) as raised,
            ):
                main(["tmux", "--target", "here:work", *arguments.split()])
            if error:
                execute.assert_not_called()
                self.assertIn(error, str(raised.exception))
            else:
                execute.assert_called_once()
                self.assertEqual(execute.call_args.args[1], ("tmux", "-L", "mux15.inner", *arguments.split()))

    def test_version_prints_without_configuring_or_starting_cockpit(self):
        output = StringIO()
        with (
            redirect_stdout(output),
            patch("mux15.__main__._configure_server") as configure_server,
            patch("mux15.__main__.cockpit.cockpit") as cockpit,
        ):
            self.assertEqual(main(["version"]), 0)

        self.assertEqual(output.getvalue(), f"{__version__}\n")
        configure_server.assert_not_called()
        cockpit.assert_not_called()

    def test_build_info_prints_without_configuring_or_starting_cockpit(self):
        stamped = {"commit": "abc", "date": "2026-01-02T03:04:05Z", "branch": "main", "release": True}
        cases = (
            (stamped, "abc", "2026-01-02T03:04:05Z", "main", "release"),
            (stamped | {"branch": "", "release": False}, "abc", "2026-01-02T03:04:05Z", "unknown", "dev"),
            ({}, "unknown", "unknown", "unknown", "dev"),
        )
        for info, commit, date, branch, build in cases:
            output = StringIO()
            with (
                self.subTest(info=info),
                redirect_stdout(output),
                patch("mux15.__main__.build_info.read", return_value=info),
                patch("mux15.__main__._configure_server") as configure_server,
                patch("mux15.__main__.cockpit.cockpit") as cockpit,
            ):
                self.assertEqual(main(["build-info"]), 0)
                self.assertEqual(output.getvalue(), (
                    f"version: {__version__}\ncommit:  {commit}\ndate:    {date}\n"
                    f"branch:  {branch}\nbuild:   {build}\n"
                ))
                configure_server.assert_not_called()
                cockpit.assert_not_called()

    def test_resurrect_dispatches_without_configuring_a_server(self):
        for action in ("restore", "save", "forget"):
            with (
                self.subTest(action=action),
                patch("mux15.__main__._configure_server") as configure_server,
                patch("mux15.__main__.resurrect.ensure_restored", return_value="restored") as restore,
                patch("mux15.__main__.resurrect.save", return_value="saved") as save,
                patch("mux15.__main__.resurrect.forget", return_value="kept") as forget,
            ):
                self.assertEqual(main(["resurrect", action]), 0)
            self.assertEqual(
                (restore.call_count, save.call_count, forget.call_count),
                (action == "restore", action == "save", action == "forget"),
            )
            configure_server.assert_not_called()

    def test_resurrect_passes_pane_contents_setting(self):
        for action, function in (("restore", "ensure_restored"), ("save", "save")):
            for extra, expected in (([], True), (["--no-pane-contents"], False)):
                with (
                    self.subTest(action=action, extra=extra),
                    patch(f"mux15.__main__.resurrect.{function}", return_value="saved") as call,
                ):
                    main(["resurrect", action, *extra])
                call.assert_called_once_with(pane_contents=expected)

    def test_resurrect_exits_nonzero_for_unsuccessful_outcomes(self):
        cases = [
            ("restore", "failed"), ("save", "busy"), ("save", "no_server"), ("save", "failed"), ("forget", "failed"),
        ]
        for action, outcome in cases:
            with (
                self.subTest(action=action, outcome=outcome),
                patch("mux15.__main__.resurrect.ensure_restored", return_value=outcome),
                patch("mux15.__main__.resurrect.save", return_value=outcome),
                patch("mux15.__main__.resurrect.forget", return_value=outcome),
            ):
                self.assertEqual(main(["resurrect", action]), 1)

    def test_socket_dir_matches_tmux_default_when_tmpdir_is_unset(self):
        with (
            patch.dict("mux15.__main__.os.environ", {"TMPDIR": "/wrong"}, clear=True),
            patch("mux15.__main__.os.getuid", return_value=1000),
        ):
            self.assertEqual(_tmux_socket_dir(), Path("/tmp/tmux-1000"))

    def test_global_server_option_configures_named_cockpit(self):
        with (
            patch("mux15.__main__.config.set_server", return_value="work") as set_config,
            patch("mux15.__main__.tmux.set_server") as set_tmux,
            patch("mux15.__main__.cockpit.cockpit", return_value=0) as cockpit,
        ):
            self.assertEqual(main(["-L", "work"]), 0)

        set_config.assert_called_once_with("work")
        set_tmux.assert_called_once_with("work")
        cockpit.assert_called_once_with()

    def test_sidebar_is_internal_command_and_accepts_named_server(self):
        with (
            patch("mux15.__main__.config.set_server", return_value="work") as set_config,
            patch("mux15.__main__.tmux.set_server") as set_tmux,
            patch("mux15.sidebar.main", return_value=0) as sidebar,
        ):
            self.assertEqual(main(["-L", "work", "sidebar"]), 0)

        set_config.assert_called_once_with("work")
        set_tmux.assert_called_once_with("work")
        sidebar.assert_called_once_with()

    def test_install_remote_dispatches_target(self):
        with patch("mux15.remote_install.main", return_value=0) as install:
            self.assertEqual(main(["install-remote", "dev", "work"]), 0)
        install.assert_called_once_with(Target("ssh", "work", "dev"))

    def test_install_remote_accepts_dash_prefixed_session_after_terminator(self):
        with patch("mux15.remote_install.main", return_value=0) as install:
            self.assertEqual(main(["install-remote", "--", "dev", "-V"]), 0)
        install.assert_called_once_with(Target("ssh", "-V", "dev"))

    def test_toggle_sidebar_dispatches_with_named_server(self):
        with patch("mux15.__main__.cockpit.toggle_sidebar", return_value=0) as toggle:
            self.assertEqual(main(["-L", "work", "toggle-sidebar"]), 0)
        toggle.assert_called_once_with()
        self.assertEqual(MAIN_MODULE.tmux.SERVER, "work")

    def test_focus_sidebar_defaults_to_sessions_and_accepts_all_actions(self):
        with patch("mux15.__main__.cockpit.focus_sidebar") as focus_sidebar:
            main(["focus-sidebar"])
            main(["focus-sidebar", "agents"])
            main(["focus-sidebar", "add"])
            main(["focus-sidebar", "remove"])
            main(["focus-sidebar", "kill"])
            main(["focus-sidebar", "alert"])
            main(["focus-sidebar", "previous_agent"])
            main(["focus-sidebar", "next_agent"])
            main(["focus-sidebar", "previous_session"])
            main(["focus-sidebar", "next_session"])

        self.assertEqual(
            focus_sidebar.call_args_list,
            [
                unittest.mock.call("sessions"),
                unittest.mock.call("agents"),
                unittest.mock.call("add"),
                unittest.mock.call("remove"),
                unittest.mock.call("kill"),
                unittest.mock.call("alert"),
                unittest.mock.call("previous_agent"),
                unittest.mock.call("next_agent"),
                unittest.mock.call("previous_session"),
                unittest.mock.call("next_session"),
            ],
        )

    def test_session_cycle_actions_accept_named_server(self):
        for action in ("previous_session", "next_session"):
            with self.subTest(action=action), patch(
                "mux15.__main__.cockpit.focus_sidebar", return_value=0
            ) as focus_sidebar:
                self.assertEqual(main(["-L", "work", "focus-sidebar", action]), 0)
                self.assertEqual(MAIN_MODULE.tmux.SERVER, "work")
                self.assertEqual(MAIN_MODULE.config.current_server(), "work")
                focus_sidebar.assert_called_once_with(action)

    def test_switch_session_uses_persisted_favorite_order(self):
        favorites = [
            Target("ssh", "alpha", "dev"),
            Target("local", "zeta"),
            Target("local", "alpha"),
        ]
        target = Target("local", "zeta")
        with (
            patch("mux15.config.load_sessions", return_value=favorites),
            patch("mux15.cockpit.right_pane", return_value="pane"),
            patch("mux15.operations.sessions.attach_command", return_value="attach") as attach_command,
            patch("mux15.__main__.cockpit.switch") as switch,
        ):
            main(["switch-session", "2"])

            prepare = switch.call_args.args[1]
            switch.assert_called_once_with(
                target, prepare, launch_id=MAIN_MODULE.operations.launch_identity(),
            )
            attach_command.assert_not_called()
            self.assertEqual(prepare(), "attach")

        attach_command.assert_called_once_with(target)

    def test_cli_navigation_holds_restoration_lock_through_launch(self):
        target = Target("local", "work")

        def assert_locked():
            with MAIN_MODULE.config.sessions_lock(blocking=False) as acquired:
                self.assertFalse(acquired)

        def attach(_target):
            assert_locked()
            return "attach"

        def launch(_target, prepare, **kwargs):
            assert_locked()
            self.assertEqual(prepare(), "attach")

        with (
            tempfile.TemporaryDirectory() as directory,
            patch.object(MAIN_MODULE.config, "config_dir", return_value=Path(directory)),
            patch.object(MAIN_MODULE.config, "load_sessions", return_value=[target]),
            patch.object(MAIN_MODULE.cockpit, "require_cockpit"),
            patch.object(MAIN_MODULE.operations.sessions, "attach_command", side_effect=attach),
            patch.object(MAIN_MODULE.cockpit, "switch", side_effect=launch),
        ):
            for args in (["switch", target.format()], ["switch-session", "1"]):
                with self.subTest(args=args):
                    self.assertEqual(main(args), 0)

    def test_switch_session_looks_up_updated_or_removed_slot_under_lock(self):
        old_target = Target("local", "old")
        new_target = Target("local", "new")
        sessions_lock = MAIN_MODULE.config.sessions_lock
        load_sessions = MAIN_MODULE.config.load_sessions

        for updated in ([new_target], []):
            with (
                self.subTest(updated=updated),
                tempfile.TemporaryDirectory() as directory,
                patch.object(MAIN_MODULE.config, "config_dir", return_value=Path(directory)),
            ):
                MAIN_MODULE.config.save_sessions([old_target])

                @contextmanager
                def lock_after_kill(*, blocking=True):
                    self.assertTrue(blocking)
                    with sessions_lock(blocking=blocking):
                        MAIN_MODULE.config.save_sessions(updated)
                        yield True

                def load_locked_sessions():
                    with sessions_lock(blocking=False) as acquired:
                        self.assertFalse(acquired)
                    return load_sessions()

                with (
                    patch.object(MAIN_MODULE.config, "sessions_lock", lock_after_kill),
                    patch.object(MAIN_MODULE.config, "load_sessions", side_effect=load_locked_sessions),
                    patch.object(MAIN_MODULE.cockpit, "require_cockpit"),
                    patch.object(MAIN_MODULE.cockpit, "switch") as switch,
                    patch.object(MAIN_MODULE.operations.sessions, "attach_command") as attach,
                ):
                    if updated:
                        self.assertEqual(main(["switch-session", "1"]), 0)
                        switch.assert_called_once()
                        self.assertEqual(switch.call_args.args[0], new_target)
                        switch.call_args.args[1]()
                        attach.assert_called_once_with(new_target)
                    else:
                        with self.assertRaisesRegex(SystemExit, "^No session in slot 1$"):
                            main(["switch-session", "1"])
                        switch.assert_not_called()
                        attach.assert_not_called()

    def test_switch_session_rejects_empty_slot_without_switching(self):
        with (
            patch("mux15.config.load_sessions", return_value=[Target("local", "work")]),
            patch("mux15.__main__.cockpit.switch") as switch,
        ):
            with self.assertRaisesRegex(SystemExit, "^No session in slot 2$"):
                main(["switch-session", "2"])

        switch.assert_not_called()

    def test_switch_session_rejects_slots_outside_one_to_nine(self):
        for slot in ("0", "10", "x"):
            with self.subTest(slot=slot), patch("mux15.__main__.cockpit.switch") as switch:
                with self.assertRaises(SystemExit):
                    main(["switch-session", slot])
                switch.assert_not_called()

    def test_switch_defers_attach_command_preparation_to_cockpit(self):
        target = Target("ssh", "work", "dev")
        with (
            patch("mux15.cockpit.right_pane", return_value="pane"),
            patch("mux15.operations.sessions.attach_command", return_value="attach") as attach_command,
            patch("mux15.__main__.cockpit.switch") as switch,
        ):
            main(["switch", target.format()])

            prepare = switch.call_args.args[1]
            switch.assert_called_once_with(
                target, prepare, launch_id=MAIN_MODULE.operations.launch_identity(),
            )
            attach_command.assert_not_called()
            self.assertEqual(prepare(), "attach")

        attach_command.assert_called_once_with(target)

    def test_switch_without_cockpit_fails_before_building_attach_command(self):
        with (
            patch("mux15.cockpit.right_pane", return_value=None),
            patch("mux15.operations.sessions.attach_command") as attach_command,
            patch("mux15.__main__.cockpit.switch") as switch,
        ):
            with self.assertRaisesRegex(SystemExit, "^No valid mux15"):
                main(["switch", "ssh:dev:work"])

        attach_command.assert_not_called()
        switch.assert_not_called()

    def test_kill_removes_target_from_persisted_sessions(self):
        target = Target("local", "work")
        other = Target("ssh", "other", "dev")
        for active in (False, True):
            with (
                self.subTest(active=active),
                patch("mux15.operations.sessions.kill") as kill,
                patch("mux15.config.load_sessions", return_value=[target, other]),
                patch("mux15.config.save_sessions") as save,
                patch("mux15.cockpit.current_target", return_value=target if active else other),
                patch("mux15.cockpit.set_expected_right_pane_death") as expect_death,
                patch("mux15.cockpit.resolve_expected_right_pane_death") as resolve_death,
                patch("mux15.cockpit.reset_to_help") as reset,
            ):
                self.assertEqual(main(["kill", target.format()]), 0)

                kill.assert_called_once_with(target)
                save.assert_called_once_with([other])
                if active:
                    expect_death.assert_called_once_with(target)
                    resolve_death.assert_called_once_with(target, True)
                    reset.assert_not_called()
                else:
                    expect_death.assert_not_called()
                    resolve_death.assert_not_called()
                    reset.assert_called_once_with(target)

    def test_kill_untracked_target_saves_unchanged_sessions(self):
        target = Target("local", "untracked")
        other = Target("local", "other")
        with (
            patch("mux15.operations.sessions.kill") as kill,
            patch("mux15.config.load_sessions", return_value=[other]),
            patch("mux15.config.save_sessions") as save,
            patch("mux15.cockpit.current_target", return_value=other),
            patch("mux15.cockpit.set_expected_right_pane_death") as expect_death,
            patch("mux15.cockpit.resolve_expected_right_pane_death") as resolve_death,
            patch("mux15.__main__.cockpit.reset_to_help") as reset,
        ):
            self.assertEqual(main(["kill", target.format()]), 0)

        kill.assert_called_once_with(target)
        save.assert_called_once_with([other])
        reset.assert_called_once_with(target)
        expect_death.assert_not_called()
        resolve_death.assert_not_called()

    def test_rename_tmux_then_replaces_tracked_target(self):
        target = Target("ssh", "old", "dev")
        renamed = Target("ssh", "new", "dev")
        other = Target("local", "other")
        for active in (False, True):
            with (
                self.subTest(active=active),
                patch("mux15.config.load_sessions", return_value=[target, other]),
                patch("mux15.operations.sessions.rename", return_value=renamed) as rename,
                patch("mux15.config.save_sessions") as save,
                patch("mux15.cockpit.current_target", return_value=target if active else other),
                patch("mux15.cockpit.rename_target") as rename_target,
                patch("mux15.cockpit.switch") as switch,
            ):
                self.assertEqual(main(["rename", target.format(), "new"]), 0)

                rename.assert_called_once_with(target, "new")
                save.assert_called_once_with([renamed, other])
                rename_target.assert_called_once_with(target, renamed)
                if active:
                    switch.assert_called_once()
                    self.assertEqual(switch.call_args.args[0], renamed)
                    self.assertTrue(callable(switch.call_args.args[1]))
                else:
                    switch.assert_not_called()

    def test_rename_rejects_untracked_target_without_touching_tmux(self):
        target = Target("local", "work")
        with (
            patch("mux15.config.load_sessions", return_value=[]),
            patch("mux15.operations.sessions.rename") as rename,
            patch("mux15.config.save_sessions") as replace,
        ):
            with self.assertRaisesRegex(SystemExit, r"^Session not tracked: local:work$"):
                main(["rename", target.format(), "new"])

        rename.assert_not_called()
        replace.assert_not_called()

    def test_invalid_session_mutations_leave_tracked_state_unchanged(self):
        from mux15 import config

        for kind, host in (("local", None), ("ssh", "dev.example")):
            target = Target(kind, "work.one", host)
            config.save_sessions([target])
            for name in ("", "new.name", "a:b", "a b", "a/b", "a\n", "café", "x" * 65):
                for command in ("create", "rename"):
                    args = (["rename", target.format(), name] if command == "rename" else
                            ["create", kind, *([host] if host else []), name])
                    with (
                        self.subTest(kind=kind, name=name, command=command),
                        patch("mux15.sessions.subprocess.run") as run,
                        patch("mux15.config.save_sessions") as save,
                        patch("mux15.config.save_operations") as save_operations,
                        patch("mux15.cockpit.switch") as switch,
                        self.assertRaisesRegex(SystemExit, "Invalid session"),
                    ):
                        main(args)
                    run.assert_not_called()
                    save.assert_not_called()
                    save_operations.assert_not_called()
                    switch.assert_not_called()
                    self.assertEqual(config.load_sessions(), [target])

    def test_failed_rename_does_not_replace_tracked_target(self):
        target = Target("local", "old")
        with (
            patch("mux15.config.load_sessions", return_value=[target]),
            patch("mux15.operations.sessions.rename", side_effect=SystemExit("rename failed")) as rename,
            patch("mux15.cockpit.current_target", return_value=target),
            patch("mux15.cockpit.rename_target") as rename_target,
            patch("mux15.cockpit.switch") as switch,
            patch("mux15.config.save_sessions") as replace,
        ):
            with self.assertRaisesRegex(SystemExit, "^rename failed$"):
                main(["rename", target.format(), "new"])

        rename.assert_called_once_with(target, "new")
        replace.assert_not_called()
        rename_target.assert_not_called()
        switch.assert_not_called()

    def test_create_ssh_rejects_option_like_hosts(self):
        for host in ("-V", "-F", "--help"):
            with self.subTest(host=host):
                with patch("mux15.operations.sessions.create") as create:
                    with self.assertRaisesRegex(SystemExit, rf"Invalid host: {host!r}"):
                        main(["create", "ssh", "--", host, "work"])
                    create.assert_not_called()

    def test_create_ssh_accepts_user_at_host(self):
        with (
            patch("mux15.operations.sessions.create", side_effect=SystemExit("stop")) as create,
            patch("mux15.cockpit.right_pane", return_value="pane"),
            patch("mux15.__main__.cockpit.switch"),
        ):
            with self.assertRaisesRegex(SystemExit, "stop"):
                main(["create", "ssh", "julien@example.com", "work"])

        create.assert_called_once_with(Target("ssh", "work", "julien@example.com"))

    def test_create_local_keeps_option_like_session_support(self):
        target = Target("local", "-V")
        with (
            patch("mux15.operations.sessions.create") as create,
            patch("mux15.cockpit.right_pane", return_value="pane"),
            patch("mux15.operations.sessions.attach_command", return_value="attach") as attach_command,
            patch("mux15.__main__.cockpit.switch") as switch,
        ):
            main(["create", "local", "--", "-V"])

            prepare = switch.call_args.args[1]
            switch.assert_called_once_with(
                target, prepare, launch_id=MAIN_MODULE.operations.launch_identity(),
            )
            attach_command.assert_not_called()
            self.assertEqual(prepare(), "attach")

        create.assert_called_once_with(target)
        attach_command.assert_called_once_with(target)

    def test_list_uses_session_snapshot_and_displays_local_errors(self):
        snapshot = SessionSnapshot(
            SourceSnapshot(False, (), frozenset(), "permission denied"),
            {
                "dev": SourceSnapshot(True, (Target("ssh", "work", "dev"),), frozenset()),
                "off": SourceSnapshot(False, (), frozenset(), "offline"),
            },
        )
        with patch("mux15.__main__.discover", return_value=snapshot), patch("builtins.print") as print_:
            main(["list"])

        self.assertEqual(
            [call.args[0] for call in print_.call_args_list],
            ["local unavailable: permission denied", "ssh:dev:work", "ssh:off unavailable: offline"],
        )

    def test_cockpit_commands_inside_a_session_are_handed_to_the_cockpit(self):
        for argv, server, forwarded in (
            (["track", "here:work"], "default", ["track", "here:work"]),
            (["-L", "work", "list", "--json"], "work", ["list", "--json"]),
            (["-Lwork", "create", "local", "--", "-V"], "work", ["create", "local", "--", "-V"]),
        ):
            with (
                self.subTest(argv=argv),
                patch.dict(os.environ, TMUX="/tmp/tmux-1000/mux15.inner,12,0"),
                patch.object(MAIN_MODULE.agent_requests, "submit", return_value=7) as submit,
            ):
                self.assertEqual(main(argv), 7)
                submit.assert_called_once_with(server, forwarded)

    def test_commands_run_directly_outside_a_session(self):
        # The sidebar runs forwarded commands with $TMUX naming its own outer server.
        for tmux in ("/tmp/tmux-1000/mux15@v1,12,0", "/tmp/tmux-1000/default,12,0", None):
            with (
                self.subTest(tmux=tmux),
                patch.dict(os.environ, {"TMUX": tmux} if tmux else {}),
                patch.object(MAIN_MODULE.agent_requests, "submit") as submit,
                patch.object(MAIN_MODULE.operations, "track") as track,
            ):
                self.assertEqual(main(["track", "here:work"]), 0)
                submit.assert_not_called()
                track.assert_called_once_with(Target("local", "work"))

    def test_commands_that_are_not_forwarded_run_inside_a_session(self):
        with (
            patch.dict(os.environ, TMUX="/tmp/tmux-1000/mux15.inner,12,0"),
            patch.object(MAIN_MODULE.agent_requests, "submit") as submit,
            redirect_stdout(StringIO()),
        ):
            self.assertEqual(main(["version"]), 0)
        submit.assert_not_called()

    def test_session_commands_dispatch_to_operations(self):
        work = Target("local", "work")
        cases = (
            (["track", "here:work"], "track", (work,), {}),
            (["untrack", "ssh:dev:work"], "untrack", (Target("ssh", "work", "dev"),), {}),
            (["move", "local:work", "2"], "move", (work, 2), {}),
            (["kill-agent", "local:work", "%4"], "kill_agent", (work, "%4"), {}),
            (["switch", "local:work", "--window", "@3"], "switch_exact", (work,), {"window_id": "@3", "pane_id": ""}),
            (["switch", "local:work", "--pane", "%4"], "switch_exact", (work,), {"window_id": "", "pane_id": "%4"}),
        )
        for argv, name, args, kwargs in cases:
            with self.subTest(argv=argv), patch.object(MAIN_MODULE.operations, name) as operation:
                self.assertEqual(main(argv), 0)
                operation.assert_called_once_with(*args, **kwargs)

    def test_switch_accepts_only_one_exact_destination(self):
        with patch.object(MAIN_MODULE.operations, "switch_exact") as switch, self.assertRaises(SystemExit):
            main(["switch", "local:work", "--window", "@3", "--pane", "%4"])
        switch.assert_not_called()

    def test_switch_rejects_an_empty_exact_destination(self):
        for flag in ("--window", "--pane"):
            with (
                self.subTest(flag=flag),
                patch.object(MAIN_MODULE.operations, "navigate") as navigate,
                patch.object(MAIN_MODULE.operations, "switch_exact") as switch,
            ):
                with self.assertRaises(SystemExit):
                    main(["switch", "local:work", flag, ""])
                navigate.assert_not_called()
                switch.assert_not_called()

    def test_host_commands_edit_and_list_configured_hosts(self):
        main(["host", "add", "dev"])
        main(["host", "add", "me@prod"])
        kept = Target("ssh", "work", "me@prod")
        MAIN_MODULE.config.save_sessions([Target("ssh", "work", "dev"), kept])
        with patch.object(MAIN_MODULE.cockpit, "current_target", return_value=None):
            main(["host", "remove", "dev"])
        self.assertEqual(MAIN_MODULE.config.load_sessions(), [kept])
        output = StringIO()
        with redirect_stdout(output):
            main(["host", "list"])
        self.assertEqual(output.getvalue(), "me@prod\n")

    def test_list_json_prints_the_public_format(self):
        published = workspace_to_json(Workspace((Session(Target("local", "work"), "$1", "/tmp/sock"),)))
        output = StringIO()
        with patch.object(MAIN_MODULE.runtime, "read_workspace", return_value=published), redirect_stdout(output):
            main(["list", "--json"])
        decoded = json.loads(output.getvalue())
        self.assertEqual(decoded["version"], 1)
        self.assertEqual([session["target"] for session in decoded["sessions"]], ["local:work"])

    def test_list_json_from_another_sidebar_version_asks_for_a_restart(self):
        with patch.object(MAIN_MODULE.runtime, "read_workspace", return_value='{"version":1}'), \
             self.assertRaisesRegex(SystemExit, "^Sidebar in cockpit work runs another mux15 version. Restart the cockpit.$"):
            main(["-L", "work", "list", "--json"])

    def test_list_json_without_a_sidebar_names_the_cockpit(self):
        # No server, and a server whose sidebar has not published yet.
        for result in ({"side_effect": subprocess.CalledProcessError(1, ["tmux"])}, {"return_value": ""}):
            with self.subTest(**result), patch.object(MAIN_MODULE.tmux, "out", **result), \
                 self.assertRaisesRegex(SystemExit, "^No running sidebar in cockpit work$"):
                main(["-L", "work", "list", "--json"])

    def test_list_servers_shows_only_verified_servers_and_attachment_state(self):
        with tempfile.TemporaryDirectory() as tempdir:
            socket_dir = Path(tempdir) / "tmux-1000"
            socket_dir.mkdir()
            for name in ("mux15@v1", "mux15@v1-personal", "mux15@v1-stale", "other"):
                (socket_dir / name).touch()

            def run(command, **kwargs):
                socket = command[2]
                if socket == "mux15@v1-stale":
                    return subprocess.CompletedProcess(command, 1, "", "stale socket")
                if command[3:6] == ["show-options", "-v", "-t"]:
                    return subprocess.CompletedProcess(command, 0, "1\n", "")
                clients = "client\n" if socket == "mux15@v1" else ""
                return subprocess.CompletedProcess(command, 0, clients, "")

            with (
                patch("mux15.__main__._tmux_socket_dir", return_value=socket_dir),
                patch("mux15.__main__.subprocess.run", side_effect=run),
                patch("builtins.print") as print_,
            ):
                main(["list-servers"])

        self.assertEqual(
            [call.args[0] for call in print_.call_args_list],
            ["default (attached)", "personal (detached)"],
        )

    def test_server_commands_use_configured_local_deadline(self):
        with (
            patch("mux15.__main__.config.load_timing", return_value=MAIN_MODULE.config.Timing(local_command_timeout=0.25)),
            patch("mux15.__main__.subprocess.run") as run,
        ):
            MAIN_MODULE._run_server_tmux("work", "list-clients")
            self.assertEqual(run.call_args.kwargs["timeout"], 0.25)

    def test_kill_server_requires_verified_mux15_server_and_uses_selected_socket(self):
        with (
            patch("mux15.__main__.config.load_timing", return_value=MAIN_MODULE.config.Timing()),
            patch("mux15.__main__._server_attached", return_value=False) as status,
            patch("mux15.__main__.subprocess.run", return_value=subprocess.CompletedProcess([], 0, "", "")) as run,
        ):
            main(["-L", "work", "kill-server"])

        status.assert_called_once_with("work")
        run.assert_called_once_with(
            [MAIN_MODULE.tmux.tmux_executable(), "-L", "mux15@v1-work", "kill-server"],
            text=True, capture_output=True, check=False, timeout=2,
        )

    def test_kill_server_refuses_missing_or_non_mux15_server(self):
        with patch("mux15.__main__._server_attached", return_value=None), patch("mux15.__main__.subprocess.run") as run:
            with self.assertRaisesRegex(SystemExit, "Not a running mux15 server: work"):
                main(["-L", "work", "kill-server"])

        run.assert_not_called()

    def test_failed_create_never_switches(self):
        with (
            patch("mux15.operations.sessions.create", side_effect=SystemExit("create failed")),
            patch("mux15.cockpit.right_pane", return_value="pane"),
            patch("mux15.__main__.cockpit.switch") as switch,
        ):
            with self.assertRaisesRegex(SystemExit, "create failed"):
                main(["create", "local", "work"])

        switch.assert_not_called()

    def test_create_flows_overlay_setting_into_session_commands(self):
        with (
            patch("mux15.sessions.load_tmux_config_overlay", return_value=False) as overlay,
            patch("mux15.tmux.tmux_executable", return_value="tmux"),
            patch("mux15.sessions.subprocess.run") as run,
            patch("mux15.cockpit.right_pane", return_value="pane"),
            patch("mux15.cockpit.switch") as switch,
        ):
            main(["create", "local", "work"])
            switch.assert_called_once()
            self.assertEqual(switch.call_args.args[0], Target("local", "work"))
            self.assertEqual(switch.call_args.kwargs, {"launch_id": MAIN_MODULE.operations.launch_identity()})
            command = switch.call_args.args[1]()

        overlay.assert_called_with()
        self.assertEqual(run.call_args.args[0], ("tmux", "-L", "mux15.inner", "new-session", "-d", "-s", "work"))
        self.assertEqual(command, "env -u TMUX tmux -L mux15.inner -T clipboard new-session -A -s work")

    def test_create_sources_packaged_overlay_when_enabled(self):
        with (
            patch("mux15.sessions.load_tmux_config_overlay", return_value=True),
            patch("mux15.tmux.tmux_executable", return_value="tmux"),
            patch("mux15.sessions.subprocess.run") as run,
            patch("mux15.cockpit.right_pane", return_value="pane"),
            patch("mux15.cockpit.switch") as switch,
        ):
            main(["create", "local", "work"])
            switch.assert_called_once()
            self.assertEqual(switch.call_args.args[0], Target("local", "work"))
            self.assertEqual(switch.call_args.kwargs, {"launch_id": MAIN_MODULE.operations.launch_identity()})
            command = switch.call_args.args[1]()

        self.assertEqual(run.call_args_list[0].args[0], ("tmux", "-L", "mux15.inner", "new-session", "-d", "-s", "work"))
        self.assertEqual(run.call_args_list[1].args[0], ("tmux", "-L", "mux15.inner", "source-file", str(sessions.OVERLAY_FILE)))
        self.assertIn("\\; source-file", command)


class MainDiagnosticsTest(unittest.TestCase):
    def setUp(self):
        diagnostics.close()
        tempdir = tempfile.TemporaryDirectory()
        self.addCleanup(tempdir.cleanup)
        self.log_path = Path(tempdir.name) / "main.jsonl"
        env = patch.dict(os.environ, {"MUX15_DEBUG_LOG": str(self.log_path)})
        env.start()
        self.addCleanup(env.stop)
        self.addCleanup(diagnostics.close)
        guard = patch.object(MAIN_MODULE.subprocess, "run", side_effect=AssertionError("unexpected subprocess"))
        guard.start()
        self.addCleanup(guard.stop)

    def records(self):
        diagnostics.flush()
        return [json.loads(line) for line in self.log_path.read_text().splitlines()]

    def assert_handled(self, operation, error_type=None, handling="fallback"):
        matches = [r for r in self.records() if r["event"] == "error" and r.get("operation") == operation]
        self.assertTrue(matches, operation)
        self.assertEqual(matches[-1]["handling"], handling)
        if error_type is not None:
            self.assertEqual(matches[-1]["error_type"], error_type)
        self.assertNotIn("PRIVATE_FAILURE", self.log_path.read_text())

    def test_missing_socket_directory_returns_empty_fallback(self):
        with patch.object(Path, "iterdir", side_effect=OSError("PRIVATE_FAILURE")):
            self.assertEqual(MAIN_MODULE.list_servers(), [])
        self.assert_handled("list_server_sockets", "OSError")

    def test_server_probe_exceptions_are_private_fallbacks(self):
        verified = subprocess.CompletedProcess([], 0, "1\n", "")
        for error in (OSError("PRIVATE_FAILURE"), subprocess.TimeoutExpired(["PRIVATE_FAILURE"], 1, output="PRIVATE_FAILURE", stderr="PRIVATE_FAILURE")):
            for stage in ("marker", "clients"):
                responses = [error] if stage == "marker" else [verified, error]
                with (
                    self.subTest(error=type(error).__name__, stage=stage),
                    patch.object(MAIN_MODULE, "_run_server_tmux", side_effect=responses),
                ):
                    self.assertIsNone(MAIN_MODULE._server_attached("work"))
                self.assert_handled("server_attached_probe", type(error).__name__)

    def test_unverified_markers_are_logged_without_leaking_output(self):
        unverified = subprocess.CompletedProcess([], 0, "PRIVATE_FAILURE", "PRIVATE_FAILURE")
        with patch.object(MAIN_MODULE, "_run_server_tmux", return_value=unverified) as run:
            self.assertIsNone(MAIN_MODULE._server_attached("work"))
        run.assert_called_once()
        events = [r["event"] for r in self.records()]
        self.assertIn("server_unverified", events)
        self.assertNotIn("PRIVATE_FAILURE", self.log_path.read_text())

    def test_nonzero_marker_and_client_results_omit_subprocess_output(self):
        verified = subprocess.CompletedProcess([], 0, "1\n", "")
        failure = subprocess.CompletedProcess(["PRIVATE_FAILURE"], 7, "PRIVATE_FAILURE", "PRIVATE_FAILURE")
        for responses, operation in (
            ([failure], "server_marker_probe"),
            ([verified, failure], "server_clients_probe"),
        ):
            with (
                self.subTest(operation=operation),
                patch.object(MAIN_MODULE, "_run_server_tmux", side_effect=responses),
            ):
                self.assertIsNone(MAIN_MODULE._server_attached("work"))
            self.assert_handled(operation)
            record = next(r for r in self.records() if r.get("operation") == operation)
            self.assertEqual(record["returncode"], 7)

    def test_invalid_socket_server_names_are_skipped_and_audited(self):
        with (
            patch.object(Path, "iterdir", return_value=iter([Path("mux15@v1-PRIVATE_FAILURE!")])),
            patch.object(MAIN_MODULE, "_server_attached") as probe,
        ):
            self.assertEqual(MAIN_MODULE.list_servers(), [])
        probe.assert_not_called()
        self.assert_handled("server_name_parse", "SystemExit", "ignored")

    def test_cli_reported_errors_flush_diagnostics_without_private_exception_payloads(self):
        errors = (
            subprocess.CalledProcessError(3, ["tmux", "PRIVATE_FAILURE"], output="PRIVATE_FAILURE stdout", stderr="PRIVATE_FAILURE stderr"),
            OSError(5, "PRIVATE_FAILURE", "/PRIVATE_FAILURE"),
            UnicodeDecodeError("utf-8", b"PRIVATE_FAILURE\xff", 15, 16, "PRIVATE_FAILURE"),
            subprocess.TimeoutExpired(["PRIVATE_FAILURE"], 1, output="PRIVATE_FAILURE", stderr="PRIVATE_FAILURE"),
            SystemExit("PRIVATE_FAILURE"),
        )
        for error in errors:
            output = StringIO()
            with (
                self.subTest(error=type(error).__name__),
                patch.object(MAIN_MODULE, "main", side_effect=error),
                patch.object(MAIN_MODULE.sys, "stderr", output),
                patch.object(diagnostics, "flush", wraps=diagnostics.flush) as flush,
            ):
                self.assertEqual(MAIN_MODULE.run_cli([]), 1)
            flush.assert_called_once_with()
            self.assertTrue(output.getvalue().startswith("mux15: "))
            self.assert_handled("cli", type(error).__name__, "reported")

    def test_cli_propagation_flushes_and_retains_original_exception_privately(self):
        for error in (SystemExit(2), RuntimeError("PRIVATE_FAILURE")):
            with (
                self.subTest(error=type(error).__name__),
                patch.object(MAIN_MODULE, "main", side_effect=error),
                patch.object(diagnostics, "flush", wraps=diagnostics.flush) as flush,
                self.assertRaises(type(error)) as raised,
            ):
                MAIN_MODULE.run_cli([])
            self.assertIs(raised.exception, error)
            flush.assert_called_once_with()
            self.assert_handled("cli", type(error).__name__, "propagate")


if __name__ == "__main__":
    unittest.main()
