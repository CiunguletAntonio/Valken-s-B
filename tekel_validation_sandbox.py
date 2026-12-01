#!/usr/bin/env python3
"""Run release validation in a disposable, credential-free project copy.

The validator is intentionally outside the runtime state tree.  It snapshots the
source release before and after validation and fails if the source copy changes.
"""
from __future__ import annotations

import hashlib
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Dict, Iterable

MARKER = "TEKEL_VALIDATION_IN_SANDBOX"
EXCLUDED_NAMES = {".env", ".coverage", "__pycache__", ".pytest_cache", ".mypy_cache", "logs", ".tekel_update_backups"}
SENSITIVE_ALIASES = {
    "API_KEY", "API_SECRET", "SECRET_KEY", "BINANCE_KEY", "BINANCE_SECRET",
    "BINANCE_API_SECRET_KEY", "BINANCE_SECRET_KEY",
}
RELEASE_ENV_SNAPSHOT = "tekel_release_live_env.snapshot"


def _excluded(relative: Path) -> bool:
    return any(part in EXCLUDED_NAMES or part.endswith(".pyc") for part in relative.parts)


def source_snapshot(root: Path) -> Dict[str, str]:
    """Hash every file in the source release, including runtime state files."""
    snapshot: Dict[str, str] = {}
    for path in sorted(root.rglob("*")):
        if not path.is_file():
            continue
        rel = path.relative_to(root).as_posix()
        snapshot[rel] = hashlib.sha256(path.read_bytes()).hexdigest()
    return snapshot


def copy_release(source: Path, destination: Path) -> None:
    """Copy code/configuration while deliberately excluding credentials and state."""
    def ignore(directory: str, names: Iterable[str]) -> set[str]:
        base = Path(directory)
        ignored: set[str] = set()
        for name in names:
            candidate = base / name
            try:
                rel = candidate.relative_to(source)
            except ValueError:
                rel = Path(name)
            if _excluded(rel):
                ignored.add(name)
        return ignored

    shutil.copytree(source, destination, ignore=ignore)
    env_example = destination / ".env.example"
    if not env_example.exists():
        raise RuntimeError("validation sandbox requires .env.example")
    source_live_env = source / ".env"
    if source_live_env.exists():
        release_text = source_live_env.read_text(encoding="utf-8-sig", errors="strict")
        release_values = {}
        release_locations = {}
        for line_number, raw_line in enumerate(release_text.splitlines(), 1):
            match = re.match(r"^([A-Za-z_][A-Za-z0-9_]*)=(.*)$", raw_line.strip())
            if not match:
                continue
            key, value = match.group(1), match.group(2).strip().strip('"').strip("'")
            release_locations.setdefault(key, []).append(line_number)
            release_values[key] = value
        duplicates = {key: lines for key, lines in release_locations.items() if len(lines) > 1}
        if duplicates:
            raise RuntimeError(f"release .env contains duplicate assignments: {duplicates}")
        for secret_name in SENSITIVE_ALIASES | {
            "BINANCE_API_KEY", "BINANCE_API_SECRET", "BINANCE_API_SECRET_KEY",
            "BINANCE_SECRET", "BINANCE_SECRET_KEY",
        }:
            if release_values.get(secret_name, ""):
                raise RuntimeError(f"release .env must not contain credentials: {secret_name}")
        shutil.copy2(source_live_env, destination / RELEASE_ENV_SNAPSHOT)

    env_text = env_example.read_text(encoding="utf-8")
    # Replace in place instead of appending duplicate assignments. This makes
    # the effective test configuration unambiguous and identical to dotenv.
    sandbox_overrides = {
        "BINANCE_API_KEY": "",
        "BINANCE_API_SECRET": "",
        "BINANCE_TRADING_ENABLED": "0",
        "BOTAFIN_LIVE_CONFIRMATION": "",
        "BOTAFIN_PAPER_TRADING_ENABLED": "0",
        "BOTAFIN_BINANCE_ACCOUNT_LOCK_ID": "",
        "BOTAFIN_HOST": "127.0.0.1",
        "BOTAFIN_USER_DATA_RECV_WINDOW_MS": "5000",
        "BOTAFIN_LOG_MAX_BYTES": "52428800",
        "BOTAFIN_EQUITY_DRAWDOWN_COOLDOWN_SEC": "7200",
        "BOTAFIN_ADAPTIVE_RISK_HARD_HALT_SEC": "7200",
    }
    lines = env_text.splitlines()
    seen = set()
    for index, raw_line in enumerate(lines):
        match = re.match(r"^([A-Za-z_][A-Za-z0-9_]*)=(.*)$", raw_line)
        if not match or match.group(1) not in sandbox_overrides:
            continue
        key = match.group(1)
        if key in seen:
            raise RuntimeError(f"duplicate assignment in .env.example: {key}")
        lines[index] = f"{key}={sandbox_overrides[key]}"
        seen.add(key)
    missing_overrides = sorted(set(sandbox_overrides) - seen)
    if missing_overrides:
        raise RuntimeError(f".env.example misses sandbox override keys: {missing_overrides}")
    env_text = "\n".join(lines) + "\n"
    env_file = destination / ".env"
    env_file.write_text(env_text, encoding="utf-8")
    os.chmod(env_file, 0o600)
    (destination / "logs" / "paper").mkdir(parents=True, exist_ok=True)
    (destination / "logs" / "research").mkdir(parents=True, exist_ok=True)
    (destination / "logs" / ".gitkeep").touch()
    # Calibration is a versioned, non-secret policy artifact rather than live
    # position state. Copy only this file so the validator checks its schema and
    # sample thresholds while all journals, balances and runtime state remain
    # excluded from the disposable sandbox.
    calibration_source = source / "logs" / "tekel_expectancy_calibration.json"
    if calibration_source.exists():
        shutil.copy2(calibration_source, destination / "logs" / calibration_source.name)


def sanitized_environment(sandbox: Path) -> Dict[str, str]:
    """Return an environment with all inherited Binance/BOTAFIN secrets removed."""
    env = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith(("BINANCE_", "BOTAFIN_")) and key not in SENSITIVE_ALIASES
    }
    env.update({
        MARKER: "1",
        "BOTAFIN_ENV_FILE": str(sandbox / ".env"),
        "BINANCE_TRADING_ENABLED": "0",
        "BOTAFIN_LIVE_CONFIRMATION": "",
        "BOTAFIN_PAPER_TRADING_ENABLED": "0",
        "BOTAFIN_BINANCE_ACCOUNT_LOCK_ID": "",
        "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHON_BIN": sys.executable,
        "PYTHONPATH": str(sandbox),
    })
    return env


def describe_changes(before: Dict[str, str], after: Dict[str, str]) -> Dict[str, list[str]]:
    before_keys, after_keys = set(before), set(after)
    return {
        "created": sorted(after_keys - before_keys),
        "deleted": sorted(before_keys - after_keys),
        "modified": sorted(key for key in before_keys & after_keys if before[key] != after[key]),
    }


def main() -> int:
    source = Path(__file__).resolve().parent
    if os.getenv(MARKER) == "1":
        raise RuntimeError("validation sandbox recursion detected")
    before = source_snapshot(source)
    result_code = 1
    changes: Dict[str, list[str]] = {"created": [], "deleted": [], "modified": []}
    try:
        with tempfile.TemporaryDirectory(prefix="tekel_release_validation_") as td:
            sandbox = Path(td) / source.name
            copy_release(source, sandbox)
            result = subprocess.run(
                ["bash", "validate_release.sh"],
                cwd=sandbox,
                env=sanitized_environment(sandbox),
                check=False,
            )
            result_code = int(result.returncode)
    finally:
        after = source_snapshot(source)
        changes = describe_changes(before, after)

    if any(changes.values()):
        print({"validation_source_integrity": "failed", **changes}, file=sys.stderr)
        return 2
    print({"validation_source_integrity": "ok", "source_files_unchanged": len(before)})
    return result_code


if __name__ == "__main__":
    raise SystemExit(main())
