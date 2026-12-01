#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"

if [ -f ".tekel_update_pending.json" ]; then
  echo "ERROR: actualizare TEKEL întreruptă; folosește rollback-ul instalatorului înainte de pornire." >&2
  exit 2
fi

if [ ! -d ".venv" ]; then
  bash setup_mac.sh
fi

source .venv/bin/activate
python tekel_dependency_check.py
python botafin_env_check.py
python app.py
