#!/usr/bin/env python3
from __future__ import annotations

import json
import logging
import queue
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any
from unittest.mock import patch

from tekel_process_lock import InstanceLockError, RuntimeLockSet, account_lock_path
from user_data_stream import UserDataStreamManager
from tekel_v8232_execution_reliability_tests import app


class FakeWebSocket:
    def __init__(self) -> None:
        self.sent: list[dict[str, Any]] = []
        self.close_count = 0

    def send(self, payload: str) -> None:
        self.sent.append(json.loads(payload))

    def close(self) -> None:
        self.close_count += 1


class CollectingHandler(logging.Handler):
    def __init__(self) -> None:
        super().__init__(level=logging.NOTSET)
        self.messages: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.messages.append(record.getMessage())


def _uds(**overrides: Any) -> UserDataStreamManager:
    kwargs: dict[str, Any] = {
        "enabled": True,
        "ws_api_url": "wss://example/ws-api/v3",
        "api_key": "key",
        "api_secret": "secret",
        "subscription_ack_timeout_sec": 2,
        "max_tracked_orders": 100,
        "order_retention_sec": 86400,
        "max_tracked_lists": 20,
        "log": lambda *_a, **_k: None,
    }
    kwargs.update(overrides)
    return UserDataStreamManager(**kwargs)


def test_project_lock_excludes_second_process_owner() -> None:
    with tempfile.TemporaryDirectory() as td:
        project = Path(td) / "project"
        first = RuntimeLockSet().acquire(project_dir=project, app_version="test", mode="research", base_url="https://api.binance.com")
        try:
            try:
                RuntimeLockSet().acquire(project_dir=project, app_version="test", mode="research", base_url="https://api.binance.com")
                raise AssertionError("second project lock unexpectedly acquired")
            except InstanceLockError:
                pass
        finally:
            first.release()
        second = RuntimeLockSet().acquire(project_dir=project, app_version="test", mode="research", base_url="https://api.binance.com")
        second.release()


def test_account_lock_blocks_same_key_across_project_copies() -> None:
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        first = RuntimeLockSet().acquire(
            project_dir=root / "copy_a", app_version="test", mode="live",
            base_url="https://api.binance.com", api_key="same-key", require_account_lock=True,
            account_lock_root=root / "account_locks",
        )
        try:
            try:
                RuntimeLockSet().acquire(
                    project_dir=root / "copy_b", app_version="test", mode="live",
                    base_url="https://api.binance.com", api_key="same-key", require_account_lock=True,
                    account_lock_root=root / "account_locks",
                )
                raise AssertionError("same Binance account lock unexpectedly acquired")
            except InstanceLockError:
                pass
        finally:
            first.release()


def test_account_lock_is_enforced_across_real_processes() -> None:
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        child_code = r"""
import sys, time
from pathlib import Path
from tekel_process_lock import RuntimeLockSet
root = Path(sys.argv[1])
lock = RuntimeLockSet().acquire(
    project_dir=root / 'child_project', app_version='test', mode='live',
    base_url='https://api.binance.com', api_key='cross-process-key',
    require_account_lock=True, account_lock_root=root / 'account_locks',
)
print('READY', flush=True)
try:
    time.sleep(30)
finally:
    lock.release()
"""
        child = subprocess.Popen(
            [sys.executable, "-c", child_code, str(root)],
            cwd=str(Path(__file__).resolve().parent),
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        )
        try:
            ready = child.stdout.readline().strip() if child.stdout is not None else ""
            if ready != "READY":
                stderr = child.stderr.read() if child.stderr is not None else ""
                raise AssertionError(f"child lock process failed: ready={ready!r} stderr={stderr!r}")
            try:
                RuntimeLockSet().acquire(
                    project_dir=root / 'parent_project', app_version='test', mode='live',
                    base_url='https://api.binance.com', api_key='cross-process-key',
                    require_account_lock=True, account_lock_root=root / 'account_locks',
                )
                raise AssertionError("cross-process Binance account lock unexpectedly acquired")
            except InstanceLockError:
                pass
        finally:
            child.terminate()
            try:
                child.wait(timeout=5)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait(timeout=5)


def test_explicit_account_identity_blocks_different_api_keys_for_same_account() -> None:
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        first = RuntimeLockSet().acquire(
            project_dir=root / "copy_a", app_version="test", mode="live",
            base_url="https://api.binance.com", api_key="key-a",
            account_identity="main-spot-account", require_account_lock=True,
            account_lock_root=root / "account_locks",
        )
        try:
            try:
                RuntimeLockSet().acquire(
                    project_dir=root / "copy_b", app_version="test", mode="live",
                    base_url="https://api.binance.com", api_key="key-b",
                    account_identity="main-spot-account", require_account_lock=True,
                    account_lock_root=root / "account_locks",
                )
                raise AssertionError("same account identity unexpectedly acquired with a different API key")
            except InstanceLockError:
                pass
        finally:
            first.release()


def test_account_lock_namespaces_testnet_and_production_without_exposing_key() -> None:
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        prod = account_lock_path(api_key="very-secret-key", base_url="https://api.binance.com", lock_root=root)
        testnet = account_lock_path(api_key="very-secret-key", base_url="https://testnet.binance.vision", lock_root=root)
        assert prod != testnet
        assert "very-secret-key" not in str(prod)
        lock = RuntimeLockSet().acquire(
            project_dir=root / "project", app_version="test", mode="live",
            base_url="https://api.binance.com", api_key="very-secret-key", require_account_lock=True,
            account_lock_root=root,
        )
        try:
            content = prod.read_text(encoding="utf-8")
            assert "very-secret-key" not in content
        finally:
            lock.release()


def test_user_stream_subscription_ack_timeout_closes_stuck_session() -> None:
    manager = _uds()
    manager.subscription_ack_timeout_sec = 0.05
    ws = FakeWebSocket()
    manager._on_open(ws)
    deadline = time.time() + 1.0
    while time.time() < deadline and ws.close_count == 0:
        time.sleep(0.01)
    assert ws.close_count == 1
    status = manager.status()
    assert status["subscription_ack_timeout_count"] == 1
    assert "ack_timeout" in status["last_error"]
    manager._on_close(None, "test")


def test_user_stream_ack_must_match_request_and_cancels_timer() -> None:
    manager = _uds()
    manager.subscription_ack_timeout_sec = 0.15
    ws = FakeWebSocket()
    manager._on_open(ws)
    request_id = ws.sent[0]["id"]
    manager._on_message(json.dumps({"id": "wrong", "status": 200, "result": {"subscriptionId": 7}}))
    assert manager.status()["subscribed"] is False
    manager._on_message(json.dumps({"id": request_id, "status": 200, "result": {"subscriptionId": 8}}))
    assert manager.status()["subscribed"] is True
    time.sleep(0.2)
    assert ws.close_count == 0
    assert manager.status()["subscription_ack_timeout_count"] == 0
    manager._on_close(None, "test")


def test_user_stream_cache_prunes_old_terminal_orders_but_keeps_active() -> None:
    manager = _uds()
    manager.max_tracked_orders = 2
    manager.order_retention_sec = 10000
    with manager._lock:
        for idx in range(3):
            row = {"order_id": idx, "client_order_id": f"c{idx}", "status": "FILLED", "received_ts": float(idx + 1)}
            manager._orders_by_order_id[str(idx)] = row
            manager._orders_by_client_id[f"c{idx}"] = row
            manager._fills_by_order_id[str(idx)] = [{"tradeId": idx}]
            manager._fills_by_client_id[f"c{idx}"] = manager._fills_by_order_id[str(idx)]
        active = {"order_id": 99, "client_order_id": "active", "status": "PARTIALLY_FILLED", "received_ts": 0.5}
        manager._orders_by_order_id["99"] = active
        manager._orders_by_client_id["active"] = active
        manager._prune_order_caches_locked(now=100.0)
        assert "99" in manager._orders_by_order_id
        assert len(manager._orders_by_order_id) == 2
        assert "active" in manager._orders_by_client_id
        assert manager._cache_prune_count >= 2


def test_user_stream_cache_does_not_evict_active_oco_list() -> None:
    manager = _uds()
    manager.max_tracked_lists = 1
    manager.order_retention_sec = 10
    with manager._lock:
        manager._lists_by_order_list_id["active"] = {"received_ts": 1.0, "raw": {"L": "EXECUTING"}}
        manager._lists_by_order_list_id["done"] = {"received_ts": 2.0, "raw": {"L": "ALL_DONE"}}
        manager._prune_order_caches_locked(now=100.0)
        assert "active" in manager._lists_by_order_list_id
        assert "done" not in manager._lists_by_order_list_id


def test_bounded_log_queue_preserves_overflow_synchronously() -> None:
    q: queue.Queue[Any] = queue.Queue(maxsize=1)
    q.put_nowait(object())
    fallback = CollectingHandler()
    handler = app.BoundedFallbackQueueHandler(q, [fallback])
    before = app.LOG_QUEUE_SYNC_FALLBACK_COUNT
    record = logging.LogRecord("test", logging.INFO, __file__, 1, "audit-record", (), None)
    record.tekel_priority = True
    handler.handle(record)
    assert fallback.messages == ["audit-record"]
    assert app.LOG_QUEUE_SYNC_FALLBACK_COUNT == before + 1
    assert q.qsize() == 1


def test_log_listener_failed_stop_remains_retryable() -> None:
    class FlakyListener:
        def __init__(self) -> None:
            self.calls = 0

        def stop(self) -> None:
            self.calls += 1
            if self.calls == 1:
                raise queue.Full("simulated bounded queue saturation")

    old_listener = app.LOG_QUEUE_LISTENER
    old_stopped = app.LOG_QUEUE_LISTENER_STOPPED
    fake = FlakyListener()
    app.LOG_QUEUE_LISTENER = fake
    app.LOG_QUEUE_LISTENER_STOPPED = False
    try:
        app.stop_log_queue_listener_once()
        assert app.LOG_QUEUE_LISTENER_STOPPED is False
        app.stop_log_queue_listener_once()
        assert app.LOG_QUEUE_LISTENER_STOPPED is True
        assert fake.calls == 2
    finally:
        app.LOG_QUEUE_LISTENER = old_listener
        app.LOG_QUEUE_LISTENER_STOPPED = old_stopped


def test_client_order_tokens_are_monotonic_milliseconds() -> None:
    app.LAST_CLIENT_ORDER_EPOCH_MS = 0
    with patch.object(app.time, "time", lambda: 1_700_000_000.0):
        first = app.next_client_order_epoch_token()
        second = app.next_client_order_epoch_token()
    assert first == "1700000000000"
    assert second == "1700000000001"
    assert app.extract_epoch_from_client_order_id(f"revbuy_AAA_{first}") == 1_700_000_000.0


def test_linked_client_ids_preserve_millisecond_buy_identity() -> None:
    buy_id = "revbuy_AAA_1700000000123"
    sell_id = app.build_linked_client_order_id("revsell", "AAA", buy_id)
    assert len(sell_id) <= 36
    assert app.infer_buy_client_id_from_sell_client_id(sell_id) == buy_id


def test_app_wires_user_stream_bounds_and_ack_timeout() -> None:
    assert app.USER_DATA_STREAM.subscription_ack_timeout_sec == app.USER_DATA_STREAM_SUBSCRIPTION_ACK_TIMEOUT_SEC
    assert app.USER_DATA_STREAM.max_tracked_orders == app.USER_DATA_STREAM_MAX_TRACKED_ORDERS
    assert app.USER_DATA_STREAM.order_retention_sec == app.USER_DATA_STREAM_ORDER_RETENTION_SEC
    assert app.USER_DATA_STREAM.max_tracked_lists == app.USER_DATA_STREAM_MAX_TRACKED_LISTS


def test_live_mode_requires_explicit_account_lock_identity() -> None:
    old_locks = app.RUNTIME_LOCKS
    app.RUNTIME_LOCKS = None
    try:
        with patch.object(app, "AUTO_TRADING_ENABLED", True), patch.object(app, "BINANCE_ACCOUNT_LOCK_ID", ""):
            try:
                app.acquire_runtime_instance_locks()
                raise AssertionError("live startup accepted a missing account lock identity")
            except SystemExit as exc:
                assert "BOTAFIN_BINANCE_ACCOUNT_LOCK_ID is mandatory for live mode" in str(exc)
    finally:
        app.release_runtime_instance_locks()
        app.RUNTIME_LOCKS = old_locks
    source = Path(app.__file__).read_text(encoding="utf-8")
    assert "account_identity=BINANCE_ACCOUNT_LOCK_ID" in source


def test_runtime_lock_is_acquired_before_state_engines_in_main_execution() -> None:
    source = Path(app.__file__).read_text(encoding="utf-8")
    acquire_index = source.index('if __name__ == "__main__":\n    # Acquire before state engines')
    paper_index = source.index("PAPER_ENGINE = PaperEngine(")
    research_index = source.index("RESEARCH_OUTCOME_TRACKER = ResearchOutcomeTracker(")
    assert acquire_index < paper_index < research_index


def test_signal_shutdown_unwinds_process_after_coordinated_flush() -> None:
    calls: list[str] = []
    with patch.object(app, "coordinated_shutdown", lambda reason: calls.append(reason)):
        try:
            app._signal_shutdown(15, None)
            raise AssertionError("signal handler returned without terminating the main loop")
        except SystemExit as exc:
            assert exc.code == 143
    assert calls == ["signal_15"]


def test_no_second_resolution_client_order_ids_remain_in_execution_paths() -> None:
    source = Path(app.__file__).read_text(encoding="utf-8")
    forbidden = [
        'revbuy_{_safe_client_id_asset_token(base_asset)}_{int(time.time())}',
        'timeout_sell_{_safe_client_id_asset_token(symbol)}_{int(time.time())}',
        'floor_sell_{_safe_client_id_asset_token(base_asset or symbol)}_{int(time.time())}',
    ]
    assert not any(token in source for token in forbidden)


def run() -> None:
    tests = [value for name, value in sorted(globals().items()) if name.startswith("test_") and callable(value)]
    for test in tests:
        test()
    print({"tekel_v82310_instance_stream_logging_tests": "ok", "tests": len(tests)})


if __name__ == "__main__":
    run()
