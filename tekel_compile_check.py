#!/usr/bin/env python3
"""Compile every project Python source without generating bytecode artifacts."""
from __future__ import annotations

from pathlib import Path


def main() -> int:
    root = Path(__file__).resolve().parent
    failures: list[str] = []
    compiled = 0
    for path in sorted(root.rglob("*.py")):
        if any(part in {"__pycache__", ".venv", "venv", ".tekel_update_backups"} for part in path.parts):
            continue
        try:
            source = path.read_text(encoding="utf-8")
            compile(source, str(path), "exec", dont_inherit=True)
            compiled += 1
        except Exception as exc:  # pragma: no cover - explicit CLI failure path
            failures.append(f"{path.relative_to(root)}: {type(exc).__name__}: {exc}")
    if failures:
        print({"compile_check": "failed", "compiled": compiled, "failures": failures})
        return 1
    print({"compile_check": "ok", "compiled_python_files": compiled, "bytecode_written": False})
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
