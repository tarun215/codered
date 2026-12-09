#!/usr/bin/env sh
set -eu
ROOT="$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)"
cd "$ROOT"
PORT="${PORT:-8000}"
echo "TRACE -> http://127.0.0.1:$PORT"
exec python -m uvicorn app.main:app --host 127.0.0.1 --port "$PORT" "$@"
