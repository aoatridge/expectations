#!/bin/sh
set -eu

if ! command -v python3 >/dev/null 2>&1; then
    echo "Error: python3 is required to install expectations." >&2
    exit 1
fi

SCRIPT_DIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
CTL="$SCRIPT_DIR/bin/expectations-ctl"

if [ ! -f "$CTL" ]; then
    echo "Error: expectations-ctl not found at $CTL" >&2
    exit 1
fi

exec python3 "$CTL" install "$@"
