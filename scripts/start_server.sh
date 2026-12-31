#!/usr/bin/env bash
set -eu
umask 077
ROOT="$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd -P)"
cd "$ROOT"
export HOME="$ROOT" TMPDIR="$ROOT" PYTHONDONTWRITEBYTECODE=1
mkdir -p data logs config

PYTHON_BIN="${FOW_PYTHON:-python3}"
if ! command -v "$PYTHON_BIN" >/dev/null 2>&1; then
    echo "FOW deployment is incomplete: $PYTHON_BIN was not found" >&2
    echo "Install Python 3.11 or newer, or set FOW_PYTHON to its executable." >&2
    exit 2
fi
if ! "$PYTHON_BIN" -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 11) else 1)'; then
    echo "FOW deployment is incomplete: Python 3.11 or newer is required" >&2
    echo "Set FOW_PYTHON to the supported Python executable." >&2
    exit 2
fi

# Validate deployment inputs before starting the loopback Hub.
for required in config/.env config/members.json; do
    if [ ! -r "$required" ]; then
        echo "FOW deployment is incomplete: missing readable $required" >&2
        echo "Copy config/.env.example to config/.env and config/members.json.example to config/members.json." >&2
        exit 2
    fi
done

exec "$PYTHON_BIN" -B -s -m server.fow_server
