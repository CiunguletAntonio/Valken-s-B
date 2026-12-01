#!/usr/bin/env python3
from __future__ import annotations

import json
import time
from decimal import Decimal
from typing import Any

from tekel_execution_accounting import summarize_order
from tekel_v8232_execution_reliability_tests import app, noop, patched, reset


def _active_sell_trade() -> Any:
    buy = summarize_order(
        {
            "executedQty": "10",
            "cummulativeQuoteQty": "100",
            "fills": [{"price": "10", "qty": "10", "quoteQty": "100", "commission": "0.01", "commissionAsset": "AAA", "time": 1_000_000}],
        },
        side="BUY",
        base_asset="AAA",
    )
    return app.ActiveTrade(
        status="SELLING",
        symbol="AAAUSDC",
        base_asset="AAA",
        scan_symbol="AAAUSDT",
        decision_trace_id="trace-aaa",
        detect_ts=900,
        detect_price=9.8,
        buy_order_id=11,
        buy_client_order_id="revbuy_AAA_1700000000",
        buy_ts=1000,
        buy_transact_time=1000,
        buy_price=10.0,
        buy_qty=9.99,
        buy_quote_qty=100.0,
        gross_buy_qty=10.0,
        net_buy_qty=9.99,
        available_base_qty=9.99,
        protected_qty=9.99,
        buy_base_commission=0.01,
        buy_fee_usdc=0.1,
        buy_fee_quality=buy.data_quality,
        buy_commission_json=json.dumps(buy.to_dict()),
        sell_order_id=22,
        sell_client_order_id="revsell_AAA_1700000000",
        target_sell_price=10.12,
    )


def _filled_sell() -> dict[str, Any]:
    return {
        "symbol": "AAAUSDC",
        "side": "SELL",
        "orderId": 22,
        "clientOrderId": "revsell_AAA_1700000000",
        "status": "FILLED",
        "origQty": "9.99",
        "executedQty": "9.99",
        "cummulativeQuoteQty": "109.89",
        "updateTime": 1_100_000,
        "fills": [{"tradeId": 2, "price": "11", "qty": "9.99", "quoteQty": "109.89", "commission": "0.10989", "commissionAsset": "USDC", "time": 1_100_000}],
    }


def test_startup_recorded_sell_rejects_manual_order() -> None:
    reset()
    snap = app.asdict(_active_sell_trade())
    order = {
        "symbol": "AAAUSDC", "side": "SELL", "orderId": 22,
        "clientOrderId": "manual-order", "status": "NEW",
        "origQty": "9.99", "executedQty": "0",
    }
    with patched(get_asset_balance_detail=lambda _asset: (Decimal("0"), Decimal("9.99"))):
        ok, reason, _detail = app._validate_recorded_open_sell_on_startup(order, snap)
    assert ok is False
    assert reason == "startup_recorded_sell_not_bot_owned"


def test_startup_recorded_sell_requires_inventory_match() -> None:
    reset()
    snap = app.asdict(_active_sell_trade())
    order = {
        "symbol": "AAAUSDC", "side": "SELL", "orderId": 22,
        "clientOrderId": "revsell_AAA_1700000000", "status": "NEW",
        "origQty": "9.99", "executedQty": "0",
    }
    with patched(get_asset_balance_detail=lambda _asset: (Decimal("0"), Decimal("5"))):
        ok, reason, detail = app._validate_recorded_open_sell_on_startup(order, snap)
    assert ok is False
    assert reason == "startup_recorded_sell_inventory_mismatch"
    assert detail["account_base_total"] == "5"


def test_startup_recorded_sell_accepts_owned_full_cover() -> None:
    reset()
    snap = app.asdict(_active_sell_trade())
    order = {
        "symbol": "AAAUSDC", "side": "SELL", "orderId": 22,
        "clientOrderId": "revsell_AAA_1700000000", "status": "NEW",
        "origQty": "9.99", "executedQty": "0",
    }
    with patched(get_asset_balance_detail=lambda _asset: (Decimal("0"), Decimal("9.99"))):
        ok, reason, _detail = app._validate_recorded_open_sell_on_startup(order, snap)
    assert ok is True
    assert reason == "startup_recorded_sell_validated"


def test_oco_recovery_uses_exact_buy_fill_fees() -> None:
    reset()
    target = {
        "symbol": "AAAUSDC", "side": "SELL", "orderId": 31,
        "clientOrderId": "ocotarget_AAA_1700000000", "status": "NEW",
        "orderListId": 99, "origQty": "9.99", "executedQty": "0", "price": "11",
    }
    floor = {
        "symbol": "AAAUSDC", "side": "SELL", "orderId": 32,
        "clientOrderId": "ocofloor_AAA_1700000000", "status": "NEW",
        "orderListId": 99, "origQty": "9.99", "executedQty": "0", "price": "9.5", "stopPrice": "9.6",
    }
    buy_order = {
        "symbol": "AAAUSDC", "side": "BUY", "orderId": 11,
        "clientOrderId": "revbuy_AAA_1700000000", "status": "FILLED",
        "executedQty": "10", "cummulativeQuoteQty": "100", "transactTime": 1_000_000,
        "fills": [{"tradeId": 1, "price": "10", "qty": "10", "quoteQty": "100", "commission": "0.01", "commissionAsset": "AAA", "time": 1_000_000}],
    }
    accounting = summarize_order(buy_order, side="BUY", base_asset="AAA")
    linked = {"found": True, "buy_client_order_id": "revbuy_AAA_1700000000", "order": buy_order, "accounting": accounting, "error": ""}
    with patched(
        _recover_linked_buy_accounting_for_sell=lambda *_a, **_k: linked,
        get_account_info=lambda: {"balances": [{"asset": "AAA", "free": "0", "locked": "9.99"}]},
        save_runtime_state_locked=lambda *_a, **_k: True,
        log_event=noop,
    ):
        assert app._recover_open_oco_trade_from_orders([target, floor]) is True
    assert app.ACTIVE_TRADE.accounting_data_quality == "EXACT_FILLS"
    assert Decimal(str(app.ACTIVE_TRADE.buy_base_commission)) == Decimal("0.01")
    assert app.ACTIVE_TRADE.buy_fee_quality == "EXACT_FILLS"
    assert json.loads(app.ACTIVE_TRADE.buy_commission_json)["fill_count"] == 1


def test_oco_recovery_never_labels_unvalued_third_asset_fee_exact() -> None:
    reset()
    target = {"symbol": "AAAUSDC", "side": "SELL", "orderId": 31, "clientOrderId": "ocotarget_AAA_1700000000", "status": "NEW", "orderListId": 99, "origQty": "10", "executedQty": "0", "price": "11"}
    floor = {"symbol": "AAAUSDC", "side": "SELL", "orderId": 32, "clientOrderId": "ocofloor_AAA_1700000000", "status": "NEW", "orderListId": 99, "origQty": "10", "executedQty": "0", "price": "9.5", "stopPrice": "9.6"}
    buy_order = {"symbol": "AAAUSDC", "side": "BUY", "orderId": 11, "clientOrderId": "revbuy_AAA_1700000000", "status": "FILLED", "executedQty": "10", "cummulativeQuoteQty": "100", "fills": [{"price": "10", "qty": "10", "quoteQty": "100", "commission": "0.0001", "commissionAsset": "BNB", "time": 1_000_000}]}
    accounting = summarize_order(buy_order, side="BUY", base_asset="AAA", price_resolver=lambda *_a, **_k: (Decimal("0"), "unvalued"))
    linked = {"found": True, "buy_client_order_id": "revbuy_AAA_1700000000", "order": buy_order, "accounting": accounting, "error": ""}
    with patched(_recover_linked_buy_accounting_for_sell=lambda *_a, **_k: linked, get_account_info=lambda: {"balances": [{"asset": "AAA", "free": "0", "locked": "10"}]}, save_runtime_state_locked=lambda *_a, **_k: True, log_event=noop):
        assert app._recover_open_oco_trade_from_orders([target, floor]) is True
    assert app.ACTIVE_TRADE.accounting_data_quality == "EXACT_FILLS_UNVALUED_THIRD_ASSET_FEE"
    assert app.ACTIVE_TRADE.buy_fee_quality == "EXACT_FILLS_UNVALUED_THIRD_ASSET_FEE"
    assert app.ACTIVE_TRADE.buy_price == 10
    assert app.ACTIVE_TRADE.buy_price_estimated is False


def test_close_persistence_failure_rolls_back_all_side_effects() -> None:
    reset()
    app.ACTIVE_TRADE = _active_sell_trade()
    app.TRADE_HISTORY.clear()
    app.CONSECUTIVE_LOSSES = 2
    journal_calls: list[str] = []
    calibration_calls: list[str] = []
    with patched(
        save_runtime_state_locked=lambda *_a, **_k: False,
        append_trade_journal=lambda row: journal_calls.append(str(row.get("close_id"))),
        _append_calibration_outcome=lambda row: calibration_calls.append(str(row.get("close_id"))),
        log_event=noop,
    ):
        app.finalize_active_trade_from_order(_filled_sell())
    assert app.ACTIVE_TRADE.status == "SELLING"
    assert app.ACTIVE_TRADE.symbol == "AAAUSDC"
    assert app.TRADE_HISTORY == []
    assert app.CONSECUTIVE_LOSSES == 2
    assert journal_calls == []
    assert calibration_calls == []
    assert app.STATE_RECOVERY_REQUIRED is True


def test_successful_close_commits_once_with_stable_id() -> None:
    reset()
    app.ACTIVE_TRADE = _active_sell_trade()
    journal_calls: list[str] = []
    calibration_calls: list[str] = []
    with patched(
        save_runtime_state_locked=lambda *_a, **_k: True,
        append_trade_journal=lambda row: journal_calls.append(str(row.get("close_id"))),
        _append_calibration_outcome=lambda row: calibration_calls.append(str(row.get("close_id"))),
        log_event=noop,
    ):
        app.finalize_active_trade_from_order(_filled_sell())
    assert app.ACTIVE_TRADE.status == "IDLE"
    assert len(app.TRADE_HISTORY) == 1
    assert app.TRADE_HISTORY[0]["close_id"]
    assert journal_calls == [app.TRADE_HISTORY[0]["close_id"]]
    assert calibration_calls == journal_calls


def test_fixed_98_allocation_is_independent_from_emergency_stop() -> None:
    reset()
    candidate = {
        "trade_path_profile": {"expected_mae_p50_pct": 0.008, "classification": app.PATH_DIRECT},
        "net_expectancy_profile": {"net_expectancy_pct": 0.02},
        "data_quality_profile": {"state": app.DATA_HEALTHY},
        "playbook_performance_profile": {"status": "NORMAL"},
    }
    profile = app._candidate_allocation_profile(candidate, Decimal("1000"))
    assert Decimal(profile["spend_quote_decimal"]) == Decimal("980.00")
    assert profile["mode"] == "FIXED_98_PCT_FREE_USDC"
    assert profile["risk_cap_quote"] is None
    assert app.EMERGENCY_POSITION_STOP_ENABLED is True
    assert app.EMERGENCY_POSITION_STOP_PCT < 0


def test_emergency_loss_circuit_breaker_triggers_only_after_age() -> None:
    reset()
    trade = _active_sell_trade()
    trade.buy_ts = time.time() - 120
    trade.buy_transact_time = trade.buy_ts
    app.ACTIVE_TRADE = trade
    calls: list[tuple[Any, ...]] = []
    with patched(
        EMERGENCY_POSITION_STOP_ENABLED=True,
        EMERGENCY_POSITION_STOP_PCT=Decimal("-0.04"),
        EMERGENCY_POSITION_STOP_MIN_AGE_SEC=30,
        get_ticker_price_decimal=lambda *_a, **_k: Decimal("9.50"),
        exit_active_trade_with_market_sell=lambda *a, **k: calls.append(a) or True,
        log_event=noop,
    ):
        assert app.maybe_exit_on_emergency_position_loss({"status": "NEW"}) is True
    assert len(calls) == 1

    trade = _active_sell_trade()
    trade.buy_ts = time.time() - 5
    trade.buy_transact_time = trade.buy_ts
    app.ACTIVE_TRADE = trade
    calls.clear()
    with patched(
        EMERGENCY_POSITION_STOP_ENABLED=True,
        EMERGENCY_POSITION_STOP_PCT=Decimal("-0.04"),
        EMERGENCY_POSITION_STOP_MIN_AGE_SEC=30,
        get_ticker_price_decimal=lambda *_a, **_k: Decimal("9.50"),
        exit_active_trade_with_market_sell=lambda *a, **k: calls.append(a) or True,
        log_event=noop,
    ):
        assert app.maybe_exit_on_emergency_position_loss({"status": "NEW"}) is False
    assert calls == []



def test_close_effect_outbox_survives_journal_failure_and_retries() -> None:
    reset()
    app.CLOSE_EFFECTS_OUTBOX.clear()
    app.ACTIVE_TRADE = _active_sell_trade()
    calibration_calls: list[str] = []
    with patched(
        save_runtime_state_locked=lambda *_a, **_k: True,
        append_trade_journal=lambda _row: False,
        _append_calibration_outcome=lambda row: calibration_calls.append(str(row.get("close_id"))) or {"ledger_persisted": True},
        log_event=noop,
    ):
        app.finalize_active_trade_from_order(_filled_sell())
    assert app.ACTIVE_TRADE.status == "IDLE"
    assert len(app.CLOSE_EFFECTS_OUTBOX) == 1
    assert calibration_calls == []

    delivered: list[str] = []
    with patched(
        save_runtime_state_locked=lambda *_a, **_k: True,
        append_trade_journal=lambda row: delivered.append(str(row.get("close_id"))) or True,
        _append_calibration_outcome=lambda row: {"close_id": row.get("close_id"), "ledger_persisted": True},
        log_event=noop,
    ):
        assert app.flush_close_effects_outbox_once() == 1
    assert app.CLOSE_EFFECTS_OUTBOX == {}
    assert delivered and delivered[0] == app.TRADE_HISTORY[0]["close_id"]


def test_close_effect_outbox_clear_failure_keeps_pending_row() -> None:
    reset()
    app.CLOSE_EFFECTS_OUTBOX.clear()
    app.CLOSE_EFFECTS_OUTBOX["close-1"] = {"close_id": "close-1", "trade_symbol": "AAAUSDC"}
    with patched(
        save_runtime_state_locked=lambda *_a, **_k: False,
        append_trade_journal=lambda _row: True,
        _append_calibration_outcome=lambda _row: {"ledger_persisted": True},
        log_event=noop,
    ):
        assert app.flush_close_effects_outbox_once() == 0
    assert "close-1" in app.CLOSE_EFFECTS_OUTBOX


def test_pending_close_outbox_blocks_new_trade() -> None:
    reset()
    app.CLOSE_EFFECTS_OUTBOX.clear()
    app.CLOSE_EFFECTS_OUTBOX["pending-close"] = {"close_id": "pending-close"}
    with app.STATE_LOCK:
        assert app.trade_start_block_reason_locked() == "close_effects_outbox_pending"
    app.CLOSE_EFFECTS_OUTBOX.clear()

def main() -> None:
    tests = [value for name, value in sorted(globals().items()) if name.startswith("test_") and callable(value)]
    for test in tests:
        test()
    print({"tekel_v8237_finalization_ownership_risk_tests": "ok", "tests": len(tests)})


if __name__ == "__main__":
    main()
