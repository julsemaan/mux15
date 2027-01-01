# Agent status files

This is how an agent tells mux15 what it is doing. Read it to add support for another agent. For the agents mux15 already supports, see [coding agents](https://github.com/julsemaan/mux15/blob/main/docs/agents.md).

Each running agent owns one file, `<agent_id>.json`, in `${MUX15_AGENTS_DIR:-${XDG_STATE_HOME:-~/.local/state}/mux15/agents}`:

```json
{
  "schema_version": "mux15/v1alpha1",
  "agent_id": "pi-7d5d6ca5e54c44cfb9e8d5acfd3c71a1",
  "agent_name": "pi",
  "runtime": {
    "lifecycle": "running",
    "started_at": "2026-06-20T16:30:00Z",
    "updated_at": "2026-06-20T16:45:00Z",
    "last_activity_at": "2026-06-20T16:44:52Z",
    "pid": 12345,
    "workspace": "/home/you/src/project"
  },
  "goal": {
    "summary": "refactor scheduler tests",
    "updated_at": "2026-06-20T16:30:10Z",
    "source": "initial-prompt"
  },
  "task": {
    "state": "working",
    "summary": "update flaky scheduler assertions",
    "status_timestamp": "2026-06-20T16:44:55Z"
  },
  "x_meta": {
    "tmux_socket": "/tmp/tmux-1000/mux15.inner",
    "tmux_pane": "%3",
    "session": "0197c1f2-6d0e-7c3a-9b1e-3f5a2c7d8e90"
  }
}
```

The [JSON schema](https://github.com/julsemaan/mux15/blob/main/docs/agent-record.schema.json) lists every field. Unknown fields are ignored.

## Fields that matter

- `agent_id` is unique per running agent and safe as a file name. Use a random ID. PIDs repeat across containers.
- `runtime.lifecycle` is `running`, `stopped` or `unknown`. mux15 only shows `running`.
- `runtime.started_at` never changes while the agent runs. mux15 uses it to pick the owner when several agents share a pane.
- `runtime.updated_at` changes on every write. After 60 seconds without one, mux15 treats the agent as gone.
- `goal` is what the session is for, usually its first prompt. It survives idle periods.
- `task` is the current work. Leave it out when the agent is idle. `idle` and `stale` are worked out by the reader and never written.
- `x_meta.tmux_socket` and `x_meta.tmux_pane` come from `TMUX` and `TMUX_PANE`. Without both, mux15 can't show the agent.
- `x_meta.session` is the ID the agent's resume option takes. mux15 uses it to reopen Claude Code, Codex, Pi and OpenCode sessions after a restart. Write it only once the session has a conversation to reopen.

`task.state` is one of:

| State | Meaning |
| --- | --- |
| `working` | generating or running tools |
| `submitted` | work is queued or running in the background |
| `input-required` | waiting for an answer or a permission |
| `auth-required` | waiting for a login or credential |
| `completed`, `failed`, `canceled`, `rejected` | how the last task ended |
| `unknown` | none of the above can be determined |

## Writing the file

- Write to a randomly named temporary file in the same directory, then rename it over the old one.
- Write on every state change, and at least every 30 seconds. The mux15 integrations use 20.
- Use UTC timestamps ending in `Z`.
- Delete the file when the agent exits.

The [integrations](https://github.com/julsemaan/mux15/tree/main/integrations) for Pi and OpenCode are single-file examples.
