#!/usr/bin/env python3
"""V8.23.32 regressions derived from the complete September live-log audit."""
from __future__ import annotations

import json
import time
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

from tekel_adaptive_hold_engine import evaluate_adaptive_hold
from tekel_adaptive_risk_recovery import evaluate_market_regime_entry
from tekel_execution_accounting import fills_complete_for_accounting, summarize_order
from tekel_expectancy_calibration import (
    MODEL_SCHEMA_VERSION,
    build_calibration_artifact,
    rebuild_calibration_artifact_from_ledger,
)
from tekel_staged_profit_runner import (
    ACTION_SPLIT_CORE_RUNNER,
    RunnerEvidence,
    decide_staged_runner,
    split_sell_quantity,
)
from tekel_v8232_execution_reliability_tests import app, patched, reset


D = Decimal


def _exact_row(index: int, *, path: str = "CONTROLLED_RETEST", pnl: float = 0.006) -> dict[str, Any]:
    return {
        "ts": 1_700_000_000 + index,
        "decision_trace_id": f"trace-{index}",
        "path_classification": path,
        "pnl_data_quality": "EXACT_FILLS_ESTIMATED_THIRD_ASSET_FEE",
        "realized_net_pnl_pct": pnl,
        "max_unrealized_pct": 0.014 if pnl > 0 else 0.001,
        "min_unrealized_pct": -0.006 if pnl > 0 else pnl,
        "predicted_probability_tp_before_invalidation": 0.61,
        "net_expectancy_pct": 0.0008,
        "expected_mfe_p50_pct": 0.012,
        "expected_mae_p50_pct": 0.009,
        "hold_sec": 3600,
        "target_pct": 0.012,
    }


def _runner_evidence() -> RunnerEvidence:
    return RunnerEvidence(
        data_fresh=True,
        exact_cost_basis=True,
        order_clean_new=True,
        tape_available=True,
        tape_buyer_continuation=True,
        tape_sell_pressure=False,
        depth_available=True,
        depth_support=True,
        ask_wall_pressure=False,
        not_exhausted=True,
        thesis_healthy=True,
        price_accelerating=True,
        relative_strength=True,
        fast_arrival=True,
        fresh_ignition=True,
        market_regime="constructive_rotation",
        continuation_score=9,
        expected_mfe_pct=D("0.030"),
        expected_mae_pct=D("0.006"),
        pullback_from_peak_pct=D("0.001"),
        micro_volatility_pct=D("0.002"),
    )


def _runner_decision(*, calibrated: bool):
    return decide_staged_runner(
        current_stage=0,
        current_unrealized_pct=D("0.0105"),
        previous_floor_pct=D("0"),
        current_target_pct=D("0.012"),
        standard_target_pct=D("0.012"),
        roundtrip_fee_pct=D("0.002"),
        transition_cost_pct=D("0.00025"),
        minimum_incremental_edge_pct=D("0.00020"),
        floor_execution_gap_pct=D("0.0015"),
        medium_split_enabled=True,
        medium_runner_fraction=D("0.30"),
        evidence=_runner_evidence(),
        runner_probability_calibrated=calibrated,
    )


def _entry_candidate(*, classification: str, shakeout: float, at_peak: bool, retest: bool) -> dict[str, Any]:
    return {
        "symbol": "AAA",
        "trade_symbol": "AAAUSDC",
        "signal_age_sec": 60,
        "trade_path_profile": {
            "classification": classification,
            "directness_score": 92,
            "shakeout_risk_score": shakeout,
            "distribution_risk_score": 2,
            "at_local_peak": at_peak,
        },
        "net_expectancy_profile": {
            "net_expectancy_pct": 0.002,
            "probability_tp_before_invalidation": 0.63,
        },
        "entry_drawdown_profile": {"risk": "low"},
        "instant_execution_profile": {
            "action": "allow",
            "tape_available": True,
            "depth_available": True,
            "tape_buy_ratio_10s": 0.70,
            "tape_buy_ratio_30s": 0.66,
            "tape_trades_30s": 30,
            "tape_quote_10s": 500,
            "tape_quote_30s": 1000,
            "bid_notional_change_10s": 0.05,
            "microbook_support": True,
            "micro_retest_confirmed": retest,
        },
    }


def _market(now_ts: float) -> dict[str, Any]:
    return {
        "ts": now_ts,
        "pairs_seen": 200,
        "positive_30m_ratio": 0.18,
        "positive_1h_ratio": 0.14,
        "negative_30m_ratio": 0.05,
        "weak_30m_ratio": 0.01,
        "weak_1h_ratio": 0.02,
        "strong_30m_ratio": 0.08,
        "actionable_movement_ratio": 0.15,
        "market_heat": "constructive_rotation",
        "top_30m": [{"symbol": "AAA", "trade_symbol": "AAAUSDC"}],
        "top_1h": [],
    }


def _failed_trade(current: float = -0.027) -> dict[str, Any]:
    return {
        "age_sec": 4 * 3600 + 60,
        "unrealized_pct": current,
        "max_unrealized_pct": 0.001,
        "min_unrealized_pct": -0.030,
        "thesis_health": "failed",
        "thesis_progress_state": "THESIS_FAILED",
        "recovery_velocity_1m_pct": -0.001,
        "recovery_velocity_3m_pct": -0.001,
        "recovery_velocity_5m_pct": -0.001,
        "recovery_velocity_sample_count": 3,
    }


def _fresh_sell_pressure() -> dict[str, Any]:
    return {
        "tape_available": True,
        "depth_available": True,
        "tape_trades_30s": 40,
        "tape_buy_ratio_3s": 0.20,
        "tape_buy_ratio_10s": 0.25,
        "tape_sell_pressure": True,
        "depth_sell_pressure": True,
        "depth_fading_now": True,
        "bid_notional_change_3s": -0.50,
    }


def test_incomplete_fill_mixture_is_never_exact() -> None:
    order = {
        "side": "SELL",
        "executedQty": "12.26",
        "cummulativeQuoteQty": "9.29445",
        "fills": [
            {"price": "2.365", "qty": "3.93", "quoteQty": "9.29445", "commission": "0.00001", "commissionAsset": "BNB"},
            {"price": "0", "qty": "8.33", "quoteQty": "0", "commission": "0.00002", "commissionAsset": "BNB"},
        ],
    }
    assert fills_complete_for_accounting(order) is False
    accounting = summarize_order(order, side="SELL", base_asset="CAKE")
    assert accounting.data_quality == "INCOMPLETE_FILLS"
    assert accounting.gross_base_qty == D("12.26")


def test_incomplete_existing_fills_force_mytrades_rehydration() -> None:
    order = {
        "orderId": 77,
        "side": "SELL",
        "executedQty": "2",
        "cummulativeQuoteQty": "10",
        "fills": [{"price": "10", "qty": "1", "quoteQty": "10", "commission": "0.01", "commissionAsset": "USDC"},
                  {"price": "0", "qty": "1", "quoteQty": "0", "commission": "0.01", "commissionAsset": "USDC"}],
    }
    exact_rows = [
        {"id": 1, "price": "10", "qty": "1", "quoteQty": "10", "commission": "0.01", "commissionAsset": "USDC"},
        {"id": 2, "price": "9", "qty": "1", "quoteQty": "9", "commission": "0.009", "commissionAsset": "USDC"},
    ]
    with patched(CREDENTIALS_READY=True, get_my_trades=lambda symbol, order_id: exact_rows):
        hydrated = app._hydrate_order_fills(order, "AAAUSDC")
    assert hydrated["_fill_source"] == "account_my_trades_rehydrated"
    assert fills_complete_for_accounting(hydrated) is True
    assert len(hydrated["fills"]) == 2


def test_corrupted_cake_like_outcome_is_excluded_from_calibration() -> None:
    rows = [_exact_row(index, pnl=0.006 if index % 4 else -0.020) for index in range(24)]
    corrupt = _exact_row(99, pnl=-0.675)
    corrupt.update({"max_unrealized_pct": 0.0077, "min_unrealized_pct": -0.0398})
    artifact = build_calibration_artifact([*rows, corrupt], min_total_samples=20, min_group_samples=5)
    assert artifact["schema_version"] == MODEL_SCHEMA_VERSION == 4
    assert artifact["source_sample_count"] == 25
    assert artifact["sample_count"] == 24
    assert artifact["excluded_sample_count"] == 1
    assert artifact["exclusion_counts"]["implausible_realized_pnl_magnitude"] == 1


def test_calibration_rebuild_is_atomic_and_shadow_only() -> None:
    with TemporaryDirectory() as directory:
        root = Path(directory)
        ledger = root / "ledger.jsonl"
        ledger.write_text("".join(json.dumps(_exact_row(index)) + "\n" for index in range(22)), encoding="utf-8")
        output = root / "artifact.json"
        artifact = rebuild_calibration_artifact_from_ledger(ledger, output, min_total_samples=20, min_group_samples=5)
        persisted = json.loads(output.read_text(encoding="utf-8"))
        assert persisted == artifact
        assert persisted["runtime_activation"] == "shadow_only"
        assert not output.with_name(f"{output.name}.tmp").exists()


def test_uncalibrated_strong_runner_keeps_seventy_percent_core() -> None:
    decision = _runner_decision(calibrated=False)
    assert decision.action == ACTION_SPLIT_CORE_RUNNER
    assert decision.runner_fraction == D("0.30")
    assert "uncalibrated_continuation_keeps_core_at_standard_tp" in decision.reasons
    split = split_sell_quantity(
        total_qty=D("10"), runner_fraction=decision.runner_fraction, step_size=D("0.1"),
        min_qty=D("0.1"), min_notional=D("5"), standard_price=D("10.12"), runner_target_price=D("10.20"),
    )
    assert split["allowed"] is True
    assert split["core_qty"] == D("7.0") and split["runner_qty"] == D("3.0")


def test_shakeout_and_direct_peak_are_non_compensatory_entry_blocks() -> None:
    now = 2_000.0
    shakeout = evaluate_market_regime_entry(
        _entry_candidate(classification="CONTROLLED_RETEST", shakeout=28, at_peak=True, retest=True),
        _market(now), now_ts=now, config={"path_shakeout_hard_watch_score": 20},
    )
    assert shakeout["blocked"] is True
    assert "path_shakeout_risk_exceeds_hard_watch_floor" in shakeout["reasons"]
    peak = evaluate_market_regime_entry(
        _entry_candidate(classification="DIRECT_CONTINUATION", shakeout=3, at_peak=True, retest=False),
        _market(now), now_ts=now, config={"path_shakeout_hard_watch_score": 20},
    )
    assert peak["blocked"] is True
    assert "direct_continuation_at_local_peak_requires_live_micro_retest" in peak["reasons"]
    durable = evaluate_market_regime_entry(
        _entry_candidate(classification="DIRECT_CONTINUATION", shakeout=3, at_peak=False, retest=False),
        _market(now), now_ts=now, config={"path_shakeout_hard_watch_score": 20},
    )
    assert durable["blocked"] is False, durable


def test_missing_live_data_never_becomes_loss_exit_evidence() -> None:
    profile = evaluate_adaptive_hold(_failed_trade(), {}, _market(2_000.0), {}, dict(app._adaptive_hold_config(), emergency_stop_pct=-0.04))
    assert profile["action"] == "hold"
    assert profile["loss_exit_live_evidence_confirmed"] is False
    assert "loss_exit_requires_fresh_tape_or_depth_failure" in profile["reason_codes"]


def test_fresh_multidimensional_failure_becomes_exit_candidate() -> None:
    profile = evaluate_adaptive_hold(
        _failed_trade(), _fresh_sell_pressure(), _market(2_000.0), {}, dict(app._adaptive_hold_config(), emergency_stop_pct=-0.04)
    )
    assert profile["action"] == "exit", profile
    assert profile["loss_exit_evidence_count"] >= 3
    assert profile["loss_exit_live_evidence_confirmed"] is True


def test_depth_failure_cannot_overrule_conflicting_fresh_buying() -> None:
    conflicting = {
        "tape_available": True,
        "depth_available": True,
        "tape_trades_30s": 40,
        "tape_buy_ratio_3s": 1.0,
        "tape_buy_ratio_10s": 0.745,
        "tape_buy_ratio_30s": 0.48,
        "tape_sell_pressure": False,
        "depth_sell_pressure": True,
        "bid_notional_change_3s": -0.50,
    }
    profile = evaluate_adaptive_hold(
        _failed_trade(), conflicting, _market(2_000.0), {}, dict(app._adaptive_hold_config(), emergency_stop_pct=-0.04)
    )
    assert profile["action"] == "hold", profile
    assert profile["loss_exit_conflicting_fresh_buying"] is True
    assert profile["loss_exit_live_evidence_confirmed"] is False
    assert "loss_exit_suppressed_conflicting_fresh_buying" in profile["reason_codes"]


def test_loss_exit_requires_three_consecutive_profiles() -> None:
    candidate = evaluate_adaptive_hold(
        _failed_trade(), _fresh_sell_pressure(), _market(2_000.0), {}, dict(app._adaptive_hold_config(), emergency_stop_pct=-0.04)
    )
    first = app._apply_adaptive_loss_exit_confirmation(candidate, {}, current_unrealized_pct=-0.027, required_cycles=3)
    second = app._apply_adaptive_loss_exit_confirmation(candidate, first, current_unrealized_pct=-0.027, required_cycles=3)
    third = app._apply_adaptive_loss_exit_confirmation(candidate, second, current_unrealized_pct=-0.027, required_cycles=3)
    assert first["action"] == second["action"] == "hold"
    assert [first["loss_exit_confirmation_count"], second["loss_exit_confirmation_count"]] == [1, 2]
    assert third["action"] == "exit"
    assert third["loss_exit_confirmation_confirmed"] is True


def test_emergency_minus_two_percent_bypasses_confirmation() -> None:
    emergency = evaluate_adaptive_hold(
        _failed_trade(current=-0.021), {}, _market(2_000.0), {}, app._adaptive_hold_config()
    )
    confirmed = app._apply_adaptive_loss_exit_confirmation(
        emergency, {}, current_unrealized_pct=-0.021, required_cycles=3
    )
    assert confirmed["action"] == "exit"
    assert "emergency_stop_threshold_reached" in confirmed["exit_reason_codes"]
    assert confirmed["loss_exit_confirmation_confirmed"] is True


def test_timeout_owner_cannot_bypass_missing_adaptive_recommendation() -> None:
    reset()
    trade = app.ActiveTrade(status="SELLING", symbol="AAAUSDC", base_asset="AAA", sell_order_id=303)
    trade.buy_ts = time.time() - 11 * 3600
    trade.buy_transact_time = trade.buy_ts
    app.ACTIVE_TRADE = trade
    called = {"count": 0}
    with patched(
        ADAPTIVE_HOLD_ENABLED=True,
        exit_active_trade_with_market_sell=lambda *args, **kwargs: called.__setitem__("count", called["count"] + 1) or True,
    ):
        assert app.force_market_sell_after_timeout("AAAUSDC", 303) is False
    assert called["count"] == 0


def test_ranking_payload_is_compact_and_execution_audit_filter_is_selective() -> None:
    candidate = _entry_candidate(classification="CONTROLLED_RETEST", shakeout=3, at_peak=False, retest=True)
    candidate["instant_execution_profile"]["oversized_debug_blob"] = "x" * 250_000
    row = app._candidate_ranking_log_row(candidate, rank=1, now_ts=time.time())
    assert len(json.dumps(row, default=str)) < 8_000
    assert "instant_execution_profile" not in row
    record = app.logging.LogRecord("x", app.logging.INFO, __file__, 1, "msg", (), None)
    record.tekel_priority = False
    assert app.PriorityAuditFilter().filter(record) is False
    record.tekel_priority = True
    assert app.PriorityAuditFilter().filter(record) is True


def test_release_invariants_remain_unchanged() -> None:
    assert app.APP_VERSION == "TEKEL_V8_23_43_8_STREAM_TIME_ADMISSION_CONTRACTS"
    assert app.TRADE_BALANCE_PCT == D("0.98")
    assert app.TAKE_PROFIT_PCT == D("0.015")
    assert app.EMERGENCY_POSITION_STOP_PCT == D("-0.02")
    assert app.SCAN_QUOTE_ASSET == "USDT" and app.TRADE_QUOTE_ASSET == "USDC"
    assert app.ADAPTIVE_HOLD_BASE_SEC == 4 * 3600
    assert app.ADAPTIVE_HOLD_NORMAL_HORIZON_SEC == 10 * 3600
    assert app.ADAPTIVE_HOLD_LOSS_EXIT_CONFIRMATION_CYCLES == 3
    assert app.PATH_SHAKEOUT_HARD_WATCH_SCORE == 20.0


def main() -> None:
    tests = [obj for name, obj in sorted(globals().items()) if name.startswith("test_") and callable(obj)]
    for test in tests:
        test()
    print({"tekel_v82332_execution_truth_profit_exit_tests": "ok", "tests": len(tests)})


if __name__ == "__main__":
    main()
