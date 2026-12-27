# mux15

[![xkcd 927: Standards](https://imgs.xkcd.com/comics/standards.png)](https://xkcd.com/927/)

There are 14 competing ways to run terminal sessions and coding agents side by side. mux15 is the 15th. The difference is that it isn't a new multiplexer. It's a sidebar on top of tmux, and every session in it is a tmux session you can attach to without it.

- **It feels like your tmux.** The server your sessions run on loads your `~/.tmux.conf` first, so your prefix, keybindings and plugins work as usual. mux15 then adds its own colors, a new-window button, `mouse on`, `set-clipboard on`, `allow-passthrough on` and bell monitoring. Set `tmux_config_overlay = false` to leave all of that out.
- **It can't break what you already have running.** Your mux15 sessions live on a separate tmux server, `mux15.inner`, on each machine. mux15 doesn't list or change sessions on your default tmux server.
- **It behaves the same on every machine.** mux15 ships its own tmux, so local and remote sessions run on the same version whatever the machine has installed.

## Install

You need Linux or macOS, and OpenSSH to reach other machines. mux15 bundles tmux for x86_64 and arm64. Other platforms need tmux on PATH.

```sh
curl -LsSf https://raw.githubusercontent.com/julsemaan/mux15/main/install.sh | sh
```

Restart your shell, or run `export PATH="$HOME/.local/bin:$PATH"`. Install mux15 the same way on each remote machine where you want sessions. Run the command again to upgrade.

To uninstall:

```sh
curl -LsSf https://raw.githubusercontent.com/julsemaan/mux15/main/install.sh | sh -s -- --uninstall
```

If you already use [uv](https://docs.astral.sh/uv/) 0.8.5 or newer, `uv tool install mux15` works too.

Coming from letee? See [migrating from letee](https://github.com/julsemaan/mux15/blob/main/docs/migrating-from-letee.md).

## Open your first session

1. Run `mux15`. The sidebar is on the left and your session goes on the right.
2. Click `+ add`, or press `C-s +`.
3. Type a name. To pick the host, add its name as a second word, like `api prod`.
4. Press `Enter` on an existing session to open it, or on a `＋` row to create it.

`C-s` is the sidebar's prefix. Your own tmux prefix still works inside the session.

Closing mux15 leaves your sessions running. After a reboot, mux15 [brings them back](https://github.com/julsemaan/mux15/blob/main/docs/usage.md#restore-after-a-restart) with their windows, layout, working directories and pane contents. To attach to one without the sidebar, run `mux15 tmux -L mux15.inner attach -t NAME`.

## See your coding agents

mux15 shows what Claude Code, Codex, Pi and OpenCode are doing in your sessions, and beeps when one needs you. Run this on each machine where your agents run:

```sh
mux15 agents install
```

Restart your agents. In Codex, open `/hooks` and trust the mux15 hooks.

Press `C-s a` to list agents, and `Enter` to open the selected one's exact pane. `C-s j` jumps to the first agent that needs you. See [coding agents](https://github.com/julsemaan/mux15/blob/main/docs/agents.md) for states, alerts and troubleshooting.

## Paste a clipboard image

With the [clipboard integration](https://github.com/julsemaan/mux15/blob/main/docs/configuration.md#remote-image-paste)
installed, copy an image on your laptop and run `mux15 paste-image` in a local or
remote mux15 pane. It saves the image and prints its path. Pi and Docker are not required.

## Essential controls

Everything in mux15 aims to support mouse clicks, use this if you're most comfortable with a mouse.

For keyboard enthusiasts, these are the default keys.

### Sessions

`C-s s` focuses Sessions. Use `j` and `k` to move, and `C-s 1` through `C-s 9` to open the first nine tracked sessions. `C-s Up` and `C-s Down` switch to the previous or next tracked session in manual order, wrapping at either end without showing a hidden sidebar.

### Agents

`C-s a` focuses Agents. Use `j` and `k` to move, then press `Enter` to open the selected agent's pane.

### Find work

`C-s f` or the sidebar's Find button opens a searchable tree of sessions, windows, and agents. Type to filter, use arrow keys to select, and press `Enter` to open. `Ctrl-F` opens category filters; `Space` toggles them and `Enter` returns to results. `Ctrl-C` cancels from either view without changing your sidebar layout or focus. `Esc` does nothing.

### Sessions popup

`C-s +` or the sidebar's Sessions button opens a popup that looks like Find. It lists every host with its sessions, localhost first. Typing searches session and host names. Press `Enter` on a tracked session to switch to it, an untracked session to track and open it, or a `＋` row to create and track a new session. `＋ add host` adds an SSH alias or `user@host` without restarting, and `Ctrl-D` removes the selected host and untracks its sessions.

### Open selection

`Enter` opens the selected session or agent pane.

### Help

`C-s ?` opens the built-in help.

### Quit or Detach

`C-s q` quits the outer mux15 cockpit. Inner tmux sessions keep running.

`C-s d` detaches the outer mux15 cockpit. Inner tmux sessions keep running. Returning to a running cockpit skips SSH preparation and keeps its sidebar running.

## More

- [Configuration](https://github.com/julsemaan/mux15/blob/main/docs/configuration.md)
- [Usage reference](https://github.com/julsemaan/mux15/blob/main/docs/usage.md)
- [Coding agents](https://github.com/julsemaan/mux15/blob/main/docs/agents.md)
- [Development guide](https://github.com/julsemaan/mux15/blob/main/DEVELOPMENT.md)

## License

[Apache License 2.0](https://github.com/julsemaan/mux15/blob/main/LICENSE)
