#!/bin/bash
# Records demo-raw.mp4, then draws the mouse pointer into demo.mp4. Runs as root in the build container.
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

for image in cursor ring; do rsvg-convert "$here/$image.svg" -o "$image.png"; done
python3 "$here/pointer.py" > pointer.filter
ffmpeg -v error -y -i "$out/demo-raw.mp4" -loop 1 -framerate 30 -i cursor.png -loop 1 -framerate 30 -i ring.png \
  -filter_complex_script pointer.filter -map '[out]' "${encode[@]}" "$out/demo.mp4"
for t in 1 4 7 12 15 19 24 27; do
  ffmpeg -v error -y -ss "$t" -i "$out/demo.mp4" -frames:v 1 "$out/check-$t.png"
done
duration "$out/demo.mp4"
