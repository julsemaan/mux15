#!/bin/sh
# Install mux15 without pip or a system Python.
#
#   curl -LsSf https://raw.githubusercontent.com/julsemaan/mux15/main/install.sh | sh
#   sh install.sh --branch tmux-preview-plus-image-paste
#   curl -LsSf https://raw.githubusercontent.com/julsemaan/mux15/main/install.sh | sh -s -- --uninstall
#
# A pinned uv is downloaded to a temp dir, used once to install mux15, a
# uv-managed Python and agent-status into MUX15_HOME, then deleted.
#
# Environment:
#   MUX15_VERSION  pin a published version (cannot combine with --branch)
#   MUX15_BIN_DIR  where to link mux15 and agent-status (default ~/.local/bin)
#   MUX15_NO_MODIFY_PATH=1  don't add MUX15_BIN_DIR to PATH in your shell config

set -eu

UV_VERSION=0.13.9
PYTHON_VERSION=3.14

MUX15_HOME="${XDG_DATA_HOME:-$HOME/.local/share}/mux15"
BIN_DIR="${MUX15_BIN_DIR:-$HOME/.local/bin}"
COMMANDS="mux15 agent-status"

say() {
	printf 'mux15-install: %s\n' "$*"
}

# True if $1 is a link this script created.
owned() {
	[ -L "$1" ] || return 1
	case "$(readlink "$1")" in
	"$MUX15_HOME"/*) return 0 ;;
	esac
	return 1
}

uninstall() {
	for cmd in $COMMANDS; do
		link="$BIN_DIR/$cmd"
		if owned "$link"; then
			rm -f "$link"
		fi
	done
	rm -rf "$MUX15_HOME"
	say "removed mux15 from $MUX15_HOME"
}

install() {
	# uv replaces whatever sits at the paths in its receipt on re-runs, so
	# refuse to touch commands another tool put there.
	conflict=
	for cmd in $COMMANDS; do
		link="$BIN_DIR/$cmd"
		if { [ -e "$link" ] || [ -L "$link" ]; } && ! owned "$link"; then
			say "$link was not installed by this script" >&2
			conflict=1
		fi
	done
	if [ -n "$conflict" ]; then
		say "uninstall the existing mux15 first, then re-run" >&2
		exit 1
	fi

	tmp="$(mktemp -d)"
	trap 'rm -rf "$tmp"' EXIT

	say "downloading uv $UV_VERSION"
	curl -LsSf "https://astral.sh/uv/$UV_VERSION/install.sh" -o "$tmp/install-uv.sh"
	env UV_UNMANAGED_INSTALL="$tmp/uv" sh "$tmp/install-uv.sh" >/dev/null

	export UV_TOOL_DIR="$MUX15_HOME/tools"
	export UV_PYTHON_INSTALL_DIR="$MUX15_HOME/python"
	export UV_TOOL_BIN_DIR="$BIN_DIR"
	export UV_CACHE_DIR="$tmp/cache"
	# The cache is deleted on exit, so installed files must not link into it.
	export UV_LINK_MODE=copy
	export UV_NO_CONFIG=1
	export UV_PYTHON_INSTALL_BIN=0

	package="mux15${MUX15_VERSION:+==$MUX15_VERSION}"
	if [ -n "$branch" ]; then
		say "preparing branch $branch"
		encoded_branch="$("$tmp/uv/uv" run --no-project --managed-python \
			--python "$PYTHON_VERSION" python -c \
			'import sys; from urllib.parse import quote; print(quote(sys.argv[1], safe=""))' "$branch")"
		curl -LsSf "https://github.com/julsemaan/mux15/archive/refs/heads/$encoded_branch.tar.gz" \
			-o "$tmp/source.tar.gz"
		mkdir "$tmp/source"
		tar -xzf "$tmp/source.tar.gz" -C "$tmp/source" --strip-components=1
		"$tmp/uv/uv" run --no-project --managed-python \
			--python "$PYTHON_VERSION" python "$tmp/source/tools/fetch_tmux.py"
		package="$tmp/source"
	fi

	say "installing $package"
	# Recreate even at the same version, including when returning to PyPI.
	"$tmp/uv/uv" tool install --upgrade --force --managed-python \
		--python "$PYTHON_VERSION" \
		--with-executables-from agent-status \
		"$package"
	say "to make your coding agents visible in mux15, run: mux15 agents install"

	case ":$PATH:" in
	*":$BIN_DIR:"*) return ;;
	esac
	# uv exits non-zero when it can't detect the shell or the config already
	# has the line, which must not abort the install.
	if [ -z "${MUX15_NO_MODIFY_PATH:-}" ]; then
		"$tmp/uv/uv" tool update-shell || true
	fi
	say "to use mux15 in this shell, run: export PATH=\"$BIN_DIR:\$PATH\""
}

main() {
	branch=
	remove=
	while [ "$#" -gt 0 ]; do
		case "$1" in
		--branch)
			if [ -n "$branch" ] || [ "$#" -lt 2 ] || [ -z "$2" ]; then
				say "--branch requires one nonempty branch name" >&2
				exit 2
			fi
			case "$2" in
			-*) say "invalid branch name: $2" >&2; exit 2 ;;
			esac
			branch=$2
			shift 2
			;;
		--uninstall)
			if [ -n "$remove" ]; then
				say "duplicate --uninstall" >&2
				exit 2
			fi
			remove=1
			shift
			;;
		*)
			say "unknown argument: $1" >&2
			exit 2
			;;
		esac
	done
	if [ -n "$branch" ] && { [ -n "${MUX15_VERSION:-}" ] || [ -n "$remove" ]; }; then
		say "--branch cannot be combined with MUX15_VERSION or --uninstall" >&2
		exit 2
	fi
	if [ -n "$remove" ]; then
		uninstall
	else
		install
	fi
}

main "$@"
