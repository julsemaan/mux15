"""Prints the ffmpeg filter graph that draws the highlights and the mouse pointer from pointer.json.

Usage: overlay.py <width> <height>
Inputs: 0 = video, 1 = cursor image, 2 = ring image, 3... = highlight images.
Writes highlight-NN.svg to the current directory, one per HIGHLIGHTS entry.
"""
import json
from pathlib import Path
import sys

WIDTH, HEIGHT = map(int, sys.argv[1:])
PADDING = 20  # keep in sync with render.sh
GLIDE, LINGER, FADE = 0.4, 0.9, 0.25
RING_SIZE, RING_SECONDS = 72, 0.35
CAPTION_ROWS = 3  # keep in sync with frame.tmux.conf

# Per variant: (start, end, first column, first row, last column, last row). Seconds, and 1-based terminal cells.
# Everything outside the box is dimmed, except the caption bar.
HIGHLIGHTS = {"video": [
    (0.8, 4.8, 1, 3, 40, 6),         # sessions
    (5.1, 7.2, 31, 4, 37, 5),        # their @devbox labels
    (7.5, 9.2, 1, 11, 40, 16),       # agents
    (9.4, 12.2, 1, 11, 40, 12),      # the one that asks
    (12.9, 15.4, 42, 15, 154, 35),   # its pane
    (16.8, 18.5, 1, 11, 40, 12),     # working again
    (19.0, 23.4, 99, 15, 154, 35),   # the new split
], "gif": [
    (0.0, 1.2, 1, 11, 40, 16),       # agents
    (3.8, 5.4, 1, 11, 40, 12),       # the one that asks
    (6.0, 7.7, 42, 7, 94, 20),       # its pane
    (9.7, 11.9, 69, 7, 94, 20),      # the new split
    (12.0, 13.3, 42, 21, 94, 21),    # the tmux status line
]}

DEMO = Path("/tmp/demo")
cols, rows = map(int, (DEMO / "size").read_text().split())
# VHS uses whole-pixel cells and centers the grid.
cell_w, cell_h = (WIDTH - 2 * PADDING) // cols, (HEIGHT - 2 * PADDING) // rows
left, top = (WIDTH - cols * cell_w) // 2, (HEIGHT - rows * cell_h) // 2


def pixel(event):
    return left + (event["col"] - 0.5) * cell_w, top + (event["row"] - 0.5) * cell_h


def piecewise(points):
    """Linear interpolation of (t, value) points as an ffmpeg expression."""
    expression = f"{points[-1][1]:.1f}"
    for (t0, v0), (t1, v1) in reversed(list(zip(points, points[1:]))):
        expression = f"if(lt(t,{t1:.3f}),{v0:.1f}+({v1 - v0:.1f})*max(0,(t-{t0:.3f})/{t1 - t0:.3f}),{expression})"
    return expression


def highlight_svg(col0, row0, col1, row1):
    margin = 5
    x, y = left + (col0 - 1) * cell_w - margin, top + (row0 - 1) * cell_h - margin
    w, h = (col1 - col0 + 1) * cell_w + 2 * margin, (row1 - row0 + 1) * cell_h + 2 * margin
    bottom = top + (rows - CAPTION_ROWS) * cell_h
    return (f'<svg xmlns="http://www.w3.org/2000/svg" width="{WIDTH}" height="{HEIGHT}">'
            f'<path fill-rule="evenodd" fill-opacity="0.4" d="M0 0H{WIDTH}V{bottom}H0Z M{x} {y}h{w}v{h}h{-w}Z"/>'
            f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="6" fill="none" stroke="#ffaf00" stroke-width="4"/>'
            '</svg>')


gestures = []
for event in json.loads((DEMO / "pointer.json").read_text()):
    if event["kind"] == "press":
        gestures.append([])
    gestures[-1].append(event)

count = len(gestures)
graph = [f"[1]format=rgba,split={count}" + "".join(f"[c{i}]" for i in range(count)),
         f"[2]format=rgba,split={count}" + "".join(f"[r{i}]" for i in range(count))]
video = "0"
for i, (start, end, *box) in enumerate(HIGHLIGHTS[(DEMO / "variant").read_text().strip()]):
    Path(f"highlight-{i:02}.svg").write_text(highlight_svg(*box))
    graph += [
        f"[{i + 3}]format=rgba,fade=in:st={start}:d={FADE}:alpha=1,fade=out:st={end - FADE:.3f}:d={FADE}:alpha=1[box{i}]",
        f"[{video}][box{i}]overlay=shortest=1:enable='between(t,{start},{end})'[h{i}]",
    ]
    video = f"h{i}"
previous = (WIDTH * 0.55, HEIGHT * 0.55)
for i, events in enumerate(gestures):
    press, arrive = events[0]["t"], events[0]["t"] - 0.1
    start, end = arrive - GLIDE, events[-1]["t"] + LINGER
    path = [(start, previous), (arrive, pixel(events[0])), *((e["t"], pixel(e)) for e in events)]
    x, y = (piecewise([(t, point[axis]) for t, point in path]) for axis in (0, 1))
    ring_x, ring_y = (value - RING_SIZE / 2 for value in pixel(events[0]))
    graph += [
        f"[{video}][r{i}]overlay=x={ring_x}:y={ring_y}:shortest=1"
        f":enable='between(t,{press},{press + RING_SECONDS})'[v{i}]",
        f"[c{i}]fade=in:st={start:.3f}:d={FADE}:alpha=1,fade=out:st={end - FADE:.3f}:d={FADE}:alpha=1[cursor{i}]",
        f"[v{i}][cursor{i}]overlay=x='{x}':y='{y}':shortest=1:enable='between(t,{start:.3f},{end:.3f})'[w{i}]",
    ]
    previous, video = path[-1][1], f"w{i}"
print(";\n".join(graph) + f";\n[{video}]format=yuv420p[out]")
