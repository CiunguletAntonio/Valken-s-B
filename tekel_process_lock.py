#!/usr/bin/env python3
"""Cross-process singleton locks for TEKEL runtime safety.

A project-directory lock prevents two processes from mutating the same state and
journals.  A second account-scoped lock prevents two copies of the project from
trading the same Binance API account concurrently.  Lock files are persistent
metadata files; the operating-system advisory lock is authoritative.
"""
from __future__ import annotations

import hashlib
import json
import os
import socket
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, TextIO
from urllib.parse import urlparse


class InstanceLockError(RuntimeError):
    """Raised when another TEKEL process already owns a required lock."""


@dataclass
class _HeldLock:
    path: Path
    handle: TextIO
    label: str


def _safe_host_token(base_url: str) -> str:
    try:
        host = urlparse(str(base_url or "")).netloc or str(base_url or "binance")
    except Exception:
        host = str(base_url or "binance")
    cleaned = "".join(ch if ch.isalnum() else "_" for ch in host.lower()).strip("_")
    return (cleaned or "binance")[:48]


def account_lock_path(
    *,
    api_key: str,
    base_url: str,
    lock_root: Optional[Path] = None,
    account_identity: str = "",
) -> Path:
    """Return a non-secret account-scoped lock path.

    ``account_identity`` is the preferred stable local label shared by every
    TEKEL copy/API key that targets the same Binance account.  Falling back to
    the API key keeps the helper backwards compatible for non-live tests, but
    the application requires the explicit identity before enabling live mode.
    Neither value is written to disk; only a short SHA-256 fingerprint is used.
    """
    root = Path(lock_root or (Path.home() / ".tekel" / "locks")).expanduser()
    identity = str(account_identity or "").strip() or str(api_key or "")
    fingerprint = hashlib.sha256(identity.encode("utf-8")).hexdigest()[:20]
    return root / f"account_{_safe_host_token(base_url)}_{fingerprint}.lock"


def project_lock_path(project_dir: Path) -> Path:
    return Path(project_dir).resolve() / "logs" / "tekel_runtime_instance.lock"


def _try_lock(handle: TextIO) -> None:
    if os.name == "nt":  # pragma: no cover - Mac/Linux are the primary targets.
        import msvcrt

        handle.seek(0)
        # Ensure at least one byte exists for msvcrt.locking.
        if handle.tell() == 0:
            handle.write("\0")
            handle.flush()
        handle.seek(0)
        try:
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError as exc:
            raise BlockingIOError(str(exc)) from exc
        return

    import fcntl

    fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)


def _unlock(handle: TextIO) -> None:
    try:
        if os.name == "nt":  # pragma: no cover
            import msvcrt

            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl

            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
    except Exception:
        # Closing the file descriptor also releases the advisory lock.
        pass


def _read_existing_metadata(path: Path) -> Dict[str, Any]:
    try:
        payload = json.loads(path.read_text(encoding="utf-8", errors="replace"))
        return payload if isinstance(payload, dict) else {}
    except Exception:
        return {}


class RuntimeLockSet:
    """Own all required runtime locks until :meth:`release` or process exit."""

    def __init__(self) -> None:
        self._held: List[_HeldLock] = []
        self._released = False

    @property
    def held_paths(self) -> List[str]:
        return [str(item.path) for item in self._held]

    def acquire(
        self,
        *,
        project_dir: Path,
        app_version: str,
        mode: str,
        base_url: str,
        api_key: str = "",
        account_identity: str = "",
        require_account_lock: bool = False,
        account_lock_root: Optional[Path] = None,
    ) -> "RuntimeLockSet":
        if self._held:
            return self
        specs = [("project", project_lock_path(Path(project_dir)))]
        if require_account_lock:
            if not str(api_key or "").strip():
                raise InstanceLockError("account_lock_requires_non_empty_api_key")
            specs.append((
                "binance_account",
                account_lock_path(
                    api_key=api_key,
                    account_identity=account_identity,
                    base_url=base_url,
                    lock_root=account_lock_root,
                ),
            ))

        metadata = {
            "app_version": str(app_version),
            "mode": str(mode),
            "pid": os.getpid(),
            "ppid": os.getppid(),
            "hostname": socket.gethostname(),
            "started_ts": time.time(),
            "project_dir": str(Path(project_dir).resolve()),
            "base_url_host": _safe_host_token(base_url),
        }
        acquired: List[_HeldLock] = []
        try:
            for label, path in specs:
                path.parent.mkdir(parents=True, exist_ok=True)
                handle = path.open("a+", encoding="utf-8")
                try:
                    os.chmod(path, 0o600)
                except OSError:
                    pass
                try:
                    _try_lock(handle)
                except BlockingIOError as exc:
                    existing = _read_existing_metadata(path)
                    handle.close()
                    raise InstanceLockError(
                        f"runtime_lock_already_held label={label} path={path} owner={existing or 'unknown'}"
                    ) from exc
                row = {**metadata, "lock_label": label, "lock_path": str(path)}
                handle.seek(0)
                handle.truncate(0)
                handle.write(json.dumps(row, ensure_ascii=False, indent=2, sort_keys=True))
                handle.flush()
                os.fsync(handle.fileno())
                acquired.append(_HeldLock(path=path, handle=handle, label=label))
            self._held = acquired
            self._released = False
            return self
        except Exception:
            for item in reversed(acquired):
                _unlock(item.handle)
                item.handle.close()
            raise

    def release(self) -> None:
        if self._released:
            return
        for item in reversed(self._held):
            _unlock(item.handle)
            try:
                item.handle.close()
            except Exception:
                pass
        self._held.clear()
        self._released = True

    def __enter__(self) -> "RuntimeLockSet":
        return self

    def __exit__(self, _exc_type: Any, _exc: Any, _tb: Any) -> None:
        self.release()
