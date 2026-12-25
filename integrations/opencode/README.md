# mux15-opencode

Shows your [OpenCode](https://opencode.ai) sessions and what they are doing in [mux15](https://github.com/julsemaan/mux15).

`mux15 agents install` sets it up. To install it yourself, add it to `opencode.json` and restart OpenCode:

```json
{
  "$schema": "https://opencode.ai/config.json",
  "plugin": ["mux15-opencode"]
}
```

It writes [agent status files](https://github.com/julsemaan/mux15/blob/main/docs/agent-reporting.md) and has no dependencies.
