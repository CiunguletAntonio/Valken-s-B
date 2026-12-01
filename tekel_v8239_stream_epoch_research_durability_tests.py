#!/usr/bin/env python3
from __future__ import annotations

import json
import tempfile
import threading
import time
from collections import deque
from decimal import Decimal
from pathlib import Path
from typing import Any
from unittest.mock import patch

import market_stream as market_stream_module
import tekel_research_outcomes as research_module
from market_stream import MarketStreamCache
from tekel_paper_engine import PaperEngine
from tekel_research_outcomes import ResearchOutcomeTracker
from tekel_v8232_execution_reliability_tests import app, patched


class FakeWebSocket:
    def __init__(self) -> None:
        self.sent: list[dict[str, Any]] = []
        self.close_count = 0

    def send(self, payload: str) -> None:
        self.sent.append(json.loads(payload))

    def close(self) -> None:
        self.close_count += 1


def _stream() -> MarketStreamCache:
    return MarketStreamCache(
        enabled=True,
        base_url="wss://stream.binance.com:9443",
        stale_sec=5,
        reconnect_sec=1,
        live_tape_enabled=True,
        live_depth_enabled=True,
        watchlist_stability_min_sec=0,
        watchlist_overlap_hold_ratio=0,
        tape_symbol_warmup_sec=0,
        depth_symbol_warmup_sec=0,
        stream_control_max_per_sec=4,
        stream_control_ack_timeout_sec=1,
        log=lambda *_a, **_k: None,
    )


def _ack_last(stream: MarketStreamCache, ws: FakeWebSocket, stream_type: str) -> None:
    request_id = ws.sent[-1]["id"]
    payload = json.dumps({"result": None, "id": request_id})
    if stream_type == "tape":
        stream._on_tape_message(payload)
    else:
        stream._on_depth_message(payload)


def test_silent_socket_ack_timeout_is_autonomous() -> None:
    stream = _stream()
    stream.stream_control_ack_timeout_sec = 0.05
    ws = FakeWebSocket()
    stream._tape_ws = ws
    stream._tape_connected = True
    assert stream._send_stream_control(ws, "SUBSCRIBE", ["aaausdc@aggTrade"], stream_type="tape")
    thread = threading.Thread(target=stream._run_stream_control_watchdog, daemon=True)
    thread.start()
    deadline = time.time() + 1.0
    while time.time() < deadline and ws.close_count == 0:
        time.sleep(0.02)
    stream._stop.set()
    thread.join(timeout=1)
    assert ws.close_count == 1
    # V8.23.41: the first timeout triggers LIST_SUBSCRIPTIONS reconciliation;
    # only a second timeout of that authoritative query tears the socket down.
    assert stream._subscription_ack_timeout_count == 2
    assert stream._subscription_reconciliation_requested_count == 1
    assert stream._subscription_reconciliation_failure_count == 1
    assert not stream._pending_subscription_requests


def test_reconnect_rejects_old_tape_until_ack_and_new_event() -> None:
    stream = _stream()
    now = time.time()
    stream._tape_watchlist = {"AAAUSDC"}
    stream._tape_history["AAAUSDC"] = deque([
        {"ts": now, "event_ts_ms": int(now * 1000), "symbol": "AAAUSDC", "price": Decimal("10"),
         "qty": Decimal("1"), "quote_qty": Decimal("10"), "taker_buy": True,
         "buyer_is_maker": False, "aggregate_id": 1}
    ])
    stream._last_tape_message_ts = now
    ws = FakeWebSocket()
    stream._tape_ws = ws
    stream._on_tape_open(ws)
    pending = stream.tape_profile("AAAUSDC", windows_sec=(10,), max_age_sec=5)
    assert pending["available"] is False
    assert pending["reason"] == "aggtrade_subscription_pending"
    _ack_last(stream, ws, "tape")
    no_current_data = stream.tape_profile("AAAUSDC", windows_sec=(10,), max_age_sec=5)
    assert no_current_data["available"] is False
    stream._on_tape_message(json.dumps({
        "stream": "aaausdc@aggTrade",
        "data": {"e": "aggTrade", "s": "AAAUSDC", "p": "10.1", "q": "2", "m": False, "a": 2, "T": int(time.time() * 1000)},
    }))
    assert stream.tape_profile("AAAUSDC", windows_sec=(10,), max_age_sec=5)["available"] is True


def test_reconnect_rejects_old_depth_until_ack_and_new_snapshot() -> None:
    stream = _stream()
    now = time.time()
    stream._depth_watchlist = {"AAAUSDC"}
    stream._depth_history["AAAUSDC"] = deque([
        {"ts": now, "symbol": "AAAUSDC", "best_bid": Decimal("10"), "best_ask": Decimal("10.1"),
         "bid_notional": Decimal("100"), "ask_notional": Decimal("100"), "top_bid_notional": Decimal("100"),
         "top_ask_notional": Decimal("100"), "imbalance": 0.0, "bids": [], "asks": [], "update_id": 1}
    ])
    stream._last_depth_message_ts = now
    ws = FakeWebSocket()
    stream._depth_ws = ws
    stream._on_depth_open(ws)
    pending = stream.depth_profile("AAAUSDC", windows_sec=(10,), max_age_sec=5)
    assert pending["available"] is False
    assert pending["reason"] == "partial_depth_subscription_pending"
    _ack_last(stream, ws, "depth")
    assert stream.depth_profile("AAAUSDC", windows_sec=(10,), max_age_sec=5)["available"] is False
    stream._on_depth_message(json.dumps({
        "stream": "aaausdc@depth5@100ms",
        "data": {"lastUpdateId": 2, "bids": [["10", "2"]], "asks": [["10.1", "2"]]},
    }))
    stream._process_depth_pending_once()
    assert stream.depth_profile("AAAUSDC", windows_sec=(10,), max_age_sec=5)["available"] is True


def test_primary_market_cache_rejects_previous_connection_epoch() -> None:
    stream = _stream()
    stream._upsert("AAAUSDC", last_price=Decimal("10"), bid=Decimal("9.9"), ask=Decimal("10.1"), source="old")
    stream._on_open()
    assert stream.get("AAAUSDC", max_age_sec=5) is None
    assert stream.momentum_profile("AAAUSDC", windows_sec=(3,), max_age_sec=5)["available"] is False
    stream._on_message(json.dumps({"stream": "aaausdc@bookTicker", "data": {"s": "AAAUSDC", "b": "10", "a": "10.1"}}))
    assert stream.get("AAAUSDC", max_age_sec=5) is not None


def test_start_restarts_only_missing_workers() -> None:
    created: list[Any] = []

    class FakeThread:
        def __init__(self, *, target: Any, name: str, daemon: bool) -> None:
            self.target = target
            self.name = name
            self.daemon = daemon
            self.alive = False
            created.append(self)

        def start(self) -> None:
            self.alive = True

        def is_alive(self) -> bool:
            return self.alive

        def join(self, timeout: float | None = None) -> None:
            self.alive = False

    stream = _stream()
    market = FakeThread(target=lambda: None, name="existing-market", daemon=True)
    market.alive = True
    depth = FakeThread(target=lambda: None, name="existing-depth", daemon=True)
    depth.alive = True
    created.clear()
    stream._thread = market  # type: ignore[assignment]
    stream._depth_thread = depth  # type: ignore[assignment]
    stream._started = True
    with patch.object(market_stream_module.threading, "Thread", FakeThread):
        stream.start()
    assert stream._thread is market
    assert stream._depth_thread is depth
    names = {row.name for row in created}
    assert names == {"botafin-live-tape-stream", "botafin-live-depth-processor", "botafin-stream-control-watchdog"}



def test_out_of_order_unsubscribe_ack_resubscribes_currently_desired_stream() -> None:
    stream = _stream()
    ws = FakeWebSocket()
    stream._tape_ws = ws
    stream._tape_connected = True
    stream._tape_watchlist = {"AAAUSDC"}
    stream._tape_subscribed_streams = {"aaausdc@aggTrade"}
    stream._tape_subscription_ready_ts["AAAUSDC"] = time.time()
    assert stream._send_stream_control(ws, "UNSUBSCRIBE", ["aaausdc@aggTrade"], stream_type="tape")
    unsubscribe_id = ws.sent[-1]["id"]
    stream._on_tape_message(json.dumps({"result": None, "id": unsubscribe_id}))
    assert "aaausdc@aggTrade" not in stream._tape_subscribed_streams
    assert ws.sent[-1]["method"] == "SUBSCRIBE"
    corrective_id = ws.sent[-1]["id"]
    stream._on_tape_message(json.dumps({"result": None, "id": corrective_id}))
    assert "aaausdc@aggTrade" in stream._tape_subscribed_streams
    assert "AAAUSDC" in stream._tape_subscription_ready_ts


def test_stale_subscribe_ack_unsubscribes_no_longer_desired_stream() -> None:
    stream = _stream()
    ws = FakeWebSocket()
    stream._tape_ws = ws
    stream._tape_connected = True
    stream._tape_watchlist = set()
    assert stream._send_stream_control(ws, "SUBSCRIBE", ["aaausdc@aggTrade"], stream_type="tape")
    subscribe_id = ws.sent[-1]["id"]
    stream._on_tape_message(json.dumps({"result": None, "id": subscribe_id}))
    assert "aaausdc@aggTrade" not in stream._tape_subscribed_streams
    assert ws.sent[-1]["method"] == "UNSUBSCRIBE"
    corrective_id = ws.sent[-1]["id"]
    stream._on_tape_message(json.dumps({"result": None, "id": corrective_id}))
    assert "aaausdc@aggTrade" not in stream._tape_subscribed_streams


def test_control_rate_keeps_ping_pong_headroom() -> None:
    stream = _stream()
    assert stream.stream_control_max_per_sec == 3



def _healthy_market_status(*, watchdog: bool = True, tape_worker: bool = True) -> dict[str, Any]:
    return {
        "enabled": True, "started": True, "market_worker_alive": True, "last_error": "",
        "last_message_age_sec": 0.1, "cached_symbols": 100,
        "stream_control_watchdog_alive": watchdog,
        "live_tape": {"enabled": True, "started": True, "worker_alive": tape_worker},
        "live_depth": {"enabled": True, "started": True, "worker_alive": True, "processor_alive": True},
    }


def test_market_health_rejects_dead_control_watchdog() -> None:
    with patched(WEBSOCKET_ENABLED=True, WEBSOCKET_STALE_SEC=5, WEBSOCKET_MIN_CACHED_SYMBOLS=1):
        assert app.is_market_stream_healthy(_healthy_market_status(watchdog=False)) is False
        assert app.is_market_stream_healthy(_healthy_market_status(watchdog=True)) is True


def test_periodic_health_restarts_missing_market_worker() -> None:
    class FakeMarket:
        def __init__(self) -> None:
            self.started = 0

        def status(self) -> dict[str, Any]:
            return _healthy_market_status(watchdog=self.started > 0, tape_worker=self.started > 0)

        def start(self) -> None:
            self.started += 1

    fake = FakeMarket()
    events: list[str] = []
    with patched(
        MARKET_STREAM=fake, WEBSOCKET_ENABLED=True, WEBSOCKET_STALE_SEC=5, WEBSOCKET_MIN_CACHED_SYMBOLS=1,
        WEBSOCKET_HEALTH_RECHECK_SEC=1, log_event=lambda _level, event, **_fields: events.append(event),
    ):
        app.LAST_WS_HEALTH_RECHECK_TS = 0.0
        app.LAST_WS_HEALTH_RESULT = False
        assert app.periodic_market_stream_health(force=True) is True
    assert fake.started == 1
    assert "market_stream_worker_recovery_requested" in events


def _candidate() -> dict[str, Any]:
    return {
        "symbol": "AAA", "scan_symbol": "AAAUSDT", "trade_symbol": "AAAUSDC",
        "decision_trace_id": "trace-1", "opportunity_cycle_id": "cycle-1", "execution_window_id": "window-1",
        "movement_type": "reclaim_continuation", "movement_family": "reclaim",
        "alert_state": "BUY_READY", "entry_readiness": "ready",
        "trade_path_profile": {"classification": "CONTROLLED_RETEST", "expected_mfe_p50_pct": 0.02,
                               "expected_mae_p50_pct": -0.005, "expected_time_to_mfe_sec": 1200},
        "net_expectancy_profile": {"probability_tp_before_invalidation": 0.6, "net_expectancy_pct": 0.008},
    }


def _record(tracker: ResearchOutcomeTracker, key: str = "cycle-1:window-1") -> dict[str, Any]:
    return tracker.record_decision(
        decision_key=key, candidate=_candidate(), instant_profile={"state": "confirmed"},
        entry_bid=Decimal("10"), entry_ask=Decimal("10"), entry_last=Decimal("10"),
        target_pct=Decimal("0.012"), invalidation_pct=Decimal("-0.04"), ts=100,
    )


def test_research_state_failure_rolls_back_decision() -> None:
    with tempfile.TemporaryDirectory() as temp:
        tracker = ResearchOutcomeTracker(Path(temp) / "state.json", Path(temp) / "journal.jsonl", fee_rate=Decimal("0.001"), slippage_pct=Decimal("0.0005"), max_hold_sec=3600)
        tracker.last_error = "simulated_disk_failure"
        tracker._save_locked = lambda: False  # type: ignore[method-assign]
        result = _record(tracker)
        assert result["created"] is False
        assert result["reason"] == "research_state_persist_failed"
        assert tracker.snapshot()["active_count"] == 0
        assert tracker.snapshot()["journal_outbox_count"] == 0


def test_research_close_journal_failure_is_durable_and_replayed_once() -> None:
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        state, journal = root / "state.json", root / "journal.jsonl"
        tracker = ResearchOutcomeTracker(state, journal, slippage_pct=Decimal("0"), fee_rate=Decimal("0"), max_hold_sec=3600)
        assert _record(tracker)["created"] is True
        with patch.object(research_module, "_append_jsonl_idempotent", side_effect=OSError("journal unavailable")):
            completed = tracker.mark_prices({"AAAUSDC": {"bid": "10.2", "last": "10.2"}}, ts=200)
        assert len(completed) == 2
        assert all(row["persisted"] is True for row in completed)
        assert all(row["journal_pending"] is True for row in completed)
        persisted = json.loads(state.read_text())
        assert len(persisted["journal_outbox"]) == 2
        restarted = ResearchOutcomeTracker(state, journal, slippage_pct=Decimal("0"), fee_rate=Decimal("0"), max_hold_sec=3600)
        assert restarted.snapshot()["journal_outbox_count"] == 0
        rows = [json.loads(line) for line in journal.read_text().splitlines() if line.strip()]
        close_rows = [row for row in rows if row.get("event_id") == "research_close:cycle-1:window-1"]
        single_close_rows = [row for row in rows if row.get("event_id") == "research_single_slot_close:cycle-1:window-1"]
        assert len(close_rows) == 1
        assert len(single_close_rows) == 1
        ResearchOutcomeTracker(state, journal, slippage_pct=Decimal("0"), fee_rate=Decimal("0"), max_hold_sec=3600)
        rows_again = [json.loads(line) for line in journal.read_text().splitlines() if line.strip()]
        assert len([row for row in rows_again if row.get("event_id") == "research_close:cycle-1:window-1"]) == 1
        assert len([row for row in rows_again if row.get("event_id") == "research_single_slot_close:cycle-1:window-1"]) == 1


def test_corrupt_research_state_blocks_without_overwrite() -> None:
    with tempfile.TemporaryDirectory() as temp:
        state = Path(temp) / "state.json"
        journal = Path(temp) / "journal.jsonl"
        state.write_text("{broken", encoding="utf-8")
        tracker = ResearchOutcomeTracker(state, journal, fee_rate=Decimal("0.001"), slippage_pct=Decimal("0.0005"), max_hold_sec=3600)
        result = _record(tracker)
        assert result["created"] is False
        assert result["reason"] == "research_state_unhealthy"
        assert state.read_text(encoding="utf-8") == "{broken"


class FailingTracker:
    def active_trade_symbols(self) -> list[str]:
        return []

    def mark_prices(self, _prices: Any) -> list[dict[str, Any]]:
        return []

    def record_decision(self, **_kwargs: Any) -> dict[str, Any]:
        return {"created": False, "persisted": False, "reason": "research_state_persist_failed", "error": "disk"}

    def snapshot(self) -> dict[str, Any]:
        return {"active_count": 0, "state_healthy": False}

    def diagnostics(self, *, min_samples: int) -> dict[str, Any]:
        return {"status": "INSUFFICIENT_DATA", "minimum_samples": min_samples}


class PendingTracker(FailingTracker):
    def record_decision(self, **_kwargs: Any) -> dict[str, Any]:
        return {"created": True, "persisted": True, "journal_flushed": False, "journal_pending": True}

    def snapshot(self) -> dict[str, Any]:
        return {"active_count": 1, "state_healthy": True, "journal_outbox_count": 1}


def _app_candidate() -> dict[str, Any]:
    row = _candidate()
    row["last_buy_ready_transition_ts"] = 100.0
    row["instant_execution_profile"] = {"state": "confirmed", "action": "allow", "reasons": []}
    return row


def _reset_research_meta() -> None:
    app.META["research_dataset_complete"] = True
    app.META["research_dataset_health_reason"] = ""
    app.META["research_dataset_hard_failure_count"] = 0
    app.META["research_dataset_last_hard_failure"] = ""


def test_app_surfaces_non_duplicate_tracker_failure() -> None:
    _reset_research_meta()
    events: list[dict[str, Any]] = []
    with patched(
        INSTANT_RESEARCH_MODE_ENABLED=True,
        AUTO_TRADING_ENABLED=False,
        RESEARCH_OUTCOME_TRACKER=FailingTracker(),
        _pick_best_alert_candidate_locked=lambda **_k: _app_candidate(),
        _instant_execution_should_block=lambda _p: False,
        _research_quote_from_ticker_map=lambda *_a, **_k: {"bid": Decimal("10"), "ask": Decimal("10"), "last": Decimal("10")},
        log_event=lambda level, event, **fields: events.append({"level": level, "event": event, **fields}),
    ):
        app._run_instant_research_decision_locked({})
    assert any(row["event"] == "instant_research_decision_tracking_failed" for row in events)
    assert app.META["research_dataset_complete"] is False
    assert app.META["research_dataset_health_reason"] == "research_state_persist_failed"
    assert not any(row["event"] == "instant_research_paper_decision" for row in events)


def test_app_surfaces_durable_journal_pending() -> None:
    _reset_research_meta()
    events: list[dict[str, Any]] = []
    with patched(
        INSTANT_RESEARCH_MODE_ENABLED=True,
        AUTO_TRADING_ENABLED=False,
        RESEARCH_OUTCOME_TRACKER=PendingTracker(),
        _pick_best_alert_candidate_locked=lambda **_k: _app_candidate(),
        _instant_execution_should_block=lambda _p: False,
        _research_quote_from_ticker_map=lambda *_a, **_k: {"bid": Decimal("10"), "ask": Decimal("10"), "last": Decimal("10")},
        log_event=lambda level, event, **fields: events.append({"level": level, "event": event, **fields}),
    ):
        app._run_instant_research_decision_locked({})
    assert any(row["event"] == "instant_research_journal_delivery_pending" for row in events)
    assert any(row["event"] == "instant_research_paper_decision" for row in events)
    assert app.META["research_dataset_complete"] is False



def test_research_hard_failure_is_monotonic_for_session() -> None:
    _reset_research_meta()
    healthy = PendingTracker()
    healthy.snapshot = lambda: {"active_count": 1, "state_healthy": True, "journal_healthy": True, "journal_outbox_count": 0}  # type: ignore[method-assign]
    with patched(RESEARCH_OUTCOME_TRACKER=healthy):
        app._sync_research_dataset_health_locked(hard_failure_reason="missed_executable_decision")
        assert app.META["research_dataset_complete"] is False
        app._sync_research_dataset_health_locked()
    assert app.META["research_dataset_complete"] is False
    assert app.META["research_dataset_health_reason"] == "missed_executable_decision"


def test_paper_buy_save_failure_rolls_back_wallet() -> None:
    with tempfile.TemporaryDirectory() as temp:
        engine = PaperEngine(Path(temp) / "state.json", Path(temp) / "journal.jsonl", starting_usdc=Decimal("100"))

        def fail() -> None:
            engine.state_healthy = False
            engine.recovery_required = True
            engine.last_state_error = "paper_state_save_failed:OSError:disk"
            raise OSError("disk")

        engine._save_locked = fail  # type: ignore[method-assign]
        try:
            engine.buy(symbol="AAAUSDC", base_asset="AAA", market_price=Decimal("10"), spend_usdc=Decimal("50"),
                       target_pct=Decimal("0.012"), stop_pct=Decimal("-0.04"), ts=100)
            raise AssertionError("buy should fail")
        except OSError:
            pass
        assert engine.free_usdc == Decimal("100")
        assert engine.position is None
        assert engine.recovery_required is True
        assert engine.state_healthy is False


def test_paper_sell_save_failure_restores_open_position() -> None:
    with tempfile.TemporaryDirectory() as temp:
        engine = PaperEngine(Path(temp) / "state.json", Path(temp) / "journal.jsonl", starting_usdc=Decimal("100"), slippage_pct=Decimal("0"))
        engine.buy(symbol="AAAUSDC", base_asset="AAA", market_price=Decimal("10"), spend_usdc=Decimal("50"),
                   target_pct=Decimal("0.012"), stop_pct=Decimal("-0.04"), ts=100)
        free_after_buy = engine.free_usdc

        def fail() -> None:
            engine.state_healthy = False
            engine.recovery_required = True
            engine.last_state_error = "paper_state_save_failed:OSError:disk"
            raise OSError("disk")

        engine._save_locked = fail  # type: ignore[method-assign]
        try:
            engine.sell(market_price=Decimal("11"), reason="test", ts=200)
            raise AssertionError("sell should fail")
        except OSError:
            pass
        assert engine.position is not None
        assert engine.free_usdc == free_after_buy
        assert engine.closed_trades == 0
        assert engine.realized_net_pnl_usdc == 0


def test_paper_journal_failure_uses_persistent_idempotent_outbox() -> None:
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        state, journal = root / "paper.json", root / "paper.jsonl"
        engine = PaperEngine(state, journal, starting_usdc=Decimal("100"), slippage_pct=Decimal("0"))
        engine.buy(symbol="AAAUSDC", base_asset="AAA", market_price=Decimal("10"), spend_usdc=Decimal("50"),
                   target_pct=Decimal("0.012"), stop_pct=Decimal("-0.04"), ts=100)
        original_append = engine._append_journal_row_locked
        engine._append_journal_row_locked = lambda _row: (_ for _ in ()).throw(OSError("journal"))  # type: ignore[method-assign]
        result = engine.sell(market_price=Decimal("11"), reason="test", ts=200)
        assert result["persisted"] is True
        assert result["journal_pending"] is True
        assert json.loads(state.read_text())["journal_outbox"]
        engine._append_journal_row_locked = original_append  # type: ignore[method-assign]
        restarted = PaperEngine(state, journal, starting_usdc=Decimal("999"), slippage_pct=Decimal("0"))
        assert restarted.snapshot()["journal_outbox_count"] == 0
        rows = [json.loads(line) for line in journal.read_text().splitlines() if line.strip()]
        close_rows = [row for row in rows if row.get("event") == "paper_trade_closed"]
        assert len(close_rows) == 1
        PaperEngine(state, journal, starting_usdc=Decimal("999"), slippage_pct=Decimal("0"))
        rows_again = [json.loads(line) for line in journal.read_text().splitlines() if line.strip()]
        assert len([row for row in rows_again if row.get("event") == "paper_trade_closed"]) == 1


def main() -> None:
    tests = [value for name, value in sorted(globals().items()) if name.startswith("test_") and callable(value)]
    for test in tests:
        test()
    print({"tekel_v8239_stream_epoch_research_durability_tests": "ok", "tests": len(tests)})


if __name__ == "__main__":
    main()
