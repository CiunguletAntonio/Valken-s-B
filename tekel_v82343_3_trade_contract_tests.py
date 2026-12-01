"""Contract regressions: public market fixture, synthetic accounting, no orders."""
from __future__ import annotations

import copy
import json
from pathlib import Path
from types import SimpleNamespace

from tekel_adaptive_hold_engine import _normalize_thesis_state, evaluate_adaptive_hold
from tekel_trade_contract_audit import build_payoff_contract_audit, synchronize_closed_accounting_audit
from tekel_v8232_execution_reliability_tests import app, patched, noop
from tekel_v82343_2_responsive_entry_tests import runtime


def test_actual_verbose_stalled_state_maps_to_stalled_not_unknown():
    assert _normalize_thesis_state("THESIS_VALID_BUT_STALLED") == "STALLED"
    for value in ("THESIS_FAILED", "THESIS_DEGRADING", "NEW_CYCLE_REQUIRED", "THESIS_HEALTHY_PROGRESSING"):
        assert _normalize_thesis_state(value) != "UNKNOWN"
    assert _normalize_thesis_state("unrecognized") == "UNKNOWN"


def test_verbose_and_canonical_thesis_have_identical_hold_interpretation():
    trade = {"age_sec": 8000, "unrealized_pct": -.01, "max_unrealized_pct": .008,
             "min_unrealized_pct": -.012, "thesis_health": "degraded"}
    a = evaluate_adaptive_hold(dict(trade, thesis_progress_state="THESIS_VALID_BUT_STALLED"), {}, {}, {}, app._adaptive_hold_config())
    b = evaluate_adaptive_hold(dict(trade, thesis_progress_state="STALLED"), {}, {}, {}, app._adaptive_hold_config())
    for key in ("action", "state", "structural_health", "target_probability", "recovery_probability"):
        assert a[key] == b[key]
    assert a["thesis_state_normalized"] == "STALLED"


def test_actual_zec_micro_values_reach_lifecycle_without_zero_defaults():
    fixture = json.loads((Path(__file__).parent / "fixtures/v43_3_zec_input_contract.json").read_text())
    seen = {}
    original = app.evaluate_lifecycle_gate
    def capture(candidate, live, config):
        seen.update(live)
        return original(candidate, live, config)
    with patched(_build_instant_microstructure_profile=lambda *_: copy.deepcopy(fixture["micro_profile"]),
                 evaluate_lifecycle_gate=capture):
        app._classify_instant_execution_trigger(copy.deepcopy(fixture["candidate"]))
    assert seen["ret_3s"] == fixture["expected_ret_3s"] != 0
    assert seen["spread_pct"] == fixture["expected_spread_pct"] > 0


def _selection_origin(first_type):
    row = app.ReversalRow(
        symbol="AAA", scan_symbol="AAAUSDT", trade_symbol="AAAUSDC",
        last_price=0.0, qv24h=20_000_000, trade_qv24h=10_000_000,
        f3h=0.0, f2h=0.0, f1h=0.0, f30m=0.0,
        vol_ratio=0.0, vol_ratio_2bars=0.0, clean=0.0,
        breakout=False, higher_low=False, dist_from_low_2h=0.0,
        upper_wick=0.0, score=0.0, status="Reclaim Continuation",
        segments={}, btc_1h=0.0, btc_4h=0.0, btc_blocked=False,
    )
    row.movement_type = "reclaim_continuation"
    captured = []
    with runtime():
        app.ROWS.clear()
        app.ROWS["AAA"] = row
        app.ALERT_LOG["AAA"]["movement_type"] = "reclaim_continuation"
        if first_type is not None:
            app.ALERT_LOG["AAA"]["first_detection_movement_type"] = first_type
        with patched(build_liquidity_profile=lambda *_: {"immediate_ok": True},
                     _sync_candidate_lifecycle_static_audit=noop,
                     _classify_signal_progress_quality=lambda *_: {},
                     _classify_entry_drawdown_risk=lambda *_: {},
                     _classify_stale_opportunity_rebase=lambda *_: {},
                     _legacy_entry_guard_audit_profile=lambda *_: {},
                     _attach_shadow_gate_matrix_locked=lambda c: captured.append(copy.deepcopy(c)),
                     _record_blocked_counterfactual_locked=noop,
                     _candidate_ranking_log_row=lambda c, **_: c):
            assert app._pick_best_alert_candidate_locked(refresh_subscriptions=False) is None
    assert len(captured) == 1
    return captured[0]


def test_selection_retains_ignition_origin_after_reclaim_transition():
    candidate = _selection_origin("fresh_momentum_ignition")
    assert candidate["first_detection_movement_type"] == "fresh_momentum_ignition"
    assert candidate["movement_type"] == "reclaim_continuation"


def test_legacy_alert_origin_is_unknown_instead_of_relabelled():
    assert _selection_origin(None)["first_detection_movement_type"] == ""


def test_new_all_allow_matrix_is_logged_inside_existing_watch_throttle():
    clock = SimpleNamespace(value=1_000_000.0)
    matrix = {"enabled": True, "gate_count": 1, "evaluated_gate_count": 1, "blocker_count": 1,
              "blocker_stages": ["synthetic_gate"], "error_count": 0, "decisions": []}
    captured = []
    fake_time = SimpleNamespace(time=lambda: clock.value, perf_counter=app.time.perf_counter)
    with patched(time=fake_time, DELTA_LOG_STATE={}, GATE_OBSERVED_WINDOWS={}, log_event=lambda level, event, **kw: captured.append((event, kw)),
                 _shadow_all_candidate_gates_locked=lambda *_: copy.deepcopy(matrix)):
        app._attach_shadow_gate_matrix_locked({"decision_trace_id": "same-window"})
        clock.value += 1
        matrix.update(blocker_count=0, blocker_stages=[])
        app._attach_shadow_gate_matrix_locked({"decision_trace_id": "same-window"})
        clock.value += 1
        app._attach_shadow_gate_matrix_locked({"decision_trace_id": "same-window"})
    assert len(captured) == 2
    assert captured[-1][0] == "candidate_shadow_gate_matrix"
    assert captured[-1][1]["blocker_count"] == 0


def test_allow_window_rearms_even_when_intermediate_block_log_is_throttled():
    clock = SimpleNamespace(value=1_000_000.0)
    matrix = {"enabled": True, "gate_count": 1, "evaluated_gate_count": 1,
              "error_count": 0, "decisions": []}
    events = []
    fake_time = SimpleNamespace(time=lambda: clock.value, perf_counter=app.time.perf_counter)
    with patched(time=fake_time, DELTA_LOG_STATE={}, GATE_OBSERVED_WINDOWS={},
                 log_event=lambda level, event, **kw: events.append(kw),
                 _shadow_all_candidate_gates_locked=lambda *_: copy.deepcopy(matrix)):
        for second, blocked in enumerate((True, False, True, False, False)):
            clock.value = 1_000_000.0 + second
            matrix.update(blocker_count=int(blocked), blocker_stages=["gate"] if blocked else [])
            app._attach_shadow_gate_matrix_locked({"decision_trace_id": "rearmed-window"})
    assert len(events) == 3
    assert [e["observed_allow_window_sequence"] for e in events] == [None, 1, 2]


def _expectancy():
    return {"probability_tp_before_invalidation": .615, "realizable_upside_pct": .0183,
            "expected_adverse_pct": .015, "total_execution_cost_pct": .00292,
            "net_expectancy_pct": .00256, "heuristic_not_calibrated_probability": True,
            "calibration_status": "UNAVAILABLE"}


def test_research_allow_does_not_hide_live_allow_for_same_trace():
    matrix = {"enabled": True, "gate_count": 1, "evaluated_gate_count": 1,
              "blocker_count": 0, "blocker_stages": [], "error_count": 0, "decisions": []}
    events = []
    with patched(DELTA_LOG_STATE={}, GATE_OBSERVED_WINDOWS={},
                 log_event=lambda level, event, **kw: events.append(kw),
                 _shadow_all_candidate_gates_locked=lambda *_: copy.deepcopy(matrix)):
        for mode in ("research", "live_entry", "live_entry"):
            app._attach_shadow_gate_matrix_locked({"decision_trace_id": "mode-window", "decision_mode": mode})
    assert [e["decision_mode"] for e in events] == ["research", "live_entry"]


def test_repeated_scan_trace_ids_do_not_create_false_windows_or_cache_growth():
    matrix = {"enabled": True, "gate_count": 1, "evaluated_gate_count": 1,
              "blocker_count": 0, "blocker_stages": [], "error_count": 0, "decisions": []}
    events = []
    with patched(DELTA_LOG_STATE={}, GATE_OBSERVED_WINDOWS={},
                 log_event=lambda level, event, **kw: events.append(kw),
                 _shadow_all_candidate_gates_locked=lambda *_: copy.deepcopy(matrix)):
        for i in range(50):
            app._attach_shadow_gate_matrix_locked({"decision_trace_id": f"trace-{i}",
                "opportunity_cycle_id": "same-opportunity", "trade_symbol": "AAAUSDC", "decision_mode": "live_entry"})
        assert len(app.GATE_OBSERVED_WINDOWS) == 1
    assert len(events) == 1


def test_payoff_audit_reports_actual_model_and_stop_stress_separately():
    expectancy = _expectancy()
    original = copy.deepcopy(expectancy)
    audit = build_payoff_contract_audit(expectancy, app._adaptive_hold_config())
    assert abs(audit["model_formula_recomputed_pct"] - .0025595) < 1e-10
    assert abs(audit["terminal_stop_stress_net_pct"] - 0.0006345) < 1e-10
    assert abs(audit["terminal_stop_stress_breakeven_probability"] - (0.02 + 0.00292) / (0.0183 + 0.02)) < 1e-10
    assert audit["stress_is_empirical_expectancy"] is False
    assert audit["exit_label_contract_status"] == "NOT_PROVIDED_NOT_VALIDATED"
    assert expectancy == original
    assert "action" not in audit and "blocked" not in audit


def test_bad_payoff_inputs_do_not_fabricate_stress_numbers():
    for key, value in (("probability_tp_before_invalidation", float("nan")),
                       ("probability_tp_before_invalidation", True),
                       ("realizable_upside_pct", 0), ("expected_adverse_pct", None),
                       ("total_execution_cost_pct", -1)):
        audit = build_payoff_contract_audit(dict(_expectancy(), **{key: value}), app._adaptive_hold_config())
        assert audit["stress_status"] == "UNAVAILABLE_INVALID_OR_MISSING_INPUT"
        assert "terminal_stop_stress_net_pct" not in audit


def test_stress_breakeven_above_one_is_reported_as_infeasible_not_clamped():
    audit = build_payoff_contract_audit(dict(_expectancy(), total_execution_cost_pct=.1), app._adaptive_hold_config())
    assert audit["terminal_stop_stress_breakeven_probability"] > 1
    assert audit["decision_effect"] == "diagnostic_only_no_admission_authority"


def _history():
    return {"execution_accounting": {"sell_fee_usdc": 0, "sell_fee_quality": "EXACT_FILLS_UNVALUED_THIRD_ASSET_FEE",
                                      "accounting_data_quality": "EXACT_FILLS_UNVALUED_THIRD_ASSET_FEE", "protected_qty": .015},
            "buy_fee_usdc": .013488994, "sell_fee_usdc": .0129365699,
            "buy_fee_quality": "EXACT_FILLS_ESTIMATED_THIRD_ASSET_FEE",
            "sell_fee_quality": "EXACT_FILLS_ESTIMATED_THIRD_ASSET_FEE",
            "pnl_data_quality": "EXACT_FILLS_ESTIMATED_THIRD_ASSET_FEE",
            "realized_net_pnl_usdc": -.8349255639, "pnl_estimated": True, "fee_valuation_estimated": True}


def test_final_accounting_audit_uses_final_values_without_upgrading_estimates():
    row = _history()
    initial = copy.deepcopy(row)
    synchronize_closed_accounting_audit(row)
    assert row["execution_accounting_before_final_valuation"] == initial["execution_accounting"]
    assert row["execution_accounting"]["sell_fee_usdc"] == row["sell_fee_usdc"]
    assert row["execution_accounting"]["accounting_data_quality"] == row["pnl_data_quality"]
    assert row["pnl_estimated"] is True and row["fee_valuation_estimated"] is True
    for key in initial:
        if key != "execution_accounting":
            assert row[key] == initial[key]


def test_final_accounting_audit_is_idempotent_and_preserves_original_snapshot():
    row = _history()
    synchronize_closed_accounting_audit(row)
    first = copy.deepcopy(row)
    synchronize_closed_accounting_audit(row)
    assert row == first
    row["execution_accounting"]["protected_qty"] = 0
    assert row["execution_accounting_before_final_valuation"]["protected_qty"] == .015


def test_missing_nested_legacy_accounting_is_not_invented():
    row = {"pnl_estimated": True, "sell_fee_usdc": None}
    original = copy.deepcopy(row)
    synchronize_closed_accounting_audit(row)
    assert row == original


def test_stop_horizons_and_single_slot_policy_are_not_relaxed():
    config = app._adaptive_hold_config()
    assert config["emergency_stop_pct"] == -.02 and config["base_hold_sec"] == 14400
    assert config["normal_horizon_sec"] == 36000 and config["exceptional_horizon_sec"] == 43200
    assert app._ui_contract_snapshot()["single_active_trade"] is True
