#!/usr/bin/env python3
"""End-to-end regressions for the V8.23.33 exact profit-protection contract."""
from __future__ import annotations

import time
from dataclasses import replace
from decimal import Decimal
from pathlib import Path
from typing import Any

from tekel_staged_profit_runner import (
    ACTION_FALLBACK_LIMIT,
    ACTION_FULL_RUNNER,
    ACTION_HOLD_STAGE,
    ACTION_WAIT,
    RunnerDecision,
    RunnerEvidence,
    decide_staged_runner,
)
from tekel_v8232_execution_reliability_tests import app, buy_order, noop, patched, reset
from user_data_stream import UserDataStreamManager


D = Decimal
ROOT = Path(__file__).resolve().parent


def _strong_evidence() -> RunnerEvidence:
    return RunnerEvidence(
        data_fresh=True,
        exact_cost_basis=True,
        order_clean_new=True,
        tape_available=True,
        tape_buyer_continuation=True,
        tape_sell_pressure=False,
        depth_available=True,
        depth_support=True,
        ask_wall_pressure=False,
        not_exhausted=True,
        thesis_healthy=True,
        price_accelerating=True,
        relative_strength=True,
        fast_arrival=True,
        fresh_ignition=True,
        market_regime="constructive_rotation",
        continuation_score=9,
        expected_mfe_pct=D("0.030"),
        expected_mae_pct=D("0.006"),
        pullback_from_peak_pct=D("0.001"),
        micro_volatility_pct=D("0.002"),
    )


def _exact_decision(evidence: RunnerEvidence, current: str = "0.012") -> RunnerDecision:
    return decide_staged_runner(
        current_stage=0,
        current_unrealized_pct=D(current),
        previous_floor_pct=D("0"),
        current_target_pct=D("0.020"),
        standard_target_pct=D("0.020"),
        roundtrip_fee_pct=D("0.002"),
        transition_cost_pct=D("0.00025"),
        minimum_incremental_edge_pct=D("0.00020"),
        floor_execution_gap_pct=D("0.0015"),
        medium_split_enabled=False,
        medium_runner_fraction=D("0.30"),
        evidence=evidence,
        exact_profit_protection_contract=True,
        exact_decision_trigger_pct=D("0.012"),
    )


def _active_limit_trade() -> Any:
    return app.ActiveTrade(
        status="SELLING",
        symbol="AAAUSDC",
        base_asset="AAA",
        scan_symbol="AAAUSDT",
        buy_ts=time.time() - 120,
        buy_transact_time=time.time() - 120,
        buy_price=10.0,
        buy_qty=10.0,
        buy_quote_qty=100.0,
        gross_buy_qty=10.0,
        net_buy_qty=10.0,
        available_base_qty=10.0,
        protected_qty=10.0,
        target_sell_price=10.2,
        original_target_sell_price=10.2,
        buy_order_id=101,
        buy_client_order_id="revbuy_AAA_contract",
        buy_order_status="FILLED",
        buy_fee_usdc=0.1,
        buy_fee_quality="EXACT_FILLS",
        accounting_data_quality="EXACT_FILLS",
        sell_order_id=202,
        sell_client_order_id="revsell_AAA_contract",
        sell_order_status="NEW",
        runner_protection_mode="LIMIT",
        staged_runner_state="STANDARD_LIMIT_ACTIVE",
        protection_state="PROTECTION_ACTIVE",
    )


def _open_limit_order(status: str = "NEW") -> dict[str, Any]:
    return {
        "symbol": "AAAUSDC",
        "orderId": 202,
        "clientOrderId": "revsell_AAA_contract",
        "side": "SELL",
        "type": "LIMIT",
        "status": status,
        "origQty": "10",
        "executedQty": "0",
        "cummulativeQuoteQty": "0",
        "price": "10.2",
    }


def test_release_contract_is_exact_and_whole_position() -> None:
    assert app.APP_VERSION == "TEKEL_V8_23_43_8_STREAM_TIME_ADMISSION_CONTRACTS"
    assert app.TAKE_PROFIT_PCT == D("0.015")
    assert app.OCO_DECISION_TRIGGER_PCT == D("0.0120")
    assert (app.OCO_TARGET_MIN_PCT, app.OCO_TARGET_MAX_PCT) == (D("0.0200"), D("0.0250"))
    assert app.OCO_STOP_TRIGGER_PCT == D("0.0100")
    assert (app.FALLBACK_TARGET_MIN_PCT, app.FALLBACK_TARGET_MAX_PCT) == (D("0.0120"), D("0.0150"))
    assert app.EXACT_PROFIT_PROTECTION_CONTRACT_ENABLED is True
    assert app.STAGED_OCO_MEDIUM_SPLIT_ENABLED is False
    assert app.STAGED_OCO_TRAILING_DELTA_ENABLED is False
    assert app.TRADE_BALANCE_PCT == D("0.98")
    assert app.EMERGENCY_POSITION_STOP_PCT == D("-0.02")


def test_exact_policy_waits_until_one_point_two_then_selects_one_terminal_branch() -> None:
    below = _exact_decision(_strong_evidence(), "0.0119")
    assert below.action == ACTION_WAIT

    promoted = _exact_decision(_strong_evidence(), "0.0120")
    assert promoted.action == ACTION_FULL_RUNNER
    assert D("0.020") <= promoted.target_pct <= D("0.025")
    assert promoted.floor_pct == D("0.010")
    assert promoted.trailing_delta_bips == 0
    assert promoted.runner_fraction == D("1")

    weak = replace(
        _strong_evidence(),
        continuation_score=0,
        price_accelerating=False,
        relative_strength=False,
        fast_arrival=False,
        fresh_ignition=False,
        expected_mfe_pct=D("0.010"),
    )
    captured = _exact_decision(weak, "0.0120")
    assert captured.action == ACTION_FALLBACK_LIMIT
    assert D("0.012") <= captured.target_pct <= D("0.015")
    assert captured.runner_fraction == D("1")

    terminal = decide_staged_runner(
        current_stage=1,
        current_unrealized_pct=D("0.030"),
        previous_floor_pct=D("0.010"),
        current_target_pct=D("0.025"),
        standard_target_pct=D("0.020"),
        roundtrip_fee_pct=D("0.002"),
        transition_cost_pct=D("0.00025"),
        minimum_incremental_edge_pct=D("0.00020"),
        medium_split_enabled=False,
        medium_runner_fraction=D("0.30"),
        evidence=_strong_evidence(),
        exact_profit_protection_contract=True,
    )
    assert terminal.action == ACTION_HOLD_STAGE
    assert terminal.target_pct == D("0.025") and terminal.floor_pct == D("0.010")


def test_exact_warmup_confirmation_cannot_start_below_one_percent() -> None:
    reset()
    app.ACTIVE_TRADE = _active_limit_trade()
    current = {"pct": D("0.0099")}

    def market(_symbol: str) -> dict[str, Any]:
        return {"price": str(D("10") * (D("1") + current["pct"]))}

    def decision(_symbol: str, _order: dict[str, Any], _price: D):
        return _exact_decision(_strong_evidence(), str(current["pct"])), {
            "combined_evidence_score": 12,
        }

    with patched(
        FIXED_LIMIT_EXIT_POLICY=False,
        TAKE_PROFIT_PCT=D("0.020"),
        STAGED_OCO_RUNNER_ENABLED=True,
        PROFIT_RUNNER_ENABLED=True,
        PROFIT_RUNNER_OCO_ENABLED=True,
        STAGED_OCO_PREEVALUATION_TRIGGER_PCT=D("0.0100"),
        get_market_snapshot=market,
        _build_staged_runner_decision=decision,
        save_runtime_state_locked=lambda *args, **kwargs: True,
        log_event_delta=noop,
    ):
        assert app.maybe_manage_staged_profit_runner(_open_limit_order("NEW")) is False
        assert app.ACTIVE_TRADE.staged_runner_confirmation_count == 0
        assert app.ACTIVE_TRADE.staged_runner_state == "STANDARD_LIMIT_ACTIVE"

        current["pct"] = D("0.0100")
        app.ACTIVE_TRADE.staged_runner_last_eval_ts = 0.0
        assert app.maybe_manage_staged_profit_runner(_open_limit_order("NEW")) is False
        assert app.ACTIVE_TRADE.staged_runner_confirmation_count == 1
        assert app.ACTIVE_TRADE.staged_runner_state == "RUNNER_PREEVALUATED_READY"


def test_prearmed_signal_cannot_bypass_initial_fixed_limit() -> None:
    reset()
    app.ACTIVE_TRADE = app.ActiveTrade(status="BUYING", symbol="AAAUSDC", base_asset="AAA", scan_symbol="AAAUSDT")
    captured: dict[str, Any] = {}

    def plan(symbol: str, qty: D, buy_price: D, target_pct: D = app.TAKE_PROFIT_PCT):
        captured.update(symbol=symbol, qty=qty, buy_price=buy_price, target_pct=target_pct)
        return qty, buy_price * (D("1") + target_pct)

    def place(symbol: str, base_asset: str, sell_qty: D, target_price: D, client_order_id: str | None = None):
        return {
            "orderId": 202,
            "clientOrderId": client_order_id or "revsell_AAA_contract",
            "status": "NEW",
            "origQty": str(sell_qty),
            "executedQty": "0",
            "price": str(target_price),
        }

    with patched(
        PROFIT_RUNNER_PREARM_ALLOW_UNPROTECTED_INITIAL_TARGET=True,
        get_asset_balance_detail=lambda asset: (D("4.995"), D("0")),
        _build_sell_plan=plan,
        _place_limit_sell_order=place,
        save_runtime_state_locked=lambda *args, **kwargs: True,
        log_event=noop,
        record_perf_metric=noop,
    ):
        app.protect_position_after_buy_response(
            "AAAUSDC",
            "AAA",
            buy_order(status="FILLED"),
            runner_prearmed=True,
            runner_prearm_target_pct=D("0.035"),
            runner_prearm_reason="legacy_prearm_signal",
        )
    assert captured["target_pct"] == D("0.015")
    assert captured["qty"] == D("4.995")
    assert app.ACTIVE_TRADE.target_sell_price == 10.15
    assert app.ACTIVE_TRADE.runner_protection_mode == "LIMIT"
    assert app.ACTIVE_TRADE.runner_active is False


def test_stop_loss_oco_payload_has_no_stop_limit_or_trailing_fields() -> None:
    reset()
    captured: dict[str, Any] = {}

    def signed(method: str, path: str, params: dict[str, Any]):
        captured.update(method=method, path=path, params=dict(params))
        return {"orderListId": 77, "orders": []}

    with patched(FIXED_LIMIT_EXIT_POLICY=False, signed_request=signed):
        app.place_oco_sell_order(
            symbol="AAAUSDC",
            quantity=D("10"),
            target_price=D("10.2"),
            floor_stop_price=D("10.1"),
            floor_limit_price=D("0"),
            list_client_order_id="oco_AAA_contract",
            target_client_order_id="ocotarget_AAA_contract",
            floor_client_order_id="ocofloor_AAA_contract",
            trailing_delta_bips=0,
            floor_order_type="STOP_LOSS",
        )
    params = captured["params"]
    assert (captured["method"], captured["path"]) == ("POST", "/api/v3/orderList/oco")
    assert params["aboveType"] == "LIMIT_MAKER" and params["abovePrice"] == "10.2"
    assert params["belowType"] == "STOP_LOSS" and params["belowStopPrice"] == "10.1"
    assert "belowPrice" not in params
    assert "belowTimeInForce" not in params
    assert "belowTrailingDelta" not in params


def test_exact_oco_transition_cancels_initial_limit_and_protects_full_quantity() -> None:
    reset()
    app.ACTIVE_TRADE = _active_limit_trade()
    decision = _exact_decision(_strong_evidence())
    canceled: list[int] = []
    submitted: dict[str, Any] = {}

    def place_oco(**kwargs: Any) -> dict[str, Any]:
        submitted.update(kwargs)
        return {
            "orderListId": 700,
            "listClientOrderId": kwargs["list_client_order_id"],
            "orderReports": [
                {
                    "orderId": 701,
                    "clientOrderId": kwargs["target_client_order_id"],
                    "type": "LIMIT_MAKER",
                    "status": "NEW",
                    "origQty": str(kwargs["quantity"]),
                    "executedQty": "0",
                    "price": str(kwargs["target_price"]),
                },
                {
                    "orderId": 702,
                    "clientOrderId": kwargs["floor_client_order_id"],
                    "type": "STOP_LOSS",
                    "status": "NEW",
                    "origQty": str(kwargs["quantity"]),
                    "executedQty": "0",
                    "stopPrice": str(kwargs["floor_stop_price"]),
                },
            ],
        }

    with patched(
        FIXED_LIMIT_EXIT_POLICY=False,
        TAKE_PROFIT_PCT=D("0.020"),
        STAGED_OCO_RUNNER_ENABLED=True,
        PROFIT_RUNNER_ENABLED=True,
        PROFIT_RUNNER_OCO_ENABLED=True,
        cancel_order=lambda symbol, order_id: canceled.append(order_id) or {"status": "CANCELED"},
        query_order=lambda symbol, order_id, **kwargs: _open_limit_order("CANCELED"),
        place_oco_sell_order=place_oco,
        save_runtime_state_locked=lambda *args, **kwargs: True,
        require_runtime_state_persisted_locked=lambda *args, **kwargs: True,
        log_event=noop,
    ):
        changed = app._execute_staged_oco_transition(
            symbol="AAAUSDC",
            base_asset="AAA",
            order_data=_open_limit_order("NEW"),
            current_price=D("10.12"),
            decision=decision,
            audit={"contract": "exact"},
        )
    assert changed is True
    assert canceled == [202]
    assert submitted["quantity"] == D("10")
    assert submitted["floor_order_type"] == "STOP_LOSS"
    assert submitted["trailing_delta_bips"] == 0
    assert D("10.2") <= submitted["target_price"] <= D("10.25")
    assert submitted["floor_stop_price"] == D("10.1")
    assert submitted["floor_limit_price"] == D("0")
    assert app.ACTIVE_TRADE.runner_protection_mode == "OCO"
    assert app.ACTIVE_TRADE.oco_order_list_id == 700
    assert app.ACTIVE_TRADE.sell_order_id == 701
    assert app.ACTIVE_TRADE.oco_floor_order_id == 702
    assert app.ACTIVE_TRADE.protected_qty == 10.0


def test_exact_fallback_reprices_the_full_position_inside_capture_band() -> None:
    reset()
    app.ACTIVE_TRADE = _active_limit_trade()
    weak = replace(
        _strong_evidence(),
        continuation_score=0,
        price_accelerating=False,
        relative_strength=False,
        fast_arrival=False,
        fresh_ignition=False,
        expected_mfe_pct=D("0.010"),
    )
    decision = _exact_decision(weak)
    captured: dict[str, Any] = {}

    def replace_target(**kwargs: Any) -> bool:
        captured.update(kwargs)
        with app.STATE_LOCK:
            app.ACTIVE_TRADE.sell_order_id = 303
            app.ACTIVE_TRADE.sell_client_order_id = "rescue_AAA_contract"
            app.ACTIVE_TRADE.target_sell_price = float(kwargs["new_target_price"])
        return True

    with patched(
        FIXED_LIMIT_EXIT_POLICY=False,
        TAKE_PROFIT_PCT=D("0.020"),
        STAGED_OCO_RUNNER_ENABLED=True,
        PROFIT_RUNNER_ENABLED=True,
        PROFIT_RUNNER_OCO_ENABLED=True,
        replace_active_sell_order_target=replace_target,
        require_runtime_state_persisted_locked=lambda *args, **kwargs: True,
        log_event=noop,
    ):
        changed = app._execute_exact_fallback_limit_transition(
            symbol="AAAUSDC",
            base_asset="AAA",
            order_data=_open_limit_order("NEW"),
            decision=decision,
            audit={"contract": "fallback"},
        )
    assert changed is True
    assert captured["sell_qty"] == D("10")
    assert D("10.12") <= captured["new_target_price"] <= D("10.15")
    assert captured["new_target_price"] < captured["old_target_price"] == D("10.2")
    assert app.ACTIVE_TRADE.staged_runner_state == "FALLBACK_LIMIT_ACTIVE"
    assert app.ACTIVE_TRADE.runner_active is False
    assert app.ACTIVE_TRADE.protected_qty == 10.0


def test_missing_order_cancel_enters_bounded_exchange_truth_once() -> None:
    reset()
    app.ACTIVE_TRADE = _active_limit_trade()
    calls = {"cancel": 0, "resolve": 0}

    def missing_cancel(symbol: str, order_id: int):
        calls["cancel"] += 1
        raise app.BinanceAPIError(400, {"code": -2011, "msg": "Unknown order sent."})

    def resolve(*, force: bool = False) -> bool:
        assert force is True
        calls["resolve"] += 1
        return False

    with patched(
        _user_data_order_snapshot=lambda *args, **kwargs: _open_limit_order("NEW"),
        query_order=lambda *args, **kwargs: _open_limit_order("NEW"),
        validate_market_sell_order=lambda *args, **kwargs: {"quantity": "10"},
        cancel_order=missing_cancel,
        resolve_uncertain_exit_sell_once=resolve,
        save_runtime_state_locked=lambda *args, **kwargs: True,
        require_runtime_state_persisted_locked=lambda *args, **kwargs: True,
        log_event=noop,
        log_event_delta=noop,
    ):
        result = app.exit_active_trade_with_market_sell(
            "AAAUSDC", 202, "timeout_market_exit", {"source": "regression"}
        )
    assert result is False
    assert calls == {"cancel": 1, "resolve": 1}
    assert app.ACTIVE_TRADE.status == "SELL_STATUS_UNKNOWN"
    assert app.ACTIVE_TRADE.quantity_reconciliation_required is True
    assert app.ACTIVE_TRADE.uncertain_exit_next_retry_ts > time.time()


def test_market_exit_does_not_requery_protection_after_confirmed_oco_or_core_cancel() -> None:
    for protection_mode in ("OCO", "CORE_RUNNER"):
        reset()
        app.ACTIVE_TRADE = _active_limit_trade()
        app.ACTIVE_TRADE.runner_protection_mode = protection_mode
        app.ACTIVE_TRADE.sell_order_id = 701
        app.ACTIVE_TRADE.sell_client_order_id = "ocotarget_AAA_contract"
        submitted: list[dict[str, Any]] = []

        def prepare(symbol: str, exit_client_id: str, reason: str) -> bool:
            assert symbol == "AAAUSDC" and reason == "timeout_market_exit"
            with app.STATE_LOCK:
                app.ACTIVE_TRADE.runner_protection_mode = "LIMIT"
                app.ACTIVE_TRADE.sell_order_id = 701
                app.ACTIVE_TRADE.sell_client_order_id = "ocotarget_AAA_contract"
                app.ACTIVE_TRADE.sell_order_status = "CANCELED"
                app.ACTIVE_TRADE.protected_qty = 0.0
                app.ACTIVE_TRADE.status = "SELLING"
                app.ACTIVE_TRADE.protection_state = "PROTECTION_CANCELED_FOR_MARKET_EXIT"
            return True

        def forbidden_lookup(*args: Any, **kwargs: Any) -> Any:
            raise AssertionError("an already-canceled protection identity was queried again")

        def market_submit(**kwargs: Any) -> dict[str, Any]:
            submitted.append(dict(kwargs))
            return {
                "symbol": "AAAUSDC",
                "orderId": 909,
                "clientOrderId": kwargs["new_client_order_id"],
                "side": "SELL",
                "type": "MARKET",
                "status": "FILLED",
                "origQty": str(kwargs["quantity"]),
                "executedQty": str(kwargs["quantity"]),
                "cummulativeQuoteQty": "101",
                "fills": [],
            }

        patches: dict[str, Any] = {
            "_prepare_oco_for_market_exit": prepare,
            "_prepare_core_runner_for_market_exit": prepare,
            "_user_data_order_snapshot": forbidden_lookup,
            "query_order": forbidden_lookup,
            "cancel_order": forbidden_lookup,
            "validate_market_sell_order": lambda *args, **kwargs: {"quantity": "10", "capped_by_max_qty": False},
            "get_asset_balance_detail": lambda asset: (D("10"), D("0")),
            "_dust_threshold_for_symbol": lambda symbol: D("0.0001"),
            "place_spot_order": market_submit,
            "finalize_active_trade_from_order": noop,
            "save_runtime_state_locked": lambda *args, **kwargs: True,
            "require_runtime_state_persisted_locked": lambda *args, **kwargs: True,
            "record_perf_metric": noop,
            "log_event": noop,
        }
        with patched(**patches):
            result = app.exit_active_trade_with_market_sell(
                "AAAUSDC", 701, "timeout_market_exit", {"mode": protection_mode}
            )
        assert result is True
        assert len(submitted) == 1
        assert submitted[0]["side"] == "SELL"
        assert submitted[0]["order_type"] == "MARKET"
        assert submitted[0]["quantity"] == D("10")


def test_cancel_execution_report_supersedes_original_client_new_snapshot() -> None:
    manager = UserDataStreamManager(
        enabled=False,
        ws_api_url="wss://example.invalid",
        api_key="",
        api_secret="",
        log=lambda *_args, **_kwargs: None,
    )
    new_event = {
        "s": "AAAUSDC", "i": 701, "c": "core_AAA_contract", "S": "SELL", "o": "LIMIT",
        "x": "NEW", "X": "NEW", "f": "GTC", "q": "10", "p": "10.2", "l": "0", "z": "0",
        "L": "0", "Y": "0", "Z": "0", "n": "0", "N": None, "t": -1, "E": 100, "T": 100,
    }
    cancel_event = {
        **new_event,
        "c": "exchange_cancel_request_id",
        "C": "core_AAA_contract",
        "x": "CANCELED",
        "X": "CANCELED",
        "E": 101,
        "T": 101,
    }
    manager._handle_execution_report(new_event)
    manager._handle_execution_report(cancel_event)
    # A reconnect replay of the older NEW report must not regress the cache.
    manager._handle_execution_report(new_event)
    event = manager.get_order_event(order_id=701, client_order_id="core_AAA_contract")
    assert event is not None and event["status"] == "CANCELED"
    order = manager.event_as_rest_order(event)
    assert order["status"] == "CANCELED"
    assert order["clientOrderId"] == "core_AAA_contract"
    assert order["cancelClientOrderId"] == "exchange_cancel_request_id"


def test_legacy_core_is_reconciled_before_timeout_uses_order_identity() -> None:
    reset()
    app.ACTIVE_TRADE = _active_limit_trade()
    app.ACTIVE_TRADE.runner_protection_mode = "CORE_RUNNER"
    app.ACTIVE_TRADE.sell_order_id = 111
    sequence: list[str] = []

    def reconcile_core(*, strict: bool = False) -> bool:
        sequence.append("core")
        with app.STATE_LOCK:
            app.ACTIVE_TRADE.runner_protection_mode = "OCO"
            app.ACTIVE_TRADE.sell_order_id = 222
            app.ACTIVE_TRADE.sell_client_order_id = "ocotarget_AAA_contract"
        return True

    def timeout(symbol: str, order_id: int) -> bool:
        sequence.append(f"timeout:{order_id}")
        return True

    with patched(
        _monitor_core_runner_orders_once=reconcile_core,
        maybe_log_active_trade_heartbeat=lambda *args, **kwargs: sequence.append("heartbeat"),
        force_market_sell_after_timeout=timeout,
    ):
        app._monitor_active_trade_once_owned()
    assert sequence == ["core", "heartbeat", "timeout:222"]


def test_ui_projects_exact_contract_and_one_canonical_incident() -> None:
    reset()
    app.ACTIVE_TRADE = _active_limit_trade()
    app.ACTIVE_TRADE.status = "AWAITING_MANUAL_RECONCILE"
    app.ACTIVE_TRADE.quantity_reconciliation_required = True
    app.ACTIVE_TRADE.error = "External ios order must be resolved by the operator"
    payload = app.app.test_client().get("/api/ui/overview").get_json()
    contract = payload["ui_contract"]
    assert contract["initial_take_profit_pct"] == 0.015
    assert contract["new_oco_orders_enabled"] is False
    assert contract["software_stop_pct"] == -0.02
    assert contract["decision_trigger_pct"] == 0.012
    assert (contract["oco_target_min_pct"], contract["oco_target_max_pct"]) == (0.02, 0.025)
    assert contract["oco_stop_trigger_pct"] == 0.01
    assert contract["oco_stop_order_type"] == "STOP_LOSS"
    assert (contract["fallback_target_min_pct"], contract["fallback_target_max_pct"]) == (0.012, 0.015)
    assert contract["position_fraction"] == 1.0
    assert contract["legacy_core_runner_split_enabled"] is False
    incident = payload["operational_incident"]
    assert incident["active"] is True
    assert incident["code"] == "EXTERNAL_SELL_RECONCILIATION"
    html = (ROOT / "templates" / "index.html").read_text(encoding="utf-8")
    assert "const hasCanonicalIncident = incident.active === true;" in html
    assert "LIMIT integral +1,50%" in html
    assert "OCO dezactivat" in html


def main() -> None:
    tests = [value for name, value in sorted(globals().items()) if name.startswith("test_") and callable(value)]
    for test in tests:
        test()
    print({"tekel_v82333_exact_oco_ui_runtime_tests": "ok", "tests": len(tests)})


if __name__ == "__main__":
    main()
