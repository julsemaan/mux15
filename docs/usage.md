# Usage reference

## Start and attach to a cockpit

`mux15` creates or attaches to a dedicated outer tmux server. The outer server uses the `mux15@v1` socket and `mux15` session by default. A named cockpit uses the `mux15@v1-<name>` socket. Reopening the same name runs `attach -d`, moving that cockpit to the newest terminal.

The cockpit and the inner sessions use mux15's bundled tmux, so remote hosts need mux15 installed. If a host lacks it, its sessions show `mux15 missing`. Press `i` on that screen to install the latest mux15 over SSH; the host needs `curl`. You can also run the install command shown on the screen yourself. Sessions connect once mux15 is installed. You can also add a new session on a host without mux15; it opens that install screen. Inside mux15 sessions, `tmux` resolves to the bundled binary. Platforms without a bundle use tmux from PATH.

The outer server manages the layout and keeps recently visited remote terminals in detached windows:

- the left pane runs the mux15 sidebar and is 40 columns wide by default
- the right pane attaches to the selected local or remote tmux session
- outer status is off
- standard outer tmux prefix bindings are disabled
- the outer prefix is `C-s` by default

Inner local and remote sessions keep their normal tmux prefix and bindings. They remain alive when you switch away from them. `C-s C-s` forwards the outer prefix to the inner session.

`C-s h` toggles between the expanded sidebar and a five-column compact strip, plus tmux's divider. The sidebar process stays alive, so selection, polling, and alerts continue. Set `sidebar_collapse_mode = "hidden"` to retain the old right-pane zoom behavior. Fresh cockpits start expanded.

The compact strip shows session numbers, including numbers beyond 9, and agents as a status icon, a space, and two display columns of their name. Working agents keep their spinner even when selected. `!` marks alerts. Click entries to switch without expanding; wheel-scroll each section to reach overflow entries. Titles, metadata, management controls, and agent ordering are omitted.

`C-s h` and the top `»` button, or `>>` in ASCII mode, expand and focus the right pane. `C-s s` and `C-s a` expand and focus Sessions or Agents. Management actions expand before showing controls, menus, or prompts. Focus alone does not expand the strip, and returning to the right pane does not collapse it. Session shortcuts, alert jumps, and agent cycling preserve compact mode.

## Returning to a remote session

mux15 shows the parked screen first. It holds keystrokes until the remote confirms that the same tmux client is still in the requested session and any requested window or pane is selected. If verification fails or you switch again, mux15 discards that input. Image paste starts separately and may take another moment.

Parked terminals stay attached, receive output and can ring the sidebar bell. They use memory and SSH channels, and their terminal size can affect other clients of the same session. The image-paste bridge stops when you leave. Detaching also stops it, and reattaching checks the client again.

After 10 minutes idle or when the [cache limits](configuration.md#remote-session-cache) are reached, mux15 closes parked clients without killing their inner sessions. Quitting closes all of this cockpit's clients. Healthy SSH masters can outlive the cockpit and be reused on the next start.

## Inner tmux servers

Managed local and remote sessions run on a dedicated tmux server named `mux15.inner` on each host. Named outer cockpits on the same host share those inner sessions. The ordinary tmux default server is outside mux15's scope. Sessions there keep running but are not discovered or changed.

## Open file links in Neovim

Ctrl-click an OSC 8 link such as `mux15-open:///home/me/project/file%20name.py?line=12` inside an inner session. The path is absolute on that session's host, percent-encoded as UTF-8. `line` is optional and must be positive. Links cannot select a host, socket, pane, or editor. Ordinary web links and other mouse events pass through unchanged. This requires the tmux overlay, tmux 3.4 or newer, and a terminal that forwards Ctrl-click mouse events.

The updated `julsemaan/nvim-profile` registers each editor automatically. Restart existing Neovims after installing it. Other profiles must register `v:servername` in the pane-local option `@mux15_nvim_socket` on the exact server and pane from `$TMUX` and `$TMUX_PANE`, and clear their own registration on exit. Register the absolute `v:progpath` in `@mux15_nvim_executable` too, so the tmux server does not need Neovim on PATH. Older socket-only registrations require `nvim` on the server's PATH.

mux15 checks only the clicked pane's window. Exactly one registered Neovim must respond. Stale registrations are ignored; zero or multiple live editors produce an error without changing focus. If the file is already visible in a Neovim tab, mux15 focuses the window showing it. Otherwise, it opens the file in a new tab, reusing any hidden buffer without losing unsaved edits. mux15 focuses the editor pane only after a successful RPC. Lines past EOF select the last line; links without a line leave the cursor in place when reusing a window.

For manual use, supply the actual source pane and absolute inner socket:

```sh
mux15 open-file --socket /tmp/tmux-1000/mux15.inner --pane %3 'mux15-open:///home/me/project/main.py?line=12'
```

Remote attachments deploy the opener beside the overlay at `~/.config/mux15/open_file.py`, including attachments to existing sessions. Remote hosts need Python 3.11 or newer and the updated Neovim registration. Deploy matching mux15 versions locally and remotely, then reattach to refresh the overlay and helper. Start fresh Pi sandboxes after installing the profile's mount-aware file-link extension.

## Restore after a restart

mux15 saves every session on `mux15.inner` with a bundled copy of [tmux-resurrect](https://github.com/tmux-plugins/tmux-resurrect). A running sidebar saves a host when its windows or panes change, and at least once a minute otherwise. When that host's `mux15.inner` starts again after a reboot or crash, the next session mux15 opens or creates there brings back every saved session: windows, pane layout, working directories, pane contents, and the programs resurrect restarts by default (`vim`, `less`, `htop` and a few others). Any other program that was running gets typed at the prompt, and runs only when you press Enter. On macOS only single-word commands are saved. This works for local and SSH hosts. A remote host needs mux15 installed, just like for attaching.

Remote recovery runs in the background. The selected pane shows elapsed time and affected sidebar sessions show `restoring…`. You can switch sessions or hosts while it finishes. Recovery only attaches automatically if you are still waiting there; it never switches you back. If recovery fails, mux15 reports the failure and tries opening the selected session without restoring. Select it again to retry.

To restart more programs, set `@resurrect-processes` in your `~/.tmux.conf`, which `mux15.inner` loads. For example, to resume Claude Code sessions:

```tmux
set -g @resurrect-processes '"~claude->claude --continue"'
```

`set -g @resurrect-processes false` stops mux15 from restarting or typing any program.

Saves live in `${XDG_STATE_HOME:-~/.local/state}/mux15/resurrect` on each host, readable only by you. They include each pane's scrollback, so anything printed in a pane ends up on disk. Set `session_restore_pane_contents = false` to stop saving it and delete what was saved. Changes made while no sidebar runs for a host are not saved. Don't enable `@continuum-restore` on `mux15.inner`; mux15 already decides when to restore. Turn the feature off with `session_restore = false` in the [configuration](https://github.com/julsemaan/mux15/blob/main/docs/configuration.md).

## Named cockpits

Use `-L <name>` to run independent outer tmux servers:

```sh
mux15 -L work
mux15 -L personal
mux15 list-servers
mux15 -L work kill-server
```

`list-servers` shows running, verified mux15 servers and whether each is attached. `kill-server` removes only the selected outer cockpit. Its tracked inner sessions and persisted state survive.

## CLI commands

The default prefix for these examples is `C-s`. `-L <name>` selects a named outer server and must appear before the command.

| Command | Action |
| --- | --- |
| `mux15` or `mux15 cockpit` | Launch or attach the cockpit. |
| `mux15 version` | Print the mux15 version. |
| `mux15 build-info` | Print the version, commit, commit date, branch, and whether this is a release or dev build. |
| `mux15 init` | Create missing `config.toml` and `wrapper.tmux.conf` files. |
| `mux15 list` | List discovered local and remote targets. |
| `mux15 list --json` | Print tracked sessions with their windows and agents, as the sidebar last saw them. |
| `mux15 find-work` | Open Find in an existing cockpit. |
| `mux15 add-session` | Open the Sessions popup in an existing cockpit. |
| `mux15 list-servers` | List running verified mux15 outer servers. |
| `mux15 agents install` | Install the mux15 plugin into supported coding agents on PATH. See [coding agents](https://github.com/julsemaan/mux15/blob/main/docs/agents.md). |
| `mux15 agents list` | List the agents reporting on this machine. |
| `mux15 agents prune` | Delete agent status files not updated for a day. |
| `mux15 migrate-letee` | Copy letee's settings and saved sessions. See [migrating from letee](https://github.com/julsemaan/mux15/blob/main/docs/migrating-from-letee.md). |
| `mux15 focus-sidebar [region]` | Focus or reopen the sidebar and inject a sidebar action. With no region, focus Sessions. |
| `mux15 switch <target>` | Switch the right pane to a target. Add `--window @N` or `--pane %N` for an exact window or pane. |
| `mux15 switch-session <1-9>` | Switch to a numbered tracked target. |
| `mux15 create local <session>` | Create a local tmux session, then switch to it. |
| `mux15 create ssh <host> <session>` | Create a remote tmux session, then switch to it. |
| `mux15 kill <target>` | Kill a target tmux session and remove it from the selected server's tracked list. |
| `mux15 rename <target> <new-session>` | Rename a tracked target and update that target in the selected server. |
| `mux15 track <target>` | Track a target without switching to it, creating it if missing. |
| `mux15 untrack <target>` | Stop tracking a target without killing it. |
| `mux15 move <target> <slot>` | Move a tracked target to a slot, counting from 1. |
| `mux15 kill-agent <target> <pane-id>` | Send `SIGTERM` to the foreground job of a pane. The shell survives. |
| `mux15 host add <host>` / `host remove <host>` / `host list` | Edit or print `hosts` in `config.toml`. `remove` also untracks the host's sessions. |
| `mux15 kill-server` | Kill the selected outer mux15 server. |
| `mux15 tmux [args...]` | Run mux15's tmux with the arguments unchanged, for example `mux15 tmux -L mux15.inner ls`. `-L` after `tmux` goes to tmux. `--target <target>` right after `tmux` runs the command on that target's host against `mux15.inner`. |

The optional `region` for `focus-sidebar` is `sessions`, `agents`, `add`, `remove`, `kill`, `alert`, `previous_agent`, `next_agent`, `previous_session`, or `next_session`.

`mux15 sidebar` is the sidebar worker command started by the cockpit. It is not normally run by hand.

Targets use one of these forms:

```text
local:<session>
ssh:<host>:<session>
here:<session>
```

`here:` is the machine you run the command on. See [mux15 from a coding agent](agent-cli.md) for scripting examples.

New session names and rename destinations must match `[A-Za-z0-9_-]{1,64}`: 1–64 ASCII letters, digits, underscores, or hyphens. Leading hyphens are allowed. Invalid names are rejected, never sanitized, because tmux changes dots in session names.

`switch` and the sidebar use outer tmux `respawn-pane` on the right pane. The real tmux sessions stay alive. `rename` requires a tracked target and updates only the selected outer server after the tmux rename succeeds. `-L <name>` applies to the cockpit, tracked-session commands, and `kill-server`; `list-servers` discovers running verified mux15 servers independently of the selected name.

## Sidebar keys

The keys below are the defaults. They use the default outer prefix, `C-s`.

### Outer controls

| Key | Action |
| --- | --- |
| `C-s s` | Show the sidebar and select the active session in Sessions without switching. Recreate it if it was quit. |
| `C-s +` | Open the Sessions popup without changing the sidebar layout. |
| `C-s a` | Show the sidebar and select the active agent in Agents without switching. Recreate it if it was quit. |
| `C-s f` | Open Find without changing the sidebar layout. |
| `C-s Left` / `C-s Right` | Jump to the previous or next agent in displayed order across tracked sessions, wrapping at both ends. |
| `C-s Up` / `C-s Down` | Switch to the previous or next tracked session in persisted manual order, wrapping at both ends. |
| `C-s r` | Remove the active right-pane session from mux15 without killing its tmux session. |
| `C-s x` | Kill and remove the active right-pane session after `y/N` confirmation. The right pane returns to the startup help screen. |
| `C-s j` | Jump to the first agent in the current Agents ordering with a stored bell alert or an `input-required`, `auth-required`, `failed`, or `rejected` state, including across sessions. A healthy compact or hidden sidebar stays in its current mode. If recovery recreates an invalid cockpit, the normal split layout may return. With no eligible agent, report `no agents need attention` and leave the right pane focused. |
| `C-s w` | Focus the right pane. |
| `C-s h` | Collapse or expand the sidebar and focus the right pane. Set `sidebar_collapse_mode = "hidden"` for hide/show behavior. |
| `C-s q` | Quit the outer mux15 session. |
| `C-s ?` | Show help in the right pane. |
| `C-s d` | Detach the outer mux15 session. |
| `C-s C-s` | Forward `C-s` to the inner session. |
| `C-s 1` through `C-s 9` | Switch directly to a numbered tracked target. |

Session and agent cycling preserve compact or hidden mode and do not focus the sidebar. Recovery of an invalid cockpit may restore the split layout. Without an active listed agent, Right opens the first agent and Left the last. With no agents, neither changes the current pane.

Without an active tracked session, Down opens the first tracked session and Up the last. With no tracked sessions, neither changes the current pane. Session cycling includes all tracked sessions and sessions beyond the first nine slots.

The focus commands reveal the selected row even after scrolling. Without a matching active entry, Sessions selects its first row, or the Sessions button when empty, and Agents selects the ordering row. Sessions popup focus behavior is unchanged.

### Sidebar controls

| Key | Action |
| --- | --- |
| `j` / `k` or arrow keys | Move the selection pointer, `›`, in the focused region. |
| `Enter` | Switch to the selected session or exact agent pane, or activate the selected Sessions button. |
| `e` | Rename the selected available tracked session. |
| `r` | Remove the selected target without killing it. |
| `K` / `J` | Move the selected tracked target up or down without wrapping. |
| `x` in Sessions | Kill and remove the selected tracked session after confirmation. Killing the active session returns the right pane to the startup help screen. |
| `x` in Agents | Terminate the selected agent foreground job with `SIGTERM` after confirmation. The pane and shell survive. |
| `[` / `]` | Increase or decrease the Agents share by the configured percentage points for the current run. |
| `Left` / `Right` | Cycle agent ordering, Priority or Session, when the ordering row is selected. |
| `Esc` / `Ctrl-C` | Cancel prompts and filters. |

`›` marks keyboard selection and left-pane focus. The mint reverse highlight marks the active session independently. An unfocused sidebar hides the pointer while preserving selection, viewport, colors, and the active-session highlight.

These controls stay fixed and cannot be remapped: `Enter`, `Esc`, `Ctrl-C`, arrow keys, `Backspace`, mouse events, confirmation `y/N` prompts, internal function keys `F3` through `F12`, and session slots `1` through `9`. See [configuration](https://github.com/julsemaan/mux15/blob/main/docs/configuration.md) for keybinding changes.

The cockpit sends internal `F6` then `F3` for previous session and `F6` then `F4` for next session. Agent cycling uses `F7` then `F12` or `F5`. These sequences are independent of custom outer bindings.

## Find work

Press `C-s f`, click Find in the sidebar, or run `mux15 find-work` to open the finder popup. For a named cockpit, use `mux15 -L work find-work`. Find requires an existing cockpit and leaves an expanded, compact, or hidden sidebar unchanged. Canceling restores the original focus; opening a destination focuses the right pane.

The tree groups sessions, their windows, and agents. Type to filter by name or full path, including the host and parent session. Matching ignores case and matches letters in order within each space-separated term. Terms can appear in either order: `mux15 fix/123` and `fix/123 mux15` find the same destinations. Exact and contiguous matches rank ahead of scattered letters.

| Control | Action |
| --- | --- |
| `Up` / `Down` | Select a row. |
| `Tab` | Expand or collapse the selected branch. |
| `Ctrl-T` | Cycle All, Sessions, Windows, and Agents scopes. |
| `Ctrl-F` or click the filter summary | Open the filter checklist. |
| `Enter` | Open the selected destination. |
| `Left` / `Right`, `Home` / `End` | Move the query cursor. |
| `Backspace` / `Delete` | Edit the query. |
| `Ctrl-U` | Clear the query. |
| `Ctrl-C` | Cancel from results or filters. |
| `Esc` | No action. |

The filter summary always shows the active categories, or `none`. In the checklist, use `Up` / `Down` and `Space`, or click checkboxes, to select Needs attention, Running, Finished, or Idle/unknown. Scroll to reach more choices or Clear filters. Changes apply immediately. Only `Enter` returns to results, preserving the query, scope, and selections. On Clear filters, `Enter` also clears all categories. `Ctrl-F` leaves the checklist open, `Esc` does nothing, and `Ctrl-C` cancels Find.

Needs attention matches the agents eligible for `prefix+j`: stored agent alerts, or agents awaiting input or authentication, failed, or rejected. Session bells alone do not qualify. Running matches working or submitted agents; Finished matches completed or canceled agents. Idle/unknown matches idle or unknown agents. Categories can overlap because of stored alerts. Selected categories match any of those categories; selecting none shows all destinations. Sessions and windows qualify through matching agents, but unrelated branches stay hidden.

Each checklist label shows a count, such as `Running · 2`. Counts follow the text query and live updates, regardless of the selected scope, categories, or collapsed branches. Each agent counts once per matching category. Zero-count categories remain selectable. Filters combine with text search and every scope. Find remembers scope and categories per cockpit, even after cancellation. Saved filters from the older state-and-bell checklist reset to none.

Live updates keep the selected destination visible even if it stops matching. Changing the query, scope, or filters chooses a fresh match. Clearing filters restores normal browsing expansion.

Missing destinations are unavailable in Find and cannot be opened there. The Sessions sidebar retains its existing missing-session recovery: select a missing session and press `Enter` to recreate it.

## Tracked sessions and ordering

The Sessions view lists tracked sessions in persisted manual order. The first nine sessions receive shortcut numbers. `K` and `J` update the order without wrapping.

Tracked sessions persist in `~/.config/mux15/sessions` for the default server and `~/.config/mux15/servers/<name>/sessions` for named servers. Configuration, hosts, prefix, dimensions, timeout, and SSH settings stay shared across named servers. Tracked sessions, ordering, the active target, alerts, and cockpit panes stay isolated. The same inner session can be tracked by multiple servers, so overlapping servers can show duplicate alerts.

At startup and during discovery, mux15 automatically recreates absent tracked sessions when their host is reachable. The active session is reattached; inactive sessions are recreated in the background without switching the right pane or changing sidebar selection. Unreachable hosts keep their connecting or reconnecting status until discovery recovers. Recreation starts a new shell, not the processes or pane contents from the old session.

Remove a session from tracking to stop automatic recreation. Killing through mux15 also removes it from that cockpit's tracked list. Another cockpit still tracking the same inner session can recreate it. Killing a tracked session outside mux15 causes it to be recreated. Prefix remove/kill actions use the active right-pane target, never the sidebar selection. For these actions, absent or untracked active targets show a status message and do nothing.

## Sessions popup

Press `C-s +`, click Sessions in the title bar, or run `mux15 add-session` to open the Sessions popup. Like Find, it needs an existing cockpit and leaves the sidebar layout unchanged.

- The tree lists localhost, then each host from `config.toml`, with every session discovered on its `mux15.inner` server. Tracked sessions are marked. Unavailable hosts show why and list no sessions. `Tab` collapses or expands a host.
- Typing searches session and host names. With one word, each reachable host gets a `＋` row to create a session with that name. With more words, the first word is the name and the rest narrow creation to hosts they all match. For example, `api prod` offers `api` on `prod` only.
- `Enter` on a tracked session switches to it. `Enter` on an untracked session tracks it and switches to it. `Enter` on a `＋` row creates, tracks, and switches to the new session. The footer names what `Enter` does to the selected row.
- `＋ add host` prompts for an SSH alias or `user@host` and adds it to `hosts` in `config.toml`. The host shows as `connecting…` until discovery reaches it.
- `Ctrl-D` on a remote host removes it from `hosts` and untracks its sessions after a `y/N` prompt. Localhost can't be removed.
- Right-click a row for a menu styled like the sidebar's. A session's menu has `Switch` (or `Track and open`), `Rename` for tracked sessions, and `Kill`, which kills without a further prompt. A host's menu has `Expand` or `Collapse` and `Remove host`. Hovering highlights an item. Pick one with its key, `Up` / `Down` and `Enter`, or a click. `Esc`, `q`, or a click outside closes it.
- Kill and rename keep the popup open. In the rename and add-host fields, `Esc` goes back to the search.
- `Ctrl-C` cancels. In the search, `Esc` does nothing.

### Authenticate a host

A host that needs you to type something shows `auth failed` or `unknown host key`, with `↵ to fix` beside it in the sidebar. Press `Enter` on it in the Sessions popup, or on one of its sessions in the sidebar, and answer the SSH prompts. Its sessions then connect without a restart. Password and 2FA logins need `persistent_ssh = true`, the default, so later connections can reuse the authenticated one.

A host showing `host key changed` no longer presents the key in your `known_hosts`. Press `Enter` on it to see ssh's warning, which names the file and line of the old key. If you expected the change, for example after a reinstall, verify the new fingerprint through a trusted channel before you remove that entry and authenticate again. mux15 never edits `known_hosts`.

## Mouse controls

- Left-button press on a session or agent row selects and switches immediately. Release and incidental movement do nothing.
- Right-click a tracked session to open the native tmux menu for rename, remove, or kill with confirmation. Right-click does not switch sessions.
- Click a tracked session's `↕` handle, or `:` in ASCII mode, hover the destination, then click the destination row to move it. The source and insertion target highlight while moving.
- Press `Esc`, click the background, or click the source handle again to cancel a move. Hovering `↑ more` or `↓ more` auto-scrolls.
- Right-click an agent to open the native tmux `Kill` menu. Confirmation sends `SIGTERM` to the foreground process group while the pane and shell survive. Right-click does not switch the session or agent pane.
- Click Sessions in the title bar to open the Sessions popup.
- Click `‹ back`, or `< back` in ASCII mode, in the Rename top bar to go back, like `Esc`.
- Wheel over Sessions or Agents scrolls the region under the pointer without keyboard focus or changing selection.
- Right-pane mouse events are forwarded by outer tmux to mouse-aware applications.
- Live border dragging is disabled, so text selection can cross the sidebar divider without resizing it.

Tmux mouse capture may require holding `Shift` for terminal-native text selection.

## ASCII mode

Set `MUX15_ASCII=1` for text-only labels, icons, spinner frames, cursors, and ellipses. mux15 also selects ASCII output when the preferred terminal encoding is not UTF-8.

## Debug logging

Set `MUX15_DEBUG_LOG` to an absolute file path to enable opt-in JSONL diagnostics. Logging is off when unset. For a fresh default or named cockpit:

```sh
MUX15_DEBUG_LOG="$HOME/.local/state/mux15/debug.jsonl" mux15
MUX15_DEBUG_LOG="$HOME/.local/state/mux15/work-debug.jsonl" mux15 -L work
```

An existing tmux server keeps its environment and running sidebar. Setting the variable on an attach command alone does not enable that sidebar. The simplest option is to recreate only the outer cockpit:

```sh
mux15 -L work kill-server
MUX15_DEBUG_LOG="$HOME/.local/state/mux15/work-debug.jsonl" mux15 -L work
```

Omit `-L work` for the default cockpit. Inner sessions and tracked-session files survive. To keep the existing outer cockpit instead, use the same tmux executable as the cockpit, set its environment, then restart its sidebar:

```sh
socket=mux15@v1-work                  # use mux15@v1 for the default cockpit
log="$HOME/.local/state/mux15/work-debug.jsonl"
tmux -L "$socket" set-environment -g MUX15_DEBUG_LOG "$log"
left=$(tmux -L "$socket" show-options -qv -t mux15 @mux15_sidebar_pane)
tmux -L "$socket" respawn-pane -k -t "$left"
MUX15_DEBUG_LOG="$log" mux15 -L work  # reattach and install the diagnostic exit hook
```

Restarting the sidebar resets its transient UI state. Reattaching updates the native pane-death hook; restarting the sidebar alone does not. New CLI commands also need `MUX15_DEBUG_LOG` in their own environment. To disable collection, unset it in both environments, restart the sidebar and reattach without it, or recreate the outer cockpit without it.

Reproduce the problem, note the time, cockpit name, target and action, then preserve the log with the mux15 version and relevant timing settings. Detaching does not stop collection. Logs append across runs, so use a new path per reproduction. Include events before and after the failure, not just `error` records. Input, effects, discovery, status samples, rendering and attachments carry correlation IDs. Status results map each source's discovery request to the accepted snapshot; `sidebar_entry_draw` identifies visible entries. Error IDs link observations and exception chains. `attachment_started` means tmux accepted the respawn, not that SSH connected successfully. Mouse startup state and `mouse_recovery_candidate` events help diagnose missed clicks. An unpaired release inside the sidebar is recovered as a click, so it appears as an `activate` decision without a preceding press.

Logs contain host/session names, agent IDs, sidebar keystrokes, mouse coordinates and terminal metadata. They omit raw subprocess output, attachment shell commands, agent status payloads, exception messages and locals. Error records retain exception types and source coordinates. Review logs before sharing; they are not anonymous. Files are owner-readable/writable, but parent-directory permissions are not tightened.

The asynchronous logger queues at most 4096 items and drops excess records rather than blocking the application. Later records report the cumulative `dropped_records` count. Flush and shutdown each wait at most one second. Capacity, timeout and sink failures share one warning per logger; records may be lost, including on abrupt termination. Logs have no rotation or file-size limit, so stop collection after reproducing. See [Development guide](../DEVELOPMENT.md#diagnostic-coverage) for event coverage and limits.
