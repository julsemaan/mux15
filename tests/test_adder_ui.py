import curses
from dataclasses import replace
from threading import Event
import time
import unittest
from unittest.mock import Mock, call, patch

from mux15 import adder_ui, config, operations, popup_ui, tui
from mux15.adder import Adder
from mux15.names import Target
from mux15.operations import EffectResult
from mux15.popup_ui import LIST_TOP
from mux15.sessions import MUX15_MISSING
from mux15.workspace import Host, Session
from tests.test_adder import adder_workspace
from tests.test_finder_ui import FakeWindow, frame_text


REAL_MOTION_TRACKING = popup_ui.motion_tracking  # setUp patches it


class AdderUITest(unittest.TestCase):
    def setUp(self):
        self.workspace = adder_workspace()
        self.effects = []
        for name, value in (("curs_set", 1), ("mousemask", (0, 0)),
                            ("get_escdelay", 1000), ("set_escdelay", None)):
            patcher = patch.object(curses, name, return_value=value)
            patcher.start()
            self.addCleanup(patcher.stop)
        for target, name in ((tui, "init_colors"), (config, "add_host"), (operations, "remove_host"),
                             (popup_ui, "motion_tracking")):
            patcher = patch.object(target, name)
            setattr(self, name, patcher.start())
            self.addCleanup(patcher.stop)
        self.perform = self.patch_perform(lambda effect: EffectResult(effect, ()))

    def patch_perform(self, behavior):
        def perform(effect, raise_errors=False):
            self.effects.append(effect)
            self.current_at_call = effect.navigation_current()
            return behavior(effect)
        patcher = patch.object(operations, "perform", side_effect=perform)
        self.addCleanup(patcher.stop)
        return patcher.start()

    def select(self, query, key):
        """Keys that type query and then move the selection to key."""
        adder = Adder(self.workspace)
        adder.set_query(query)
        index = [row.key for row in adder.rows].index(key)
        return list(query) + [curses.KEY_UP] * len(adder.rows) + [curses.KEY_DOWN] * index

    def run_ui(self, keys, size=(20, 80), bindings=config.DEFAULT_SIDEBAR_KEYBINDINGS):
        window = FakeWindow(list(keys) + [-1] * 1000, size)
        return adder_ui.run(window, self.workspace, keys=bindings), window

    def test_render_shows_tree_reasons_tracked_and_hints(self):
        result, window = self.run_ui(["\x03"])
        self.assertFalse(result)
        text = frame_text(window.frames[0])
        for expected in ("localhost", "main @localhost", "deploy @dev-box", " tracked", "down: auth failed",
                         "add host", "Tab", "Ctrl-D", "remove host", "Search hosts and sessions"):
            self.assertIn(expected, text)

    def test_scrollbar_drags_and_clicks_the_list(self):
        bar = 78  # width - 2

        def thumb_rows(frame):
            return [y - LIST_TOP for y, x, text, _ in frame[0] if x == bar and text == "█"]

        def run(events):
            events = iter(events)
            with patch.object(curses, "getmouse", side_effect=lambda: next(events)), \
                    patch.object(tui, "ascii_mode", return_value=False):
                return self.run_ui([curses.KEY_MOUSE] * 3 + ["\x03"], size=(9, 80))

        bottom = LIST_TOP + 3  # capacity is 4 rows
        _, window = run([(0, bar, LIST_TOP, 0, curses.BUTTON1_PRESSED),
                         (0, 10, bottom + 5, 0, curses.REPORT_MOUSE_POSITION),
                         (0, 10, bottom, 0, curses.BUTTON1_RELEASED)])
        self.assertEqual(thumb_rows(window.frames[0]), [0])
        self.assertEqual(thumb_rows(window.frames[-1]), [3])
        self.assertIn("add host", frame_text(window.frames[-1]))
        self.assertEqual(self.motion_tracking.call_args_list, [call(True, buttons_only=True), call(False)])

        # tmux drops a release outside the popup; the next wheel must still scroll.
        _, window = run([(0, bar, LIST_TOP, 0, curses.BUTTON1_PRESSED),
                         (0, 10, bottom, 0, curses.BUTTON5_PRESSED),
                         (0, 10, bottom, 0, curses.BUTTON5_PRESSED)])
        self.assertEqual([thumb_rows(frame) for frame in window.frames[1:4]], [[0], [2], [3]])

        _, window = run([(0, bar, bottom, 0, curses.BUTTON1_CLICKED),
                         (0, bar, LIST_TOP, 0, curses.BUTTON1_CLICKED),
                         (0, bar, bottom, 0, curses.BUTTON1_CLICKED)])
        self.assertEqual([thumb_rows(frame) for frame in window.frames[1:4]], [[3], [0], [3]])

        # A click on the bar after a lost release scrolls too, and so does a double click.
        _, window = run([(0, bar, LIST_TOP, 0, curses.BUTTON1_PRESSED),
                         (0, bar, bottom, 0, curses.BUTTON1_CLICKED),
                         (0, bar, LIST_TOP, 0, curses.BUTTON1_DOUBLE_CLICKED)])
        self.assertEqual([thumb_rows(frame) for frame in window.frames[1:4]], [[0], [3], [0]])
        self.assertEqual(self.effects, [])  # Scrollbar clicks never activate a row

    def test_live_update_follows_only_a_changed_selection(self):
        hosts = tuple(replace(host, sessions=tuple(name for name in host.sessions if name != "deploy"))
                      for host in self.workspace.hosts)
        without_deploy = adder_workspace(sessions=(), hosts=hosts)

        def last_frames(keys):
            """Send keys, then drop deploy; return the frames before and after the update."""
            updates = iter([None] * (len(keys) + 1) + [without_deploy])
            window = FakeWindow(keys + [-1, "\x03"], (9, 80))  # 4 list rows
            with patch.object(curses, "getmouse", return_value=(0, 10, LIST_TOP, 0, curses.BUTTON5_PRESSED)):
                adder_ui.run(window, self.workspace, read_workspace=lambda: next(updates))
            return [frame_text(frame) for frame in window.frames[-2:]]

        # deploy was selected, so the selection falls back to main, which was scrolled away.
        before, after = last_frames([curses.KEY_DOWN] * 4)
        self.assertIn("deploy @dev-box", before)
        self.assertNotIn("main @localhost", before)
        self.assertIn("main @localhost", after)
        # main stays selected, so the wheel position is kept.
        before, after = last_frames([curses.KEY_MOUSE])
        self.assertNotIn("main @localhost", before)
        self.assertNotIn("main @localhost", after)
        self.assertNotIn("deploy @dev-box", after)

    def test_enter_on_each_row_kind_produces_its_effect(self):
        cases = [
            ("main", "add_switch", Target("local", "main"), ""),
            ("deploy", "switch", Target("ssh", "deploy", "dev-box"), ""),
            ("zzz", "create", Target("local", "zzz"), ""),
            ("zzz bare", "create", Target("ssh", "zzz", "bare"), MUX15_MISSING),
        ]
        for query, kind, target, message in cases:
            with self.subTest(query=query):
                self.effects.clear()
                result, _ = self.run_ui(list(query) + ["\n"])
                self.assertTrue(result)
                effect = self.effects[0]
                self.assertEqual((effect.kind, effect.target, effect.message), (kind, target, message))
                self.assertTrue(self.current_at_call)

    def test_error_keeps_popup_open(self):
        self.perform.side_effect = lambda effect, raise_errors=False: EffectResult(effect, (), "boom")
        result, window = self.run_ui(list("main") + ["\n"] + [-1] * 50 + ["\x03"])
        self.assertFalse(result)
        self.assertTrue(any("boom" in frame_text(frame) for frame in window.frames))

    def test_footer_names_the_enter_action(self):
        _, window = self.run_ui(["\x03"])
        self.assertIn(" Enter  Track and open main on localhost", frame_text(window.frames[0]))
        # Enter does something else in a menu, a field or a y/N prompt, and nothing on a host without sessions.
        _, window = self.run_menu("main @localhost", [])
        self.assertNotIn("open main on localhost", frame_text(window.frames[1]))
        _, window = self.run_ui([curses.KEY_DOWN] * 50 + ["\n", "\x03"])
        self.assertNotIn("Add host", frame_text(window.frames[-1]))
        _, window = self.run_ui(self.select("dev", ("dev-box",)) + ["\x04", "\x03"])
        self.assertNotIn("Collapse dev-box", frame_text(window.frames[-1]))
        _, window = self.run_ui(self.select("pending", ("pending",)) + ["\x03"])
        self.assertNotIn(" Enter  ", frame_text(window.frames[-1]))

    def test_status_names_the_running_action(self):
        def fail(effect):
            time.sleep(0.05)  # Leave time for a frame with the spinner
            raise SystemExit("boom")

        self.perform = self.patch_perform(fail)
        settle = lambda: (time.sleep(0.2), -1)[1]  # noqa: E731
        for query, verb in (("feat-x", "Creating"), ("main", "Opening"), ("deploy", "Opening")):
            with self.subTest(query=query):
                _, window = self.run_ui(list(query) + ["\n", settle, -1, "\x03"])
                self.assertIn(f"{verb} ", frame_text(window.frames[len(query) + 1]))
                self.assertIn(f"{verb} failed: boom", frame_text(window.frames[-1]))

    def test_transient_error_is_retried(self):
        calls = iter([popup_ui.TransientError("connection lost"), None])

        def flaky(effect):
            error = next(calls)
            if error:
                raise error
            return EffectResult(effect, ())

        self.perform = self.patch_perform(flaky)
        timing = config.Timing(retry_initial_delay=0.01, retry_max_delay=0.01)
        with patch.object(config, "load_timing", return_value=timing):
            result, _ = self.run_ui(list("main") + ["\n"])
        self.assertTrue(result)
        self.assertEqual(len(self.effects), 2)
        self.assertEqual(self.perform.call_args.kwargs, {"raise_errors": True})

    def test_ctrl_c_during_add_cancels_and_waits_for_worker(self):
        started, release = Event(), Event()

        def slow(effect, raise_errors=False):
            started.set()
            release.wait(2)
            stale = not effect.navigation_current()
            return EffectResult(effect, (), stale_navigation=stale)

        self.perform.side_effect = slow

        def ctrl_c():
            started.wait(2)
            return "\x03"

        def let_go():
            release.set()
            return -1

        window = FakeWindow(list("main") + ["\n", ctrl_c, let_go] + [-1] * 1000)
        self.assertFalse(adder_ui.run(window, self.workspace))
        self.assertTrue(any("Cancelling…" in frame_text(frame) for frame in window.frames))

    def test_unavailable_host_shows_reason(self):
        _, window = self.run_ui(self.select("pending", ("pending",)) + ["\n", "\x03"])
        self.assertTrue(frame_text(window.frames[-1]).endswith("pending: connecting…"))
        self.perform.assert_not_called()

    def test_enter_or_menu_authenticates_host_in_the_popup_terminal(self):
        calls = Mock()
        for authenticated, status in ((True, "down: authenticated, reconnecting…"), (False, "down: auth failed")):
            calls.authenticate.return_value = authenticated
            with patch.object(curses, "endwin", calls.endwin), \
                    patch.object(adder_ui.sessions, "authenticate", calls.authenticate):
                for run in (lambda: self.run_ui(self.select("down", ("down",)) + ["\n", "\x03"]),
                            lambda: self.run_menu("down: auth failed", ["\n"])):
                    with self.subTest(authenticated=authenticated):
                        calls.reset_mock()
                        result, window = run()
                        self.assertFalse(result)
                        # curses must leave the terminal before ssh prompts in it.
                        self.assertEqual(calls.mock_calls, [call.endwin(), call.authenticate("down")])
                        self.assertTrue(frame_text(window.frames[-1]).endswith(status))
        self.perform.assert_not_called()

    def test_ctrl_d_removes_host_only_after_yes(self):
        self.run_ui(self.select("down", ("down",)) + ["\x04", "n", "\x03"])
        self.remove_host.assert_not_called()
        _, window = self.run_ui(self.select("down", ("down",)) + ["\x04", "y", "\x03"])
        self.remove_host.assert_called_once_with("down")
        self.assertTrue(any("remove host down? y/N" in frame_text(frame) for frame in window.frames))
        # Removing a host forgets its tracked sessions, so the prompt says so.
        _, window = self.run_ui(self.select("dev", ("dev-box",)) + ["\x04", "\x03"])
        self.assertTrue(any("remove host dev-box and untrack 1 session? y/N" in frame_text(frame) for frame in window.frames))
        # Localhost cannot be removed.
        _, window = self.run_ui([curses.KEY_UP] * 5 + ["\x04", "y", "\x03"])
        self.remove_host.assert_called_once()
        self.assertIn("localhost can't be removed", frame_text(window.frames[-2]))
        # A previous error must not hide the confirmation prompt.
        _, window = self.run_ui(self.select("pending", ("pending",)) + ["\n", "\x04", "\x03"])
        self.assertTrue(any("remove host pending? y/N" in frame_text(frame) for frame in window.frames))

    def test_remove_prompt_shortens_only_the_host_in_a_narrow_popup(self):
        host = "h" * 53
        self.workspace = adder_workspace(
            sessions=tuple(Session(Target("ssh", name, host), "$1", "/remote") for name in ("one", "two")),
            hosts=(Host(host, True, True, None, ("one", "two")),))
        _, window = self.run_ui(self.select("", (host,)) + ["\x04", "\x03"], size=(20, 62))
        writes = {y: text for y, x, text, _ in window.frames[-1][0] if y == 19}
        self.assertRegex(writes[19], r"^remove host h+(…|\.\.\.) and untrack 2 sessions\? y/N$")
        self.assertIn(host, frame_text(window.frames[-1]))  # The host row still shows the full name

    def test_host_field_saves_valid_host_and_reports_invalid(self):
        to_add_host = [curses.KEY_DOWN] * 50 + ["\n"]
        _, window = self.run_ui(to_add_host + list("me@new") + ["\n", "\x03"])
        self.add_host.assert_called_once_with("me@new")
        self.assertIn("Host: ", frame_text(window.frames[-3]))
        self.assertIn("> ", frame_text(window.frames[-1]))
        self.add_host.side_effect = SystemExit("Invalid host: 'bad host'")
        _, window = self.run_ui(to_add_host + list("bad host") + ["\n", "\x03"])
        self.assertIn("Invalid host", frame_text(window.frames[-1]))
        # Enter on an empty field returns to the list.
        self.add_host.reset_mock()
        _, window = self.run_ui(to_add_host + ["\n", "\x03"])
        self.add_host.assert_not_called()
        self.assertIn("Search hosts", frame_text(window.frames[-1]))

    def test_mouse_click_selects_toggles_and_activates(self):
        # Row 0 is localhost; its disclosure arrow sits at column 0. Row 1 is main.
        clicks = iter([(0, 0, LIST_TOP, 0, curses.BUTTON1_CLICKED),
                       (0, 0, LIST_TOP, 0, curses.BUTTON1_CLICKED),
                       (0, 10, LIST_TOP + 1, 0, curses.BUTTON1_CLICKED)])
        with patch.object(curses, "getmouse", side_effect=lambda: next(clicks)):
            result, window = self.run_ui([curses.KEY_MOUSE] * 3)
        self.assertTrue(result)
        self.assertEqual(self.effects[0].target, Target("local", "main"))
        self.assertNotIn("main @localhost", frame_text(window.frames[1]))

    def test_right_click_menu_offers_row_actions(self):
        def right_click(y):
            return (0, 0, y, 0, curses.BUTTON3_PRESSED)

        def left_click(y):
            return (0, 2, y, 0, curses.BUTTON1_CLICKED)

        def run(events, keys, query=""):
            events = iter(events)
            with patch.object(curses, "getmouse", side_effect=lambda: next(events)):
                return self.run_ui(list(query) + keys + ["\x03"])

        # Session row: Esc closes the menu, Enter runs its action. The menu box starts below the click.
        _, window = run([right_click(LIST_TOP + 1)], [curses.KEY_MOUSE, "\x1b"])
        self.assertIn("Track and open", frame_text(window.frames[1]))
        self.assertIn("main@localhost", frame_text(window.frames[1]))
        self.assertNotIn("main@localhost", frame_text(window.frames[2]))  # Menu title; the footer names the action
        self.perform.assert_not_called()
        result, _ = run([right_click(LIST_TOP + 1)], [curses.KEY_MOUSE, "\n"])
        self.assertTrue(result)
        self.assertEqual((self.effects[0].kind, self.effects[0].target), ("add_switch", Target("local", "main")))
        # Localhost: clicking Collapse hides its sessions; there is no Remove host.
        _, window = run([right_click(LIST_TOP), left_click(LIST_TOP + 2)], [curses.KEY_MOUSE] * 2)
        self.assertIn("Collapse", frame_text(window.frames[1]))
        self.assertNotIn("Remove host", frame_text(window.frames[1]))
        self.assertNotIn("main @localhost", frame_text(window.frames[2]))
        # Remote host: Remove host asks y/N like Ctrl-D.
        adder = Adder(self.workspace)
        adder.set_query("down")
        y = LIST_TOP + [row.key for row in adder.rows].index(("down",))
        run([right_click(y)], [curses.KEY_MOUSE, curses.KEY_DOWN, "\n", "y"], query="down")
        self.remove_host.assert_called_once_with("down")

    def run_menu(self, row_label, keys, mouse=(), **kwargs):
        """Right-click the row labelled row_label, then send keys; wait for any effect before Ctrl-C."""
        rows = Adder(self.workspace).rows
        y = LIST_TOP + [row.label for row in rows].index(row_label)
        events = iter([(0, 0, y, 0, curses.BUTTON3_PRESSED), *mouse])
        settle = lambda: (time.sleep(0.2), -1)[1]  # noqa: E731
        with patch.object(curses, "getmouse", side_effect=lambda: next(events)):
            return self.run_ui([curses.KEY_MOUSE] + keys + [settle, -1, "\x03"], **kwargs)

    def test_session_menu_matches_sidebar_and_kills_with_its_key(self):
        _, window = self.run_menu("deploy @dev-box", ["x"])
        menu = frame_text(window.frames[1])
        for expected in ("deploy@dev-box", "Switch", "Rename", "(e)", "Kill", "(x)", "╭"):
            self.assertIn(expected, menu)
        self.assertEqual((self.effects[0].kind, self.effects[0].target), ("kill", Target("ssh", "deploy", "dev-box")))
        # Kill keeps the popup open and reports what happened.
        self.assertTrue(frame_text(window.frames[-1]).endswith("killed deploy@dev-box"))
        # Untracked sessions can be killed but not renamed.
        _, window = self.run_menu("main @localhost", ["\x1b"])
        self.assertNotIn("Rename", frame_text(window.frames[1]))
        self.assertIn("Kill", frame_text(window.frames[1]))

    def test_q_closes_the_menu_unless_an_item_uses_it(self):
        _, window = self.run_menu("deploy @dev-box", ["q"])
        self.assertIn("(x)", frame_text(window.frames[1]))
        self.assertNotIn("(x)", frame_text(window.frames[2]))
        self.assertEqual(self.effects, [])
        self.run_menu("deploy @dev-box", ["q"], bindings={**config.DEFAULT_SIDEBAR_KEYBINDINGS, "kill": "q"})
        self.assertEqual([effect.kind for effect in self.effects], ["kill"])

    def test_menu_rename_edits_name_and_rejects_conflicts(self):
        rename = [curses.KEY_DOWN, "\n"]  # Second item; the field starts with the current name.
        _, window = self.run_menu("deploy @dev-box", rename + ["\x15"] + list("fix-login") + ["\n"])
        self.assertTrue(any("Name: deploy" in frame_text(frame) for frame in window.frames))
        self.assertIn("Session already exists on this host", frame_text(window.frames[-1]))
        self.perform.assert_not_called()
        _, window = self.run_menu("deploy @dev-box", rename + ["\x15"] + list("ship") + ["\n"])
        effect = self.effects[0]
        self.assertEqual((effect.kind, effect.target, effect.message), ("rename", Target("ssh", "deploy", "dev-box"), "ship"))
        self.assertTrue(frame_text(window.frames[-1]).endswith("renamed deploy@dev-box to ship"))
        # Esc leaves the field without renaming.
        self.effects.clear()
        _, window = self.run_menu("deploy @dev-box", rename + ["\x1b"])
        self.assertIn("Search hosts and sessions", frame_text(window.frames[-1]))
        self.assertEqual(self.effects, [])

    def test_hover_moves_the_highlight_like_tmux(self):
        # deploy is the 6th row; its menu opens below it: border, Switch, Rename, Kill.
        rename_y = LIST_TOP + 5 + 3
        hover = [(0, 3, rename_y, 0, curses.REPORT_MOUSE_POSITION), (0, 40, rename_y, 0, curses.REPORT_MOUSE_POSITION),
                 (0, 3, rename_y, 0, curses.REPORT_MOUSE_POSITION)]
        _, window = self.run_menu("deploy @dev-box", [curses.KEY_MOUSE] * 3 + ["\n"], hover)

        def highlighted(frame):
            return [text.strip() for _, _, text, attr in frame[0] if attr == popup_ui.Popup.selection_attr()
                    and text.strip() in ("Switch", "Rename       (e)", "Kill         (x)")]

        self.assertEqual(highlighted(window.frames[1]), ["Switch"])
        self.assertEqual(highlighted(window.frames[2]), ["Rename       (e)"])
        self.assertEqual(highlighted(window.frames[3]), [])  # Pointer left the menu
        self.assertIn("Name: deploy", frame_text(window.frames[-1]))  # Enter ran the hovered item
        self.assertEqual(self.motion_tracking.call_args_list, [call(True), call(False)])

    def test_motion_tracking_off_keeps_click_reports(self):
        with patch.object(popup_ui.os, "write") as write, patch.object(popup_ui.sys.stdout, "fileno", return_value=1):
            REAL_MOTION_TRACKING(True)
            REAL_MOTION_TRACKING(False)
        self.assertEqual([c.args[1] for c in write.call_args_list], [b"\033[?1003h", b"\033[?1000h"])

    def test_host_menu_item_keys(self):
        _, window = self.run_menu("localhost", ["\t"])
        self.assertIn("(Tab)", frame_text(window.frames[1]))
        self.assertNotIn("main @localhost", frame_text(window.frames[-1]))
        self.run_menu("down: auth failed", ["\x04", "y"])
        self.remove_host.assert_called_once_with("down")

    def test_add_host_row_menu_opens(self):
        _, window = self.run_menu("add host", ["\x1b"])
        self.assertIn("╭", frame_text(window.frames[1]))
        self.assertIn("Add host", frame_text(window.frames[1]))

    def test_escape_does_nothing(self):
        result, _ = self.run_ui(["\x1b", "\x03"])
        self.assertFalse(result)
        self.perform.assert_not_called()

    def test_main_maps_result_to_exit_status(self):
        with patch.object(adder_ui.runtime, "WorkspaceReader"), patch.object(adder_ui.locale, "setlocale"), \
                patch.object(adder_ui.curses, "wrapper", return_value=True):
            self.assertEqual(adder_ui.main(), 0)
        with patch.object(adder_ui.runtime, "WorkspaceReader"), patch.object(adder_ui.locale, "setlocale"), \
                patch.object(adder_ui.curses, "wrapper", return_value=False):
            self.assertEqual(adder_ui.main(), 130)


if __name__ == "__main__":
    unittest.main()
