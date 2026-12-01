#!/usr/bin/env python3
"""V8.23.19 regressions for real-runtime validation and fail-closed parsing."""
from __future__ import annotations

import inspect
import json
import tempfile
from pathlib import Path
from typing import Any

from tekel_state_schema import CURRENT_SCHEMA_VERSION, migrate_state_payload
from tekel_test_support import endpoint_json
from tekel_v8232_execution_reliability_tests import app, patched, reset
from user_data_stream import UserDataStreamManager
from tekel_dependency_check import dependency_report, locked_versions


def _manager(logs: list[tuple[str, str, dict[str, Any]]]) -> UserDataStreamManager:
    return UserDataStreamManager(
        enabled=True,
        ws_api_url="wss://example.invalid",
        api_key="key",
        api_secret="secret",
        log=lambda level, event, **fields: logs.append((level, event, fields)),
    )


class _Socket:
    def __init__(self) -> None:
        self.closed = False

    def close(self) -> None:
        self.closed = True


def test_future_runtime_state_schema_is_rejected() -> None:
    try:
        migrate_state_payload({"schema_version": CURRENT_SCHEMA_VERSION + 1, "active_trade": {"status": "IDLE"}})
        raise AssertionError("future state schema must fail closed")
    except ValueError as exc:
        assert "newer than this application" in str(exc)


def test_future_runtime_state_file_enters_recovery_lock() -> None:
    reset()
    with tempfile.TemporaryDirectory() as td:
        state = Path(td) / "future_state.json"
        state.write_text(
            json.dumps({"schema_version": CURRENT_SCHEMA_VERSION + 1, "active_trade": {"status": "IDLE"}}),
            encoding="utf-8",
        )
        with patched(STATE_FILE=state, LEGACY_STATE_FILE=Path(td) / "missing.json", log_event=lambda *a, **k: None):
            app.load_runtime_state_from_disk()
    assert app.STATE_RECOVERY_REQUIRED is True
    assert app.ACTIVE_TRADE.status == "STATE_RECOVERY_REQUIRED"
    assert "state_load_failed" in app.STATE_RECOVERY_REASON


def test_user_stream_accepts_numeric_string_success_status() -> None:
    logs: list[tuple[str, str, dict[str, Any]]] = []
    manager = _manager(logs)
    manager._subscription_request_id = "req-1"
    manager._on_message(json.dumps({"id": "req-1", "status": "200", "result": {"subscriptionId": "17"}}))
    status = manager.status()
    assert status["subscribed"] is True
    assert status["subscription_id"] == 17


def test_user_stream_malformed_subscription_id_fails_session_closed() -> None:
    logs: list[tuple[str, str, dict[str, Any]]] = []
    manager = _manager(logs)
    socket = _Socket()
    manager._ws = socket
    manager._subscription_request_id = "req-2"
    manager._on_message(json.dumps({"id": "req-2", "status": 200, "result": {"subscriptionId": {"bad": True}}}))
    status = manager.status()
    assert status["subscribed"] is False
    assert status["last_error"] == "invalid_subscription_id"
    assert socket.closed is True
    assert any(event == "user_data_stream_malformed_subscription_ack" for _level, event, _fields in logs)


def test_user_stream_malformed_status_never_escapes_callback() -> None:
    logs: list[tuple[str, str, dict[str, Any]]] = []
    manager = _manager(logs)
    socket = _Socket()
    manager._ws = socket
    manager._subscription_request_id = "req-3"
    manager._on_message(json.dumps({"id": "req-3", "status": {"bad": True}, "error": {"msg": "truncated"}}))
    assert manager.status()["subscribed"] is False
    assert socket.closed is True


def test_real_http_endpoints_return_json_payloads() -> None:
    reset()
    health = endpoint_json(app, "/api/health")
    state = endpoint_json(app, "/api/state")
    assert health["version"] == "TEKEL_V8_23_43_8_STREAM_TIME_ADMISSION_CONTRACTS"
    assert isinstance(state["active_trade"], dict)


def test_complete_dependency_lock_is_exact_and_checker_reports_runtime_truthfully() -> None:
    """Validate the release lock without making unit tests host-environment dependent.

    The *real* interpreter/lock parity is an operational launch gate in
    ``run_mac.sh`` (``python tekel_dependency_check.py``).  A deterministic unit
    suite may legitimately run in a tool sandbox with dependency stubs or
    different package versions; it must still verify that the checker exposes
    those differences instead of falsely reporting PASS.
    """
    pins = locked_versions()
    assert len(pins) >= 14
    for required in ("Flask", "requests", "python-dotenv", "websocket-client", "certifi"):
        assert required in pins
        assert pins[required]
    report = dependency_report()
    assert report["lock_error"] == ""
    expected_ok = bool(
        report["python_supported"]
        and not report["missing"]
        and not report["locked_mismatches"]
    )
    assert report["ok"] is expected_ok


def test_scan_rows_bind_their_cycle_timestamp() -> None:
    source = inspect.getsource(app.scan_loop)
    assert "_updated_ts: float = now" in source
    assert '"updated_ts": _updated_ts' in source


def test_missing_tape_branch_has_no_unbound_reawakening_read() -> None:
    source = inspect.getsource(app._classify_instant_execution_trigger)
    assert "'price_reawakening_now' in locals()" not in source
    assert '"price_reawakening_now": False' in source


def run() -> None:
    tests = [value for name, value in sorted(globals().items()) if name.startswith("test_") and callable(value)]
    for test in tests:
        test()
    print({"tekel_v82319_validation_stream_state_tests": "ok", "tests": len(tests)})


if __name__ == "__main__":
    run()
