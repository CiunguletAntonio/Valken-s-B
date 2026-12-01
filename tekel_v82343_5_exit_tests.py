"""Regression cases from the 43.4 LIVE exit audit."""
from __future__ import annotations

from dataclasses import replace
from decimal import Decimal
import json
import time
from typing import Any

from tekel_staged_profit_runner import (
    ACTION_FALLBACK_LIMIT,
    ACTION_FULL_RUNNER,
    ACTION_KEEP_STANDARD,
    RunnerDecision,
    RunnerEvidence,
    decide_staged_runner,
)
from tekel_v8232_execution_reliability_tests import app, noop, patched, reset
from tekel_v82333_exact_oco_ui_runtime_tests import (
    _active_limit_trade,
    _open_limit_order,
    _strong_evidence,
)


D = Decimal


def _audited_edge_evidence() -> RunnerEvidence:
    # This yields score 7, probability .52 and a +2% OCO target.
    return replace(
        _strong_evidence(),
        relative_strength=False,
        fresh_ignition=False,
        continuation_score=2,
        expected_mfe_pct=D("0.020"),
        expected_mae_pct=D("0.0025"),
        pullback_from_peak_pct=D("0"),
    )


def _exact(
    evidence: RunnerEvidence,
    *,
    minimum_edge: str = "0.00020",
    transition_cost: str = "0.00025",
) -> RunnerDecision:
    return decide_staged_runner(
        current_stage=0,
        current_unrealized_pct=D("0.0125"),
        previous_floor_pct=D("0"),
        current_target_pct=D("0.020"),
        standard_target_pct=D("0.020"),
        roundtrip_fee_pct=D("0.0019"),
        transition_cost_pct=D(transition_cost),
        minimum_incremental_edge_pct=D(minimum_edge),
        medium_split_enabled=False,
        medium_runner_fraction=D("0.30"),
        evidence=evidence,
        runner_probability_calibrated=False,
        exact_profit_protection_contract=True,
    )


def test_audited_negative_incremental_oco_keeps_existing_target() -> None:
    decision = _exact(_audited_edge_evidence())
    assert decision.action == ACTION_KEEP_STANDARD
    assert decision.target_pct == D("0.020")
    assert decision.incremental_edge_pct == D("-0.00005")
    assert decision.reasons == ("exact_oco_incremental_edge_below_minimum_keep_confirmed_limit",)
    assert decision.to_dict()["continuation_probability_source"] == "heuristic_runner_evidence"


def test_positive_incremental_edge_must_meet_the_configured_minimum() -> None:
    evidence = _audited_edge_evidence()
    rejected = _exact(evidence, minimum_edge="0.00020", transition_cost="0.00010")
    accepted = _exact(evidence, minimum_edge="0.00010", transition_cost="0.00010")
    assert rejected.incremental_edge_pct == accepted.incremental_edge_pct == D("0.00010")
    assert rejected.action == ACTION_KEEP_STANDARD
    assert accepted.action == ACTION_FULL_RUNNER
    assert accepted.floor_pct == D("0.010")


def test_nonfinite_or_negative_exact_oco_economics_keep_protection() -> None:
    evidence = _strong_evidence()
    for decision in (
        _exact(evidence, minimum_edge="NaN"),
        _exact(evidence, transition_cost="Infinity"),
        _exact(evidence, transition_cost="-0.001"),
        _exact(replace(evidence, expected_mfe_pct=D("NaN"))),
        _exact(replace(evidence, expected_mae_pct=D("NaN"))),
    ):
        assert decision.action == ACTION_KEEP_STANDARD
        assert decision.target_pct == D("0.020")
        assert decision.blockers == ("runner_economics_invalid",)


def test_missing_market_data_and_unconfirmed_order_keep_existing_protection() -> None:
    strong = _strong_evidence()
    for evidence in (
        replace(strong, data_fresh=False),
        replace(strong, tape_available=False),
        replace(strong, depth_available=False),
        replace(strong, market_regime="unknown_stale_market_context"),
        replace(strong, exact_cost_basis=False),
        replace(strong, order_clean_new=False),
    ):
        decision = _exact(evidence)
        assert decision.action == ACTION_KEEP_STANDARD
        assert decision.target_pct == D("0.020")
        assert decision.to_dict()["continuation_probability_source"] == "not_evaluated"


def test_algo_stale_confirmation_cannot_complete_a_target_replacement() -> None:
    reset()
    app.ACTIVE_TRADE = _active_limit_trade()
    # The first ALGO vote had fresh data and weak buying tape (log.16.gz:4232).
    # The second vote lost tape availability (4233), but old code repriced (4238).
    weak = replace(_strong_evidence(), tape_buyer_continuation=False)
    stale = replace(weak, data_fresh=False, tape_available=False)
    decisions = iter((_exact(weak), _exact(stale), _exact(weak), _exact(weak)))
    fallback_actions: list[str] = []

    def build(_symbol: str, _order: dict[str, Any], _price: D) -> tuple[RunnerDecision, dict[str, Any]]:
        return next(decisions), {"combined_evidence_score": 4}

    def fallback(**kwargs: Any) -> bool:
        fallback_actions.append(kwargs["decision"].action)
        return True

    def unexpected_oco(**kwargs: Any) -> bool:
        raise AssertionError(f"unexpected OCO in weak tape scenario: {kwargs['decision']}")

    with patched(
        FIXED_LIMIT_EXIT_POLICY=False,
        TAKE_PROFIT_PCT=D("0.020"),
        STAGED_OCO_RUNNER_ENABLED=True,
        PROFIT_RUNNER_ENABLED=True,
        PROFIT_RUNNER_OCO_ENABLED=True,
        STAGED_OCO_EVAL_INTERVAL_SEC=0.0,
        STAGED_OCO_CONFIRMATION_CYCLES=2,
        get_market_snapshot=lambda _symbol: {"price": "10.125"},
        _build_staged_runner_decision=build,
        _execute_exact_fallback_limit_transition=fallback,
        _execute_staged_oco_transition=unexpected_oco,
        save_runtime_state_locked=lambda *args, **kwargs: True,
        log_event_delta=noop,
    ):
        order = _open_limit_order()
        assert app.maybe_manage_staged_profit_runner(order) is False
        assert app.ACTIVE_TRADE.staged_runner_confirmation_count == 1
        assert app.maybe_manage_staged_profit_runner(order) is False
        assert app.ACTIVE_TRADE.staged_runner_confirmation_count == 0
        assert app.ACTIVE_TRADE.target_sell_price == 10.2
        assert app.ACTIVE_TRADE.sell_order_id == 202
        assert not fallback_actions
        assert app.maybe_manage_staged_profit_runner(order) is False
        assert app.maybe_manage_staged_profit_runner(order) is True

    assert fallback_actions == [ACTION_FALLBACK_LIMIT]


def test_unobserved_or_expired_exact_runner_votes_cannot_complete_oco() -> None:
    reset()
    app.ACTIVE_TRADE = _active_limit_trade()
    decision = _exact(_strong_evidence())
    assert decision.action == ACTION_FULL_RUNNER
    transitions: list[str] = []
    market = {"price": "10.125", "age_sec": 0.0}

    def oco(**kwargs: Any) -> bool:
        transitions.append(kwargs["decision"].action)
        return True

    with patched(
        FIXED_LIMIT_EXIT_POLICY=False,
        TAKE_PROFIT_PCT=D("0.020"),
        STAGED_OCO_RUNNER_ENABLED=True,
        PROFIT_RUNNER_ENABLED=True,
        PROFIT_RUNNER_OCO_ENABLED=True,
        STAGED_OCO_EVAL_INTERVAL_SEC=0.0,
        STAGED_OCO_CONFIRMATION_CYCLES=2,
        get_market_snapshot=lambda _symbol: market,
        _build_staged_runner_decision=lambda *_: (decision, {"combined_evidence_score": 9}),
        _execute_staged_oco_transition=oco,
        save_runtime_state_locked=lambda *args, **kwargs: True,
        log_event_delta=noop,
        log_event=noop,
    ):
        order = _open_limit_order()
        assert not app.maybe_manage_staged_profit_runner(order)
        assert app.ACTIVE_TRADE.staged_runner_confirmation_count == 1
        market["age_sec"] = app.STAGED_OCO_DECISION_MAX_AGE_SEC + 1
        assert not app.maybe_manage_staged_profit_runner(order)
        assert app.ACTIVE_TRADE.staged_runner_confirmation_count == 0
        market["age_sec"] = 0.0
        assert not app.maybe_manage_staged_profit_runner(order)
        assert app.ACTIVE_TRADE.staged_runner_confirmation_count == 1
        app.ACTIVE_TRADE.staged_runner_last_eval_ts -= app.STAGED_OCO_DECISION_MAX_AGE_SEC + 1
        assert not app.maybe_manage_staged_profit_runner(order)
        assert app.ACTIVE_TRADE.staged_runner_confirmation_count == 1
        assert not transitions
        assert app.maybe_manage_staged_profit_runner(order)

    assert transitions == [ACTION_FULL_RUNNER]


def test_momentum_history_is_required_and_entry_calibration_is_not_runner_calibration() -> None:
    reset()
    app.ACTIVE_TRADE = _active_limit_trade()
    app.ACTIVE_TRADE.movement_type = "fresh_momentum_ignition"
    app.ACTIVE_TRADE.trade_path_profile_json = json.dumps({
        "calibration_applied": True,
        "calibration_sample_count": app.EXPECTANCY_CALIBRATION_MIN_GROUP_SAMPLES,
        "heuristic_not_calibrated_probability": False,
        "expected_mfe_p75_pct": 0.025,
    })
    micro = {
        "available": False,
        "age_sec": 0.2,
        "ret_10s": 0.001,
        "tape_profile": {"age_sec": 0.3},
        "depth_profile": {"age_sec": 0.3},
    }
    continuation = {
        "score": 9,
        "tape_available": True,
        "tape_buyer_continuation": True,
        "tape_quote_acceleration": 2.0,
        "depth_available": True,
        "depth_support": True,
        "micro_profile": micro,
    }
    market_context = {"ts": time.time(), "market_heat": "constructive_rotation"}
    with patched(
        META={**app.META, "market_context": market_context},
        _score_profit_continuation_profile=lambda *args: continuation,
        _current_data_quality_profile=lambda: {"state": app.DATA_HEALTHY, "action": "allow"},
        classify_market_stress=lambda *args, **kwargs: {"authority_valid": True, "state": "CONSTRUCTIVE"},
    ):
        stale, audit = app._build_staged_runner_decision("AAAUSDC", _open_limit_order(), D("10.125"))
        assert stale.action == ACTION_KEEP_STANDARD
        assert audit["evidence"]["data_fresh"] is False
        micro["available"] = True
        micro["tape_profile"]["age_sec"] = float("nan")
        invalid_age, audit = app._build_staged_runner_decision("AAAUSDC", _open_limit_order(), D("10.125"))
        assert invalid_age.action == ACTION_KEEP_STANDARD
        assert audit["evidence"]["data_fresh"] is False
        micro["tape_profile"]["age_sec"] = 0.3
        fresh, audit = app._build_staged_runner_decision("AAAUSDC", _open_limit_order(), D("10.125"))
        assert fresh.action == ACTION_FULL_RUNNER
        assert audit["entry_path_probability_calibrated"] is True
        assert audit["runner_probability_calibrated"] is False
        assert audit["decision"]["continuation_probability_source"] == "heuristic_runner_evidence"
