"""Add session popup: pick or create a session on any host, and manage hosts."""

from __future__ import annotations

from collections.abc import Callable
import curses
import locale
from queue import Empty, SimpleQueue
from threading import Thread
import time

from . import config, operations, runtime, tui
from .adder import Adder, Row
from .operations import Effect, EffectResult
from .popup_ui import LIST_TOP, Popup, clicked, read_mouse, retry, right_clicked, terminal
from .sessions import MUX15_MISSING
from .workspace import HOST_RULE, NAME_RULE, Workspace

HINTS = [("Tab", "expand"), ("Enter", "add"), ("Ctrl-D", "remove host"), ("Ctrl-C", "cancel")]
HOST_HINTS = [("Enter", "save host"), ("Ctrl-C", "cancel")]
ENTER = ("\n", "\r", curses.KEY_ENTER)


class _Popup(Popup):
    def __init__(self, screen, workspace: Workspace):
        super().__init__(screen)
        self.adder = Adder(workspace)
        self.host_field: str | None = None  # Set while typing a new host instead of a query
        self.removing: str | None = None  # Host waiting for y/N
        self.adding = False
        self.cancelling = False
        self.results: SimpleQueue[EffectResult | BaseException] = SimpleQueue()

    @property
    def text(self) -> str:
        return self.adder.query if self.host_field is None else self.host_field

    def set_text(self, text: str) -> None:
        if self.host_field is None:
            self.adder.set_query(text)
            self.follow_selection = True
        else:
            self.host_field = text

    def status(self) -> str:
        if self.error:
            return self.error
        if self.cancelling:
            return "Cancelling…"
        if self.adding:
            return "Adding " + tui.spinner_frame(time.time()) + ("  retrying: " + self.retrying if self.retrying else "")
        if self.removing is not None:
            return f"remove host {self.removing}? y/N"
        row = self.adder.selected_row
        if row is not None and not row.available:
            return f"{row.host.label}: {row.host.status}"
        return "Loading..." if self.adder.workspace.loading else ""

    def render(self) -> None:
        self.measure()
        rows = self.adder.rows
        selected = self.adder.selected_row
        self.follow(len(rows), rows.index(selected) if selected in rows else None)
        self.screen.erase()
        selection_attr = self.selection_attr()
        if self.host_field is None:
            self.render_text_line("> ", "Search hosts and sessions, or type a new name")
            self.put(1, 0, "New session names: " + NAME_RULE, tui.color("hints"))
            self.render_hints(HINTS)
        else:
            self.render_text_line("Host: ", "user@host or alias")
            self.put(1, 0, HOST_RULE, tui.color("hints"))
            self.render_hints(HOST_HINTS)
        self.disclosures = {}
        for index, row in enumerate(rows[self.scroll:self.scroll + self.capacity], self.scroll):
            y = LIST_TOP + index - self.scroll
            is_selected = row.key == self.adder.selected
            attr = selection_attr if is_selected else 0
            if not row.available and not is_selected:
                attr = tui.color("unavailable") | curses.A_DIM
            x = self.render_disclosure(y, index, row.depth, row.has_children, row.expanded, attr)
            if row.kind in ("create", "add_host"):
                x += self.put(y, x, tui.icons()["create"] + " ",
                              attr if is_selected else tui.color("create") | curses.A_BOLD)
            x = self.render_label(y, x, row.label, row.highlights, attr)
            if row.tracked:
                x += self.put(y, x, " tracked", attr | curses.A_DIM if is_selected else tui.color("hints"))
            if not row.available:
                x += self.put(y, x, " " + tui.icons()["unavailable"], attr)
            if is_selected:
                self.put(y, x, " " * max(0, self.width - x - 1), attr)
        self.render_footer(selected.path if selected else "", self.status())
        self.render_menu()
        self.finish_render()

    def start(self, kind: str, row: Row, message: str = "") -> None:
        self.adding = True
        self.retrying = ""
        # perform() checks this before saving anything, so Ctrl-C can still cancel.
        effect = Effect(kind, row.target, message=message, navigation_current=lambda: not self.closed.is_set())

        def worker() -> None:
            try:
                self.results.put(retry(self, lambda: operations.perform(effect)))
            except (SystemExit, Exception) as error:
                self.results.put(error)

        Thread(target=worker, name="mux15-adder", daemon=True).start()

    def activate(self, row: Row | None) -> None:
        if row is None:
            return
        self.error = ""
        if row.kind == "add_host":
            self.host_field = ""
            self.cursor = self.query_start = 0
        elif row.kind == "host":
            if row.has_children:
                self.adder.toggle(row.key)
                self.follow_selection = True
            elif not row.available:
                self.error = f"{row.host.label}: {row.host.status}"
        elif row.kind == "session":
            self.start("switch" if row.tracked else "add_switch", row)
        else:
            self.start("create", row, MUX15_MISSING if row.host.status == MUX15_MISSING else "")

    def ask_remove(self, row: Row) -> None:
        if row.host.name:
            self.removing = row.host.name
        else:
            self.error = "localhost can't be removed"

    def menu_items(self, row: Row) -> list[tuple[str, Callable[[], None]]]:
        """The same actions the keyboard offers for this row."""
        if row.kind == "session":
            return [("Switch" if row.tracked else "Track and open", lambda: self.activate(row))]
        if row.kind == "host":
            items = [("Collapse" if row.expanded else "Expand", lambda: self.adder.toggle(row.key))] if row.has_children else []
            if row.host.name:
                items.append(("Remove host", lambda: self.ask_remove(row)))
            return items
        return [("Create" if row.kind == "create" else "Add host", lambda: self.activate(row))]

    def save_host(self) -> None:
        host = self.host_field.strip()
        if host:
            try:
                config.add_host(host)
            except SystemExit as error:
                self.error = str(error)
                return
        self.host_field = None
        self.error = ""
        self.cursor = len(self.adder.query)

    def confirm_remove(self, key) -> None:
        host, self.removing = self.removing, None
        if key not in ("y", "Y"):
            return
        try:
            config.remove_host(host)
        except SystemExit as error:
            self.error = str(error)

    def cancel(self) -> bool:
        """Return False when the popup should close now."""
        if not self.adding:
            return False
        self.closed.set()
        self.cancelling = True
        return True

    def mouse(self) -> None:
        event = read_mouse()
        if event is None or self.wheel(event[2]) or self.host_field is not None:
            return
        x, y, buttons = event
        if not (clicked(buttons) or right_clicked(buttons)):
            return
        index = self.scroll + y - LIST_TOP
        if not (LIST_TOP <= y < LIST_TOP + self.capacity and index < len(self.adder.rows) and 0 <= x < self.width - 1):
            return
        row = self.adder.rows[index]
        self.adder.select(row.key)
        self.follow_selection = True
        if right_clicked(buttons):
            self.open_menu(y, x, self.menu_items(row))
            return
        disclosure = self.disclosures.get(y)
        if disclosure and x == disclosure[0]:
            self.adder.toggle(row.key)
        else:
            self.activate(row)

    def key(self, key) -> bool:
        """Handle one key; return False to close the popup."""
        if key == "\x03":
            return self.cancel()
        if self.adding:
            return True
        if self.removing is not None:
            self.confirm_remove(key)
        elif self.menu is not None:
            self.menu_key(key)
        elif key == curses.KEY_MOUSE:
            self.mouse()
        elif key == curses.KEY_RESIZE:
            self.follow_selection = True
        elif key in ("\x1b", 27):
            pass
        elif self.host_field is not None:
            if key in ENTER:
                self.save_host()
            else:
                self.edit(key)
        elif key in ENTER:
            self.activate(self.adder.selected_row)
        elif key in (curses.KEY_UP, curses.KEY_DOWN):
            self.adder.move(-1 if key == curses.KEY_UP else 1)
            self.follow_selection = True
        elif key == "\t":
            self.adder.toggle()
            self.follow_selection = True
        elif key == "\x04":
            row = self.adder.selected_row
            if row is not None and row.kind == "host":
                self.ask_remove(row)
        else:
            self.edit(key)
        return True


def run(stdscr, workspace: Workspace, *, read_workspace: Callable[[], Workspace | None] | None = None) -> bool:
    """Return True once an add succeeds; False when cancelled."""
    popup = _Popup(stdscr, workspace)
    try:
        with terminal(stdscr):
            while True:
                if read_workspace is not None and (update := read_workspace()) is not None:
                    popup.adder.update(update)
                popup.render()
                try:
                    key = stdscr.get_wch()
                except curses.error:
                    key = -1
                except KeyboardInterrupt:
                    key = "\x03"
                if key != -1:
                    if not popup.key(key):
                        return False
                    continue
                try:
                    result = popup.results.get_nowait()
                except Empty:
                    continue
                popup.adding = False
                if isinstance(result, BaseException):
                    popup.error = "Add failed: " + (str(result) or type(result).__name__)
                elif result.error:
                    popup.error = result.error
                elif not result.stale_navigation:
                    return True
                if popup.cancelling:
                    return False
    finally:
        popup.closed.set()


def main() -> int:
    locale.setlocale(locale.LC_ALL, "")
    reader = runtime.WorkspaceReader()
    try:
        return 0 if curses.wrapper(run, reader.current, read_workspace=reader.read) else 130
    except KeyboardInterrupt:
        return 130
    finally:
        reader.close()
