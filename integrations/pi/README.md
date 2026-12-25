# mux15-pi

Shows your [Pi](https://pi.dev) sessions and what they are doing in [mux15](https://github.com/julsemaan/mux15).

`mux15 agents install` sets it up. To install it yourself:

```bash
pi install npm:mux15-pi
```

Then run `/reload` or restart Pi.

Another extension can override the reported task by emitting `mux15:profile` on `pi.events` with `{ task, x_meta }`. The fields are described in [agent status files](https://github.com/julsemaan/mux15/blob/main/docs/agent-reporting.md).
