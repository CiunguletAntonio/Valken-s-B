#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"

if [ ! -d ".venv" ]; then
  python3 -m venv .venv
fi

source .venv/bin/activate
python -m pip install --upgrade pip
if [ ! -f "requirements.lock" ]; then
  echo "ERROR: requirements.lock lipsește; setup-ul refuză un graph de dependențe nepin-uit." >&2
  exit 2
fi
python -m pip install -r requirements.lock
if [ -f "requirements-typecheck.lock" ]; then
  python -m pip install -r requirements-typecheck.lock
fi

python tekel_dependency_check.py

if [ ! -f ".env" ]; then
  cp .env.example .env
  echo "Creat .env din .env.example. Inainte de live completeaza cheile si BOTAFIN_BINANCE_ACCOUNT_LOCK_ID (aceeasi valoare pentru toate copiile/cheile aceluiasi cont)."
fi
chmod 600 .env

echo "Setup Mac finalizat. In VS Code alege interpreterul: $(pwd)/.venv/bin/python"
