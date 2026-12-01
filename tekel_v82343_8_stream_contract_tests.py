"""Deterministic transport/temporal regressions; no server, socket or account."""
from __future__ import annotations

from collections import deque
from contextlib import contextmanager
from decimal import Decimal
import json
import sys
import threading
import time
from types import SimpleNamespace
from typing import Any, Iterator
from unittest.mock import patch

import market_stream as module
from market_stream import MarketStreamCache, PriceSnapshot


class Clock:
    def __init__(self) -> None:
        self.wall = 1000.0
        self.mono = 1000.0

    def advance(self, seconds: float) -> None:
        self.wall += seconds
        self.mono += seconds


@contextmanager
def clocked() -> Iterator[Clock]:
    clock = Clock()
    with patch.object(module.time, "time", side_effect=lambda: clock.wall), patch.object(module.time, "monotonic", side_effect=lambda: clock.mono):
        yield clock


class Socket:
    def __init__(self, *, fail: bool = False, gate: threading.Event | None = None) -> None:
        self.sent: list[dict[str, Any]] = []
        self.close_count = 0
        self.fail = fail
        self.gate = gate
        self.keep_running = True

    def send(self, value: str) -> None:
        self.sent.append(json.loads(value))

    def close(self, **_kwargs: Any) -> None:
        self.close_count += 1
        if self.gate is not None:
            self.gate.wait(timeout=2)
        if self.fail:
            raise RuntimeError("injected_close_failure")


def stream(**kwargs: Any) -> MarketStreamCache:
    config: dict[str, Any] = dict(enabled=True, base_url="wss://stream.binance.com:9443", stale_sec=5,
                  reconnect_sec=1, live_tape_enabled=True, live_depth_enabled=True,
                  watchlist_stability_min_sec=0, watchlist_overlap_hold_ratio=0,
                  tape_symbol_warmup_sec=0, depth_symbol_warmup_sec=0,
                  log=lambda *_a, **_k: None)
    config.update(kwargs)
    return MarketStreamCache(**config)


def arm(cache: MarketStreamCache, kind: str, ws: Socket | None = None) -> Socket:
    ws = ws or Socket()
    if kind == "market":
        cache._ws = ws
        cache._on_open()
    else:
        setattr(cache, "_" + kind + "_ws", ws)
        setattr(cache, "_" + kind + "_watchlist", {"AAAUSDC"})
        getattr(cache, "_on_" + kind + "_open")(ws)
        request = ws.sent[-1]["id"]
        getattr(cache, "_on_" + kind + "_message")(json.dumps({"id": request, "result": None}))
    return ws


def price(cache: MarketStreamCache, amount: str = "100") -> None:
    cache._upsert("AAAUSDC", last_price=Decimal(amount), bid=Decimal(amount), ask=Decimal(amount), source="test")


def test_raw_36_seconds_never_claims_complete_60_second_return() -> None:
    with clocked() as clock:
        cache = stream()
        arm(cache, "market")
        cache._market_connection_open_ts = clock.wall - 40
        points = [(clock.wall - 36 + i * 36 / 719, Decimal(100) + Decimal(2) * i / 719, Decimal(0), Decimal(0), "test") for i in range(720)]
        cache._history["AAAUSDC"] = deque(points)
        cache._prices["AAAUSDC"] = PriceSnapshot("AAAUSDC", Decimal(102), Decimal(102), Decimal(102), clock.wall, "test")
        result = cache.momentum_profile("AAAUSDC")
        assert result["available"] is True
        assert result["ret_60s"] is None
        assert result["window_coverage"]["60"]["complete"] is False
        assert result["ret_30s"] is not None
        assert result["window_coverage"]["30"]["complete"] is True


def test_dense_receivers_retain_full_60_second_anchors_with_bounded_memory() -> None:
    with clocked() as clock:
        cache = stream()
        arm(cache, "market")
        begun = time.perf_counter()
        for index in range(120001):
            clock.wall = 1000 + index / 500
            clock.mono = clock.wall
            price(cache, str(Decimal(100) + Decimal(index) / 1000000))
        result = cache.momentum_profile("AAAUSDC")
        elapsed = time.perf_counter() - begun
        assert len(cache._history["AAAUSDC"]) == 720
        assert len(cache._history_buckets["AAAUSDC"]) <= 180
        assert result["history_points"] <= 1440
        for window in (3, 10, 30, 60):
            coverage = result["window_coverage"][str(window)]
            assert coverage["complete"] is True
            assert coverage["anchor_ts"] <= clock.wall - window
            assert coverage["actual_duration_sec"] >= window
            assert 0 <= coverage["anchor_lag_sec"] <= cache._history_bucket_sec + .001
            assert result[f"ret_{window}s"] is not None
        assert result["window_coverage"]["60"]["updates_complete"] is False
        print(json.dumps({"stream_benchmark": {"updates": 120001, "span_seconds": 240,
              "elapsed_seconds": elapsed, "raw_points": len(cache._history["AAAUSDC"]),
              "buckets": len(cache._history_buckets["AAAUSDC"]), "profile_points": result["history_points"],
              "max_representatives_plus_raw": 1440}}))


def test_old_spike_and_trough_survive_raw_ring_eviction() -> None:
    with clocked() as clock:
        cache = stream()
        arm(cache, "market")
        for index in range(10001):
            clock.wall = 1000 + index / 125
            clock.mono = clock.wall
            value = "200" if index == 100 else "50" if index == 101 else "100"
            price(cache, value)
        result = cache.momentum_profile("AAAUSDC")
        assert all(point[1] == 100 for point in cache._history["AAAUSDC"])
        assert result["peak_price"] == "200"
        assert result["trough_price"] == "50"


def test_cutoff_anchor_never_uses_a_later_observation() -> None:
    with clocked() as clock:
        cache = stream()
        arm(cache, "market")
        price(cache, "100")
        clock.advance(.0001)
        price(cache, "50")
        clock.advance(59.9999)
        price(cache, "110")
        result = cache.momentum_profile("AAAUSDC", windows_sec=(60,))
        assert abs(result["ret_60s"] - .1) < 1e-12
        assert result["window_coverage"]["60"]["anchor_ts"] == 1000


def test_new_market_generation_rejects_old_anchors() -> None:
    with clocked() as clock:
        cache = stream()
        arm(cache, "market")
        for _ in range(91):
            price(cache)
            clock.advance(1)
        assert cache.momentum_profile("AAAUSDC")["window_coverage"]["60"]["complete"] is True
        arm(cache, "market", Socket())
        assert not cache._history_buckets
        price(cache, "101")
        result = cache.momentum_profile("AAAUSDC")
        assert result["ret_60s"] is None
        assert result["window_coverage"]["60"]["complete"] is False
        assert result["source_generation"] == 2


def test_short_history_policy_remains_incomplete_for_longer_requests() -> None:
    with clocked() as clock:
        cache = stream(history_sec=20)
        arm(cache, "market")
        for _ in range(91):
            price(cache)
            clock.advance(1)
        result = cache.momentum_profile("AAAUSDC")
        assert result["ret_60s"] is None
        assert result["window_coverage"]["10"]["complete"] is True


def test_momentum_unavailable_paths_preserve_v2_coverage_contract() -> None:
    with clocked() as clock:
        cache = stream()
        for symbol in ("", "UNKNOWNUSDC"):
            result = cache.momentum_profile(symbol)
            assert result["temporal_contract_version"] == 2
            assert result["evaluated_ts"] == clock.wall
            assert all(not value["complete"] for value in result["window_coverage"].values())
        arm(cache, "market")
        price(cache)
        clock.advance(7)
        result = cache.momentum_profile("AAAUSDC")
        assert result["reason"] == "stream_snapshot_stale"
        assert all(not value["complete"] for value in result["window_coverage"].values())


def test_no_observation_in_short_window_is_not_a_zero_return() -> None:
    with clocked() as clock:
        cache = stream()
        arm(cache, "market")
        for _ in range(70):
            price(cache)
            clock.advance(1)
        clock.advance(3)
        result = cache.momentum_profile("AAAUSDC", windows_sec=(3, 60), max_age_sec=5)
        assert result["available"] is True
        assert result["ret_3s"] is None
        assert result["window_coverage"]["3"]["reason"] == "no_recent_window_observation"


def test_wall_clock_reversal_resets_price_retention_and_fails_closed() -> None:
    with clocked() as clock:
        cache = stream()
        arm(cache, "market")
        price(cache)
        clock.advance(1)
        price(cache)
        clock.wall -= 5
        price(cache)
        assert len(cache._history["AAAUSDC"]) == 1
        assert len(cache._history_buckets["AAAUSDC"]) == 1
        assert cache.momentum_profile("AAAUSDC")["available"] is False


def test_future_snapshot_is_rejected_without_fabricated_momentum() -> None:
    with clocked() as clock:
        cache = stream()
        arm(cache, "market")
        price(cache)
        clock.wall -= 1
        result = cache.momentum_profile("AAAUSDC")
        assert result["reason"] == "stream_snapshot_from_future"
        assert all(not value["complete"] for value in result["window_coverage"].values())


def test_market_data_stall_reconnects_before_long_tcp_timeout() -> None:
    with clocked() as clock:
        cache = stream()
        ws = arm(cache, "market")
        clock.advance(16)
        assert cache._recover_stalled_connections_once() == 1
        assert ws.close_count == 1
        assert cache._market_connected is False
        assert cache.status()["transport_liveness"]["stalled_reconnect_count"] == 1


def test_market_startup_has_bounded_grace_before_first_data() -> None:
    with clocked() as clock:
        cache = stream()
        ws = arm(cache, "market")
        clock.advance(14)
        assert cache._recover_stalled_connections_once() == 0
        assert ws.close_count == 0
        clock.advance(1)
        assert cache._recover_stalled_connections_once() == 1


def test_quiet_tape_with_server_heartbeats_does_not_reconnect() -> None:
    with clocked() as clock:
        cache = stream()
        ws = arm(cache, "tape")
        for _ in range(6):
            clock.advance(20)
            cache._mark_transport_progress("tape", ws)
            assert cache._recover_stalled_connections_once() == 0
        assert ws.close_count == 0
        assert cache._tape_connected is True
        assert cache.tape_profile("AAAUSDC")["available"] is False


def test_focused_transport_silence_invalidates_subscription_authority() -> None:
    with clocked() as clock:
        cache = stream()
        ws = arm(cache, "depth")
        assert cache._depth_subscription_ready_ts
        clock.advance(61)
        assert cache._recover_stalled_connections_once() == 1
        assert ws.close_count == 1
        assert cache._depth_connected is False
        assert not cache._depth_subscription_ready_ts
        assert not cache._depth_subscribed_streams
        assert cache._depth_reconnect.is_set()


def test_market_heartbeat_is_not_a_substitute_for_broad_market_data() -> None:
    with clocked() as clock:
        cache = stream()
        ws = arm(cache, "market")
        clock.advance(16)
        cache._mark_transport_progress("market", ws)
        assert cache._recover_stalled_connections_once() == 1
        assert ws.close_count == 1


def test_focused_updates_cannot_hide_a_broad_market_stream_stall() -> None:
    with clocked() as clock:
        cache = stream()
        ws = arm(cache, "market")
        clock.advance(16)
        price(cache)  # The old shared _last_message_ts would look fresh.
        assert cache._recover_stalled_connections_once() == 1
        assert ws.close_count == 1


def test_transport_deadlines_use_monotonic_time_across_wall_clock_jumps() -> None:
    with clocked() as clock:
        cache = stream()
        ws = arm(cache, "market")
        clock.wall += 1000000
        assert cache._recover_stalled_connections_once() == 0
        clock.wall -= 2000000
        clock.mono += 16
        assert cache._recover_stalled_connections_once() == 1
        assert ws.close_count == 1


def test_failed_close_retries_with_backoff_and_preserves_fail_closed_state() -> None:
    with clocked() as clock:
        cache = stream()
        ws = arm(cache, "market", Socket(fail=True))
        clock.advance(16)
        assert cache._recover_stalled_connections_once() == 1
        assert ws.close_count == 1
        clock.advance(1)
        assert cache._recover_stalled_connections_once() == 0
        clock.advance(1)
        assert cache._recover_stalled_connections_once() == 1
        assert ws.close_count == 2
        assert cache._market_connected is False


def test_blocking_close_does_not_block_watchdog_or_spawn_unbounded_workers() -> None:
    gate = threading.Event()
    cache = stream()
    try:
        with clocked() as clock:
            ws = arm(cache, "market", Socket(gate=gate))
            clock.advance(16)
            begun = time.perf_counter()
            assert cache._recover_stalled_connections_once() == 1
            assert time.perf_counter() - begun < .2
            worker = cache._socket_close_workers["market"]
            assert worker.is_alive()
            assert cache._lock.acquire(timeout=.1)
            cache._lock.release()
            clock.advance(20)
            assert cache._recover_stalled_connections_once() == 1
            assert cache._socket_close_workers["market"] is worker
            assert ws.close_count == 1
            assert cache.status()["transport_liveness"]["close_worker_alive"] is True
    finally:
        gate.set()
        for worker in cache._socket_close_workers.values():
            worker.join(timeout=1)


def test_native_abort_precedes_close_frame_and_uses_bounded_timeout() -> None:
    calls: list[Any] = []
    cache = stream()
    ws = Socket()
    ws.sock = SimpleNamespace(abort=lambda: calls.append("abort"))  # type: ignore[attr-defined]
    ws.close = lambda **kw: calls.append(("close", kw))  # type: ignore[method-assign]
    assert cache._request_socket_close(ws, stream_type="market", reason="fixture")
    assert calls == ["abort", ("close", {"timeout": 1})]
    assert ws.keep_running is False


def test_late_callbacks_and_pings_from_old_socket_generation_are_ignored() -> None:
    with clocked() as clock:
        cache = stream()
        old = arm(cache, "market")
        clock.advance(1)
        current = arm(cache, "market", Socket())
        baseline = cache._message_count
        cache._dispatch_socket_callback("market", old, cache._on_message, json.dumps([{"s": "AAAUSDC", "c": "999"}]))
        cache._dispatch_socket_callback("market", old, cache._on_close, None, "old")
        assert cache._mark_transport_progress("market", old) is False
        assert cache._market_connected is True
        assert cache._message_count == baseline
        assert "AAAUSDC" not in cache._prices
        assert cache._mark_transport_progress("market", current) is True


def test_fresh_new_generation_clears_recovery_hold_without_reusing_old_prices() -> None:
    with clocked() as clock:
        cache = stream()
        arm(cache, "market")
        price(cache)
        clock.advance(16)
        cache._recover_stalled_connections_once()
        clock.advance(1)
        arm(cache, "market", Socket())
        assert cache._last_error == ""
        assert cache.get("AAAUSDC") is None
        cache._on_message(json.dumps([{"s": "AAAUSDC", "c": "101"}]))
        assert cache._recover_stalled_connections_once() == 0
        assert cache.get("AAAUSDC").last_price == Decimal(101)  # type: ignore[union-attr]
        assert "market" not in cache._stalled_reconnect_generation


def test_stopped_cache_never_initiates_stale_recovery() -> None:
    with clocked() as clock:
        cache = stream()
        ws = arm(cache, "market")
        clock.advance(100)
        cache._stop.set()
        assert cache._recover_stalled_connections_once() == 0
        assert ws.close_count == 0


def test_tape_metadata_distinguishes_full_observation_from_count_truncation() -> None:
    with clocked() as clock:
        cache = stream(live_tape_max_points_per_symbol=20)
        arm(cache, "tape")
        clock.advance(70)
        for index in range(101):
            cache._record_tape_trade("AAAUSDC", price=Decimal(100), qty=Decimal(1), trade_ts_ms=0, buyer_is_maker=False, aggregate_id=index)
            clock.advance(.01)
        result = cache.tape_profile("AAAUSDC")
        assert result["available"] is True
        assert result["temporal_contract_version"] == 2
        assert result["window_coverage"]["30"]["complete"] is False
        assert result["window_coverage"]["30"]["retention_truncated"] is True
        assert result["tape_trades_30s"] == 20


def test_quiet_fully_observed_tape_window_is_not_labelled_truncated() -> None:
    with clocked() as clock:
        cache = stream()
        arm(cache, "tape")
        clock.advance(70)
        cache._record_tape_trade("AAAUSDC", price=Decimal(100), qty=Decimal(1), trade_ts_ms=0, buyer_is_maker=False, aggregate_id=1)
        result = cache.tape_profile("AAAUSDC")
        assert result["window_coverage"]["60"]["complete"] is True
        assert result["window_coverage"]["60"]["actual_duration_sec"] == 0
        assert result["tape_trades_60s"] == 1


def test_depth_metadata_reports_count_capped_windows_and_keeps_recent_window_complete() -> None:
    with clocked() as clock:
        cache = stream(live_depth_max_points_per_symbol=20)
        arm(cache, "depth")
        for index in range(71):
            cache._record_depth_snapshot("AAAUSDC", bids=[(Decimal(100), Decimal(2))], asks=[(Decimal(101), Decimal(1))], event_ts_ms=0, update_id=index)
            clock.advance(1)
        result = cache.depth_profile("AAAUSDC")
        assert result["available"] is True
        assert result["window_coverage"]["30"]["complete"] is False
        assert result["window_coverage"]["30"]["retention_truncated"] is True
        assert result["window_coverage"]["3"]["complete"] is True


def test_subscription_reset_cannot_use_previous_membership_coverage() -> None:
    with clocked() as clock:
        cache = stream()
        arm(cache, "tape")
        clock.advance(70)
        cache._record_tape_trade("AAAUSDC", price=Decimal(100), qty=Decimal(1), trade_ts_ms=0, buyer_is_maker=False, aggregate_id=1)
        assert cache.tape_profile("AAAUSDC")["window_coverage"]["60"]["complete"] is True
        clock.advance(1)
        arm(cache, "tape", Socket())
        cache._record_tape_trade("AAAUSDC", price=Decimal(101), qty=Decimal(1), trade_ts_ms=0, buyer_is_maker=False, aggregate_id=2)
        result = cache.tape_profile("AAAUSDC")
        assert result["window_coverage"]["60"]["complete"] is False
        assert result["tape_trades_60s"] == 1


def test_all_focused_unavailable_profiles_keep_temporal_metadata() -> None:
    with clocked():
        cache = stream()
        for function in (cache.tape_profile, cache.depth_profile):
            for symbol in ("", "AAAUSDC"):
                result = function(symbol)
                assert result["available"] is False
                assert result["temporal_contract_version"] == 2
                assert all(not window["complete"] for window in result["window_coverage"].values())


def test_focused_future_timestamps_fail_closed() -> None:
    with clocked() as clock:
        cache = stream()
        arm(cache, "tape")
        cache._record_tape_trade("AAAUSDC", price=Decimal(100), qty=Decimal(1), trade_ts_ms=0, buyer_is_maker=False, aggregate_id=1)
        clock.wall -= 1
        result = cache.tape_profile("AAAUSDC")
        assert result["available"] is False
        assert result["reason"] == "aggtrade_tape_from_future"


def test_websocket_callbacks_preserve_server_heartbeat_and_current_socket_identity() -> None:
    for kind in ("market", "tape", "depth"):
        cache = stream()
        captures: list[Any] = []

        class App(Socket):
            def __init__(self, _url: str, **callbacks: Any) -> None:
                super().__init__()
                self.callbacks = callbacks
                captures.append(self)

            def run_forever(self, **kwargs: Any) -> None:
                self.callbacks["on_open"](self)
                self.callbacks["on_ping"](self, b"heartbeat")
                self.callbacks["on_pong"](self, b"heartbeat")
                assert kwargs["ping_interval"] == 0
                assert kwargs["sslopt"]["check_hostname"] is True
                cache._stop.set()

        with patch.dict(sys.modules, {"websocket": SimpleNamespace(WebSocketApp=App)}):
            getattr(cache, "_run_forever" if kind == "market" else "_run_" + kind + "_forever")()
        assert len(captures) == 1
        assert kind in cache._transport_progress_monotonic
        assert not cache._socket_close_workers


def test_focused_price_updates_do_not_make_stale_broad_status_healthy() -> None:
    with clocked() as clock:
        cache = stream()
        arm(cache, "market")
        cache._on_message(json.dumps([{"s": "AAAUSDC", "c": "100"}]))
        assert cache.status()["healthy"] is True
        clock.advance(6)
        price(cache, "101")
        result = cache.status()
        assert result["healthy"] is False
        assert result["last_message_age_sec"] == 6
        assert result["last_price_update_age_sec"] == 0


def test_ack_empty_or_invalid_broad_frames_do_not_advance_market_data_health() -> None:
    with clocked() as clock:
        cache = stream()
        arm(cache, "market")
        cache._on_message(json.dumps([{"s": "AAAUSDC", "c": "100"}]))
        first_data = cache._market_data_progress_monotonic
        clock.advance(6)
        for payload in ("invalid_json", "[]", "{\"id\":1,\"result\":null}", "[{\"s\":\"AAAUSDC\",\"c\":\"0\"}]"):
            cache._on_message(payload)
            assert cache._market_data_progress_monotonic == first_data
            assert cache.status()["healthy"] is False
            assert cache.status()["transport_liveness"]["last_frame_age_sec"] == 0
