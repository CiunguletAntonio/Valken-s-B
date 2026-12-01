#!/usr/bin/env python3
"""Verify the exact locked runtime dependency graph required by TEKEL.

This check is intentionally separate from strategy tests: deterministic unit
suites may use stubs, while a real Mac launch requires every package below to
be importable by the same interpreter that will run ``app.py``.
"""
from __future__ import annotations

import argparse
import importlib
import importlib.metadata
import json
import sys
from pathlib import Path
from typing import Any

APP_VERSION = "TEKEL_V8_23_43_8_STREAM_TIME_ADMISSION_CONTRACTS"
REQUIRED = (
    ("requests", "requests"),
    ("dotenv", "python-dotenv"),
    ("flask", "Flask"),
    ("websocket", "websocket-client"),
    ("certifi", "certifi"),
)


def locked_versions() -> dict[str, str]:
    """Read exact ``name==version`` pins from the release lock file."""
    lock_path = Path(__file__).resolve().with_name("requirements.lock")
    pins: dict[str, str] = {}
    for raw in lock_path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "==" not in line:
            continue
        name, version = line.split("==", 1)
        name = name.strip()
        version = version.strip()
        if not name or not version:
            raise ValueError(f"invalid exact dependency pin: {raw!r}")
        pins[name] = version
    if not pins:
        raise ValueError("requirements.lock contains no exact dependency pins")
    return pins


def dependency_report() -> dict[str, Any]:
    rows: list[dict[str, Any]] = []
    for import_name, distribution_name in REQUIRED:
        try:
            importlib.import_module(import_name)
            try:
                version = importlib.metadata.version(distribution_name)
            except importlib.metadata.PackageNotFoundError:
                version = "unknown"
            rows.append({
                "import": import_name,
                "distribution": distribution_name,
                "available": True,
                "version": version,
                "error": "",
            })
        except Exception as exc:
            rows.append({
                "import": import_name,
                "distribution": distribution_name,
                "available": False,
                "version": "",
                "error": f"{type(exc).__name__}: {exc}",
            })
    lock_error = ""
    locked_rows: list[dict[str, Any]] = []
    try:
        pins = locked_versions()
        for distribution_name, expected_version in pins.items():
            try:
                actual_version = importlib.metadata.version(distribution_name)
                locked_rows.append({
                    "distribution": distribution_name,
                    "expected_version": expected_version,
                    "actual_version": actual_version,
                    "matches": actual_version == expected_version,
                    "error": "",
                })
            except importlib.metadata.PackageNotFoundError as exc:
                locked_rows.append({
                    "distribution": distribution_name,
                    "expected_version": expected_version,
                    "actual_version": "",
                    "matches": False,
                    "error": f"{type(exc).__name__}: {exc}",
                })
    except Exception as exc:
        lock_error = f"{type(exc).__name__}: {exc}"

    python_ok = sys.version_info >= (3, 10)
    missing = [row["distribution"] for row in rows if not row["available"]]
    locked_mismatches = [row for row in locked_rows if not row["matches"]]
    return {
        "app_version": APP_VERSION,
        "python_executable": sys.executable,
        "python_version": sys.version.split()[0],
        "python_supported": python_ok,
        "dependencies": rows,
        "locked_dependencies": locked_rows,
        "lock_error": lock_error,
        "locked_mismatches": locked_mismatches,
        "missing": missing,
        "ok": bool(python_ok and not missing and not lock_error and not locked_mismatches),
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--json", action="store_true", help="emit one JSON object")
    parser.add_argument("--quiet", action="store_true", help="emit output only on failure")
    args = parser.parse_args()
    report = dependency_report()
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    elif not args.quiet or not report["ok"]:
        print(f"TEKEL runtime dependency check: {'PASS' if report['ok'] else 'FAIL'}")
        print(f"python: {report['python_executable']} ({report['python_version']})")
        if not report["python_supported"]:
            print("Python 3.10+ este obligatoriu.")
        for row in report["dependencies"]:
            if row["available"]:
                print(f"{row['import']}: OK ({row['distribution']} {row['version']})")
            else:
                print(f"{row['import']}: MISSING ({row['distribution']}) -> {row['error']}")
        if report["lock_error"]:
            print(f"requirements.lock: INVALID -> {report['lock_error']}")
        for row in report["locked_mismatches"]:
            print(
                f"{row['distribution']}: VERSION MISMATCH "
                f"(expected {row['expected_version']}, actual {row['actual_version'] or 'missing'})"
            )
        if report["missing"]:
            print("Ruleaza: python -m pip install -r requirements.lock")
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
