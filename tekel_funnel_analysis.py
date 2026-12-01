#!/usr/bin/env python3
"""Offline analysis for V8.23.41 pre-candidate funnel journals.

Consumes ``tekel_pre_candidate_funnel.jsonl`` plus rotated siblings and produces
stage coverage, blocker/deferred counts, and sampled forward price-path outcomes.
This tool is offline-only and has no live trading authority.
"""
from __future__ import annotations

import argparse
import csv
import json
from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple


def _f(value: Any, default: float = 0.0) -> float:
    try:
        return float(value)
    except Exception:
        return default


def _journal_paths(path: Path) -> List[Path]:
    if path.is_dir():
        matches = list(path.rglob("tekel_pre_candidate_funnel.jsonl"))
        matches += list(path.rglob("tekel_pre_candidate_funnel.jsonl.*"))
        return sorted(set(matches), key=lambda p: (str(p.parent), p.name))
    if path.is_file():
        siblings = [path]
        siblings += sorted(path.parent.glob(path.name + ".*"))
        return [p for p in siblings if p.is_file()]
    return []


def iter_traces(path: Path) -> Iterable[Dict[str, Any]]:
    for journal in _journal_paths(path):
        with journal.open("r", encoding="utf-8", errors="replace") as handle:
            for line_no, line in enumerate(handle, 1):
                line = line.strip()
                if not line:
                    continue
                try:
                    payload = json.loads(line)
                except Exception:
                    continue
                if not isinstance(payload, dict) or payload.get("event") != "pre_candidate_funnel_cycle":
                    continue
                batch_ts = _f(payload.get("ts"))
                mode = str(payload.get("snapshot_mode") or "")
                for trace in payload.get("traces", []):
                    if not isinstance(trace, dict):
                        continue
                    row = dict(trace)
                    row.setdefault("ts", batch_ts)
                    row["snapshot_mode"] = mode
                    row["source_file"] = str(journal)
                    row["source_line"] = line_no
                    row["price_sample_only"] = False
                    yield row
                # V8.23.41 compact price vectors keep sampled MFE/MAE resolution
                # without repeating every structural stage once per minute.
                for sample in payload.get("price_samples", []):
                    if not isinstance(sample, list) or len(sample) < 3:
                        continue
                    try:
                        price = float(sample[2])
                    except Exception:
                        continue
                    if price <= 0:
                        continue
                    yield {
                        "symbol": str(sample[0] or ""),
                        "trade_symbol": str(sample[1] or ""),
                        "trade_price": price,
                        "ts": batch_ts,
                        "snapshot_mode": mode,
                        "price_sample_only": True,
                        "source_file": str(journal),
                        "source_line": line_no,
                    }


@dataclass
class Episode:
    symbol: str
    scan_symbol: str
    trade_symbol: str
    start_ts: float
    entry_price: float
    terminal_stage: str
    terminal_outcome: str
    terminal_reason: str
    coverage: str
    funnel_trace_id: str
    candidate_emitted: bool


def build_episodes(rows: Sequence[Mapping[str, Any]]) -> List[Episode]:
    last_signature: Dict[str, Tuple[str, str, str, bool]] = {}
    episodes: List[Episode] = []
    for row in sorted(rows, key=lambda r: (_f(r.get("ts")), str(r.get("symbol") or ""))):
        if bool(row.get("price_sample_only", False)):
            continue
        symbol = str(row.get("symbol") or "")
        if not symbol:
            continue
        signature = (
            str(row.get("terminal_stage") or ""),
            str(row.get("terminal_outcome") or ""),
            str(row.get("terminal_reason") or ""),
            bool(row.get("candidate_emitted", False)),
        )
        if last_signature.get(symbol) == signature:
            continue
        last_signature[symbol] = signature
        price = _f(row.get("trade_price"))
        if price <= 0:
            continue
        episodes.append(Episode(
            symbol=symbol,
            scan_symbol=str(row.get("scan_symbol") or ""),
            trade_symbol=str(row.get("trade_symbol") or ""),
            start_ts=_f(row.get("ts")),
            entry_price=price,
            terminal_stage=signature[0],
            terminal_outcome=signature[1],
            terminal_reason=signature[2],
            coverage=str(row.get("coverage") or ""),
            funnel_trace_id=str(row.get("funnel_trace_id") or ""),
            candidate_emitted=signature[3],
        ))
    return episodes


def _future_path(series: Sequence[Tuple[float, float]], start_ts: float, horizon_sec: float) -> List[Tuple[float, float]]:
    end = start_ts + horizon_sec
    return [(ts, px) for ts, px in series if start_ts <= ts <= end and px > 0]


def evaluate_episodes(
    rows: Sequence[Mapping[str, Any]],
    episodes: Sequence[Episode],
    *,
    horizon_sec: float = 4 * 3600,
    target_pct: float = 0.02,
    stop_pct: float = -0.04,
) -> List[Dict[str, Any]]:
    series_by_symbol: Dict[str, List[Tuple[float, float]]] = defaultdict(list)
    for row in rows:
        symbol = str(row.get("symbol") or "")
        ts = _f(row.get("ts"))
        px = _f(row.get("trade_price"))
        if symbol and ts > 0 and px > 0:
            series_by_symbol[symbol].append((ts, px))
    for symbol in series_by_symbol:
        # de-duplicate timestamp samples, keeping latest payload
        tmp: Dict[float, float] = {}
        for ts, px in series_by_symbol[symbol]:
            tmp[ts] = px
        series_by_symbol[symbol] = sorted(tmp.items())

    results: List[Dict[str, Any]] = []
    for ep in episodes:
        path = _future_path(series_by_symbol.get(ep.symbol, []), ep.start_ts, horizon_sec)
        if not path:
            continue
        max_gain = max(px / ep.entry_price - 1.0 for _, px in path)
        min_gain = min(px / ep.entry_price - 1.0 for _, px in path)
        target_ts: Optional[float] = None
        stop_ts: Optional[float] = None
        for ts, px in path:
            gain = px / ep.entry_price - 1.0
            if target_ts is None and gain >= target_pct:
                target_ts = ts
            if stop_ts is None and gain <= stop_pct:
                stop_ts = ts
            if target_ts is not None and stop_ts is not None:
                break
        if target_ts is None:
            target_before_stop: Optional[bool] = False if stop_ts is not None else None
        elif stop_ts is None:
            target_before_stop = True
        else:
            target_before_stop = target_ts <= stop_ts
        results.append({
            "symbol": ep.symbol,
            "scan_symbol": ep.scan_symbol,
            "trade_symbol": ep.trade_symbol,
            "start_ts": ep.start_ts,
            "entry_price": ep.entry_price,
            "terminal_stage": ep.terminal_stage,
            "terminal_outcome": ep.terminal_outcome,
            "terminal_reason": ep.terminal_reason,
            "coverage": ep.coverage,
            "candidate_emitted": ep.candidate_emitted,
            "funnel_trace_id": ep.funnel_trace_id,
            "horizon_sec": horizon_sec,
            "sample_count": len(path),
            "max_gain_pct": max_gain * 100.0,
            "min_gain_pct": min_gain * 100.0,
            "target_pct": target_pct * 100.0,
            "stop_pct": stop_pct * 100.0,
            "time_to_target_sec": None if target_ts is None else max(0.0, target_ts - ep.start_ts),
            "time_to_stop_sec": None if stop_ts is None else max(0.0, stop_ts - ep.start_ts),
            "target_before_stop": target_before_stop,
            "data_quality": "SAMPLED_FUNNEL_HEARTBEAT_PRICE_PATH",
            "live_calibration_eligible": False,
        })
    return results


def summarize(rows: Sequence[Mapping[str, Any]], outcomes: Sequence[Mapping[str, Any]]) -> Dict[str, Any]:
    structural_rows = [r for r in rows if not bool(r.get("price_sample_only", False))]
    price_rows = [r for r in rows if bool(r.get("price_sample_only", False))]
    terminal_stages = Counter(str(r.get("terminal_stage") or "none") for r in structural_rows)
    terminal_outcomes = Counter(str(r.get("terminal_outcome") or "NONE") for r in structural_rows)
    reasons = Counter(str(r.get("terminal_reason") or "") for r in structural_rows)
    symbols = {str(r.get("symbol") or "") for r in rows if r.get("symbol")}
    full_snapshots = sum(1 for r in structural_rows if r.get("snapshot_mode") in {"full_heartbeat", "full_structural_heartbeat"})

    by_stage: Dict[str, Dict[str, Any]] = {}
    grouped: Dict[str, List[Mapping[str, Any]]] = defaultdict(list)
    for out in outcomes:
        grouped[str(out.get("terminal_stage") or "none")].append(out)
    for stage, items in sorted(grouped.items()):
        resolved = [x for x in items if x.get("target_before_stop") is not None]
        target_first = [x for x in resolved if x.get("target_before_stop") is True]
        by_stage[stage] = {
            "episodes": len(items),
            "resolved_target_or_stop": len(resolved),
            "target_before_stop_count": len(target_first),
            "target_before_stop_ratio": (len(target_first) / len(resolved)) if resolved else None,
            "avg_max_gain_pct": sum(_f(x.get("max_gain_pct")) for x in items) / len(items) if items else None,
            "avg_min_gain_pct": sum(_f(x.get("min_gain_pct")) for x in items) / len(items) if items else None,
        }
    return {
        "schema_version": 3,
        "journal_compatibility": "V8.23.40 schema1 + V8.23.41 schema2/3",
        "data_quality": "SAMPLED_FUNNEL_HEARTBEAT_PRICE_PATH",
        "live_calibration_eligible": False,
        "trace_rows": len(structural_rows),
        "price_sample_rows": len(price_rows),
        "symbols": len(symbols),
        "full_heartbeat_trace_rows": full_snapshots,
        "candidate_trace_rows": sum(1 for r in structural_rows if r.get("candidate_emitted")),
        "deep_scan_trace_rows": sum(1 for r in structural_rows if r.get("deep_scan_selected")),
        "terminal_stage_counts": dict(terminal_stages),
        "terminal_outcome_counts": dict(terminal_outcomes),
        "top_terminal_reasons": reasons.most_common(30),
        "episode_count": len(outcomes),
        "stage_outcomes": by_stage,
    }

def write_csv(path: Path, rows: Sequence[Mapping[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fields = [
        "symbol", "scan_symbol", "trade_symbol", "start_ts", "entry_price",
        "terminal_stage", "terminal_outcome", "terminal_reason", "coverage",
        "candidate_emitted", "funnel_trace_id", "horizon_sec", "sample_count",
        "max_gain_pct", "min_gain_pct", "target_pct", "stop_pct",
        "time_to_target_sec", "time_to_stop_sec", "target_before_stop",
        "data_quality", "live_calibration_eligible",
    ]
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields)
        writer.writeheader()
        for row in rows:
            writer.writerow({k: row.get(k) for k in fields})


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("source", help="funnel journal file or logs directory")
    parser.add_argument("--horizon-hours", type=float, default=4.0)
    parser.add_argument("--target-pct", type=float, default=2.0, help="percentage points, default +2")
    parser.add_argument("--stop-pct", type=float, default=-4.0, help="percentage points, default -4")
    parser.add_argument("--json", dest="json_out", default="")
    parser.add_argument("--csv", dest="csv_out", default="")
    args = parser.parse_args()

    traces = list(iter_traces(Path(args.source)))
    episodes = build_episodes(traces)
    outcomes = evaluate_episodes(
        traces,
        episodes,
        horizon_sec=max(60.0, args.horizon_hours * 3600.0),
        target_pct=args.target_pct / 100.0,
        stop_pct=args.stop_pct / 100.0,
    )
    report = summarize(traces, outcomes)
    output = json.dumps(report, ensure_ascii=False, indent=2)
    print(output)
    if args.json_out:
        Path(args.json_out).write_text(output + "\n", encoding="utf-8")
    if args.csv_out:
        write_csv(Path(args.csv_out), outcomes)


if __name__ == "__main__":
    main()
