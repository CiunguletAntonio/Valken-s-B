#!/usr/bin/env python3
"""Chronological, fail-closed calibration for TEKEL path expectancy.

The module produces research artifacts from fee-aware outcomes. A sampled
MFE threshold and a policy-matched executable outcome are different labels.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import statistics
import time
from collections import defaultdict
from copy import deepcopy
from pathlib import Path
from typing import Any, Dict, Iterable, List, Mapping, Optional, Tuple

from tekel_type_contracts import dict_or_empty

MODEL_SCHEMA_VERSION = 4
VALIDATED = "VALIDATED"
INSUFFICIENT_DATA = "INSUFFICIENT_DATA"
VALIDATION_FAILED = "VALIDATION_FAILED"


def f(value: Any, default: float = 0.0) -> float:
    try:
        return float(value)
    except Exception:
        return default


def _read_jsonl(path: Path) -> List[Dict[str, Any]]:
    rows: List[Dict[str, Any]] = []
    if not path.exists():
        return rows
    with path.open("r", encoding="utf-8", errors="replace") as handle:
        for line_no, raw in enumerate(handle, 1):
            line = raw.strip()
            if not line:
                continue
            try:
                row = json.loads(line)
            except Exception:
                continue
            if isinstance(row, dict):
                row.setdefault("source_line", line_no)
                rows.append(row)
    return rows


def _outcome_exclusion_reason(row: Mapping[str, Any]) -> str:
    if row.get("learning_eligible") is False:
        return "explicit_learning_ineligible"
    if bool(row.get("accounting_quarantined", False)):
        return "accounting_quarantined"
    quality = str(row.get("pnl_data_quality") or "").upper()
    pnl_raw = row.get("realized_net_pnl_pct", row.get("pnl_pct"))
    # Exact fills are mandatory. A third-asset fee (usually BNB) may be valued
    # from the historical quote and therefore carries bounded valuation uncertainty,
    # but discarding the whole otherwise-exact trade would make calibration stay at
    # zero samples indefinitely for accounts that pay fees in BNB.
    quality_weights = {
        "EXACT_FILLS": 1.0,
        "EXACT_FILLS_ESTIMATED_THIRD_ASSET_FEE": 0.85,
    }
    if pnl_raw is None:
        return "missing_realized_pnl"
    if quality not in quality_weights:
        return "unsupported_accounting_quality"
    pnl = f(pnl_raw, float("nan"))
    if not math.isfinite(pnl):
        return "non_finite_realized_pnl"
    if abs(pnl) > 0.25:
        return "implausible_realized_pnl_magnitude"
    observed_min = f(row.get("min_unrealized_pct"), float("nan"))
    observed_max = f(row.get("max_unrealized_pct"), float("nan"))
    if math.isfinite(observed_min) and pnl < observed_min - 0.08:
        return "realized_pnl_below_observed_path_bound"
    if math.isfinite(observed_max) and pnl > observed_max + 0.08:
        return "realized_pnl_above_observed_path_bound"
    return ""


def normalize_outcome(row: Mapping[str, Any], *, default_target_pct: float = 0.012) -> Optional[Dict[str, Any]]:
    exclusion_reason = _outcome_exclusion_reason(row)
    if exclusion_reason:
        return None
    quality = str(row.get("pnl_data_quality") or "").upper()
    pnl_raw = row.get("realized_net_pnl_pct", row.get("pnl_pct"))
    quality_weights = {
        "EXACT_FILLS": 1.0,
        "EXACT_FILLS_ESTIMATED_THIRD_ASSET_FEE": 0.85,
    }
    confidence_weight = quality_weights[quality]
    path = str(row.get("path_classification") or "unknown").upper()
    predicted_probability = f(row.get("predicted_probability_tp_before_invalidation", row.get("probability_tp_before_invalidation")), 0.5)
    expected_mfe = f(row.get("expected_mfe_p50_pct"), 0.0)
    expected_mae = abs(f(row.get("expected_mae_p50_pct"), 0.0))
    expected_time = max(0.0, f(row.get("expected_time_to_mfe_sec"), 0.0))
    actual_mfe = f(row.get("max_unrealized_pct"), 0.0)
    actual_mae = abs(min(0.0, f(row.get("min_unrealized_pct"), 0.0)))
    hold_sec = max(0.0, f(row.get("hold_sec"), 0.0))
    # Hold duration is not time-to-target.  Only a timestamp captured at the
    # first threshold touch may calibrate path speed. Older ledgers therefore
    # leave this field at zero and retain the heuristic time estimate.
    first_target_hit_sec = max(0.0, f(row.get("first_target_hit_sec", row.get("time_to_target_sec")), 0.0))
    target = max(0.0001, f(row.get("target_pct"), default_target_pct))
    return {
        "ts": f(row.get("ts", row.get("sell_ts")), 0.0),
        "decision_trace_id": row.get("decision_trace_id"),
        "path_classification": path,
        "movement_type": str(row.get("movement_type") or "unknown"),
        "predicted_probability": min(1.0, max(0.0, predicted_probability)),
        "predicted_net_expectancy_pct": f(row.get("net_expectancy_pct"), 0.0),
        "expected_mfe_pct": expected_mfe,
        "expected_mae_pct": expected_mae,
        "expected_time_to_mfe_sec": expected_time,
        "actual_net_pnl_pct": f(pnl_raw),
        "actual_mfe_pct": actual_mfe,
        "actual_mae_pct": actual_mae,
        "hold_sec": hold_sec,
        "first_target_hit_sec": first_target_hit_sec,
        "target_pct": target,
        "target_hit": 1.0 if actual_mfe >= target else 0.0,
        "pnl_data_quality": quality,
        "confidence_weight": confidence_weight,
        "fee_valuation_estimated": quality == "EXACT_FILLS_ESTIMATED_THIRD_ASSET_FEE",
    }


def _group_stats(rows: List[Dict[str, Any]]) -> Dict[str, Any]:
    weights = [max(0.0, f(row.get("confidence_weight"), 1.0)) for row in rows]
    total_weight = sum(weights)
    probabilities = [row["target_hit"] for row in rows]
    mfes = [row["actual_mfe_pct"] for row in rows]
    maes = [row["actual_mae_pct"] for row in rows]
    failure_maes = [row["actual_mae_pct"] for row in rows if row["target_hit"] <= 0]
    times = [row["first_target_hit_sec"] for row in rows if row["target_hit"] > 0 and row.get("first_target_hit_sec", 0.0) > 0]
    pnls = [row["actual_net_pnl_pct"] for row in rows]
    failure_pnls = [row["actual_net_pnl_pct"] for row in rows if row["target_hit"] <= 0]
    weighted_probability = (
        sum(value * weight for value, weight in zip(probabilities, weights)) / total_weight
        if total_weight > 0 else 0.0
    )
    weighted_pnl = (
        sum(value * weight for value, weight in zip(pnls, weights)) / total_weight
        if total_weight > 0 else 0.0
    )
    weighted_win = (
        sum((1.0 if value > 0 else 0.0) * weight for value, weight in zip(pnls, weights)) / total_weight
        if total_weight > 0 else 0.0
    )
    return {
        "sample_count": len(rows),
        "effective_sample_count": total_weight,
        "empirical_probability_tp_before_invalidation": weighted_probability,
        "median_actual_mfe_pct": statistics.median(mfes) if mfes else 0.0,
        "p75_actual_mfe_pct": _percentile(mfes, 0.75),
        "median_actual_mae_pct": statistics.median(maes) if maes else 0.0,
        "median_failure_mae_pct": statistics.median(failure_maes) if failure_maes else 0.0,
        "median_time_to_target_sec": statistics.median(times) if times else 0.0,
        "time_to_target_observation_count": len(times),
        "avg_failure_net_pnl_pct": (sum(failure_pnls) / len(failure_pnls)) if failure_pnls else 0.0,
        "avg_actual_net_pnl_pct": weighted_pnl,
        "win_rate": weighted_win,
        "quality_counts": {
            quality: sum(1 for row in rows if row.get("pnl_data_quality") == quality)
            for quality in sorted({str(row.get("pnl_data_quality") or "UNKNOWN") for row in rows})
        },
    }

def _percentile(values: List[float], percentile: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    if len(ordered) == 1:
        return ordered[0]
    position = (len(ordered) - 1) * percentile
    low = int(math.floor(position))
    high = int(math.ceil(position))
    if low == high:
        return ordered[low]
    weight = position - low
    return ordered[low] * (1.0 - weight) + ordered[high] * weight


def _predict_probability(row: Mapping[str, Any], groups: Mapping[str, Any], global_stats: Mapping[str, Any], min_group_samples: int) -> float:
    group = groups.get(str(row.get("path_classification") or "unknown").upper())
    if isinstance(group, Mapping) and int(group.get("sample_count", 0)) >= min_group_samples:
        return f(group.get("empirical_probability_tp_before_invalidation"), 0.5)
    return f(global_stats.get("empirical_probability_tp_before_invalidation"), 0.5)


def _observed_exit_payoff(rows: Iterable[Mapping[str, Any]]) -> dict[str, Any]:
    """Summarize unique realized closes without inferring unseen alternatives."""
    closes: dict[str, tuple[str, float, bool]] = {}
    conflicts: set[str] = set()
    for row in rows:
        close_id = str(row.get("close_id") or "").strip()
        if not close_id or row.get("realized_net_pnl_pct") is None or _outcome_exclusion_reason(row):
            continue
        reason = str(row.get("exit_reason_code") or row.get("exit_reason") or "unknown")
        runner = dict_or_empty(row.get("staged_profit_runner"))
        stage = str(row.get("staged_runner_state") or runner.get("state") or "")
        if reason == "protective_target_or_sell_filled":
            if stage == "FALLBACK_LIMIT_ACTIVE":
                reason = "fallback_limit_filled"
            elif stage == "STANDARD_LIMIT_ACTIVE":
                reason = "standard_limit_filled"
        value = (reason, f(row.get("realized_net_pnl_pct")), row.get("pnl_data_quality") != "EXACT_FILLS")
        if close_id in closes and closes[close_id] != value:
            conflicts.add(close_id)
        closes.setdefault(close_id, value)
    grouped: dict[str, list[tuple[float, bool]]] = defaultdict(list)
    for close_id, (reason, pnl, estimated) in closes.items():
        if close_id not in conflicts:
            grouped[reason].append((pnl, estimated))
    count = sum(len(results) for results in grouped.values())
    return {
        "decision_effect": "observed_only_no_admission_authority",
        "sample_count": count,
        "conflicting_close_ids": len(conflicts),
        "by_exit": {
            reason: {
                "sample_count": len(results),
                "sample_share": len(results) / count,
                "mean_realized_net_pct": statistics.mean(pnl for pnl, _ in results),
                "estimated_fee_count": sum(estimated for _, estimated in results),
            }
            for reason, results in sorted(grouped.items())
        },
    }


def build_calibration_artifact(
    rows: Iterable[Mapping[str, Any]],
    *,
    min_total_samples: int = 20,
    min_group_samples: int = 5,
    holdout_fraction: float = 0.30,
    max_holdout_brier: float = 0.30,
    max_probability_bias: float = 0.25,
    max_abs_net_pnl_bias: float = 0.015,
) -> Dict[str, Any]:
    source_rows = [row for row in rows]
    exclusion_counts: Dict[str, int] = defaultdict(int)
    normalized: List[Dict[str, Any]] = []
    for row in source_rows:
        exclusion_reason = _outcome_exclusion_reason(row)
        if exclusion_reason:
            exclusion_counts[exclusion_reason] += 1
            continue
        item = normalize_outcome(row)
        if item is not None:
            normalized.append(item)
    normalized.sort(key=lambda row: (row["ts"], str(row.get("decision_trace_id") or "")))
    total = len(normalized)
    effective_total = sum(max(0.0, f(row.get("confidence_weight"), 1.0)) for row in normalized)
    minimum_effective_samples = float(min_total_samples) * 0.75
    base = {
        "schema_version": MODEL_SCHEMA_VERSION,
        "generated_ts": time.time(),
        "sample_count": total,
        "source_sample_count": len(source_rows),
        "excluded_sample_count": len(source_rows) - total,
        "exclusion_counts": dict(sorted(exclusion_counts.items())),
        "effective_sample_count": effective_total,
        "minimum_total_samples": min_total_samples,
        "minimum_effective_samples": minimum_effective_samples,
        "minimum_group_samples": min_group_samples,
        "activation_policy": "shadow_only_sampled_mfe_label",
        "runtime_activation": "shadow_only",
        "auto_live_mutation": False,
        "observed_exit_payoff": _observed_exit_payoff(source_rows),
    }
    if total < min_total_samples or effective_total < minimum_effective_samples:
        return {**base, "status": INSUFFICIENT_DATA, "reason": "not_enough_weighted_fee_aware_outcomes", "groups": {}, "global": {}, "holdout": {}}

    holdout_count = max(1, int(round(total * max(0.10, min(0.50, holdout_fraction)))))
    train = normalized[:-holdout_count]
    holdout = normalized[-holdout_count:]
    if len(train) < min_total_samples - holdout_count or len(holdout) < 3:
        return {**base, "status": INSUFFICIENT_DATA, "reason": "chronological_holdout_too_small", "groups": {}, "global": {}, "holdout": {"sample_count": len(holdout)}}

    grouped: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    for row in train:
        grouped[row["path_classification"]].append(row)
    group_stats = {key: _group_stats(values) for key, values in grouped.items()}
    global_stats = _group_stats(train)

    predictions: List[Tuple[float, float, float]] = []
    for row in holdout:
        predictions.append((
            _predict_probability(row, group_stats, global_stats, min_group_samples),
            row["target_hit"],
            max(0.0, f(row.get("confidence_weight"), 1.0)),
        ))
    holdout_weight = sum(weight for _, _, weight in predictions)
    if holdout_weight <= 0:
        return {**base, "status": INSUFFICIENT_DATA, "reason": "holdout_effective_weight_zero", "groups": group_stats, "global": global_stats, "holdout": {"sample_count": len(holdout)}}
    brier = sum(((pred - actual) ** 2) * weight for pred, actual, weight in predictions) / holdout_weight
    probability_bias = (
        sum(pred * weight for pred, _, weight in predictions) / holdout_weight
        - sum(actual * weight for _, actual, weight in predictions) / holdout_weight
    )
    holdout_weight_sum = sum(max(0.0, f(row.get("confidence_weight"), 1.0)) for row in holdout)
    predicted_net_avg = (
        sum(row["predicted_net_expectancy_pct"] * max(0.0, f(row.get("confidence_weight"), 1.0)) for row in holdout) / holdout_weight_sum
    )
    actual_net_avg = (
        sum(row["actual_net_pnl_pct"] * max(0.0, f(row.get("confidence_weight"), 1.0)) for row in holdout) / holdout_weight_sum
    )
    pnl_bias = predicted_net_avg - actual_net_avg
    economic_direction_mismatch = bool(
        (predicted_net_avg > 0 and actual_net_avg <= 0)
        or (predicted_net_avg < 0 and actual_net_avg >= 0)
    )
    probability_valid = brier <= max_holdout_brier and abs(probability_bias) <= max_probability_bias
    economic_valid = abs(pnl_bias) <= max_abs_net_pnl_bias and not economic_direction_mismatch
    status = VALIDATED if probability_valid and economic_valid else VALIDATION_FAILED
    return {
        **base,
        "status": status,
        "reason": "chronological_holdout_passed" if status == VALIDATED else "chronological_holdout_failed",
        "train_sample_count": len(train),
        "holdout": {
            "sample_count": len(holdout),
            "effective_sample_count": holdout_weight,
            "brier_score": brier,
            "max_brier_score": max_holdout_brier,
            "probability_bias": probability_bias,
            "max_abs_probability_bias": max_probability_bias,
            "avg_predicted_net_expectancy_pct": predicted_net_avg,
            "avg_actual_net_pnl_pct": actual_net_avg,
            "avg_predicted_minus_actual_net_pnl_pct": pnl_bias,
            "max_abs_net_pnl_bias": max_abs_net_pnl_bias,
            "economic_direction_mismatch": economic_direction_mismatch,
            "probability_validation_passed": probability_valid,
            "economic_validation_passed": economic_valid,
        },
        "global": global_stats,
        "groups": group_stats,
        "source_quality_policy": "exact complete fills required; historically valued third-asset fees are confidence-weighted; quarantined, implausible, unvalued and partial outcomes are excluded",
    }


def write_calibration_artifact_atomic(path: Path, artifact: Mapping[str, Any]) -> None:
    """Durably replace the calibration artifact without exposing a partial JSON file."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_name(f"{target.name}.tmp")
    with temporary.open("w", encoding="utf-8") as handle:
        json.dump(dict(artifact), handle, ensure_ascii=False, indent=2, sort_keys=True)
        handle.write("\n")
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(temporary, target)


def rebuild_calibration_artifact_from_ledger(
    ledger_path: Path,
    artifact_path: Path,
    **build_options: Any,
) -> Dict[str, Any]:
    """Build and atomically persist a shadow artifact from the durable ledger."""
    artifact = build_calibration_artifact(_read_jsonl(Path(ledger_path)), **build_options)
    write_calibration_artifact_atomic(Path(artifact_path), artifact)
    return artifact


def load_calibration_artifact(path: Path) -> Dict[str, Any]:
    try:
        payload = json.loads(Path(path).read_text(encoding="utf-8"))
    except Exception as exc:
        return {"schema_version": MODEL_SCHEMA_VERSION, "status": "UNAVAILABLE", "reason": str(exc), "groups": {}, "global": {}}
    if not isinstance(payload, dict) or payload.get("schema_version") != MODEL_SCHEMA_VERSION:
        return {"schema_version": MODEL_SCHEMA_VERSION, "status": "INVALID_SCHEMA", "reason": "unsupported_calibration_schema", "groups": {}, "global": {}}
    return payload


def apply_calibration(path_profile: Mapping[str, Any], artifact: Mapping[str, Any], *, min_group_samples: int = 20,
                      shadow_only: bool = False) -> Dict[str, Any]:
    out = deepcopy(dict(path_profile or {}))
    status = str(artifact.get("status") or "UNAVAILABLE")
    out["calibration_status"] = status
    out["heuristic_not_calibrated_probability"] = status != VALIDATED
    if shadow_only and status == VALIDATED:
        out["calibration_status"] = "VALIDATED_SHADOW_ONLY"
        out["calibration_applied"] = False
        out["heuristic_not_calibrated_probability"] = True
        out["calibration_authority_reason"] = "sampled_mfe_not_exit_matched_execution_labels"
        return out
    if status != VALIDATED:
        out["calibration_applied"] = False
        return out

    required = max(2, int(min_group_samples))
    path = str(out.get("classification") or "unknown").upper()
    groups = dict_or_empty(artifact.get("groups"))
    global_stats = dict_or_empty(artifact.get("global"))
    group_stats = dict_or_empty(groups.get(path))
    group_samples = int(group_stats.get("sample_count", 0) or 0) if isinstance(group_stats, Mapping) else 0

    # Known strategy paths must be calibrated from their own chronological
    # outcomes. Falling back to a global mixture silently transfers behavior
    # between structurally different playbooks (for example direct continuation
    # and controlled retest), which invalidates both probability and MFE/MAE.
    known_path = path not in {"", "UNKNOWN", "INSUFFICIENT_DATA", "PATH_INSUFFICIENT_DATA", "NONE"}
    if known_path and group_samples < required:
        out["calibration_applied"] = False
        out["calibration_status"] = "VALIDATED_INSUFFICIENT_PATH_SAMPLES"
        out["calibration_sample_count"] = group_samples
        out["calibration_required_path_samples"] = required
        out["heuristic_not_calibrated_probability"] = True
        return out

    if known_path:
        stats = group_stats
        source = "PATH"
    else:
        global_samples = int(global_stats.get("sample_count", 0) or 0) if isinstance(global_stats, Mapping) else 0
        stats = global_stats if global_samples >= required else {}
        source = "GLOBAL"
    if not isinstance(stats, Mapping) or not stats:
        out["calibration_applied"] = False
        out["calibration_status"] = "VALIDATED_NO_APPLICABLE_GROUP"
        out["heuristic_not_calibrated_probability"] = True
        return out

    out["heuristic_probability_tp_before_invalidation"] = f(stats.get("empirical_probability_tp_before_invalidation"), f(out.get("heuristic_probability_tp_before_invalidation"), 0.5))
    if f(stats.get("median_actual_mfe_pct"), 0.0) > 0:
        out["expected_mfe_p50_pct"] = f(stats.get("median_actual_mfe_pct"))
    if f(stats.get("p75_actual_mfe_pct"), 0.0) > 0:
        out["expected_mfe_p75_pct"] = f(stats.get("p75_actual_mfe_pct"))
    failure_mae = f(stats.get("median_failure_mae_pct"), 0.0)
    if failure_mae > 0:
        out["expected_mae_p50_pct"] = failure_mae
        out["calibrated_downside_basis"] = "target_failure_conditional_mae"
    elif f(stats.get("median_actual_mae_pct"), 0.0) > 0:
        # Backward-compatible fallback for old artifacts; schema v4 rebuilds will
        # normally expose the conditional field.
        out["expected_mae_p50_pct"] = f(stats.get("median_actual_mae_pct"))
        out["calibrated_downside_basis"] = "legacy_unconditional_mae_fallback"
    if int(f(stats.get("time_to_target_observation_count"), 0.0)) > 0 and f(stats.get("median_time_to_target_sec"), 0.0) > 0:
        out["expected_time_to_mfe_sec"] = f(stats.get("median_time_to_target_sec"))
        out["calibrated_time_basis"] = "first_target_hit_observation"
    out["calibration_applied"] = True
    out["calibration_sample_count"] = int(stats.get("sample_count", 0))
    out["calibration_model_generated_ts"] = artifact.get("generated_ts")
    out["calibration_source"] = source
    out["heuristic_not_calibrated_probability"] = False
    return out


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("ledger", help="tekel_calibration_ledger.jsonl")
    parser.add_argument("--output", "-o", required=True, help="Output model JSON")
    parser.add_argument("--min-samples", type=int, default=20)
    parser.add_argument("--min-group-samples", type=int, default=20)
    args = parser.parse_args()
    artifact = build_calibration_artifact(
        _read_jsonl(Path(args.ledger)),
        min_total_samples=max(5, args.min_samples),
        min_group_samples=max(2, args.min_group_samples),
    )
    write_calibration_artifact_atomic(Path(args.output), artifact)
    print(json.dumps(artifact, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
