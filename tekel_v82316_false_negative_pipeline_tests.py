#!/usr/bin/env python3
from __future__ import annotations

import inspect
import tempfile
from decimal import Decimal
from pathlib import Path

from tekel_v8232_execution_reliability_tests import app
from tekel_research_outcomes import ResearchOutcomeTracker
from tekel_log_learning_audit import audit_records


def _strong_instant(**overrides):
    row = {
        "action": "allow",
        "tape_available": True,
        "depth_available": True,
        "tape_buy_ratio_10s": 0.72,
        "tape_quote_10s": 120.0,
        "tape_quote_30s": 260.0,
        "tape_sell_pressure": False,
        "depth_sell_pressure": False,
        "depth_fading_now": False,
        "reawakening_now": True,
        "price_reawakening_now": True,
        "tape_reawakening_now": True,
        "book_reawakening_now": True,
        "microbook_support": True,
        "bid_refill_now": True,
        "micro_retest_confirmed": False,
        "bid_notional": 250.0,
        "depth_profile": {"bid_notional": 250.0},
    }
    row.update(overrides)
    return row


def test_heuristic_expectancy_watch_requires_positive_edge_and_strong_live_confirmation() -> None:
    old_free = app.META.get("usdc_free_preflight")
    app.META["usdc_free_preflight"] = 14.24
    try:
        candidate = {
            "trade_path_profile": {"action": "allow", "classification": app.PATH_RETEST, "reasons": []},
            "net_expectancy_profile": {
                "action": "watch",
                "net_expectancy_pct": 0.0008,
                "probability_tp_before_invalidation": 0.559,
                "heuristic_not_calibrated_probability": True,
                "calibration_applied": False,
                "calibration_sample_count": 0,
                "reasons": ["heuristic_probability_not_yet_calibrated"],
            },
            "instant_execution_profile": _strong_instant(),
        }
        result = app._canonical_candidate_admission_block(candidate)
        assert result["blocked"] is False, result
        assert result["effective_expectancy_action"] == "allow_live_confirmed", result

        candidate["instant_execution_profile"] = _strong_instant(depth_fading_now=True)
        result = app._canonical_candidate_admission_block(candidate)
        assert result["blocked"] is True, result
        assert "heuristic_expectancy_waiting_for_strong_live_confirmation" in result["reasons"], result

        candidate["instant_execution_profile"] = _strong_instant()
        candidate["net_expectancy_profile"].update({
            "calibration_applied": True,
            "calibration_sample_count": app.NET_EXPECTANCY_MIN_CALIBRATED_SAMPLES + 10,
            "heuristic_not_calibrated_probability": False,
        })
        result = app._canonical_candidate_admission_block(candidate)
        assert result["blocked"] is True, result
        assert result["blocked_reason"] == "canonical_net_expectancy_watch", result
    finally:
        if old_free is None:
            app.META.pop("usdc_free_preflight", None)
        else:
            app.META["usdc_free_preflight"] = old_free


def test_entry_drawdown_transient_risk_defers_but_hard_peak_risk_does_not() -> None:
    transient = {
        "risk": "severe",
        "reasons": [
            "entry_timing:fresh_ignition_without_reawakening_or_micro_retest",
            "entry_timing:fresh_ignition_peak_chase_without_second_push",
            "far_from_low_without_volume_support",
        ],
    }
    assert app._entry_drawdown_can_defer_to_live_revalidation(transient) is True
    candidate = {"entry_drawdown_live_revalidation_required": True}
    blocked = app._entry_drawdown_live_revalidation_block(candidate, _strong_instant(reawakening_now=False))
    assert blocked["blocked"] is True, blocked
    allowed = app._entry_drawdown_live_revalidation_block(candidate, _strong_instant())
    assert allowed["blocked"] is False, allowed

    hard = {
        "risk": "severe",
        "reasons": [
            "entry_timing:near_standard_tp_but_entry_is_at_alert_peak",
            "entry_timing:peak_entry_after_fast_30m_move_without_reawakening",
        ],
    }
    assert app._entry_drawdown_can_defer_to_live_revalidation(hard) is False


def test_volume_historical_weakness_requires_live_confirmation_instead_of_hard_veto() -> None:
    old_free = app.META.get("usdc_free_preflight")
    app.META["usdc_free_preflight"] = 14.24
    try:
        # Deliberately below legacy absolute dead thresholds, yet far above a ~14 USDC order.
        scan15 = {"quote_vol": [1000.0, 1000.0, 1000.0, 1000.0], "open": [1.0], "close": [1.01], "high": [1.01], "low": [0.99]}
        trade15 = {"quote_vol": [200.0, 200.0, 200.0, 200.0], "open": [1.0], "close": [1.01], "high": [1.01], "low": [0.99]}
        scan5 = {"quote_vol": [250.0] * 12, "open": [1.0], "close": [1.01], "high": [1.01], "low": [0.99]}
        trade5 = {"quote_vol": [50.0] * 12, "open": [1.0], "close": [1.01], "high": [1.01], "low": [0.99]}
        detection = {
            "metrics": {"upper_wick": 0.0},
            "seller_control": {"state": "constructive"},
            "pair_confirmation": {"state": "confirmed"},
            "volume_quality": {"state": "constructive"},
        }
        movement = {"movement_type": "fresh_momentum_ignition"}
        profile = app.build_volume_vitality_profile(scan15, trade15, scan5, trade5, detection, movement, "Fresh Momentum Ignition", 1_000_000.0)
        assert profile["hard_block"] is False, profile
        assert profile["live_confirmation_required"] is True, profile
        assert profile["admission_mode"] == "require_live_confirmation", profile
        assert profile["immediate_ok"] is True, profile

        candidate = {"volume_vitality_profile": profile}
        live = app._volume_live_confirmation_block(candidate, _strong_instant())
        assert live["blocked"] is False, live
        weak = app._volume_live_confirmation_block(candidate, _strong_instant(tape_quote_10s=10.0, tape_quote_30s=20.0))
        assert weak["blocked"] is True, weak
    finally:
        if old_free is None:
            app.META.pop("usdc_free_preflight", None)
        else:
            app.META["usdc_free_preflight"] = old_free



def test_mmt_like_uncalibrated_negative_expectancy_cannot_be_overridden_by_micro_tape() -> None:
    old_free = app.META.get("usdc_free_preflight")
    app.META["usdc_free_preflight"] = 14.24
    try:
        # Mirrors the strongest MMT false-negative family from the V8.23.15 logs:
        # path structurally valid, heuristic expectancy negative, no calibrated samples.
        candidate = {
            "trade_path_profile": {"action": "allow", "classification": app.PATH_RETEST, "reasons": ["controlled_retest"]},
            "net_expectancy_profile": {
                "action": "watch",
                "net_expectancy_pct": -0.002465,
                "probability_tp_before_invalidation": 0.577,
                "heuristic_not_calibrated_probability": True,
                "calibration_applied": False,
                "calibration_sample_count": 0,
                "reasons": ["expected_edge_does_not_cover_total_execution_cost"],
            },
            "instant_execution_profile": _strong_instant(),
        }
        blocked_even_with_strong_tape = app._canonical_candidate_admission_block(candidate)
        assert blocked_even_with_strong_tape["blocked"] is True, blocked_even_with_strong_tape
        assert "live_confirmation_cannot_override_insufficient_net_edge" in blocked_even_with_strong_tape["reasons"]

        candidate["instant_execution_profile"] = _strong_instant(tape_buy_ratio_10s=0.55)
        blocked = app._canonical_candidate_admission_block(candidate)
        assert blocked["blocked"] is True, blocked
        assert blocked["blocked_reason"] == "canonical_net_expectancy_watch", blocked
    finally:
        if old_free is None:
            app.META.pop("usdc_free_preflight", None)
        else:
            app.META["usdc_free_preflight"] = old_free


def test_historical_volume_is_hard_blocked_only_when_order_is_material_to_both_windows() -> None:
    old_free = app.META.get("usdc_free_preflight")
    app.META["usdc_free_preflight"] = 14.24
    try:
        def bars(qv):
            return {"quote_vol": list(qv), "open": [1.0] * len(qv), "close": [1.0] * len(qv), "high": [1.01] * len(qv), "low": [0.99] * len(qv)}
        # 15m=20 and 1h=50 are both materially too small for ~13.95 USDC order.
        trade15 = bars([10.0, 10.0, 10.0, 20.0])
        trade5 = bars([5.0] * 12)
        scan15 = bars([1000.0] * 4)
        scan5 = bars([250.0] * 12)
        detection = {
            "metrics": {"upper_wick": 0.0},
            "seller_control": {"state": "weak"},
            "pair_confirmation": {"state": "confirmed"},
            "volume_quality": {"state": "weak"},
        }
        profile = app.build_volume_vitality_profile(scan15, trade15, scan5, trade5, detection, {"movement_type": "fresh_momentum_ignition"}, "Fresh Momentum Ignition", 1000000.0)
        assert profile["materially_unexecutable"] is True, profile
        assert profile["hard_block"] is True, profile
        assert profile["immediate_ok"] is False, profile
        assert profile["admission_mode"] == "block", profile
    finally:
        if old_free is None:
            app.META.pop("usdc_free_preflight", None)
        else:
            app.META["usdc_free_preflight"] = old_free

def test_blocked_counterfactual_tracker_is_deduplicated_and_preserves_gate_context() -> None:
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        tracker = ResearchOutcomeTracker(
            root / "state.json",
            root / "journal.jsonl",
            fee_rate=Decimal("0.001"),
            slippage_pct=Decimal("0"),
            max_hold_sec=3600,
            max_active=20,
            single_slot_enabled=False,
            mark_persist_interval_sec=60,
        )
        candidate = {
            "decision_trace_id": "td_x",
            "opportunity_cycle_id": "cycle_x",
            "symbol": "MMT",
            "scan_symbol": "MMTUSDT",
            "trade_symbol": "MMTUSDC",
            "movement_type": "reclaim_continuation",
            "blocked_reason": "canonical_net_expectancy_watch",
            "blocked_stage": "canonical_admission",
            "blocked_gate_profile": {"stage": "canonical_admission", "blocked_reason": "canonical_net_expectancy_watch", "profile": {"blocked": True}},
            "counterfactual_entry_price_quality": "PARTIAL_DEPTH_EXECUTABLE",
            "advanced_block_reasons": ["heuristic_expectancy_waiting_for_strong_live_confirmation"],
            "trade_path_profile": {"classification": "CONTROLLED_RETEST", "expected_mfe_p50_pct": 0.002, "expected_mae_p50_pct": 0.006},
            "net_expectancy_profile": {"net_expectancy_pct": -0.0044, "probability_tp_before_invalidation": 0.56},
        }
        first = tracker.record_decision(
            decision_key="blocked:cycle_x:canonical_net_expectancy_watch",
            candidate=candidate,
            instant_profile={},
            entry_bid=Decimal("1.00"), entry_ask=Decimal("1.00"), entry_last=Decimal("1.00"),
            target_pct=Decimal("0.012"), invalidation_pct=Decimal("-0.04"), ts=1000.0,
        )
        assert first["created"] is True, first
        dup = tracker.record_decision(
            decision_key="blocked:cycle_x:canonical_net_expectancy_watch",
            candidate=candidate,
            instant_profile={},
            entry_bid=Decimal("1"), entry_ask=Decimal("1"), entry_last=Decimal("1"),
            target_pct=Decimal("0.012"), invalidation_pct=Decimal("-0.04"), ts=1001.0,
        )
        assert dup["reason"] == "duplicate_decision_identity", dup
        completed = tracker.mark_prices({"MMTUSDC": {"bid": "1.02", "last": "1.02"}}, ts=1010.0)
        assert completed, tracker.snapshot()
        row = completed[0]
        assert row["blocked_reason"] == "canonical_net_expectancy_watch", row
        assert row["counterfactual_entry_price_quality"] == "PARTIAL_DEPTH_EXECUTABLE", row
        assert row["blocked_gate_profile"]["stage"] == "canonical_admission", row
        assert row["max_unrealized_pct"] >= 0.019, row



def test_log_audit_reports_blocked_counterfactual_learning_stream() -> None:
    records = [
        (1.0, {"event": "blocked_counterfactual_opened", "blocked_reason": "canonical_net_expectancy_watch"}, "botafin.log"),
        (2.0, {"event": "blocked_counterfactual_opened", "blocked_reason": "entry_drawdown_live_revalidation_watch"}, "botafin.log"),
        (3.0, {"event": "blocked_counterfactual_outcome_finalized", "blocked_reason": "canonical_net_expectancy_watch"}, "botafin.log"),
    ]
    report = audit_records(records)
    blocked = report["blocked_counterfactual"]
    assert blocked["opened_count"] == 2, blocked
    assert blocked["finalized_count"] == 1, blocked
    assert blocked["opened_by_reason"]["canonical_net_expectancy_watch"] == 1, blocked


def test_final_buy_reuses_canonical_admission_not_raw_expectancy_action() -> None:
    source = inspect.getsource(app._place_buy_and_sell_for_candidate)
    assert "final_canonical_admission = _canonical_candidate_admission_block(candidate)" in source
    assert "final_buy_volume_live_confirmation_blocked" in source
    assert "final_buy_entry_drawdown_live_revalidation_blocked" in source


def main() -> None:
    tests = [value for name, value in sorted(globals().items()) if name.startswith("test_") and callable(value)]
    for test in tests:
        test()
    print(f"TEKEL V8.23.16 false-negative pipeline tests passed: {len(tests)}")


if __name__ == "__main__":
    main()
