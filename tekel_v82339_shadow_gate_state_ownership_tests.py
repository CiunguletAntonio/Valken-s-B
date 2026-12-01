#!/usr/bin/env python3
from __future__ import annotations

import copy
import tempfile
from decimal import Decimal
from pathlib import Path
from typing import Any

from tekel_gate_matrix import make_decision, summarize_gate_matrix, attach_live_first_blocker
from tekel_research_outcomes import ResearchOutcomeTracker
from tekel_state_ownership import (
    arm_recovery_transition,
    clear_recovery_transition,
    classify_persisted_symbol_exchange_truth,
    recovery_invariant_snapshot,
)
from tekel_v8232_execution_reliability_tests import app, patched, reset, noop


def _candidate() -> dict[str, Any]:
    return {
        "symbol": "TEST",
        "scan_symbol": "TESTUSDT",
        "trade_symbol": "TESTUSDC",
        "decision_trace_id": "trace-1",
        "opportunity_cycle_id": "cycle-1",
        "status": "Reclaim Continuation",
        "movement_type": "reclaim_continuation",
        "movement_family": "continuation",
        "buy_allowed_by_maturity": True,
        "maturity_reason": "ready",
        "fake_bounce_risk": "low",
        "pair_confirmation": "strong",
        "liquidity_profile": {"immediate_ok": True, "reasons": [], "state": "ok"},
        "volume_vitality_profile": {"immediate_ok": True, "reasons": [], "state": "constructive"},
        "entry_drawdown_profile": {"risk": "low", "points": 0, "reasons": []},
        "stale_opportunity_rebase_profile": {"rebase_required": False, "reasons": []},
        "entry_readiness": "high_confidence_ready",
        "alert_state": "BUY_READY",
        "trade_qv24h": 10_000_000.0,
        "qv24h": 20_000_000.0,
        "drift_from_first": 0.01,
        "max_drift_from_first": 0.012,
        "min_drift_from_first": 0.0,
        "upper_wick": 0.001,
        "f30m": 0.01,
        "f1h": 0.02,
        "score": 12.0,
    }


def test_gate_matrix_unique_and_redundant_veto_semantics() -> None:
    auth = {"authority": "HARD_GATE", "decision_effect": "can_block_buy", "owner_target": "strategy/admission", "live_authority": True}
    one = summarize_gate_matrix([
        make_decision(stage="a", gate="A", blocked=True, reasons=["x"], authority=auth),
        make_decision(stage="b", gate="B", blocked=False, authority=auth),
    ])
    assert one["unique_veto_at_decision"] is True
    assert one["redundant_veto_at_decision"] is False
    assert one["blocker_stages"] == ["a"]

    two = summarize_gate_matrix([
        make_decision(stage="a", gate="A", blocked=True, reasons=["x"], authority=auth),
        make_decision(stage="b", gate="B", blocked=True, reasons=["y"], authority=auth),
    ])
    assert two["unique_veto_at_decision"] is False
    assert two["redundant_veto_at_decision"] is True
    assert two["blocker_stages"] == ["a", "b"]
    linked = attach_live_first_blocker(two, stage="a", reason="reason-a")
    assert linked["live_matches_shadow_first"] is True


def test_state_owner_transition_contracts_are_pure_and_explainable() -> None:
    arm = arm_recovery_transition(
        previous_required=False,
        previous_reason="",
        next_reason="exchange_identity_unknown",
        now_ts=100.0,
        existing_armed_ts=0.0,
    )
    assert arm.required is True and arm.armed_ts == 100.0 and arm.should_log is True
    same = arm_recovery_transition(
        previous_required=True,
        previous_reason="exchange_identity_unknown",
        next_reason="exchange_identity_unknown",
        now_ts=120.0,
        existing_armed_ts=100.0,
    )
    assert same.armed_ts == 100.0 and same.should_log is False
    clear = clear_recovery_transition(
        previous_required=True,
        previous_reason="exchange_identity_unknown",
        now_ts=130.0,
        armed_ts=100.0,
    )
    assert clear.required is False and clear.duration_sec == 30.0 and clear.should_log is True


def test_exchange_truth_classifies_missing_symbol_only_after_account_evidence() -> None:
    clean = classify_persisted_symbol_exchange_truth(
        symbol="AAAUSDC", base_asset="AAA", symbol_present_in_exchange_universe=False,
        matching_open_order_count=0, base_free=Decimal("0"), base_locked=Decimal("0"),
    )
    assert clean.action == "CLEAR_STALE_LOCAL_STATE"
    assert clean.may_clear_local_state is True
    exposed = classify_persisted_symbol_exchange_truth(
        symbol="AAAUSDC", base_asset="AAA", symbol_present_in_exchange_universe=False,
        matching_open_order_count=0, base_free=Decimal("1"), base_locked=Decimal("0"),
    )
    assert exposed.action == "HARD_RECOVERY"
    assert exposed.has_exposure is True
    present = classify_persisted_symbol_exchange_truth(
        symbol="BTCUSDC", base_asset="BTC", symbol_present_in_exchange_universe=True,
        matching_open_order_count=0, base_free=Decimal("0"), base_locked=Decimal("0"),
    )
    assert present.action == "NORMAL_RECONCILIATION"


def test_recovery_invariant_detects_orphan_lock_without_auto_clearing() -> None:
    snap = recovery_invariant_snapshot(
        active_status="IDLE", recovery_required=True,
        recovery_reason="unknown_exchange_state", persistence_healthy=True,
    )
    assert snap["healthy"] is False
    assert "idle_with_recovery_lock" in snap["violations"]


def test_app_recovery_set_clear_delegates_to_state_owner_and_preserves_fail_closed_semantics() -> None:
    reset()
    app.META["state_recovery_armed_ts"] = 0.0
    with patched(log_event=noop):
        app.set_state_recovery_required_locked("unit_test_uncertainty")
        assert app.STATE_RECOVERY_REQUIRED is True
        assert app.STATE_RECOVERY_REASON == "unit_test_uncertainty"
        assert app.ACTIVE_TRADE.quantity_reconciliation_required is True
        assert app.trade_start_block_reason_locked() == "state_recovery_required"
        app.clear_state_recovery_locked("unit_test_reconciled")
    assert app.STATE_RECOVERY_REQUIRED is False
    assert app.STATE_RECOVERY_REASON == ""
    assert app.ACTIVE_TRADE.quantity_reconciliation_required is False


def test_shadow_all_gates_evaluates_downstream_after_first_veto_without_mutating_candidate() -> None:
    candidate = _candidate()
    original_meta = copy.deepcopy(app.META)

    instant = {
        "state": "ready", "action": "allow", "risk": "low", "reasons": [],
        "entry_verdict": "ALLOW", "entry_verdict_reasons": [],
        "lifecycle_gate_profile": {"action": "allow", "phase": "CONTROLLED_RETEST", "verdict": "ALLOW", "reclaim_subtype": "controlled", "trade_path_profile": {}},
        "lifecycle_phase": "CONTROLLED_RETEST", "lifecycle_verdict": "ALLOW", "lifecycle_reclaim_subtype": "controlled",
    }

    def fake_sync(shadow: dict[str, Any], inst: dict[str, Any], **_kwargs: Any) -> dict[str, Any]:
        shadow["trade_path_profile"] = {"action": "allow", "classification": app.PATH_DIRECT, "directness_score": 90.0}
        shadow["net_expectancy_profile"] = {"action": "allow", "net_expectancy_pct": 0.4}
        shadow["data_quality_profile"] = {"action": "allow", "state": "HEALTHY", "reasons": []}
        shadow["lifecycle_gate_profile"] = inst["lifecycle_gate_profile"]
        shadow["lifecycle_phase"] = "CONTROLLED_RETEST"
        shadow["lifecycle_verdict"] = "ALLOW"
        return shadow

    # First gate (advanced detection) blocks; later canonical gate also blocks.
    candidate["buy_allowed_by_maturity"] = False
    candidate["maturity_reason"] = "waiting_for_maturity"
    original = copy.deepcopy(candidate)
    with patched(
        _post_sell_reentry_profile_locked=lambda *_a, **_k: {"blocked": False, "allowed": False, "reason": "no_reentry_constraint"},
        _classify_instant_execution_trigger=lambda *_a, **_k: copy.deepcopy(instant),
        _volume_live_confirmation_block=lambda *_a, **_k: {"blocked": False, "reason": "confirmed", "tape_ok": True, "depth_ok": True, "trigger_ok": True},
        _entry_drawdown_live_revalidation_block=lambda *_a, **_k: {"blocked": False, "reason": "not_required"},
        _sync_unified_candidate_profiles=fake_sync,
        _canonical_candidate_admission_block=lambda *_a, **_k: {"blocked": True, "blocked_reason": "canonical_net_expectancy_watch", "reasons": ["synthetic_expectancy_veto"], "path_action": "allow", "expectancy_action": "watch"},
        _market_regime_candidate_admission_block=lambda *_a, **_k: {"blocked": False, "reasons": [], "market_state": "NORMAL", "market_heat": "constructive"},
        _instant_execution_should_block=lambda *_a, **_k: False,
        _tradeability_profile_snapshot_locked=lambda: {"state": "NORMAL", "action": "normal", "reasons": []},
        _adaptive_risk_recovery_profile_snapshot_locked=lambda *_a, **_k: {"state": "NORMAL", "admission_tier": "normal", "reasons": []},
        evaluate_recovery_candidate=lambda *_a, **_k: {"blocked": False, "reasons": [], "requirements": {}, "observed": {}},
        _playbook_performance_profile_locked=lambda *_a, **_k: {"blocked": False, "status": "NORMAL", "reason": "ok", "signature": "x", "sample_count": 0},
    ):
        matrix = app._shadow_all_candidate_gates_locked(candidate)

    assert candidate["buy_allowed_by_maturity"] is False
    # Caller candidate is untouched except for no shadow attachment because we
    # invoked the pure evaluator directly.
    assert {k: candidate[k] for k in original if k in candidate} == original
    assert matrix["decision_effect"] == "research_only_no_live_authority"
    assert "advanced_detection" in matrix["blocker_stages"]
    assert "canonical_admission" in matrix["blocker_stages"]
    assert matrix["redundant_veto_at_decision"] is True
    assert matrix["unique_veto_at_decision"] is False
    # Pure snapshots must not publish tradeability/adaptive state into META.
    assert app.META == original_meta


def test_shadow_matrix_attaches_live_first_veto_to_counterfactual_metadata() -> None:
    candidate = _candidate()
    candidate["shadow_gate_matrix"] = summarize_gate_matrix([
        make_decision(stage="advanced_detection", gate="advanced", blocked=True, reasons=["x"], authority=app.decision_authority_fields("advanced_detection")),
        make_decision(stage="canonical_admission", gate="canonical", blocked=False, authority=app.decision_authority_fields("canonical_admission")),
    ])
    compact = app._compact_shadow_gate_matrix(candidate, live_stage="advanced_detection", live_reason="advanced_detection_watch")
    assert compact["live_first_blocker_stage"] == "advanced_detection"
    assert compact["live_matches_shadow_first"] is True
    assert compact["unique_veto_at_decision"] is True




def test_shadow_observability_failure_cannot_block_live_candidate_flow() -> None:
    candidate = _candidate()
    before = copy.deepcopy(candidate)
    with patched(
        _shadow_all_candidate_gates_locked=lambda *_a, **_k: (_ for _ in ()).throw(RuntimeError("synthetic_shadow_failure")),
        log_event_delta=lambda *_a, **_k: (_ for _ in ()).throw(RuntimeError("synthetic_log_failure")),
    ):
        matrix = app._attach_shadow_gate_matrix_locked(candidate)
    assert matrix["decision_effect"] == "research_only_no_live_authority"
    assert matrix["error_count"] == 1
    assert matrix["error_stages"] == ["shadow_matrix_root"]
    assert "synthetic_shadow_failure" in matrix["root_error"]
    assert "synthetic_log_failure" in matrix["telemetry_log_error"]
    assert matrix["evaluation_duration_ms"] >= 0.0
    # Only research telemetry may be attached; all pre-existing live candidate
    # fields must remain identical.
    assert {k: candidate[k] for k in before} == before


def test_research_outcome_preserves_shadow_veto_attribution() -> None:
    with tempfile.TemporaryDirectory(prefix="tekel-v82339-outcome-") as tmp:
        tracker = ResearchOutcomeTracker(
            Path(tmp) / "state.json",
            Path(tmp) / "journal.jsonl",
            fee_rate=Decimal("0"),
            slippage_pct=Decimal("0"),
            max_hold_sec=3600.0,
            single_slot_enabled=False,
        )
        candidate = _candidate()
        candidate.update({
            "blocked_reason": "advanced_detection_watch",
            "blocked_stage": "advanced_detection",
            "blocked_authority": app.decision_authority_fields("advanced_detection"),
            "all_blocking_gate_stages": ["advanced_detection"],
            "unique_veto_at_decision": True,
            "redundant_veto_at_decision": False,
            "live_matches_shadow_first": True,
            "shadow_gate_matrix": {
                "blocker_count": 1,
                "blocker_stages": ["advanced_detection"],
                "unique_veto_at_decision": True,
                "redundant_veto_at_decision": False,
                "shadow_first_blocker_stage": "advanced_detection",
                "live_first_blocker_stage": "advanced_detection",
                "live_matches_shadow_first": True,
                "decisions": [],
            },
            "trade_path_profile": {"classification": app.PATH_DIRECT},
            "net_expectancy_profile": {"probability_tp_before_invalidation": 0.6},
        })
        opened = tracker.record_decision(
            decision_key="shadow-veto-1",
            candidate=candidate,
            instant_profile={},
            entry_bid=Decimal("100"),
            entry_ask=Decimal("100"),
            entry_last=Decimal("100"),
            target_pct=Decimal("0.02"),
            invalidation_pct=Decimal("-0.04"),
            ts=1000.0,
        )
        assert opened["created"] is True
        completed = tracker.mark_prices({"TESTUSDC": {"bid": "102.1", "last": "102.1"}}, ts=1010.0)
        assert len(completed) == 1
        row = completed[0]
        assert row["first_terminal"] == "TARGET"
        assert row["unique_veto_at_decision"] is True
        assert row["redundant_veto_at_decision"] is False
        assert row["all_blocking_gate_stages"] == ["advanced_detection"]
        assert row["shadow_gate_matrix"]["live_first_blocker_stage"] == "advanced_detection"


def test_v82339_keeps_core_trading_contract_frozen() -> None:
    assert app.APP_VERSION == "TEKEL_V8_23_43_8_STREAM_TIME_ADMISSION_CONTRACTS"
    assert app.TRADE_BALANCE_PCT == Decimal("0.98")
    assert app.OCO_DECISION_TRIGGER_PCT == Decimal("0.012")
    assert app.FALLBACK_TARGET_MIN_PCT == Decimal("0.012")
    assert app.FALLBACK_TARGET_MAX_PCT == Decimal("0.015")
    assert app.OCO_TARGET_MIN_PCT == Decimal("0.020")
    assert app.OCO_TARGET_MAX_PCT == Decimal("0.025")
    assert app.OCO_STOP_TRIGGER_PCT == Decimal("0.010")


def main() -> None:
    tests = [value for name, value in sorted(globals().items()) if name.startswith("test_") and callable(value)]
    for test in tests:
        test()
        print(f"PASS {test.__name__}")
    print(f"TEKEL V8.23.39 shadow-gate/state-ownership regressions: {len(tests)}/{len(tests)} PASS")


if __name__ == "__main__":
    main()
