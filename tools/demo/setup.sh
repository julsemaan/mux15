#!/bin/bash
# Creates the demo sessions and agents, then attaches to the frame tmux. Runs as julien.
set -euo pipefail
here=$(dirname "$(readlink -f "$0")")
extensions="-e /opt/mux15/integrations/pi/index.js -e $here/demo-provider.js"

# The GIF is smaller: a narrower sidebar, no server log above the agent, no caption bar.
# It starts on infra with the Agents list focused, so the only session switch is the jump.
variant=$(cat /tmp/demo/variant)
case $variant in
video) sidebar=40 visits="2 3 1" ;;
gif) sidebar=30 visits="2 3 2 3 a" ;;  # only the second visit to web keeps its terminal warm
esac

local_tmux() { mux15 tmux -L mux15.inner "$@"; }
remote_tmux() { ssh devbox "mux15 tmux -L mux15.inner ${*@Q}"; }
frame_tmux() { mux15 tmux -S /tmp/demo/frame "$@"; }
agent() { echo "DEMO_AGENT=$1 exec pi $extensions '$2'"; }

mkdir -p ~/.config/mux15
printf 'hosts = ["devbox"]\nsession_restore = false\nsidebar_width = %s\n' "$sidebar" > ~/.config/mux15/config.toml
printf '%s\n' local:api ssh:devbox:web ssh:devbox:infra local:scratch > ~/.config/mux15/sessions

local_tmux new-session -d -s api -c ~/src/api "$(agent api 'Rate-limit the public API to 100 requests per minute')"
local_tmux new-session -d -s scratch -c ~
remote_tmux new-session -d -s web -n editor -c /home/dev/src/web
remote_tmux send-keys -t web:editor 'clear; git status -sb; ls' Enter
web_agent=$(agent web 'Store the currency on every order')
if [ "$variant" = video ]; then
  remote_tmux new-window -d -t web: -n agent -c /home/dev/src/web "$here/dev-server.sh"
  remote_tmux split-window -v -l 70% -t web:agent -c /home/dev/src/web "$web_agent"
else
  remote_tmux new-window -t web: -n agent -c /home/dev/src/web "$web_agent"  # current, so the jump never shows editor
fi
remote_tmux new-session -d -s infra -c /home/dev/src/infra "$(agent infra 'Upgrade the node pool to Kubernetes 1.34')"

cols=$(tput cols) rows=$(tput lines)
echo "$cols $rows" > /tmp/demo/size
frame_tmux -f "$here/frame.tmux.conf" new-session -d -s frame -x "$cols" -y "$rows" 'env -u TMUX -u TMUX_PANE mux15'
[ "$variant" = video ] || frame_tmux set -g status off

# Wait until the sidebar lists the three agents, then visit the remote sessions so their connections are warm.
until [ "$(frame_tmux capture-pane -p -t frame | cut -c1-"$sidebar" | grep -c 'pi\b')" -ge 3 ]; do sleep 0.5; done
for key in $visits; do
  frame_tmux send-keys -t frame C-s "$key"
  sleep 3
done
exec mux15 tmux -S /tmp/demo/frame attach -t frame
