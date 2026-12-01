#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"

PYTHON_BIN="${PYTHON_BIN:-python3}"

if ! "$PYTHON_BIN" -c 'import pyright' >/dev/null 2>&1; then
  echo "Pyright lipseste din interpreterul selectat: $PYTHON_BIN" >&2
  echo "Instaleaza uneltele exacte cu: $PYTHON_BIN -m pip install -r requirements-typecheck.lock" >&2
  exit 2
fi

# Binding Pyright to the exact runtime interpreter avoids false missing-import
# diagnostics and checks the same Flask/requests/websocket graph used by TEKEL.
exec "$PYTHON_BIN" -m pyright --pythonpath "$PYTHON_BIN" .
