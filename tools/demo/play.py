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
    drawn = " ".join(CAP.format(cap.replace("#", "##")) for cap in caps)
    frame("set-option", "-g", "@caption", drawn, ";", "refresh-client", "-S")


def text(words):
    """Show words before the key caps until the next text()."""
    return lambda: frame("set-option", "-g", "@text", words.replace("#", "##"), ";", "refresh-client", "-S")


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
    button, end = {"press": (0, "M"), "release": (0, "m")}[kind]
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


# Per variant: (seconds, caption, action). Each caption item is drawn as one key cap.
# The sidebar shows the question about 1.5s after ask(), but only while a devbox session is active:
# mux15 polls inactive hosts every 10s.
STEPS = {"video": [
    # Every session in one window, local or remote.
    (3.0, ("Ctrl-s", "↓"), keys("C-s", "Down")),                  # devbox web
    (6.0, ("Ctrl-s", "3"), keys("C-s", "3")),                     # devbox infra
    # See which agent needs you.
    (7.6, None, ask),
    # Jump to it and answer.
    (12.4, ("Ctrl-s", "j"), keys("C-s", "j")),
    (15.6, ("yes", "⏎"), typed("yes")),
    # It's still tmux, and the mouse works.
    (18.6, ("Ctrl-a", "|"), keys("C-a", "|")),
    (20.0, ("make test", "⏎"), typed("make test")),
    (24.4, ("Click",), click("api")),
], "gif": [
    (0.0, None, text("3 agents, 2 machines")),
    (1.2, ("Ctrl-s", "3"), keys("C-s", "3")),                     # devbox infra
    (2.0, None, ask),
    (3.8, None, text("One needs you")),
    (5.5, None, text("Jump to it")),
    (5.5, ("Ctrl-s", "j"), keys("C-s", "j")),
    (7.8, ("yes", "⏎"), typed("yes")),
    (9.3, None, text("Still your tmux")),
    (9.3, ("Ctrl-a", "|"), keys("C-a", "|")),
    (10.5, ("make test", "⏎"), typed("make test")),
    (12.0, None, text("Your config, your plugins")),
    (13.5, ("Click",), click("api")),                             # back to the first frame
]}


def main():
    clear_at = None
    for t, caps, action in STEPS[(DEMO / "variant").read_text().strip()]:
        if clear_at and clear_at < t:
            wait_until(clear_at)
            caption()
            clear_at = None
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
