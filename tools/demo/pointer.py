"""Prints the ffmpeg filter graph that draws the mouse pointer from pointer.json.

Inputs: 0 = video, 1 = cursor image, 2 = ring image.
"""
import json
from pathlib import Path

WIDTH, HEIGHT, PADDING = 1920, 1080, 20  # keep in sync with demo.tape
GLIDE, LINGER, FADE = 0.4, 0.9, 0.25
RING_SIZE, RING_SECONDS = 72, 0.35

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


gestures = []
for event in json.loads((DEMO / "pointer.json").read_text()):
    if event["kind"] == "press":
        gestures.append([])
    gestures[-1].append(event)

count = len(gestures)
graph = [f"[1]format=rgba,split={count}" + "".join(f"[c{i}]" for i in range(count)),
         f"[2]format=rgba,split={count}" + "".join(f"[r{i}]" for i in range(count))]
previous, video = (WIDTH * 0.55, HEIGHT * 0.55), "0"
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
