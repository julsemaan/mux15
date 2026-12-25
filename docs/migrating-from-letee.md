# Migrating from letee

mux15 is the new name of letee. It also includes agent-status, which is no longer a separate install. The two run side by side, so you can move over when it suits you.

1. [Install mux15](https://github.com/julsemaan/mux15/blob/main/README.md#install) on your machine and on every remote host letee uses.
2. On your machine, before starting mux15, run:

   ```sh
   mux15 migrate-letee
   ```

3. Run `mux15`.
4. Run `mux15 agents install` on each machine and restart your agents. Then remove the old agent-status plugin from each agent.
5. When you no longer need letee, quit it, end its sessions and uninstall it.

The command copies your settings, your tracked sessions and the last save of your sessions, here and on each configured host. It asks letee for a fresh save first. It prints one line per host, and changes nothing in letee.

## Limits

- **Running programs don't move.** You get the same windows, layout, directories and scrollback in new shells. The originals keep running in letee until you end them.
- **It won't overwrite mux15.** It refuses if mux15 already has settings, and skips a host that already has saved mux15 sessions. `--force` replaces both. It always refuses where mux15 sessions are running.
- **A failed host needs a second run.** Fix the problem, then run `mux15 migrate-letee --force` before you start using mux15, because it copies everything again.
- **Your own files are yours to update.** In your tmux, shell and editor config, rename `@letee_*` options to `@mux15_*`, `LETEE_*` variables to `MUX15_*`, and `letee-open://` links to `mux15-open://`. This includes the copied `wrapper.tmux.conf`.
