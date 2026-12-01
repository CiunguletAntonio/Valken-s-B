"""Diagnostic contracts only; no admission, sizing or exchange authority."""
from __future__ import annotations

import copy
import math
from typing import Any, Mapping, MutableMapping


def _number(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return number if math.isfinite(number) else None


def build_payoff_contract_audit(expectancy: Mapping[str, Any], hold_policy: Mapping[str, Any]) -> dict[str, Any]:
    """Expose a model/exit-policy comparison without treating a cap as mean loss.

    Stress arithmetic reuses the model's probability as a sensitivity input. It
    does not validate that probability, its barrier labels or a loss distribution.
    """
    result: dict[str, Any] = {
        "schema_version": 1,
        "decision_effect": "diagnostic_only_no_admission_authority",
        "exit_label_contract_status": "NOT_PROVIDED_NOT_VALIDATED",
        "probability_calibration_status": expectancy.get("calibration_status", "UNAVAILABLE"),
        "heuristic_not_calibrated_probability": expectancy.get("heuristic_not_calibrated_probability"),
        "model_net_expectancy_pct": expectancy.get("net_expectancy_pct"),
        "configured_exit_policy": {key: hold_policy[key] for key in (
            "emergency_stop_pct", "base_hold_sec", "normal_horizon_sec", "exceptional_horizon_sec",
            "partial_mfe_failure_min_age_sec",
        ) if key in hold_policy},
        "stress_is_empirical_expectancy": False,
        "emergency_trigger_is_guaranteed_net_loss_cap": False,
    }
    probability = _number(expectancy.get("probability_tp_before_invalidation"))
    upside = _number(expectancy.get("realizable_upside_pct"))
    adverse = _number(expectancy.get("expected_adverse_pct"))
    costs = _number(expectancy.get("total_execution_cost_pct"))
    emergency = _number(hold_policy.get("emergency_stop_pct"))
    if (probability is None or not 0 <= probability <= 1 or upside is None or upside <= 0
            or adverse is None or adverse < 0 or costs is None or costs < 0
            or emergency is None or emergency >= 0):
        result["stress_status"] = "UNAVAILABLE_INVALID_OR_MISSING_INPUT"
        return result
    stop_magnitude = abs(emergency)
    result.update({
        "stress_status": "SENSITIVITY_ONLY",
        "probability_used_as_sensitivity_input": probability,
        "model_upside_pct": upside,
        "model_conditional_adverse_proxy_pct": adverse,
        "model_execution_cost_proxy_pct": costs,
        "emergency_trigger_magnitude_pct": stop_magnitude,
        "model_proxy_downside_below_emergency_trigger": adverse < stop_magnitude,
        "model_formula_recomputed_pct": probability * upside - (1 - probability) * adverse - costs,
        "terminal_stop_stress_net_pct": probability * upside - (1 - probability) * stop_magnitude - costs,
        "terminal_stop_stress_breakeven_probability": (stop_magnitude + costs) / (upside + stop_magnitude),
        "limitation": "Conditional mean loss may differ from the stop; empirical exit-matched labels and loss distribution are missing.",
    })
    return result


def synchronize_closed_accounting_audit(history_row: MutableMapping[str, Any]) -> None:
    """Align final audit fields with final valuation, preserving the old snapshot.

    No amount, quality classification or PnL formula is recalculated here.
    """
    initial = history_row.get("execution_accounting")
    if not isinstance(initial, dict):
        return
    history_row.setdefault("execution_accounting_before_final_valuation", copy.deepcopy(initial))
    final = dict(initial)
    for key in ("buy_fee_usdc", "sell_fee_usdc", "buy_fee_quality", "sell_fee_quality",
                "buy_commissions", "sell_commissions", "residual_base_qty"):
        if key in history_row:
            final[key] = copy.deepcopy(history_row[key])
    if "pnl_data_quality" in history_row:
        final["accounting_data_quality"] = history_row["pnl_data_quality"]
    final["valuation_stage"] = "FINAL_CLOSE_VALUATION"
    history_row["execution_accounting"] = final
