"""Curses pieces shared by the tmux popups: query line, tree rows, footer, retries."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
import curses
from dataclasses import dataclass
import os
import sys
from threading import Event
from typing import TypeVar
import unicodedata

from . import config, tui
from .errors import TransientError

T = TypeVar("T")
LIST_TOP = 3  # query, popup-specific row, key hints
_KEY_NAMES = {"\t": "Tab", "\x04": "C-d"}  # Menu item keys written as tmux shows them


def _safe(text: str) -> str:
    return "".join(char if char.isprintable() else " " for char in text)


def clicked(buttons: int) -> bool:
    return bool(buttons & (curses.BUTTON1_CLICKED | curses.BUTTON1_PRESSED | curses.BUTTON1_DOUBLE_CLICKED))


def right_clicked(buttons: int) -> bool:
    return bool(buttons & (curses.BUTTON3_CLICKED | curses.BUTTON3_PRESSED))


def motion_tracking(on: bool, buttons_only: bool = False) -> None:
    """Toggle motion reports: any motion (1003), or only with a button held (1002); curses asks for clicks."""
    try:
        # Resetting 1003 would turn off every mouse mode in tmux, so switch back to click reports (1000).
        mode = (b"1002" if buttons_only else b"1003") if on else b"1000"
        os.write(sys.stdout.fileno(), b"\033[?" + mode + b"h")
    except (OSError, ValueError):
        pass  # Not a terminal; hover just won't highlight.


@dataclass
class MenuItem:
    label: str
    key: str | None  # Shown as "(key)" and runs the item when pressed
    action: Callable[[], None]


@dataclass
class Menu:
    """Context menu styled like the cockpit's tmux menus; tmux can't stack display-menu over a popup."""

    title: str
    y: int
    x: int
    items: list[MenuItem]
    selected: int | None = 0  # None while the pointer is outside the menu, as in tmux


class Popup:
    """Base for a popup with an editable text line on row 0 and a scrolling list."""

    def __init__(self, screen):
        self.screen = screen
        self.cursor = 0
        self.query_start = 0
        self.scroll = 0
        self.error = ""
        self.retrying = ""
        self.closed = Event()
        self.disclosures: dict[int, tuple[int, int]] = {}
        self.height = self.width = self.capacity = 0
        self.follow_selection = True
        self.menu: Menu | None = None
        self.list_count = 0  # Rows in the list, recorded by render_scrollbar
        self.dragging = False

    # The editable line. Subclasses decide what it edits.
    @property
    def text(self) -> str:
        raise NotImplementedError

    def set_text(self, text: str) -> None:
        raise NotImplementedError

    def put(self, y: int, x: int, text: str, attr: int = 0) -> int:
        if not (0 <= y < self.height and 0 <= x < self.width - 1):
            return 0
        text = tui.truncate_cells(_safe(text), self.width - x - 1)
        if not text:
            return 0
        try:
            self.screen.addstr(y, x, text, attr)
        except curses.error:
            pass  # A resize can invalidate coordinates between getmaxyx and addstr.
        return tui.cell_width(text)

    def measure(self) -> None:
        self.height, self.width = self.screen.getmaxyx()
        self.capacity = max(0, self.height - LIST_TOP - 2)

    def follow(self, count: int, index: int | None) -> None:
        """Clamp scrolling, and bring the selection into view once after a move."""
        if self.follow_selection and index is not None and self.capacity:
            self.scroll = min(self.scroll, index)
            self.scroll = max(self.scroll, index - self.capacity + 1)
        self.scroll = max(0, min(self.scroll, max(0, count - self.capacity)))
        self.follow_selection = False

    @staticmethod
    def selection_attr() -> int:
        return tui.color("add_entry") or curses.A_REVERSE

    def render_text_line(self, prompt: str, placeholder: str) -> None:
        self.put(0, 0, prompt, tui.color("title"))
        start = tui.cell_width(prompt)
        width = max(0, self.width - start - 1)
        self.query_start = min(self.query_start, self.cursor)
        while (self.query_start < self.cursor
               and tui.cell_width(self.text[self.query_start:self.cursor]) >= width):
            self.query_start += 1
        if self.text:
            self.put(0, start, self.text[self.query_start:])
        else:
            self.put(0, start, placeholder, tui.color("hints") or curses.A_DIM)
        self._cursor_x = start

    def render_hints(self, hints: list[tuple[str, str]], y: int = 2) -> None:
        x = 0
        for key, action in hints:
            self.put(y, x, key, tui.color("create") | curses.A_BOLD)
            x += tui.cell_width(key)
            self.put(y, x, f" {action}  ", tui.color("hints"))
            x += tui.cell_width(action) + 3

    def render_disclosure(self, y: int, index: int, depth: int, has_children: bool, expanded: bool, attr: int) -> int:
        """Draw indentation and arrow; return the column after them."""
        prefix = "  " * depth
        arrow = ("v" if expanded else ">") if tui.ascii_mode() else ("▾" if expanded else "▸")
        self.put(y, 0, prefix + (arrow if has_children else " ") + " ", attr)
        arrow_x = tui.cell_width(prefix)
        if has_children:
            self.disclosures[y] = (arrow_x, index)
        return arrow_x + 2

    def render_label(self, y: int, x: int, label: str, highlights: frozenset[int], attr: int) -> int:
        # Group adjacent characters so combining marks stay with their base.
        chunks: list[tuple[str, int]] = []
        for position, char in enumerate(label):
            style = attr | (curses.A_BOLD | curses.A_UNDERLINE if position in highlights else 0)
            if chunks and (unicodedata.combining(char) or chunks[-1][1] == style):
                chunks[-1] = (chunks[-1][0] + char, chunks[-1][1])
            else:
                chunks.append((char, style))
        for text, style in chunks:
            x += self.put(y, x, text, style)
        return x

    def render_scrollbar(self, count: int) -> None:
        """Draw a track and thumb in the list's last column when rows overflow."""
        self.list_count = count
        if count <= self.capacity or self.capacity < 2:
            return
        track, thumb = ("|", "#") if tui.ascii_mode() else ("│", "█")
        size = max(1, self.capacity * self.capacity // count)
        top = round(self.scroll * (self.capacity - size) / (count - self.capacity))
        for row in range(self.capacity):
            on_thumb = top <= row < top + size
            self.put(LIST_TOP + row, self.width - 2, thumb if on_thumb else track,
                     tui.color("hints") | (curses.A_BOLD if on_thumb else curses.A_DIM))

    def scrollbar_mouse(self, x: int, y: int, buttons: int) -> bool:
        """Click or drag the scrollbar to scroll; return True when the event was the scrollbar's."""
        overflow = self.list_count - self.capacity
        on_bar = x == self.width - 2 and LIST_TOP <= y < LIST_TOP + self.capacity and overflow > 0
        if self.dragging and not buttons & curses.REPORT_MOUSE_POSITION:
            # tmux drops a release outside the popup, so any non-motion event ends the drag.
            self.dragging = False
            motion_tracking(False)
            if not buttons & curses.BUTTON1_RELEASED:
                return False  # Let a wheel or click after a lost release do its own thing
        elif not self.dragging:
            if not (on_bar and buttons & (curses.BUTTON1_PRESSED | curses.BUTTON1_CLICKED)):
                return False
            if buttons & curses.BUTTON1_PRESSED:
                self.dragging = True
                motion_tracking(True, buttons_only=True)
        row = max(0, min(self.capacity - 1, y - LIST_TOP))
        self.scroll = round(row * max(0, overflow) / max(1, self.capacity - 1))
        return True

    def render_footer(self, path: str, status: str) -> None:
        if self.height >= 6:
            self.put(self.height - 2, 0, path, tui.color("hints"))
            self.put(self.height - 1, 0, status, tui.color("danger") if self.error else tui.color("hints"))

    def open_menu(self, y: int, x: int, title: str, items: list[MenuItem]) -> None:
        if items:
            self.menu = Menu(title, y, x, items)
            motion_tracking(True)  # Hover moves the highlight, like tmux's display-menu -M

    def close_menu(self) -> None:
        self.menu = None
        motion_tracking(False)

    def _menu_lines(self) -> list[str]:
        """Item text padded to one width, with "(key)" right-aligned like tmux."""
        menu = self.menu
        keys = [f"({item.key})" if item.key else "" for item in menu.items]
        width = max([tui.cell_width(item.label) + tui.cell_width(key) + 3 for item, key in zip(menu.items, keys)]
                    + [tui.cell_width(menu.title) + 4])
        return [" " + item.label + " " * (width - tui.cell_width(item.label) - tui.cell_width(key) - 2) + key + " "
                for item, key in zip(menu.items, keys)]

    def _menu_box(self, lines: list[str]) -> tuple[int, int, int]:
        """Return (top, left, inner width) of the menu border, kept on screen."""
        width = tui.cell_width(lines[0])
        top = max(0, min(self.menu.y + 1, self.height - len(lines) - 2))
        left = max(0, min(self.menu.x, self.width - width - 3))
        return top, left, width

    def render_menu(self) -> None:
        if self.menu is None:
            return
        lines = self._menu_lines()
        top, left, width = self._menu_box(lines)
        h, v, corners = ("-", "|", "++++") if tui.ascii_mode() else ("─", "│", "╭╮╰╯")  # menu-border-lines rounded
        border = tui.color("menu_border")
        title = tui.truncate_cells(f" {_safe(self.menu.title)} ", width)
        before = (width - tui.cell_width(title)) // 2
        self.put(top, left, corners[0] + h * before, border)
        self.put(top, left + 1 + before, title, curses.A_BOLD)
        self.put(top, left + 1 + before + tui.cell_width(title),
                 h * (width - before - tui.cell_width(title)) + corners[1], border)
        for index, line in enumerate(lines):
            y = top + 1 + index
            self.put(y, left, v, border)
            self.put(y, left + 1, line, self.selection_attr() if index == self.menu.selected else 0)
            self.put(y, left + 1 + width, v, border)
        self.put(top + 1 + len(lines), left, corners[2] + h * width + corners[3], border)

    def menu_key(self, key) -> None:
        """Drive the open menu like a tmux menu: arrows, Enter, item keys, clicks; Esc, q or an outside click close."""
        menu = self.menu
        if key in (curses.KEY_UP, curses.KEY_DOWN):
            step = -1 if key == curses.KEY_UP else 1
            start = menu.selected if menu.selected is not None else (0 if step == -1 else -1)
            menu.selected = (start + step) % len(menu.items)
        elif key in ("\n", "\r", curses.KEY_ENTER):
            if menu.selected is not None:
                self._run_menu_item(menu.selected)
        elif key in ("\x1b", 27):
            self.close_menu()
        elif key == curses.KEY_MOUSE:
            event = read_mouse()
            if event is None:
                return
            x, y, buttons = event
            top, left, width = self._menu_box(self._menu_lines())
            index = y - top - 1
            inside = left < x <= left + width and 0 <= index < len(menu.items)
            if clicked(buttons) or right_clicked(buttons):
                if inside:
                    self._run_menu_item(index)
                else:
                    self.close_menu()
            elif buttons & curses.REPORT_MOUSE_POSITION:
                menu.selected = index if inside else None
        else:
            # ponytail: matches printable keys and _KEY_NAMES; other tmux key names only show as hints.
            name = _KEY_NAMES.get(key, key)
            for index, item in enumerate(menu.items):
                if item.key is not None and name == item.key:
                    self._run_menu_item(index)
                    break
            else:
                if key == "q":  # Item keys win; q is a valid sidebar key
                    self.close_menu()

    def _run_menu_item(self, index: int) -> None:
        action = self.menu.items[index].action
        self.close_menu()
        action()

    def finish_render(self) -> None:
        if self.height and self.width:
            cursor_x = min(self.width - 1, self._cursor_x + tui.cell_width(self.text[self.query_start:self.cursor]))
            try:
                self.screen.move(0, cursor_x)
            except curses.error:
                pass
        try:
            self.screen.refresh()
        except curses.error:
            pass

    def wheel(self, buttons: int) -> bool:
        if buttons & getattr(curses, "BUTTON4_PRESSED", 0):
            self.scroll = max(0, self.scroll - 3)
        elif buttons & getattr(curses, "BUTTON5_PRESSED", 0):
            self.scroll += 3
        else:
            return False
        return True

    def edit(self, key) -> None:
        """Apply a line-editing key to the text line."""
        text = self.text
        if key == curses.KEY_LEFT:
            self.cursor = max(0, self.cursor - 1)
        elif key == curses.KEY_RIGHT:
            self.cursor = min(len(text), self.cursor + 1)
        elif key == curses.KEY_HOME:
            self.cursor = 0
        elif key == curses.KEY_END:
            self.cursor = len(text)
        elif key == "\x15":
            text, self.cursor = "", 0
        elif key in (curses.KEY_BACKSPACE, "\x7f", "\b"):
            if self.cursor:
                text = text[:self.cursor - 1] + text[self.cursor:]
                self.cursor -= 1
        elif key == curses.KEY_DC:
            text = text[:self.cursor] + text[self.cursor + 1:]
        elif isinstance(key, str) and key.isprintable():
            text = text[:self.cursor] + key + text[self.cursor:]
            self.cursor += len(key)
        if text != self.text:
            self.set_text(text)


def read_mouse() -> tuple[int, int, int] | None:
    """Return (x, y, buttons) for the pending mouse event."""
    try:
        _, x, y, _, buttons = curses.getmouse()
    except curses.error:
        return None
    return x, y, buttons


@contextmanager
def terminal(stdscr) -> Iterator[None]:
    """Configure curses for a popup and restore it afterwards."""
    tui.init_colors()
    stdscr.keypad(True)
    stdscr.timeout(50)
    old_cursor = None
    old_mouse = None
    old_escdelay = curses.get_escdelay()
    curses.set_escdelay(25)
    try:
        try:
            old_cursor = curses.curs_set(1)
            _, old_mouse = curses.mousemask(curses.ALL_MOUSE_EVENTS | curses.REPORT_MOUSE_POSITION)
        except curses.error:
            pass
        yield
    finally:
        curses.set_escdelay(old_escdelay)
        stdscr.timeout(-1)
        stdscr.keypad(False)
        try:
            if old_cursor is not None:
                curses.curs_set(old_cursor)
            if old_mouse is not None:
                curses.mousemask(old_mouse)
        except curses.error:
            pass


def retry(popup: Popup, action: Callable[[], T]) -> T:
    """Repeat action through transient failures until it settles or the popup closes."""
    timing = config.load_timing()
    delay = timing.retry_initial_delay
    while True:
        try:
            return action()
        except TransientError as error:
            popup.retrying = str(error)
            if popup.closed.wait(delay):
                raise
            delay = min(delay * 2, timing.retry_max_delay)
