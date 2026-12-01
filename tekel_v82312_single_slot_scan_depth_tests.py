#!/usr/bin/env python3
from __future__ import annotations

import gzip
import json
import tempfile
import threading
import time
from decimal import Decimal
from pathlib import Path
from typing import Any

from market_stream import MarketStreamCache
from tekel_log_learning_audit import audit_records, discover_logs, iter_records
from tekel_research_outcomes import ResearchOutcomeTracker
from tekel_scan_reliability import BoundedScanExecutor, NetworkCircuitBreaker
from tekel_expectancy_calibration import apply_calibration
from tekel_unified_decision import build_net_executable_expectancy
from tekel_v8232_execution_reliability_tests import app, patched


def test_scan_executor_rejects_stale_results_and_prevents_duplicate_inflight() -> None:
    release = threading.Event()
    calls: list[str] = []

    def worker(item: str) -> str:
        calls.append(item)
        if item == "AAA":
            release.wait(1.0)
        return f"done:{item}"

    executor: BoundedScanExecutor[str, str] = BoundedScanExecutor(max_workers=2)
    first = executor.run_cycle(["AAA", "BBB"], key_fn=lambda x: x, worker=worker, cycle_id=1, deadline_sec=0.05)
    assert ("BBB", "done:BBB") in first.completed
    assert "AAA" in first.timed_out
    second = executor.run_cycle(["AAA"], key_fn=lambda x: x, worker=worker, cycle_id=2, deadline_sec=0.05)
    assert second.submitted == 0
    assert second.skipped_inflight == ["AAA"]
    release.set()
    deadline = time.time() + 1.0
    while time.time() < deadline and executor.reap_late()["inflight"]:
        time.sleep(0.01)
    third = executor.run_cycle(["AAA"], key_fn=lambda x: x, worker=lambda x: "fresh", cycle_id=3, deadline_sec=0.2)
    assert third.completed == [("AAA", "fresh")]
    assert "done:AAA" not in [result for _item, result in third.completed]
    executor.shutdown(wait_for_workers=True)



def test_scan_executor_has_hard_global_inflight_capacity() -> None:
    release = threading.Event()

    def worker(item: str) -> str:
        release.wait(1.0)
        return item

    executor: BoundedScanExecutor[str, str] = BoundedScanExecutor(max_workers=1, max_inflight=2)
    batch = executor.run_cycle(["AAA", "BBB", "CCC", "DDD"], key_fn=lambda x: x, worker=worker, cycle_id=1, deadline_sec=0.05)
    assert batch.submitted == 2
    assert batch.skipped_capacity == ["CCC", "DDD"]
    assert executor.snapshot()["inflight"] <= 2
    release.set()
    deadline = time.time() + 1.0
    while time.time() < deadline and executor.reap_late()["inflight"]:
        time.sleep(0.01)
    executor.shutdown(wait_for_workers=True)

def test_network_circuit_opens_only_after_repeated_degradation_and_recovers() -> None:
    now = [100.0]
    breaker = NetworkCircuitBreaker(
        degraded_cycles_to_open=2, healthy_cycles_to_reset=2, minimum_failures=2,
        failure_ratio=0.25, timeout_count=2, base_cooldown_sec=10, max_cooldown_sec=20,
        clock=lambda: now[0],
    )
    first = breaker.record_cycle(submitted=10, completed=7, failed=3, timed_out=0, now=now[0])
    assert first["state"] == "CLOSED"
    second = breaker.record_cycle(submitted=10, completed=7, failed=1, timed_out=2, now=now[0])
    assert second["state"] == "OPEN"
    assert breaker.allow_cycle(now[0]) is False
    now[0] += 11
    assert breaker.allow_cycle(now[0]) is True
    breaker.record_cycle(submitted=10, completed=10, failed=0, timed_out=0, now=now[0])
    recovered = breaker.record_cycle(submitted=10, completed=10, failed=0, timed_out=0, now=now[0])
    assert recovered["state"] == "CLOSED"
    assert recovered["open_count"] == 0


def _stream() -> MarketStreamCache:
    return MarketStreamCache(
        enabled=True,
        base_url="wss://stream.binance.com:9443",
        stale_sec=5,
        reconnect_sec=1,
        live_tape_enabled=False,
        live_depth_enabled=True,
        live_depth_levels=5,
        live_depth_update_ms=100,
        depth_processor_idle_sec=0.01,
        depth_processor_lag_warn_sec=1,
        watchlist_stability_min_sec=0,
        watchlist_overlap_hold_ratio=0,
        depth_symbol_warmup_sec=0,
        log=lambda *_a, **_k: None,
    )


def test_depth_receiver_coalesces_and_heavy_parse_runs_only_in_processor() -> None:
    stream = _stream()
    stream._depth_connection_open_ts = 1.0
    parse_calls = 0
    original = stream._parse_depth_side

    def counted(value: Any):
        nonlocal parse_calls
        parse_calls += 1
        return original(value)

    stream._parse_depth_side = counted  # type: ignore[method-assign]
    stream._on_depth_message(json.dumps({"stream": "aaausdc@depth5@100ms", "data": {"lastUpdateId": 1, "bids": [["10", "1"]], "asks": [["10.1", "1"]]}}))
    stream._on_depth_message(json.dumps({"stream": "aaausdc@depth5@100ms", "data": {"lastUpdateId": 2, "bids": [["10", "2"]], "asks": [["10.1", "2"]]}}))
    assert parse_calls == 0
    assert stream.status()["live_depth"]["pending_symbol_count"] == 1
    assert stream.status()["live_depth"]["coalesced_drop_count"] == 1
    result = stream._process_depth_pending_once()
    assert result["processed"] == 1
    assert parse_calls == 2
    history = stream._depth_history["AAAUSDC"]
    assert history[-1]["update_id"] == 2


def test_depth_processor_rejects_previous_socket_generation() -> None:
    stream = _stream()
    stream._depth_connection_open_ts = 10.0
    stream._on_depth_message(json.dumps({"stream": "aaausdc@depth5@100ms", "data": {"lastUpdateId": 1, "bids": [["10", "1"]], "asks": [["10.1", "1"]]}}))
    stream._depth_connection_open_ts = 11.0
    result = stream._process_depth_pending_once()
    assert result["stale_generation"] == 1
    assert "AAAUSDC" not in stream._depth_history


def test_expectancy_shrinks_uncalibrated_probability_and_caps_target() -> None:
    result = build_net_executable_expectancy(
        {
            "expected_mfe_p50_pct": 0.02,
            "expected_mfe_p75_pct": 0.03,
            "expected_mae_p50_pct": 0.002,
            "heuristic_probability_tp_before_invalidation": 0.90,
            "calibration_applied": False,
        },
        {"spread_pct": 0.0004},
        {
            "enabled": True, "target_pct": 0.012, "fee_rate": 0.001,
            "slippage_buffer_pct": 0.00035, "uncertainty_buffer_pct": 0.0004,
            "spread_cost_fraction": 0.5, "minimum_net_edge_pct": 0.0006,
            "minimum_probability": 0.48, "heuristic_prior_probability": 0.55,
            "heuristic_probability_weight": 0.5, "heuristic_probability_cap": 0.68,
            "minimum_adverse_target_fraction": 0.75, "minimum_calibrated_samples": 20,
        },
    )
    assert result["raw_probability_tp_before_invalidation"] == 0.9
    assert result["probability_tp_before_invalidation"] == 0.615
    assert result["realizable_upside_pct"] == 0.012
    assert result["expected_adverse_pct"] >= 0.009
    assert result["heuristic_not_calibrated_probability"] is True


def test_validated_probability_requires_minimum_samples() -> None:
    config = {
        "enabled": True, "target_pct": 0.012, "fee_rate": 0,
        "slippage_buffer_pct": 0, "uncertainty_buffer_pct": 0, "spread_cost_fraction": 0,
        "minimum_net_edge_pct": 0, "minimum_probability": 0,
        "heuristic_prior_probability": 0.55, "heuristic_probability_weight": 0.5,
        "heuristic_probability_cap": 0.68, "minimum_adverse_target_fraction": 0.75,
        "minimum_calibrated_samples": 20,
    }
    low = build_net_executable_expectancy({"expected_mfe_p50_pct": .012, "expected_mfe_p75_pct": .012, "expected_mae_p50_pct": .009, "heuristic_probability_tp_before_invalidation": .8, "calibration_applied": True, "calibration_sample_count": 5}, {}, config)
    enough = build_net_executable_expectancy({"expected_mfe_p50_pct": .012, "expected_mfe_p75_pct": .012, "expected_mae_p50_pct": .009, "heuristic_probability_tp_before_invalidation": .8, "calibration_applied": True, "calibration_sample_count": 20}, {}, config)
    assert low["probability_policy"] == "heuristic_probability_shrunk_and_capped"
    assert enough["probability_policy"] == "validated_calibration_probability"
    assert enough["probability_tp_before_invalidation"] == 0.8



def test_calibration_does_not_mix_known_paths_via_global_fallback() -> None:
    artifact = {
        "status": "VALIDATED",
        "generated_ts": 123,
        "groups": {
            "DIRECT_CONTINUATION": {"sample_count": 8, "empirical_probability_tp_before_invalidation": 0.9},
            "CONTROLLED_RETEST": {"sample_count": 22, "empirical_probability_tp_before_invalidation": 0.7},
        },
        "global": {
            "sample_count": 30,
            "empirical_probability_tp_before_invalidation": 0.8,
            "median_actual_mfe_pct": 0.02,
            "median_actual_mae_pct": 0.002,
        },
    }
    direct = apply_calibration({"classification": "DIRECT_CONTINUATION", "heuristic_probability_tp_before_invalidation": 0.55}, artifact, min_group_samples=20)
    retest = apply_calibration({"classification": "CONTROLLED_RETEST", "heuristic_probability_tp_before_invalidation": 0.55}, artifact, min_group_samples=20)
    assert direct["calibration_applied"] is False
    assert direct["calibration_status"] == "VALIDATED_INSUFFICIENT_PATH_SAMPLES"
    assert direct["heuristic_probability_tp_before_invalidation"] == 0.55
    assert retest["calibration_applied"] is True
    assert retest["calibration_source"] == "PATH"
    assert retest["heuristic_probability_tp_before_invalidation"] == 0.7

def _candidate(symbol: str, key: str) -> dict[str, Any]:
    return {
        "symbol": symbol.replace("USDC", ""), "scan_symbol": symbol.replace("USDC", "USDT"), "trade_symbol": symbol,
        "decision_trace_id": f"trace-{key}", "opportunity_cycle_id": f"cycle-{key}", "execution_window_id": f"window-{key}",
        "movement_type": "reclaim_continuation", "movement_family": "reclaim", "alert_state": "BUY_READY", "entry_readiness": "ready",
        "trade_path_profile": {"classification": "CONTROLLED_RETEST", "expected_mfe_p50_pct": 0.01, "expected_mae_p50_pct": 0.005, "expected_time_to_mfe_sec": 1000},
        "net_expectancy_profile": {"probability_tp_before_invalidation": 0.6, "raw_probability_tp_before_invalidation": 0.8, "net_expectancy_pct": 0.002},
    }


def _record(tracker: ResearchOutcomeTracker, symbol: str, key: str, ts: float) -> dict[str, Any]:
    return tracker.record_decision(
        decision_key=key, candidate=_candidate(symbol, key), instant_profile={"state": "confirmed"},
        entry_bid=Decimal("10"), entry_ask=Decimal("10"), entry_last=Decimal("10"),
        target_pct=Decimal("0.012"), invalidation_pct=Decimal("-0.04"), ts=ts,
    )


def test_research_dual_tracker_enforces_single_capital_slot() -> None:
    with tempfile.TemporaryDirectory() as temp:
        tracker = ResearchOutcomeTracker(Path(temp)/"state.json", Path(temp)/"journal.jsonl", fee_rate=Decimal("0"), slippage_pct=Decimal("0"), max_hold_sec=3600)
        first = _record(tracker, "AAAUSDC", "a", 100)
        second = _record(tracker, "BBBUSDC", "b", 101)
        assert first["single_slot_status"] == "ACTIVE"
        assert second["single_slot_status"] == "SKIPPED_CAPITAL_OCCUPIED"
        assert tracker.snapshot()["active_count"] == 2
        assert tracker.snapshot()["single_slot_active"]["decision_key"] == "a"
        closed = tracker.mark_prices({"AAAUSDC": {"bid": "10.2", "last": "10.2"}, "BBBUSDC": {"bid": "10", "last": "10"}}, ts=200)
        assert any(row.get("research_stream") == "SINGLE_SLOT_PRICE_PATH_PROXY" for row in closed)
        third = _record(tracker, "CCCUSDC", "c", 201)
        assert third["single_slot_status"] == "ACTIVE"
        assert tracker.snapshot()["single_slot_active"]["decision_key"] == "c"


def test_single_slot_price_path_proxy_uses_live_like_failure_thresholds() -> None:
    with tempfile.TemporaryDirectory() as temp:
        tracker = ResearchOutcomeTracker(
            Path(temp)/"state.json", Path(temp)/"journal.jsonl", fee_rate=Decimal("0"), slippage_pct=Decimal("0"), max_hold_sec=36000,
            single_slot_exit_policy={
                "fast_no_followthrough_enabled": True,
                "fast_no_followthrough_min_age_sec": 300,
                "fast_no_followthrough_max_mfe_pct": 0.0025,
                "fast_no_followthrough_min_current_loss_pct": -0.0035,
                "fast_no_followthrough_min_drawdown_pct": -0.0045,
            },
        )
        _record(tracker, "AAAUSDC", "a", 100)
        first = tracker.mark_prices({"AAAUSDC": {"bid": "9.95", "last": "9.95"}}, ts=500)
        assert not any(row.get("research_stream") == "SINGLE_SLOT_PRICE_PATH_PROXY" for row in first)
        completed = tracker.mark_prices({"AAAUSDC": {"bid": "9.94", "last": "9.94"}}, ts=531)
        single = next(row for row in completed if row.get("research_stream") == "SINGLE_SLOT_PRICE_PATH_PROXY")
        assert single["close_reason"] == "research_single_slot_fast_no_followthrough_proxy_confirmed"
        assert single["live_calibration_eligible"] is False


def test_schema_v2_migrates_without_inventing_slot_ownership() -> None:
    with tempfile.TemporaryDirectory() as temp:
        state = Path(temp)/"state.json"
        state.write_text(json.dumps({"schema_version": 2, "active": {"a": {"decision_key": "a", "trade_symbol": "AAAUSDC"}}, "completed_count": 1, "recent_completed": [], "seen_decisions": {"a": 100}, "journal_outbox": {}}))
        tracker = ResearchOutcomeTracker(state, Path(temp)/"journal.jsonl", fee_rate=Decimal("0"), slippage_pct=Decimal("0"), max_hold_sec=3600)
        snap = tracker.snapshot()
        assert snap["active_count"] == 1
        assert snap["single_slot_active"] is None
        assert snap["schema_version"] == 3


def test_raw_radar_capital_slot_is_observation_only() -> None:
    best = {
        "symbol": "LINK", "trade_symbol": "LINKUSDC", "scan_symbol": "LINKUSDT",
        "movement_type": "reclaim_continuation", "selection_router_score": 50,
        "lifecycle_phase": "LATE_RECLAIM", "lifecycle_verdict": "ALLOW", "lifecycle_reclaim_subtype": "late_absorption",
        "lifecycle_gate_profile": {"phase": "LATE_RECLAIM", "verdict": "ALLOW", "reclaim_subtype": "late_absorption", "expected_mfe_pct": 0.002},
        "instant_execution_profile": {"points": 4}, "current_bid": 10, "current_ask": 10.01,
    }
    radar = {"PUMPUSDC": {"trade_symbol": "PUMPUSDC", "first_seen_ts": 900, "last_seen_ts": 999, "max_drift": 0.02, "last_drift": 0.018, "min_drift": 0, "hit_thresholds": ["1.2%"], "movement_type": "volume_rotation_watch", "last_reason": "no_reversal_or_ignition_candidate"}}
    with patched(
        OPPORTUNITY_RADAR=radar, CAPITAL_SLOT_DOMINANCE_GATE_ENABLED=True,
        CAPITAL_SLOT_DOMINANCE_ALLOW_IF_LIFECYCLE_PREMIUM=False,
        CAPITAL_SLOT_DOMINANCE_MIN_RADAR_SCORE=0,
        CAPITAL_SLOT_DOMINANCE_RADAR_MAX_AGE_SEC=1000,
        CAPITAL_SLOT_DOMINANCE_MIN_RADAR_DRIFT_PCT=Decimal("0"),
        CAPITAL_SLOT_DOMINANCE_MIN_RADAR_VELOCITY_PCT_PER_MIN=Decimal("0"),
        CAPITAL_SLOT_DOMINANCE_BLOCK_MEDIOCRE_RECLAIM=True,
        CAPITAL_SLOT_DOMINANCE_PREMIUM_PHASES={"FRESH_IGNITION"},
        CAPITAL_SLOT_DOMINANCE_SOFT_PHASES={"LATE_RECLAIM"},
        CAPITAL_SLOT_DOMINANCE_MIN_ROUTER_SCORE_FOR_IMMUNITY=999,
    ):
        profile = app._capital_slot_dominance_guard_locked(best, [best], [], now=1000)
    assert profile["blocked"] is False
    assert profile["would_have_blocked_legacy"] is True
    assert profile["observation_only"] is True


def test_log_audit_reads_gzip_and_counts_runtime_lifecycle_event() -> None:
    with tempfile.TemporaryDirectory() as temp:
        path = Path(temp)/"botafin.log.1.gz"
        with gzip.open(path, "wt", encoding="utf-8") as handle:
            handle.write('2026-08-02 10:00:00,000 | INFO | {"event":"alert_lifecycle_transition","old_state":"MATURING","new_state":"BUY_READY"}\n')
        paths = discover_logs([temp])
        report = audit_records(iter_records(paths))
        assert report["lifecycle_chatter"] == {"MATURING->BUY_READY": 1}


def test_gzip_rotator_preserves_content_and_removes_source() -> None:
    with tempfile.TemporaryDirectory() as temp:
        source = Path(temp)/"botafin.log"
        destination = Path(temp)/"botafin.log.1.gz"
        source.write_text("audit-line\n", encoding="utf-8")
        app._gzip_log_rotator(str(source), str(destination))
        assert not source.exists()
        with gzip.open(destination, "rt", encoding="utf-8") as handle:
            assert handle.read() == "audit-line\n"


def main() -> None:
    tests = [value for name, value in sorted(globals().items()) if name.startswith("test_") and callable(value)]
    for test in tests:
        test()
    print({"tekel_v82312_single_slot_scan_depth_tests": "ok", "tests": len(tests)})


if __name__ == "__main__":
    main()
