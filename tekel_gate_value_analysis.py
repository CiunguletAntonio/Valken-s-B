#!/usr/bin/env python3
"""Offline value audit for TEKEL live admission gates.

This utility reads structured ``botafin.log*`` files (plain or ``.gz``), joins
``blocked_counterfactual_opened`` with
``blocked_counterfactual_outcome_finalized`` and summarizes the observed shadow
outcomes for every gate that participated in the block decision.

Important statistical contract
------------------------------
The source outcomes are SHADOW_PROXY counterfactual observations, not fills and
not a tick-perfect backtest.  The report is therefore appropriate for finding
redundant/suspicious gates and prioritising replay work, but it is deliberately
marked ``live_calibration_eligible=false`` and must not directly change live
thresholds.
"""
from __future__ import annotations

import argparse
import csv
import gzip
import json
import math
from datetime import datetime
from collections import defaultdict
from pathlib import Path
from typing import Any, Dict, Iterable, Iterator, Mapping, Optional, TextIO

SCHEMA_VERSION = 1
TARGET_CLOSE_REASONS = {"research_target_hit"}
STOP_CLOSE_REASONS = {"research_stop_hit"}


def _open_text(path: Path) -> TextIO:
    if path.suffix == ".gz":
        return gzip.open(path, "rt", encoding="utf-8", errors="replace")
    return path.open("rt", encoding="utf-8", errors="replace")


def _iter_log_paths(root: Path) -> list[Path]:
    if root.is_file():
        return [root]
    files = [p for p in root.glob("botafin.log*") if p.is_file()]
    # Rotation suffixes do not represent chronological order reliably after a
    # copied log bundle.  Event timestamps are used later for ordering.
    return sorted(files, key=lambda p: p.name)


def _json_from_log_line(line: str) -> Optional[Dict[str, Any]]:
    pos = line.find("{")
    if pos < 0:
        return None
    try:
        payload = json.loads(line[pos:])
    except Exception:
        return None
    if not isinstance(payload, dict):
        return None
    # Keep a sortable timestamp from the standard logging prefix.  Historical
    # structured events do not always carry their own ``ts`` field and rotated
    # filenames are not chronological after bundles are copied.
    prefix = line[:pos].strip()
    stamp = prefix.split(" | ", 1)[0].strip()
    try:
        payload["_log_ts"] = datetime.strptime(stamp, "%Y-%m-%d %H:%M:%S,%f").timestamp()
    except Exception:
        payload["_log_ts"] = 0.0
    return payload


def iter_events(root: Path, names: set[str]) -> Iterator[Dict[str, Any]]:
    for path in _iter_log_paths(root):
        try:
            with _open_text(path) as handle:
                for line in handle:
                    payload = _json_from_log_line(line)
                    if payload and str(payload.get("event") or "") in names:
                        yield payload
        except (OSError, EOFError):
            continue


def _f(value: Any, default: float = 0.0) -> float:
    try:
        out = float(value)
    except (TypeError, ValueError):
        return default
    return out if math.isfinite(out) else default


def _event_ts(row: Mapping[str, Any]) -> float:
    return _f(row.get("ts"), 0.0) or _f(row.get("_log_ts"), 0.0)


def _new_bucket() -> Dict[str, Any]:
    return {
        "decisions": 0,
        "unique_veto_decisions": 0,
        "redundant_veto_decisions": 0,
        "target_hits": 0,
        "stop_hits": 0,
        "other_closes": 0,
        "max_unrealized_sum": 0.0,
        "min_unrealized_sum": 0.0,
        "time_to_target_sum": 0.0,
        "time_to_target_count": 0,
    }


def _update_bucket(bucket: Dict[str, Any], opened: Mapping[str, Any], outcome: Mapping[str, Any]) -> None:
    bucket["decisions"] += 1
    if bool(opened.get("unique_veto_at_decision")):
        bucket["unique_veto_decisions"] += 1
    if bool(opened.get("redundant_veto_at_decision")):
        bucket["redundant_veto_decisions"] += 1
    reason = str(outcome.get("close_reason") or "")
    if reason in TARGET_CLOSE_REASONS:
        bucket["target_hits"] += 1
    elif reason in STOP_CLOSE_REASONS:
        bucket["stop_hits"] += 1
    else:
        bucket["other_closes"] += 1
    bucket["max_unrealized_sum"] += _f(outcome.get("max_unrealized_pct"))
    bucket["min_unrealized_sum"] += _f(outcome.get("min_unrealized_pct"))
    t = _f(outcome.get("time_to_target_sec"), 0.0)
    if t > 0:
        bucket["time_to_target_sum"] += t
        bucket["time_to_target_count"] += 1


def _finalize_bucket(stage: str, bucket: Mapping[str, Any]) -> Dict[str, Any]:
    n = max(1, int(bucket["decisions"]))
    t_n = max(1, int(bucket["time_to_target_count"]))
    return {
        "gate_stage": stage,
        "decision_count": int(bucket["decisions"]),
        "unique_veto_decision_count": int(bucket["unique_veto_decisions"]),
        "redundant_veto_decision_count": int(bucket["redundant_veto_decisions"]),
        "unique_veto_ratio": int(bucket["unique_veto_decisions"]) / n,
        "target_hit_count": int(bucket["target_hits"]),
        "stop_hit_count": int(bucket["stop_hits"]),
        "other_close_count": int(bucket["other_closes"]),
        "target_hit_ratio": int(bucket["target_hits"]) / n,
        "stop_hit_ratio": int(bucket["stop_hits"]) / n,
        "avg_max_unrealized_pct": float(bucket["max_unrealized_sum"]) / n,
        "avg_min_unrealized_pct": float(bucket["min_unrealized_sum"]) / n,
        "avg_time_to_target_sec": (
            float(bucket["time_to_target_sum"]) / t_n
            if int(bucket["time_to_target_count"]) else 0.0
        ),
        "pnl_data_quality": "SHADOW_PROXY",
        "live_calibration_eligible": False,
    }


def analyze(log_root: Path) -> Dict[str, Any]:
    names = {"blocked_counterfactual_opened", "blocked_counterfactual_outcome_finalized"}
    opens: Dict[str, Dict[str, Any]] = {}
    outcomes: Dict[str, Dict[str, Any]] = {}
    event_count = 0
    source_events = list(iter_events(log_root, names))
    source_events.sort(key=_event_ts)
    for row in source_events:
        event_count += 1
        key = str(row.get("decision_key") or "")
        if not key:
            continue
        event = str(row.get("event") or "")
        if event == "blocked_counterfactual_opened":
            opens.setdefault(key, row)
        else:
            outcomes[key] = row

    joined = []
    for key, outcome in outcomes.items():
        opened = opens.get(key)
        if not opened:
            continue
        joined.append((key, opened, outcome))

    decision_buckets: Dict[str, Dict[str, Any]] = defaultdict(_new_bucket)
    first_blocker_buckets: Dict[str, Dict[str, Any]] = defaultdict(_new_bucket)
    for _key, opened, outcome in joined:
        stages = [str(x) for x in (opened.get("all_blocking_gate_stages") or []) if str(x)]
        if not stages:
            stage = str(opened.get("blocked_stage") or "unknown")
            stages = [stage]
        for stage in dict.fromkeys(stages):
            _update_bucket(decision_buckets[stage], opened, outcome)
        first = str(opened.get("blocked_stage") or stages[0] or "unknown")
        _update_bucket(first_blocker_buckets[first], opened, outcome)

    # Opportunity-deduplicated view.  Keep the earliest observable opened row per
    # opportunity id (falling back to decision key) so repeated scan heartbeats do
    # not dominate the audit.  Historical rows often omit a numeric timestamp, so
    # insertion order is the deterministic fallback.
    opportunity_first: Dict[str, tuple[str, Dict[str, Any], Dict[str, Any]]] = {}
    for item in joined:
        key, opened, outcome = item
        opp = str(opened.get("opportunity_cycle_id") or outcome.get("opportunity_cycle_id") or key)
        if opp not in opportunity_first:
            opportunity_first[opp] = item
        else:
            prev = opportunity_first[opp]
            t_new, t_prev = _event_ts(opened), _event_ts(prev[1])
            if t_new and t_prev and t_new < t_prev:
                opportunity_first[opp] = item

    opportunity_buckets: Dict[str, Dict[str, Any]] = defaultdict(_new_bucket)
    for _key, opened, outcome in opportunity_first.values():
        stages = [str(x) for x in (opened.get("all_blocking_gate_stages") or []) if str(x)]
        if not stages:
            stages = [str(opened.get("blocked_stage") or "unknown")]
        for stage in dict.fromkeys(stages):
            _update_bucket(opportunity_buckets[stage], opened, outcome)

    return {
        "schema_version": SCHEMA_VERSION,
        "analysis_type": "gate_value_shadow_proxy",
        "source": str(log_root),
        "event_count": event_count,
        "opened_decision_count": len(opens),
        "finalized_decision_count": len(outcomes),
        "joined_decision_count": len(joined),
        "deduplicated_opportunity_count": len(opportunity_first),
        "statistical_contract": {
            "pnl_data_quality": "SHADOW_PROXY",
            "live_calibration_eligible": False,
            "warning": (
                "Use this report to identify redundancy and prioritize replay. "
                "Do not convert target-hit ratios directly into live win rates or threshold changes."
            ),
        },
        "gate_participation_decision_level": sorted(
            (_finalize_bucket(stage, bucket) for stage, bucket in decision_buckets.items()),
            key=lambda row: (-row["decision_count"], row["gate_stage"]),
        ),
        "first_live_blocker_decision_level": sorted(
            (_finalize_bucket(stage, bucket) for stage, bucket in first_blocker_buckets.items()),
            key=lambda row: (-row["decision_count"], row["gate_stage"]),
        ),
        "gate_participation_opportunity_deduplicated": sorted(
            (_finalize_bucket(stage, bucket) for stage, bucket in opportunity_buckets.items()),
            key=lambda row: (-row["decision_count"], row["gate_stage"]),
        ),
    }


def write_csv(path: Path, rows: Iterable[Mapping[str, Any]]) -> None:
    rows = list(rows)
    if not rows:
        path.write_text("", encoding="utf-8")
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(rows[0].keys()))
        writer.writeheader()
        writer.writerows(rows)


def main() -> None:
    parser = argparse.ArgumentParser(description="TEKEL offline gate-value audit")
    parser.add_argument("log_root", type=Path, help="logs directory or botafin.log file")
    parser.add_argument("--json-out", type=Path, default=None)
    parser.add_argument("--csv-out", type=Path, default=None)
    args = parser.parse_args()
    report = analyze(args.log_root)
    if args.json_out:
        args.json_out.parent.mkdir(parents=True, exist_ok=True)
        args.json_out.write_text(json.dumps(report, indent=2, sort_keys=True), encoding="utf-8")
    if args.csv_out:
        write_csv(args.csv_out, report["gate_participation_opportunity_deduplicated"])
    print(json.dumps(report, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
