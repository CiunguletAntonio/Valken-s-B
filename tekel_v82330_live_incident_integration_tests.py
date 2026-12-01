#!/usr/bin/env python3
"""V8.23.30 regressions derived from the September V8.23.29 live incident."""
from __future__ import annotations

from contextlib import ExitStack
from decimal import Decimal
import json
import logging
from pathlib import Path
import queue
from typing import Any
from unittest.mock import patch

import app
from tekel_adaptive_hold_engine import evaluate_adaptive_hold
from tekel_adaptive_risk_recovery import evaluate_market_regime_entry
from tekel_state_schema import CURRENT_SCHEMA_VERSION, migrate_state_payload


VERSION = "TEKEL_V8_23_43_8_STREAM_TIME_ADMISSION_CONTRACTS"


def _market(now: float = 1000.0) -> dict[str, Any]:
    return {
        "ts": now,
        "pairs_seen": 255,
        "positive_30m_ratio": 0.18,
        "positive_1h_ratio": 0.14,
        "negative_30m_ratio": 0.05,
        "weak_30m_ratio": 0.01,
        "weak_1h_ratio": 0.02,
        "strong_30m_ratio": 0.09,
        "actionable_movement_ratio": 0.14,
        "dispersion_30m_pct": 0.004,
        "dispersion_1h_pct": 0.005,
        "market_heat": "constructive_rotation",
        "top_30m": [{"symbol": "AAA", "trade_symbol": "AAAUSDC"}],
        "top_1h": [],
    }


def _candidate(
    *,
    edge: float,
    risk: str,
    classification: str = "DIRECT_CONTINUATION",
    trades30: int = 15,
    quote10: float = 600.0,
    quote30: float = 1000.0,
    buy30: float = 0.64,
    bid10: float = 0.0,
    retest: bool = False,
) -> dict[str, Any]:
    return {
        "symbol": "AAA",
        "trade_symbol": "AAAUSDC",
        "signal_age_sec": 120.0,
        "entry_drawdown_risk": risk,
        "entry_drawdown_profile": {"risk": risk},
        "trade_path_profile": {
            "action": "allow",
            "classification": classification,
            "directness_score": 90.0,
            "shakeout_risk_score": 3.0,
            "distribution_risk_score": 2.0,
            "at_local_peak": False,
        },
        "net_expectancy_profile": {
            "action": "allow",
            "net_expectancy_pct": edge,
            "probability_tp_before_invalidation": 0.61,
        },
        "lifecycle_gate_profile": {"at_local_peak": False},
        "instant_execution_profile": {
            "action": "allow",
            "tape_available": True,
            "depth_available": True,
            "tape_buy_ratio_10s": 0.68,
            "tape_buy_ratio_30s": buy30,
            "tape_trades_30s": trades30,
            "tape_quote_10s": quote10,
            "tape_quote_30s": quote30,
            "bid_notional_change_10s": bid10,
            "tape_sell_pressure": False,
            "depth_sell_pressure": False,
            "depth_fading_now": False,
            "micro_retest_confirmed": retest,
            "controlled_retest_from_slow_engine": classification == "CONTROLLED_RETEST",
            "microbook_support": True,
            "bid_refill_now": False,
        },
    }


def _hold_trade(*, age: float, current: float, mfe: float, mae: float, thesis: str) -> dict[str, Any]:
    return {
        "age_sec": age,
        "now_ts": 2_000_000.0 + age,
        "unrealized_pct": current,
        "max_unrealized_pct": mfe,
        "min_unrealized_pct": mae,
        "thesis_health": "degraded",
        "thesis_progress_state": thesis,
        "entry_drawdown_risk": "moderate",
        "recovery_velocity_sample_count": 3,
        "recovery_velocity_1m_pct": -0.0002,
        "recovery_velocity_3m_pct": -0.0003,
        "recovery_velocity_5m_pct": -0.0004,
    }


def test_exchange_filter_not_artificial_30_bips_owns_trailing_minimum() -> None:
    filters = {"minTrailingBelowDelta": 10, "maxTrailingBelowDelta": 2000}
    # The exact live contract disables trailingDelta, while this regression keeps
    # the legacy recovery helper independently verified.
    with patch.object(app, "STAGED_OCO_TRAILING_DELTA_ENABLED", True):
        value, reason = app._resolve_staged_trailing_delta(filters, requested_bips=45, max_safe_bips=28)
        assert value == 28, (value, reason)
        assert reason == "trailing_delta_clamped_to_safe_execution_band"
        assert app._resolve_staged_trailing_delta(filters, requested_bips=45, max_safe_bips=9)[0] == 0


def test_low_risk_pump_like_durable_direct_entry_remains_eligible() -> None:
    result = evaluate_market_regime_entry(_candidate(edge=0.000935, risk="low"), _market(), now_ts=1000.0)
    assert result["blocked"] is False, result
    assert result["direct_durability_confirmed"] is True
    assert result["required_net_edge_pct"] == 0.0006


def test_low_risk_near_like_controlled_retest_bypasses_print_count_only() -> None:
    candidate = _candidate(
        edge=0.000914,
        risk="low",
        classification="CONTROLLED_RETEST",
        trades30=5,
        quote10=100.0,
        quote30=100.0,
        retest=True,
    )
    result = evaluate_market_regime_entry(candidate, _market(), now_ts=1000.0)
    assert result["blocked"] is False, result
    assert result["direct_durability_required"] is False


def test_xpl_like_high_risk_terminal_burst_is_blocked_twice() -> None:
    candidate = _candidate(
        edge=0.000750,
        risk="high",
        trades30=9,
        quote10=978.0,
        quote30=1000.0,
        buy30=0.71,
        bid10=-0.1677,
    )
    result = evaluate_market_regime_entry(candidate, _market(), now_ts=1000.0)
    assert result["blocked"] is True, result
    assert result["required_net_edge_pct"] == 0.0014
    assert "market_regime_net_edge_below_required_floor" in result["reasons"]
    assert "direct_continuation_live_participation_not_durable" in result["reasons"]


def test_uni_like_moderate_five_print_burst_is_blocked_twice() -> None:
    candidate = _candidate(
        edge=0.000848,
        risk="moderate",
        trades30=5,
        quote10=500.0,
        quote30=500.0,
        buy30=0.72,
        bid10=-0.10,
    )
    result = evaluate_market_regime_entry(candidate, _market(), now_ts=1000.0)
    assert result["blocked"] is True, result
    assert result["required_net_edge_pct"] == 0.001
    assert "market_regime_net_edge_below_required_floor" in result["reasons"]
    assert "direct_continuation_live_participation_not_durable" in result["reasons"]


def test_uni_exact_3h27_exit_shape_is_held_to_strategic_floor() -> None:
    trade = _hold_trade(age=12_420.0, current=-0.009043, mfe=0.0068221, mae=-0.009043, thesis="NEW_CYCLE_REQUIRED")
    result = evaluate_adaptive_hold(trade, {"book_reawakening_now": True}, _market(2_012_420.0), {}, app._adaptive_hold_config())
    assert result["action"] == "hold", result
    assert result["thesis_state_normalized"] == "NEW_CYCLE"
    assert result["microstructure"]["joint_reawakening"] is False
    assert result["microstructure"]["improving"] is False


def test_uni_remains_held_after_four_hours_inside_normal_horizon() -> None:
    trade = _hold_trade(age=18_000.0, current=-0.0179, mfe=0.0068221, mae=-0.019, thesis="THESIS_FAILED")
    result = evaluate_adaptive_hold(trade, {}, _market(2_018_000.0), {}, app._adaptive_hold_config())
    assert result["action"] == "hold", result
    assert "adaptive_hold_inside_normal_horizon" in result["reason_codes"]
    assert result["thesis_state_normalized"] == "FAILED"


def test_returned_capital_before_ten_hours_does_not_force_recovery_exit() -> None:
    trade = _hold_trade(age=20_000.0, current=-0.0005, mfe=0.0068, mae=-0.019, thesis="NEW_CYCLE_REQUIRED")
    result = evaluate_adaptive_hold(trade, {}, _market(2_020_000.0), {}, app._adaptive_hold_config())
    assert result["action"] == "hold", result
    assert "recovered_capital_window_target_probability_degraded" not in result["exit_reason_codes"]


def test_emergency_boundary_still_overrides_four_hour_floor() -> None:
    trade = _hold_trade(age=600.0, current=-0.041, mfe=0.0003, mae=-0.041, thesis="THESIS_FAILED")
    result = evaluate_adaptive_hold(trade, {}, _market(2_000_600.0), {}, app._adaptive_hold_config())
    assert result["action"] == "exit", result
    assert "emergency_stop_threshold_reached" in result["exit_reason_codes"]


def test_post_base_deep_confirmed_failure_can_exit_before_ten_hours() -> None:
    trade = _hold_trade(age=16_000.0, current=-0.027, mfe=0.001, mae=-0.030, thesis="THESIS_FAILED")
    live = {
        "tape_available": True,
        "depth_available": True,
        "tape_trades_30s": 30,
        "tape_buy_ratio_3s": 0.20,
        "tape_buy_ratio_10s": 0.25,
        "tape_sell_pressure": True,
        "depth_sell_pressure": True,
        "depth_fading_now": True,
        "bid_notional_change_3s": -0.50,
    }
    result = evaluate_adaptive_hold(trade, live, _market(2_016_000.0), {}, app._adaptive_hold_config())
    assert result["action"] == "exit", result
    assert set(result["exit_reason_codes"]) & {
        "early_multi_factor_structural_invalidation",
        "confirmed_no_followthrough_after_discovery_window",
        "adaptive_thesis_exhausted_after_base_hold",
    }


class _CollectingHandler(logging.Handler):
    def __init__(self) -> None:
        super().__init__(logging.NOTSET)
        self.messages: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.messages.append(record.getMessage())


def test_priority_audit_bypasses_a_saturated_queue() -> None:
    q: queue.Queue[Any] = queue.Queue(maxsize=1)
    q.put_nowait(object())
    sink = _CollectingHandler()
    handler = app.BoundedFallbackQueueHandler(q, [sink])
    record = logging.LogRecord("test", logging.INFO, __file__, 1, "oco-accepted", (), None)
    record.tekel_priority = True
    handler.handle(record)
    assert sink.messages == ["oco-accepted"]


def test_noncritical_diagnostic_is_shed_instead_of_building_hours_of_lag() -> None:
    q: queue.Queue[Any] = queue.Queue(maxsize=10)
    for _ in range(6):
        q.put_nowait(object())
    sink = _CollectingHandler()
    handler = app.BoundedFallbackQueueHandler(q, [sink])
    before = app.LOG_QUEUE_SHED_COUNT
    handler.handle(logging.LogRecord("test", logging.INFO, __file__, 1, "ranking", (), None))
    assert q.qsize() == 6
    assert sink.messages == []
    assert app.LOG_QUEUE_SHED_COUNT == before + 1


def test_dead_logging_listener_blocks_only_new_buy_admission() -> None:
    with ExitStack() as stack:
        stack.enter_context(patch.object(app, "AUTO_TRADING_ENABLED", True))
        stack.enter_context(patch.object(app, "STARTUP_RECONCILED", True))
        stack.enter_context(patch.object(app, "STATE_RECOVERY_REQUIRED", False))
        stack.enter_context(patch.object(app, "STATE_PERSISTENCE_HEALTHY", True))
        stack.enter_context(patch.object(app, "CLOSE_EFFECTS_OUTBOX", {}))
        stack.enter_context(patch.object(app, "EQUITY_DRAWDOWN_GUARD_ENABLED", False))
        stack.enter_context(patch.object(app, "LIVE_CANARY_MAX_CLOSED_TRADES", 0))
        stack.enter_context(patch.object(app, "_rate_limit_cooldown_remaining_sec", return_value=0.0))
        stack.enter_context(patch.object(app, "_global_risk_block_reason_locked", return_value=""))
        stack.enter_context(patch.object(app, "_daily_risk_block_reason_locked", return_value=""))
        stack.enter_context(patch.object(app, "_current_adaptive_risk_recovery_profile_locked", return_value={"hard_block": False}))
        stack.enter_context(patch.object(app, "logging_health_snapshot", return_value={"healthy": False}))
        assert app.trade_start_block_reason_locked() == "operational_audit_logging_unhealthy"


def test_v11_state_migrates_trailing_audit_without_reconciliation() -> None:
    payload, migration = migrate_state_payload({
        "schema_version": 11,
        "active_trade": {"status": "IDLE", "staged_runner_trailing_delta_bips": 28},
    })
    assert payload["schema_version"] == CURRENT_SCHEMA_VERSION == 12
    assert payload["active_trade"]["staged_runner_trailing_requested_bips"] == 28
    assert payload["active_trade"]["staged_runner_trailing_max_safe_bips"] == 28
    assert payload["active_trade"]["staged_runner_trailing_reason"] == "migrated_v11_actual_delta_only"
    assert migration["reconciliation_required"] is False


def test_live_env_is_active_secret_free_and_integration_guarded() -> None:
    values: dict[str, str] = {}
    # The outer validator replaces .env with the safe/offline template and
    # preserves the distributable live-ready file under this audited snapshot.
    env_path = Path("tekel_release_live_env.snapshot")
    if not env_path.exists():
        env_path = Path(".env")
    for raw in env_path.read_text(encoding="utf-8").splitlines():
        if "=" in raw and not raw.lstrip().startswith("#"):
            key, value = raw.split("=", 1)
            values[key.strip()] = value.strip()
    assert values["BINANCE_TRADING_ENABLED"] == "1"
    assert values["BOTAFIN_LIVE_CONFIRMATION"] == "I_UNDERSTAND_REAL_BINANCE_ORDERS"
    assert values["BINANCE_API_KEY"] == values["BINANCE_API_SECRET"] == ""
    assert values["BOTAFIN_LOG_QUEUE_MAX_RECORDS"] == "5000"
    assert values["BOTAFIN_ADAPTIVE_HOLD_BASE_SEC"] == "14400"
    assert values["BOTAFIN_ADAPTIVE_HOLD_NORMAL_HORIZON_SEC"] == "36000"
    assert values["BOTAFIN_DIRECT_DURABILITY_MIN_TAPE_TRADES_30S"] == "12"


def test_ui_backend_pylance_and_research_contracts_are_integrated() -> None:
    html = Path("templates/index.html").read_text(encoding="utf-8")
    app_source = Path("app.py").read_text(encoding="utf-8")
    research = Path("tekel_research_outcomes.py").read_text(encoding="utf-8")
    pyright = json.loads(Path("pyrightconfig.json").read_text(encoding="utf-8"))
    vscode = json.loads(Path(".vscode/settings.json").read_text(encoding="utf-8"))
    assert app.APP_VERSION == VERSION and VERSION in html
    for field in (
        "staged_runner_trailing_requested_bips",
        "staged_runner_trailing_max_safe_bips",
        "staged_runner_trailing_reason",
        "shed_diagnostic_count",
        "oldest_record_lag_sec",
    ):
        assert field in html and field in app_source, field
    assert '"entry_drawdown_risk"' in research
    assert pyright["typeCheckingMode"] == "standard"
    assert vscode["python.defaultInterpreterPath"] == "${workspaceFolder}/.venv/bin/python"


def test_user_data_snapshot_and_canonical_watch_logs_are_rate_bounded() -> None:
    source = Path("app.py").read_text(encoding="utf-8")
    stream = Path("market_stream.py").read_text(encoding="utf-8")
    assert '"user_data_order_snapshot_used",\n            delta_key=' in source
    assert '"candidate_canonical_admission_watch",\n                delta_key=' in source
    assert "if now - self._watchlist_debounce_last_log_ts < self.watchlist_debounce_log_sec" in stream


def main() -> None:
    tests = [(name, value) for name, value in sorted(globals().items()) if name.startswith("test_") and callable(value)]
    for name, test in tests:
        try:
            test()
        except Exception as exc:
            raise AssertionError(f"{name} failed: {exc}") from exc
    print({"tekel_v82330_live_incident_integration_tests": "ok", "tests": len(tests)})


if __name__ == "__main__":
    main()
