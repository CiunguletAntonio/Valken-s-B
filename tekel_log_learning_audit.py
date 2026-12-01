#!/usr/bin/env python3
"""Audit TEKEL runtime logs for learning-dataset completeness.

This utility deliberately audits *what the bot recorded*, not hypothetical
market outcomes. It verifies that every executable finalist has a matching
research decision, reports stream churn and lifecycle chatter, and highlights
high-volume telemetry that can hide rare decision events.
"""
from __future__ import annotations

import argparse
import gzip
import json
from collections import Counter
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, Iterable, Iterator, List, Sequence, Tuple


def _open_text(path: Path):
    return gzip.open(path, "rt", encoding="utf-8", errors="replace") if path.suffix == ".gz" else path.open("r", encoding="utf-8", errors="replace")


def _parse_ts(raw: str) -> float:
    try:
        return datetime.strptime(raw.strip(), "%Y-%m-%d %H:%M:%S,%f").timestamp()
    except ValueError:
        return 0.0


def iter_records(paths: Iterable[Path]) -> Iterator[Tuple[float, Dict[str, Any], str]]:
    for path in paths:
        with _open_text(path) as handle:
            for line in handle:
                parts = line.rstrip("\n").split(" | ", 2)
                if len(parts) != 3:
                    continue
                try:
                    payload = json.loads(parts[2])
                except json.JSONDecodeError:
                    continue
                if isinstance(payload, dict):
                    yield _parse_ts(parts[0]), payload, path.name


def audit_records(records: Iterable[Tuple[float, Dict[str, Any], str]], *, match_window_sec: float = 3.0) -> Dict[str, Any]:
    event_counts: Counter[str] = Counter()
    finalists: List[Dict[str, Any]] = []
    research: List[Dict[str, Any]] = []
    transitions: Counter[str] = Counter()
    blocked_counterfactual_opened: Counter[str] = Counter()
    blocked_counterfactual_finalized: Counter[str] = Counter()

    for ts, row, source in records:
        event = str(row.get("event") or "")
        if not event:
            continue
        event_counts[event] += 1
        if event == "candidate_ranking_snapshot" and int(row.get("candidate_count") or 0) > 0 and row.get("chosen_trade_symbol"):
            finalists.append({
                "ts": ts,
                "source": source,
                "symbol": row.get("chosen_symbol"),
                "trade_symbol": row.get("chosen_trade_symbol"),
                "decision_trace_id": row.get("chosen_decision_trace_id"),
                "path": (row.get("chosen_trade_path_profile") or {}).get("classification"),
                "market_heat": row.get("market_heat"),
            })
        elif event == "instant_research_paper_decision" and str(row.get("decision") or "") == "would_buy":
            research.append({
                "ts": ts,
                "source": source,
                "symbol": row.get("symbol"),
                "trade_symbol": row.get("trade_symbol"),
                "decision_key": row.get("decision_key"),
                "opportunity_cycle_id": row.get("opportunity_cycle_id"),
            })
        elif event == "blocked_counterfactual_opened":
            blocked_counterfactual_opened[str(row.get("blocked_reason") or "unknown")] += 1
        elif event == "blocked_counterfactual_outcome_finalized":
            blocked_counterfactual_finalized[str(row.get("blocked_reason") or "unknown")] += 1
        elif event in {"alert_state_transition", "alert_lifecycle_transition"}:
            old = str(row.get("old_state") or row.get("from_state") or "UNKNOWN")
            new = str(row.get("new_state") or row.get("to_state") or "UNKNOWN")
            transitions[f"{old}->{new}"] += 1

    used_research: set[int] = set()
    matched: List[Dict[str, Any]] = []
    missing: List[Dict[str, Any]] = []
    for finalist in finalists:
        best_index = None
        best_delta = None
        for index, decision in enumerate(research):
            if index in used_research or decision.get("trade_symbol") != finalist.get("trade_symbol"):
                continue
            delta = abs(float(decision.get("ts") or 0.0) - float(finalist.get("ts") or 0.0))
            if delta <= match_window_sec and (best_delta is None or delta < best_delta):
                best_index = index
                best_delta = delta
        if best_index is None:
            missing.append(dict(finalist))
        else:
            used_research.add(best_index)
            matched.append({**finalist, "matched_research_delta_sec": best_delta})

    high_volume = [
        {"event": event, "count": count}
        for event, count in event_counts.most_common(30)
        if count >= 100
    ]
    return {
        "schema_version": 1,
        "executable_finalist_count": len(finalists),
        "research_would_buy_count": len(research),
        "matched_finalist_count": len(matched),
        "missing_research_decision_count": len(missing),
        "missing_research_decisions": missing,
        "dataset_complete": len(missing) == 0,
        "stream_churn": {
            "tape_connected": event_counts.get("live_tape_connected", 0),
            "tape_closed": event_counts.get("live_tape_closed", 0),
            "depth_connected": event_counts.get("live_depth_connected", 0),
            "depth_closed": event_counts.get("live_depth_closed", 0),
            "subscription_updates": event_counts.get("live_stream_subscription_update_sent", 0),
            "subscription_rejections": event_counts.get("live_stream_subscription_rejected", 0),
            "subscription_ack_timeouts": event_counts.get("live_stream_subscription_ack_timeout", 0),
        },
        "lifecycle_chatter": dict(transitions.most_common()),
        "blocked_counterfactual": {
            "opened_count": sum(blocked_counterfactual_opened.values()),
            "finalized_count": sum(blocked_counterfactual_finalized.values()),
            "opened_by_reason": dict(blocked_counterfactual_opened.most_common()),
            "finalized_by_reason": dict(blocked_counterfactual_finalized.most_common()),
        },
        "high_volume_events": high_volume,
        "event_counts": dict(event_counts),
        "live_calibration_eligible": False,
        "auto_live_mutation": False,
    }


def discover_logs(inputs: Sequence[str]) -> List[Path]:
    discovered: List[Path] = []
    for raw in inputs:
        path = Path(raw).expanduser()
        if path.is_dir():
            discovered.extend(sorted(item for item in path.rglob("botafin.log*") if item.is_file()))
        elif path.is_file():
            discovered.append(path)
    # Preserve deterministic order while removing duplicates.
    return list(dict.fromkeys(item.resolve() for item in discovered))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("inputs", nargs="+", help="Log files or directories containing botafin.log*")
    parser.add_argument("--json-out", type=Path)
    parser.add_argument("--require-complete", action="store_true", help="Exit non-zero when a finalist has no research decision")
    args = parser.parse_args()
    paths = discover_logs(args.inputs)
    if not paths:
        parser.error("No botafin.log* files found")
    report = audit_records(iter_records(paths))
    report["files"] = [str(path) for path in paths]
    rendered = json.dumps(report, indent=2, sort_keys=True, default=str)
    if args.json_out:
        args.json_out.parent.mkdir(parents=True, exist_ok=True)
        args.json_out.write_text(rendered + "\n", encoding="utf-8")
    print(rendered)
    return 2 if args.require_complete and not report["dataset_complete"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
