#!/usr/bin/env bash
set -euo pipefail
TEKEL_RELEASE_DIR="$(cd "$(dirname "$0")" && pwd)"
TEKEL_TARGET="${1:-$TEKEL_RELEASE_DIR/../tekel43_7_work}"
if [ "$#" -gt 0 ]; then shift; fi
exec python3 "$TEKEL_RELEASE_DIR/tekel_update_installer.py" --target "$TEKEL_TARGET" "$@"
