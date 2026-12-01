#!/usr/bin/env python3
from __future__ import annotations

from copy import deepcopy
from typing import Any, Dict, List
from unittest.mock import patch

import detection_intelligence as di
from tekel_lifecycle_gate import evaluate_lifecycle_gate
from tekel_unified_decision import (
    PATH_DELAYED,
    PATH_DIRECT,
    PATH_DISTRIBUTION,
    PATH_INSUFFICIENT,
    PATH_RETEST,
    PATH_SHAKEOUT,
)


def _series(n: int = 32, *, step_pct: float = 0.0003, wick_pct: float = 0.002, qv: float = 1000.0) -> Dict[str, List[float]]:
    opens: List[float] = []
    highs: List[float] = []
    lows: List[float] = []
    closes: List[float] = []
    quote_vol: List[float] = []
    price = 100.0
    for index in range(n):
        open_ = price
        close = open_ * (1.0 + step_pct)
        high = max(open_, close) * (1.0 + wick_pct)
        low = min(open_, close) * (1.0 - 0.002)
        opens.append(open_)
        highs.append(high)
        lows.append(low)
        closes.append(close)
        quote_vol.append(qv * (1.0 + 0.05 * index))
        price = close
    return {"open": opens, "high": highs, "low": lows, "close": closes, "quote_vol": quote_vol}


def _constructive_metrics() -> Dict[str, Any]:
    return {
        "breakout": True,
        "higher_low": True,
        "clean": 0.80,
        "upper_wick": 0.003,
        "dist_from_low_2h": 0.020,
        "vol_ratio": 1.50,
        "vol_ratio_2bars": 1.20,
        "f3h": 0.020,
        "f2h": 0.012,
        "f1h": 0.006,
        "f30m": 0.004,
        "score": 7.0,
    }


def test_detection_components_fail_closed_on_short_history() -> None:
    data = _series(4)
    metrics = _constructive_metrics()
    profile = di.build_detection_profile(data, metrics, "Possible Reversal", 2_000_000, 1_000_000, data)
    assert profile["entry_readiness"] == "not_ready"
    assert profile["seller_control"]["state"] == "unknown"
    assert profile["reclaim_quality"]["state"] == "unknown"
    assert profile["volume_quality"]["state"] == "unknown"
    assert profile["pair_confirmation"]["state"] == "unknown"


def test_constructive_reversal_profile_is_explainable_and_ready() -> None:
    data = _series()
    profile = di.build_detection_profile(data, _constructive_metrics(), "Confirmed Reversal", 2_000_000, 1_000_000, data)
    assert profile["entry_readiness"] == "high_confidence_ready"
    assert profile["seller_control"]["state"] == "strong"
    assert profile["reclaim_quality"]["state"] in {"constructive", "strong"}
    assert profile["volume_quality"]["state"] in {"constructive", "strong"}
    assert profile["pair_confirmation"]["state"] in {"acceptable", "confirmed"}
    assert profile["fake_bounce_risk"]["state"] in {"very_low", "low"}
    assert "seller_control_loss_detected" in profile["reasons"]


def test_pair_divergence_blocks_otherwise_constructive_profile() -> None:
    scan = _series(step_pct=0.0035)
    trade = _series(step_pct=-0.0015)
    profile = di.build_detection_profile(scan, _constructive_metrics(), "Confirmed Reversal", 2_000_000, 1_000_000, trade)
    assert profile["pair_confirmation"]["state"] == "divergent"
    assert profile["fake_bounce_risk"]["state"] in {"moderate", "high"}
    assert profile["entry_readiness"] == "not_ready"
    assert "pair_confirmation_divergent" in profile["block_reasons"]


def test_rejection_volume_is_not_mislabeled_as_participation() -> None:
    data = _series()
    data["open"][-1] = 101.0
    data["close"][-1] = 100.6
    data["high"][-1] = 102.5
    data["low"][-1] = 100.5
    metrics = _constructive_metrics()
    metrics.update({"vol_ratio": 2.0, "vol_ratio_2bars": 1.8, "upper_wick": 0.02})
    quality = di._volume_quality(data, metrics, 3_000_000, 2_000_000)
    assert quality["state"] == "rejection"
    assert "volume_appears_on_rejection" in quality["reasons"]


def test_fake_bounce_risk_accumulates_non_compensatory_failures() -> None:
    risk = di._fake_bounce_risk(
        {"breakout": False, "higher_low": False, "clean": 0.20, "upper_wick": 0.02, "dist_from_low_2h": 0.08},
        {"state": "not_lost"}, {"state": "missing"}, {"state": "weak"}, {"state": "divergent"},
    )
    assert risk["state"] == "high"
    assert risk["points"] >= 5
    assert "analysis_trade_pair_divergent" in risk["reasons"]


def test_fresh_ignition_candidate_requires_structure_and_pair_participation() -> None:
    data = _series()
    result = di.build_ignition_profile(data, _constructive_metrics(), 2_000_000, 1_000_000, data)
    assert result["is_candidate"] is True
    assert result["entry_readiness"] == "ready"
    assert result["compression"]["state"] in {"compressed", "acceptable"}
    assert result["ignition_impulse"]["state"] in {"constructive", "strong"}
    assert not result["block_reasons"]


def test_overextended_ignition_is_blocked() -> None:
    data = _series(step_pct=0.003)
    metrics = _constructive_metrics()
    metrics.update({"f3h": 0.10, "f30m": 0.04, "upper_wick": 0.02})
    result = di.build_ignition_profile(data, metrics, 2_000_000, 1_000_000, data)
    assert result["is_candidate"] is False
    assert result["entry_readiness"] == "not_ready"
    assert "impulse_not_constructive" in result["block_reasons"] or "high_fake_bounce_risk" in result["block_reasons"]


def test_reclaim_continuation_candidate_remains_watch_until_survival() -> None:
    data = _series()
    result = di.build_reclaim_continuation_profile(data, _constructive_metrics(), 2_000_000, 1_000_000, data)
    assert result["is_candidate"] is True
    assert result["entry_readiness"] in {"watch", "ready"}
    assert result["reclaim_continuation_structure"]["state"] in {"constructive", "strong"}
    assert result["reclaim_continuation_score"] >= 9


def test_reclaim_continuation_rejects_divergent_execution_pair() -> None:
    scan = _series(step_pct=0.0035)
    trade = _series(step_pct=-0.0015)
    result = di.build_reclaim_continuation_profile(scan, _constructive_metrics(), 2_000_000, 1_000_000, trade)
    assert result["is_candidate"] is False
    assert "pair_confirmation_divergent" in result["block_reasons"]


def test_movement_classifier_separates_signal_risk_and_absorption() -> None:
    base = di.build_detection_profile(_series(), _constructive_metrics(), "Confirmed Reversal", 2_000_000, 1_000_000, _series())
    reversal = di.classify_movement_context(_constructive_metrics(), "Confirmed Reversal", base, 2_000_000, 1_000_000)
    assert reversal["movement_family"] == "reversal"
    risk_profile = deepcopy(base)
    risk_profile["fake_bounce_risk"] = {"state": "high"}
    risk = di.classify_movement_context({**_constructive_metrics(), "upper_wick": 0.03}, "No Signal", risk_profile, 2_000_000, 1_000_000)
    assert risk["movement_family"] == "risk"
    absorption_profile = deepcopy(base)
    absorption_profile["volume_quality"] = {"state": "quiet_absorption"}
    absorption_profile["fake_bounce_risk"] = {"state": "low"}
    absorption = di.classify_movement_context(_constructive_metrics(), "No Signal", absorption_profile, 2_000_000, 1_000_000)
    assert absorption["movement_family"] == "absorption"


def _alert_profile(readiness: str = "ready", phase: str = "maturing_control_shift") -> Dict[str, Any]:
    return {
        "entry_readiness": readiness,
        "phase": phase,
        "fake_bounce_risk": {"state": "low"},
        "pair_confirmation": {"state": "confirmed"},
        "seller_control": {"state": "constructive"},
        "volume_quality": {"state": "constructive"},
        "reclaim_quality": {"state": "constructive"},
    }


def test_alert_lifecycle_matures_then_becomes_buy_ready() -> None:
    first = di.evaluate_alert_lifecycle(
        {"first_seen_ts": 100.0, "first_price": 100.0, "cycles_seen": 0, "alert_state": "NEW"},
        100.2, "Possible Reversal", _alert_profile(), 110.0, 20.0, 2, -0.01, False,
    )
    assert first["alert_state"] == "WATCHING"
    second_alert = {**first, "first_seen_ts": 100.0, "first_price": 100.0, "alert_state": first["alert_state"]}
    second = di.evaluate_alert_lifecycle(second_alert, 100.4, "Possible Reversal", _alert_profile(), 125.0, 20.0, 2, -0.01, False)
    assert second["alert_state"] == "BUY_READY"
    assert second["buy_allowed"] is True


def test_alert_lifecycle_deterioration_is_immediate() -> None:
    result = di.evaluate_alert_lifecycle(
        {"first_seen_ts": 100.0, "first_price": 100.0, "cycles_seen": 4, "alert_state": "BUY_READY", "last_buy_ready_ts": 110.0},
        98.0, "Possible Reversal", _alert_profile(), 120.0, 10.0, 2, -0.01, False,
    )
    assert result["alert_state"] == "DETERIORATED"
    assert result["buy_allowed"] is False
    assert result["buy_ready_hysteresis_hold"] is False


def test_alert_lifecycle_hysteresis_never_creates_buy_permission() -> None:
    result = di.evaluate_alert_lifecycle(
        {"first_seen_ts": 100.0, "first_price": 100.0, "cycles_seen": 4, "alert_state": "BUY_READY", "last_buy_ready_ts": 119.0},
        100.2, "Possible Reversal", _alert_profile("watch"), 120.0, 10.0, 2, -0.01, False,
        buy_ready_hysteresis_enabled=True, buy_ready_soft_exit_grace_sec=30.0, buy_ready_soft_exit_confirm_cycles=2,
    )
    assert result["alert_state"] == "BUY_READY"
    assert result["raw_alert_state"] == "MATURING"
    assert result["buy_allowed"] is False
    assert result["buy_ready_hysteresis_hold"] is True


def test_alert_lifecycle_structural_recovery_is_explicit() -> None:
    result = di.evaluate_alert_lifecycle(
        {"first_seen_ts": 100.0, "first_price": 100.0, "cycles_seen": 3, "alert_state": "DETERIORATED", "max_drift_from_first": 0.006},
        100.6, "Possible Reversal", _alert_profile(), 130.0, 10.0, 2, -0.01, False,
        deteriorated_recovery_drift=0.004, deteriorated_recovery_cycles=2,
    )
    assert result["recovery_ok"] is True
    assert result["alert_state"] == "BUY_READY"
    assert result["buy_allowed"] is True


def test_quiet_absorption_can_mature_but_not_immediately() -> None:
    profile = _alert_profile("watch", "quiet_absorption_continuation")
    profile["volume_quality"] = {"state": "quiet_absorption"}
    result = di.evaluate_alert_lifecycle(
        {"first_seen_ts": 100.0, "first_price": 100.0, "cycles_seen": 3, "alert_state": "MATURING", "min_drift_from_first": 0.001},
        100.7, "No Signal", profile, 140.0, 20.0, 3, -0.01, False,
        quiet_absorption_ready_drift=0.005, quiet_absorption_min_cycles=3,
    )
    # Status outside the canonical signal set is deliberately fail-closed.
    assert result["alert_state"] == "DETERIORATED"
    result2 = di.evaluate_alert_lifecycle(
        {"first_seen_ts": 100.0, "first_price": 100.0, "cycles_seen": 3, "alert_state": "MATURING", "min_drift_from_first": 0.001},
        100.7, "Reclaim Continuation", profile, 140.0, 20.0, 3, -0.01, False,
        quiet_absorption_ready_drift=0.005, quiet_absorption_min_cycles=3,
    )
    assert result2["alert_state"] == "BUY_READY"
    assert result2["quiet_absorption_continuation"] is True


def _candidate(movement_type: str = "reclaim_continuation") -> Dict[str, Any]:
    return {
        "movement_type": movement_type,
        "status": "Reclaim Continuation" if movement_type == "reclaim_continuation" else "Fresh Momentum Ignition",
        "entry_readiness": "ready",
        "volume_state": "constructive",
        "age_sec": 120.0,
        "buy_ready_age_sec": 30.0,
        "drift_from_first": 0.004,
        "max_drift_from_first": 0.006,
        "min_drift_from_first": -0.001,
        "upper_wick": 0.003,
        "f30m": 0.006,
    }


def _instant() -> Dict[str, Any]:
    return {
        "ret_10s": 0.0015,
        "ret_30s": 0.0010,
        "ret_60s": 0.0015,
        "price_position_0_1": 0.72,
        "pullback_from_peak_pct": 0.001,
        "reawakening_now": True,
        "micro_retest_confirmed": False,
        "current_price_expansion_now": True,
        "historical_drift_only": False,
        "quiet_execution_confirmed": True,
        "peak_chase_now": False,
        "depth_sell_pressure": False,
        "tape_sell_pressure": False,
        "depth_fading_now": False,
        "tape_available": True,
        "tape_quote_10s": 300.0,
        "tape_quote_30s": 800.0,
        "tape_quote_60s": 1600.0,
        "tape_buy_ratio_10s": 0.70,
        "tape_buy_ratio_30s": 0.65,
        "tape_buy_ratio_60s": 0.60,
        "tape_ret_30s": 0.0008,
        "tape_ret_60s": 0.0012,
        "tape_quote_acceleration": 1.20,
        "depth_available": True,
        "depth_imbalance": 0.18,
        "bid_notional_change_10s": 0.10,
        "ask_notional_change_10s": 0.02,
        "top_ask_ratio": 0.25,
        "microbook_support": True,
        "bid_refill_now": True,
    }


def _gate_config() -> Dict[str, Any]:
    return {
        "enabled": True,
        "require_durability_for_buy": True,
        "min_expected_mfe_pct": 0.003,
        "allow_phases": ["FRESH_IGNITION", "EARLY_CONTINUATION", "CONTROLLED_RETEST", "SECOND_CYCLE"],
        "trade_path": {},
        "net_expectancy": {},
    }


def _path(classification: str, *, action: str = "allow", expected_mfe: float = 0.008) -> Dict[str, Any]:
    return {
        "classification": classification,
        "action": action,
        "reject_reasons": [] if action == "allow" else ["path_not_ready"],
        "expected_mfe_p50_pct": expected_mfe,
        "expected_mfe_p75_pct": expected_mfe + 0.002,
        "expected_mae_p50_pct": 0.003,
        "expected_time_to_mfe_sec": 900,
    }


def _expectancy(action: str = "allow") -> Dict[str, Any]:
    return {"action": action, "reasons": [] if action == "allow" else ["net_edge_insufficient"], "net_expectancy_pct": 0.003}


def _evaluate_with_path(classification: str, *, candidate: Dict[str, Any] | None = None, instant: Dict[str, Any] | None = None, path_action: str = "allow", expectancy_action: str = "allow") -> Dict[str, Any]:
    with patch("tekel_lifecycle_gate.assess_trade_path", return_value=_path(classification, action=path_action)), patch(
        "tekel_lifecycle_gate.build_net_executable_expectancy", return_value=_expectancy(expectancy_action)
    ):
        return evaluate_lifecycle_gate(candidate or _candidate(), instant or _instant(), _gate_config())


def test_lifecycle_gate_disabled_is_transparent_allow() -> None:
    result = evaluate_lifecycle_gate({}, {}, {"enabled": False})
    assert result["enabled"] is False
    assert result["action"] == "allow"
    assert result["phase"] == "DISABLED"


def test_lifecycle_direct_continuation_allows_only_with_durability() -> None:
    result = _evaluate_with_path(PATH_DIRECT)
    assert result["phase"] == "EARLY_CONTINUATION"
    assert result["durable_confirmation"] is True
    assert result["action"] == "allow"
    assert result["verdict"] == "ALLOW"


def test_lifecycle_missing_durability_waits() -> None:
    instant = _instant()
    instant.update({"tape_quote_30s": 10.0, "tape_quote_60s": 20.0, "depth_available": False})
    result = _evaluate_with_path(PATH_DIRECT, instant=instant)
    assert result["durable_confirmation"] is False
    assert result["action"] == "watch"
    assert result["verdict"] == "WAIT_DURABILITY"


def test_lifecycle_path_reclassifies_direct_phase_to_controlled_retest() -> None:
    result = _evaluate_with_path(PATH_RETEST)
    assert result["phase"] == "CONTROLLED_RETEST"
    assert result["reclaim_subtype"] == "path_confirmed_controlled_retest"
    assert result["action"] == "allow"


def test_lifecycle_shakeout_delayed_and_insufficient_paths_wait() -> None:
    expected = {
        PATH_SHAKEOUT: "WAIT_SHAKEOUT_RETEST",
        PATH_DELAYED: "WAIT_DURABILITY",
        PATH_INSUFFICIENT: "WAIT_DURABILITY",
    }
    for classification, phase in expected.items():
        result = _evaluate_with_path(classification)
        assert result["phase"] == phase
        assert result["action"] == "watch"


def test_lifecycle_distribution_is_non_compensatory_reject() -> None:
    result = _evaluate_with_path(PATH_DISTRIBUTION)
    assert result["phase"] == "FAILED_RECLAIM"
    assert result["action"] == "watch"
    assert result["verdict"] == "REJECT_FAILED_RECLAIM"


def test_lifecycle_old_historical_reclaim_is_rejected_even_with_strong_flow() -> None:
    candidate = _candidate()
    candidate.update({"age_sec": 2000.0, "buy_ready_age_sec": 1000.0})
    instant = _instant()
    instant.update({"historical_drift_only": True, "reawakening_now": False, "current_price_expansion_now": False})
    result = _evaluate_with_path(PATH_DIRECT, candidate=candidate, instant=instant)
    assert result["phase"] == "LATE_RECLAIM"
    assert result["action"] == "watch"
    assert result["verdict"] == "REJECT_LATE_RECLAIM"


def test_lifecycle_peak_chase_cannot_be_rescued_by_tape() -> None:
    candidate = _candidate("fresh_momentum_ignition")
    candidate.update({"max_drift_from_first": 0.03, "age_sec": 2000.0})
    instant = _instant()
    instant.update({"price_position_0_1": 0.98, "peak_chase_now": True, "micro_retest_confirmed": False})
    result = _evaluate_with_path(PATH_DIRECT, candidate=candidate, instant=instant)
    assert result["phase"] == "PEAK_CHASE"
    assert result["verdict"] == "REJECT_PEAK_CHASE"
    assert result["action"] == "watch"


def test_lifecycle_path_and_net_expectancy_can_each_hold_entry() -> None:
    path_wait = _evaluate_with_path(PATH_DIRECT, path_action="watch")
    assert path_wait["verdict"] == "WAIT_TRADE_PATH"
    net_wait = _evaluate_with_path(PATH_DIRECT, expectancy_action="watch")
    assert net_wait["verdict"] == "WAIT_NET_EXPECTANCY"


def test_lifecycle_post_loss_requires_retest_or_fresh_second_cycle() -> None:
    candidate = _candidate()
    candidate["post_loss_reentry_allowed"] = True
    weak = _instant()
    weak.update({"micro_retest_confirmed": False, "reawakening_now": False, "current_price_expansion_now": False})
    waiting = _evaluate_with_path(PATH_DIRECT, candidate=candidate, instant=weak)
    assert waiting["phase"] == "WAIT_SHAKEOUT_RETEST"
    assert waiting["action"] == "watch"
    fresh = _instant()
    fresh.update({"micro_retest_confirmed": True})
    candidate["max_drift_from_first"] = 0.01
    candidate["drift_from_first"] = 0.006
    controlled = _evaluate_with_path(PATH_RETEST, candidate=candidate, instant=fresh)
    assert controlled["phase"] == "CONTROLLED_RETEST"


def main() -> None:
    tests = [value for name, value in sorted(globals().items()) if name.startswith("test_") and callable(value)]
    for test in tests:
        test()
    print({"tekel_v82312_detection_lifecycle_tests": "ok", "tests": len(tests)})


if __name__ == "__main__":
    main()
