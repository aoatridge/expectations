#!/bin/sh
set -eu

if ! command -v python3 >/dev/null 2>&1; then
    echo "Error: python3 is required to install expectations." >&2
    exit 1
fi

IS_PIPED_SHELL=0
case "$(basename -- "$0")" in
    sh|dash|bash|zsh|ash|ksh|-sh|-bash|-zsh)
        IS_PIPED_SHELL=1
        ;;
esac

# Use local checkout only when invoked directly from a complete local clone
# and no remote override is requested.
if [ "$IS_PIPED_SHELL" -eq 0 ] && [ -z "${EXPECTATIONS_RAW_BASE_URL:-}" ] && [ -z "${EXPECTATIONS_FORCE_REMOTE:-}" ] && [ -f "$0" ]; then
    SCRIPT_DIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
    if [ -f "$SCRIPT_DIR/bin/expectations-ctl" ] \
        && [ -f "$SCRIPT_DIR/VERSION" ] \
        && [ -f "$SCRIPT_DIR/skills/expectations/SKILL.md" ]; then
        EXPECTATIONS_INSTALL_SOURCE_KIND="local_script"
        export EXPECTATIONS_INSTALL_SOURCE_KIND
        exec python3 "$SCRIPT_DIR/bin/expectations-ctl" install "$@"
    fi
fi

if ! command -v curl >/dev/null 2>&1; then
    echo "Error: curl is required to install expectations remotely." >&2
    exit 1
fi

EXPECTATIONS_REPO="${EXPECTATIONS_REPO:-aoatridge/expectations}"
EXPECTATIONS_REF="${EXPECTATIONS_REF:-main}"
RAW_BASE="${EXPECTATIONS_RAW_BASE_URL:-https://raw.githubusercontent.com/${EXPECTATIONS_REPO}/${EXPECTATIONS_REF}}"
RAW_BASE="${RAW_BASE%/}"
if [ "${EXPECTATIONS_REMOTE_URL+x}" = "x" ]; then
    REMOTE_GIT_URL="$EXPECTATIONS_REMOTE_URL"
else
    REMOTE_GIT_URL="https://github.com/${EXPECTATIONS_REPO}.git"
fi

TMP_DIR=$(mktemp -d "${TMPDIR:-/tmp}/expectations-install.XXXXXX")
cleanup() {
    if [ -n "${TMP_DIR:-}" ] && [ -d "$TMP_DIR" ]; then
        rm -rf "$TMP_DIR"
    fi
}
trap cleanup EXIT INT TERM HUP

mkdir -p \
    "$TMP_DIR/bin" \
    "$TMP_DIR/skills/expectations/agents" \
    "$TMP_DIR/skills/expectations/scripts"

fetch_file() {
    rel_path="$1"
    dest_path="$TMP_DIR/$rel_path"
    if ! curl -fsSL "$RAW_BASE/$rel_path" -o "$dest_path"; then
        echo "Error: failed to fetch $RAW_BASE/$rel_path" >&2
        exit 1
    fi
}

fetch_file "VERSION"
fetch_file "bin/expectations-ctl"
fetch_file "skills/expectations/SKILL.md"
fetch_file "skills/expectations/agents/openai.yaml"
fetch_file "skills/expectations/scripts/initialize_expectations.py"
fetch_file "skills/expectations/scripts/session_expectations.py"

chmod +x \
    "$TMP_DIR/bin/expectations-ctl" \
    "$TMP_DIR/skills/expectations/scripts/initialize_expectations.py" \
    "$TMP_DIR/skills/expectations/scripts/session_expectations.py"

# When piped through `curl ... | sh`, stdin is the script stream rather than the keyboard.
# Attach interactive prompts to /dev/tty when a controlling terminal is available.
if [ "$IS_PIPED_SHELL" -eq 1 ] && [ ! -t 0 ] && [ -z "${EXPECTATIONS_NO_TTY:-}" ] && ( : </dev/tty ) 2>/dev/null; then
    EXPECTATIONS_INSTALL_SOURCE_KIND="remote" \
    EXPECTATIONS_INSTALL_REMOTE_URL="$REMOTE_GIT_URL" \
    EXPECTATIONS_INSTALL_GIT_REF="$EXPECTATIONS_REF" \
    EXPECTATIONS_INSTALL_RAW_BASE_URL="$RAW_BASE" \
    python3 "$TMP_DIR/bin/expectations-ctl" install "$@" </dev/tty
else
    EXPECTATIONS_INSTALL_SOURCE_KIND="remote" \
    EXPECTATIONS_INSTALL_REMOTE_URL="$REMOTE_GIT_URL" \
    EXPECTATIONS_INSTALL_GIT_REF="$EXPECTATIONS_REF" \
    EXPECTATIONS_INSTALL_RAW_BASE_URL="$RAW_BASE" \
    python3 "$TMP_DIR/bin/expectations-ctl" install "$@"
fi
