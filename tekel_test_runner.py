#!/usr/bin/env python3
"""Discover and execute every top-level deterministic test, including files without main.

One process per module; credentials, runtime state and network are isolated. A
missing runner, empty discovery, import failure or timeout is a failure, not PASS.
"""
from __future__ import annotations

import argparse
import ast
import importlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import traceback

ROOT = Path(__file__).resolve().parent


def worker(name: str, output: Path) -> int:
    import conftest  # noqa: F401: install isolated runtime before importing app
    results = []
    try:
        module = importlib.import_module(name)
        source_file = getattr(module, "__file__", None)
        if not isinstance(source_file, str) or not source_file:
            raise RuntimeError(f"test_module_source_file_missing:{name}")
        tree = ast.parse(Path(source_file).read_text())
        names = [n.name for n in tree.body if isinstance(n, ast.FunctionDef) and n.name.startswith("test_")]
        if names:
            calls = [(name, getattr(module, name)) for name in names]
        else:
            runner = getattr(module, "main", getattr(module, "run", None))
            if not callable(runner):
                raise RuntimeError("no_tests_or_script_runner")
            calls = [("script_runner", runner)]
        for label, call in calls:
            try:
                call()
                results.append({"test": label, "status": "PASS"})
            except BaseException as exc:
                results.append({"test": label, "status": "FAIL", "error": str(exc), "traceback": traceback.format_exc()})
    except BaseException as exc:
        results.append({"test": "import_or_discovery", "status": "FAIL", "error": str(exc), "traceback": traceback.format_exc()})
    output.write_text(json.dumps(results, indent=2), encoding="utf-8")
    return int(any(row["status"] != "PASS" for row in results))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--module", action="append", default=[])
    parser.add_argument("--out", default="audit/tests_v43_8")
    parser.add_argument("--worker", nargs=2, metavar=("MODULE", "JSON"))
    args = parser.parse_args()
    if args.worker:
        return worker(args.worker[0], Path(args.worker[1]))
    # Some historical tests spawn clean child interpreters. Run the entire
    # graph in a disposable copy so even those children cannot write into the
    # release tree or inherit production credentials.
    if os.environ.get("TEKEL_VALIDATION_IN_SANDBOX") != "1":
        from tekel_validation_sandbox import copy_release, sanitized_environment, source_snapshot
        output_path = Path(args.out).resolve()
        def protected_snapshot() -> dict[str, str]:
            snapshot = source_snapshot(ROOT)
            if output_path.is_relative_to(ROOT):
                prefix = output_path.relative_to(ROOT).as_posix().rstrip("/") + "/"
                snapshot = {k: v for k, v in snapshot.items() if not k.startswith(prefix)}
            return snapshot
        before = protected_snapshot()
        with tempfile.TemporaryDirectory(prefix="tekel_tests_release_") as temp_root:
            destination = Path(temp_root) / ROOT.name
            copy_release(ROOT, destination)
            forwarded = ["--out", str(output_path)]
            for module_name in args.module:
                forwarded.extend(["--module", module_name])
            completed = subprocess.run([sys.executable, str(destination / Path(__file__).name), *forwarded], cwd=destination, env=sanitized_environment(destination), check=False)
        if before != protected_snapshot():
            raise RuntimeError("test_execution_modified_protected_release_source")
        return int(completed.returncode)
    # Require real application dependencies; tests may not hide their absence
    # behind the historical fixture stubs.
    for dependency in ("flask", "requests", "websocket"):
        importlib.import_module(dependency)
    files = sorted(ROOT.glob("*tests.py"))
    if args.module:
        files = [p for p in files if p.stem in args.module]
        if {p.stem for p in files} != set(args.module):
            raise ValueError("requested_test_module_missing")
    if not files:
        raise ValueError("empty_test_discovery")
    out = Path(args.out).resolve()
    out.mkdir(parents=True, exist_ok=True)
    summary = []
    with tempfile.TemporaryDirectory(prefix="tekel_test_network_") as temp:
        guard = Path(temp)
        (guard / "sitecustomize.py").write_text('''import socket,os,json,atexit
attempts=[]
def deny(*a,**k):
 attempts.append("network_connection_attempt")
 raise RuntimeError("TEKEL_TEST_NETWORK_DISABLED")
socket.socket.connect=deny
socket.socket.connect_ex=deny
socket.create_connection=deny
def save():
 with open(os.environ["TEKEL_TEST_NETWORK_LOG"],"a") as f:f.write(json.dumps({"attempts":len(attempts)})+"\\n")
atexit.register(save)
''')
        env = {k: v for k, v in os.environ.items() if not k.startswith(("BINANCE_", "BOTAFIN_")) and k not in {"API_KEY", "API_SECRET", "SECRET_KEY"}}
        env.update({"PYTHONDONTWRITEBYTECODE": "1", "PYTHONPATH": str(guard) + os.pathsep + str(ROOT), "BOTAFIN_TEST_RUNTIME": "1", "BINANCE_TRADING_ENABLED": "0", "BINANCE_API_KEY": "", "BINANCE_API_SECRET": "", "BOTAFIN_LIVE_CONFIRMATION": "", "TEKEL_TEST_NETWORK_LOG": str(out / "network.jsonl")})
        (out / "network.jsonl").write_text("")
        # Clean-probe tests intentionally replace PYTHONPATH with the project
        # root. Keep the same guard there inside the disposable copy, so those
        # interpreters are covered as well.
        root_guard = ROOT / "sitecustomize.py"
        if root_guard.exists():
            raise RuntimeError("test_guard_would_overwrite_existing_sitecustomize")
        root_guard.write_text((guard / "sitecustomize.py").read_text())
        try:
            for path in files:
                target = out / (path.stem + ".json")
                target.unlink(missing_ok=True)
                try:
                    result = subprocess.run([sys.executable, str(Path(__file__).resolve()), "--worker", path.stem, str(target)], cwd=ROOT, env=env, text=True, capture_output=True, timeout=120)
                    (out / (path.stem + ".log")).write_text(result.stdout + "\nSTDERR\n" + result.stderr)
                    rows = json.loads(target.read_text()) if target.exists() else []
                    item = {"module": path.stem, "passed": sum(r["status"] == "PASS" for r in rows), "failed": sum(r["status"] != "PASS" for r in rows), "exit": result.returncode, "discovered": len(rows)}
                    if not rows or result.returncode and not item["failed"]:
                        item["failed"] += 1
                except subprocess.TimeoutExpired:
                    item = {"module": path.stem, "passed": 0, "failed": 1, "error": "timeout"}
                summary.append(item)
                print(json.dumps(item), flush=True)
        finally:
            root_guard.unlink(missing_ok=True)
    payload = {"modules": summary, "passed": sum(r["passed"] for r in summary), "failed": sum(r["failed"] for r in summary), "network_attempts": sum(json.loads(line)["attempts"] for line in (out / "network.jsonl").read_text().splitlines())}
    (out / "summary.json").write_text(json.dumps(payload, indent=2))
    print(json.dumps({k: v for k, v in payload.items() if k != "modules"}))
    return int(payload["failed"] != 0)


if __name__ == "__main__":
    raise SystemExit(main())
