Output "/tmp/demo/capture.mp4"

Set Shell bash
Set Width 1920
Set Height 1080
Set Padding 20
Set FontSize 20
Set Framerate 30
Set TypingSpeed 0

Hide
Type "/opt/mux15/tools/demo/setup.sh"
Enter
Wait+Screen@120s /AGENTS/
Sleep 1s
Show
# The frame tmux starts play.py on Ctrl+G, so video time and STEPS time match.
Ctrl+G
# Keep in sync with SECONDS_RECORDED in render.sh.
Sleep 30s
