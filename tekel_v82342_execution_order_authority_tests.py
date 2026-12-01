from __future__ import annotations

import inspect
from pathlib import Path

from tekel_v8232_execution_reliability_tests import app, noop, patched, reset
from tekel_adaptive_hold_engine import _market_profile
from tekel_adaptive_risk_recovery import classify_market_stress
from tekel_expectancy_calibration import VALIDATION_FAILED, build_calibration_artifact
from tekel_market_context import RollingMarketContextWindow
from tekel_unified_decision import (
    PATH_RETEST,
    assess_trade_path,
    normalized_candidate_state,
)


VERSION = "TEKEL_V8_23_43_8_STREAM_TIME_ADMISSION_CONTRACTS"


def _path_config() -> dict:
    return {
        "enabled": True,
        "require_live_evidence": True,
        "direct_allow_score": 58.0,
        "shakeout_watch_score": 48.0,
        "distribution_reject_score": 50.0,
        "controlled_retest_min_pullback_pct": 0.0012,
        "controlled_retest_max_pullback_pct": 0.018,
    }


def _instant(*, micro_retest: bool, slow_retest: bool) -> dict:
    return {
        "tape_available": True,
        "depth_available": True,
        "tape_buy_ratio_10s": 0.69,
        "tape_buy_ratio_30s": 0.65,
        "tape_buy_ratio_60s": 0.62,
        "tape_quote_acceleration": 1.15,
        "tape_quote_30s": 1000.0,
        "tape_quote_60s": 1800.0,
        "depth_imbalance": 0.14,
        "bid_notional_change_10s": 0.08,
        "ask_notional_change_10s": 0.01,
        "microbook_support": True,
        "bid_refill_now": True,
        "ret_3s": 0.0002,
        "ret_10s": 0.0003,
        "ret_30s": 0.0010,
        "ret_60s": 0.0012,
        "price_position_0_1": 0.82,
        "pullback_from_peak_pct": 0.004,
        "spread_pct": 0.0002,
        "micro_retest_confirmed": micro_retest,
        "controlled_retest_from_slow_engine": slow_retest,
        "reawakening_now": True,
        "current_price_expansion_now": True,
        "tape_sell_pressure": False,
        "depth_sell_pressure": False,
        "depth_fading_now": False,
        "historical_drift_only": False,
        "peak_chase_now": False,
    }


def _candidate() -> dict:
    return {
        "movement_type": "reclaim_continuation",
        "status": "Reclaim Continuation",
        "volume_state": "healthy",
        "drift_from_first": 0.008,
        "max_drift_from_first": 0.012,
        "upper_wick": 0.002,
        "age_sec": 120.0,
        "signal_progress_profile": {"state": "healthy"},
    }


def test_release_identity_is_v82342() -> None:
    assert app.APP_VERSION == VERSION
    assert VERSION in Path("templates/index.html").read_text(encoding="utf-8")


def test_non_authoritative_market_context_cannot_be_reclassified_constructive() -> None:
    context = {
        "ts": 1000.0,
        "pairs_seen": 100,
        "positive_30m_ratio": 0.50,
        "positive_1h_ratio": 0.45,
        "negative_30m_ratio": 0.01,
        "weak_30m_ratio": 0.0,
        "weak_1h_ratio": 0.0,
        "strong_30m_ratio": 0.20,
        "actionable_movement_ratio": 0.30,
        "market_heat": "hot_rotation",
        "rolling_coverage_sufficient": False,
        "live_authority_basis": "insufficient_rolling_coverage",
        "market_stress_state": "UNKNOWN_STALE",
    }
    result = classify_market_stress(context, now_ts=1001.0)
    assert result["state"] == "UNKNOWN_STALE", result
    assert result["authority_valid"] is False
    assert "market_context_live_authority_invalid" in result["reasons"]


def test_adaptive_hold_treats_non_authoritative_market_as_neutral() -> None:
    result = _market_profile({
        "market_heat": "cold_or_distribution",
        "positive_30m_ratio": 0.0,
        "positive_1h_ratio": 0.0,
        "weak_1h_count": 100,
        "pairs_seen": 100,
        "rolling_coverage_sufficient": False,
        "live_authority_basis": "insufficient_rolling_coverage",
        "market_stress_state": "UNKNOWN_STALE",
    })
    assert result["authority_valid"] is False
    assert result["cold"] is False
    assert result["shock"] is False
    assert result["constructive"] is False


def test_historical_retest_context_does_not_grant_controlled_retest_path() -> None:
    result = assess_trade_path(_candidate(), _instant(micro_retest=False, slow_retest=True), _path_config())
    assert result["classification"] != PATH_RETEST, result
    assert result["historical_retest_context"] is True
    assert result["live_controlled_retest"] is False
    assert result["retest_evidence_source"] == "historical_context_only"
    assert "historical_retest_context_without_live_confirmation" in result["reasons"]


def test_live_micro_retest_can_grant_controlled_retest_path() -> None:
    result = assess_trade_path(_candidate(), _instant(micro_retest=True, slow_retest=False), _path_config())
    assert result["classification"] == PATH_RETEST, result
    assert result["live_controlled_retest"] is True
    assert result["retest_evidence_source"] == "live_microstructure"


def test_selected_state_preserves_execution_eligibility() -> None:
    candidate = {"entry_readiness": "ready", "alert_state": "BUY_READY"}
    result = normalized_candidate_state(candidate, selected=True)
    assert result["state"] == "SELECTED"
    assert result["selected"] is True
    assert result["execution_eligible"] is True


def test_tradeability_retest_dominant_has_no_heuristic_edge_escape() -> None:
    candidate = {
        "movement_type": "reclaim_continuation",
        "lifecycle_phase": "EARLY_CONTINUATION",
        "trade_path_profile": {"classification": "DIRECT_CONTINUATION", "directness_score": 99.0},
        "net_expectancy_profile": {"net_expectancy_pct": 0.02},
        "instant_execution_profile": {"micro_retest_confirmed": False},
    }
    profile = {"state": "RETEST_DOMINANT", "action": "require_retest_or_second_cycle_for_reclaim"}
    gate = app._tradeability_candidate_admission_block(candidate, profile)
    assert gate["blocked"] is True, gate
    assert "live_retest_or_fresh_second_cycle" in gate["reasons"][0]

    candidate["lifecycle_phase"] = "SECOND_CYCLE"
    gate = app._tradeability_candidate_admission_block(candidate, profile)
    assert gate["blocked"] is False, gate


def test_playbook_probation_requires_independent_live_structure_and_edge() -> None:
    profile = {"status": "REQUIRE_STRONGER_CONFIRMATION", "admission_mode": "PROBATION", "blocked": False}
    weak = {
        "lifecycle_phase": "EARLY_CONTINUATION",
        "trade_path_profile": {"classification": "DIRECT_CONTINUATION", "directness_score": 90.0, "at_local_peak": True},
        "net_expectancy_profile": {"net_expectancy_pct": 0.01},
        "instant_execution_profile": {"micro_retest_confirmed": False, "reawakening_now": True, "bid_refill_now": True, "at_local_peak": True},
    }
    gate = app._playbook_probation_admission_block(weak, profile)
    assert gate["blocked"] is True, gate
    assert any("peak_entry" in reason or "independent_live_structure" in reason for reason in gate["reasons"])

    strong = dict(weak)
    strong["trade_path_profile"] = {"classification": "CONTROLLED_RETEST", "directness_score": 90.0, "at_local_peak": False}
    strong["instant_execution_profile"] = {"micro_retest_confirmed": True, "reawakening_now": True, "bid_refill_now": True, "at_local_peak": False}
    gate = app._playbook_probation_admission_block(strong, profile)
    assert gate["blocked"] is False, gate


def test_calibration_probability_success_cannot_hide_economic_failure() -> None:
    rows = []
    for i in range(40):
        target_hit = i % 2 == 0
        rows.append({
            "ts": float(i + 1),
            "decision_trace_id": f"t{i}",
            "path_classification": "DIRECT_CONTINUATION",
            "pnl_data_quality": "EXACT_FILLS",
            "realized_net_pnl_pct": -0.05,
            "pnl_pct": -0.05,
            "net_expectancy_pct": 0.002,
            "predicted_probability_tp_before_invalidation": 0.50,
            "expected_mfe_p50_pct": 0.01,
            "expected_mae_p50_pct": 0.01,
            "expected_time_to_mfe_sec": 900,
            "max_unrealized_pct": 0.02 if target_hit else 0.005,
            "min_unrealized_pct": -0.06,
            "hold_sec": 3600,
            "target_pct": 0.012,
        })
    artifact = build_calibration_artifact(rows, min_total_samples=20, min_group_samples=5)
    assert artifact["status"] == VALIDATION_FAILED, artifact
    assert artifact["holdout"]["probability_validation_passed"] is True
    assert artifact["holdout"]["economic_validation_passed"] is False
    assert artifact["holdout"]["economic_direction_mismatch"] is True


def test_rolling_context_denominator_uses_explicit_observable_symbols() -> None:
    window = RollingMarketContextWindow(max_age_sec=600)
    rows = [
        {"symbol": "A", "market_returns_known": True, "f30m": 0.01, "f1h": 0.02},
        {"symbol": "B", "market_returns_known": True, "f30m": 0.00, "f1h": 0.01},
        {"symbol": "C", "market_returns_known": True, "f30m": -0.01, "f1h": -0.02},
    ]
    snap = window.update(rows, now_ts=1000.0, expected_universe_count=999, expected_symbols=["A", "B"])
    assert snap["expected_universe_count"] == 2
    assert snap["observed_count"] == 2
    assert snap["coverage_ratio"] == 1.0
    assert snap["coverage_basis"] == "explicit_observable_symbol_universe"
    assert {row["symbol"] for row in snap["rows"]} == {"A", "B"}


def test_filled_sell_exchange_truth_precedes_every_strategic_exit() -> None:
    reset()
    app.ACTIVE_TRADE = app.ActiveTrade(
        status="SELLING",
        symbol="AAAUSDC",
        base_asset="AAA",
        sell_order_id=202,
        buy_qty=1.0,
        buy_price=10.0,
    )
    calls: list[str] = []
    filled = {
        "symbol": "AAAUSDC",
        "orderId": 202,
        "clientOrderId": "sell-202",
        "status": "FILLED",
        "origQty": "1",
        "executedQty": "1",
        "cummulativeQuoteQty": "11",
    }

    def must_not_run(*_args, **_kwargs):
        raise AssertionError("strategic exit/reconcile must not run after exchange reports FILLED")

    with patched(
        maybe_log_active_trade_heartbeat=noop,
        force_market_sell_after_timeout=lambda *_args, **_kwargs: False,
        _user_data_order_snapshot=lambda *_args, **_kwargs: None,
        query_order=lambda *_args, **_kwargs: dict(filled),
        finalize_active_trade_from_order=lambda order: calls.append(f"finalize:{order['status']}"),
        reconcile_manual_or_external_position_once=must_not_run,
        maybe_exit_on_emergency_position_loss=must_not_run,
        maybe_exit_on_post_buy_thesis_failure=must_not_run,
    ):
        app._monitor_active_trade_once_owned()

    assert calls == ["finalize:FILLED"]


def test_test_runner_reports_modules_without_source_as_discovery_failure() -> None:
    import json
    import tempfile
    from types import ModuleType
    from unittest.mock import patch

    import tekel_test_runner

    missing_source = ModuleType("missing_source")
    none_source = ModuleType("none_source")
    none_source.__file__ = None
    empty_source = ModuleType("empty_source")
    empty_source.__file__ = ""
    with tempfile.TemporaryDirectory(prefix="tekel_runner_source_guard_") as temp:
        for index, module in enumerate((missing_source, none_source, empty_source)):
            output = Path(temp) / f"result_{index}.json"
            with patch.object(tekel_test_runner.importlib, "import_module", return_value=module):
                exit_code = tekel_test_runner.worker(module.__name__, output)
            results = json.loads(output.read_text())
            assert exit_code == 1
            assert len(results) == 1 and results[0]["status"] == "FAIL"
            assert results[0]["test"] == "import_or_discovery"
            assert results[0]["error"] == f"test_module_source_file_missing:{module.__name__}"


def test_pre_submit_revalidates_same_adaptive_authorities_in_order() -> None:
    source = inspect.getsource(app._place_buy_and_sell_for_candidate)
    data_pos = source.index("pre_submit_data_profile = _current_data_quality_profile()")
    instant_pos = source.index("instant_pre_buy_profile = _classify_instant_execution_trigger(candidate)")
    market_pos = source.index("final_market_regime_admission = _market_regime_candidate_admission_block")
    tradeability_pos = source.index("final_tradeability_profile = _current_tradeability_profile_locked()")
    recovery_pos = source.index("final_adaptive_recovery_profile = _current_adaptive_risk_recovery_profile_locked()")
    playbook_pos = source.index("final_playbook_profile = _playbook_performance_profile_locked(candidate)")
    logging_pos = source.index("final_logging_health = logging_health_snapshot()")
    assert data_pos < instant_pos < market_pos < tradeability_pos < recovery_pos < playbook_pos < logging_pos


def main() -> None:
    tests = [value for name, value in sorted(globals().items()) if name.startswith("test_") and callable(value)]
    for test in tests:
        test()
    print({"tekel_v82342_execution_order_authority_tests": "ok", "tests": len(tests)})


if __name__ == "__main__":
    main()
