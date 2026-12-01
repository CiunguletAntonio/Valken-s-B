#!/usr/bin/env python3
from __future__ import annotations

import json
import tempfile
import time
from decimal import Decimal
from pathlib import Path
from typing import Any

from detection_intelligence import evaluate_alert_lifecycle
from market_stream import MarketStreamCache
from tekel_research_outcomes import ResearchOutcomeTracker
from tekel_log_learning_audit import audit_records
from tekel_v8232_execution_reliability_tests import app, patched


class FakeWebSocket:
    def __init__(self, fail: bool = False) -> None:
        self.fail = fail
        self.sent: list[dict[str, Any]] = []
        self.close_count = 0

    def send(self, payload: str) -> None:
        if self.fail:
            raise RuntimeError("simulated_control_failure")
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
        live_tape_max_symbols=40,
        live_depth_max_symbols=40,
        watchlist_stability_min_sec=0,
        watchlist_overlap_hold_ratio=0,
        tape_symbol_warmup_sec=8,
        depth_symbol_warmup_sec=2,
        log=lambda *_a, **_k: None,
    )


def test_dynamic_watchlist_update_does_not_close_healthy_sockets() -> None:
    stream = _stream()
    stream.set_tape_watchlist(["AAAUSDC", "BBBUSDC"], reason="trade_candidate_selected")
    tape = FakeWebSocket()
    depth = FakeWebSocket()
    stream._tape_ws = tape
    stream._depth_ws = depth
    stream._tape_connected = True
    stream._depth_connected = True
    stream._tape_subscribed_streams = {"aaausdc@aggTrade", "bbbusdc@aggTrade"}
    stream._depth_subscribed_streams = {"aaausdc@depth5@100ms", "bbbusdc@depth5@100ms"}

    stream.set_tape_watchlist(["BBBUSDC", "CCCUSDC"], reason="trade_candidate_selected")

    assert tape.close_count == 0
    assert depth.close_count == 0
    tape_methods = {row["method"] for row in tape.sent}
    depth_methods = {row["method"] for row in depth.sent}
    assert tape_methods == {"SUBSCRIBE", "UNSUBSCRIBE"}
    assert depth_methods == {"SUBSCRIBE", "UNSUBSCRIBE"}
    assert any("cccusdc@aggTrade" in row["params"] for row in tape.sent if row["method"] == "SUBSCRIBE")
    assert any("aaausdc@aggTrade" in row["params"] for row in tape.sent if row["method"] == "UNSUBSCRIBE")


def test_dynamic_watchlist_control_failure_uses_reconnect_fallback() -> None:
    stream = _stream()
    stream.set_tape_watchlist(["AAAUSDC"], reason="trade_candidate_selected")
    tape = FakeWebSocket(fail=True)
    stream._tape_ws = tape
    stream._tape_connected = True
    stream.set_tape_watchlist(["BBBUSDC"], reason="trade_candidate_selected")
    assert tape.close_count == 1
    assert stream._tape_reconnect.is_set()



def test_stream_control_ack_updates_confirmed_subscription_state() -> None:
    stream = _stream()
    tape = FakeWebSocket()
    stream._tape_ws = tape
    stream._tape_connected = True
    stream._tape_watchlist = {"AAAUSDC"}
    assert stream._send_stream_control(tape, "SUBSCRIBE", ["aaausdc@aggTrade"], stream_type="tape") is True
    request_id = tape.sent[-1]["id"]
    assert "aaausdc@aggTrade" not in stream._tape_subscribed_streams
    stream._on_tape_message(json.dumps({"result": None, "id": request_id}))
    assert "aaausdc@aggTrade" in stream._tape_subscribed_streams
    assert request_id not in stream._pending_subscription_requests


def test_stream_control_rejection_forces_reconnect() -> None:
    stream = _stream()
    tape = FakeWebSocket()
    stream._tape_ws = tape
    stream._tape_connected = True
    assert stream._send_stream_control(tape, "SUBSCRIBE", ["aaausdc@aggTrade"], stream_type="tape") is True
    request_id = tape.sent[-1]["id"]
    stream._on_tape_message(json.dumps({"id": request_id, "code": 2, "msg": "Invalid request"}))
    assert tape.close_count == 1
    assert stream._tape_reconnect.is_set()
    assert stream._subscription_rejection_count == 1


def test_stream_control_ack_timeout_reconciles_before_reconnect() -> None:
    stream = _stream()
    tape = FakeWebSocket()
    stream._tape_ws = tape
    stream._tape_connected = True
    stream._tape_watchlist = {"AAAUSDC"}
    assert stream._send_stream_control(tape, "SUBSCRIBE", ["aaausdc@aggTrade"], stream_type="tape") is True
    request_id = tape.sent[-1]["id"]
    stream._pending_subscription_requests[request_id]["sent_ts"] -= stream.stream_control_ack_timeout_sec + 1
    assert stream._check_stream_control_timeouts(stream_type="tape") is True
    assert tape.close_count == 0
    assert not stream._tape_reconnect.is_set()
    assert stream._subscription_ack_timeout_count == 1
    assert tape.sent[-1]["method"] == "LIST_SUBSCRIPTIONS"
    reconcile_id = tape.sent[-1]["id"]
    stream._on_tape_message(json.dumps({"result": ["aaausdc@aggTrade"], "id": reconcile_id}))
    assert "aaausdc@aggTrade" in stream._tape_subscribed_streams


def test_stream_control_window_never_reserves_more_than_configured() -> None:
    stream = _stream()
    now = time.monotonic()
    stream._stream_control_timestamps["tape"].extend([now] * stream.stream_control_max_per_sec)
    stream._stop.set()
    assert stream._reserve_stream_control_slot("tape") is False
    assert len(stream._stream_control_timestamps["tape"]) == stream.stream_control_max_per_sec


def test_dynamic_depth_uses_combined_stream_envelope_endpoint() -> None:
    stream = _stream()
    assert stream._depth_stream_url() == "wss://stream.binance.com:9443/stream"
    stream._on_depth_message(json.dumps({
        "stream": "aaausdc@depth5@100ms",
        "data": {"lastUpdateId": 7, "bids": [["10", "2"]], "asks": [["10.1", "3"]]},
    }))
    stream._process_depth_pending_once()
    profile = stream.depth_profile("AAAUSDC", windows_sec=(10,), max_age_sec=5)
    # The symbol is derived from the combined-stream envelope even though the
    # partial-depth data payload itself has no `s` field.
    assert profile.get("symbol") == "AAAUSDC"

def test_new_symbol_has_explicit_technical_warmup_reason() -> None:
    stream = _stream()
    stream.set_tape_watchlist(["AAAUSDC"], reason="trade_candidate_selected")
    tape = stream.tape_profile("AAAUSDC", windows_sec=(10, 30), max_age_sec=5)
    depth = stream.depth_profile("AAAUSDC", windows_sec=(10,), max_age_sec=5)
    assert tape["reason"] == "aggtrade_tape_internal_warmup"
    assert tape["technical_transition"] is True
    assert depth["reason"] == "partial_depth_internal_warmup"
    assert depth["technical_transition"] is True


def _profile(readiness: str = "ready") -> dict[str, Any]:
    return {
        "entry_readiness": readiness,
        "phase": "reclaim_continuation",
        "fake_bounce_risk": {"state": "low"},
        "pair_confirmation": {"state": "confirmed"},
        "seller_control": {"state": "constructive"},
        "volume_quality": {"state": "constructive"},
        "reclaim_quality": {"state": "strong"},
    }


def test_buy_ready_hysteresis_preserves_state_but_never_buy_permission() -> None:
    now = 1_000.0
    alert = {
        "first_seen_ts": 900.0,
        "first_price": 100.0,
        "cycles_seen": 5,
        "alert_state": "BUY_READY",
        "last_buy_ready_ts": 990.0,
        "buy_ready_soft_exit_cycles": 0,
    }
    result = evaluate_alert_lifecycle(
        alert,
        100.2,
        "Reclaim Continuation",
        _profile("watch"),
        now,
        0,
        1,
        -0.01,
        True,
        buy_ready_hysteresis_enabled=True,
        buy_ready_soft_exit_grace_sec=30,
        buy_ready_soft_exit_confirm_cycles=2,
    )
    assert result["raw_alert_state"] == "MATURING"
    assert result["alert_state"] == "BUY_READY"
    assert result["buy_allowed"] is False
    assert result["buy_ready_hysteresis_hold"] is True


def test_hysteresis_never_delays_real_deterioration() -> None:
    result = evaluate_alert_lifecycle(
        {"first_seen_ts": 900.0, "first_price": 100.0, "cycles_seen": 5, "alert_state": "BUY_READY", "last_buy_ready_ts": 999.0},
        98.0,
        "Reclaim Continuation",
        _profile("watch"),
        1_000.0,
        0,
        1,
        -0.01,
        True,
        buy_ready_hysteresis_enabled=True,
        buy_ready_soft_exit_grace_sec=30,
        buy_ready_soft_exit_confirm_cycles=2,
    )
    assert result["alert_state"] == "DETERIORATED"
    assert result["buy_ready_hysteresis_hold"] is False


def _candidate(symbol: str, cycle: str, ready_ts: float) -> dict[str, Any]:
    return {
        "symbol": symbol.removesuffix("USDC"),
        "scan_symbol": symbol.removesuffix("USDC") + "USDT",
        "trade_symbol": symbol,
        "movement_type": "reclaim_continuation",
        "movement_family": "reclaim",
        "alert_state": "BUY_READY",
        "entry_readiness": "ready",
        "decision_trace_id": f"trace-{symbol}-{ready_ts}",
        "opportunity_cycle_id": cycle,
        "last_buy_ready_transition_ts": ready_ts,
        "trade_path_profile": {
            "classification": "CONTROLLED_RETEST",
            "expected_mfe_p50_pct": 0.018,
            "expected_mae_p50_pct": -0.006,
            "expected_time_to_mfe_sec": 1800,
        },
        "net_expectancy_profile": {
            "probability_tp_before_invalidation": 0.61,
            "net_expectancy_pct": 0.008,
        },
        "instant_execution_profile": {"state": "confirmed", "action": "allow", "reasons": []},
    }



def test_log_learning_audit_detects_missing_unique_research_decision() -> None:
    records = [
        (100.0, {"event": "candidate_ranking_snapshot", "candidate_count": 1, "chosen_symbol": "AAA", "chosen_trade_symbol": "AAAUSDC"}, "a.log"),
        (100.1, {"event": "instant_research_paper_decision", "decision": "would_buy", "symbol": "AAA", "trade_symbol": "AAAUSDC"}, "a.log"),
        (110.0, {"event": "candidate_ranking_snapshot", "candidate_count": 1, "chosen_symbol": "BBB", "chosen_trade_symbol": "BBBUSDC"}, "a.log"),
    ]
    report = audit_records(records)
    assert report["executable_finalist_count"] == 2
    assert report["matched_finalist_count"] == 1
    assert report["missing_research_decision_count"] == 1
    assert report["missing_research_decisions"][0]["trade_symbol"] == "BBBUSDC"
    assert report["dataset_complete"] is False

def test_research_tracker_deduplicates_identity_and_tracks_concurrently() -> None:
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        tracker = ResearchOutcomeTracker(
            root / "state.json",
            root / "journal.jsonl",
            fee_rate=Decimal("0.001"),
            slippage_pct=Decimal("0.0005"),
            max_hold_sec=3600,
        )
        a = tracker.record_decision(
            decision_key="cycle-a:window-a",
            candidate=_candidate("AAAUSDC", "cycle-a", 100),
            instant_profile={"state": "confirmed"},
            entry_bid=Decimal("9.99"), entry_ask=Decimal("10"), entry_last=Decimal("10"),
            target_pct=Decimal("0.012"), invalidation_pct=Decimal("-0.04"), ts=100,
        )
        duplicate = tracker.record_decision(
            decision_key="cycle-a:window-a",
            candidate=_candidate("AAAUSDC", "cycle-a", 100),
            instant_profile={"state": "confirmed"},
            entry_bid=Decimal("9.99"), entry_ask=Decimal("10"), entry_last=Decimal("10"),
            target_pct=Decimal("0.012"), invalidation_pct=Decimal("-0.04"), ts=101,
        )
        b = tracker.record_decision(
            decision_key="cycle-b:window-b",
            candidate=_candidate("BBBUSDC", "cycle-b", 100),
            instant_profile={"state": "confirmed"},
            entry_bid=Decimal("19.99"), entry_ask=Decimal("20"), entry_last=Decimal("20"),
            target_pct=Decimal("0.012"), invalidation_pct=Decimal("-0.04"), ts=100,
        )
        assert a["created"] is True
        assert duplicate["created"] is False
        assert b["created"] is True
        assert tracker.snapshot()["active_count"] == 2


def test_research_tracker_outcomes_never_enter_live_calibration() -> None:
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        tracker = ResearchOutcomeTracker(
            root / "state.json", root / "journal.jsonl",
            fee_rate=Decimal("0.001"), slippage_pct=Decimal("0"), max_hold_sec=3600,
        )
        tracker.record_decision(
            decision_key="cycle-a:window-a",
            candidate=_candidate("AAAUSDC", "cycle-a", 100),
            instant_profile={"state": "confirmed"},
            entry_bid=Decimal("10"), entry_ask=Decimal("10"), entry_last=Decimal("10"),
            target_pct=Decimal("0.012"), invalidation_pct=Decimal("-0.04"), ts=100,
        )
        completed = tracker.mark_prices({"AAAUSDC": {"bid": "10.2", "last": "10.2"}}, ts=200)
        assert len(completed) == 2
        all_outcome = next(row for row in completed if row.get("research_stream") == "ALL_OPPORTUNITIES")
        single_outcome = next(row for row in completed if row.get("research_stream") == "SINGLE_SLOT_PRICE_PATH_PROXY")
        assert all_outcome["pnl_data_quality"] == "SHADOW_PROXY"
        assert single_outcome["pnl_data_quality"] == "SHADOW_PRICE_PATH_PROXY"
        assert all_outcome["live_calibration_eligible"] is False
        assert single_outcome["live_calibration_eligible"] is False
        diagnostics = tracker.diagnostics(min_samples=20)
        assert diagnostics["status"] == "INSUFFICIENT_DATA"
        assert diagnostics["auto_live_mutation"] is False
        path_diag = diagnostics["paths"]["CONTROLLED_RETEST"]
        assert "median_predicted_net_expectancy_pct" in path_diag
        assert "median_time_to_target_error_sec" in path_diag
        assert path_diag["live_calibration_eligible"] is False


class FakeTracker:
    def __init__(self) -> None:
        self.keys: list[str] = []

    def active_trade_symbols(self) -> list[str]:
        return []

    def mark_prices(self, _prices: Any) -> list[dict[str, Any]]:
        return []

    def record_decision(self, *, decision_key: str, **_kwargs: Any) -> dict[str, Any]:
        if decision_key in self.keys:
            return {"created": False, "reason": "duplicate_decision_identity"}
        self.keys.append(decision_key)
        return {"created": True, "persisted": True, "decision_key": decision_key}

    def snapshot(self) -> dict[str, Any]:
        return {"active_count": len(self.keys)}

    def diagnostics(self, *, min_samples: int) -> dict[str, Any]:
        return {"status": "INSUFFICIENT_DATA", "minimum_samples": min_samples}


def test_unique_executable_research_decisions_are_not_globally_throttled() -> None:
    events: list[dict[str, Any]] = []
    candidates = [_candidate("AAAUSDC", "cycle-a", 100), _candidate("BBBUSDC", "cycle-b", 101)]
    tracker = FakeTracker()

    def pick(*_args: Any, **_kwargs: Any) -> dict[str, Any] | None:
        return candidates.pop(0) if candidates else None

    def log(_level: str, event: str, **fields: Any) -> None:
        events.append({"event": event, **fields})

    with patched(
        RESEARCH_OUTCOME_TRACKER=tracker,
        _pick_best_alert_candidate_locked=pick,
        _instant_execution_should_block=lambda _profile: False,
        _research_quote_from_ticker_map=lambda *_a, **_k: {"bid": Decimal("10"), "ask": Decimal("10"), "last": Decimal("10")},
        log_event=log,
    ):
        app.LAST_INSTANT_RESEARCH_LOG_TS = time.time()
        app._run_instant_research_decision_locked({})
        app._run_instant_research_decision_locked({})
    decisions = [row for row in events if row["event"] == "instant_research_paper_decision"]
    assert len(decisions) == 2
    assert {row["trade_symbol"] for row in decisions} == {"AAAUSDC", "BBBUSDC"}
    assert len({row["decision_key"] for row in decisions}) == 2


def test_execution_window_identity_is_stable_within_same_ready_transition() -> None:
    a = _candidate("AAAUSDC", "cycle-a", 100)
    b = dict(a)
    b["decision_trace_id"] = "volatile-per-scan-trace"
    b["current_signal_ts"] = 999
    assert app._research_execution_window_id(a) == app._research_execution_window_id(b)
    b["last_buy_ready_transition_ts"] = 101
    assert app._research_execution_window_id(a) != app._research_execution_window_id(b)


def main() -> None:
    tests = [value for name, value in sorted(globals().items()) if name.startswith("test_") and callable(value)]
    for test in tests:
        test()
    print({"tekel_v8238_log_integrity_stream_tests": "ok", "tests": len(tests)})


if __name__ == "__main__":
    main()
