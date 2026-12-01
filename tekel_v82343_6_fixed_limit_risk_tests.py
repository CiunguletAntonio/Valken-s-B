"""Fixed exit and account exposure regressions. All exchange I/O is mocked."""
from __future__ import annotations

import json
from decimal import Decimal as D
import time
from unittest.mock import patch

from tekel_unified_decision import build_net_executable_expectancy
from tekel_adaptive_risk_recovery import evaluate_market_regime_entry
from tekel_v8232_execution_reliability_tests import app, buy_order, noop, patched, reset
from tekel_v82311_validation_filter_tests import _expect_runtime_error, _full_filters, _symbol_info
from tekel_v82326_equity_recovery_tests import base_patch, reset_equity
from tekel_v82332_execution_truth_profit_exit_tests import _entry_candidate, _market
from tekel_v82333_exact_oco_ui_runtime_tests import _active_limit_trade, _open_limit_order


def _day(**overrides):
    values = {
        "TRADE_HISTORY": [],
        "DAILY_RISK_DAY_KEY": app._utc_day_key(time.time()),
        "DAILY_RISK_CLOSED_TRADES": 0,
        "DAILY_RISK_LOSING_TRADES": 0,
        "DAILY_RISK_REALIZED_PNL_PCT": 0.0,
        "DAILY_RISK_REFERENCE_FREE_USDC": D("0"),
        "DAILY_RISK_STOP_UNTIL_TS": 0.0,
        "DAILY_RISK_STOP_REASON": "",
        "save_runtime_state_locked": lambda *_args: True,
        "log_event": noop,
    }
    values.update(overrides)
    return patched(**values)


def _closed(net: str, *, quality: str = "EXACT_FILLS_ESTIMATED_THIRD_ASSET_FEE"):
    return {
        "close_id": "closed-position-1",
        "risk_outcome_accounted_ts": time.time(),
        "realized_net_pnl_usdc": net,
        "pnl_data_quality": quality,
    }


def test_live_order_size_caps_loss_after_fees_and_reserve() -> None:
    with _day(), app.STATE_LOCK:
        profile = app._live_entry_allocation_profile_locked(D("100"))
        assert D(profile["spend_quote_decimal"]) == D("50")
        assert D(profile["estimated_stop_loss_usdc"]) == D("1.25")
        assert D(profile["gross_cap_quote"]) == D("98")
        assert D(profile["remaining_daily_loss_budget_usdc"]) == D("2.50")
        assert D(profile["modeled_loss_distance_pct"]) == D("0.025")


def test_archived_balance_cannot_raise_risk_size_to_order_minimum() -> None:
    with _day(), app.STATE_LOCK:
        profile = app._live_entry_allocation_profile_locked(D("19.7640054774"))
        assert profile["spend_quote_decimal"] == "9.88"
        assert profile["reason"] == "live_risk_budget_below_min_notional"


def test_daily_budget_tightens_and_then_disables_buy_spend() -> None:
    with _day(DAILY_RISK_REFERENCE_FREE_USDC=D("100"), DAILY_RISK_CLOSED_TRADES=1,
              TRADE_HISTORY=[_closed("-2")]), app.STATE_LOCK:
        profile = app._live_entry_allocation_profile_locked(D("98"))
        assert D(profile["spend_quote_decimal"]) == D("20")
        assert D(profile["remaining_daily_loss_budget_usdc"]) == D("0.50")
        app.TRADE_HISTORY[0]["realized_net_pnl_usdc"] = "-2.5"
        profile = app._live_entry_allocation_profile_locked(D("97.50"))
        assert D(profile["spend_quote_decimal"]) == 0
        assert profile["reason"] == "live_daily_loss_budget_exhausted"


def test_daily_budget_fails_closed_for_missing_close_or_unpriced_fees() -> None:
    for history in ([], [_closed("-2", quality="EXACT_FILLS_UNVALUED_THIRD_ASSET_FEE")]):
        with _day(TRADE_HISTORY=history, DAILY_RISK_CLOSED_TRADES=1), app.STATE_LOCK:
            profile = app._live_entry_allocation_profile_locked(D("100"))
            assert profile["reason"] == "live_daily_pnl_unreconciled"
            assert D(profile["spend_quote_decimal"]) == 0
            assert app.DAILY_RISK_REFERENCE_FREE_USDC == 0


def test_daily_budget_reference_cannot_increase_after_balance_change_or_failed_save() -> None:
    with _day(save_runtime_state_locked=lambda *_: False), app.STATE_LOCK:
        blocked = app._live_entry_allocation_profile_locked(D("100"))
        assert blocked["reason"] == "live_daily_risk_reference_persist_failed"
        assert app.DAILY_RISK_REFERENCE_FREE_USDC == 0
    with _day(DAILY_RISK_REFERENCE_FREE_USDC=D("100")), app.STATE_LOCK:
        profile = app._live_entry_allocation_profile_locked(D("200"))
        assert profile["daily_reference_free_usdc"] == "100"
        assert D(profile["spend_quote_decimal"]) == D("50")


def test_utc_rollover_resets_daily_reference_before_sizing() -> None:
    with _day(DAILY_RISK_DAY_KEY="2000-01-01", DAILY_RISK_REFERENCE_FREE_USDC=D("100"),
              DAILY_RISK_CLOSED_TRADES=2), app.STATE_LOCK:
        profile = app._live_entry_allocation_profile_locked(D("80"))
        assert app.DAILY_RISK_CLOSED_TRADES == 0
        assert profile["daily_reference_free_usdc"] == "80"
        assert D(profile["spend_quote_decimal"]) == D("40")


def test_prebuy_rejects_sell_notional_after_stop_and_rounding() -> None:
    filters = _full_filters()
    filters[-1]["minNotional"] = "10"
    with patched(AUTO_TRADING_ENABLED=True, _get_symbol_info=lambda _: _symbol_info(filters=filters)):
        _expect_runtime_error(
            lambda: app.validate_trade_symbol_before_buy("AAAUSDC", D("10.10"), D("2")),
            "Modeled stop SELL below MARKET lot or notional",
        )
        app.validate_trade_symbol_before_buy("AAAUSDC", D("12"), D("2"))


def test_confirmed_buy_places_one_rounded_fixed_limit_on_net_inventory() -> None:
    reset()
    app.ACTIVE_TRADE = app.ActiveTrade(status="BUYING", symbol="AAAUSDC", base_asset="AAA")
    filters = _full_filters()
    filters[0]["tickSize"] = "0.1"
    captured = []

    def place(**kwargs):
        captured.append(kwargs)
        return {"orderId": 202, "clientOrderId": kwargs["new_client_order_id"], "status": "NEW",
                "origQty": str(kwargs["quantity"]), "executedQty": "0", "price": str(kwargs["price"])}

    with patched(_get_symbol_info=lambda _: _symbol_info(filters=filters),
                 get_asset_balance_detail=lambda _: (D("4.995"), D("0")),
                 place_spot_order=place, save_runtime_state_locked=lambda *_: True,
                 log_event=noop, record_perf_metric=noop):
        response = buy_order(status="FILLED")
        app.protect_position_after_buy_response("AAAUSDC", "AAA", response)
        app.protect_position_after_buy_response("AAAUSDC", "AAA", response)

    assert len(captured) == 1
    assert (captured[0]["side"], captured[0]["order_type"], captured[0]["time_in_force"]) == ("SELL", "LIMIT", "GTC")
    assert captured[0]["price"] == D("10.2")
    assert captured[0]["quantity"] == D("4.9")
    assert app.ACTIVE_TRADE.sell_order_id == 202


def test_legacy_flags_cannot_create_an_oco_or_cancel_initial_limit() -> None:
    reset()
    app.ACTIVE_TRADE = _active_limit_trade()
    with patched(PROFIT_RUNNER_ENABLED=True, STAGED_OCO_RUNNER_ENABLED=True,
                 PROFIT_RUNNER_OCO_ENABLED=True, PROFIT_EXTENSION_ENABLED=True,
                 PROFIT_RUNNER_FLOOR_ENABLED=True), patch.object(
        app, "signed_request", side_effect=AssertionError("unexpected exchange mutation")
    ) as request:
        _expect_runtime_error(
            lambda: app.place_oco_sell_order("AAAUSDC", D("10"), D("10.2"), D("10.1"), D("0"),
                                            "oco_AAA", "ocotarget_AAA", "ocofloor_AAA"),
            "new_oco_disabled",
        )
        assert app.maybe_manage_staged_profit_runner(_open_limit_order()) is False
        assert app.maybe_extend_profit_target(_open_limit_order()) is False
        assert app.maybe_enforce_runner_profit_floor(_open_limit_order()) is False
        request.assert_not_called()
    assert app.ACTIVE_TRADE.sell_order_id == 202


def test_live_stop_uses_confirmed_cost_basis_and_triggers_at_minus_two() -> None:
    reset()
    app.ACTIVE_TRADE = _active_limit_trade()
    with patch.object(app, "get_ticker_price_decimal", return_value=D("9.8")), patch.object(
        app, "exit_active_trade_with_market_sell", return_value=True
    ) as exit_trade, patched(log_event=noop):
        app.ACTIVE_TRADE.buy_price_estimated = True
        assert not app.maybe_exit_on_emergency_position_loss(_open_limit_order())
        exit_trade.assert_not_called()
        app.ACTIVE_TRADE.buy_price_estimated = False
        assert app.maybe_exit_on_emergency_position_loss(_open_limit_order())
        exit_trade.assert_called_once()
        assert exit_trade.call_args.args[:3] == ("AAAUSDC", 202, "emergency_position_loss_circuit_breaker")


def test_adaptive_emergency_note_cannot_authorize_a_second_stop_owner() -> None:
    reset()
    trade = _active_limit_trade()
    trade.buy_price_estimated = True
    trade.adaptive_hold_updated_ts = time.time()
    trade.adaptive_hold_profile_json = json.dumps({
        "action": "exit", "state": "EXIT", "current_unrealized_pct": -0.021,
        "exit_reason_codes": ["emergency_stop_threshold_reached"],
    })
    trade.buy_ts = trade.buy_transact_time = time.time() - 11 * 3600
    app.ACTIVE_TRADE = trade
    with patch.object(app, "exit_active_trade_with_market_sell", return_value=True) as sell, patched(log_event=noop):
        assert not app.maybe_exit_on_post_buy_thesis_failure(_open_limit_order())
        assert not app.force_market_sell_after_timeout("AAAUSDC", 202)
        sell.assert_not_called()
        trade.buy_ts = trade.buy_transact_time = time.time() - 12 * 3600 - 1
        assert app.force_market_sell_after_timeout("AAAUSDC", 202)
        sell.assert_called_once()


def test_live_equity_boundary_agrees_with_health_and_order_guard() -> None:
    reset()
    reset_equity()
    with base_patch("92"), patched(AUTO_TRADING_ENABLED=True), app.STATE_LOCK:
        profile = app.refresh_equity_drawdown_guard(force=True)
        assert profile["drawdown_pct"] == -0.08
        assert profile["mode"] == "ENTRY_BLOCKED"
        assert app.trade_start_block_reason_locked() == "live_equity_drawdown_entry_limit"
        assert app.app.test_client().get("/api/health").get_json()["equity_drawdown_mode"] == "ENTRY_BLOCKED"


def test_payoff_diagnostic_explains_unreachable_premium_without_bypassing_gate() -> None:
    path = {
        "expected_mfe_p50_pct": 0.02, "expected_mfe_p75_pct": 0.025, "expected_mae_p50_pct": 0.008,
        "heuristic_probability_tp_before_invalidation": 0.80,
    }
    config = app._lifecycle_gate_config()["net_expectancy"]
    at_zero_spread = build_net_executable_expectancy(path, {}, config)
    assert at_zero_spread["action"] == "allow"
    assert at_zero_spread["model_probability_ceiling"] == 0.615
    assert at_zero_spread["net_edge_upper_bound_at_current_cost_pct"] == 0.0007
    wider = build_net_executable_expectancy(path, {"spread_pct": 0.0004}, config)
    assert wider["action"] == "watch"
    assert "configured_payoff_upper_bound_below_required_edge" in wider["reasons"]
    now = time.time()
    candidate = _entry_candidate(classification="DIRECT_CONTINUATION", shakeout=3, at_peak=False, retest=False)
    candidate["net_expectancy_profile"] = at_zero_spread
    regime = evaluate_market_regime_entry(candidate, dict(_market(now), market_heat="hot_rotation"), now_ts=now)
    assert regime["blocked"] is True
    assert "configured_payoff_upper_bound_below_market_regime_floor" in regime["reasons"]
