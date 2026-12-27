# Coding agents

mux15 shows the coding agents running in your tracked sessions, what each one is doing, and which need you. It supports Claude Code, Codex, Pi and OpenCode.

## Set up

Run this on every machine where your agents run, local or remote:

```sh
mux15 agents install
```

It installs the mux15 plugin into each supported agent on PATH, prints one line per agent, and is safe to re-run. Restart your agents afterwards. In Codex, open `/hooks` and trust the mux15 hooks. Codex asks again when an upgrade changes them.

Start an agent inside a tracked session and press `C-s a` to see it. If one is missing, these help:

- `mux15 agents list` prints every agent reporting on the current machine.
- `mux15 agents prune` deletes status files that nothing has updated for a day.

What each integration does:

- **Claude Code and Codex.** The plugin only adds hooks, no model tools or MCP server. The hooks need `mux15` on PATH and do nothing without it. Codex appears after your first prompt.
- **Pi.** An extension, `npm:mux15-pi`. Pi subagents with `PI_SUBAGENT=1` aren't reported.
- **OpenCode.** A plugin, `mux15-opencode`, added to the `plugins` key of `~/.config/opencode/opencode.json`. It requires OpenCode 2 and only reports terminal sessions. If you use `opencode.jsonc`, add it to `plugins` yourself. Child sessions aren't reported.

Claude Code sessions started through the Agent SDK aren't reported, because the app that embeds them already reports for the pane.

## How discovery works

Each agent writes a small JSON file that mux15 reads, over SSH for remote hosts. The first of these that is set decides where:

1. `$MUX15_AGENTS_DIR`
2. `$XDG_STATE_HOME/mux15/agents`
3. `~/.local/state/mux15/agents`

mux15 shows running agents updated in the last 60 seconds, and matches each one to its exact tmux socket and pane. When several agents report the same pane, such as subagents inside a parent, it shows the one that started first. You can't add, remove or reorder agents by hand.

To report another agent, see [agent status files](https://github.com/julsemaan/mux15/blob/main/docs/agent-reporting.md).

## Experimental native Codex

Codex can also report its state through the terminal, with OSC 7501. mux15 uses that where the tmux on the reporting machine supports it, tested at tmux revision `b2a01282069146476ceca974ff255437ff00865e`. These entries need neither the plugin nor remote Python, and replace the plugin's Codex entry in the same pane. To turn it off:

```toml
experimental_native_codex = false
```

Codex's `working`, `blocked`, `idle`, `done` and `error` show as `working`, `input-required`, `idle`, `idle` and `failed`. There is no working duration.

tmux keeps the last report after Codex exits, is suspended or killed, or another program takes over the pane, so an entry can be stale indefinitely. Killing an agent targets the pane's current foreground job. Check the pane before killing a native Codex entry, because that job may be unrelated.

## Agent rows and ordering

An agent row shows the agent name and a second line in the form `<session> · <window name>`. The host remains available for targeting but is not rendered. The active agent name and location stay orange independently of keyboard selection.

Working agents show the duration after their status, such as `working 3m`. The duration uses `task.status_timestamp` when it is usable and falls back to `runtime.updated_at`. If neither optional timestamp is usable, mux15 omits the duration. Other states do not show a duration.

The default Priority order groups known non-idle states before idle and unknown states. Within each group, the most recently observed state transition comes first, followed by tracked session order, numeric window and pane IDs, and agent ID. A bell uses the same recency event as the transition that produced it. Acknowledging the bell clears the marker without changing the order.

Session order ignores transition recency. It sorts by tracked session order, numeric window and pane IDs, and agent ID. Press `Left` or `Right` on the ordering row to switch between Priority and Session.

Each row starts with a semantic status icon. Working uses an animated Braille spinner. Focused selection replaces the icon with `›`, and moving focus away restores it. The icon and status text share their semantic color; the selection cursor stays orange. Attention states remain bold. Idle and canceled states remain dim without color.

| State | Unicode icon | ASCII icon |
| --- | --- | --- |
| `working` | animated Braille spinner | animated `\|/-\` spinner |
| `submitted` | `◷` | `.` |
| `idle` | `○` | `o` |
| `completed` | `✓` | `+` |
| `input-required` | `?` | `?` |
| `auth-required` | `⚿` | `@` |
| `failed` | `✕` | `x` |
| `rejected` | `⊘` | `!` |
| `canceled` | `−` | `-` |
| `unknown` | `?` | `?` |

Set `MUX15_ASCII=1` to use ASCII icons, spinner frames, the `>` selection cursor, and `BELL` alert markers. mux15 also selects ASCII output when the preferred terminal encoding is not UTF-8.

## Exact-pane navigation

Select an agent and press `Enter` to switch to its exact tmux server, window, and pane. mux15 uses the recorded tmux socket and pane ID, so it does not rely on the selected session's current window.

`C-s j` navigates the Agents view and jumps to the first agent using the current Agents ordering without selecting the sidebar pane. An agent is eligible if it has a stored bell alert, regardless of its current state, or its current state is `input-required`, `auth-required`, `failed`, or `rejected`, even without a bell. A healthy hidden sidebar stays hidden, including when the agent is in another session. If the cockpit or sidebar is invalid, mux15 recreates it and may restore the normal split layout. It clears only that agent's alert after a successful exact-pane switch. If no agent is eligible, mux15 reports `no agents need attention` in Agents and leaves the right pane focused.

## Terminating an agent

With Agents focused, press `x` on the selected agent. Confirm the action. mux15 sends `SIGTERM` to the foreground process group in the exact pane and leaves the pane and its interactive shell alive. The same action is available from the agent's native tmux `Kill` menu with a right-click.

Idle panes are protected. If the foreground process group is the pane shell's group, mux15 refuses the action instead of terminating the shell. The same exact-pane and shell protection rules apply to local and remote agents.

## Agent alerts

When a tracked agent changes from `working` to one of these states, mux15 beeps once and marks that exact pane and agent:

- `idle`
- `completed`
- `input-required`
- `auth-required`
- `failed`
- `rejected`
- `canceled`

The marker is a red `!` in both normal and ASCII mode. Initial discovery does not create an alert.

The marker survives later state changes until one of these happens:

- the exact pane opens
- the pane is already active during discovery
- the agent disappears from discovery
- the sidebar restarts

Alerts are tied to the exact pane and agent ID. Two panes with the same agent ID remain separate.
