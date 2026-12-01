#!/usr/bin/env python3
"""Build a clean TEKEL release archive without live/test runtime artifacts.

The release package must never inherit executable state, instance locks or logs
from the developer/validation tree.  The learned expectancy calibration file is
kept deliberately because it is model input rather than process state.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent

EXCLUDED_DIRS = {
    ".git", ".pytest_cache", "__pycache__", ".mypy_cache", ".ruff_cache",
    ".venv", "venv", "env", ".tekel_update_backups",
}
EXCLUDED_SUFFIXES = {".pyc", ".pyo", ".swp"}
ALLOWED_LOG_FILES = {
    "logs/.gitkeep",
    "logs/tekel_expectancy_calibration.json",
    "logs/paper/.gitkeep",
    "logs/research/.gitkeep",
}
FORBIDDEN_RELEASE_RUNTIME_NAMES = {
    ".tekel_update_pending.json",
    "botafin_state.json",
    "botafin.log",
    "tekel_execution_audit.log",
    "exchange_metadata_cache.json",
    "tekel_runtime_instance.lock",
    "post_sell_continuation_tracker.jsonl",
    "tekel_pre_candidate_funnel.jsonl",
}
SENSITIVE_ENV_KEYS = {
    "BINANCE_API_KEY", "BINANCE_API_SECRET", "API_KEY", "API_SECRET",
    "BINANCE_API_SECRET_KEY", "BINANCE_SECRET", "BINANCE_SECRET_KEY", "SECRET_KEY",
}


def _env_secret_violations(path: Path) -> list[str]:
    if not path.exists():
        return []
    violations: list[str] = []
    for raw in path.read_text(encoding="utf-8", errors="ignore").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        if key.strip().upper() in SENSITIVE_ENV_KEYS and value.strip():
            violations.append(key.strip())
    return violations


def _include(path: Path) -> bool:
    rel = path.relative_to(ROOT).as_posix()
    if any(part in EXCLUDED_DIRS for part in path.relative_to(ROOT).parts):
        return False
    if path.suffix.lower() in EXCLUDED_SUFFIXES or path.name == ".DS_Store":
        return False
    if rel.startswith("logs/"):
        return rel in ALLOWED_LOG_FILES
    return True


def build(output: Path) -> dict[str, object]:
    secret_keys = sorted({
        key for name in (".env", ".env.example")
        for key in _env_secret_violations(ROOT / name)
    })
    if secret_keys:
        raise RuntimeError(
            "Refusing to package non-empty credentials in distributed env files: " + ", ".join(secret_keys)
        )

    output = output.resolve()
    output.parent.mkdir(parents=True, exist_ok=True)
    payload: list[Path] = []
    for path in sorted(ROOT.rglob("*")):
        if path.resolve() == output or not _include(path):
            continue
        if path.is_symlink():
            raise RuntimeError(f"Refusing to package symlink: {path.relative_to(ROOT)}")
        if not path.is_file():
            continue
        if path.name in FORBIDDEN_RELEASE_RUNTIME_NAMES:
            raise RuntimeError(f"forbidden runtime artifact selected for package: {path.relative_to(ROOT)}")
        payload.append(path)

    if output.exists():
        output.unlink()

    included: list[str] = []
    with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as zf:
        for path in payload:
            rel = path.relative_to(ROOT).as_posix()
            zf.write(path, arcname=f"{ROOT.name}/{rel}")
            included.append(rel)

    with zipfile.ZipFile(output, "r") as zf:
        names = zf.namelist()
    forbidden = [n for n in names if Path(n).name in FORBIDDEN_RELEASE_RUNTIME_NAMES]
    if forbidden:
        output.unlink(missing_ok=True)
        raise RuntimeError("forbidden runtime artifacts found after packaging: " + ", ".join(forbidden))

    digest = hashlib.sha256(output.read_bytes()).hexdigest()
    return {
        "status": "ok",
        "output": str(output),
        "files": len(included),
        "sha256": digest,
        "runtime_state_included": False,
        "credentials_included": False,
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("output", nargs="?", default=str(ROOT.parent / f"{ROOT.name}.zip"))
    args = parser.parse_args()
    print(json.dumps(build(Path(args.output)), indent=2))


if __name__ == "__main__":
    main()
