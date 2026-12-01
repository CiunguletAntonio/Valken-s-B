#!/usr/bin/env python3
"""Safety/integration regression suite for TEKEL V8.23.1.

The suite is deterministic and never contacts Binance.  It exercises the
critical contracts identified in the V8.23 release-hold audit, including the
application orchestration through a minimal Flask import stub when Flask is not
available in the audit interpreter.
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import types
from contextlib import contextmanager
from decimal import Decimal
from pathlib import Path
from typing import Any, Dict, Iterator

from tekel_execution_accounting import realized_trade_accounting, summarize_order
from tekel_expectancy_calibration import (
    INSUFFICIENT_DATA as CALIBRATION_INSUFFICIENT_DATA,
    VALIDATED as CALIBRATION_VALIDATED,
    apply_calibration,
    build_calibration_artifact,
)
from tekel_paper_engine import PaperEngine
from tekel_runtime_config import LIVE_CONFIRMATION_TOKEN, live_trading_decision, load_env_without_override
from tekel_state_schema import CURRENT_SCHEMA_VERSION, migrate_state_payload
from tekel_unified_decision import (
    DATA_INSUFFICIENT,
    DATA_STALE,
    DATA_UNSAFE,
    PATH_DIRECT,
    THESIS_FAILED,
    THESIS_NEW_CYCLE,
    assess_thesis_progress,
    build_data_quality_profile,
)
from user_data_stream import UserDataStreamManager
from tekel_test_support import endpoint_json


@contextmanager
def patched(obj: Any, **replacements: Any) -> Iterator[None]:
    original = {name: getattr(obj, name) for name in replacements}
    try:
        for name, value in replacements.items():
            setattr(obj, name, value)
        yield
    finally:
        for name, value in original.items():
            setattr(obj, name, value)


def assert_close(actual: Any, expected: Any, tolerance: Decimal = Decimal("0.00000001")) -> None:
    a = Decimal(str(actual))
    e = Decimal(str(expected))
    assert abs(a - e) <= tolerance, (a, e)


def test_fail_closed_runtime_config() -> None:
    with tempfile.TemporaryDirectory() as td:
        env_file = Path(td) / ".env"
        env_file.write_text(
            "BINANCE_TRADING_ENABLED=1\n"
            f"BOTAFIN_LIVE_CONFIRMATION={LIVE_CONFIRMATION_TOKEN}\n",
            encoding="utf-8",
        )
        process_env: Dict[str, str] = {
            "BINANCE_TRADING_ENABLED": "0",
            "BOTAFIN_LIVE_CONFIRMATION": "",
        }
        load_env_without_override(env_file, process_env)
        assert process_env["BINANCE_TRADING_ENABLED"] == "0"
        assert process_env["BOTAFIN_LIVE_CONFIRMATION"] == ""
        decision = live_trading_decision(process_env)
        assert decision["enabled"] is False, decision

        explicit = {
            "BINANCE_TRADING_ENABLED": "1",
            "BOTAFIN_LIVE_CONFIRMATION": LIVE_CONFIRMATION_TOKEN,
        }
        assert live_trading_decision(explicit)["enabled"] is True


def test_exact_base_quote_fee_accounting() -> None:
    buy = summarize_order(
        {
            "executedQty": "10",
            "cummulativeQuoteQty": "100",
            "transactTime": 1_700_000_000_000,
            "fills": [{
                "price": "10",
                "qty": "10",
                "quoteQty": "100",
                "commission": "0.01",
                "commissionAsset": "AAA",
            }],
        },
        side="BUY",
        base_asset="AAA",
    )
    assert buy.data_quality == "EXACT_FILLS", buy.to_dict()
    assert buy.net_base_qty == Decimal("9.99")
    assert buy.base_commission_qty == Decimal("0.01")
    assert buy.total_commission_usdc == Decimal("0.10")

    sell = summarize_order(
        {
            "executedQty": "9.99",
            "cummulativeQuoteQty": "109.89",
            "fills": [{
                "price": "11",
                "qty": "9.99",
                "quoteQty": "109.89",
                "commission": "0.10989",
                "commissionAsset": "USDC",
            }],
        },
        side="SELL",
        base_asset="AAA",
    )
    result = realized_trade_accounting(buy=buy, sell=sell)
    assert result["pnl_data_quality"] == "EXACT_FILLS", result
    assert_close(result["realized_net_pnl_usdc"], "9.78011")
    assert_close(result["realized_cost_basis_usdc"], "100")
    assert_close(result["residual_base_qty"], "0")


def test_sell_base_fee_inventory_accounting() -> None:
    buy = summarize_order(
        {
            "executedQty": "10",
            "cummulativeQuoteQty": "100",
            "fills": [{"price": "10", "qty": "10", "quoteQty": "100", "commission": "0", "commissionAsset": "USDC"}],
        },
        side="BUY",
        base_asset="AAA",
    )
    sell = summarize_order(
        {
            "executedQty": "9.99",
            "cummulativeQuoteQty": "109.89",
            "fills": [{"price": "11", "qty": "9.99", "quoteQty": "109.89", "commission": "0.01", "commissionAsset": "AAA"}],
        },
        side="SELL",
        base_asset="AAA",
    )
    result = realized_trade_accounting(buy=buy, sell=sell)
    assert_close(result["inventory_consumed_qty"], "10")
    assert_close(result["residual_base_qty"], "0")
    assert_close(result["realized_net_pnl_usdc"], "9.89")


def test_third_asset_fee_quality_is_not_silently_exact() -> None:
    unvalued = summarize_order(
        {
            "executedQty": "1",
            "cummulativeQuoteQty": "10",
            "fills": [{"price": "10", "qty": "1", "quoteQty": "10", "commission": "0.001", "commissionAsset": "BNB"}],
        },
        side="BUY",
        base_asset="AAA",
        price_resolver=lambda _asset, _ts=0: (Decimal("0"), "third_asset_unvalued"),
    )
    assert "UNVALUED" in unvalued.data_quality, unvalued.to_dict()

    valued = summarize_order(
        {
            "executedQty": "1",
            "cummulativeQuoteQty": "10",
            "fills": [{"price": "10", "qty": "1", "quoteQty": "10", "commission": "0.001", "commissionAsset": "BNB", "time": 1_700_000_000_000}],
        },
        side="BUY",
        base_asset="AAA",
        price_resolver=lambda _asset, _ts=0: (Decimal("600"), "historical_1m_close_BNBUSDC"),
    )
    assert valued.data_quality == "EXACT_FILLS_ESTIMATED_THIRD_ASSET_FEE", valued.to_dict()
    assert valued.total_commission_usdc == Decimal("0.600")


def _healthy_feed(age: float = 0.2) -> Dict[str, Any]:
    return {"healthy": True, "last_message_age_sec": age, "connect_count": 1}


def test_explicit_data_quality_states() -> None:
    config = {
        "enabled": True,
        "require_market": True,
        "require_tape": True,
        "require_depth": True,
        "require_user_data": True,
        "allow_degraded": True,
        "max_age_sec": 5.0,
    }
    insufficient = build_data_quality_profile(
        {"healthy": False, "last_message_age_sec": None, "connect_count": 0, "live_tape": {}, "live_depth": {}},
        {"connected": False, "subscribed": False, "last_message_age_sec": None, "connect_count": 0},
        {},
        config,
    )
    assert insufficient["state"] == DATA_INSUFFICIENT, insufficient

    stale_market = _healthy_feed(10.0)
    stale_market["live_tape"] = _healthy_feed(10.0)
    stale_market["live_depth"] = _healthy_feed(10.0)
    stale = build_data_quality_profile(
        stale_market,
        {"connected": True, "subscribed": True, "last_message_age_sec": 10.0, "connect_count": 1},
        {},
        config,
    )
    assert stale["state"] == DATA_STALE, stale

    unsafe_market = _healthy_feed()
    unsafe_market["live_tape"] = _healthy_feed()
    unsafe_market["live_depth"] = {"healthy": False, "last_message_age_sec": 0.2, "connect_count": 1}
    unsafe = build_data_quality_profile(
        unsafe_market,
        {"connected": True, "subscribed": True, "last_message_age_sec": 0.2, "connect_count": 1},
        {},
        config,
    )
    assert unsafe["state"] == DATA_UNSAFE, unsafe


def _thesis_trade() -> Dict[str, Any]:
    return {
        "trade_path_profile": {
            "classification": PATH_DIRECT,
            "expected_time_to_mfe_sec": 100,
            "expected_mfe_p50_pct": 0.01,
            "expected_mae_p50_pct": 0.01,
        },
        "data_quality_profile": {"state": "HEALTHY"},
    }


def _thesis_config() -> Dict[str, Any]:
    return {
        "failure_adverse_ratio": 1.35,
        "failure_progress_ratio": 0.60,
        "new_cycle_time_multiple": 2.5,
        "degrading_adverse_ratio": 0.85,
        "stalled_time_multiple": 1.30,
        "stalled_progress_ratio": 0.55,
    }


def test_thesis_precedence_failed_before_degrading() -> None:
    result = assess_thesis_progress(
        _thesis_trade(),
        {"tape_sell_pressure": True, "depth_sell_pressure": True},
        {"age_sec": 80, "unrealized_pct": -0.015, "max_unrealized_pct": 0.001, "min_unrealized_pct": -0.02},
        _thesis_config(),
    )
    assert result["state"] == THESIS_FAILED, result


def test_thesis_precedence_new_cycle_before_stalled() -> None:
    result = assess_thesis_progress(
        _thesis_trade(),
        {},
        {"age_sec": 300, "unrealized_pct": -0.001, "max_unrealized_pct": 0.001, "min_unrealized_pct": -0.002},
        _thesis_config(),
    )
    assert result["state"] == THESIS_NEW_CYCLE, result


def _synthetic_calibration_rows(count: int = 30) -> list[Dict[str, Any]]:
    rows: list[Dict[str, Any]] = []
    for index in range(count):
        target_hit = (index % 3) != 0
        rows.append({
            "ts": index + 1,
            "decision_trace_id": f"cal-{index}",
            "path_classification": PATH_DIRECT,
            "movement_type": "fresh_ignition",
            "predicted_probability_tp_before_invalidation": 0.66,
            "net_expectancy_pct": 0.003 if target_hit else -0.001,
            "realized_net_pnl_pct": 0.008 if target_hit else -0.006,
            "pnl_data_quality": "EXACT_FILLS",
            "expected_mfe_p50_pct": 0.009,
            "expected_mae_p50_pct": 0.005,
            "expected_time_to_mfe_sec": 900,
            "max_unrealized_pct": 0.014 if target_hit else 0.004,
            "min_unrealized_pct": -0.003 if target_hit else -0.008,
            "hold_sec": 1000,
            "target_pct": 0.012,
        })
    return rows


def test_expectancy_calibration_is_chronological_and_fail_closed() -> None:
    insufficient = build_calibration_artifact(_synthetic_calibration_rows(10), min_total_samples=20)
    assert insufficient["status"] == CALIBRATION_INSUFFICIENT_DATA, insufficient

    artifact = build_calibration_artifact(_synthetic_calibration_rows(30), min_total_samples=20, min_group_samples=5)
    assert artifact["status"] == CALIBRATION_VALIDATED, artifact
    assert artifact["auto_live_mutation"] is False
    assert artifact["holdout"]["sample_count"] > 0

    calibrated = apply_calibration({
        "classification": PATH_DIRECT,
        "heuristic_probability_tp_before_invalidation": 0.50,
        "expected_mfe_p50_pct": 0.005,
        "expected_mfe_p75_pct": 0.007,
        "expected_mae_p50_pct": 0.010,
        "expected_time_to_mfe_sec": 1800,
    }, artifact, min_group_samples=5)
    assert calibrated["calibration_applied"] is True, calibrated
    assert calibrated["heuristic_not_calibrated_probability"] is False
    assert calibrated["calibration_sample_count"] >= 5

    uncalibrated = apply_calibration({"classification": PATH_DIRECT}, insufficient, min_group_samples=5)
    assert uncalibrated["calibration_applied"] is False
    assert uncalibrated["heuristic_not_calibrated_probability"] is True

    degraded_rows = _synthetic_calibration_rows(30)
    degraded_rows[0]["pnl_data_quality"] = "PARTIAL_FILLS"
    degraded_rows[1]["pnl_data_quality"] = "EXACT_FILLS_ESTIMATED_THIRD_ASSET_FEE"
    filtered = build_calibration_artifact(degraded_rows, min_total_samples=29, min_group_samples=5)
    assert filtered["sample_count"] == 29, filtered
    assert abs(float(filtered["effective_sample_count"]) - 28.85) < 1e-9, filtered
    assert filtered["status"] == CALIBRATION_VALIDATED, filtered
    assert filtered["global"]["quality_counts"]["EXACT_FILLS_ESTIMATED_THIRD_ASSET_FEE"] == 1, filtered


def test_state_migration_v1_to_current_is_conservative() -> None:
    migrated, report = migrate_state_payload({
        "schema_version": 1,
        "active_trade": {"buy_qty": 9.99, "status": "SELLING", "symbol": "AAAUSDC"},
    })
    assert migrated["schema_version"] == CURRENT_SCHEMA_VERSION
    trade = migrated["active_trade"]
    assert trade["gross_buy_qty"] == 9.99
    assert trade["net_buy_qty"] == 0.0
    assert trade["available_base_qty"] == 0.0
    assert trade["protected_qty"] == 0.0
    assert trade["status"] == "STATE_RECOVERY_REQUIRED"
    assert trade["quantity_reconciliation_required"] is True
    assert report["reconciliation_required"] is True
    assert report["migrations_applied"] == [
        "v1_to_v2_execution_accounting_fields_conservative",
        "v2_to_v3_execution_uncertainty_and_sell_ledger",
        "v3_to_v4_cumulative_sell_base_commission_inventory",
        "v4_to_v5_pending_exchange_identity_fields",
        "v5_to_v6_durable_close_effects_outbox",
        "v6_to_v7_authoritative_exit_and_bounded_uncertain_recovery",
        "v7_to_v8_adaptive_recovery_capture_state",
        "v8_to_v9_staged_oco_core_runner_state",
        "v9_to_v10_bounded_equity_drawdown_episode_state",
        "v10_to_v11_adaptive_post_loss_risk_recovery_semantics",
        "v11_to_v12_staged_oco_trailing_audit_fields",
    ]
    assert trade["cumulative_sell_base_commission_qty"] == 0.0
    assert trade["pending_sell_client_order_id"] == ""


def test_user_data_partial_fill_accumulation_and_dedup() -> None:
    manager = UserDataStreamManager(
        enabled=False,
        ws_api_url="wss://example.invalid",
        api_key="",
        api_secret="",
        log=lambda *_args, **_kwargs: None,
    )
    first = {
        "s": "AAAUSDC", "i": 42, "c": "cid", "S": "BUY", "o": "MARKET", "x": "TRADE", "X": "PARTIALLY_FILLED",
        "f": "GTC", "q": "10", "p": "0", "l": "4", "z": "4", "L": "10", "Y": "40", "Z": "40",
        "n": "0.004", "N": "AAA", "t": 1001, "E": 100, "T": 100,
    }
    second = dict(first, l="6", z="10", Y="60", Z="100", n="0.006", t=1002, X="FILLED", E=101, T=101)
    manager._handle_execution_report(first)
    manager._handle_execution_report(first)  # reconnect replay; must deduplicate
    manager._handle_execution_report(second)
    event = manager.get_order_event(order_id=42)
    assert event is not None
    order = manager.event_as_rest_order(event)
    assert len(order["fills"]) == 2, order
    assert all(fill.get("time") for fill in order["fills"]), order
    accounting = summarize_order(order, side="BUY", base_asset="AAA")
    assert accounting.gross_base_qty == Decimal("10")
    assert accounting.base_commission_qty == Decimal("0.010")
    assert accounting.net_base_qty == Decimal("9.990")


def test_paper_wallet_restart_and_separation() -> None:
    with tempfile.TemporaryDirectory() as td:
        state = Path(td) / "paper" / "state.json"
        journal = Path(td) / "paper" / "journal.jsonl"
        engine = PaperEngine(state, journal, starting_usdc=Decimal("100"), fee_rate=Decimal("0.001"), slippage_pct=Decimal("0"))
        engine.buy(symbol="AAAUSDC", base_asset="AAA", market_price=Decimal("10"), spend_usdc=Decimal("50"), target_pct=Decimal("0.01"), stop_pct=Decimal("-0.02"), ts=1000)
        restarted = PaperEngine(state, journal, starting_usdc=Decimal("999"), fee_rate=Decimal("0.001"), slippage_pct=Decimal("0"))
        assert restarted.position is not None
        assert restarted.free_usdc == Decimal("50")
        closed = restarted.mark(Decimal("10.2"), ts=1100)
        assert closed and closed["reason"] == "paper_take_profit"
        assert restarted.position is None
        assert restarted.closed_trades == 1
        assert journal.exists() and len(journal.read_text(encoding="utf-8").splitlines()) >= 2


def _install_flask_stub_if_needed() -> None:
    try:
        __import__("flask")
        return
    except ModuleNotFoundError:
        pass

    module = types.ModuleType("flask")

    class FlaskStub:
        def __init__(self, *_args: Any, **_kwargs: Any) -> None:
            self.routes: Dict[str, Any] = {}

        def route(self, path: str, **_kwargs: Any):
            def decorator(func: Any) -> Any:
                self.routes[path] = func
                return func
            return decorator

        def after_request(self, func: Any) -> Any:
            self.after_request_func = func
            return func

        def run(self, *_args: Any, **_kwargs: Any) -> None:
            raise AssertionError("Flask server must not run in tests")

    module.__dict__["Flask"] = FlaskStub
    module.__dict__["jsonify"] = lambda value=None, **kwargs: value if value is not None else kwargs
    module.__dict__["render_template"] = lambda template, **_kwargs: template
    module.__dict__["render_template_string"] = lambda template, **_kwargs: template
    sys.modules["flask"] = module


def _import_app_safely():
    os.environ["BINANCE_TRADING_ENABLED"] = "0"
    os.environ["BOTAFIN_LIVE_CONFIRMATION"] = ""
    os.environ["BOTAFIN_PAPER_TRADING_ENABLED"] = "0"
    os.environ["BINANCE_API_KEY"] = ""
    os.environ["BINANCE_API_SECRET"] = ""
    os.environ["BOTAFIN_ASYNC_LOGGING"] = "0"
    _install_flask_stub_if_needed()
    import app  # type: ignore
    return app


def test_app_buy_to_protection_uses_net_inventory() -> None:
    app = _import_app_safely()
    app.ACTIVE_TRADE = app.ActiveTrade(status="BUYING", symbol="AAAUSDC", base_asset="AAA", scan_symbol="AAAUSDT")
    captured: Dict[str, Any] = {}

    def fake_build_sell_plan(symbol: str, qty: Decimal, buy_price: Decimal, target_pct: Decimal = app.TAKE_PROFIT_PCT):
        captured["plan_qty"] = qty
        return qty, Decimal("10.12")

    def fake_place_sell(symbol: str, base_asset: str, sell_qty: Decimal, target_price: Decimal, client_order_id: str | None = None):
        captured["submitted_qty"] = sell_qty
        return {"orderId": 2, "clientOrderId": client_order_id or "sell", "status": "NEW", "origQty": str(sell_qty), "price": str(target_price)}

    buy_response = {
        "symbol": "AAAUSDC", "orderId": 1, "clientOrderId": "buy1", "status": "FILLED", "transactTime": 1_700_000_000_000,
        "executedQty": "10", "cummulativeQuoteQty": "100",
        "fills": [{"price": "10", "qty": "10", "quoteQty": "100", "commission": "0.01", "commissionAsset": "AAA"}],
    }
    no_op = lambda *_args, **_kwargs: None
    with patched(
        app,
        get_asset_balance_detail=lambda _asset: (Decimal("9.99"), Decimal("0")),
        _build_sell_plan=fake_build_sell_plan,
        _place_limit_sell_order=fake_place_sell,
        save_runtime_state_locked=lambda *_args, **_kwargs: True,
        log_event=no_op,
        record_perf_metric=no_op,
    ):
        app.protect_position_after_buy_response("AAAUSDC", "AAA", buy_response)

    assert captured["plan_qty"] == Decimal("9.99"), captured
    assert captured["submitted_qty"] == Decimal("9.99"), captured
    assert_close(app.ACTIVE_TRADE.gross_buy_qty, "10")
    assert_close(app.ACTIVE_TRADE.net_buy_qty, "9.99")
    assert_close(app.ACTIVE_TRADE.available_base_qty, "9.99")
    assert_close(app.ACTIVE_TRADE.protected_qty, "9.99")
    assert app.ACTIVE_TRADE.status == "SELLING"
    assert app.ACTIVE_TRADE.protection_state == "PROTECTION_ACTIVE"


def test_app_buy_reconciliation_failure_remains_unprotected() -> None:
    app = _import_app_safely()
    app.ACTIVE_TRADE = app.ActiveTrade(status="BUYING", symbol="AAAUSDC", base_asset="AAA", scan_symbol="AAAUSDT")
    sell_called = {"value": False}

    def fail_if_sell(*_args: Any, **_kwargs: Any) -> Dict[str, Any]:
        sell_called["value"] = True
        raise AssertionError("SELL must not be submitted without reconciled inventory")

    buy_response = {
        "symbol": "AAAUSDC", "orderId": 1, "clientOrderId": "buy1", "status": "FILLED", "transactTime": 1_700_000_000_000,
        "executedQty": "10", "cummulativeQuoteQty": "100",
        "fills": [{"price": "10", "qty": "10", "quoteQty": "100", "commission": "0.01", "commissionAsset": "AAA"}],
    }
    no_op = lambda *_args, **_kwargs: None
    with patched(
        app,
        get_asset_balance_detail=lambda _asset: (Decimal("0"), Decimal("0")),
        _place_limit_sell_order=fail_if_sell,
        save_runtime_state_locked=lambda *_args, **_kwargs: True,
        log_event=no_op,
        record_perf_metric=no_op,
    ):
        app.protect_position_after_buy_response("AAAUSDC", "AAA", buy_response)

    assert sell_called["value"] is False
    assert app.ACTIVE_TRADE.status == "POSITION_UNPROTECTED"
    assert app.ACTIVE_TRADE.protection_state == "PROTECTION_FAILED"
    assert_close(app.ACTIVE_TRADE.net_buy_qty, "9.99")


def test_app_attach_partial_open_sell_tracks_remaining_protection() -> None:
    app = _import_app_safely()
    app.ACTIVE_TRADE = app.ActiveTrade(status="POSITION_UNPROTECTED", symbol="AAAUSDC", base_asset="AAA", available_base_qty=9.99)
    no_op = lambda *_args, **_kwargs: None
    with patched(app, save_runtime_state_locked=no_op, log_event=no_op):
        app.attach_open_sell_order_locked({
            "orderId": 22, "clientOrderId": "revsell_AAA", "status": "PARTIALLY_FILLED",
            "origQty": "9.99", "executedQty": "4", "price": "10.12",
        }, "test_attach")
    assert app.ACTIVE_TRADE.status == "SELLING"
    assert_close(app.ACTIVE_TRADE.buy_qty, "9.99")
    assert_close(app.ACTIVE_TRADE.protected_qty, "5.99")
    assert app.ACTIVE_TRADE.protection_state == "PROTECTION_RECONCILED"


def test_external_close_recovers_exact_account_trades() -> None:
    app = _import_app_safely()
    buy_order = {
        "executedQty": "10", "cummulativeQuoteQty": "100",
        "fills": [{"price": "10", "qty": "10", "quoteQty": "100", "commission": "0.01", "commissionAsset": "AAA", "time": 1_000_000}],
    }
    buy_accounting = summarize_order(buy_order, side="BUY", base_asset="AAA")
    app.ACTIVE_TRADE = app.ActiveTrade(
        status="POSITION_UNPROTECTED", symbol="AAAUSDC", base_asset="AAA", scan_symbol="AAAUSDT",
        buy_order_id=1, buy_ts=1000, buy_transact_time=1000, buy_price=10.0, buy_qty=9.99,
        buy_quote_qty=100.0, gross_buy_qty=10.0, net_buy_qty=9.99, available_base_qty=9.99,
        buy_base_commission=0.01, buy_fee_usdc=0.1, buy_fee_quality=buy_accounting.data_quality,
        buy_commission_json=json.dumps(buy_accounting.to_dict()),
    )
    trades = [
        {
            "symbol": "AAAUSDC", "id": 2, "orderId": 22, "isBuyer": False,
            "price": "11", "qty": "9.99", "quoteQty": "109.89",
            "commission": "0.10989", "commissionAsset": "USDC", "time": 1_100_000,
        }
    ]
    captured: Dict[str, Any] = {}
    no_op = lambda *_args, **_kwargs: None
    with patched(
        app,
        CREDENTIALS_READY=True,
        get_my_trades=lambda _symbol: trades,
        add_trade_history_row=lambda row: captured.setdefault("history", dict(row)),
        register_closed_trade_outcome_locked=no_op,
        append_trade_journal=no_op,
        _append_calibration_outcome=no_op,
        _start_post_sell_continuation_tracker_locked=no_op,
        _start_post_loss_recovery_tracker_locked=no_op,
        save_runtime_state_locked=no_op,
        log_event=no_op,
    ):
        app.finalize_active_trade_external(
            "test_external_exact",
            current_price=Decimal("11"),
            base_free=Decimal("0"),
            base_locked=Decimal("0"),
        )

    row = captured["history"]
    assert row["status"] == "CLOSED_MANUAL_OR_EXTERNAL_RECONCILED", row
    assert row["pnl_data_quality"] == "EXACT_FILLS", row
    assert row["pnl_estimated"] is False, row
    assert row["external_reconciliation_exact_fills"] is True
    assert_close(row["realized_net_pnl_usdc"], "9.78011")
    assert app.ACTIVE_TRADE.status == "IDLE"


def test_external_close_refuses_ambiguous_second_buy() -> None:
    app = _import_app_safely()
    snap = {
        "symbol": "AAAUSDC", "base_asset": "AAA", "buy_order_id": 1,
        "buy_ts": 1000, "buy_transact_time": 1000, "net_buy_qty": 9.99, "buy_qty": 9.99,
    }
    rows = [
        {"id": 1, "orderId": 1, "isBuyer": True, "price": "10", "qty": "10", "quoteQty": "100", "commission": "0.01", "commissionAsset": "AAA", "time": 1_000_000},
        {"id": 2, "orderId": 2, "isBuyer": True, "price": "10.2", "qty": "1", "quoteQty": "10.2", "commission": "0.001", "commissionAsset": "AAA", "time": 1_050_000},
        {"id": 3, "orderId": 3, "isBuyer": False, "price": "11", "qty": "9.99", "quoteQty": "109.89", "commission": "0.10989", "commissionAsset": "USDC", "time": 1_100_000},
    ]
    with patched(app, CREDENTIALS_READY=True, get_my_trades=lambda _symbol: rows):
        order, report = app._recover_external_sell_order_from_account_trades(snap, remaining_base_qty=Decimal("0"))
    assert order is None
    assert report["status"] == "ambiguous", report
    assert report["reason"] == "additional_buy_detected_after_recorded_entry", report


def test_app_finalize_uses_realized_fill_fees() -> None:
    app = _import_app_safely()
    buy_order = {
        "executedQty": "10", "cummulativeQuoteQty": "100",
        "fills": [{"price": "10", "qty": "10", "quoteQty": "100", "commission": "0.01", "commissionAsset": "AAA"}],
    }
    buy_accounting = summarize_order(buy_order, side="BUY", base_asset="AAA")
    app.ACTIVE_TRADE = app.ActiveTrade(
        status="SELLING", symbol="AAAUSDC", base_asset="AAA", scan_symbol="AAAUSDT",
        detect_ts=900, detect_price=9.8, buy_order_id=1, buy_ts=1000, buy_transact_time=1000,
        buy_price=10.0, buy_qty=9.99, buy_quote_qty=100.0, gross_buy_qty=10.0,
        net_buy_qty=9.99, available_base_qty=9.99, protected_qty=9.99,
        buy_base_commission=0.01, buy_fee_usdc=0.1, buy_fee_quality=buy_accounting.data_quality,
        buy_commission_json=json.dumps(buy_accounting.to_dict()), target_sell_price=10.12,
    )
    captured: Dict[str, Any] = {}

    def capture_history(row: Dict[str, Any]) -> None:
        captured["history"] = dict(row)

    no_op = lambda *_args, **_kwargs: None
    sell_order = {
        "symbol": "AAAUSDC", "orderId": 2, "clientOrderId": "sell1", "status": "FILLED", "updateTime": 1_100_000,
        "executedQty": "9.99", "cummulativeQuoteQty": "109.89",
        "fills": [{"price": "11", "qty": "9.99", "quoteQty": "109.89", "commission": "0.10989", "commissionAsset": "USDC"}],
    }
    with patched(
        app,
        add_trade_history_row=capture_history,
        register_closed_trade_outcome_locked=no_op,
        append_trade_journal=no_op,
        _append_calibration_outcome=no_op,
        _start_post_sell_continuation_tracker_locked=no_op,
        _start_post_loss_recovery_tracker_locked=no_op,
        save_runtime_state_locked=no_op,
        log_event=no_op,
    ):
        app.finalize_active_trade_from_order(sell_order)

    row = captured["history"]
    assert row["pnl_data_quality"] == "EXACT_FILLS", row
    assert row["pnl_estimated"] is False
    assert_close(row["realized_net_pnl_usdc"], "9.78011")
    assert_close(row["residual_base_qty"], "0")
    assert app.ACTIVE_TRADE.status == "IDLE"


def test_app_third_asset_fee_valuation_stays_degraded() -> None:
    app = _import_app_safely()
    resolver = lambda _asset, _ts=0: (Decimal("600"), "historical_1m_close_BNBUSDC")
    buy_accounting = summarize_order(
        {
            "executedQty": "10", "cummulativeQuoteQty": "100",
            "fills": [{"price": "10", "qty": "10", "quoteQty": "100", "commission": "0.0001", "commissionAsset": "BNB", "time": 1_000_000}],
        },
        side="BUY", base_asset="AAA", price_resolver=resolver,
    )
    snap = {
        "symbol": "AAAUSDC", "base_asset": "AAA", "buy_order_id": 1,
        "buy_price": 10.0, "buy_qty": 10.0, "buy_quote_qty": 100.0,
        "gross_buy_qty": 10.0, "net_buy_qty": 10.0,
        "buy_commission_json": json.dumps(buy_accounting.to_dict()),
    }
    sell_order = {
        "executedQty": "10", "cummulativeQuoteQty": "110",
        "fills": [{"price": "11", "qty": "10", "quoteQty": "110", "commission": "0.0001", "commissionAsset": "BNB", "time": 1_100_000}],
    }
    history = {"buy_quote_qty": 100.0, "sell_quote_qty": 110.0}
    no_op = lambda *_args, **_kwargs: None
    with patched(app, _commission_asset_usdc_price=resolver, log_event=no_op):
        app._apply_execution_accounting_to_history(history, snap, sell_order)
    assert history["pnl_data_quality"] == "EXACT_FILLS_ESTIMATED_THIRD_ASSET_FEE", history
    assert history["pnl_estimated"] is True
    assert history["fee_valuation_estimated"] is True
    assert history["accounting_degraded"] is True
    assert history["accounting_fallback"] is False
    artifact = build_calibration_artifact([history], min_total_samples=1)
    assert artifact["sample_count"] == 1, artifact
    assert abs(float(artifact["effective_sample_count"]) - 0.85) < 1e-9, artifact


def test_app_partial_fill_accounting_stays_degraded() -> None:
    app = _import_app_safely()
    buy_accounting = summarize_order(
        {
            "executedQty": "10", "cummulativeQuoteQty": "100",
            "fills": [{"price": "10", "qty": "10", "quoteQty": "100", "commission": "0.1", "commissionAsset": "USDC"}],
        },
        side="BUY", base_asset="AAA",
    )
    snap = {
        "symbol": "AAAUSDC", "base_asset": "AAA", "buy_order_id": 1,
        "buy_price": 10.0, "buy_qty": 10.0, "buy_quote_qty": 100.0,
        "gross_buy_qty": 10.0, "net_buy_qty": 10.0,
        "buy_commission_json": json.dumps(buy_accounting.to_dict()),
    }
    # Second fill deliberately lacks commissionAsset: aggregate cashflow is usable,
    # but fee completeness is not exact and must never train calibration.
    sell_order = {
        "executedQty": "10", "cummulativeQuoteQty": "110",
        "fills": [
            {"price": "11", "qty": "5", "quoteQty": "55", "commission": "0.055", "commissionAsset": "USDC"},
            {"price": "11", "qty": "5", "quoteQty": "55", "commission": "0.055", "commissionAsset": ""},
        ],
    }
    history = {"buy_quote_qty": 100.0, "sell_quote_qty": 110.0}
    no_op = lambda *_args, **_kwargs: None
    with patched(app, log_event=no_op):
        app._apply_execution_accounting_to_history(history, snap, sell_order)
    assert history["pnl_data_quality"] == "ESTIMATED_FALLBACK_MISSING_FILLS", history
    assert history["pnl_estimated"] is True
    assert history["accounting_degraded"] is True
    assert history["accounting_fallback"] is True
    assert history["learning_eligible"] is False
    assert build_calibration_artifact([history], min_total_samples=1)["sample_count"] == 0


def test_app_health_state_functions_safe_without_live() -> None:
    app = _import_app_safely()
    health = endpoint_json(app, "/api/health")
    state = endpoint_json(app, "/api/state")
    assert isinstance(health, dict)
    assert health.get("trading_enabled") is False
    calibration = health.get("expectancy_calibration")
    assert isinstance(calibration, dict)
    assert calibration.get("auto_live_mutation") is False
    assert isinstance(state, dict)
    assert state.get("paper") is None


def main() -> None:
    tests = [value for name, value in sorted(globals().items()) if name.startswith("test_") and callable(value)]
    for test in tests:
        test()
    app = sys.modules.get("app")
    if app is not None and hasattr(app, "coordinated_shutdown"):
        try:
            app.coordinated_shutdown("safety_integration_tests_complete")
        except Exception:
            pass
    print({"tekel_v8231_safety_integration_tests": "ok", "tests": len(tests)})


if __name__ == "__main__":
    main()
