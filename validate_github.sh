#!/usr/bin/env bash
# Validate a checkout against the original blank-key release profile in a copy.
# Never read, replace or copy the checkout's private .env or account state.
set -euo pipefail
cd "$(dirname "$0")"
PYTHON_BIN="${PYTHON_BIN:-python3}"
exec "$PYTHON_BIN" - <<'PY'
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

source = Path.cwd()
profile = source / "release_live.env.example"
if not profile.is_file():
    raise SystemExit("Missing blank-key release profile: release_live.env.example")
excluded = {
    ".env", ".git", ".venv", "venv", "env", "logs", "audit", "node_modules",
    "__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache",
    ".tekel_update_backups", ".tekel_update_pending.json",
    "botafin_state.json", "botafin_state.json.tmp", "botafin_trades.jsonl",
    "exchange_metadata_cache.json", "botafin.log", "tekel_execution_audit.log",
    "tekel_runtime_instance.lock", "tekel_release_live_env.snapshot",
}

def ignored(directory, names):
    return {name for name in names if name in excluded or name.startswith(".env.") and name != ".env.example" or name.endswith((".pyc", ".pyo", ".zip"))}

process_env = {
    key: value for key, value in os.environ.items()
    if not key.startswith(("BINANCE_", "BOTAFIN_"))
    and key not in {
        "API_KEY", "API_SECRET", "SECRET_KEY",
        "TEKEL_VALIDATION_IN_SANDBOX",
    }
}
process_env.update(PYTHON_BIN=sys.executable, PYTHONDONTWRITEBYTECODE="1")
with tempfile.TemporaryDirectory(prefix="tekel_github_validation_") as temporary:
    candidate = Path(temporary) / "tekel43_8_work"
    shutil.copytree(source, candidate, ignore=ignored, symlinks=True)
    local_profile = candidate / ".env"
    local_profile.write_bytes(profile.read_bytes())
    local_profile.chmod(0o600)
    result = subprocess.run(["bash", "validate_release.sh"], cwd=candidate, env=process_env, check=False)
    raise SystemExit(result.returncode)
PY
