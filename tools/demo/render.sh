#!/bin/bash
# Records the demo, then draws the highlights and the mouse pointer on it. Runs as root in the build container.
# Usage: render.sh video|gif. "video" writes demo-raw.mp4 and demo.mp4, "gif" writes demo.gif.
set -euo pipefail
variant=$1
here=$(dirname "$(readlink -f "$0")")
out=/tmp/demo/out
case $variant in
video) width=1920 height=1080 seconds=30 checks="2 6 8 11 14 18 22 25 28" raw=$out/demo-raw.mp4 final=$out/demo.mp4 ;;
gif) width=1200 height=675 seconds=15 checks="1 3 4 5 7 9 10 11.7 13 14.5" raw=gif-raw.mp4 final=gif.mp4 ;;
esac
install -d -o julien -g julien /tmp/demo "$out"
echo "$variant" > /tmp/demo/variant

/usr/sbin/sshd
# The frame tmux starts play.py on Ctrl+G, so video time and STEPS time match.
# The Nerd Font draws the catppuccin icons.
su julien -c vhs <<TAPE
Output "/tmp/demo/capture.mp4"

Set Shell bash
Set Width $width
Set Height $height
Set Padding 20
Set FontSize 20
Set FontFamily "JetBrains Mono,JetBrainsMono Nerd Font Mono,DejaVu Sans Mono,monospace"
Set Framerate 30
Set TypingSpeed 0

Hide
Type "$here/setup.sh"
Enter
Wait+Screen@120s /AGENTS/
Sleep 1s
Show
Ctrl+G
Sleep ${seconds}s
TAPE
cat /tmp/demo/play.log
echo "grid: $(cat /tmp/demo/size)"

cd /tmp/demo
encode=(-c:v libx264 -crf 16 -pix_fmt yuv420p -movflags +faststart)
duration() { ffprobe -v error -show_entries format=duration -of csv=p=0 "$1"; }

# VHS captures slightly fewer frames per second than it declares, which speeds the video up.
# Stretch it back to real time so the pointer and the STEPS times line up.
ffmpeg -v error -y -i capture.mp4 -vf "setpts=PTS*$seconds/$(duration capture.mp4),fps=30" \
  "${encode[@]}" "$raw"

python3 "$here/overlay.py" "$width" "$height" > overlay.filter
images=()
for svg in "$here"/{cursor,ring}.svg highlight-*.svg; do
  png=$(basename "$svg" .svg).png
  rsvg-convert "$svg" -o "$png"
  images+=(-loop 1 -framerate 30 -i "$png")
done
ffmpeg -v error -y -i "$raw" "${images[@]}" \
  -filter_complex_script overlay.filter -map '[out]' "${encode[@]}" "$final"
for t in $checks; do
  ffmpeg -v error -y -ss "$t" -i "$final" -frames:v 1 "$out/check-$variant-$t.png"
done
if [ "$variant" = gif ]; then
  final=$out/demo.gif
  ffmpeg -v error -y -i gif.mp4 \
    -vf "fps=15,split[a][b];[a]palettegen=stats_mode=diff[p];[b][p]paletteuse=dither=none:diff_mode=rectangle" \
    -loop 0 "$final"
fi
echo "$(basename "$final"): $(duration "$final")s, $(stat -c %s "$final") bytes"
