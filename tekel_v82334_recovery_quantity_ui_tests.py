#!/usr/bin/env python3
from __future__ import annotations

import json
from decimal import Decimal
from pathlib import Path

from tekel_v8232_execution_reliability_tests import app, noop, patched, reset

ROOT = Path(__file__).resolve().parent


def test_terminal_close_clears_orphan_recovery_lock() -> None:
    reset()
    app.ACTIVE_TRADE = app.ActiveTrade(
        status="STATE_RECOVERY_REQUIRED",
        symbol="AAAUSDC",
        base_asset="AAA",
        buy_price=10.0,
        buy_qty=10.0,
        net_buy_qty=10.0,
        gross_buy_qty=10.0,
        quantity_reconciliation_required=True,
        execution_uncertainty_reason="oco_triggered_floor_inventory_mismatch",
    )
    app.STATE_RECOVERY_REQUIRED = True
    app.STATE_RECOVERY_REASON = "oco_triggered_floor_inventory_mismatch"
    app.META["state_recovery_required"] = True
    app.META["state_recovery_reason"] = app.STATE_RECOVERY_REASON
    app.META["scan_paused"] = True
    snap = app.asdict(app.ACTIVE_TRADE)
    history = {
        "symbol": "AAA",
        "trade_symbol": "AAAUSDC",
        "buy_price": 10.0,
        "sell_price": 10.1,
        "pnl_net_pct": 0.008,
        "sell_ts": 1700000000.0,
        "status": "CLOSED",
    }
    with patched(
        register_closed_trade_outcome_locked=noop,
        _start_post_sell_continuation_tracker_locked=noop,
        _start_post_loss_recovery_tracker_locked=noop,
        save_runtime_state_locked=lambda _reason: True,
        log_event=noop,
    ):
        assert app._commit_closed_trade_state_locked(history, snap, "trade_finalized") is True
    assert app.ACTIVE_TRADE.status == "IDLE"
    assert app.STATE_RECOVERY_REQUIRED is False
    assert app.STATE_RECOVERY_REASON == ""
    assert app.META["scan_paused"] is False
    assert app.META["trade_start_block_reason"] == ""
    assert app.META["state_recovery_required"] is False
    assert app.META["last_terminal_close_cleared_recovery_reason"] == "oco_triggered_floor_inventory_mismatch"


def test_terminal_close_persistence_failure_rearms_fail_closed_state() -> None:
    reset()
    app.ACTIVE_TRADE = app.ActiveTrade(status="SELLING", symbol="AAAUSDC", base_asset="AAA", buy_price=10.0, buy_qty=10.0)
    snap = app.asdict(app.ACTIVE_TRADE)
    history = {"symbol":"AAA","trade_symbol":"AAAUSDC","buy_price":10.0,"sell_price":10.1,"sell_ts":1700000000.0,"status":"CLOSED"}
    def fail_save(_reason: str) -> bool:
        app.STATE_RECOVERY_REASON = "state_persist_failed:test"
        return False
    with patched(
        register_closed_trade_outcome_locked=noop,
        _start_post_sell_continuation_tracker_locked=noop,
        _start_post_loss_recovery_tracker_locked=noop,
        save_runtime_state_locked=fail_save,
        log_event=noop,
    ):
        assert app._commit_closed_trade_state_locked(history, snap, "trade_finalized") is False
    assert app.STATE_RECOVERY_REQUIRED is True
    assert app.STATE_RECOVERY_REASON.startswith("state_persist_failed:")
    assert app.META["scan_paused"] is True


def test_bounded_third_asset_cost_basis_accepts_lot_size_managed_quantity() -> None:
    reset()
    accounting = {
        "side":"BUY", "base_asset":"AAA", "quote_asset":"USDC",
        "fill_count":1, "quote_qty":"26.4757278", "avg_price":"4.648",
        "gross_base_qty":"5.695725", "net_base_qty":"5.695725",
        "data_quality":"EXACT_FILLS_ESTIMATED_THIRD_ASSET_FEE",
        "total_commission_usdc":"0.0264757",
        "third_asset_commission_usdc":"0.0264757",
        "commissions":[{
            "asset":"BNB", "amount":"0.0001", "usdc_value":"0.0264757",
            "valuation_source":"historical_1m_close_BNBUSDC"
        }],
    }
    snap = {
        "base_asset":"AAA", "buy_price":4.648, "buy_quote_qty":26.4757278,
        "gross_buy_qty":5.695725, "net_buy_qty":5.695725,
        "buy_qty":5.6, "protected_qty":5.6,
        "buy_fee_usdc":0.0264757,
        "buy_fee_quality":"EXACT_FILLS_ESTIMATED_THIRD_ASSET_FEE",
        "accounting_data_quality":"EXACT_FILLS_ESTIMATED_THIRD_ASSET_FEE",
        "buy_commission_json":json.dumps(accounting),
        "buy_price_estimated":False,
    }
    profile = app._staged_runner_cost_basis_profile(snap)
    assert profile["eligible"] is True, profile


def test_cost_basis_rejects_managed_quantity_above_exact_inventory() -> None:
    reset()
    accounting = {
        "side":"BUY", "base_asset":"AAA", "quote_asset":"USDC",
        "fill_count":1, "quote_qty":"10", "avg_price":"1",
        "gross_base_qty":"10", "net_base_qty":"10",
        "data_quality":"EXACT_FILLS_ESTIMATED_THIRD_ASSET_FEE",
        "total_commission_usdc":"0.01", "third_asset_commission_usdc":"0.01",
        "commissions":[{"asset":"BNB","amount":"0.0001","usdc_value":"0.01","valuation_source":"historical_1m_close_BNBUSDC"}],
    }
    snap={"base_asset":"AAA","buy_price":1,"buy_quote_qty":10,"gross_buy_qty":10,"net_buy_qty":10,"buy_qty":10.1,"protected_qty":10.1,"buy_fee_usdc":0.01,"buy_fee_quality":"EXACT_FILLS_ESTIMATED_THIRD_ASSET_FEE","accounting_data_quality":"EXACT_FILLS_ESTIMATED_THIRD_ASSET_FEE","buy_commission_json":json.dumps(accounting),"buy_price_estimated":False}
    profile=app._staged_runner_cost_basis_profile(snap)
    assert profile["eligible"] is False
    assert profile["reason"] == "managed_buy_qty_exceeds_exact_net_inventory"


def test_managed_position_ui_displays_canonical_buy_price() -> None:
    html=(ROOT / "templates" / "index.html").read_text(encoding="utf-8")
    assert "Preț cumpărare" in html
    assert 'buy > 0 ? fmtPrice(buy) + " USDC"' in html
    assert "const buy = finiteNumber(active.buy_price, 0);" in html


def test_recovery_lifecycle_emits_canonical_arm_and_clear_events() -> None:
    reset()
    events = []
    app.ACTIVE_TRADE = app.ActiveTrade(
        status="SELLING",
        symbol="AAAUSDC",
        base_asset="AAA",
        buy_price=10.0,
        buy_qty=10.0,
        net_buy_qty=10.0,
        sell_order_id=123,
        oco_order_list_id=456,
        oco_target_order_id=457,
        oco_floor_order_id=458,
    )
    with patched(log_event=lambda level, event, **fields: events.append((level, event, fields))):
        app.set_state_recovery_required_locked("test_inventory_uncertain")
        app.clear_state_recovery_locked("test_exchange_reconciled")
    assert [event for _, event, _ in events] == ["state_recovery_armed", "state_recovery_cleared"]
    arm = events[0][2]
    clear = events[1][2]
    assert arm["reason"] == "test_inventory_uncertain"
    assert arm["symbol"] == "AAAUSDC"
    assert arm["oco_floor_order_id"] == 458
    assert clear["previous_reason"] == "test_inventory_uncertain"
    assert clear["clear_reason"] == "test_exchange_reconciled"
    assert clear["duration_sec"] >= 0


def test_idle_recovery_lock_is_loud_but_not_bypassed() -> None:
    reset()
    events = []
    app.AUTO_TRADING_ENABLED = False
    app.ACTIVE_TRADE = app.ActiveTrade(status="IDLE")
    app.STATE_RECOVERY_REQUIRED = True
    app.STATE_RECOVERY_REASON = "unexpected_orphan_lock"
    app.META["state_recovery_armed_ts"] = app.time.time() - 5.0
    app.META["state_recovery_orphan_last_log_ts"] = 0.0
    with patched(log_event=lambda level, event, **fields: events.append((level, event, fields))):
        reason = app.trade_start_block_reason_locked()
    assert reason == "state_recovery_required"
    assert any(event == "orphan_state_recovery_lock_detected" for _, event, _ in events)
    # Observability must not silently turn an unknown-exposure state into a BUY-eligible state.
    assert app.STATE_RECOVERY_REQUIRED is True
