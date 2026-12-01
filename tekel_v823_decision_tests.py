#!/usr/bin/env python3
"""Deterministic regression tests for TEKEL V8.23 unified decision architecture.

The tests are pure and never import app.py, contact Binance or place orders.
"""
from __future__ import annotations

from tekel_unified_decision import (
    DATA_HEALTHY,
    DATA_UNSAFE,
    PATH_DIRECT,
    PATH_DISTRIBUTION,
    PATH_RETEST,
    PATH_SHAKEOUT,
    STATE_EXECUTABLE,
    STATE_EXECUTION_HELD,
    THESIS_FAILED,
    THESIS_STALLED,
    assess_capital_competition,
    assess_finalist_competition,
    assess_thesis_progress,
    assess_trade_path,
    build_data_quality_profile,
    build_net_executable_expectancy,
    normalized_candidate_state,
)


def path_config() -> dict:
    return {
        "enabled": True,
        "require_live_evidence": True,
        "direct_allow_score": 58.0,
        "shakeout_watch_score": 48.0,
        "distribution_reject_score": 50.0,
        "minimum_reset_pullback_pct": 0.0015,
        "controlled_retest_min_pullback_pct": 0.0012,
        "controlled_retest_max_pullback_pct": 0.018,
    }


def healthy_market() -> dict:
    return {
        "healthy": True,
        "last_message_age_sec": 0.2,
        "connect_count": 1,
        "live_tape": {"healthy": True, "last_message_age_sec": 0.2, "connect_count": 1},
        "live_depth": {"healthy": True, "last_message_age_sec": 0.2, "connect_count": 1},
    }


def test_direct_path() -> None:
    candidate = {
        "movement_type": "reclaim_continuation",
        "status": "Reclaim Continuation",
        "drift_from_first": 0.004,
        "max_drift_from_first": 0.006,
        "entry_readiness": "ready",
        "alert_state": "BUY_READY",
    }
    instant = {
        "reawakening_now": True,
        "current_price_expansion_now": True,
        "price_position_0_1": 0.65,
        "ret_3s": 0.0004,
        "ret_10s": 0.0008,
        "ret_30s": 0.0015,
        "ret_60s": 0.0020,
        "tape_available": True,
        "tape_buy_ratio_10s": 0.66,
        "tape_buy_ratio_30s": 0.61,
        "tape_buy_ratio_60s": 0.57,
        "tape_quote_acceleration": 1.18,
        "tape_quote_30s": 5000,
        "tape_quote_60s": 9000,
        "depth_available": True,
        "depth_imbalance": 0.20,
        "bid_refill_now": True,
        "microbook_support": True,
    }
    result = assess_trade_path(candidate, instant, path_config())
    assert result["classification"] == PATH_DIRECT, result
    assert result["action"] == "allow", result


def test_controlled_retest_path() -> None:
    candidate = {
        "movement_type": "reclaim_continuation",
        "drift_from_first": 0.005,
        "max_drift_from_first": 0.012,
    }
    instant = {
        "micro_retest_confirmed": True,
        "reawakening_now": True,
        "pullback_from_peak_pct": 0.004,
        "price_position_0_1": 0.72,
        "ret_10s": 0.0001,
        "ret_30s": 0.0002,
        "ret_60s": 0.0004,
        "tape_available": True,
        "tape_buy_ratio_10s": 0.62,
        "tape_buy_ratio_30s": 0.58,
        "tape_buy_ratio_60s": 0.54,
        "tape_quote_acceleration": 1.08,
        "tape_quote_30s": 4000,
        "tape_quote_60s": 7500,
        "depth_available": True,
        "depth_imbalance": 0.12,
        "bid_refill_now": True,
    }
    result = assess_trade_path(candidate, instant, path_config())
    assert result["classification"] == PATH_RETEST, result
    assert result["action"] == "allow", result


def test_shakeout_and_distribution_watch() -> None:
    candidate = {
        "movement_type": "reclaim_continuation",
        "drift_from_first": 0.019,
        "max_drift_from_first": 0.020,
        "signal_progress_profile": {"state": "tired"},
    }
    instant = {
        "price_position_0_1": 0.98,
        "peak_chase_now": True,
        "historical_drift_only": True,
        "ret_10s": -0.0002,
        "ret_30s": -0.0004,
        "ret_60s": -0.0002,
        "tape_available": True,
        "tape_buy_ratio_10s": 0.51,
        "tape_buy_ratio_30s": 0.50,
        "tape_buy_ratio_60s": 0.49,
        "tape_quote_30s": 1000,
        "tape_quote_60s": 2000,
        "depth_available": True,
        "depth_imbalance": -0.05,
    }
    result = assess_trade_path(candidate, instant, path_config())
    assert result["classification"] == PATH_SHAKEOUT, result
    assert result["action"] == "watch", result

    instant["tape_sell_pressure"] = True
    instant["depth_sell_pressure"] = True
    instant["top_ask_ratio"] = 0.85
    distribution = assess_trade_path(candidate, instant, path_config())
    assert distribution["classification"] == PATH_DISTRIBUTION, distribution
    assert distribution["action"] == "watch", distribution


def test_net_expectancy() -> None:
    positive = build_net_executable_expectancy(
        {
            "expected_mfe_p50_pct": 0.009,
            "expected_mfe_p75_pct": 0.015,
            "expected_mae_p50_pct": 0.004,
            "heuristic_probability_tp_before_invalidation": 0.74,
        },
        {"spread_pct": 0.0002},
        {
            "enabled": True,
            "target_pct": 0.012,
            "fee_rate": 0.0005,
            "minimum_net_edge_pct": 0.001,
            "minimum_probability": 0.48,
            "slippage_buffer_pct": 0.00015,
            "uncertainty_buffer_pct": 0.0002,
            "spread_cost_fraction": 0.5,
        },
    )
    assert positive["action"] == "allow", positive
    weak = build_net_executable_expectancy(
        {
            "expected_mfe_p50_pct": 0.003,
            "expected_mfe_p75_pct": 0.005,
            "expected_mae_p50_pct": 0.012,
            "heuristic_probability_tp_before_invalidation": 0.38,
        },
        {"spread_pct": 0.001},
        {
            "enabled": True,
            "target_pct": 0.012,
            "fee_rate": 0.001,
            "minimum_net_edge_pct": 0.001,
            "minimum_probability": 0.48,
            "slippage_buffer_pct": 0.00035,
            "uncertainty_buffer_pct": 0.0004,
            "spread_cost_fraction": 0.5,
        },
    )
    assert weak["action"] == "watch", weak
    assert weak["net_expectancy_pct"] < 0, weak


def test_data_quality_fail_closed() -> None:
    config = {
        "enabled": True,
        "require_market": True,
        "require_tape": True,
        "require_depth": True,
        "require_user_data": True,
        "allow_degraded": True,
        "max_age_sec": 5.0,
    }
    healthy = build_data_quality_profile(
        healthy_market(),
        {"connected": True, "subscribed": True, "last_message_age_sec": 0.2, "connect_count": 1},
        {},
        config,
    )
    assert healthy["state"] == DATA_HEALTHY and healthy["action"] == "allow", healthy
    stale = healthy_market()
    stale["live_depth"] = {"healthy": False, "last_message_age_sec": 30.0, "connect_count": 1}
    unsafe = build_data_quality_profile(
        stale,
        {"connected": True, "subscribed": True, "last_message_age_sec": 0.2, "connect_count": 1},
        {},
        config,
    )
    assert unsafe["state"] == DATA_UNSAFE and unsafe["action"] == "watch", unsafe


def candidate(symbol: str, quality_router: float, directness: float, net_edge: float, *, blocked_reason: str = "") -> dict:
    return {
        "symbol": symbol,
        "trade_symbol": f"{symbol}USDC",
        "entry_readiness": "ready",
        "alert_state": "BUY_READY",
        "blocked_reason": blocked_reason,
        "selection_router_score": quality_router,
        "trade_path_profile": {
            "classification": PATH_DIRECT,
            "directness_score": directness,
            "shakeout_risk_score": 10.0,
            "distribution_risk_score": 5.0,
        },
        "net_expectancy_profile": {"net_expectancy_pct": net_edge},
        "data_quality_profile": {"state": DATA_HEALTHY},
        "lifecycle_gate_profile": {"phase": "EARLY_CONTINUATION"},
    }


def test_finalist_competition_never_selects_blocked() -> None:
    executable = candidate("AAA", 90.0, 50.0, 0.001)
    blocked = candidate("BBB", 120.0, 80.0, 0.004, blocked_reason="instant_execution_watch")
    result = assess_finalist_competition(
        [executable],
        [blocked],
        {
            "enabled": True,
            "near_ready_superiority_margin": 5.0,
            "direct_immunity_score": 72.0,
            "directness_weight": 0.35,
            "net_edge_points_per_pct": 10000.0,
            "shakeout_weight": 0.2,
            "distribution_weight": 0.3,
            "degraded_data_penalty": 8.0,
        },
    )
    assert result["selected_symbol"] == "AAA", result
    assert result["hold_recommended"] is True, result
    assert result["hold_competitor"]["symbol"] == "BBB", result


def test_post_buy_capital_competition_requires_full_shadow_pipeline() -> None:
    trade = {
        "symbol": "AAAUSDC",
        "net_expectancy_profile": {"net_expectancy_pct": 0.0010},
        "trade_path_profile": {"expected_mae_p50_pct": 0.006},
    }
    thesis = {
        "state": THESIS_STALLED,
        "current_unrealized_pct": -0.004,
        "mfe_progress_ratio": 0.20,
        "adverse_path_ratio": 0.90,
    }
    alternative = {
        "observed_ts": 1000.0,
        "shadow_only": True,
        "fully_executable": True,
        "symbol": "BBB",
        "trade_symbol": "BBBUSDC",
        "decision_trace_id": "td_shadow",
        "normalized_entry_state": STATE_EXECUTABLE,
        "data_quality_state": DATA_HEALTHY,
        "trade_path_classification": PATH_DIRECT,
        "net_expectancy_pct": 0.008,
    }
    config = {
        "enabled": True,
        "minimum_net_edge_delta_pct": 0.0015,
        "switch_cost_buffer_pct": 0.0004,
        "alternative_max_age_sec": 90.0,
        "switch_fee_legs": 2.0,
        "fee_rate": 0.001,
    }
    result = assess_capital_competition(trade, thesis, alternative, config, now_ts=1030.0)
    assert result["actionable"] is True, result
    assert result["action"] == "capital_switch_candidate", result

    radar_only = dict(alternative)
    radar_only["fully_executable"] = False
    radar_only["shadow_only"] = False
    rejected = assess_capital_competition(trade, thesis, radar_only, config, now_ts=1030.0)
    assert rejected["actionable"] is False, rejected
    assert "alternative_did_not_pass_full_admission" in rejected["reject_reasons"], rejected


def test_normalized_states() -> None:
    base = {"entry_readiness": "ready", "alert_state": "BUY_READY"}
    executable = normalized_candidate_state(base)
    assert executable["state"] == STATE_EXECUTABLE, executable
    held = normalized_candidate_state(base, blocked_reason="path_wait_shakeout_retest", path_action="watch")
    assert held["state"] == STATE_EXECUTION_HELD, held


def test_thesis_progress_respects_original_path() -> None:
    retest = assess_thesis_progress(
        {
            "trade_path_profile": {
                "classification": PATH_RETEST,
                "expected_time_to_mfe_sec": 1200,
                "expected_mfe_p50_pct": 0.006,
                "expected_mae_p50_pct": 0.008,
            },
            "data_quality_profile": {"state": DATA_HEALTHY},
        },
        {"micro_retest_confirmed": True, "tape_sell_pressure": False, "depth_sell_pressure": False},
        {"age_sec": 600, "unrealized_pct": -0.002, "max_unrealized_pct": 0.001, "min_unrealized_pct": -0.004},
        {},
    )
    assert retest["state"] == THESIS_STALLED, retest
    failed = assess_thesis_progress(
        {
            "trade_path_profile": {
                "classification": PATH_DIRECT,
                "expected_time_to_mfe_sec": 600,
                "expected_mfe_p50_pct": 0.007,
                "expected_mae_p50_pct": 0.005,
            },
            "data_quality_profile": {"state": DATA_HEALTHY},
        },
        {"tape_sell_pressure": True, "depth_sell_pressure": True},
        {"age_sec": 900, "unrealized_pct": -0.009, "max_unrealized_pct": 0.001, "min_unrealized_pct": -0.009},
        {},
    )
    assert failed["state"] in {THESIS_FAILED, "THESIS_DEGRADING"}, failed


def main() -> None:
    tests = [
        test_direct_path,
        test_controlled_retest_path,
        test_shakeout_and_distribution_watch,
        test_net_expectancy,
        test_data_quality_fail_closed,
        test_finalist_competition_never_selects_blocked,
        test_post_buy_capital_competition_requires_full_shadow_pipeline,
        test_normalized_states,
        test_thesis_progress_respects_original_path,
    ]
    for test in tests:
        test()
    print({"tekel_v823_decision_tests": "ok", "tests": len(tests)})


if __name__ == "__main__":
    main()
