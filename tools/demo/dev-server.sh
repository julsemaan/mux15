#!/bin/bash
# Fake web server log for the top pane of the "agent" window.
paths=(/ /cart /orders/1841 /search?q=mug /checkout /assets/app.js)
for ((i = 0; ; i++)); do
  printf '%(%T)T \e[32m200\e[0m GET %-16s %dms\n' -1 "${paths[i * 7 % 6]}" $((4 + i * 13 % 29))
  sleep 0.8
done
