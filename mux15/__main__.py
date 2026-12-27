from __future__ import annotations

import argparse
import getopt
from pathlib import Path
import os
import shutil
import signal
import subprocess
import sys

from . import __version__, agent_requests, agents, build_info, config, cockpit, diagnostics, migrate_letee, open_file, operations, resurrect, runtime, sessions, tmux
from .config import ensure_config
from .discovery import discover
from .entrypoint import run_warm
from .names import (
    DEFAULT_SERVER,
    Target,
    normalize_server,
    parse_target,
    server_socket,
    validate_server,
)
from .workspace import workspace_from_json, workspace_to_cli_json


def _tmux_id(value: str) -> str:
    if not value:
        raise argparse.ArgumentTypeError("must not be empty")
    return value


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="mux15")
    parser.add_argument("-L", dest="server", metavar="SERVER", help="select named mux15 server")
    sub = parser.add_subparsers(dest="command")

    sub.add_parser("cockpit", help="launch or attach cockpit")
    sub.add_parser("version", help="show mux15 version")
    sub.add_parser("build-info", help="show the commit, date, branch and release status of this build")
    sub.add_parser("paste-image", help="save the laptop clipboard image and print its path")
    open_file.add_arguments(sub.add_parser("open-file", help="open a file link in this window's Neovim"))
    sub.add_parser("sidebar", help=argparse.SUPPRESS)
    sub.add_parser("finder", help=argparse.SUPPRESS)
    sub.add_parser("adder", help=argparse.SUPPRESS)
    for name in ("auth-host", "auth-host-prompt"):
        sub.add_parser(name, help=argparse.SUPPRESS).add_argument("host")
    sub.add_parser("tmux-path", help=argparse.SUPPRESS)
    install_remote = sub.add_parser("install-remote", help=argparse.SUPPRESS)
    install_remote.add_argument("host")
    install_remote.add_argument("session")
    paste = sub.add_parser("paste-bridge", help=argparse.SUPPRESS)
    paste_sub = paste.add_subparsers(dest="paste_action", required=True)
    paste_prepare = paste_sub.add_parser("prepare")
    paste_prepare.add_argument("key")
    paste_prepare.add_argument("tmux_base_json")
    paste_attach = paste_sub.add_parser("attach")
    paste_attach.add_argument("session")
    paste_attach.add_argument("tmux_base_json")
    paste_attach.add_argument("attach_command")
    resurrect_parser = sub.add_parser("resurrect", help=argparse.SUPPRESS)
    resurrect_parser.add_argument("action", choices=("restore", "save", "forget"))
    resurrect_parser.add_argument("--no-pane-contents", action="store_true")
    sub.add_parser("tmux", help="run mux15's tmux with the given arguments, on another host with --target <target> first", add_help=False)
    sub.add_parser("find-work", help="find a session, window, pane, or agent")
    sub.add_parser("add-session", help="open the Sessions popup to manage sessions and hosts")
    attachment_exit = sub.add_parser("attachment-exited", help=argparse.SUPPRESS)
    for field in (
        "right_pane", "attachment_id", "generation", "target", "agent_id",
        "switch_id", "exit_status", "exit_signal", "expected_death",
    ):
        attachment_exit.add_argument(field)
    attachment_exit.add_argument("--parent-run-id")
    sub.add_parser("toggle-sidebar", help="collapse/expand cockpit sidebar")
    focus_sidebar = sub.add_parser("focus-sidebar", help="focus/open cockpit sidebar")
    focus_sidebar.add_argument(
        "region",
        nargs="?",
        choices=("sessions", "agents", "add", "remove", "kill", "alert", "previous_agent", "next_agent", "previous_session", "next_session"),
        default="sessions",
    )
    sub.add_parser("init", help="create missing config files")
    list_parser = sub.add_parser("list", help="list discovered targets")
    list_parser.add_argument("--json", action="store_true",
                             help="print tracked sessions with their windows and agents, as the sidebar last saw them")
    sub.add_parser("list-servers", help="list running mux15 servers")
    sub.add_parser("kill-server", help="kill selected mux15 server")

    switch = sub.add_parser("switch", help="switch cockpit target")
    switch.add_argument("target")
    exact = switch.add_mutually_exclusive_group()
    exact.add_argument("--window", metavar="WINDOW_ID", type=_tmux_id, help="open this window, such as @3")
    exact.add_argument("--pane", metavar="PANE_ID", type=_tmux_id, help="open this pane, such as %%5")

    switch_star = sub.add_parser("switch-session", help="switch to numbered tracked target")
    switch_star.add_argument("slot", type=int, choices=range(1, 10))

    kill_parser = sub.add_parser("kill", help="kill target tmux session")
    kill_parser.add_argument("target")

    rename_parser = sub.add_parser("rename", help="rename target tmux session")
    rename_parser.add_argument("target")
    rename_parser.add_argument("new_name")

    track = sub.add_parser("track", help="track target without switching, creating it if missing")
    track.add_argument("target")

    untrack = sub.add_parser("untrack", help="stop tracking target without killing it")
    untrack.add_argument("target")

    move = sub.add_parser("move", help="move tracked target to a numbered slot")
    move.add_argument("target")
    move.add_argument("slot", type=int)

    kill_agent = sub.add_parser("kill-agent", help="terminate the foreground job in a target's pane")
    kill_agent.add_argument("target")
    kill_agent.add_argument("pane", metavar="pane-id")

    host = sub.add_parser("host", help="manage configured SSH hosts")
    host_sub = host.add_subparsers(dest="host_action", required=True)
    for action, text in (("add", "add an SSH alias or user@host"), ("remove", "remove a host")):
        host_sub.add_parser(action, help=text).add_argument("host")
    host_sub.add_parser("list", help="list configured hosts")

    create = sub.add_parser("create", help="create target then switch")
    create_sub = create.add_subparsers(dest="create_kind", required=True)
    local = create_sub.add_parser("local", help="create local tmux session")
    local.add_argument("session")
    ssh = create_sub.add_parser("ssh", help="create remote tmux session")
    ssh.add_argument("host")
    ssh.add_argument("session")

    agents_parser = sub.add_parser("agents", help="manage coding agent integrations")
    agents_sub = agents_parser.add_subparsers(dest="agents_action", required=True)
    agents_sub.add_parser("install", help="install the mux15 plugin into coding agents on PATH")
    agents_sub.add_parser("list", help="list the agents reporting on this machine")
    agents_sub.add_parser("prune", help="delete status files not updated for a day")
    migrate = sub.add_parser("migrate-letee", help="copy letee's settings and saved sessions into mux15")
    migrate.add_argument("--force", action="store_true", help="replace existing mux15 settings and saved sessions")
    migrate.add_argument("--sessions-only", action="store_true", help=argparse.SUPPRESS)
    migrate.add_argument("--no-pane-contents", action="store_true", help=argparse.SUPPRESS)
    return parser


def _tmux_socket_dir() -> Path:
    root = Path(os.environ.get("TMUX_TMPDIR") or "/tmp").expanduser()
    return root / f"tmux-{os.getuid()}"


def _run_server_tmux(server: str, *args: str) -> subprocess.CompletedProcess[str]:
    timeout = config.load_timing().local_command_timeout
    with diagnostics.operation("cli.server_tmux", server=server, timeout=timeout) as operation:
        result = subprocess.run(
            [tmux.tmux_executable(), "-L", server_socket(server), *args],
            text=True,
            capture_output=True,
            check=False,
            timeout=timeout,
        )
        operation.fields["returncode"] = result.returncode
        operation.outcome = "completed" if result.returncode == 0 else "nonzero_exit"
        return result


def _server_attached(server: str) -> bool | None:
    try:
        marker = _run_server_tmux(server, "show-options", "-v", "-t", tmux.SESSION, "@mux15_cockpit")
        if marker.returncode != 0:
            diagnostics.error(handling="fallback", operation="server_marker_probe", returncode=marker.returncode, server=server)
            return None
        if (marker.stdout or "").strip() != "1":
            diagnostics.log("server_unverified", server=server)
            return None
        clients = _run_server_tmux(server, "list-clients", "-t", tmux.SESSION, "-F", "#{client_name}")
    except (OSError, subprocess.SubprocessError) as error:
        diagnostics.error(error, operation="server_attached_probe")
        return None
    if clients.returncode != 0:
        diagnostics.error(handling="fallback", operation="server_clients_probe", returncode=clients.returncode, server=server)
        return None
    return bool(clients.stdout.strip())


def list_servers() -> list[tuple[str, bool]]:
    try:
        paths = sorted(_tmux_socket_dir().iterdir(), key=lambda path: path.name)
    except OSError as error:
        diagnostics.error(error, operation="list_server_sockets")
        return []
    servers: list[tuple[str, bool]] = []
    current_socket = server_socket(DEFAULT_SERVER)
    for path in paths:
        if path.name == current_socket:
            server = DEFAULT_SERVER
        elif path.name.startswith(f"{current_socket}-"):
            try:
                server = validate_server(path.name.removeprefix(f"{current_socket}-"))
            except SystemExit as error:
                diagnostics.error(error, handling="ignored", operation="server_name_parse")
                continue
            if server == DEFAULT_SERVER:
                continue
        else:
            continue
        attached = _server_attached(server)
        if attached is not None:
            servers.append((server, attached))
    return sorted(servers, key=lambda item: (item[0] != DEFAULT_SERVER, item[0]))


def _configure_server(server: str | None) -> None:
    selected = config.set_server(server)
    tmux.set_server(selected)


def _without_server(argv: list[str]) -> list[str]:
    """The command and its arguments, after any leading `-L <name>`."""
    index = 0
    while index < len(argv) and argv[index].startswith("-L"):
        index += 2 if argv[index] == "-L" else 1
    return argv[index:]


def _tmux_arguments(argv: list[str]) -> list[str] | None:
    """Arguments after a `tmux` subcommand, passed to tmux verbatim.

    argparse would reject tmux's own options, so this runs before parsing.
    """
    command = _without_server(argv)
    return command[1:] if command[:1] == ["tmux"] else None


def _reject_socket_options(args: list[str]) -> None:
    """Refuse -L and -S among tmux's global options: they would override the target's server."""
    try:
        # tmux's own getopt string. Parsing stops at the tmux command, whose options are its own.
        options, _ = getopt.getopt(args, "2c:CDdf:hlL:NqS:T:uUvV")
    except getopt.GetoptError as error:
        raise SystemExit(f"mux15 tmux --target: {error}") from None
    if any(option in ("-L", "-S") for option, _ in options):
        raise SystemExit("mux15 tmux --target always uses mux15.inner. Drop -L and -S, or omit --target.")


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if (status := run_warm(argv)) is not None:
        return status
    if (tmux_args := _tmux_arguments(argv)) is not None:
        command = [tmux.tmux_executable(), *tmux_args]
        if tmux_args[:1] == ["--target"]:
            if len(tmux_args) < 2:
                raise SystemExit("Usage: mux15 tmux --target <target> [tmux args...]")
            target = parse_target(tmux_args[1])
            _reject_socket_options(tmux_args[2:])
            # ponytail: no TTY on the ssh hop, so no remote attach. `switch` covers that.
            command = sessions.host_command(target, sessions.inner_argv(target.host, *tmux_args[2:]))
        diagnostics.flush()
        os.execvpe(command[0], command, sessions.bundle_env())
    args = build_parser().parse_args(argv)
    if args.command in agent_requests.FORWARDED and agent_requests.inside_session():
        return agent_requests.submit(normalize_server(args.server), _without_server(argv))
    if args.command == "open-file":
        return open_file.dispatch(args, tmux=tmux.tmux_executable())
    if args.command == "paste-image":
        from . import clipboard
        try:
            return clipboard.paste_image()
        except (OSError, ValueError, subprocess.SubprocessError) as error:
            print(f"mux15: image paste failed: {error}", file=sys.stderr)
            return 1
    if args.command == "paste-bridge":
        from . import clipboard
        try:
            if args.paste_action == "prepare":
                print(clipboard.prepare(args.key, args.tmux_base_json))
                return 0
            return clipboard.attach(args.session, args.tmux_base_json, args.attach_command)
        except (OSError, ValueError, subprocess.SubprocessError):
            # Helper subprocess arguments and metadata can contain the token.
            print("mux15: image paste bridge failed. Check private directories and concurrent attachments.", file=sys.stderr)
            return 1
    if args.command == "version":
        print(__version__)
        return 0
    if args.command == "build-info":
        info = build_info.read()
        print(f"version: {__version__}")
        for field in ("commit", "date", "branch"):
            print(f"{field + ':':<8} {info.get(field) or 'unknown'}")
        print(f"build:   {'release' if info.get('release') else 'dev'}")
        return 0
    if args.command == "tmux-path":
        executable = tmux.tmux_executable()
        print(sessions.WARM_MARKER)
        print(f"{sessions.TMUX_PATH_MARKER}{shutil.which(executable) or executable}")
        return 0
    if args.command == "resurrect":
        if args.action == "restore":
            return 1 if resurrect.ensure_restored(pane_contents=not args.no_pane_contents) == "failed" else 0
        if args.action == "forget":
            return 1 if resurrect.forget() == "failed" else 0
        return 0 if resurrect.save(pane_contents=not args.no_pane_contents) == "saved" else 1
    if args.command == "agents":
        return {"install": agents.install, "list": agents.list_agents, "prune": agents.prune}[args.agents_action]()
    if args.command == "migrate-letee":
        try:
            if args.sessions_only:
                print(migrate_letee.migrate_sessions(force=args.force, pane_contents=not args.no_pane_contents))
                return 0
            return migrate_letee.migrate(force=args.force)
        except migrate_letee.MigrationError as error:
            print(f"mux15: {error}", file=sys.stderr)
            return 1
    _configure_server(args.server)
    if args.command == "attachment-exited":
        diagnostics.log(
            "attachment_exited", right_pane=args.right_pane,
            attachment_id=args.attachment_id or None, generation=int(args.generation) if args.generation else None,
            target=args.target or None, agent_id=args.agent_id or None, switch_id=args.switch_id or None,
            exit_status=int(args.exit_status) if args.exit_status else None,
            exit_signal=(
                int(args.exit_signal) if args.exit_signal.isdecimal()
                else int(getattr(signal, "SIG" + args.exit_signal.removeprefix("SIG"), 0)) or None
            ),
            expected_death=args.expected_death,
            parent_run_id=args.parent_run_id or None,
            intentional=args.expected_death in ("1", "consumed", "succeeded"),
        )
        return 0
    if args.command == "sidebar":
        from .sidebar import main as sidebar_main
        return sidebar_main()
    if args.command == "install-remote":
        from .remote_install import main as remote_install_main
        return remote_install_main(Target("ssh", args.session, args.host))
    if args.command == "finder":
        from .finder_ui import main as finder_main
        return finder_main()
    if args.command == "adder":
        from .adder_ui import main as adder_main
        return adder_main()
    if args.command == "find-work":
        return cockpit.find_work()
    if args.command == "add-session":
        return cockpit.add_session()
    if args.command == "auth-host":
        return cockpit.auth_host(args.host)
    if args.command == "auth-host-prompt":
        return 0 if sessions.authenticate(args.host) else 1
    if args.command in (None, "cockpit"):
        return cockpit.cockpit()
    if args.command == "init":
        cfg, wrapper = ensure_config()
        print(f"Config: {cfg}")
        print(f"Wrapper: {wrapper}")
        return 0
    if args.command == "toggle-sidebar":
        return cockpit.toggle_sidebar()
    if args.command == "focus-sidebar":
        return cockpit.focus_sidebar(args.region)
    if args.command == "list-servers":
        for server, attached in list_servers():
            print(f"{server} ({'attached' if attached else 'detached'})")
        return 0
    if args.command == "kill-server":
        server = normalize_server(args.server)
        if _server_attached(server) is None:
            raise SystemExit(f"Not a running mux15 server: {server}")
        result = _run_server_tmux(server, "kill-server")
        if result.returncode != 0:
            raise subprocess.CalledProcessError(
                result.returncode,
                [tmux.tmux_executable(), "-L", server_socket(server), "kill-server"],
                result.stdout,
                result.stderr,
            )
        return 0
    if args.command == "list" and args.json:
        try:
            print(workspace_to_cli_json(workspace_from_json(runtime.read_workspace())))
        except (OSError, subprocess.CalledProcessError) as error:
            diagnostics.error(error, handling="exit", operation="read_workspace")
            raise SystemExit(f"No running sidebar in cockpit {config.current_server()}") from error
        except ValueError as error:
            diagnostics.error(error, handling="exit", operation="workspace_from_json")
            raise SystemExit(f"Sidebar in cockpit {config.current_server()} runs another mux15 version. Restart the cockpit.") from error
        return 0
    if args.command == "list":
        snapshot = discover()
        if not snapshot.local.available:
            print(f"local unavailable: {snapshot.local.error or 'unknown error'}")
        else:
            for target in snapshot.local.sessions:
                print(target.format())
        for host, source in snapshot.remotes.items():
            if not source or not source.available:
                reason = f": {source.error}" if source and source.error else ""
                print(f"ssh:{host} unavailable{reason}")
            else:
                for target in source.sessions:
                    print(target.format())
        return 0
    if args.command == "switch":
        target = parse_target(args.target)
        if args.window or args.pane:
            operations.switch_exact(target, window_id=args.window or "", pane_id=args.pane or "")
        else:
            operations.navigate(target)
        return 0
    if args.command == "switch-session":
        operations.navigate(slot=args.slot)
        return 0
    if args.command == "kill":
        target = parse_target(args.target)
        operations.kill(target)
        return 0
    if args.command == "rename":
        target = parse_target(args.target)
        operations.rename(target, args.new_name)
        return 0
    if args.command == "track":
        operations.track(parse_target(args.target))
        return 0
    if args.command == "untrack":
        operations.untrack(parse_target(args.target))
        return 0
    if args.command == "move":
        operations.move(parse_target(args.target), args.slot)
        return 0
    if args.command == "kill-agent":
        operations.kill_agent(parse_target(args.target), args.pane)
        return 0
    if args.command == "host":
        if args.host_action == "list":
            for host in config.load_hosts():
                print(host)
        else:
            {"add": config.add_host, "remove": operations.remove_host}[args.host_action](args.host)
        return 0
    if args.command == "create":
        target = Target("local", args.session) if args.create_kind == "local" else Target("ssh", args.session, args.host)
        operations.create_and_switch(target)
        return 0


def _report(message: str) -> int:
    """Report a CLI failure and return its exit code."""
    if os.environ.get(cockpit.KEY_BOUND_ENV):
        # Built-in defaults for both timeouts, because an invalid config may be what failed.
        cockpit.show_message(message, config.DEFAULT_STATUS_TIMEOUT, timeout=config.Timing().local_command_timeout)
        return 0  # run-shell opens view mode over the active pane for a non-zero exit
    print(message, file=sys.stderr)
    return 1


def run_cli(argv: list[str] | None = None) -> int:
    try:
        return main(argv)
    except subprocess.CalledProcessError as error:
        diagnostics.error(error, handling="reported", operation="cli")
        command = Path(str(error.cmd[0] if isinstance(error.cmd, (list, tuple)) else error.cmd)).name
        reason = (error.stderr or error.stdout or "").strip() or f"exit status {error.returncode}"
        return _report(f"mux15: {command} failed: {reason}")
    except OSError as error:
        diagnostics.error(error, handling="reported", operation="cli")
        reason = error.strerror or str(error)
        detail = f"{error.filename}: {reason}" if error.filename else reason
        return _report(f"mux15: {detail}")
    except UnicodeError as error:
        diagnostics.error(error, handling="reported", operation="cli")
        return _report(f"mux15: text decoding failed: {error}")
    except subprocess.SubprocessError as error:
        diagnostics.error(error, handling="reported", operation="cli")
        return _report(f"mux15: subprocess failed: {error}")
    except BaseException as error:
        if isinstance(error, SystemExit) and error.code in (None, 0):
            diagnostics.log("cli_exit", outcome="completed", exit_code=0)
            raise
        if isinstance(error, KeyboardInterrupt):
            diagnostics.error(error, handling="cancel", operation="cli")
            return 130
        if isinstance(error, SystemExit) and isinstance(error.code, str):
            diagnostics.error(error, handling="reported", operation="cli")
            return _report(f"mux15: {error.code}")
        diagnostics.error(error, handling="propagate", operation="cli")
        raise
    finally:
        diagnostics.flush()


if __name__ == "__main__":
    raise SystemExit(run_cli())
