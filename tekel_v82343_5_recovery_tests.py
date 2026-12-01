#!/usr/bin/env python3
"""Regression cases from the 43.4 NEAR restart incident."""
from __future__ import annotations

from decimal import Decimal
import json
from pathlib import Path
import tempfile
import time
from typing import Any

from tekel_state_schema import CURRENT_SCHEMA_VERSION, migrate_state_payload, validate_runtime_state_payload
from tekel_v8232_execution_reliability_tests import app, noop, patched, reset


def _never(*_args: Any, **_kwargs: Any) -> Any:
    raise AssertionError("unexpected exchange mutation or fallback")


def _near_trade(score: int = -4) -> Any:
    return app.ActiveTrade(
        status="SELLING", symbol="NEARUSDC", base_asset="NEAR",
        buy_order_id=601420218, buy_client_order_id="revbuy_NEAR_1794180443217",
        buy_ts=1794180443.786, buy_price=3.675, buy_qty=4.9,
        buy_quote_qty=18.0075, net_buy_qty=4.9, protected_qty=4.9,
        sell_order_id=601420222, sell_client_order_id="revsell_NEAR_1794180443217",
        target_sell_price=3.749, staged_runner_score=score,
    )


def _order(side: str, *, partial: bool = False) -> dict[str, Any]:
    if side == "BUY":
        return {
            "symbol": "NEARUSDC", "side": "BUY", "status": "FILLED",
            "orderId": 601420218, "clientOrderId": "revbuy_NEAR_1794180443217",
            "executedQty": "4.9", "cummulativeQuoteQty": "18.0075",
        }
    return {
        "symbol": "NEARUSDC", "side": "SELL", "type": "LIMIT", "orderListId": -1,
        "status": "PARTIALLY_FILLED" if partial else "NEW",
        "orderId": 601420222, "clientOrderId": "revsell_NEAR_1794180443217",
        "origQty": "4.9", "executedQty": "1.0" if partial else "0",
        "cummulativeQuoteQty": "3.749" if partial else "0", "price": "3.749",
    }


def _fill(side: str) -> dict[str, Any]:
    order = _order(side, partial=True)
    return {
        "symbol": order["symbol"], "orderId": order["orderId"], "id": order["orderId"] + 10,
        "isBuyer": side == "BUY", "qty": order["executedQty"],
        "price": "3.675" if side == "BUY" else "3.749",
        "quoteQty": order["cummulativeQuoteQty"], "commission": "0.000018",
        "commissionAsset": "BNB", "time": 1794180443786,
    }


def _my_trades(_symbol: str, order_id: int) -> list[dict[str, Any]]:
    return [_fill("BUY" if order_id == 601420218 else "SELL")]


def _test_payload() -> dict[str, Any]:
    return {"schema_version": CURRENT_SCHEMA_VERSION, "active_trade": {"status": "IDLE"}}


def test_signed_runner_score_is_strict_without_relaxing_other_counters() -> None:
    for score in (-4, -2, 0, 9):
        payload = _test_payload()
        payload["active_trade"]["staged_runner_score"] = score
        loaded, _ = migrate_state_payload(payload)
        validate_runtime_state_payload(loaded)
    for field, invalid in (
        ("staged_runner_score", -2.5),
        ("staged_runner_score", False),
        ("staged_runner_score", float("nan")),
        ("staged_runner_score", "-2"),
        ("sell_order_id", -2),
    ):
        payload = _test_payload()
        payload["active_trade"][field] = invalid
        try:
            validate_runtime_state_payload(payload)
        except ValueError as exc:
            assert f"active_trade.{field}" in str(exc)
        else:
            raise AssertionError(f"invalid {field} accepted")


def test_restart_roundtrip_preserves_position_and_financial_memory() -> None:
    reset()
    future = time.time() + 3600
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / "state.json"
        with patched(
            STATE_FILE=path, STATE_TMP_FILE=Path(directory) / "tmp", STATE_REJECTED_FILE=None,
            ACTIVE_TRADE=_near_trade(), TRADE_HISTORY=[{"close_id": "older"}],
            DAILY_RISK_DAY_KEY=time.strftime("%Y-%m-%d", time.gmtime()),
            DAILY_RISK_CLOSED_TRADES=2, DAILY_RISK_LOSING_TRADES=2,
            DAILY_RISK_REALIZED_PNL_PCT=-0.08357, GLOBAL_RISK_STOP_UNTIL_TS=future,
            EQUITY_HIGH_WATERMARK_USDC=25.09, flush_close_effects_outbox_once=noop, log_event=noop,
        ):
            with app.STATE_LOCK:
                assert app.save_runtime_state_locked("test_near_score_negative")
            app.ACTIVE_TRADE = app.ActiveTrade()
            app.TRADE_HISTORY = []
            app.GLOBAL_RISK_STOP_UNTIL_TS = 0.0
            app.EQUITY_HIGH_WATERMARK_USDC = 0.0
            app.load_runtime_state_from_disk()
            assert app.ACTIVE_TRADE.staged_runner_score == -4
            assert app.ACTIVE_TRADE.buy_order_id == 601420218
            assert app.ACTIVE_TRADE.buy_ts == 1794180443.786
            assert app.TRADE_HISTORY == [{"close_id": "older"}]
            assert app.DAILY_RISK_REALIZED_PNL_PCT == -0.08357
            assert app.GLOBAL_RISK_STOP_UNTIL_TS == future
            assert app.EQUITY_HIGH_WATERMARK_USDC == 25.09


def test_invalid_write_preserves_previous_snapshot() -> None:
    reset()
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / "state.json"
        with patched(
            STATE_FILE=path, STATE_TMP_FILE=Path(directory) / "tmp", STATE_REJECTED_FILE=None,
            ACTIVE_TRADE=_near_trade(-2), log_event=noop,
        ):
            with app.STATE_LOCK:
                assert app.save_runtime_state_locked("valid")
                previous = path.read_bytes()
                app.ACTIVE_TRADE.sell_order_id = -1
                assert not app.save_runtime_state_locked("invalid")
            assert path.read_bytes() == previous
            assert app.STATE_PERSISTENCE_HEALTHY is False
            assert app.STATE_RECOVERY_REQUIRED is True


def test_rejected_read_preserves_raw_state_and_blocks_startup_actions() -> None:
    reset()
    payload = _test_payload()
    payload["active_trade"] = None
    payload["trade_history"] = [{"close_id": "financial-evidence"}]
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / "state.json"
        previous = json.dumps(payload).encode()
        path.write_bytes(previous)
        with patched(
            STATE_FILE=path, STATE_TMP_FILE=Path(directory) / "tmp", STATE_REJECTED_FILE=None,
            STARTUP_RECONCILED=False, AUTO_TRADING_ENABLED=True,
            _reconcile_active_trade_on_startup_impl=_never, log_event=noop, log_event_delta=noop,
        ):
            app.load_runtime_state_from_disk()
            app.reconcile_active_trade_on_startup()
            assert app.ACTIVE_TRADE.status == "STATE_RECOVERY_REQUIRED"
            assert app.STARTUP_RECONCILED is False
            assert "runtime_state_rejected" in app.STARTUP_RECONCILE_LAST_ERROR
            assert not app.persist_runtime_state("recovery_placeholder")
            assert path.read_bytes() == previous


def test_startup_recovers_proven_near_lot_with_free_dust() -> None:
    for partial in (False, True):
        reset()
        buy, sell = _order("BUY"), _order("SELL", partial=partial)
        remaining = Decimal("3.9" if partial else "4.9")
        with patched(
            ACTIVE_TRADE=_near_trade(), STATE_REJECTED_FILE=None, AUTO_TRADING_ENABLED=True,
            STARTUP_RECONCILED=False, query_order=lambda _symbol, order_id: buy if order_id == buy["orderId"] else sell,
            get_my_trades=_my_trades, get_asset_balance_detail=lambda _asset: (Decimal("0.095725"), remaining),
            _reconcile_persisted_symbol_absent_from_exchange_universe=lambda _snap: False,
            _dust_threshold_for_symbol=lambda _symbol: Decimal("0.1"),
            save_runtime_state_locked=lambda *_args: True, log_event=noop, log_event_delta=noop,
            cancel_order=_never, _recover_live_position_from_account_balances=_never,
        ):
            app.reconcile_active_trade_on_startup()
            assert app.STARTUP_RECONCILED
            assert app.ACTIVE_TRADE.status == ("SELL_PARTIAL" if partial else "SELLING")
            assert app.ACTIVE_TRADE.buy_qty == 4.9
            assert app.ACTIVE_TRADE.buy_ts == 1794180443.786
            assert app.ACTIVE_TRADE.cumulative_sell_qty == (1.0 if partial else 0.0)
            if partial:
                fills = json.loads(app.ACTIVE_TRADE.sell_execution_ledger_json)
                assert fills[0]["tradeId"] == _fill("SELL")["id"]
                assert app.ACTIVE_TRADE.protected_qty == 3.9
                assert app.ACTIVE_TRADE.residual_base_qty == 3.9


def test_startup_dust_exception_rejects_unknown_or_unproven_inventory() -> None:
    reset()
    sell = _order("SELL")
    good_buy = _order("BUY")
    good_fill = _fill("BUY")
    for free, locked, buy, fills in (
        ("0.100", "4.9", good_buy, [good_fill]),
        ("0.095725", "4.8", good_buy, [good_fill]),
        ("0.095725", "4.9", {**good_buy, "clientOrderId": "manual"}, [good_fill]),
        ("0.095725", "4.9", good_buy, [{**good_fill, "orderId": 1}]),
        ("0.095725", "4.9", good_buy, [{**good_fill, "qty": "4.8"}]),
        ("0.095725", "4.9", good_buy, [{**good_fill, "quoteQty": "17.8"}]),
        ("0.095725", "4.9", good_buy, [good_fill, good_fill]),
        ("0.095725", "4.9", good_buy, []),
    ):
        with patched(
            query_order=lambda *_args: buy, get_my_trades=lambda *_args: fills,
            get_asset_balance_detail=lambda _asset: (Decimal(free), Decimal(locked)),
            _dust_threshold_for_symbol=lambda _symbol: Decimal("0.1"),
        ):
            ok, reason, _ = app._validate_recorded_open_sell_on_startup(sell, app.asdict(_near_trade()))
        assert not ok
        assert reason == "startup_recorded_sell_inventory_mismatch"


def test_startup_filled_near_is_finalized_once_with_its_recorded_sell_id() -> None:
    reset()
    order = {
        **_order("SELL"), "status": "FILLED", "executedQty": "4.9",
        "cummulativeQuoteQty": "18.3701", "updateTime": 1794180480000,
        "fills": [{
            "tradeId": 601420232, "price": "3.749", "qty": "4.9",
            "quoteQty": "18.3701", "commission": "0.01", "commissionAsset": "USDC",
            "time": 1794180480000,
        }],
    }
    with patched(
        ACTIVE_TRADE=_near_trade(), AUTO_TRADING_ENABLED=True, STARTUP_RECONCILED=False,
        query_order=lambda *_args: order, _recover_live_position_from_account_balances=_never,
        _reconcile_persisted_symbol_absent_from_exchange_universe=lambda _snap: False,
        save_runtime_state_locked=lambda *_args: True, flush_close_effects_outbox_once=noop,
        log_event=noop, log_event_delta=noop, cancel_order=_never,
    ):
        app.reconcile_active_trade_on_startup()
        app.reconcile_active_trade_on_startup()
        assert app.STARTUP_RECONCILED
        assert app.ACTIVE_TRADE.status == "IDLE"
        assert len(app.TRADE_HISTORY) == 1
        assert app.TRADE_HISTORY[0]["sell_qty"] == 4.9
        assert app.TRADE_HISTORY[0]["sell_quote_qty"] == 18.3701


def test_startup_filled_sell_identity_mismatch_keeps_position_and_history() -> None:
    reset()
    order = {**_order("SELL"), "status": "FILLED", "orderId": 601420999}
    with patched(
        ACTIVE_TRADE=_near_trade(), TRADE_HISTORY=[{"close_id": "older"}],
        AUTO_TRADING_ENABLED=True, STARTUP_RECONCILED=False,
        query_order=lambda *_args: order, finalize_active_trade_from_order=_never,
        _recover_live_position_from_account_balances=_never,
        _reconcile_persisted_symbol_absent_from_exchange_universe=lambda _snap: False,
        save_runtime_state_locked=lambda *_args: True, log_event=noop, log_event_delta=noop,
    ):
        app.reconcile_active_trade_on_startup()
        assert not app.STARTUP_RECONCILED
        assert app.ACTIVE_TRADE.status == "STATE_RECOVERY_REQUIRED"
        assert app.ACTIVE_TRADE.sell_order_id == 601420222
        assert app.TRADE_HISTORY == [{"close_id": "older"}]


def test_previously_truncated_recovery_snapshot_stays_blocked_even_if_dust_disappears() -> None:
    reset()
    position = _near_trade()
    position.status = "STATE_RECOVERY_REQUIRED"
    position.execution_uncertainty_reason = "startup_recorded_sell_inventory_mismatch"
    position.recovered_position = True
    position.buy_price_estimated = True
    position.buy_price = 0.0
    with patched(
        ACTIVE_TRADE=position, STARTUP_RECONCILED=False, STATE_REJECTED_FILE=None,
        AUTO_TRADING_ENABLED=True, query_order=_never,
        _recover_live_position_from_account_balances=_never, log_event=noop, log_event_delta=noop,
    ):
        app.reconcile_active_trade_on_startup()
        assert not app.STARTUP_RECONCILED
        assert app.ACTIVE_TRADE.sell_order_id == 601420222
        assert app.STARTUP_RECONCILE_LAST_ERROR == "startup_recovery_snapshot_financial_context_missing"
