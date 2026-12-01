"""Pure observation of configured payoff reachability; never entry authority.

The optimistic bound calls the real expectancy function.  Market/risk floors
come from the same helper as the real regime gate, so changes cannot silently
leave this diagnostic calculating an obsolete policy.  Reachability is only a
necessary numerical condition, not evidence of signal quality or profitability.
"""
from __future__ import annotations

import math
from typing import Any, Dict, Mapping

from tekel_adaptive_risk_recovery import market_regime_entry_requirements
from tekel_unified_decision import build_net_executable_expectancy


_EXPECTANCY_FIELDS = (
    "target_pct", "fee_rate", "minimum_net_edge_pct", "minimum_probability",
    "slippage_buffer_pct", "uncertainty_buffer_pct", "spread_cost_fraction",
    "heuristic_prior_probability", "heuristic_probability_weight",
    "heuristic_probability_cap", "minimum_adverse_target_fraction",
    "minimum_adverse_pct", "minimum_calibrated_samples",
)
_REGIME_FIELDS = (
    "minimum_net_edge_pct", "moderate_risk_edge_premium_pct",
    "high_risk_edge_premium_pct", "severe_risk_edge_premium_pct",
)
_BRANCHES = (
    ("CONSTRUCTIVE", "CONSTRUCTIVE", "constructive_rotation"),
    ("MIXED_ROTATION", "MIXED_ROTATION", "mixed"),
    ("COLD_SELECTIVE", "COLD_SELECTIVE", "cold_or_distribution"),
    ("BROAD_SELL_OFF", "BROAD_SELL_OFF", "cold_or_distribution"),
    ("CHAOTIC_ROTATION", "CHAOTIC_ROTATION", "mixed"),
    ("HOT_ROTATION", "CONSTRUCTIVE", "hot_rotation"),
)
_RISKS = ("low", "moderate", "high", "severe")


def _numeric_errors(config: Mapping[str, Any], fields: tuple[str, ...], prefix: str) -> list[str]:
    errors: list[str] = []
    for key in fields:
        if key not in config:
            continue
        value = config[key]
        try:
            number = float(value)
        except (TypeError, ValueError, OverflowError):
            errors.append(f"{prefix}.{key}:not_numeric")
            continue
        if isinstance(value, bool) or not math.isfinite(number):
            errors.append(f"{prefix}.{key}:not_finite_number")
        elif number < 0.0:
            errors.append(f"{prefix}.{key}:negative")
        elif key in {"minimum_probability", "heuristic_prior_probability", "heuristic_probability_weight", "heuristic_probability_cap"} and number > 1.0:
            errors.append(f"{prefix}.{key}:outside_probability_domain")
        elif key == "minimum_calibrated_samples" and (number < 1 or not number.is_integer()):
            errors.append(f"{prefix}.{key}:not_positive_integer")
    return errors


def build_payoff_feasibility_profile(
    expectancy_config: Mapping[str, Any],
    regime_config: Mapping[str, Any],
    *,
    spread_pct: float = 0.0,
    calibration_applied: bool = False,
    calibration_sample_count: int = 0,
) -> Dict[str, Any]:
    """Report whether the current model can ever satisfy numerical floors.

    Config must be the explicit effective app dictionaries, not partial guesses.
    Missing/nonfinite values produce an unknown diagnostic and never a feasible
    result.  The optional calibrated scenario is conditional: callers may not
    use it to activate an artifact or assign a candidate probability.
    """
    result: Dict[str, Any] = {
        "schema_version": 1,
        "observation_only": True,
        "entry_authority": False,
        "status": "INCOMPLETE_CONFIG",
        "model_feasibility_status": "UNKNOWN",
        "reasons": [],
        "missing_fields": [],
        "invalid_fields": [],
        "branches": [],
        "feasible_branch_count": 0,
        "infeasible_branch_count": 0,
        "has_feasible_branch": None,
        "scope": "optimistic_numerical_bound_not_signal_validation_or_profitability",
        "comparison_policy": "exact_runtime_comparisons_without_added_epsilon",
    }
    if not isinstance(expectancy_config, Mapping) or not isinstance(regime_config, Mapping):
        result.update(missing_fields=["effective_configuration_mapping"],
                      reasons=["effective_payoff_configuration_incomplete"])
        return result
    cfg = dict(expectancy_config)
    regime = dict(regime_config)
    if "enabled" not in cfg:
        result["missing_fields"] = ["expectancy.enabled"]
        result["reasons"] = ["effective_payoff_configuration_incomplete"]
        return result
    if not isinstance(cfg["enabled"], bool):
        result.update(status="INVALID_INPUT", invalid_fields=["expectancy.enabled:not_boolean"],
                      reasons=["effective_payoff_configuration_invalid"])
        return result
    if not cfg["enabled"]:
        result.update(status="DISABLED", model_feasibility_status="NOT_EVALUATED",
                      reasons=["net_expectancy_guard_disabled"])
        return result
    missing = ["expectancy." + k for k in _EXPECTANCY_FIELDS if k not in cfg]
    if "enabled" not in regime:
        missing.append("regime.enabled")
    elif not isinstance(regime["enabled"], bool):
        result.update(status="INVALID_INPUT", invalid_fields=["regime.enabled:not_boolean"],
                      reasons=["effective_payoff_configuration_invalid"])
        return result
    guard_enabled = regime.get("enabled", True)
    if guard_enabled:
        missing.extend("regime." + k for k in _REGIME_FIELDS if k not in regime)
    if missing:
        result.update(missing_fields=missing, reasons=["effective_payoff_configuration_incomplete"])
        return result
    invalid = _numeric_errors(cfg, _EXPECTANCY_FIELDS, "expectancy")
    if guard_enabled:
        invalid.extend(_numeric_errors(regime, _REGIME_FIELDS, "regime"))
        invalid.extend(_numeric_errors(regime, ("low_risk_edge_premium_pct",), "regime"))
    try:
        spread = float(spread_pct)
        samples = int(calibration_sample_count)
        if not math.isfinite(spread) or spread < 0.0 or isinstance(spread_pct, bool):
            invalid.append("spread_pct:not_finite_nonnegative_number")
        if isinstance(calibration_sample_count, bool) or samples < 0 or samples != calibration_sample_count:
            invalid.append("calibration_sample_count:not_nonnegative_integer")
    except (TypeError, ValueError, OverflowError):
        invalid.append("spread_or_calibration_sample_count:invalid")
        spread, samples = 0.0, 0
    if not isinstance(calibration_applied, bool):
        invalid.append("calibration_applied:not_boolean")
    if invalid:
        result.update(status="INVALID_INPUT", invalid_fields=invalid,
                      reasons=["effective_payoff_configuration_invalid"])
        return result

    # Full-target upside, minimum downside and maximum permitted probability.
    # This is synthetic input to calculate a bound, never a calibrated forecast.
    best_path = {
        "expected_mfe_p50_pct": max(1.0, float(cfg["target_pct"])),
        "expected_mfe_p75_pct": max(1.0, float(cfg["target_pct"])),
        "expected_mae_p50_pct": 0.0,
        "heuristic_probability_tp_before_invalidation": 1.0,
        "calibration_applied": calibration_applied,
        "calibration_sample_count": samples,
    }
    try:
        best = build_net_executable_expectancy(best_path, {"spread_pct": spread}, cfg)
        zero_spread = build_net_executable_expectancy(best_path, {"spread_pct": 0.0}, cfg)
        for item in (best, zero_spread):
            for key in ("net_expectancy_pct", "net_edge_upper_bound_at_current_cost_pct",
                        "probability_tp_before_invalidation", "total_execution_cost_pct"):
                if not math.isfinite(float(item[key])):
                    raise ValueError("nonfinite_payoff_arithmetic")
    except (ValueError, OverflowError):
        result.update(status="INVALID_INPUT", invalid_fields=["payoff_arithmetic:nonfinite"],
                      reasons=["effective_payoff_configuration_invalid"])
        return result
    edge = float(best["net_expectancy_pct"])
    ceiling = float(best["net_edge_upper_bound_at_current_cost_pct"])
    probability = float(best["probability_tp_before_invalidation"])
    canonical_floor = float(cfg["minimum_net_edge_pct"])
    canonical_probability = float(cfg["minimum_probability"])
    canonical_pass = str(best["action"]) == "allow"
    branch_specs = _BRANCHES if guard_enabled else (("CANONICAL_ONLY", "CONSTRUCTIVE", "mixed"),)
    risk_specs = _RISKS if guard_enabled else ("low",)
    rows: list[Dict[str, Any]] = []
    for branch, state, heat in branch_specs:
        for risk in risk_specs:
            requirements = market_regime_entry_requirements(state, heat, risk, regime) if guard_enabled else {
                "required_net_edge_pct": canonical_floor,
                "required_probability": canonical_probability,
                "entry_drawdown_edge_premium_pct": 0.0,
            }
            required_edge = float(requirements["required_net_edge_pct"])
            required_probability = max(canonical_probability, float(requirements["required_probability"]))
            edge_margin = edge - required_edge
            bound_margin = ceiling - required_edge
            if not all(math.isfinite(x) for x in (required_edge, required_probability, edge_margin, bound_margin)):
                result.update(status="INVALID_INPUT", invalid_fields=["regime_floor_arithmetic:nonfinite"],
                              reasons=["effective_payoff_configuration_invalid"])
                return result
            reasons: list[str] = []
            if not canonical_pass:
                reasons.append("best_case_rejected_by_canonical_expectancy")
            if edge < required_edge:
                reasons.append("configured_payoff_upper_bound_below_market_regime_floor")
            if probability < required_probability:
                reasons.append("model_probability_ceiling_below_required_floor")
            rows.append({
                "branch": branch, "market_state": state, "market_heat": heat,
                "entry_drawdown_risk": risk,
                "required_net_edge_pct": required_edge,
                "required_probability": required_probability,
                "entry_drawdown_edge_premium_pct": requirements["entry_drawdown_edge_premium_pct"],
                "economic_reachable": not reasons,
                "status": "ECONOMICALLY_REACHABLE" if not reasons else "MODEL_INFEASIBLE",
                "net_edge_margin_pct": round(edge_margin, 12),
                "upper_bound_margin_pct": round(bound_margin, 12),
                "reasons": reasons or ["numerical_floors_reachable_other_entry_guards_still_required"],
            })
    feasible = sum(row["economic_reachable"] for row in rows)
    spread_factor = float(cfg["spread_cost_fraction"])
    zero_margin = float(zero_spread["net_edge_upper_bound_at_current_cost_pct"]) - canonical_floor
    spread_budget = max(0.0, zero_margin / spread_factor) if spread_factor > 0 else None
    if not math.isfinite(zero_margin) or (spread_budget is not None and not math.isfinite(spread_budget)):
        result.update(status="INVALID_INPUT", invalid_fields=["spread_budget_arithmetic:nonfinite"],
                      reasons=["effective_payoff_configuration_invalid"])
        return result
    result.update(
        status="FEASIBLE" if feasible == len(rows) else ("PARTIALLY_FEASIBLE" if feasible else "ALL_BRANCHES_INFEASIBLE"),
        model_feasibility_status="NUMERICAL_BOUND_EVALUATED",
        reasons=["optimistic_configured_bound_evaluated_without_changing_entry_policy"],
        market_regime_guard_enabled=guard_enabled,
        probability_policy=best["probability_policy"],
        calibration_scenario_conditional=not best["heuristic_not_calibrated_probability"],
        calibration_applied=not best["heuristic_not_calibrated_probability"],
        calibration_requested=calibration_applied,
        calibration_sample_count=best["calibration_sample_count"],
        model_probability_ceiling=best["model_probability_ceiling"],
        net_edge_upper_bound_at_current_cost_pct=ceiling,
        maximum_runtime_net_expectancy_pct=edge,
        zero_spread_net_edge_upper_bound_pct=zero_spread["net_edge_upper_bound_at_current_cost_pct"],
        total_execution_cost_pct=best["total_execution_cost_pct"],
        target_pct=best["target_pct"], minimum_adverse_pct=best["minimum_adverse_pct"],
        canonical_minimum_net_edge_pct=canonical_floor,
        canonical_minimum_probability=canonical_probability,
        canonical_best_case_action=best["action"],
        canonical_zero_spread_margin_pct=round(zero_margin, 12),
        theoretical_canonical_spread_budget_pct=spread_budget,
        spread_budget_boundary_requires_runtime_recheck=True,
        spread_pct=spread,
        feasible_branch_count=feasible, infeasible_branch_count=len(rows) - feasible,
        has_feasible_branch=bool(feasible), branches=rows,
        unknown_context_policy={
            "market_state": "UNKNOWN_STALE", "status": "ABSTAIN_CONTEXT_UNKNOWN",
            "economic_reachable": None,
            "reason": "fresh_authoritative_context_required_independently_of_payoff",
        },
    )
    return result
