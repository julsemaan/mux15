"""Draws everything around the terminal in the README GIF: canvas, captions, key caps and spotlight.

Writes base.png and overlay/NNNN.png, one per frame, to the current directory.
Usage: gif.py <seconds> <fps>
"""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import subprocess
import sys

SECONDS, FPS = map(int, sys.argv[1:])
WIDTH, HEIGHT = 1344, 882
CELL_W, CELL_H, COLS, ROWS = 12, 26, 104, 24
GRID_X, GRID_Y = 48, 204  # keep in sync with render.sh
FRAME = 16  # from the grid to the window edge
WINDOW = (GRID_X - FRAME, GRID_Y - FRAME, COLS * CELL_W + 2 * FRAME, ROWS * CELL_H + 2 * FRAME)
CANVAS, TERMINAL, TEXT, MUTED, ACCENT = "#0c2d2d", "#171717", "#f3f7f5", "#a3c9bf", "#ffaf00"

FADE_OUT, FADE_IN, GLIDE, PRESS = 0.2, 0.35, 0.6, 0.45
CAPTION_SCALE = 1.12  # keeps the captions readable at README width

# (start, headline, key caps, when they are pressed, detail)
CAPTIONS = [
    (0.0, "All your agents in one view", (), None, "Three at work, on a laptop and a remote host"),
    (4.2, "One needs you", (), None, "The web agent on devbox has a question"),
    (7.0, "Jump straight to it", ("Ctrl-s", "j"), 7.9, "opens its exact pane"),
    (12.7, "It's still your tmux", ("Ctrl-a", "|"), 13.6, "from your own tmux.conf, plugins included"),
]
# (start of the glide, dimming outside the box, first column, first row, last column, last row).
# Cells are 1-based.
SPOTS = [
    (0.0, 0, 1, 8, 30, 16),          # the agents
    (4.2, 0.35, 1, 11, 30, 12),      # the one that asks
    (7.9, 0.35, 32, 1, 104, 23),     # its pane
    (13.6, 0.35, 69, 1, 104, 23),    # the new split
    (18.0, 0.35, 32, 24, 104, 24),   # the catppuccin status line
]
# The end leads back into the first frame, which has no box.
CAPTIONS.append((SECONDS - FADE_IN, *CAPTIONS[0][1:]))
SPOTLIGHT = (0.8, SECONDS - 0.4)


def ease(x):
    x = min(1, max(0, x))
    return x * x * (3 - 2 * x)


def key_caps(caps, x, pressed):
    svg = []
    for cap in caps:
        w = len(cap) * 12 + 24
        svg.append(f'<rect x="{x}" y="107" width="{w}" height="36" rx="7" fill="#5b7f78"/>'
                   f'<g transform="translate(0 {3 * pressed:.2f})">'
                   f'<rect x="{x}" y="103" width="{w}" height="36" rx="7" fill="{ACCENT if pressed > 0.5 else TEXT}"/>'
                   f'<text x="{x + w / 2}" y="128" text-anchor="middle" font-family="JetBrains Mono" font-weight="700" '
                   f'font-size="20" fill="#171717">{cap}</text></g>')
        x += w + 8
    return "".join(svg), x


def caption(t):
    i = max(i for i, (start, *_) in enumerate(CAPTIONS) if start <= t)
    start, headline, caps, press, detail = CAPTIONS[i]
    shown = 1 if i == 0 else ease((t - start) / FADE_IN)
    end = CAPTIONS[i + 1][0] if i + 1 < len(CAPTIONS) else SECONDS + 1
    opacity = shown * ease((end - t) / FADE_OUT)
    pressed = 0 if press is None else ease((t - press + 0.1) / 0.1) * ease((press + PRESS - t) / 0.1)
    drawn, x = key_caps(caps, 0, pressed)
    if caps:
        x += 8
    return (f'<g opacity="{opacity:.3f}" transform="translate({GRID_X - FRAME} {8 * (1 - shown):.2f}) scale({CAPTION_SCALE})">'
            f'<text x="-2" y="78" font-family="Inter" font-weight="700" font-size="46" '
            f'letter-spacing="-1" fill="{TEXT}">{headline}</text>{drawn}'
            f'<text x="{x}" y="129" font-family="Inter" font-weight="500" font-size="25" fill="{MUTED}">{detail}</text></g>')


def box(col0, row0, col1, row1):
    mx, my = 6, 1  # a taller box would cover the text of the next row
    return (GRID_X + (col0 - 1) * CELL_W - mx, GRID_Y + (row0 - 1) * CELL_H - my,
            (col1 - col0 + 1) * CELL_W + 2 * mx, (row1 - row0 + 1) * CELL_H + 2 * my)


def spotlight(t):
    state = (SPOTS[0][1], *box(*SPOTS[0][2:]))
    for start, dim, *cells in SPOTS[1:]:
        progress = ease((t - start) / GLIDE)
        state = tuple(a + (b - a) * progress for a, b in zip(state, (dim, *box(*cells))))
    dim, x, y, w, h = state
    start, end = SPOTLIGHT
    opacity = ease((t - start) / FADE_IN) * ease((end + FADE_IN - t) / FADE_IN)
    wx, wy, ww, wh = WINDOW
    return (f'<mask id="m"><rect width="{WIDTH}" height="{HEIGHT}" fill="#fff"/>'
            f'<rect x="{x:.1f}" y="{y:.1f}" width="{w:.1f}" height="{h:.1f}" rx="8" fill="#000"/></mask>'
            f'<g opacity="{opacity:.3f}"><rect x="{wx}" y="{wy}" width="{ww}" height="{wh}" rx="14" fill="#000" opacity="{dim:.3f}" mask="url(#m)"/>'
            f'<rect x="{x:.1f}" y="{y:.1f}" width="{w:.1f}" height="{h:.1f}" rx="8" fill="none" '
            f'stroke="{ACCENT}" stroke-width="3"/></g>')


def render(path, body):
    svg = f'<svg xmlns="http://www.w3.org/2000/svg" width="{WIDTH}" height="{HEIGHT}">{body}</svg>'
    subprocess.run(["rsvg-convert", "-o", path], input=svg.encode(), check=True)


x, y, w, h = WINDOW
render("base.png", f'<rect width="{WIDTH}" height="{HEIGHT}" fill="{CANVAS}"/>'
                   f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="14" fill="{TERMINAL}"/>')
Path("overlay").mkdir()
with ThreadPoolExecutor() as pool:
    list(pool.map(lambda n: render(f"overlay/{n:04}.png", spotlight(n / FPS) + caption(n / FPS)),
                  range(SECONDS * FPS)))
