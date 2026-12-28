"""Sessions popup: pick or create a session on any host, and manage hosts."""

from __future__ import annotations

from collections.abc import Callable
import curses
from dataclasses import dataclass
import locale
from queue import Empty, SimpleQueue
from threading import Thread
import time

from . import config, operations, runtime, sessions, tui
from .adder import Adder, Row
from .operations import Effect, EffectResult
from .popup_ui import LIST_TOP, MenuItem, Popup, clicked, read_mouse, retry, right_clicked, terminal
from .names import HOST_RULE, NAME_RULE, validate_session_name
from .sessions import AUTH_STATUSES, MUX15_MISSING
from .workspace import Workspace, name_conflicts

HINTS = [("Tab", "expand"), ("Enter", "add"), ("Ctrl-D", "remove host"), ("Ctrl-C", "cancel")]
ENTER = ("\n", "\r", curses.KEY_ENTER)
# Effects that finish by switching the right pane, which closes the popup.
_NAVIGATING = ("switch", "add_switch", "create")
_BUSY = {"switch": "Opening", "add_switch": "Opening", "create": "Creating", "kill": "Killing", "rename": "Renaming"}


@dataclass
class _Field:
    """A one-line prompt that temporarily replaces the search query."""

    prompt: str
    placeholder: str
    rule: str
    action: str
    save: Callable[[str], None]  # Raises SystemExit to keep the field open with an error
    text: str = ""


class _Popup(Popup):
    def __init__(self, screen, workspace: Workspace, keys: dict[str, str] = config.DEFAULT_SIDEBAR_KEYBINDINGS):
        super().__init__(screen)
        self.adder = Adder(workspace)
        self.keys = keys  # Sidebar keys, shown in the menu like the sidebar's tmux menu
        self.field: _Field | None = None
        self.removing: str | None = None  # Host waiting for y/N
        self.busy: str | None = None  # Kind of the effect running in the worker
        self.notice = ""
        self.cancelling = False
        self.results: SimpleQueue[EffectResult] = SimpleQueue()

    @property
    def adding(self) -> bool:
        return self.busy is not None

    @property
    def text(self) -> str:
        return self.adder.query if self.field is None else self.field.text

    def set_text(self, text: str) -> None:
        if self.field is None:
            self.adder.set_query(text)
            self.follow_selection = True
        else:
            self.field.text = text

    def status(self) -> str:
        if self.error:
            return self.error
        if self.cancelling:
            return "Cancelling…"
        if self.adding:
            return _BUSY[self.busy] + " " + tui.spinner_frame(time.time()) + ("  retrying: " + self.retrying if self.retrying else "")
        if self.removing is not None:
            # Counts saved tracked sessions, so an offline host reports them too.
            count = sum(session.target.host == self.removing for session in self.adder.workspace.sessions)
            untrack = f" and untrack {count} session{'s' if count > 1 else ''}" if count else ""
            # Shorten only the host, so put() doesn't clip the warning or y/N.
            prefix, suffix = "remove host ", f"{untrack}? y/N"
            return prefix + tui.truncate_cells(self.removing, self.width - 1 - len(prefix + suffix)) + suffix
        if self.notice:
            return self.notice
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
        if self.field is None:
            self.render_text_line("> ", "Search hosts and sessions, or type a new name")
            self.put(1, 0, "New session names: " + NAME_RULE, tui.color("hints"))
            self.render_hints(HINTS)
        else:
            self.render_text_line(self.field.prompt, self.field.placeholder)
            self.put(1, 0, self.field.rule, tui.color("hints"))
            self.render_hints([("Enter", self.field.action), ("Esc", "back"), ("Ctrl-C", "cancel")])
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
        self.render_scrollbar(len(rows))
        self.render_action(selected)
        self.render_footer("", "" if self.adding else self.status())
        self.render_menu()
        self.finish_render()

    def render_action(self, row: Row | None) -> None:
        """Draw the bar above the status line: what Enter does to row, or the action that is running."""
        if self.height < 6:
            return
        y, x = self.height - 2, 0
        bar_attr, text_attr = tui.color("footer"), tui.color("title") or curses.A_BOLD
        if self.adding:
            x = self.put(y, 0, " " + self.status(), text_attr)
        elif row is not None and self.field is None and self.menu is None and self.removing is None:
            if row.action:
                x = self.put(y, 0, " Enter ", self.selection_attr())
            x += self.put(y, x, " " + row.summary, text_attr if row.action else bar_attr)
        self.put(y, x, " " * max(0, self.width - x - 1), bar_attr)

    def start(self, kind: str, row: Row, message: str = "") -> None:
        self.busy = kind
        self.error = ""
        self.notice = ""
        self.retrying = ""
        # perform() checks this before saving anything, so Ctrl-C can still cancel.
        effect = Effect(kind, row.target, message=message, navigation_current=lambda: not self.closed.is_set())

        def worker() -> None:
            try:
                self.results.put(retry(self, lambda: operations.perform(effect, raise_errors=True)))
            except (SystemExit, Exception) as error:
                reason = operations.effect_error(effect, error) or type(error).__name__
                self.results.put(EffectResult(effect, (), error=f"{_BUSY[kind]} failed: {reason}"))

        Thread(target=worker, name="mux15-adder", daemon=True).start()

    def activate(self, row: Row | None) -> None:
        if row is None:
            return
        self.error = ""
        if row.kind == "add_host":
            self.open_field(_Field("Host: ", "user@host or alias", HOST_RULE, "save host", self.save_host))
        elif row.kind == "host":
            if row.has_children:
                self.adder.toggle(row.key)
                self.follow_selection = True
            elif row.host.status in AUTH_STATUSES:
                self.authenticate(row.host.name)
            elif not row.available:
                self.error = f"{row.host.label}: {row.host.status}"
        elif row.kind == "session":
            self.start("switch" if row.tracked else "add_switch", row)
        else:
            self.start("create", row, MUX15_MISSING if row.host.status == MUX15_MISSING else "")

    def authenticate(self, host: str) -> None:
        """Hand the popup's terminal to ssh; the sidebar's next poll updates the host row."""
        curses.endwin()
        if sessions.authenticate(host):
            self.notice = f"{host}: authenticated, reconnecting…"
        self.screen.clear()  # The next refresh repaints everything ssh wrote over.

    def ask_remove(self, row: Row) -> None:
        if row.host.name:
            self.error = ""
            self.removing = row.host.name
        else:
            self.error = "localhost can't be removed"

    def rename(self, row: Row) -> None:
        def save(text: str) -> None:
            name = validate_session_name(text)
            existing = [row.host.target(session) for session in row.host.sessions]
            if name_conflicts(name, row.host.name, existing, row.target):
                raise SystemExit("Session already exists on this host")
            if name != row.session:
                self.start("rename", row, name)

        self.open_field(_Field("Name: ", "session-name", NAME_RULE, "rename", save, row.session))

    def menu_title(self, row: Row) -> str:
        return f"{row.session}@{row.host.label}" if row.kind == "session" else (row.host.label if row.host else row.label)

    def menu_items(self, row: Row) -> list[MenuItem]:
        """The row's actions; session items match the sidebar's session menu."""
        if row.kind == "session":
            items = [MenuItem(row.action, None, lambda: self.activate(row))]
            if row.tracked:  # Renaming updates the tracked list, so it needs a tracked session.
                items.append(MenuItem("Rename", self.keys["rename"], lambda: self.rename(row)))
            return items + [MenuItem("Kill", self.keys["kill"], lambda: self.start("kill", row))]
        if row.kind == "host":
            items = []
            if row.has_children:
                items.append(MenuItem(row.action, "Tab", lambda: self.adder.toggle(row.key)))
            elif row.action:
                items.append(MenuItem(row.action, None, lambda: self.activate(row)))
            if row.host.name:
                items.append(MenuItem("Remove host", "C-d", lambda: self.ask_remove(row)))
            return items
        return [MenuItem(row.action, None, lambda: self.activate(row))]

    def open_field(self, field: _Field) -> None:
        self.field = field
        self.cursor = len(field.text)
        self.query_start = 0

    def close_field(self) -> None:
        self.field = None
        self.error = ""
        self.cursor = len(self.adder.query)

    def save_field(self) -> None:
        field = self.field
        try:
            field.save(field.text.strip())
        except SystemExit as error:
            self.error = str(error)
            return
        self.close_field()

    def save_host(self, host: str) -> None:
        if host:
            config.add_host(host)

    def confirm_remove(self, key) -> None:
        host, self.removing = self.removing, None
        if key not in ("y", "Y"):
            return
        try:
            operations.remove_host(host)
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
        if event is None or self.scrollbar_mouse(*event) or self.wheel(event[2]) or self.field is not None:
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
            self.open_menu(y, x, self.menu_title(row), self.menu_items(row))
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
        elif self.field is not None:
            if key in ENTER:
                self.save_field()
            elif key in ("\x1b", 27):
                self.close_field()
            else:
                self.edit(key)
        elif key in ("\x1b", 27):
            pass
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


def run(
    stdscr,
    workspace: Workspace,
    *,
    read_workspace: Callable[[], Workspace | None] | None = None,
    keys: dict[str, str] = config.DEFAULT_SIDEBAR_KEYBINDINGS,
) -> bool:
    """Return True once an add succeeds; False when cancelled."""
    popup = _Popup(stdscr, workspace, keys)
    try:
        with terminal(stdscr):
            while True:
                if read_workspace is not None and (update := read_workspace()) is not None:
                    selected = popup.adder.selected
                    popup.adder.update(update)
                    popup.follow_selection |= popup.adder.selected != selected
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
                kind, popup.busy = popup.busy, None
                if result.error:
                    popup.error = result.error
                elif kind not in _NAVIGATING:
                    target = result.effect.target
                    target = f"{target.session}@{target.host or 'localhost'}"  # Like the menu title
                    popup.notice = f"killed {target}" if kind == "kill" else f"renamed {target} to {result.effect.message}"
                elif not result.stale_navigation:
                    return True
                if popup.cancelling:
                    return False
    finally:
        if popup.menu is not None:
            popup.close_menu()  # Turns motion reports back off
        popup.closed.set()


def main() -> int:
    locale.setlocale(locale.LC_ALL, "")
    try:
        keys = config.load_sidebar_keybindings()
    except SystemExit:
        keys = config.DEFAULT_SIDEBAR_KEYBINDINGS  # The sidebar reports a broken config; the menu just shows defaults.
    reader = runtime.WorkspaceReader()
    try:
        return 0 if curses.wrapper(run, reader.current, read_workspace=reader.read, keys=keys) else 130
    except KeyboardInterrupt:
        return 130
    finally:
        reader.close()
