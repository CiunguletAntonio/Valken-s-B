#!/usr/bin/env python3
"""V8.23.29 regressions derived from the V8.23.28 live-log incident."""
from __future__ import annotations

from decimal import Decimal
import json
from pathlib import Path
from typing import Any

import app
from tekel_adaptive_hold_engine import evaluate_adaptive_hold
from tekel_adaptive_risk_recovery import classify_market_stress, evaluate_market_regime_entry
from tekel_staged_profit_runner import (
    ACTION_FULL_RUNNER,
    ACTION_KEEP_STANDARD,
    RunnerEvidence,
    decide_staged_runner,
)


D = Decimal


def _bnb_fee_snap(*, source: str = "historical_1m_close_BNBUSDC", quality: str = "EXACT_FILLS_ESTIMATED_THIRD_ASSET_FEE") -> dict[str, Any]:
    fee = D("0.0712")
    accounting = {
        "side": "BUY",
        "base_asset": "AAA",
        "quote_asset": "USDC",
        "gross_base_qty": "10",
        "quote_qty": "100",
        "avg_price": "10",
        "base_commission_qty": "0",
        "quote_commission_qty": "0",
        "third_asset_commission_usdc": str(fee),
        "total_commission_usdc": str(fee),
        "net_base_qty": "10",
        "fill_count": 1,
        "data_quality": quality,
        "commissions": [{
            "asset": "BNB",
            "amount": "0.0001",
            "usdc_value": str(fee),
            "valuation_source": source,
            "embedded_in_cashflow": False,
        }],
    }
    return {
        "base_asset": "AAA",
        "buy_price": 10.0,
        "buy_price_estimated": False,
        "buy_qty": 10.0,
        "gross_buy_qty": 10.0,
        "net_buy_qty": 10.0,
        "buy_quote_qty": 100.0,
        "buy_fee_usdc": float(fee),
        "buy_fee_quality": quality,
        "accounting_data_quality": quality,
        "buy_commission_json": json.dumps(accounting, separators=(",", ":")),
    }


def _runner_evidence(**overrides: Any) -> RunnerEvidence:
    values: dict[str, Any] = {
        "data_fresh": True,
        "exact_cost_basis": True,
        "order_clean_new": True,
        "tape_available": True,
        "tape_buyer_continuation": True,
        "tape_sell_pressure": False,
        "depth_available": True,
        "depth_support": True,
        "ask_wall_pressure": False,
        "not_exhausted": True,
        "thesis_healthy": True,
        "price_accelerating": True,
        "relative_strength": True,
        "fast_arrival": True,
        "fresh_ignition": False,
        "market_regime": "cold_or_distribution",
        "continuation_score": 20,
        "expected_mfe_pct": D("0.03"),
        "expected_mae_pct": D("0.008"),
        "pullback_from_peak_pct": D("0.001"),
        "micro_volatility_pct": D("0.002"),
    }
    values.update(overrides)
    return RunnerEvidence(**values)


def _runner_decision(evidence: RunnerEvidence):
    return decide_staged_runner(
        current_stage=0,
        current_unrealized_pct=D("0.0095"),
        previous_floor_pct=D("0"),
        current_target_pct=D("0.012"),
        standard_target_pct=D("0.012"),
        roundtrip_fee_pct=D("0.002"),
        transition_cost_pct=D("0.00025"),
        minimum_incremental_edge_pct=D("0.00020"),
        floor_execution_gap_pct=D("0.0015"),
        medium_split_enabled=True,
        medium_runner_fraction=D("0.30"),
        evidence=evidence,
    )


def _market(now: float, *, heat: str = "cold_or_distribution", p30: float = 0.03, p1h: float = 0.05,
            actionable: float = 0.03, neg30: float = 0.08, weak30: float = 0.01,
            weak1h: float = 0.02, strong30: float = 0.01) -> dict[str, Any]:
    return {
        "ts": now,
        "pairs_seen": 250,
        "positive_30m_ratio": p30,
        "positive_1h_ratio": p1h,
        "actionable_movement_ratio": actionable,
        "negative_30m_ratio": neg30,
        "weak_30m_ratio": weak30,
        "weak_1h_ratio": weak1h,
        "strong_30m_ratio": strong30,
        "dispersion_30m_pct": 0.003,
        "dispersion_1h_pct": 0.004,
        "market_heat": heat,
        "top_30m": [{"symbol": "AAA", "trade_symbol": "AAAUSDC"}],
        "top_1h": [],
    }


def _candidate(*, classification: str = "CONTROLLED_RETEST", edge: float = 0.0009,
               probability: float = 0.60, at_peak: bool = False, signal_age: float = 180.0) -> dict[str, Any]:
    return {
        "symbol": "AAA",
        "trade_symbol": "AAAUSDC",
        "signal_age_sec": signal_age,
        "trade_path_profile": {
            "action": "allow",
            "classification": classification,
            "directness_score": 88.0,
            "shakeout_risk_score": 4.0,
            "distribution_risk_score": 3.0,
            "at_local_peak": at_peak,
        },
        "net_expectancy_profile": {
            "action": "allow",
            "net_expectancy_pct": edge,
            "probability_tp_before_invalidation": probability,
        },
        "lifecycle_gate_profile": {"at_local_peak": at_peak},
        "instant_execution_profile": {
            "action": "allow",
            "tape_available": True,
            "depth_available": True,
            "tape_buy_ratio_10s": 0.72,
            "tape_quote_10s": 500.0,
            "tape_sell_pressure": False,
            "depth_sell_pressure": False,
            "depth_fading_now": False,
            "micro_retest_confirmed": True,
            "microbook_support": True,
            "bid_refill_now": True,
        },
    }


def test_exact_fills_with_historical_bnb_fee_are_oco_eligible_and_buffered() -> None:
    snap = _bnb_fee_snap()
    profile = app._staged_runner_cost_basis_profile(snap)
    assert profile["eligible"] is True, profile
    assert profile["third_asset_fee_valuation_bounded"] is True, profile
    measured = D(str(profile["measured_buy_fee_pct"]))
    roundtrip = app._staged_runner_roundtrip_fee_pct(snap)
    expected = measured * app.STAGED_OCO_THIRD_ASSET_FEE_BUFFER_MULTIPLIER + app.EST_FEE_RATE
    assert abs(roundtrip - expected) <= D("0.000000000001")


def test_unvalued_or_generic_third_asset_fee_remains_fail_closed() -> None:
    untrusted = _bnb_fee_snap(source="near_fill_ticker_BNBUSDC")
    assert app._staged_runner_cost_basis_profile(untrusted)["eligible"] is False
    unvalued = _bnb_fee_snap(quality="EXACT_FILLS_UNVALUED_THIRD_ASSET_FEE")
    assert app._staged_runner_cost_basis_profile(unvalued)["eligible"] is False
    missing = _bnb_fee_snap()
    missing["buy_commission_json"] = ""
    assert app._staged_runner_cost_basis_profile(missing)["eligible"] is False


def test_bounded_fee_accounting_must_match_the_persisted_fill_snapshot() -> None:
    mismatched = _bnb_fee_snap()
    mismatched["buy_quote_qty"] = 99.0
    profile = app._staged_runner_cost_basis_profile(mismatched)
    assert profile["eligible"] is False, profile
    assert profile["reason"] == "bounded_third_asset_fee_fill_snapshot_mismatch", profile


def test_cold_market_allows_only_fresh_accelerating_relative_strength_runner() -> None:
    strong = _runner_decision(_runner_evidence())
    assert strong.action == ACTION_FULL_RUNNER, strong
    weak = _runner_decision(_runner_evidence(relative_strength=False))
    assert weak.action == ACTION_KEEP_STANDARD, weak
    assert "runner_cold_market_relative_strength_not_confirmed" in weak.blockers


def test_recalibrated_market_classifier_separates_cold_mixed_constructive_and_selloff() -> None:
    now = 100_000.0
    assert classify_market_stress(_market(now), now_ts=now)["state"] == "COLD_SELECTIVE"
    mixed = _market(now, heat="mixed", p30=0.09, p1h=0.09, actionable=0.07)
    assert classify_market_stress(mixed, now_ts=now)["state"] == "MIXED_ROTATION"
    constructive = _market(now, heat="constructive_rotation", p30=0.16, p1h=0.14, actionable=0.13, neg30=0.05)
    assert classify_market_stress(constructive, now_ts=now)["state"] == "CONSTRUCTIVE"
    selloff = _market(now, weak30=0.09, weak1h=0.13, neg30=0.35)
    assert classify_market_stress(selloff, now_ts=now)["state"] == "BROAD_SELL_OFF"


def test_market_regime_entry_gate_selects_relative_retest_and_blocks_cold_peak() -> None:
    now = 200_000.0
    market = _market(now)
    allowed = evaluate_market_regime_entry(_candidate(), market, now_ts=now)
    assert allowed["blocked"] is False, allowed
    peak = evaluate_market_regime_entry(_candidate(classification="DIRECT_CONTINUATION", at_peak=True), market, now_ts=now)
    assert peak["blocked"] is True, peak
    assert "cold_selective_blocks_direct_entry_at_local_peak" in peak["reasons"]
    no_leader_market = dict(market, top_30m=[], top_1h=[])
    no_leader = evaluate_market_regime_entry(_candidate(), no_leader_market, now_ts=now)
    assert no_leader["blocked"] is True
    assert "cold_selective_requires_relative_leadership" in no_leader["reasons"]


def test_hot_rotation_does_not_let_short_micro_burst_override_insufficient_edge() -> None:
    now = 300_000.0
    hot = _market(now, heat="hot_rotation", p30=0.18, p1h=0.15, actionable=0.14, strong30=0.12)
    result = evaluate_market_regime_entry(_candidate(edge=0.000504), hot, now_ts=now)
    assert result["blocked"] is True, result
    assert "market_regime_net_edge_below_required_floor" in result["reasons"]


def test_live_expectancy_revalidation_no_longer_bypasses_direct_peak_guard() -> None:
    candidate = _candidate(classification=app.PATH_DIRECT, edge=0.0008, at_peak=True)
    candidate["net_expectancy_profile"].update({
        "action": "watch",
        "heuristic_not_calibrated_probability": True,
        "calibration_applied": False,
        "calibration_sample_count": 0,
    })
    instant = candidate["instant_execution_profile"]
    instant.update({
        "reawakening_now": True,
        "price_position_0_1": 0.99,
        "micro_retest_confirmed": False,
        "bid_refill_now": False,
        "tape_profile": {"taker_buy_ratio_3s": 0.72, "taker_buy_ratio_10s": 0.72},
        "depth_profile": {"bid_notional_change_3s": -0.66},
    })
    result = app._canonical_candidate_admission_block(candidate)
    assert result["blocked"] is True, result
    assert result["blocked_reason"] == "direct_continuation_peak_severe_bid_depletion", result
    assert result["effective_expectancy_action"] == "allow_live_confirmed", result


def test_jto_like_partial_mfe_failure_cannot_override_four_hour_floor() -> None:
    trade = {
        "age_sec": 7263.0,
        "unrealized_pct": -0.00992,
        "max_unrealized_pct": 0.00643,
        "min_unrealized_pct": -0.01884,
        "thesis_health": "degraded",
        "thesis_progress_state": "DEGRADING",
        "recovery_velocity_1m_pct": -0.00115,
        "recovery_velocity_3m_pct": 0.00247,
        "recovery_velocity_5m_pct": 0.00215,
        "recovery_velocity_sample_count": 3,
    }
    live = {"depth_imbalance": -0.47, "bid_notional_change_3s": 0.47, "bid_notional_change_10s": 0.0}
    market = {"market_heat": "mixed", "positive_30m_ratio": 0.09, "positive_1h_ratio": 0.09, "pairs_seen": 255}
    result = evaluate_adaptive_hold(trade, live, market, {}, app._adaptive_hold_config())
    assert result["action"] == "hold", result
    assert "partial_mfe_failed_continuation_after_strategic_window" not in result["exit_reason_codes"]


def test_partial_mfe_failure_does_not_exit_while_book_and_recovery_improve() -> None:
    trade = {
        "age_sec": 7263.0,
        "unrealized_pct": -0.0090,
        "max_unrealized_pct": 0.00643,
        "min_unrealized_pct": -0.01884,
        "thesis_health": "degraded",
        "thesis_progress_state": "DEGRADING",
        "recovery_velocity_1m_pct": 0.0010,
        "recovery_velocity_3m_pct": 0.0020,
        "recovery_velocity_5m_pct": 0.0025,
        "recovery_velocity_sample_count": 3,
    }
    live = {"bid_refill_now": True, "tape_buy_ratio_3s": 0.66, "tape_buy_ratio_10s": 0.68}
    market = {"market_heat": "mixed", "positive_30m_ratio": 0.09, "positive_1h_ratio": 0.09, "pairs_seen": 255}
    result = evaluate_adaptive_hold(trade, live, market, {}, app._adaptive_hold_config())
    assert result["action"] == "hold", result
    assert "partial_mfe_failed_continuation_after_strategic_window" not in result["exit_reason_codes"]


def test_confirmed_zero_followthrough_cannot_exit_before_four_hour_base_window() -> None:
    trade = {
        "age_sec": 6000.0,
        "unrealized_pct": -0.018,
        "max_unrealized_pct": 0.001,
        "min_unrealized_pct": -0.025,
        "thesis_health": "failed",
        "thesis_progress_state": "FAILED",
        "recovery_velocity_sample_count": 3,
    }
    market = {"market_heat": "cold_or_distribution", "positive_30m_ratio": 0.03, "positive_1h_ratio": 0.05, "pairs_seen": 255}
    result = evaluate_adaptive_hold(trade, {}, market, {}, app._adaptive_hold_config())
    assert result["action"] == "hold", result
    assert "confirmed_no_followthrough_after_discovery_window" not in result["exit_reason_codes"]
    assert result["market_attribution"] in {"market_cold", "market_shock"}


def test_strategy_and_integration_contracts_remain_binding() -> None:
    assert app.APP_VERSION == "TEKEL_V8_23_43_8_STREAM_TIME_ADMISSION_CONTRACTS"
    assert app.TRADE_BALANCE_PCT == D("0.98")
    assert app.SCAN_QUOTE_ASSET == "USDT"
    assert app.TRADE_QUOTE_ASSET == "USDC"
    assert app.TAKE_PROFIT_PCT == D("0.015")
    source = Path("app.py").read_text(encoding="utf-8")
    assert "candidate_market_regime_admission_watch" in source
    assert "final_buy_market_regime_blocked" in source
    assert "staged_runner_cost_basis_ineligible" in source


def test_market_regime_buy_decision_is_persisted_for_trade_audit_and_replay() -> None:
    profile = {
        "schema_version": 1,
        "blocked": False,
        "market_state": "CONSTRUCTIVE",
        "market_heat": "constructive_rotation",
        "reasons": [],
    }
    state = app.ActiveTrade(
        symbol="AAAUSDC",
        base_asset="AAA",
        market_regime_admission_profile_json=json.dumps(profile, separators=(",", ":")),
        staged_runner_cost_basis_eligible=True,
        staged_runner_cost_basis_reason="exact_fills_with_bounded_fill_minute_third_asset_fee_valuation",
        staged_runner_cost_basis_last_ts=12345.0,
        staged_runner_cost_basis_profile_json=json.dumps({"eligible": True, "reason": "bounded"}),
    )
    state_payload = app.asdict(state)
    restored = app._active_trade_from_dict(state_payload)
    audit = app.active_trade_audit_payload(app.asdict(restored))
    assert audit["market_regime_admission_profile"] == profile, audit
    assert audit["staged_profit_runner"]["cost_basis_eligible"] is True, audit
    assert audit["staged_profit_runner"]["cost_basis_profile"]["reason"] == "bounded", audit

    replay = app._counterfactual_decision_input({
        "symbol": "AAA",
        "trade_symbol": "AAAUSDC",
        "market_regime_admission_profile": profile,
    })
    assert replay["recorded_market_regime_admission_profile"] == profile, replay


def main() -> None:
    tests = [(name, value) for name, value in sorted(globals().items()) if name.startswith("test_") and callable(value)]
    for name, test in tests:
        try:
            test()
        except Exception as exc:
            raise AssertionError(f"{name} failed: {exc}") from exc
    print({"tekel_v82329_oco_fee_regime_payoff_tests": "ok", "tests": len(tests)})


if __name__ == "__main__":
    main()
