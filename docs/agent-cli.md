# mux15 from a coding agent

Agents inside a mux15 session can manage windows, panes and tracked sessions with the `mux15` command. Paste what your agents need into their instructions file.

Always name the target. Without `-t`, tmux picks one for you, and it may be the window you are typing in. `switch`, `switch-session` and `create` move your right pane, so tell agents to run them only when you ask.

## Windows and panes

`mux15 tmux` runs mux15's tmux with the caller's environment, so inside a session it already talks to the right server.

```sh
mux15 tmux rename-window -t "$TMUX_PANE" 'fix login'            # name my window
mux15 tmux new-window -d -P -F '#{pane_id}' -n tests            # open one in the background, print its pane
mux15 tmux send-keys -t %12 'make test' Enter                   # type into a pane
mux15 tmux capture-pane -p -t %12 -S -100                       # read its last 100 lines and the screen
```

For another host's tmux, put `--target` first:

```sh
mux15 tmux --target ssh:dev:work list-panes -a
mux15 tmux --target ssh:dev:work send-keys -t %12 'make test' Enter
```

The target only picks the host and its `mux15.inner` server, so `-L` and `-S` before the tmux command are rejected. Address panes with tmux's own `-t`.

## Tracked sessions

These work from any mux15 session on the cockpit's machine, and [from elsewhere](#from-the-sandbox-and-remote-hosts) with some setup. For a named cockpit, put `-L <name>` before the command.

| Command | Action |
| --- | --- |
| `mux15 list --json` | Print tracked sessions, windows and agents as the sidebar last saw them. |
| `mux15 track <target>` | Track a session without switching to it, creating it if missing. |
| `mux15 untrack <target>` | Stop tracking a session without killing it. |
| `mux15 move <target> <slot>` | Move a tracked session to a slot, counting from 1. |
| `mux15 rename <target> <name>` | Rename a tracked session. |
| `mux15 kill <target>` | Kill a session and stop tracking it. |
| `mux15 kill-agent <target> <pane-id>` | Send `SIGTERM` to a pane's foreground job. The shell survives. |
| `mux15 switch <target> [--window @N \| --pane %N]` | Show a session, or one exact window or pane, in the right pane. |
| `mux15 host add\|remove <host>`, `mux15 host list` | Edit or print the configured SSH hosts. |

A target is `here:<session>`, `local:<session>` or `ssh:<host>:<session>`. `here:` is the machine you type the command on.

Pane IDs are only valid while their tmux server runs. A restarted server, for example after a reboot, counts from `%0` again, so a saved ID can name a different pane. `mux15 list --json` is cached, so don't pass its `pane_id` to `kill-agent`. Ask the target's tmux right before each kill, and check that the pane runs what you expect:

```sh
mux15 tmux --target ssh:dev:work list-panes -a -F '#{session_name} #{pane_id} #{pane_current_command}'
```

## `list --json` format

```json
{
  "version": 1,
  "current": {"target": "ssh:dev:work", "window_id": "@3"},
  "sessions": [
    {
      "target": "ssh:dev:work",
      "kind": "ssh",
      "host": "dev",
      "session": "work",
      "session_id": "$17",
      "socket_path": "/tmp/tmux-1000/mux15.inner",
      "available": true,
      "windows": [
        {
          "window_id": "@3",
          "index": 1,
          "name": "tests",
          "agents": [{"pane_id": "%12", "name": "Claude Code", "state": "working"}]
        }
      ]
    }
  ]
}
```

- `current` is the tracked session the right pane shows. It is null when the pane shows no session or an untracked one, which `create` and `switch` can open. Its `window_id` can be null.
- `sessions` is in sidebar order, so the first one is slot 1 for `mux15 move`.
- `host` is null for local sessions. `session_id` and `socket_path` are null until the sidebar has seen the session.
- An unreachable session has `available: false` and keeps its last known windows.

`version` changes only when a field is removed, renamed or changes type. New fields can appear at any time, so ignore fields you don't know.

## From the sandbox and remote hosts

Inside a mux15 session, the commands above are handed to the cockpit's sidebar. It runs them and returns their output and exit code, usually in under a second.

- The cockpit's sidebar must be running. Otherwise the command fails after 5 seconds and doesn't run later.
- Commands run one at a time per machine, and each has 45 seconds to finish.
- By default, only sessions on the cockpit's machine can do this. That includes a sandbox that mounts mux15's agents directory. To allow your SSH hosts too, set [`agent_commands = "all"`](configuration.md#options) and rerun `mux15`.
- Both ends need a mux15 version with this feature, so rebuild your sandbox image and update remote hosts.
- If a remote host also runs its own cockpit with the same name, either cockpit may answer. Use `here:` targets there, or name one cockpit with `-L`.

`mux15 tmux` commands never go through the cockpit, so on a remote host `local:` can mean two machines. In `list` output it is the cockpit's machine, but in `mux15 tmux --target` it is the one you type on. Don't pass a `local:` target from `list` to `--target` there.

## Finding yourself

`list --json` identifies a session by `socket_path` and `session_id`. This prints yours:

```sh
mux15 tmux display-message -p -t "$TMUX_PANE" '#{socket_path} #{session_id}'
```

Session IDs are only unique per host, so also check `kind` and `host`. Each window lists its agents with their `pane_id` and `state`.
