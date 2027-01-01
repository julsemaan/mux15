#!/bin/bash
# Records the demo and draws on top of it. Runs as root in the build container.
# Usage: render.sh video|gif. "video" writes demo-raw.mp4 and demo.mp4, "gif" writes demo.gif.
set -euo pipefail
variant=$1
here=$(dirname "$(readlink -f "$0")")
out=/tmp/demo/out
case $variant in
video) width=1920 height=1080 padding=20 seconds=30 capture=capture.mp4 ;;
gif) width=1280 height=638 padding=0 seconds=21 capture=frames/ ;;  # 104x24 cells, lossless frames
esac
install -d -o julien -g julien /tmp/demo "$out"
echo "$variant" > /tmp/demo/variant

/usr/sbin/sshd
# The frame tmux starts play.py on Ctrl+G, so video time and STEPS time match.
# The Nerd Font draws the catppuccin icons.
su julien -c "cd /tmp/demo && vhs" <<TAPE
Output "$capture"

Set Shell bash
Set Width $width
Set Height $height
Set Padding $padding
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
duration() { ffprobe -v error -show_entries format=duration -of csv=p=0 "$1"; }

# VHS captures slightly fewer frames per second than it declares, which speeds the recording up.
# Both variants stretch it back to real time so the drawings and the STEPS times line up.
video() {
  local encode=(-c:v libx264 -crf 16 -pix_fmt yuv420p -movflags +faststart)
  ffmpeg -v error -y -i capture.mp4 -vf "setpts=PTS*$seconds/$(duration capture.mp4),fps=30" \
    "${encode[@]}" "$out/demo-raw.mp4"

  python3 "$here/overlay.py" > overlay.filter
  local images=()
  for svg in "$here"/{cursor,ring}.svg highlight-*.svg; do
    png=$(basename "$svg" .svg).png
    rsvg-convert "$svg" -o "$png"
    images+=(-loop 1 -framerate 30 -i "$png")
  done
  ffmpeg -v error -y -i "$out/demo-raw.mp4" "${images[@]}" \
    -filter_complex_script overlay.filter -map '[out]' "${encode[@]}" "$out/demo.mp4"
  checks "$out/demo.mp4" 2 6 8 11 14 18 22 25 28
}

gif() {
  local fps=20 fade=8 count rate
  count=$(ls frames/frame-text-*.png | wc -l)
  rate=$count/$seconds
  python3 "$here/gif.py" "$seconds" "$fps"
  # The last frames fade back into the first one, so the loop has no jump.
  ffmpeg -v error -y -i frames/frame-text-00001.png -i frames/frame-cursor-00001.png \
    -filter_complex "overlay=format=rgb" -frames:v 1 first.png
  ffmpeg -v error -y -framerate "$rate" -i frames/frame-text-%05d.png -framerate "$rate" -i frames/frame-cursor-%05d.png \
    -loop 1 -framerate "$fps" -i first.png -loop 1 -framerate "$fps" -i base.png -framerate "$fps" -i overlay/%04d.png \
    -filter_complex "[0][1]overlay=format=rgb,fps=$fps[recording];
      [2]format=rgba,fade=in:s=$((seconds * fps - fade)):n=$fade:alpha=1[first];
      [recording][first]overlay=format=rgb,crop=1248:624[terminal];
      [3][terminal]overlay=48:204:format=rgb[canvas];
      [canvas][4]overlay=format=rgb:shortest=1,split[a][b];
      [a]palettegen=stats_mode=full[palette];
      [b][palette]paletteuse=dither=none:diff_mode=rectangle" \
    -t "$seconds" -loop 0 "$out/demo.gif"
  checks "$out/demo.gif" 0 6 9 11 15 19.5
}

checks() {
  local file=$1
  for t in "${@:2}"; do
    ffmpeg -v error -y -ss "$t" -i "$file" -frames:v 1 "$out/check-$variant-$t.png"
  done
  echo "$(basename "$file"): $(duration "$file")s, $(stat -c %s "$file") bytes"
}

"$variant"
