#!/bin/bash
# Records demo-raw.mp4, then draws the highlights and the mouse pointer into demo.mp4. Runs as root in the build container.
set -euo pipefail
SECONDS_RECORDED=30  # the final Sleep in demo.tape
here=$(dirname "$(readlink -f "$0")")
out=/tmp/demo/out
install -d -o julien -g julien /tmp/demo "$out"

/usr/sbin/sshd
su julien -c "vhs $here/demo.tape"
cat /tmp/demo/play.log

cd /tmp/demo
encode=(-c:v libx264 -crf 16 -pix_fmt yuv420p -movflags +faststart)
duration() { ffprobe -v error -show_entries format=duration -of csv=p=0 "$1"; }

# VHS captures slightly fewer frames per second than it declares, which speeds the video up.
# Stretch it back to real time so the pointer and the STEPS times line up.
ffmpeg -v error -y -i capture.mp4 -vf "setpts=PTS*$SECONDS_RECORDED/$(duration capture.mp4),fps=30" \
  "${encode[@]}" "$out/demo-raw.mp4"

python3 "$here/overlay.py" > overlay.filter
images=()
for svg in "$here"/{cursor,ring}.svg highlight-*.svg; do
  png=$(basename "$svg" .svg).png
  rsvg-convert "$svg" -o "$png"
  images+=(-loop 1 -framerate 30 -i "$png")
done
ffmpeg -v error -y -i "$out/demo-raw.mp4" "${images[@]}" \
  -filter_complex_script overlay.filter -map '[out]' "${encode[@]}" "$out/demo.mp4"
for t in 2 6 8 11 14 18 22 25 28; do
  ffmpeg -v error -y -ss "$t" -i "$out/demo.mp4" -frames:v 1 "$out/check-$t.png"
done
duration "$out/demo.mp4"
