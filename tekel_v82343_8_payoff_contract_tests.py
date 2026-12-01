"""V43.8 path identity and observation-only payoff-contract regressions."""
from __future__ import annotations

from copy import deepcopy
import json
import math
from typing import Any

from tekel_adaptive_risk_recovery import (
    classify_market_stress,
    evaluate_market_regime_entry,
    market_regime_entry_requirements,
)
from tekel_payoff_feasibility import build_payoff_feasibility_profile
from tekel_unified_decision import (
    PATH_DELAYED,
    PATH_DELAYED_LEGACY,
    PATH_DIRECT,
    PATH_RETEST,
    build_net_executable_expectancy,
    normalize_trade_path_classification,
    normalized_candidate_state,
)


def _config() -> dict[str, Any]:
    return {
        "enabled": True, "target_pct": 0.015, "fee_rate": 0.001,
        "minimum_net_edge_pct": 0.0006, "minimum_probability": 0.48,
        "slippage_buffer_pct": 0.00035, "uncertainty_buffer_pct": 0.0004,
        "spread_cost_fraction": 0.5, "heuristic_prior_probability": 0.55,
        "heuristic_probability_weight": 0.5, "heuristic_probability_cap": 0.68,
        "minimum_adverse_target_fraction": 0.75, "minimum_adverse_pct": 0.015,
        "minimum_calibrated_samples": 20,
    }


def _regime_config() -> dict[str, Any]:
    return {
        "enabled": True, "minimum_net_edge_pct": 0.0006,
        "moderate_risk_edge_premium_pct": 0.0004,
        "high_risk_edge_premium_pct": 0.0008,
        "severe_risk_edge_premium_pct": 0.0012,
    }


def _market(branch: str, now: float = 100_000.0) -> dict[str, Any]:
    market = {
        "ts": now, "pairs_seen": 246, "positive_30m_ratio": 0.2,
        "positive_1h_ratio": 0.15, "negative_30m_ratio": 0.05,
        "weak_30m_ratio": 0.005, "weak_1h_ratio": 0.01,
        "strong_30m_ratio": 0.02, "dispersion_30m_pct": 0.004,
        "market_heat": "constructive_rotation",
        "top_30m": [{"symbol": "TEST", "trade_symbol": "TESTUSDC"}],
    }
    if branch == "MIXED_ROTATION":
        market.update(positive_30m_ratio=0.11, positive_1h_ratio=0.12,
                      negative_30m_ratio=0.13, market_heat="mixed")
    elif branch == "COLD_SELECTIVE":
        market.update(positive_30m_ratio=0.03, positive_1h_ratio=0.04,
                      negative_30m_ratio=0.3, market_heat="cold_or_distribution")
    elif branch == "BROAD_SELL_OFF":
        market.update(weak_30m_ratio=0.1, market_heat="cold_or_distribution")
    elif branch == "CHAOTIC_ROTATION":
        market.update(positive_30m_ratio=0.1, weak_30m_ratio=0.04,
                      strong_30m_ratio=0.06, dispersion_30m_pct=0.008,
                      market_heat="mixed")
    elif branch == "HOT_ROTATION":
        market.update(market_heat="hot_rotation")
    elif branch == "UNKNOWN_STALE":
        market.update(ts=now - 1000, market_heat="hot_rotation")
    return market


def _candidate(classification: str = PATH_RETEST, risk: str = "low") -> dict[str, Any]:
    return {
        "symbol": "TEST", "trade_symbol": "TESTUSDC", "signal_age_sec": 10,
        "trade_path_profile": {"classification": classification, "action": "allow",
                               "directness_score": 90, "shakeout_risk_score": 0,
                               "distribution_risk_score": 0, "at_local_peak": False},
        "net_expectancy_profile": {"action": "allow", "net_expectancy_pct": 0.0007,
                                   "probability_tp_before_invalidation": 0.615,
                                   "net_edge_upper_bound_at_current_cost_pct": 0.0007},
        "instant_execution_profile": {"action": "allow", "tape_available": True,
                                      "depth_available": True, "microbook_support": True,
                                      "micro_retest_confirmed": True,
                                      "tape_buy_ratio_10s": 0.75, "tape_buy_ratio_30s": 0.7,
                                      "tape_trades_30s": 30, "tape_quote_10s": 200,
                                      "tape_quote_30s": 600, "bid_notional_change_10s": 0},
        "entry_drawdown_profile": {"risk": risk},
    }


def _best(config: dict[str, Any], spread: float = 0, calibrated: bool = False,
          samples: int = 0) -> dict[str, Any]:
    return build_net_executable_expectancy({
        "expected_mfe_p50_pct": max(1, config["target_pct"]),
        "expected_mfe_p75_pct": max(1, config["target_pct"]), "expected_mae_p50_pct": 0,
        "heuristic_probability_tp_before_invalidation": 1,
        "calibration_applied": calibrated, "calibration_sample_count": samples,
    }, {"spread_pct": spread}, config)


def test_default_contract_reports_the_actual_heuristic_reachability() -> None:
    result = build_payoff_feasibility_profile(_config(), _regime_config())
    assert result["observation_only"] is True and result["entry_authority"] is False
    assert result["status"] == "PARTIALLY_FEASIBLE"
    assert math.isclose(result["model_probability_ceiling"], 0.615)
    assert result["net_edge_upper_bound_at_current_cost_pct"] == 0.0007
    assert math.isclose(result["theoretical_canonical_spread_budget_pct"], 0.0002)
    assert result["feasible_branch_count"] == 3 and result["infeasible_branch_count"] == 21
    reachable = {(r["branch"], r["entry_drawdown_risk"]) for r in result["branches"] if r["economic_reachable"]}
    assert reachable == {(s, "low") for s in ("CONSTRUCTIVE", "MIXED_ROTATION", "COLD_SELECTIVE")}


def test_static_branch_floors_match_the_real_gate_and_preserve_risk_premiums() -> None:
    result = build_payoff_feasibility_profile(_config(), _regime_config())
    expected_low = {"CONSTRUCTIVE": 0.0006, "MIXED_ROTATION": 0.0006,
                    "COLD_SELECTIVE": 0.0006, "HOT_ROTATION": 0.00075,
                    "CHAOTIC_ROTATION": 0.0009, "BROAD_SELL_OFF": 0.0012}
    premiums = {"low": 0, "moderate": 0.0004, "high": 0.0008, "severe": 0.0012}
    for row in result["branches"]:
        market = _market(row["branch"])
        expected_state = "CONSTRUCTIVE" if row["branch"] == "HOT_ROTATION" else row["branch"]
        assert classify_market_stress(market, now_ts=100_000)["state"] == expected_state
        live = evaluate_market_regime_entry(_candidate(risk=row["entry_drawdown_risk"]), market,
                                           now_ts=100_000, config=_regime_config())
        expected = max(expected_low[row["branch"]], 0.0006 + premiums[row["entry_drawdown_risk"]])
        assert math.isclose(row["required_net_edge_pct"], expected)
        assert live["required_net_edge_pct"] == row["required_net_edge_pct"]
        assert max(0.48, live["required_probability"]) == row["required_probability"]
        assert (not live["blocked"]) == row["economic_reachable"]


def test_spread_boundaries_use_runtime_action_without_rounding_a_watch_into_allow() -> None:
    for spread in (0.0, 0.0001, 0.0002, 0.00021, 0.005):
        actual = _best(_config(), spread)
        result = build_payoff_feasibility_profile(_config(), _regime_config(), spread_pct=spread)
        assert result["canonical_best_case_action"] == actual["action"]
        assert result["maximum_runtime_net_expectancy_pct"] == actual["net_expectancy_pct"]
        assert result["net_edge_upper_bound_at_current_cost_pct"] == actual["net_edge_upper_bound_at_current_cost_pct"]
        for row in result["branches"]:
            expected = actual["action"] == "allow" and actual["net_expectancy_pct"] >= row["required_net_edge_pct"] and actual["probability_tp_before_invalidation"] >= row["required_probability"]
            assert row["economic_reachable"] == expected
    # Floating-point runtime watch at the nominal2bp frontier must stay watch.
    assert _best(_config(), 0.0002)["action"] == "watch"


def test_probability_floor_alone_can_make_the_config_infeasible() -> None:
    config = _config()
    config["minimum_probability"] = 0.7
    result = build_payoff_feasibility_profile(config, _regime_config())
    assert result["status"] == "ALL_BRANCHES_INFEASIBLE"
    assert all("model_probability_ceiling_below_required_floor" in row["reasons"] for row in result["branches"])


def test_calibrated_bound_is_conditional_and_does_not_promote_insufficient_samples() -> None:
    insufficient = build_payoff_feasibility_profile(_config(), _regime_config(), calibration_applied=True,
                                                  calibration_sample_count=19)
    conditional = build_payoff_feasibility_profile(_config(), _regime_config(), calibration_applied=True,
                                                 calibration_sample_count=20)
    assert insufficient["calibration_requested"] is True
    assert insufficient["calibration_applied"] is False
    assert insufficient["model_probability_ceiling"] == 0.615
    assert conditional["model_probability_ceiling"] == 1
    assert conditional["calibration_scenario_conditional"] is True
    assert conditional["entry_authority"] is False
    assert conditional["status"] == "FEASIBLE"


def test_missing_or_disabled_configuration_is_not_reported_as_a_valid_model() -> None:
    result = build_payoff_feasibility_profile({}, {})
    assert result["status"] == "INCOMPLETE_CONFIG" and result["has_feasible_branch"] is None
    config = _config()
    del config["fee_rate"]
    missing_fee = build_payoff_feasibility_profile(config, _regime_config())
    assert "expectancy.fee_rate" in missing_fee["missing_fields"]
    disabled = build_payoff_feasibility_profile({"enabled": False}, {})
    assert disabled["status"] == "DISABLED" and disabled["branches"] == []


def test_nonfinite_and_negative_values_yield_finite_unknown_diagnostics() -> None:
    for key in ("fee_rate", "target_pct", "minimum_net_edge_pct", "heuristic_probability_cap"):
        for value in (float("nan"), float("inf"), float("-inf"), -0.1, True):
            config = _config()
            config[key] = value
            result = build_payoff_feasibility_profile(config, _regime_config())
            assert result["status"] == "INVALID_INPUT"
            assert result["has_feasible_branch"] is None
            json.dumps(result, allow_nan=False)
    for spread in (float("nan"), float("inf"), -0.1):
        result = build_payoff_feasibility_profile(_config(), _regime_config(), spread_pct=spread)
        assert result["status"] == "INVALID_INPUT"
        json.dumps(result, allow_nan=False)
    result = build_payoff_feasibility_profile(dict(_config(), fee_rate=1e308), _regime_config())
    assert result["status"] == "INVALID_INPUT"
    json.dumps(result, allow_nan=False)


def test_disabled_regime_keeps_canonical_authority_and_does_not_invent_risk_floors() -> None:
    result = build_payoff_feasibility_profile(_config(), {"enabled": False})
    assert result["market_regime_guard_enabled"] is False
    assert result["feasible_branch_count"] == 1
    assert result["branches"][0]["branch"] == "CANONICAL_ONLY"
    assert result["entry_authority"] is False


def test_delayed_producer_and_legacy_spelling_receive_the_same_market_contract() -> None:
    assert normalize_trade_path_classification(PATH_DELAYED_LEGACY) == PATH_DELAYED
    assert normalize_trade_path_classification(PATH_DELAYED) == PATH_DELAYED
    actual = evaluate_market_regime_entry(_candidate(PATH_DELAYED), _market("COLD_SELECTIVE"),
                                         now_ts=100_000, config=_regime_config())
    legacy = evaluate_market_regime_entry(_candidate(PATH_DELAYED_LEGACY), _market("COLD_SELECTIVE"),
                                         now_ts=100_000, config=_regime_config())
    assert actual["blocked"] is False and legacy["blocked"] is False
    assert actual["path_classification"] == legacy["path_classification"] == PATH_DELAYED
    assert actual["reasons"] == legacy["reasons"]
    assert actual["legacy_path_alias_applied"] is False and legacy["legacy_path_alias_applied"] is True
    assert legacy["path_classification_input"] == PATH_DELAYED_LEGACY


def test_delayed_alias_does_not_bypass_live_confirmation_risk_or_context() -> None:
    for label in (PATH_DELAYED, PATH_DELAYED_LEGACY):
        candidate = _candidate(label)
        candidate["instant_execution_profile"]["depth_available"] = False
        no_book = evaluate_market_regime_entry(candidate, _market("COLD_SELECTIVE"), now_ts=100_000,
                                              config=_regime_config())
        assert no_book["blocked"] and "cold_selective_requires_joint_live_confirmation" in no_book["reasons"]
        risk = evaluate_market_regime_entry(_candidate(label, "high"), _market("COLD_SELECTIVE"),
                                           now_ts=100_000, config=_regime_config())
        assert risk["blocked"] and "market_regime_net_edge_below_required_floor" in risk["reasons"]
        stale = evaluate_market_regime_entry(_candidate(label), _market("UNKNOWN_STALE"),
                                            now_ts=100_000, config=_regime_config())
        assert stale["blocked"] and "market_regime_context_missing_or_stale" in stale["reasons"]


def test_unknown_path_is_not_silently_treated_as_a_controlled_retest() -> None:
    result = evaluate_market_regime_entry(_candidate("DELAYED_UNKNOWN"), _market("COLD_SELECTIVE"),
                                         now_ts=100_000, config=_regime_config())
    assert result["blocked"] and "cold_selective_requires_direct_leader_or_controlled_retest" in result["reasons"]


def test_corrected_delayed_market_identity_does_not_promote_a_watched_lifecycle() -> None:
    candidate = _candidate(PATH_DELAYED)
    candidate.update(entry_readiness="ready", alert_state="BUY_READY")
    market_only = evaluate_market_regime_entry(candidate, _market("COLD_SELECTIVE"),
                                             now_ts=100_000, config=_regime_config())
    assert market_only["blocked"] is False
    # A market component accepting the identity cannot turn any other held
    # component into execution eligibility, even with a raw BUY_READY label.
    for held in ("lifecycle_action", "path_action", "expectancy_action", "data_action"):
        actions = {key: "allow" for key in ("lifecycle_action", "path_action", "expectancy_action", "data_action")}
        actions[held] = "watch"
        normalized = normalized_candidate_state(
            candidate, lifecycle_action=actions["lifecycle_action"], path_action=actions["path_action"],
            expectancy_action=actions["expectancy_action"], data_action=actions["data_action"],
        )
        assert normalized["execution_eligible"] is False
        assert normalized["state"] == "EXECUTION_HELD"


def test_direct_continuation_durability_still_requires_live_evidence() -> None:
    candidate = _candidate(PATH_DIRECT)
    candidate["instant_execution_profile"].update(micro_retest_confirmed=False, tape_trades_30s=2)
    result = evaluate_market_regime_entry(candidate, _market("CONSTRUCTIVE"), now_ts=100_000,
                                         config=_regime_config())
    assert result["blocked"] and "direct_continuation_live_participation_not_durable" in result["reasons"]


def test_unknown_context_does_not_accidentally_apply_the_hot_branch_floor() -> None:
    result = evaluate_market_regime_entry(_candidate(risk="moderate"), _market("UNKNOWN_STALE"),
                                         now_ts=100_000, config=_regime_config())
    requirements = market_regime_entry_requirements("UNKNOWN_STALE", "hot_rotation", "moderate", _regime_config())
    assert result["required_net_edge_pct"] == requirements["required_net_edge_pct"] == 0.001
    assert result["required_probability"] == requirements["required_probability"] == 0


def test_probes_and_compatibility_normalization_do_not_mutate_configuration_or_candidates() -> None:
    config, regime, candidate = _config(), _regime_config(), _candidate(PATH_DELAYED_LEGACY)
    before = deepcopy((config, regime, candidate))
    result = build_payoff_feasibility_profile(config, regime)
    evaluate_market_regime_entry(candidate, _market("COLD_SELECTIVE"), now_ts=100_000, config=regime)
    assert (config, regime, candidate) == before
    assert result["unknown_context_policy"]["economic_reachable"] is None
    assert result["unknown_context_policy"]["status"] == "ABSTAIN_CONTEXT_UNKNOWN"
    json.dumps(result, allow_nan=False)
