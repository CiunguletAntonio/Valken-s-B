"""Regression checks for observational payoff data and UI exit coverage."""
from __future__ import annotations

import time
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from typing import Any

from tekel_expectancy_calibration import VALIDATED, build_calibration_artifact, load_calibration_artifact
from tekel_test_support import endpoint_json
from tekel_v8232_execution_reliability_tests import app, patched


def test_legacy_validation_cannot_change_runtime_entry_probability() -> None:
    raw_path = {
        "classification": "DIRECT_CONTINUATION",
        "heuristic_probability_tp_before_invalidation": .8,
        "expected_mfe_p75_pct": .02,
    }
    artifact = {"status": VALIDATED, "groups": {"DIRECT_CONTINUATION": {
        "sample_count": 200,
        "empirical_probability_tp_before_invalidation": .12,
    }}}
    instant = {"lifecycle_gate_profile": {"trade_path_profile": raw_path}}
    candidate: dict[str, Any] = {}
    with patched(EXPECTANCY_CALIBRATION_ENABLED=True, EXPECTANCY_CALIBRATION_ARTIFACT=artifact):
        app._sync_unified_candidate_profiles(candidate, instant)
    path = candidate["trade_path_profile"]
    assert path["heuristic_probability_tp_before_invalidation"] == .8
    assert path["calibration_status"] == "VALIDATED_SHADOW_ONLY"
    assert not path["calibration_applied"]
    assert path["heuristic_not_calibrated_probability"]


def test_exit_payoff_groups_use_unique_realized_closes_with_fee_quality() -> None:
    base = {
        "ts": 1_700_000_000,
        "pnl_data_quality": "EXACT_FILLS",
        "realized_net_pnl_pct": .011,
        "exit_reason": "protective_target_or_sell_filled",
        "staged_runner_state": "FALLBACK_LIMIT_ACTIVE",
    }
    fallback = dict(base, close_id="first")
    stop = dict(base, close_id="second", realized_net_pnl_pct=-.041,
                pnl_data_quality="EXACT_FILLS_ESTIMATED_THIRD_ASSET_FEE",
                exit_reason="emergency_position_loss_circuit_breaker")
    ambiguous = dict(base, close_id="third")
    artifact = build_calibration_artifact([fallback, dict(fallback), stop, base, ambiguous,
                                           dict(ambiguous, realized_net_pnl_pct=.012)])
    observed = artifact["observed_exit_payoff"]
    assert artifact["runtime_activation"] == "shadow_only"
    assert observed["sample_count"] == 2 and observed["conflicting_close_ids"] == 1
    assert observed["by_exit"]["fallback_limit_filled"]["sample_share"] == .5
    loss = observed["by_exit"]["emergency_position_loss_circuit_breaker"]
    assert loss["mean_realized_net_pct"] == -.041 and loss["estimated_fee_count"] == 1


def test_unusable_calibration_file_is_diagnostic_and_latest_shadow_report_is_visible() -> None:
    with TemporaryDirectory() as directory:
        path = Path(directory) / "shadow.json"
        path.write_text('{"schema_version": ["bad"], "status": "VALIDATED"}', encoding="utf-8")
        assert load_calibration_artifact(path)["status"] == "INVALID_SCHEMA"
    report = {"status": "INSUFFICIENT_DATA", "sample_count": 1, "observed_exit_payoff": {"sample_count": 1}}
    with patched(META=dict(app.META, expectancy_calibration_shadow_report=report)):
        latest = endpoint_json(app, "/api/health")["expectancy_calibration"]
        assert latest["runtime_activation"] == "shadow_only"
        assert latest["sample_count"] == latest["observed_exit_payoff"]["sample_count"] == 1


def test_dashboard_reports_limit_only_and_recovery_without_claiming_protection() -> None:
    now = time.time()
    position = app.ActiveTrade(
        status="SELLING", symbol="NEARUSDC", buy_ts=now - 90, buy_price=3.675,
        protected_qty=4.9, sell_order_id=601420222, sell_order_status="NEW",
        protection_state="PROTECTION_ACTIVE", last_heartbeat_ts=now,
    )
    with patched(ACTIVE_TRADE=position, AUTO_TRADING_ENABLED=True, TRADING_RUNTIME_READY=True,
                 STARTUP_RECONCILED=True, STATE_RECOVERY_REQUIRED=False, STATE_PERSISTENCE_HEALTHY=True,
                 EMERGENCY_POSITION_STOP_ENABLED=True, EMERGENCY_POSITION_STOP_MIN_AGE_SEC=30,
                 ACTIVE_TRADE_MONITOR_THREAD=SimpleNamespace(is_alive=lambda: True), META=dict(app.META)):
        assert endpoint_json(app, "/api/health")["active_exit_coverage"]["exchange_exit"] == "UNCONFIRMED"
        order = {"orderId": 601420222, "symbol": "NEARUSDC", "side": "SELL", "status": "NEW",
                 "origQty": "4.90000000", "executedQty": "0"}
        app._record_sell_order_observation(order)
        overview = endpoint_json(app, "/api/ui/overview")
        coverage = overview["active_exit_coverage"]
        assert overview["ui_contract"]["initial_take_profit_basis"] == "gross_price_return"
        assert coverage["exchange_exit"] == "TP_LIMIT_ONLY"
        assert coverage["software_loss_monitor"] == "MONITOR_RECENT"
        assert coverage["tracked_sell_qty"] == 4.9
        app._record_sell_order_observation(dict(order, status="PARTIALLY_FILLED", executedQty="1.2"))
        assert endpoint_json(app, "/api/health")["active_exit_coverage"]["tracked_sell_qty"] == 3.7
        app._record_sell_order_observation(dict(order, _received_ts=now - 3600))
        assert endpoint_json(app, "/api/health")["active_exit_coverage"]["tracked_sell_qty"] == 3.7
        position.runner_protection_mode = "OCO"
        position.oco_order_list_id = 10
        position.oco_floor_order_id = 11
        position.oco_floor_stop_price = 3.712
        assert endpoint_json(app, "/api/health")["active_exit_coverage"]["exchange_exit"] == "OCO_WITH_STOP"
        app.META["active_sell_order_observation"]["ts"] = now - 3600
        assert endpoint_json(app, "/api/health")["active_exit_coverage"]["exchange_exit"] == "UNCONFIRMED"
        position.status = "STATE_RECOVERY_REQUIRED"
        position.quantity_reconciliation_required = True
        position.last_heartbeat_ts = now
        coverage = endpoint_json(app, "/api/ui/overview")["active_exit_coverage"]
        assert coverage["exchange_exit"] == "UNCONFIRMED"
        assert coverage["software_loss_monitor"] == "UNAVAILABLE"
        assert coverage["tracked_sell_qty"] is None
