#!/usr/bin/env bash
set -eu
umask 077
ROOT="$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd -P)"
cd "$ROOT"
export HOME="$ROOT" TMPDIR="$ROOT" PYTHONDONTWRITEBYTECODE=1
mkdir -p data logs config
exec python3 -B -s -m server.fow_server
