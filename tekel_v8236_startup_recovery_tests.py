#!/usr/bin/env python3
from __future__ import annotations

from decimal import Decimal
from typing import Any

from tekel_v8232_execution_reliability_tests import app, noop, patched, reset


def test_startup_exchange_failure_keeps_live_gate_closed() -> None:
    reset()
    app.STARTUP_RECONCILED = False
    with patched(
        AUTO_TRADING_ENABLED=True,
        LIVE_POSITION_RECOVERY_ENABLED=True,
        get_open_orders=lambda *a, **k: (_ for _ in ()).throw(RuntimeError("network_down")),
        save_runtime_state_locked=lambda *a, **k: True,
        log_event=noop,
    ):
        app.reconcile_active_trade_on_startup()
        with app.STATE_LOCK:
            reason = app.trade_start_block_reason_locked()
    assert app.STARTUP_RECONCILED is False
    assert app.META["scan_paused"] is True
    assert reason == "startup_reconciliation_unconfirmed"
    assert "network_down" in app.STARTUP_RECONCILE_LAST_ERROR


def test_startup_reconciliation_retries_and_can_confirm_clean_account() -> None:
    reset()
    app.STARTUP_RECONCILED = False
    with patched(
        AUTO_TRADING_ENABLED=True,
        LIVE_POSITION_RECOVERY_ENABLED=True,
        get_open_orders=lambda *a, **k: (_ for _ in ()).throw(RuntimeError("temporary_outage")),
        save_runtime_state_locked=lambda *a, **k: True,
        log_event=noop,
    ):
        app.reconcile_active_trade_on_startup()
    assert app.STARTUP_RECONCILED is False

    app.STARTUP_RECONCILE_LAST_ATTEMPT_TS = 0.0
    with patched(
        AUTO_TRADING_ENABLED=True,
        LIVE_POSITION_RECOVERY_ENABLED=True,
        SYMBOL_PAIRS=[("AAA", "AAAUSDT", "AAAUSDC")],
        get_open_orders=lambda *a, **k: [],
        get_account_info=lambda: {"balances": [{"asset": "USDC", "free": "100", "locked": "0"}]},
        save_runtime_state_locked=lambda *a, **k: True,
        log_event=noop,
    ):
        app.reconcile_active_trade_on_startup()
    assert app.STARTUP_RECONCILED is True
    assert app.STARTUP_RECONCILE_LAST_ERROR == ""
    assert app.META["startup_reconcile_reason"] == "startup_reconciliation_confirmed"


def test_strict_startup_recovery_never_converts_api_failure_to_clean() -> None:
    reset()
    with patched(
        LIVE_POSITION_RECOVERY_ENABLED=True,
        get_open_orders=lambda *a, **k: (_ for _ in ()).throw(RuntimeError("open_orders_unavailable")),
        log_event=noop,
    ):
        try:
            app._recover_live_position_from_account_balances(
                "strict_test",
                strict_exchange_check=True,
            )
        except RuntimeError as exc:
            assert "startup_open_orders_lookup_failed" in str(exc)
        else:
            raise AssertionError("strict startup recovery must raise on exchange lookup failure")


def _partial_open_sell() -> dict[str, Any]:
    return {
        "symbol": "AAAUSDC",
        "side": "SELL",
        "orderId": 840,
        "clientOrderId": "revsell_AAA_1700000000",
        "status": "PARTIALLY_FILLED",
        "origQty": "10",
        "executedQty": "4",
        "cummulativeQuoteQty": "44",
        "price": "11",
        "updateTime": 1700000100000,
        "fills": [
            {
                "tradeId": 444,
                "price": "11",
                "qty": "4",
                "quoteQty": "44",
                "commission": "0",
                "commissionAsset": "USDC",
                "time": 1700000100000,
            }
        ],
    }


def _linked_buy() -> dict[str, Any]:
    return {
        "symbol": "AAAUSDC",
        "side": "BUY",
        "orderId": 740,
        "clientOrderId": "revbuy_AAA_1700000000",
        "status": "FILLED",
        "executedQty": "10",
        "cummulativeQuoteQty": "100",
        "transactTime": 1700000000000,
        "fills": [
            {
                "tradeId": 333,
                "price": "10",
                "qty": "10",
                "quoteQty": "100",
                "commission": "0",
                "commissionAsset": "USDC",
                "time": 1700000000000,
            }
        ],
    }


def test_partial_open_sell_recovers_exact_buy_and_cumulative_ledger() -> None:
    reset()
    sell = _partial_open_sell()
    account = {"balances": [{"asset": "AAA", "free": "0", "locked": "6"}]}
    with patched(
        LIVE_POSITION_RECOVERY_ENABLED=True,
        _recover_open_oco_trade_from_orders=lambda rows: False,
        get_account_info=lambda: account,
        query_order=lambda symbol, order_id=None, orig_client_order_id=None: _linked_buy(),
        get_ticker_price_decimal=lambda symbol: Decimal("10.8"),
        save_runtime_state_locked=lambda *a, **k: True,
        log_event=noop,
    ):
        handled = app._recover_live_position_from_account_balances("exact_partial_sell", open_orders=[sell])
    assert handled is True
    assert app.ACTIVE_TRADE.status == "SELL_PARTIAL"
    assert app.ACTIVE_TRADE.buy_price_estimated is False
    assert Decimal(str(app.ACTIVE_TRADE.buy_price)) == Decimal("10")
    assert Decimal(str(app.ACTIVE_TRADE.net_buy_qty)) == Decimal("10")
    assert Decimal(str(app.ACTIVE_TRADE.cumulative_sell_qty)) == Decimal("4")
    assert Decimal(str(app.ACTIVE_TRADE.residual_base_qty)) == Decimal("6")
    assert app.ACTIVE_TRADE.buy_order_id == 740
    assert app.ACTIVE_TRADE.accounting_data_quality == "EXACT_RECOVERED_ORDERS"


def test_estimated_recovery_cannot_drive_thesis_exit_or_runner_reprice() -> None:
    reset()
    sell = _partial_open_sell()
    sell["status"] = "NEW"
    sell["executedQty"] = "0"
    sell["cummulativeQuoteQty"] = "0"
    sell["fills"] = []
    account = {"balances": [{"asset": "AAA", "free": "0", "locked": "10"}]}
    with patched(
        LIVE_POSITION_RECOVERY_ENABLED=True,
        _recover_open_oco_trade_from_orders=lambda rows: False,
        get_account_info=lambda: account,
        query_order=lambda *a, **k: (_ for _ in ()).throw(RuntimeError("linked_buy_archived")),
        get_ticker_price_decimal=lambda symbol: Decimal("10.5"),
        save_runtime_state_locked=lambda *a, **k: True,
        log_event=noop,
    ):
        handled = app._recover_live_position_from_account_balances("estimated_sell", open_orders=[sell])
    assert handled is True
    assert app.ACTIVE_TRADE.status == "SELLING"
    assert app.ACTIVE_TRADE.buy_price_estimated is True
    assert app.ACTIVE_TRADE.accounting_data_quality.startswith("ESTIMATED")

    app.ACTIVE_TRADE.post_buy_thesis_health = "failed"
    app.ACTIVE_TRADE.sell_order_id = 840
    with patched(
        POST_BUY_THESIS_HEALTH_ENABLED=True,
        POST_BUY_THESIS_FAILURE_EXIT_ENABLED=True,
        PROFIT_EXTENSION_ENABLED=True,
        PROFIT_RUNNER_ENABLED=True,
        TP_RESCUE_ENABLED=True,
        get_market_snapshot=lambda *a, **k: (_ for _ in ()).throw(AssertionError("estimated recovery must stop before market repricing")),
    ):
        assert app.maybe_exit_on_post_buy_thesis_failure(sell) is False
        assert app.maybe_extend_profit_target(sell) is False



def test_exchange_pair_universe_can_recover_after_startup_failure() -> None:
    reset()
    with patched(
        get_exchange_pairs_usdt_and_usdc=lambda: ([('AAA', 'AAAUSDT', 'AAAUSDC')], {'AAAUSDC': {'symbol': 'AAAUSDC'}}),
        log_event=noop,
    ):
        app.SYMBOL_PAIRS = []
        app.EXCHANGE_SYMBOLS = {}
        assert app._refresh_exchange_pairs_for_startup_reconcile() is True
    assert app.SYMBOL_PAIRS == [('AAA', 'AAAUSDT', 'AAAUSDC')]
    assert 'AAAUSDC' in app.EXCHANGE_SYMBOLS
    assert app.META['startup_exchange_pairs_ready'] is True

def main() -> None:
    tests = [value for name, value in globals().items() if name.startswith("test_") and callable(value)]
    for test in tests:
        test()
    print({"tekel_v8236_startup_recovery_tests": "ok", "tests": len(tests)})


if __name__ == "__main__":
    main()
