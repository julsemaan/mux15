"""Finder popup only. Discovery and navigation belong to the caller."""

from __future__ import annotations

from collections.abc import Callable
import curses
from datetime import datetime
import locale
import json
from queue import Empty, SimpleQueue
from threading import Thread
import time

from . import operations, parking, runtime, sessions, tmux, tui
from .errors import TransientError  # noqa: F401  re-exported for callers
from .finder import FILTER_CATEGORIES, SCOPES, Finder, Row
from .names import Target, WindowTarget
from .popup_ui import LIST_TOP, Popup, clicked, read_mouse, retry as _retry, terminal
from .workspace import Identity, Workspace

FINDER_SCOPE_OPTION = "@mux15_finder_scope"
UNAVAILABLE = "Unavailable"
Commit = Callable[[Callable[[], bool]], None]
FINDER_FILTERS_OPTION = "@mux15_finder_filters"


def _load_filters(value: str) -> frozenset[str]:
    try:
        data = json.loads(value)
    except (ValueError, TypeError):
        return frozenset()
    if (not isinstance(data, dict) or not isinstance(data.get("categories"), list)
            or any(not isinstance(category, str) or category not in FILTER_CATEGORIES
                   for category in data["categories"])):
        return frozenset()
    return frozenset(data["categories"])


class _Popup(Popup):
    def __init__(self, screen, workspace: Workspace):
        super().__init__(screen)
        self.finder = Finder(workspace)
        self.opening: Identity | None = None
        self.opening_target: Target | None = None
        self.results: SimpleQueue[tuple[Commit | None, SystemExit | Exception | None]] = SimpleQueue()
        self.tabs: list[tuple[int, int, str]] = []
        self.filters_x = 0
        self.filters_open = False
        self.filter_index = 0
        self.filter_scroll = 0

    def toggle_filter(self) -> None:
        categories = set(self.finder.categories)
        if self.filter_index == len(FILTER_CATEGORIES):
            categories.clear()
        else:
            categories.symmetric_difference_update({FILTER_CATEGORIES[self.filter_index]})
        self.finder.set_filters(categories)
        self.follow_selection = True

    def follow_filter(self) -> None:
        self.filter_scroll = min(self.filter_scroll, self.filter_index)
        self.filter_scroll = max(self.filter_scroll, self.filter_index - max(1, self.capacity) + 1)

    @property
    def text(self) -> str:
        return self.finder.query

    def set_text(self, text: str) -> None:
        self.finder.set_query(text)
        self.follow_selection = True

    def render(self) -> None:
        self.measure()
        rows = self.finder.rows
        selected = self.finder.selected_row
        self.follow(len(rows), rows.index(selected) if selected in rows else None)
        self.screen.erase()
        selection_attr = self.selection_attr()
        self.render_text_line("> ", "Search sessions, windows, agents")
        self.tabs = []
        x = 0
        for scope in SCOPES:
            label = f"[{scope}] "
            end = x + tui.cell_width(label)
            self.put(1, x, label, selection_attr if scope == self.finder.scope else tui.color("hints"))
            self.tabs.append((x, min(end, self.width - 1), scope))
            x = end
        # The filter summary shares the scope row and opens the filter list when clicked.
        filters = [category for category in FILTER_CATEGORIES if category in self.finder.categories]
        self.filters_x = x + 1
        self.put(1, self.filters_x, "Filters: " + (", ".join(filters) or "none"),
                 selection_attr if self.filters_open else tui.color("hints"))
        hints = ([("Up/Down", "select"), ("Space", "toggle"), ("Enter", "back")] if self.filters_open
                 else [("Ctrl-T", "scope"), ("Ctrl-F", "filters"), ("Tab", "expand"), ("Enter", "open")])
        self.render_hints(hints + [("Ctrl-C", "cancel")])
        if self.filters_open:
            labels = [(f"{category} · {self.finder.category_counts[category]}",
                       category in self.finder.categories) for category in FILTER_CATEGORIES]
            labels += [("Clear filters", None)]
            self.filter_scroll = max(0, min(self.filter_scroll, max(0, len(labels) - self.capacity)))
            for index in range(self.filter_scroll, min(len(labels), self.filter_scroll + self.capacity)):
                label, checked = labels[index]
                prefix = "" if checked is None else ("[x] " if checked else "[ ] ")
                attr = selection_attr if index == self.filter_index else 0
                if checked is None and index != self.filter_index:
                    attr = tui.color("create") | curses.A_BOLD
                self.put(LIST_TOP + index - self.filter_scroll, 0, prefix + label, attr)
        now = time.time()
        self.disclosures = {}
        visible_rows = [] if self.filters_open else rows[self.scroll:self.scroll + self.capacity]
        for index, row in enumerate(visible_rows, self.scroll):
            y = LIST_TOP + index - self.scroll
            selected = row.key == self.finder.selected
            attr = selection_attr if selected else 0
            if not row.available and not selected:
                attr = tui.color("unavailable") | curses.A_DIM
            x = self.render_disclosure(y, index, row.depth, row.has_children, row.expanded, attr)
            x += self.put(y, x, "* " if row.current else "  ", attr if selected else attr | tui.color("active"))
            if row.agent is not None:
                x += self.put(y, x, tui.status_icon(row.agent.state, now) + " ",
                              attr if selected else attr | tui.status_attr(row.agent.state))
            x = self.render_label(y, x, row.label, row.highlights, attr)
            if row.agent is not None and row.agent.activity_timestamp is not None:
                timestamp = row.agent.activity_timestamp
                elapsed = (datetime.now(timestamp.tzinfo) - timestamp).total_seconds()
                x += self.put(y, x, " " + tui.format_duration(elapsed), attr | curses.A_DIM)
            if (row.kind == "session" and row.session.bell) or (row.agent is not None and row.agent.alert):
                x += self.put(y, x, f" {tui.icons()['alert']}", attr if selected else attr | tui.color("danger"))
            if not row.available:
                x += self.put(y, x, " " + tui.icons()["unavailable"], attr)
            if selected:
                # Extend the selection bar across the row, like the sidebar.
                self.put(y, x, " " * max(0, self.width - x - 1), attr)
        if not self.filters_open:
            self.render_scrollbar(len(rows))
        if not self.filters_open and not rows and self.capacity:
            self.put(LIST_TOP, 0, "Loading..." if self.finder.workspace.loading else "No destinations", tui.color("hints"))
        status = self.error
        if not status:
            if self.opening:
                status = "Opening " + tui.spinner_frame(now)
                if self.retrying:
                    status += "  retrying: " + self.retrying
            elif self.finder.unavailable:
                status = UNAVAILABLE
            elif self.finder.workspace.loading:
                status = "Loading..."
            elif not rows:
                status = "No destinations"
        self.render_footer(self.finder.selected_path, status)
        self.finish_render()

    def open(self, prepare_open: Callable[[Row], Commit]) -> None:
        if self.opening is not None:
            return
        row = self.finder.selected_row
        if row is None or not row.available:
            self.error = UNAVAILABLE
            return
        self.error = ""
        self.opening = row.key
        self.opening_target = row.session.target
        self.retrying = ""

        def worker() -> None:
            try:
                commit = _retry(self, lambda: prepare_open(row))
            except (SystemExit, Exception) as exc:
                self.results.put((None, exc))
            else:
                self.results.put((commit, None))

        Thread(target=worker, name="mux15-finder-open", daemon=True).start()

    def mouse(self, prepare_open: Callable[[Row], Commit]) -> None:
        event = read_mouse()
        if event is None:
            return
        x, y, buttons = event
        if self.filters_open:
            if buttons & getattr(curses, "BUTTON4_PRESSED", 0):
                self.filter_scroll = max(0, self.filter_scroll - 3)
            elif buttons & getattr(curses, "BUTTON5_PRESSED", 0):
                self.filter_scroll += 3
            elif clicked(buttons):
                if LIST_TOP <= y < LIST_TOP + self.capacity and 0 <= x < self.width - 1:
                    index = self.filter_scroll + y - LIST_TOP
                    if index < len(FILTER_CATEGORIES) + 1:
                        self.filter_index = index
                        self.toggle_filter()
            return
        if self.scrollbar_mouse(x, y, buttons) or self.wheel(buttons):
            return
        if clicked(buttons):
            if y == 1 and self.filters_x <= x < self.width - 1:
                self.filters_open = True
                self.follow_filter()
            elif y == 1:
                for start, end, scope in self.tabs:
                    if start <= x < end:
                        self.finder.set_scope(scope)
                        self.follow_selection = True
                        break
            elif LIST_TOP <= y < LIST_TOP + self.capacity:
                index = self.scroll + y - LIST_TOP
                if index < len(self.finder.rows) and 0 <= x < self.width - 1:
                    row = self.finder.rows[index]
                    self.finder.select(row.key)
                    self.follow_selection = True
                    disclosure = self.disclosures.get(y)
                    if disclosure and x == disclosure[0]:
                        self.finder.toggle(row.key)
                    else:
                        self.open(prepare_open)

    def key(self, key, prepare_open: Callable[[Row], Commit]) -> bool:
        if key == "\x03":
            return False
        if self.filters_open:
            if key in ("\n", "\r", curses.KEY_ENTER):
                if self.filter_index == len(FILTER_CATEGORIES):
                    self.toggle_filter()
                self.filters_open = False
                self.follow_selection = True
            elif key in (curses.KEY_UP, curses.KEY_DOWN):
                self.filter_index = max(0, min(len(FILTER_CATEGORIES),
                                             self.filter_index + (-1 if key == curses.KEY_UP else 1)))
                self.follow_filter()
            elif key == " ":
                self.toggle_filter()
            elif key == curses.KEY_MOUSE:
                self.mouse(prepare_open)
            elif key == curses.KEY_RESIZE:
                self.height, self.width = self.screen.getmaxyx()
                self.capacity = max(0, self.height - LIST_TOP - 2)
                self.follow_filter()
            return True
        if key == "\x06":
            self.filters_open = True
            self.follow_filter()
        elif key == curses.KEY_MOUSE:
            self.mouse(prepare_open)
        elif key in ("\n", "\r", curses.KEY_ENTER):
            self.open(prepare_open)
        elif key == curses.KEY_RESIZE:
            self.follow_selection = True
        elif key in (curses.KEY_UP, curses.KEY_DOWN):
            self.finder.move(-1 if key == curses.KEY_UP else 1)
            self.follow_selection = True
        elif key == "\t":
            self.finder.toggle()
            self.follow_selection = True
        elif key == "\x14":
            self.finder.cycle_scope()
            self.follow_selection = True
        else:
            self.edit(key)
        return True


def run(
    stdscr,
    workspace: Workspace,
    *,
    read_workspace: Callable[[], Workspace | None] | None = None,
    prepare_open: Callable[[Row], Commit],
) -> bool:
    """Run without discovery I/O. read_workspace must consume updates nonblockingly.

    prepare_open runs in the background and must not navigate, focus, or use
    curses. Its commit runs in a worker only while the original destination is
    available, and receives a cancellation check to call before publication.
    """
    scope = tmux.out("show-options", "-qv", "-t", tmux.SESSION, FINDER_SCOPE_OPTION)
    filters = tmux.out("show-options", "-qv", "-t", tmux.SESSION, FINDER_FILTERS_OPTION)
    popup = _Popup(stdscr, workspace)
    popup.finder.set_filters(_load_filters(filters))
    if scope in SCOPES:
        popup.finder.set_scope(scope)
    pending = None
    committing = False

    def commit_worker(commit: Commit) -> None:
        try:
            _retry(popup, lambda: commit(popup.closed.is_set))
        except (SystemExit, Exception) as exc:
            popup.results.put((None, exc))
        else:
            popup.results.put((None, None))

    try:
        with terminal(stdscr):
            while True:
                if read_workspace is not None:
                    update = read_workspace()
                    if update is not None:
                        popup.finder.update(update)
                if pending is None:
                    try:
                        pending = popup.results.get_nowait()
                    except Empty:
                        pass
                popup.render()
                stdscr.timeout(0 if pending is not None else 50)
                try:
                    key = stdscr.get_wch()
                except curses.error:
                    key = -1
                except KeyboardInterrupt:
                    return False
                if key != -1:
                    if not popup.key(key, prepare_open):
                        return False
                    continue
                if pending is None:
                    continue
                # A ready result must not overtake queued edits or cancellation.
                commit, error = pending
                pending = None
                if committing and error is None:
                    return True
                destination = popup.finder.destination(popup.opening)
                if error is None and (destination is None or not destination.available):
                    popup.error = UNAVAILABLE
                elif error is None:
                    committing = True
                    Thread(target=commit_worker, args=(commit,), name="mux15-finder-commit", daemon=True).start()
                    continue
                else:
                    reason = operations.effect_error(operations.Effect("switch", popup.opening_target), error)
                    popup.error = "Open failed: " + (reason or type(error).__name__)
                popup.opening = None
                popup.retrying = ""
                committing = False
    finally:
        popup.closed.set()
        tmux.tmux("set-option", "-t", tmux.SESSION, FINDER_SCOPE_OPTION, popup.finder.scope, capture=True)
        filters = json.dumps({"categories": sorted(popup.finder.categories)})
        tmux.tmux("set-option", "-t", tmux.SESSION, FINDER_FILTERS_OPTION, filters, capture=True)


def _window_target(row: Row) -> WindowTarget:
    return WindowTarget(row.session.target, row.session.session_id,
                        row.window.window_id, row.session.socket_path)


def _prepare_destination(row: Row, current_workspace: Callable[[], Workspace]) -> Commit:
    """Validate an existing destination without changing either workspace's focus."""
    def prepare():
        if row.agent is not None:
            return sessions.existing_pane_attach_command(row.agent.pane_target)
        if row.window is not None:
            return sessions.window_attach_command(_window_target(row))
        return sessions.existing_attach_command(row.session.target, row.session.session_id, row.session.socket_path)

    command = prepare if parking.candidate(row.session.target) else prepare()

    def commit(cancelled: Callable[[], bool] | None = None) -> None:
        # Refresh display metadata too, so a rename during preparation does not
        # install an obsolete current-target marker in the existing sidebar.
        latest = Finder(current_workspace()).destination(row.key)
        if latest is None or not latest.available:
            raise SystemExit(UNAVAILABLE)
        identity = dict(session_id=row.session.session_id, socket_path=row.session.socket_path,
                        window_id=row.window.window_id if row.window else "")
        if latest.agent is not None:
            operations.navigate(latest.agent.pane_target, attach_command=command, agent_id=latest.agent.agent_id,
                                blocking=False, cancelled=cancelled, **identity)
        else:
            operations.navigate(latest.session.target, attach_command=command, blocking=False, cancelled=cancelled, **identity)

    return commit


def main() -> int:
    locale.setlocale(locale.LC_ALL, "")
    reader = runtime.WorkspaceReader()
    try:
        selected = curses.wrapper(run, reader.current, read_workspace=reader.read,
                                  prepare_open=lambda row: _prepare_destination(row, lambda: reader.current))
        return 0 if selected else 130
    except KeyboardInterrupt:
        return 130
    finally:
        reader.close()
