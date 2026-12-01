#!/bin/sh
set -eu

if ! command -v python3 >/dev/null 2>&1; then
    echo "Error: python3 is required to install expectations." >&2
    exit 1
fi

# Use local checkout only when invoked directly from a complete local clone
# and no remote override is requested.
if [ -z "${EXPECTATIONS_RAW_BASE_URL:-}" ] && [ -z "${EXPECTATIONS_FORCE_REMOTE:-}" ] && [ -f "$0" ]; then
    case "$(basename -- "$0")" in
        sh|dash|bash|zsh|ash|ksh|-sh|-bash|-zsh) ;;
        *)
            SCRIPT_DIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
            if [ -f "$SCRIPT_DIR/bin/expectations-ctl" ] \
                && [ -f "$SCRIPT_DIR/VERSION" ] \
                && [ -f "$SCRIPT_DIR/skills/initialize-expectations/SKILL.md" ]; then
                exec python3 "$SCRIPT_DIR/bin/expectations-ctl" install "$@"
            fi
            ;;
    esac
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
    "$TMP_DIR/skills/initialize-expectations/agents" \
    "$TMP_DIR/skills/initialize-expectations/scripts"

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
fetch_file "skills/initialize-expectations/SKILL.md"
fetch_file "skills/initialize-expectations/agents/openai.yaml"
fetch_file "skills/initialize-expectations/scripts/initialize_expectations.py"

chmod +x \
    "$TMP_DIR/bin/expectations-ctl" \
    "$TMP_DIR/skills/initialize-expectations/scripts/initialize_expectations.py"

EXPECTATIONS_INSTALL_SOURCE_KIND="remote" \
EXPECTATIONS_INSTALL_REMOTE_URL="$REMOTE_GIT_URL" \
EXPECTATIONS_INSTALL_GIT_REF="$EXPECTATIONS_REF" \
EXPECTATIONS_INSTALL_RAW_BASE_URL="$RAW_BASE" \
python3 "$TMP_DIR/bin/expectations-ctl" install "$@"
