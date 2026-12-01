#!/usr/bin/env python3
"""V8.23.22 staged OCO policy, execution and recovery regressions."""
from __future__ import annotations

from decimal import Decimal
import json
import time
from typing import Any

from tekel_execution_accounting import OrderAccounting
from tekel_staged_profit_runner import (
    ACTION_ADVANCE_STAGE,
    ACTION_FULL_RUNNER,
    ACTION_HOLD_STAGE,
    ACTION_KEEP_STANDARD,
    ACTION_SPLIT_CORE_RUNNER,
    ACTION_WAIT,
    DEFAULT_STAGES,
    RunnerDecision,
    RunnerEvidence,
    decide_staged_runner,
    evidence_score,
    fee_aware_stage_floor,
    split_sell_quantity,
)
from tekel_state_schema import CURRENT_SCHEMA_VERSION, migrate_state_payload
from tekel_v8232_execution_reliability_tests import app, noop, patched, reset


D = Decimal


def _evidence(continuation_score: int = 5, **overrides: Any) -> RunnerEvidence:
    values: dict[str, Any] = {
        "data_fresh": True,
        "exact_cost_basis": True,
        "order_clean_new": True,
        "tape_available": True,
        "tape_buyer_continuation": True,
        "tape_sell_pressure": False,
        "depth_available": True,
        "depth_support": True,
        "ask_wall_pressure": False,
        "not_exhausted": True,
        "thesis_healthy": True,
        "price_accelerating": True,
        "relative_strength": True,
        "fast_arrival": True,
        "fresh_ignition": False,
        "market_regime": "constructive_rotation",
        "continuation_score": continuation_score,
        "expected_mfe_pct": D("0.030"),
        "expected_mae_pct": D("0.008"),
        "pullback_from_peak_pct": D("0.001"),
        "micro_volatility_pct": D("0.002"),
    }
    values.update(overrides)
    return RunnerEvidence(**values)


def _decision(
    *,
    current_stage: int,
    current_pct: str,
    evidence: RunnerEvidence,
    fee_pct: str = "0.002",
    previous_floor: Decimal | None = None,
) -> RunnerDecision:
    if current_stage <= 0:
        current_target = D("0.012")
        prior_floor = D("0") if previous_floor is None else previous_floor
    else:
        current_target = DEFAULT_STAGES[current_stage - 1].target_pct
        prior_floor = (
            DEFAULT_STAGES[current_stage - 1].floor_min_pct
            if previous_floor is None
            else previous_floor
        )
    return decide_staged_runner(
        current_stage=current_stage,
        current_unrealized_pct=D(current_pct),
        previous_floor_pct=prior_floor,
        current_target_pct=current_target,
        standard_target_pct=D("0.012"),
        roundtrip_fee_pct=D(fee_pct),
        transition_cost_pct=D("0.00025"),
        minimum_incremental_edge_pct=D("0.00020"),
        floor_execution_gap_pct=D("0.0015"),
        medium_split_enabled=True,
        medium_runner_fraction=D("0.30"),
        evidence=evidence,
        preevaluation_trigger_pct=D("0.0080"),
        max_pullback_pct=D("0.0035"),
    )


def _runner_decision(action: str, *, stage: int, strength: str) -> RunnerDecision:
    target = DEFAULT_STAGES[stage - 1].target_pct
    floor = DEFAULT_STAGES[stage - 1].floor_min_pct
    return RunnerDecision(
        action=action,
        strength=strength,
        stage=stage,
        target_pct=target,
        floor_pct=floor,
        trailing_delta_bips=45,
        continuation_probability=D("0.70"),
        expected_runner_value_pct=D("0.014"),
        comparison_value_pct=D("0.010"),
        incremental_edge_pct=D("0.004"),
        runner_fraction=D("0.30") if action == ACTION_SPLIT_CORE_RUNNER else D("1"),
        reasons=("test",),
        blockers=(),
    )


def _active_standard_trade() -> Any:
    trade = app.ActiveTrade(
        status="SELLING",
        symbol="AAAUSDC",
        base_asset="AAA",
        scan_symbol="AAAUSDT",
        buy_client_order_id="revbuy_AAA_1700000000",
        buy_price=10.0,
        buy_qty=10.0,
        gross_buy_qty=10.0,
        net_buy_qty=10.0,
        available_base_qty=10.0,
        protected_qty=10.0,
        buy_quote_qty=100.0,
        buy_fee_usdc=0.1,
        buy_fee_quality="EXACT_FILLS",
        accounting_data_quality="EXACT_FILLS",
        target_sell_price=10.12,
        original_target_sell_price=10.12,
        sell_order_id=202,
        sell_client_order_id="revsell_AAA_1700000000",
        sell_order_status="NEW",
        runner_protection_mode="LIMIT",
        staged_runner_state="STANDARD_LIMIT_ACTIVE",
        post_buy_thesis_health="healthy",
        buy_ts=time.time() - 30,
        buy_transact_time=time.time() - 30,
    )
    return trade


def _order(
    order_id: int,
    client_id: str,
    status: str,
    orig_qty: str,
    executed_qty: str = "0",
    *,
    price: str = "10.12",
    order_list_id: int | None = None,
) -> dict[str, Any]:
    row: dict[str, Any] = {
        "symbol": "AAAUSDC",
        "side": "SELL",
        "orderId": order_id,
        "clientOrderId": client_id,
        "status": status,
        "origQty": orig_qty,
        "executedQty": executed_qty,
        "cummulativeQuoteQty": "0",
        "price": price,
        "fills": [],
    }
    if order_list_id is not None:
        row["orderListId"] = order_list_id
    return row


def _oco_response(plan: dict[str, Any], *, list_id: int = 900, target_id: int = 901, floor_id: int = 902) -> dict[str, Any]:
    qty = str(plan["quantity"])
    return {
        "orderListId": list_id,
        "listClientOrderId": plan["list_client_order_id"],
        "orderReports": [
            {
                **_order(target_id, str(plan["target_client_order_id"]), "NEW", qty, price=str(plan["target_price"]), order_list_id=list_id),
                "type": "LIMIT_MAKER",
            },
            {
                **_order(floor_id, str(plan["floor_client_order_id"]), "NEW", qty, price=str(plan["stop_limit_price"]), order_list_id=list_id),
                "type": "STOP_LOSS_LIMIT",
                "stopPrice": str(plan["stop_price"]),
            },
        ],
    }


def test_budget_and_quote_pair_contract_remain_binding() -> None:
    assert app.TRADE_BALANCE_PCT == D("0.98")
    assert app.SCAN_QUOTE_ASSET == "USDT"
    assert app.TRADE_QUOTE_ASSET == "USDC"
    assert app.TAKE_PROFIT_PCT == D("0.015")


def test_policy_waits_below_preevaluation_and_preevaluates_before_trigger() -> None:
    below = _decision(current_stage=0, current_pct="0.0079", evidence=_evidence())
    preeval = _decision(current_stage=0, current_pct="0.0085", evidence=_evidence())
    assert below.action == ACTION_WAIT and below.stage == 0
    assert preeval.action == ACTION_WAIT and preeval.stage == 1
    assert preeval.strength in {"strong", "exceptional"}
    assert not preeval.blockers


def test_noncompensatory_tape_depth_and_market_blockers_keep_standard_tp() -> None:
    no_buyer = _decision(
        current_stage=0,
        current_pct="0.0095",
        evidence=_evidence(20, tape_buyer_continuation=False),
    )
    no_depth = _decision(
        current_stage=0,
        current_pct="0.0095",
        evidence=_evidence(20, depth_support=False),
    )
    cold_strong_leader = _decision(
        current_stage=0,
        current_pct="0.0095",
        evidence=_evidence(20, market_regime="cold_or_distribution"),
    )
    cold_weak_relative = _decision(
        current_stage=0,
        current_pct="0.0095",
        evidence=_evidence(20, market_regime="cold_or_distribution", relative_strength=False),
    )
    stale_market = _decision(
        current_stage=0,
        current_pct="0.0095",
        evidence=_evidence(20, market_regime="unknown_stale_market_context"),
    )
    assert no_buyer.action == ACTION_KEEP_STANDARD
    assert "runner_tape_buyer_control_not_confirmed" in no_buyer.blockers
    assert no_depth.action == ACTION_KEEP_STANDARD
    assert "runner_bid_support_or_refill_not_confirmed" in no_depth.blockers
    assert cold_strong_leader.action == ACTION_FULL_RUNNER
    assert not cold_strong_leader.blockers
    assert cold_weak_relative.action == ACTION_KEEP_STANDARD
    assert "runner_cold_market_relative_strength_not_confirmed" in cold_weak_relative.blockers
    assert stale_market.action == ACTION_KEEP_STANDARD
    assert "runner_market_context_not_fresh_or_classified" in stale_market.blockers


def test_medium_signal_splits_70_30_and_strong_signal_promotes_full_position() -> None:
    medium_evidence = _evidence(
        5,
        price_accelerating=False,
        relative_strength=False,
        fast_arrival=False,
        market_regime="mixed",
    )
    assert evidence_score(medium_evidence) == 7
    medium = _decision(current_stage=0, current_pct="0.0095", evidence=medium_evidence)
    strong = _decision(current_stage=0, current_pct="0.0095", evidence=_evidence(5))
    assert medium.action == ACTION_SPLIT_CORE_RUNNER
    assert medium.runner_fraction == D("0.30")
    assert strong.action == ACTION_FULL_RUNNER
    assert strong.runner_fraction == D("1")


def test_stage_advances_are_monotonic_and_stage_four_requires_exceptional_ignition() -> None:
    stage_two = _decision(current_stage=1, current_pct="0.0160", evidence=_evidence(8, fresh_ignition=True))
    stage_three = _decision(current_stage=2, current_pct="0.0245", evidence=_evidence(8, fresh_ignition=True))
    stage_four_blocked = _decision(current_stage=3, current_pct="0.0340", evidence=_evidence(12, fresh_ignition=False))
    stage_four = _decision(current_stage=3, current_pct="0.0340", evidence=_evidence(8, fresh_ignition=True))
    assert stage_two.action == ACTION_ADVANCE_STAGE and stage_two.target_pct == D("0.0300")
    assert stage_three.action == ACTION_ADVANCE_STAGE and stage_three.target_pct == D("0.0400")
    assert stage_four_blocked.action == ACTION_HOLD_STAGE
    assert stage_four.action == ACTION_ADVANCE_STAGE and stage_four.target_pct == D("0.0500")
    assert stage_two.floor_pct <= stage_three.floor_pct <= stage_four.floor_pct


def test_fee_aware_floor_protects_requested_net_after_limit_gap() -> None:
    stage = DEFAULT_STAGES[0]
    fee = D("0.0040")
    gap = D("0.0015")
    floor = fee_aware_stage_floor(
        stage,
        score=10,
        roundtrip_fee_pct=fee,
        floor_execution_gap_pct=gap,
        previous_floor_pct=D("0"),
    )
    assert floor - gap - fee >= stage.desired_net_floor_pct
    assert fee_aware_stage_floor(
        DEFAULT_STAGES[1],
        score=12,
        roundtrip_fee_pct=D("0.002"),
        floor_execution_gap_pct=gap,
        previous_floor_pct=D("0.015"),
    ) >= D("0.015")


def test_split_quantity_is_exact_or_rejected_before_cancel() -> None:
    valid = split_sell_quantity(
        total_qty=D("10"),
        runner_fraction=D("0.30"),
        step_size=D("0.1"),
        min_qty=D("0.1"),
        min_notional=D("5"),
        standard_price=D("10.12"),
        runner_target_price=D("10.20"),
    )
    assert valid["allowed"] is True
    assert valid["core_qty"] == D("7.0") and valid["runner_qty"] == D("3.0")
    assert valid["core_qty"] + valid["runner_qty"] == valid["total_qty"]
    invalid = split_sell_quantity(
        total_qty=D("1"),
        runner_fraction=D("0.30"),
        step_size=D("0.1"),
        min_qty=D("0.1"),
        min_notional=D("5"),
        standard_price=D("10"),
        runner_target_price=D("10"),
    )
    assert invalid["allowed"] is False and invalid["reason"] == "split_leg_below_min_notional"


def test_binance_trailing_oco_starts_immediately_without_stop_price() -> None:
    captured: list[dict[str, Any]] = []

    def signed(_method: str, _path: str, params: dict[str, Any]) -> dict[str, Any]:
        captured.append(dict(params))
        return {"ok": True}

    kwargs = {
        "symbol": "AAAUSDC",
        "quantity": D("10"),
        "target_price": D("10.20"),
        "floor_stop_price": D("10.07"),
        "floor_limit_price": D("10.055"),
        "list_client_order_id": "oco_AAA_1700000000",
        "target_client_order_id": "ocotarget_AAA_1700000000",
        "floor_client_order_id": "ocofloor_AAA_1700000000",
    }
    with patched(FIXED_LIMIT_EXIT_POLICY=False, validate_oco_sell_order=lambda *a, **k: None, signed_request=signed):
        app.place_oco_sell_order(**kwargs, trailing_delta_bips=45)
        app.place_oco_sell_order(**kwargs, trailing_delta_bips=0)
    assert captured[0]["belowTrailingDelta"] == 45
    assert "belowStopPrice" not in captured[0]
    assert captured[1]["belowStopPrice"] == "10.07"
    assert "belowTrailingDelta" not in captured[1]


def test_trailing_delta_uses_exchange_minimum_and_falls_back_only_below_it() -> None:
    filters = {"minTrailingBelowDelta": 25, "maxTrailingBelowDelta": 200}
    with patched(STAGED_OCO_TRAILING_DELTA_ENABLED=True):
        clamped, reason = app._resolve_staged_trailing_delta(filters, 55, 42)
        narrow, narrow_reason = app._resolve_staged_trailing_delta(filters, 55, 29)
        fallback, fallback_reason = app._resolve_staged_trailing_delta(filters, 55, 24)
    assert clamped == 42 and "clamped" in reason
    assert narrow == 29 and "clamped" in narrow_reason
    assert fallback == 0 and "fixed_stop_fallback" in fallback_reason


def test_all_staged_client_ids_preserve_pengus_buy_link_and_binance_limit() -> None:
    buy_cid = "revbuy_PENGU_1786459485106"
    for prefix in ("core", "ocotarget", "ocofloor"):
        client_id = app.build_linked_client_order_id(prefix, "PENGU", buy_cid, 123)
        assert len(client_id) <= 36
        assert app.infer_buy_client_id_from_sell_client_id(client_id) == buy_cid


def test_pending_transition_is_valid_recovery_json_not_truncated_audit_text() -> None:
    encoded = app._encode_pending_runner_transition({
        "kind": "CORE_RUNNER_SPLIT",
        "symbol": "AAAUSDC",
        "quantity": "10",
        "oco_plan": {"target_client_order_id": "ocotarget_AAA_1700000000"},
        "audit": {
            "decision": {"stage": 1},
            "continuation_profile": "x" * 50000,
            "evaluated_ts": 123.0,
        },
    })
    decoded = json.loads(encoded)
    assert decoded["kind"] == "CORE_RUNNER_SPLIT"
    assert decoded["audit"]["decision"]["stage"] == 1
    assert "continuation_profile" not in decoded["audit"]
    assert not encoded.endswith("...<truncated>")


def test_preevaluation_and_trigger_share_two_cycle_confirmation() -> None:
    reset()
    app.ACTIVE_TRADE = _active_standard_trade()
    app.ACTIVE_TRADE.staged_runner_last_transition_ts = time.time()
    decisions = [
        (_runner_decision(ACTION_WAIT, stage=1, strength="medium"), {"evidence": {"continuation_score": 7}}),
        (_runner_decision(ACTION_FULL_RUNNER, stage=1, strength="strong"), {"evidence": {"continuation_score": 8}}),
    ]
    calls: list[str] = []
    with patched(
        FIXED_LIMIT_EXIT_POLICY=False,
        TAKE_PROFIT_PCT=D("0.020"),
        STAGED_OCO_RUNNER_ENABLED=True,
        PROFIT_RUNNER_ENABLED=True,
        PROFIT_RUNNER_OCO_ENABLED=True,
        STAGED_OCO_EVAL_INTERVAL_SEC=0.0,
        STAGED_OCO_TRANSITION_COOLDOWN_SEC=20.0,
        STAGED_OCO_CONFIRMATION_CYCLES=2,
        get_market_snapshot=lambda _symbol: {"price": D("10.10")},
        _build_staged_runner_decision=lambda *_a, **_k: decisions.pop(0),
        _execute_staged_oco_transition=lambda **_k: calls.append("execute") or True,
        save_runtime_state_locked=lambda *_a, **_k: True,
        log_event_delta=noop,
    ):
        first = app.maybe_manage_staged_profit_runner(_order(202, "revsell_AAA_1700000000", "NEW", "10"))
        second = app.maybe_manage_staged_profit_runner(_order(202, "revsell_AAA_1700000000", "NEW", "10"))
    assert first is False and second is True
    assert calls == ["execute"]


def test_shadow_scan_never_suspends_active_order_monitoring_for_shadow_interval() -> None:
    with patched(ORDER_POLL_SEC=1.25, SCAN_EVERY_SEC=15):
        assert app._scan_loop_next_wait_sec(True, 0.2) == 1.25
        assert app._scan_loop_next_wait_sec(True, 120.0) == 1.25
        assert app._scan_loop_next_wait_sec(False, 4.0) == 11.0
        assert app._scan_loop_next_wait_sec(False, 20.0) == 1.0


def test_dedicated_monitor_cycle_is_single_owner_and_respects_live_gates() -> None:
    reset()
    app.ACTIVE_TRADE = _active_standard_trade()
    calls: list[str] = []
    with patched(
        AUTO_TRADING_ENABLED=True,
        STARTUP_RECONCILED=True,
        CLOSE_EFFECTS_OUTBOX=[],
        _rate_limit_cooldown_remaining_sec=lambda *_a, **_k: 0.0,
        monitor_active_trade_once=lambda: calls.append("monitor"),
    ):
        assert app._active_trade_monitor_cycle_once() is True
    with patched(
        AUTO_TRADING_ENABLED=True,
        STARTUP_RECONCILED=False,
        CLOSE_EFFECTS_OUTBOX=[],
        _rate_limit_cooldown_remaining_sec=lambda *_a, **_k: 0.0,
        monitor_active_trade_once=lambda: calls.append("should_not_run"),
    ):
        assert app._active_trade_monitor_cycle_once() is False
    with patched(
        AUTO_TRADING_ENABLED=True,
        STARTUP_RECONCILED=True,
        CLOSE_EFFECTS_OUTBOX=[],
        _rate_limit_cooldown_remaining_sec=lambda *_a, **_k: 5.0,
        monitor_active_trade_once=lambda: calls.append("should_not_run"),
    ):
        assert app._active_trade_monitor_cycle_once() is False
    assert calls == ["monitor"]


def test_oco_to_oco_advance_is_explicit_cancel_confirm_recreate() -> None:
    reset()
    app.ACTIVE_TRADE = _active_standard_trade()
    app.ACTIVE_TRADE.runner_protection_mode = "OCO"
    app.ACTIVE_TRADE.staged_runner_state = "OCO_ACTIVE"
    app.ACTIVE_TRADE.staged_runner_stage = 1
    app.ACTIVE_TRADE.staged_runner_transition_sequence = 1
    app.ACTIVE_TRADE.runner_leg_qty = 10.0
    app.ACTIVE_TRADE.runner_floor_pct = 0.007
    app.ACTIVE_TRADE.oco_order_list_id = 800
    app.ACTIVE_TRADE.oco_target_order_id = 202
    app.ACTIVE_TRADE.oco_floor_order_id = 203
    app.ACTIVE_TRADE.oco_target_client_order_id = "ocotarget_AAA_1700000000x11"
    app.ACTIVE_TRADE.oco_floor_client_order_id = "ocofloor_AAA_1700000000x11"
    app.ACTIVE_TRADE.oco_floor_stop_price = 10.074
    app.ACTIVE_TRADE.oco_floor_limit_price = 10.055
    plan: dict[str, Any] = {
        "symbol": "AAAUSDC",
        "base_asset": "AAA",
        "quantity": D("10"),
        "target_price": D("10.30"),
        "target_pct": D("0.030"),
        "floor_pct": D("0.013"),
        "stop_price": D("10.134"),
        "stop_limit_price": D("10.115"),
        "trailing_delta_bips": 45,
        "standard_fallback_price": D("10.12"),
        "list_client_order_id": "oco_AAA_1700000000x21",
        "target_client_order_id": "ocotarget_AAA_1700000000x21",
        "floor_client_order_id": "ocofloor_AAA_1700000000x21",
        "stage": 2,
        "strength": "strong",
        "transition_sequence": 2,
        "decision": {"stage": 2},
    }
    events: list[str] = []

    def query(_symbol: str, order_id: int | None = None, **_kwargs: Any) -> dict[str, Any]:
        assert order_id is not None
        if order_id == 202:
            return _order(202, app.ACTIVE_TRADE.oco_target_client_order_id, "CANCELED", "10", price="10.20", order_list_id=800)
        return _order(203, app.ACTIVE_TRADE.oco_floor_client_order_id, "CANCELED", "10", price="10.055", order_list_id=800)

    def place(**_kwargs: Any) -> dict[str, Any]:
        events.append("place")
        return _oco_response(plan, list_id=900, target_id=901, floor_id=902)

    with patched(
        FIXED_LIMIT_EXIT_POLICY=False,
        TAKE_PROFIT_PCT=D("0.020"),
        _prepare_staged_oco_plan=lambda **_k: plan,
        cancel_order_list=lambda *_a, **_k: events.append("cancel_list") or {},
        query_order=query,
        place_oco_sell_order=place,
        require_runtime_state_persisted_locked=noop,
        log_event=noop,
    ):
        handled = app._execute_staged_oco_transition(
            symbol="AAAUSDC",
            base_asset="AAA",
            order_data=_order(202, "ocotarget_AAA_1700000000x11", "NEW", "10", price="10.20", order_list_id=800),
            current_price=D("10.17"),
            decision=_runner_decision(ACTION_ADVANCE_STAGE, stage=2, strength="strong"),
            audit={"decision": {"stage": 2}},
        )
    assert handled is True
    assert events == ["cancel_list", "place"]
    assert app.ACTIVE_TRADE.runner_protection_mode == "OCO"
    assert app.ACTIVE_TRADE.staged_runner_stage == 2
    assert app.ACTIVE_TRADE.oco_target_order_id == 901


def test_medium_split_oco_reject_cancels_core_and_restores_full_standard_qty() -> None:
    reset()
    app.ACTIVE_TRADE = _active_standard_trade()
    plan: dict[str, Any] = {
        "symbol": "AAAUSDC",
        "base_asset": "AAA",
        "quantity": D("3"),
        "target_price": D("10.20"),
        "target_pct": D("0.020"),
        "floor_pct": D("0.007"),
        "stop_price": D("10.074"),
        "stop_limit_price": D("10.055"),
        "trailing_delta_bips": 0,
        "standard_fallback_price": D("10.12"),
        "list_client_order_id": "oco_AAA_1700000000x11",
        "target_client_order_id": "ocotarget_AAA_1700000000x11",
        "floor_client_order_id": "ocofloor_AAA_1700000000x11",
        "stage": 1,
        "strength": "medium",
        "transition_sequence": 1,
        "decision": {"stage": 1},
    }
    canceled: list[int] = []
    restored: list[Decimal] = []

    def cancel(_symbol: str, order_id: int) -> dict[str, Any]:
        canceled.append(order_id)
        return {}

    def query(_symbol: str, order_id: int | None = None, **_kwargs: Any) -> dict[str, Any]:
        assert order_id is not None
        if order_id == 202:
            return _order(202, "revsell_AAA_1700000000", "CANCELED", "10")
        return _order(303, "core_AAA_1700000000x10", "CANCELED", "7")

    def restore(**kwargs: Any) -> bool:
        restored.append(D(str(kwargs["quantity"])))
        return True

    with patched(
        FIXED_LIMIT_EXIT_POLICY=False,
        TAKE_PROFIT_PCT=D("0.020"),
        validate_limit_sell_order=lambda *_a, **_k: None,
        _prepare_staged_oco_plan=lambda **_k: plan,
        cancel_order=cancel,
        query_order=query,
        place_spot_order=lambda **kwargs: _order(303, str(kwargs["new_client_order_id"]), "NEW", "7"),
        place_oco_sell_order=lambda **_k: (_ for _ in ()).throw(
            app.BinanceAPIError(400, {"code": -1100, "msg": "deterministic reject"})
        ),
        _restore_standard_after_core_runner_abort=restore,
        require_runtime_state_persisted_locked=noop,
        log_event=noop,
    ):
        handled = app._execute_core_runner_split_transition(
            symbol="AAAUSDC",
            base_asset="AAA",
            order_data=_order(202, "revsell_AAA_1700000000", "NEW", "10"),
            current_price=D("10.10"),
            decision=_runner_decision(ACTION_SPLIT_CORE_RUNNER, stage=1, strength="medium"),
            audit={"decision": {"stage": 1}},
        )
    assert handled is True
    assert canceled == [202, 303]
    assert restored == [D("10")]


def test_triggered_partial_oco_floor_becomes_the_active_sell_identity() -> None:
    reset()
    app.ACTIVE_TRADE = _active_standard_trade()
    app.ACTIVE_TRADE.runner_protection_mode = "OCO"
    app.ACTIVE_TRADE.staged_runner_state = "OCO_ACTIVE"
    app.ACTIVE_TRADE.oco_target_order_id = 202
    app.ACTIVE_TRADE.oco_floor_order_id = 203
    app.ACTIVE_TRADE.oco_target_client_order_id = "ocotarget_AAA_1700000000x11"
    app.ACTIVE_TRADE.oco_floor_client_order_id = "ocofloor_AAA_1700000000x11"
    target = _order(202, app.ACTIVE_TRADE.oco_target_client_order_id, "CANCELED", "10", order_list_id=800)
    floor = _order(203, app.ACTIVE_TRADE.oco_floor_client_order_id, "PARTIALLY_FILLED", "10", "1", price="10.055", order_list_id=800)

    def merge(row: dict[str, Any], *_args: Any) -> dict[str, Any]:
        app.ACTIVE_TRADE.cumulative_sell_qty = float(D(str(row.get("executedQty", "0"))))
        return row

    with patched(
        _user_data_order_snapshot=lambda *_a, **_k: None,
        query_order=lambda *_a, **_k: floor,
        _merge_sell_execution_ledger_locked=merge,
        get_asset_balance_detail=lambda _asset: (D("0"), D("9")),
        require_runtime_state_persisted_locked=noop,
        log_event=noop,
    ):
        handled = app._adopt_active_oco_floor_leg_if_triggered("test", target)
    assert handled is True
    assert app.ACTIVE_TRADE.sell_order_id == 203
    assert app.ACTIVE_TRADE.status == "SELL_PARTIAL"
    assert app.ACTIVE_TRADE.staged_runner_state == "OCO_FLOOR_TRIGGERED"
    assert D(str(app.ACTIVE_TRADE.protected_qty)) == D("9")


def test_pending_oco_trigger_race_recovers_the_single_live_floor_leg() -> None:
    reset()
    app.ACTIVE_TRADE = _active_standard_trade()
    target_cid = "ocotarget_AAA_1700000000x11"
    floor_cid = "ocofloor_AAA_1700000000x11"
    app.ACTIVE_TRADE.pending_replace_old_order_id = 202
    app.ACTIVE_TRADE.pending_oco_list_client_order_id = "oco_AAA_1700000000x11"
    app.ACTIVE_TRADE.pending_oco_target_client_order_id = target_cid
    app.ACTIVE_TRADE.pending_oco_floor_client_order_id = floor_cid
    app.ACTIVE_TRADE.pending_exchange_started_ts = time.time()
    app.ACTIVE_TRADE.pending_runner_transition_json = json.dumps({
        "stage": 1,
        "strength": "strong",
        "target_price": "10.20",
        "floor_pct": "0.007",
        "stop_price": "10.074",
        "stop_limit_price": "10.055",
        "trailing_delta_bips": 45,
        "audit": {"decision": {"stage": 1}},
    })
    target = _order(901, target_cid, "CANCELED", "10", order_list_id=900)
    floor = _order(902, floor_cid, "PARTIALLY_FILLED", "10", "1", price="10.055", order_list_id=900)
    floor["stopPrice"] = "0"

    def lookup(_symbol: str, client_id: str) -> dict[str, Any] | None:
        return target if client_id == target_cid else floor if client_id == floor_cid else None

    def merge(row: dict[str, Any], *_args: Any) -> dict[str, Any]:
        app.ACTIVE_TRADE.cumulative_sell_qty = float(D(str(row.get("executedQty", "0"))))
        return row

    with patched(
        _query_sell_by_client_id_once=lookup,
        _merge_sell_execution_ledger_locked=merge,
        get_asset_balance_detail=lambda _asset: (D("0"), D("9")),
        require_runtime_state_persisted_locked=noop,
        log_event=noop,
    ):
        handled = app.resolve_pending_protection_identity_once(force=True)
    assert handled is True
    assert app.ACTIVE_TRADE.sell_order_id == 902
    assert app.ACTIVE_TRADE.sell_client_order_id == floor_cid
    assert app.ACTIVE_TRADE.staged_runner_state == "OCO_FLOOR_TRIGGERED"
    assert app.ACTIVE_TRADE.runner_floor_exit_triggered is True
    assert app.ACTIVE_TRADE.pending_oco_floor_client_order_id == ""
    assert D(str(app.ACTIVE_TRADE.protected_qty)) == D("9")


def test_core_runner_monitor_counts_only_one_oco_leg_and_tracks_triggered_floor() -> None:
    reset()
    app.ACTIVE_TRADE = _active_standard_trade()
    app.ACTIVE_TRADE.runner_protection_mode = "CORE_RUNNER"
    app.ACTIVE_TRADE.staged_runner_state = "CORE_RUNNER_ACTIVE"
    app.ACTIVE_TRADE.runner_core_order_id = 301
    app.ACTIVE_TRADE.runner_core_client_order_id = "core_AAA_1700000000x10"
    app.ACTIVE_TRADE.runner_core_qty = 7.0
    app.ACTIVE_TRADE.oco_target_order_id = 302
    app.ACTIVE_TRADE.oco_floor_order_id = 303
    app.ACTIVE_TRADE.oco_target_client_order_id = "ocotarget_AAA_1700000000x11"
    app.ACTIVE_TRADE.oco_floor_client_order_id = "ocofloor_AAA_1700000000x11"
    rows = {
        301: _order(301, app.ACTIVE_TRADE.runner_core_client_order_id, "NEW", "7"),
        302: _order(302, app.ACTIVE_TRADE.oco_target_client_order_id, "CANCELED", "3", order_list_id=800),
        303: _order(303, app.ACTIVE_TRADE.oco_floor_client_order_id, "PARTIALLY_FILLED", "3", "1", order_list_id=800),
    }

    def merge(row: dict[str, Any], *_args: Any) -> dict[str, Any]:
        app.ACTIVE_TRADE.cumulative_sell_qty = max(
            app.ACTIVE_TRADE.cumulative_sell_qty,
            float(D(str(row.get("executedQty", "0")))),
        )
        return row

    def query(_symbol: str, order_id: int | None = None, **_kwargs: Any) -> dict[str, Any]:
        assert order_id is not None
        return rows[order_id]

    with patched(
        _user_data_order_snapshot=lambda *_a, **_k: None,
        query_order=query,
        _merge_sell_execution_ledger_locked=merge,
        require_runtime_state_persisted_locked=noop,
        log_event=noop,
    ):
        blocked = app._monitor_core_runner_orders_once()
    assert blocked is False
    assert app.ACTIVE_TRADE.staged_runner_state == "CORE_RUNNER_FLOOR_TRIGGERED"
    assert D(str(app.ACTIVE_TRADE.protected_qty)) == D("9")
    assert D(str(app.ACTIVE_TRADE.runner_core_qty)) == D("7")
    assert D(str(app.ACTIVE_TRADE.runner_leg_qty)) == D("2")


def test_ledger_zero_cannot_close_trade_while_exchange_balance_remains() -> None:
    reset()
    app.ACTIVE_TRADE = _active_standard_trade()
    app.ACTIVE_TRADE.cumulative_sell_qty = 10.0
    order = _order(202, "revsell_AAA_1700000000", "CANCELED", "10", "10")
    with patched(
        get_asset_balance_detail=lambda _asset: (D("0.25"), D("0")),
        save_runtime_state_locked=lambda *_a, **_k: True,
        log_event=noop,
    ):
        closed = app._finalize_active_trade_if_inventory_zero(
            order,
            symbol="AAAUSDC",
            base_asset="AAA",
            completion_reason="test",
        )
    assert closed is False
    assert app.ACTIVE_TRADE.status == "STATE_RECOVERY_REQUIRED"
    assert app.ACTIVE_TRADE.quantity_reconciliation_required is True


def test_market_exit_prevalidates_then_cancels_and_confirms_both_oco_legs() -> None:
    reset()
    app.ACTIVE_TRADE = _active_standard_trade()
    app.ACTIVE_TRADE.runner_protection_mode = "OCO"
    app.ACTIVE_TRADE.oco_order_list_id = 800
    app.ACTIVE_TRADE.oco_target_order_id = 202
    app.ACTIVE_TRADE.oco_floor_order_id = 203
    app.ACTIVE_TRADE.oco_target_client_order_id = "ocotarget_AAA_1700000000x11"
    app.ACTIVE_TRADE.oco_floor_client_order_id = "ocofloor_AAA_1700000000x11"
    canceled = {"value": False}
    events: list[str] = []

    def query(_symbol: str, order_id: int | None = None, **_kwargs: Any) -> dict[str, Any]:
        assert order_id is not None
        status = "CANCELED" if canceled["value"] else "NEW"
        if order_id == 202:
            return _order(202, app.ACTIVE_TRADE.oco_target_client_order_id, status, "10", order_list_id=800)
        return _order(203, app.ACTIVE_TRADE.oco_floor_client_order_id, status, "10", price="10.055", order_list_id=800)

    def validate(*_args: Any, **_kwargs: Any) -> dict[str, Any]:
        events.append("validate")
        return {"quantity": D("10")}

    def cancel(*_args: Any, **_kwargs: Any) -> dict[str, Any]:
        events.append("cancel_list")
        canceled["value"] = True
        return {}

    with patched(
        query_order=query,
        validate_market_sell_order=validate,
        cancel_order_list=cancel,
        require_runtime_state_persisted_locked=noop,
        log_event=noop,
    ):
        ready = app._prepare_oco_for_market_exit("AAAUSDC", "adaptive_sell_AAA_1700000000", "test")
    assert ready is True
    assert events == ["validate", "cancel_list"]
    assert app.ACTIVE_TRADE.runner_protection_mode == "LIMIT"
    assert app.ACTIVE_TRADE.oco_target_order_id is None
    assert app.ACTIVE_TRADE.oco_floor_order_id is None
    assert app.ACTIVE_TRADE.protected_qty == 0.0


def test_oco_floor_fill_during_market_exit_cancel_prevents_duplicate_market_sell() -> None:
    reset()
    app.ACTIVE_TRADE = _active_standard_trade()
    app.ACTIVE_TRADE.runner_protection_mode = "OCO"
    app.ACTIVE_TRADE.oco_order_list_id = 800
    app.ACTIVE_TRADE.oco_target_order_id = 202
    app.ACTIVE_TRADE.oco_floor_order_id = 203
    app.ACTIVE_TRADE.oco_target_client_order_id = "ocotarget_AAA_1700000000x11"
    app.ACTIVE_TRADE.oco_floor_client_order_id = "ocofloor_AAA_1700000000x11"
    canceled = {"value": False}
    finalized: list[int] = []

    def query(_symbol: str, order_id: int | None = None, **_kwargs: Any) -> dict[str, Any]:
        assert order_id is not None
        if not canceled["value"]:
            return _order(
                order_id,
                app.ACTIVE_TRADE.oco_target_client_order_id if order_id == 202 else app.ACTIVE_TRADE.oco_floor_client_order_id,
                "NEW",
                "10",
                price="10.20" if order_id == 202 else "10.055",
                order_list_id=800,
            )
        if order_id == 202:
            return _order(202, app.ACTIVE_TRADE.oco_target_client_order_id, "CANCELED", "10", order_list_id=800)
        return _order(203, app.ACTIVE_TRADE.oco_floor_client_order_id, "FILLED", "10", "10", price="10.055", order_list_id=800)

    def merge(row: dict[str, Any], *_args: Any) -> dict[str, Any]:
        if int(row.get("orderId", 0)) == 203 and str(row.get("status")) == "FILLED":
            app.ACTIVE_TRADE.cumulative_sell_qty = 10.0
        return row

    def finalize(row: dict[str, Any], **_kwargs: Any) -> bool:
        finalized.append(int(row["orderId"]))
        app.ACTIVE_TRADE = app.ActiveTrade()
        return True

    with patched(
        query_order=query,
        validate_market_sell_order=lambda *_a, **_k: {"quantity": D("10")},
        cancel_order_list=lambda *_a, **_k: canceled.__setitem__("value", True) or {},
        _merge_sell_execution_ledger_locked=merge,
        _finalize_active_trade_if_inventory_zero=finalize,
        place_spot_order=lambda **_k: (_ for _ in ()).throw(AssertionError("duplicate MARKET SELL")),
        save_runtime_state_locked=lambda *_a, **_k: True,
        require_runtime_state_persisted_locked=noop,
        log_event=noop,
    ):
        handled = app.exit_active_trade_with_market_sell("AAAUSDC", 202, "emergency_test", {})
    assert handled is True
    assert finalized == [203]
    assert app.ACTIVE_TRADE.status == "IDLE"


def _accounting(side: str, *, qty: str, quote: str, price: str) -> OrderAccounting:
    return OrderAccounting(
        side=side,
        base_asset="AAA",
        quote_asset="USDC",
        gross_base_qty=D(qty),
        quote_qty=D(quote),
        avg_price=D(price),
        base_commission_qty=D("0"),
        quote_commission_qty=D("0"),
        third_asset_commission_usdc=D("0"),
        total_commission_usdc=D("0"),
        net_base_qty=D(qty),
        fill_count=1 if D(qty) > 0 else 0,
        data_quality="EXACT_FILLS",
        commissions=(),
    )


def test_startup_recovers_exact_core_plus_one_runner_quantity_not_both_oco_legs() -> None:
    reset()
    core = _order(301, "core_AAA_1700000000x10", "NEW", "7", price="10.12")
    target = _order(302, "ocotarget_AAA_1700000000x11", "NEW", "3", price="10.20", order_list_id=800)
    floor = _order(303, "ocofloor_AAA_1700000000x11", "NEW", "3", price="10.055", order_list_id=800)
    floor["stopPrice"] = "10.074"
    linked = {
        "found": True,
        "buy_client_order_id": "revbuy_AAA_1700000000",
        "order": {
            "orderId": 101,
            "status": "FILLED",
            "transactTime": 1700000000000,
        },
        "accounting": _accounting("BUY", qty="10", quote="100", price="10"),
    }
    with patched(
        get_account_info=lambda: {"balances": [{"asset": "AAA", "free": "0", "locked": "10"}]},
        _summarize_binance_order=lambda row, *_a, **_k: (row, _accounting("SELL", qty="0", quote="0", price="0")),
        _recover_linked_buy_accounting_for_sell=lambda *_a, **_k: linked,
        get_ticker_price_decimal=lambda _symbol: D("10.10"),
        require_runtime_state_persisted_locked=noop,
        log_event=noop,
    ):
        handled = app._recover_open_core_runner_trade_from_orders([core, target, floor])
    assert handled is True
    assert app.ACTIVE_TRADE.runner_protection_mode == "CORE_RUNNER"
    assert D(str(app.ACTIVE_TRADE.protected_qty)) == D("10")
    assert D(str(app.ACTIVE_TRADE.runner_core_qty)) == D("7")
    assert D(str(app.ACTIVE_TRADE.runner_leg_qty)) == D("3")
    assert D(str(app.ACTIVE_TRADE.protected_qty)) != D("13")
    assert app.ACTIVE_TRADE.buy_price_estimated is False


def test_schema_v8_to_v9_adds_complete_staged_runner_recovery_contract() -> None:
    migrated, report = migrate_state_payload({"schema_version": 8, "active_trade": {"status": "IDLE"}})
    trade = migrated["active_trade"]
    assert CURRENT_SCHEMA_VERSION == 12 and migrated["schema_version"] == 12
    assert "v8_to_v9_staged_oco_core_runner_state" in report["migrations_applied"]
    for field in (
        "pending_runner_core_client_order_id",
        "pending_runner_transition_json",
        "staged_runner_transition_sequence",
        "runner_core_order_id",
        "runner_leg_qty",
    ):
        assert field in trade


def main() -> None:
    tests = [
        (name, value)
        for name, value in sorted(globals().items())
        if name.startswith("test_") and callable(value)
    ]
    for name, test in tests:
        try:
            test()
        except Exception as exc:
            raise AssertionError(f"{name} failed: {exc}") from exc
    print({"tekel_v82322_staged_oco_runner_tests": "ok", "tests": len(tests)})


if __name__ == "__main__":
    main()
