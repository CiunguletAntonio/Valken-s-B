#!/usr/bin/env python3
"""Install verified TEKEL code in place, preserving credentials and runtime state.

The project lock is held throughout mutation. No application import, network,
account request, order or automatic process stop is performed.
"""
from __future__ import annotations

import argparse
import ast
from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import shlex
import stat
import subprocess
import tempfile
from typing import Any, Iterator
import uuid

MANIFEST_NAME = "TEKEL_V8_23_43_8_MANIFEST.json"
PENDING_NAME = ".tekel_update_pending.json"
IDENTITY_FILES = ("app.py", "tekel_runtime_config.py", "start_live_mac.sh")
PROTECTED_PARTS = {
    ".env", "logs", ".venv", "venv", "env", ".git", ".vscode", "audit", "__pycache__",
    ".pytest_cache", ".tekel_update_backups", PENDING_NAME,
}


class UpdateError(RuntimeError):
    """A verified update cannot safely proceed."""


def _digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _relative(value: Any) -> Path:
    if not isinstance(value, str) or not value or "\\" in value or "\0" in value:
        raise UpdateError("Cale invalidă în manifest.")
    path = PurePosixPath(value)
    if path.is_absolute() or path.as_posix() != value or any(p in {"", ".", ".."} for p in path.parts):
        raise UpdateError(f"Cale nepermisă în manifest: {value!r}")
    if any(part.casefold() in PROTECTED_PARTS for part in path.parts) or path.suffix.casefold() in {".pyc", ".pyo"}:
        raise UpdateError(f"Fișier protejat, exclus din actualizare: {value}")
    return Path(*path.parts)


def _safe_path(root: Path, relative: Path) -> Path:
    if root.is_symlink():
        raise UpdateError(f"Actualizarea nu traversează symlink: {root}")
    current = root
    for part in relative.parts:
        current = current / part
        if current.is_symlink():
            raise UpdateError(f"Actualizarea nu traversează symlink: {current}")
    if current.exists() and not current.is_file():
        raise UpdateError(f"Ținta nu este fișier obișnuit: {current}")
    return current


def _project(path: Path) -> Path:
    if path.is_symlink() or not path.is_dir():
        raise UpdateError(f"Director de proiect invalid: {path}")
    result = path.resolve()
    for name in IDENTITY_FILES:
        if not _safe_path(result, Path(name)).is_file():
            raise UpdateError(f"Ținta nu este proiectul TEKEL așteptat; lipsește {name}.")
    try:
        tree = ast.parse((result / "app.py").read_text(encoding="utf-8"))
        versions = [node.value.value for node in tree.body
                    if isinstance(node, ast.Assign) and isinstance(node.value, ast.Constant)
                    and isinstance(node.value.value, str)
                    and any(isinstance(target, ast.Name) and target.id == "APP_VERSION" for target in node.targets)]
    except (OSError, SyntaxError) as exc:
        raise UpdateError("Nu se poate valida identitatea aplicației țintă.") from exc
    if not any(v.startswith("TEKEL_") for v in versions):
        raise UpdateError("APP_VERSION nu identifică o aplicație TEKEL.")
    return result


def _payload(source: Path, target: Path) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    if source.is_symlink():
        raise UpdateError("Directorul sursă nu poate fi symlink.")
    source = source.resolve()
    if source == target:
        raise UpdateError("Sursa actualizării și proiectul țintă trebuie să fie directoare diferite.")
    manifest_path = _safe_path(source, Path(MANIFEST_NAME))
    try:
        raw = manifest_path.read_bytes()
        manifest = json.loads(raw)
    except (OSError, ValueError) as exc:
        raise UpdateError(f"Manifestul de livrare lipsește sau este invalid: {manifest_path}") from exc
    if not isinstance(manifest, dict) or not isinstance(manifest.get("payload_files"), list) or not manifest["payload_files"]:
        raise UpdateError("Manifestul trebuie să conțină payload_files nevid.")
    entries: list[dict[str, Any]] = []
    seen: set[str] = set()
    for row in manifest["payload_files"]:
        if not isinstance(row, dict):
            raise UpdateError("Intrare invalidă în payload_files.")
        relative = _relative(row.get("path"))
        name = relative.as_posix()
        if name == MANIFEST_NAME:
            raise UpdateError("Manifestul nu își poate include propriul checksum în payload_files.")
        if name.casefold() in seen:
            raise UpdateError(f"Fișier duplicat în manifest: {name}")
        seen.add(name.casefold())
        mode = row.get("mode", 0o644)
        if isinstance(mode, bool) or not isinstance(mode, int) or mode < 0 or mode & ~0o777:
            raise UpdateError(f"Mod POSIX invalid pentru {name}")
        file = _safe_path(source, relative)
        try:
            data = file.read_bytes()
        except OSError as exc:
            raise UpdateError(f"Fișier de livrare inaccesibil: {name}") from exc
        if _digest(data) != row.get("sha256"):
            raise UpdateError(f"Checksum invalid pentru {name}; actualizarea nu a început.")
        _safe_path(target, relative)
        try:
            if relative.suffix == ".py":
                ast.parse(data, filename=name)
            elif relative.suffix in {".sh", ".command"}:
                subprocess.run(["bash", "-n", str(file)], check=True, capture_output=True)
        except (SyntaxError, subprocess.CalledProcessError) as exc:
            raise UpdateError(f"Sintaxă invalidă în livrare: {name}") from exc
        entries.append({"path": name, "sha256": _digest(data), "mode": mode, "data": data})
    # The manifest cannot hash itself in payload_files. Install its already-read,
    # validated bytes as an explicit bookkeeping artifact, covered by the backup
    # and rollback exactly like every other updated file.
    _safe_path(target, Path(MANIFEST_NAME))
    entries.append({"path": MANIFEST_NAME, "sha256": _digest(raw), "mode": 0o644, "data": raw})
    return {"release_version": manifest.get("release_version", "TEKEL43.8"),
            "manifest_sha256": _digest(raw)}, entries


@contextmanager
def _project_lock(target: Path, *, create: bool) -> Iterator[None]:
    import fcntl

    logs = target / "logs"
    if logs.is_symlink() or (logs.exists() and not logs.is_dir()):
        raise UpdateError("Directorul logs nu este un director local obișnuit.")
    lock = logs / "tekel_runtime_instance.lock"
    if lock.is_symlink():
        raise UpdateError("Fișierul de lock nu poate fi symlink.")
    if not lock.exists() and not create:
        yield
        return
    if create:
        logs.mkdir(exist_ok=True)
    with lock.open("a+b" if create else "rb") as handle:
        try:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise UpdateError("TEKEL rulează în directorul țintă. Oprește-l înainte de actualizare; instalatorul nu oprește procesul.") from exc
        try:
            yield
        finally:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def _atomic_write(path: Path, data: bytes, mode: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, raw_temp = tempfile.mkstemp(prefix=".tekel-update-", dir=path.parent)
    temporary = Path(raw_temp)
    try:
        with os.fdopen(fd, "wb") as stream:
            os.fchmod(stream.fileno(), mode)
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def _restore(target: Path, backup: Path, records: list[dict[str, Any]], *, check_installed: bool,
             preflight_only: bool = False) -> None:
    loaded = []
    for record in records:
        relative = _relative(record["path"])
        destination = _safe_path(target, relative)
        if check_installed and destination.exists():
            expected = {record["installed_sha256"], record.get("original_sha256")}
            if _digest(destination.read_bytes()) not in expected:
                raise UpdateError(f"Codul {record['path']} s-a schimbat după instalare; rollback refuzat pentru a păstra modificarea.")
        data = None
        if record["existed"]:
            data = _safe_path(backup / "files", relative).read_bytes()
            if _digest(data) != record["original_sha256"]:
                raise UpdateError(f"Backup corupt pentru {record['path']}")
        loaded.append((record, destination, data))
    if preflight_only:
        return
    # Keep the new app's pending-update guard until every other old file is
    # restored. Old launchers then still reach the guarded new app; app.py is
    # the last activation switch once the restored code is internally coherent.
    loaded.sort(key=lambda item: 2 if item[0]["path"] == "app.py"
                else 1 if item[0]["path"] in {"start_live_mac.sh", "run_mac.sh"} else 0)
    for record, destination, data in loaded:
        if data is None:
            destination.unlink(missing_ok=True)
        else:
            _atomic_write(destination, data, record["original_mode"])


def check_update(source: Path, target: Path) -> dict[str, Any]:
    target = _project(target)
    if (target / PENDING_NAME).exists():
        raise UpdateError("Există o actualizare întreruptă; restaurează backupul indicat în .tekel_update_pending.json.")
    metadata, entries = _payload(source, target)
    with _project_lock(target, create=False):
        return {"status": "CHECK_OK", **metadata, "target": str(target), "payload_files": len(entries),
                "runtime_or_credentials_modified": False}


def install_update(source: Path, target: Path) -> dict[str, Any]:
    target = _project(target)
    if (target / PENDING_NAME).exists():
        raise UpdateError("Există o actualizare întreruptă; restaurează backupul indicat în .tekel_update_pending.json.")
    metadata, entries = _payload(source, target)
    with _project_lock(target, create=True):
        _project(target)
        pending = target / PENDING_NAME
        if pending.exists() or pending.is_symlink():
            raise UpdateError("Există o actualizare întreruptă; restaurează backupul înaintea altei instalări.")
        backup_root = target / ".tekel_update_backups"
        if backup_root.is_symlink() or (backup_root.exists() and not backup_root.is_dir()):
            raise UpdateError("Directorul de backup nu este sigur.")
        backup_root.mkdir(mode=0o700, exist_ok=True)
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
        backup = backup_root / (stamp + "_" + uuid.uuid4().hex[:8])
        backup.mkdir(mode=0o700)
        records = []
        for entry in entries:
            relative = _relative(entry["path"])
            destination = _safe_path(target, relative)
            record = {"path": entry["path"], "existed": destination.exists(),
                      "installed_sha256": entry["sha256"]}
            if destination.exists():
                old = destination.read_bytes()
                record.update(original_sha256=_digest(old), original_mode=stat.S_IMODE(destination.stat().st_mode))
                saved = backup / "files" / relative
                saved.parent.mkdir(parents=True, exist_ok=True)
                saved.write_bytes(old)
            records.append(record)
        backup_manifest = {"status": "PREPARED", "target": str(target), **metadata, "files": records}
        record_path = backup / "backup_manifest.json"
        record_path.write_text(json.dumps(backup_manifest, indent=2) + "\n")
        try:
            _atomic_write(pending, json.dumps({"backup": str(backup), **metadata}).encode() + b"\n", 0o600)
            # Publish the guarded new entry point before replacing imported
            # runtime modules. The project lock also prevents normal startup.
            for entry in sorted(entries, key=lambda item: item["path"] != "app.py"):
                destination = _safe_path(target, _relative(entry["path"]))
                _atomic_write(destination, entry["data"], entry["mode"])
            backup_manifest["status"] = "INSTALLED"
            record_path.write_text(json.dumps(backup_manifest, indent=2) + "\n")
            pending.unlink()
        except BaseException as exc:
            try:
                _restore(target, backup, records, check_installed=False)
            except BaseException as rollback_error:
                raise UpdateError(f"Instalarea și restaurarea au eșuat. Păstrează backupul {backup} și nu porni aplicația.") from rollback_error
            backup_manifest["status"] = "AUTO_ROLLED_BACK"
            record_path.write_text(json.dumps(backup_manifest, indent=2) + "\n")
            pending.unlink(missing_ok=True)
            raise UpdateError(f"Instalarea a eșuat; codul anterior a fost restaurat. Backup: {backup}") from exc
        return {"status": "INSTALLED", **metadata, "target": str(target), "backup": str(backup),
                "payload_files": len(entries), "credentials_and_runtime_preserved": True,
                "start_command": shlex.join(["bash", str(target / "start_live_mac.sh")]),
                "rollback_command": shlex.join([
                    "python3", str(target / "tekel_update_installer.py"),
                    "--target", str(target), "--rollback", str(backup),
                ])}


def rollback_update(target: Path, backup: Path) -> dict[str, Any]:
    target = _project(target)
    base = target / ".tekel_update_backups"
    if base.is_symlink() or backup.is_symlink():
        raise UpdateError("Cale de backup nesigură.")
    backup = backup.resolve()
    if backup.parent != base.resolve():
        raise UpdateError("Rollback acceptă numai un backup direct al acestui proiect.")
    record_file = _safe_path(backup, Path("backup_manifest.json"))
    record = json.loads(record_file.read_text())
    if record.get("target") != str(target) or record.get("status") not in {"PREPARED", "INSTALLED", "ROLLBACK_PREPARED", "ROLLED_BACK", "AUTO_ROLLED_BACK"}:
        raise UpdateError("Backupul nu descrie o instalare reușită a acestui proiect.")
    with _project_lock(target, create=True):
        pending = target / PENDING_NAME
        if pending.is_symlink():
            raise UpdateError("Markerul de actualizare nu poate fi symlink.")
        if pending.exists() and json.loads(pending.read_text()).get("backup") != str(backup):
            raise UpdateError("Markerul descrie alt backup; rollback refuzat.")
        _restore(target, backup, record["files"], check_installed=True, preflight_only=True)
        _atomic_write(pending, json.dumps({"backup": str(backup), "operation": "rollback"}).encode() + b"\n", 0o600)
        record["status"] = "ROLLBACK_PREPARED"
        record_file.write_text(json.dumps(record, indent=2) + "\n")
        _restore(target, backup, record["files"], check_installed=True)
        record["status"] = "ROLLED_BACK"
        record_file.write_text(json.dumps(record, indent=2) + "\n")
        pending.unlink(missing_ok=True)
    return {"status": "ROLLED_BACK", "target": str(target), "backup": str(backup),
            "credentials_and_runtime_preserved": True}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--target", required=True, type=Path)
    parser.add_argument("--check-only", action="store_true")
    parser.add_argument("--rollback", type=Path)
    args = parser.parse_args()
    try:
        if args.rollback:
            if args.check_only:
                raise UpdateError("--check-only nu se combină cu --rollback.")
            result = rollback_update(args.target, args.rollback)
        elif args.check_only:
            result = check_update(Path(__file__).resolve().parent, args.target)
        else:
            result = install_update(Path(__file__).resolve().parent, args.target)
    except (UpdateError, OSError, ValueError) as exc:
        print(f"ACTUALIZARE OPRITĂ: {exc}")
        return 2
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
