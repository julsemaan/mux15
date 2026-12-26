"""Plays the demo: presses keys and moves the mouse in the frame tmux on a fixed timeline."""
import json
from pathlib import Path
import subprocess
import time
import unicodedata

from mux15.tmux import tmux_executable

DEMO = Path("/tmp/demo")
CAPTION_SECONDS = 1.2
CHARS_PER_SECOND = 25
CAP = "#[bg=#d0d0d0,fg=#101010,bold] {} #[default]"

TMUX = [tmux_executable(), "-S", str(DEMO / "frame")]
START = time.monotonic()
pointer = []


def now():
    return time.monotonic() - START


def wait_until(t):
    time.sleep(max(0, t - now()))


def frame(*args):
    return subprocess.run([*TMUX, *args], check=True, capture_output=True, text=True).stdout


def caption(*caps):
    text = " ".join(CAP.format(cap.replace("#", "##")) for cap in caps)
    frame("set-option", "-g", "@caption", text, ";", "refresh-client", "-S")


def keys(*names):
    return lambda: frame("send-keys", "-t", "frame", *names)


def typed(text):
    def action():
        start = now()
        for i, char in enumerate(text):
            wait_until(start + i / CHARS_PER_SECOND)
            frame("send-keys", "-t", "frame", "-l", char)
        frame("send-keys", "-t", "frame", "Enter")
    return action


def ask():
    (DEMO / "ask").touch()


def mouse(kind, col, row):
    """Send one SGR mouse report (1-based cell) and log it for the pointer overlay."""
    button, end = {"press": (0, "M"), "move": (32, "M"), "release": (0, "m")}[kind]
    report = f"\x1b[<{button};{col};{row}{end}"
    pointer.append({"t": round(now(), 3), "col": col, "row": row, "kind": kind})
    frame("send-keys", "-t", "frame", "-H", *(f"{byte:x}" for byte in report.encode()))


def cells(text):
    return sum(2 if unicodedata.east_asian_width(char) in "WF" else 1 for char in text)


def screen():
    return frame("capture-pane", "-p", "-t", "frame").splitlines()


def click(text):
    """Click the middle of the first match on screen, searching from the top left."""
    def action():
        row, line = next((n, line) for n, line in enumerate(screen(), 1) if text in line)
        col = cells(line[:line.index(text)]) + (len(text) + 1) // 2
        mouse("press", col, row)
        time.sleep(0.08)
        mouse("release", col, row)
    return action


def drag_divider(dx, seconds=0.8):
    """Drag the rightmost vertical pane divider by dx columns."""
    def action():
        lines = screen()
        row = len(lines) // 2
        line = lines[row - 1]
        col = cells(line[:line.rindex("│")]) + 1
        mouse("press", col, row)
        start = now()
        for i in range(1, abs(dx) + 1):
            wait_until(start + i * seconds / abs(dx))
            mouse("move", col + i * dx // abs(dx), row)
        mouse("release", col + dx, row)
    return action


# (seconds, caption, action). Each caption item is drawn as one key cap.
STEPS = [
    (1.5, ("Ctrl-s", "↓"), keys("C-s", "Down")),                  # devbox web
    (3.5, ("Click",), click("api")),                              # local api
    (5.5, ("Ctrl-s", "3"), keys("C-s", "3")),                     # devbox infra
    # web asks its question. The sidebar shows it about 1.5s later, but only while a devbox session
    # is active: mux15 polls inactive hosts every 10s.
    (6.0, None, ask),
    (10.0, ("Ctrl-s", "j"), keys("C-s", "j")),                    # the agent that asked
    (12.5, ("yes", "⏎"), typed("yes")),
    (14.5, ("Click",), click("+ window")),
    (15.5, ("make test", "⏎"), typed("make test")),
    (18.0, ("Ctrl-b", "%"), keys("C-b", "%")),
    (19.0, ("git log --oneline", "⏎"), typed("git log --oneline")),
    (21.0, ("Drag",), drag_divider(-15)),
    (23.0, ("Ctrl-s", "h"), keys("C-s", "h")),                    # compact strip
    (25.0, ("Click",), click("1")),
    (27.0, ("Ctrl-s", "h"), keys("C-s", "h")),
]


def main():
    clear_at = None
    for t, caps, action in STEPS:
        if clear_at and caps and clear_at < t:
            wait_until(clear_at)
            caption()
        wait_until(t)
        if caps:
            caption(*caps)
        action()
        if caps:
            clear_at = max(t + CAPTION_SECONDS, now() + 0.4)
        print(f"{now():6.2f} {t} {caps}", flush=True)
    wait_until(clear_at)
    caption()
    (DEMO / "pointer.json").write_text(json.dumps(pointer))


if __name__ == "__main__":
    main()
