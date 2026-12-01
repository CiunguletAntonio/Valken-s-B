#!/usr/bin/env python3
"""Offline learning/replay helper for TEKEL logs.

Usage:
  python3 tekel_learning_replay.py /path/to/logs_dir_or_zip

It does not trade. It extracts closed trades, later same-symbol movement events and
post-sell continuation tracker rows to estimate whether a standard TP was likely
too low, whether runner/re-entry could have helped, and which movement families
deserve more/less room.
"""
from __future__ import annotations

import argparse
import json
import re
import statistics
import zipfile
from collections import defaultdict
from datetime import datetime
from zoneinfo import ZoneInfo
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

from tekel_type_contracts import dict_or_empty

from tekel_unified_decision import (
    STATE_EXECUTABLE,
    STATE_SELECTED,
    assess_trade_path,
    build_net_executable_expectancy,
    normalized_candidate_state,
)

LOG_LINE_RE = re.compile(r"^(?P<ts>\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2},\d{3}) \| (?P<level>\w+) \| (?P<json>\{.*\})$")
REPLAY_FILE_NAMES = {
    "botafin.log",
    "botafin_trades.jsonl",
    "active_opportunity_cost.jsonl",
    "movement_research_scoreboard.jsonl",
    "market_context_snapshots.jsonl",
    "post_sell_continuation_tracker.jsonl",
    "post_loss_recovery_tracker.jsonl",
    "tekel_calibration_ledger.jsonl",
    "tekel_pre_candidate_funnel.jsonl",
}
POST_SELL_EVENT_PREFIX = "post_sell_continuation_"
POST_LOSS_EVENT_PREFIX = "post_loss_recovery_"


def _parse_log_ts(text: str) -> float:
    """Parse application log time in the same timezone used by app.py logging.

    V8.22 replay originally interpreted local Bucharest timestamps as UTC, which
    shifted candidate/trade correlations by three hours during summer time.
    """
    try:
        dt = datetime.strptime(text, "%Y-%m-%d %H:%M:%S,%f").replace(tzinfo=ZoneInfo("Europe/Bucharest"))
        return dt.timestamp()
    except Exception:
        return 0.0


def _safe_float(value: Any, default: float = 0.0) -> float:
    try:
        if value is None:
            return default
        return float(value)
    except Exception:
        return default


def _pct(a: float, b: float) -> float:
    return (b / a - 1.0) if a else 0.0


def _is_replay_file(name: str) -> bool:
    return Path(name).name in REPLAY_FILE_NAMES


def _iter_source_lines(source: Path, *, include_runtime_log: bool = False) -> Iterable[Tuple[str, int, str]]:
    """Stream selected replay files without expanding multi-GB logs in memory."""
    if source.is_dir():
        for path in source.rglob("*"):
            if not path.is_file() or not _is_replay_file(path.name):
                continue
            if path.name == "botafin.log" and not include_runtime_log:
                continue
            name = str(path.relative_to(source))
            with path.open("r", encoding="utf-8", errors="replace") as handle:
                for line_no, line in enumerate(handle, 1):
                    yield name, line_no, line
        return
    if source.suffix.lower() == ".zip":
        with zipfile.ZipFile(source) as archive:
            for name in archive.namelist():
                if not _is_replay_file(name):
                    continue
                if Path(name).name == "botafin.log" and not include_runtime_log:
                    continue
                with archive.open(name, "r") as raw:
                    # Decode one physical line at a time.  This keeps the 3.7+ GB
                    # botafin.log outside process memory while preserving line order.
                    for line_no, raw_line in enumerate(raw, 1):
                        yield name, line_no, raw_line.decode("utf-8", errors="replace")
        return
    raise SystemExit(f"Unsupported source: {source}")


def _event_relevant(payload: Dict[str, Any]) -> bool:
    event = str(payload.get("event") or "")
    return bool(
        event in {
            "movement_later_ran_without_buy",
            "movement_active_trade_hit_target",
            "active_opportunity_cost_snapshot",
            "active_opportunity_cost_summary",
            "calibration_outcome",
            "buy_decision_explained",
            "trade_outcome_explained",
            "pre_candidate_funnel_cycle",
        }
        or event.startswith(POST_SELL_EVENT_PREFIX)
        or event.startswith(POST_LOSS_EVENT_PREFIX)
    )


def load_events(source: Path, *, include_runtime_log: bool = False) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """Load only replay-relevant rows while streaming every source file.

    V8.22 loaded the whole compressed botafin.log as one decoded string.  On the
    audited archive that can exceed several GB and cause avoidable OOM failures.
    """
    trades: List[Dict[str, Any]] = []
    events: List[Dict[str, Any]] = []
    for name, line_no, raw_line in _iter_source_lines(source, include_runtime_log=include_runtime_log):
        base_name = Path(name).name
        line = raw_line.strip()
        if not line:
            continue
        if base_name == "botafin.log":
            match = LOG_LINE_RE.match(line)
            if not match:
                continue
            try:
                payload = json.loads(match.group("json"))
            except Exception:
                continue
            if not isinstance(payload, dict) or not _event_relevant(payload):
                continue
            payload.setdefault("log_ts", _parse_log_ts(match.group("ts")))
            payload.setdefault("source_file", name)
            payload.setdefault("source_line", line_no)
            events.append(payload)
            continue
        try:
            row = json.loads(line)
        except Exception:
            continue
        if not isinstance(row, dict):
            continue
        row.setdefault("source_file", name)
        row.setdefault("source_line", line_no)
        if base_name == "botafin_trades.jsonl":
            trades.append(row)
        elif base_name.endswith(".jsonl"):
            if not row.get("event"):
                inferred_event = {
                    "active_opportunity_cost.jsonl": "active_opportunity_cost_snapshot",
                    "movement_research_scoreboard.jsonl": "movement_research_scoreboard_snapshot",
                    "market_context_snapshots.jsonl": "market_context_snapshot",
                    "tekel_calibration_ledger.jsonl": "calibration_outcome",
                }.get(base_name, "")
                if inferred_event:
                    row["event"] = inferred_event
                    row["event_inferred_from_file"] = True
            if _event_relevant(row):
                events.append(row)
    trades.sort(key=lambda row: _safe_float(row.get("sell_ts") or row.get("journal_ts") or 0.0))
    events.sort(key=lambda row: _safe_float(row.get("log_ts") or row.get("journal_ts") or row.get("sell_ts") or 0.0))
    return trades, events


def _same_trade(trade: Dict[str, Any], row: Dict[str, Any]) -> bool:
    base = str(trade.get("symbol") or "")
    trade_symbol = str(trade.get("trade_symbol") or "")
    row_base = str(row.get("symbol") or "")
    row_trade_symbol = str(row.get("trade_symbol") or "")
    if base and row_base and base != row_base:
        return False
    if trade_symbol and row_trade_symbol and trade_symbol != row_trade_symbol:
        return False
    sell_ts = _safe_float(trade.get("sell_ts"), 0.0)
    row_sell_ts = _safe_float(row.get("sell_ts"), 0.0)
    if sell_ts > 0 and row_sell_ts > 0 and abs(sell_ts - row_sell_ts) > 120:
        return False
    return bool((base and base == row_base) or (trade_symbol and trade_symbol == row_trade_symbol))


def _best_post_sell_tracker(trade: Dict[str, Any], post_sell_events: List[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    matching = [row for row in post_sell_events if _same_trade(trade, row)]
    if not matching:
        return None
    return max(
        matching,
        key=lambda row: (
            _safe_float(row.get("max_after_sell_pct"), 0.0),
            _safe_float(row.get("journal_ts") or row.get("last_seen_ts") or row.get("sell_ts"), 0.0),
        ),
    )

def _best_post_loss_tracker(trade: Dict[str, Any], post_loss_events: List[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    matching = [row for row in post_loss_events if _same_trade(trade, row)]
    if not matching:
        return None
    return max(
        matching,
        key=lambda row: (
            _safe_float(row.get("max_after_sell_pct"), 0.0),
            _safe_float(row.get("max_vs_entry_pct"), -1.0),
            _safe_float(row.get("journal_ts") or row.get("last_seen_ts") or row.get("sell_ts"), 0.0),
        ),
    )


def _classify_after_sell(max_after: float, movement_type: str, tracker_classification: str = "") -> str:
    if tracker_classification:
        return tracker_classification
    cls = "standard_tp_ok"
    if max_after >= 0.02:
        cls = "runner_or_reentry_missed"
    elif max_after >= 0.01:
        cls = "runner_room_possible"
    if movement_type == "reversal_control_shift" and max_after >= 0.006:
        cls = "reversal_runner_bias"
    return cls


def _trade_lifecycle_profile(trade: Dict[str, Any]) -> Dict[str, Any]:
    lifecycle = dict_or_empty(trade.get("movement_lifecycle"))
    instant = dict_or_empty(trade.get("instant_execution"))
    pre_buy = dict_or_empty(instant.get("pre_buy_profile"))
    selection = dict_or_empty(instant.get("selection_profile"))
    gate = dict_or_empty(lifecycle.get("profile"))
    if not gate:
        gate = dict_or_empty(pre_buy.get("lifecycle_gate_profile"))
    if not gate:
        gate = dict_or_empty(selection.get("lifecycle_gate_profile"))
    phase = str(lifecycle.get("phase") or gate.get("phase") or pre_buy.get("lifecycle_phase") or selection.get("lifecycle_phase") or "unknown")
    verdict = str(lifecycle.get("verdict") or gate.get("verdict") or pre_buy.get("lifecycle_verdict") or selection.get("lifecycle_verdict") or "unknown")
    subtype = str(lifecycle.get("reclaim_subtype") or gate.get("reclaim_subtype") or pre_buy.get("lifecycle_reclaim_subtype") or selection.get("lifecycle_reclaim_subtype") or "")
    return {"phase": phase, "verdict": verdict, "reclaim_subtype": subtype, "profile": gate}


def _playbook_signature(trade: Dict[str, Any], lifecycle: Dict[str, Any]) -> str:
    movement_type = str(trade.get("movement_type") or "unknown")
    phase = str(lifecycle.get("phase") or "unknown")
    subtype = str(lifecycle.get("reclaim_subtype") or "") or "none"
    return f"{movement_type}|{phase}|{subtype}".lower()


def run_counterfactual_decision_replay(
    events: List[Dict[str, Any]],
    *,
    trade_path_override: Optional[Dict[str, Any]] = None,
    net_expectancy_override: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Re-run admission decisions from captured pre-BUY inputs.

    This is a deterministic decision counterfactual, not a hindsight candle
    reconstruction. Legacy rows without the required snapshot remain uncovered.
    """
    outcomes: Dict[str, Dict[str, Any]] = {}
    buy_rows: List[Dict[str, Any]] = []
    for event in events:
        trace = str(event.get("decision_trace_id") or "")
        kind = str(event.get("event") or "")
        if kind in {"calibration_outcome", "trade_outcome_explained"} and trace:
            outcome = dict_or_empty(event.get("calibration_outcome")) or event
            outcomes[trace] = dict(outcome)
        if kind == "buy_decision_explained":
            buy_rows.append(event)

    replayed: List[Dict[str, Any]] = []
    missing_input = 0
    for event in buy_rows:
        payload = event.get("counterfactual_decision_input")
        if not isinstance(payload, dict):
            missing_input += 1
            continue
        candidate = dict_or_empty(payload.get("candidate"))
        instant = dict_or_empty(payload.get("instant"))
        path_config = dict(dict_or_empty(payload.get("trade_path_config")))
        expectancy_config = dict(dict_or_empty(payload.get("net_expectancy_config")))
        if trade_path_override:
            path_config.update(trade_path_override)
        if net_expectancy_override:
            expectancy_config.update(net_expectancy_override)

        path = assess_trade_path(candidate, instant, path_config)
        expectancy = build_net_executable_expectancy(path, instant, expectancy_config)
        normalized = normalized_candidate_state(
            candidate,
            blocked_reason=str(payload.get("recorded_blocked_reason") or ""),
            lifecycle_action=str(payload.get("recorded_lifecycle_action") or "allow"),
            path_action=str(path.get("action") or "watch"),
            expectancy_action=str(expectancy.get("action") or "watch"),
            data_action=str(payload.get("recorded_data_action") or "watch"),
            selected=False,
        )
        would_admit = str(normalized.get("state")) in {STATE_EXECUTABLE, STATE_SELECTED}
        trace = str(event.get("decision_trace_id") or "")
        outcome = outcomes.get(trace, {})
        pnl = _safe_float(outcome.get("realized_net_pnl_pct", outcome.get("pnl_pct")), 0.0)
        replayed.append({
            "decision_trace_id": trace or None,
            "trade_symbol": event.get("trade_symbol"),
            "would_admit": would_admit,
            "counterfactual_state": normalized.get("state"),
            "counterfactual_path": path.get("classification"),
            "counterfactual_path_action": path.get("action"),
            "counterfactual_net_expectancy_pct": expectancy.get("net_expectancy_pct"),
            "counterfactual_expectancy_action": expectancy.get("action"),
            "realized_net_pnl_pct": pnl,
            "outcome_available": bool(outcome),
            "winner_retained": bool(outcome) and pnl > 0 and would_admit,
            "winner_rejected": bool(outcome) and pnl > 0 and not would_admit,
            "loser_retained": bool(outcome) and pnl < 0 and would_admit,
            "loser_rejected": bool(outcome) and pnl < 0 and not would_admit,
            "path_profile": path,
            "expectancy_profile": expectancy,
            "normalized_profile": normalized,
        })

    joined = [row for row in replayed if row["outcome_available"]]
    return {
        "mode": "deterministic_pre_buy_decision_counterfactual",
        "legacy_hindsight_reconstruction_used": False,
        "buy_decisions_seen": len(buy_rows),
        "input_snapshots_available": len(replayed),
        "input_snapshots_missing": missing_input,
        "outcomes_joined": len(joined),
        "coverage_ratio": (len(replayed) / len(buy_rows)) if buy_rows else 0.0,
        "winner_retained": sum(1 for row in joined if row["winner_retained"]),
        "winner_rejected": sum(1 for row in joined if row["winner_rejected"]),
        "loser_retained": sum(1 for row in joined if row["loser_retained"]),
        "loser_rejected": sum(1 for row in joined if row["loser_rejected"]),
        "rows": replayed,
        "limitations": [
            "replays admission logic from recorded inputs; it does not synthesize missing order-book/tape history",
            "legacy builds without counterfactual input snapshots are reported as uncovered",
        ],
    }


def analyze(source: Path, *, include_runtime_log: bool = False) -> Dict[str, Any]:
    trades, events = load_events(source, include_runtime_log=include_runtime_log)
    movement_events = [e for e in events if e.get("event") in {"movement_later_ran_without_buy", "movement_active_trade_hit_target"}]
    post_sell_events = [e for e in events if str(e.get("event") or "").startswith(POST_SELL_EVENT_PREFIX)]
    post_loss_events = [e for e in events if str(e.get("event") or "").startswith(POST_LOSS_EVENT_PREFIX)]
    opportunity_cost_events = [e for e in events if e.get("event") in {"active_opportunity_cost_snapshot", "active_opportunity_cost_summary"}]
    calibration_events = [e for e in events if e.get("event") == "calibration_outcome"]
    buy_decision_events = [e for e in events if e.get("event") == "buy_decision_explained"]
    trade_outcome_events = [e for e in events if e.get("event") == "trade_outcome_explained"]
    per_trade: List[Dict[str, Any]] = []
    by_family: Dict[str, List[float]] = defaultdict(list)
    by_type: Dict[str, List[float]] = defaultdict(list)
    by_lifecycle_phase: Dict[str, List[float]] = defaultdict(list)
    by_lifecycle_verdict: Dict[str, List[float]] = defaultdict(list)
    by_lifecycle_subtype: Dict[str, List[float]] = defaultdict(list)
    by_playbook_signature: Dict[str, List[float]] = defaultdict(list)
    by_path_classification: Dict[str, List[float]] = defaultdict(list)
    expectancy_calibration: List[Dict[str, float]] = []

    for trade in trades:
        base = str(trade.get("symbol") or "")
        trade_symbol = str(trade.get("trade_symbol") or "")
        sell_ts = _safe_float(trade.get("sell_ts"), 0.0)
        sell_price = _safe_float(trade.get("sell_price"), 0.0)
        if not base or not sell_ts or not sell_price:
            continue

        later = []
        for event in movement_events:
            ets = _safe_float(event.get("log_ts") or event.get("journal_ts"), 0.0)
            if ets <= sell_ts:
                continue
            if str(event.get("symbol")) != base and str(event.get("trade_symbol")) != trade_symbol:
                continue
            price = _safe_float(event.get("current_price"), 0.0)
            if price <= 0:
                continue
            age = ets - sell_ts
            if age > 24 * 3600:
                continue
            later.append((age, price, _pct(sell_price, price), event))
        later.sort(key=lambda x: x[2], reverse=True)

        tracker = _best_post_sell_tracker(trade, post_sell_events)
        loss_tracker = _best_post_loss_tracker(trade, post_loss_events)
        movement_max_after = later[0][2] if later else 0.0
        movement_time_to_max = later[0][0] if later else 0.0
        tracker_max_after = _safe_float(tracker.get("max_after_sell_pct"), 0.0) if tracker else 0.0
        tracker_time_to_max = _safe_float(tracker.get("time_to_max_after_sell_sec"), 0.0) if tracker else 0.0
        if tracker and tracker_max_after >= movement_max_after:
            max_after = tracker_max_after
            time_to_max = tracker_time_to_max
        else:
            max_after = movement_max_after
            time_to_max = movement_time_to_max

        movement_type = str(trade.get("movement_type") or "unknown")
        movement_family = str(trade.get("movement_family") or "unknown")
        tracker_classification = str(tracker.get("classification") or "") if tracker else ""
        classification = _classify_after_sell(max_after, movement_type, tracker_classification)
        lifecycle = _trade_lifecycle_profile(trade)
        playbook_signature = _playbook_signature(trade, lifecycle)
        reentry_actionable = bool(
            tracker
            and _safe_float(tracker.get("max_after_sell_pct"), 0.0) >= 0.018
            and _safe_float(tracker.get("last_after_sell_pct"), 0.0) >= 0.006
            and 0.002 <= max(0.0, _safe_float(tracker.get("max_after_sell_pct"), 0.0) - _safe_float(tracker.get("last_after_sell_pct"), 0.0)) <= 0.018
            and _safe_float(tracker.get("last_after_sell_pct"), 0.0) <= 0.055
        )
        lifecycle_gate = dict_or_empty(lifecycle.get("profile"))
        path_profile = dict_or_empty(trade.get("trade_path_profile"))
        if not path_profile:
            path_profile = dict_or_empty(lifecycle_gate.get("trade_path_profile"))
        expectancy_profile = dict_or_empty(trade.get("net_expectancy_profile"))
        if not expectancy_profile:
            expectancy_profile = dict_or_empty(lifecycle_gate.get("net_expectancy_profile"))
        gross_realized = _safe_float(trade.get("gross_pnl_pct", trade.get("pnl_pct_vs_buy")), 0.0)
        net_realized = _safe_float(trade.get("pnl_pct", trade.get("estimated_net_pnl_pct", gross_realized)), gross_realized)
        path_classification = str(trade.get("trade_path_classification") or path_profile.get("classification") or "unknown")
        row = {
            "decision_trace_id": trade.get("decision_trace_id"),
            "symbol": base,
            "trade_symbol": trade_symbol,
            "sell_ts": sell_ts,
            "realized_pct": net_realized,
            "gross_realized_pct": gross_realized,
            "net_realized_pct": net_realized,
            "movement_type": movement_type,
            "movement_family": movement_family,
            "lifecycle_phase": lifecycle.get("phase", "unknown"),
            "lifecycle_verdict": lifecycle.get("verdict", "unknown"),
            "lifecycle_reclaim_subtype": lifecycle.get("reclaim_subtype", ""),
            "playbook_signature": playbook_signature,
            "path_classification": path_classification,
            "path_directness_score": _safe_float(path_profile.get("directness_score"), 0.0),
            "path_shakeout_risk_score": _safe_float(path_profile.get("shakeout_risk_score"), 0.0),
            "path_distribution_risk_score": _safe_float(path_profile.get("distribution_risk_score"), 0.0),
            "expected_mfe_p50_pct": _safe_float(path_profile.get("expected_mfe_p50_pct"), 0.0),
            "expected_mae_p50_pct": _safe_float(path_profile.get("expected_mae_p50_pct"), 0.0),
            "expected_time_to_mfe_sec": _safe_float(path_profile.get("expected_time_to_mfe_sec"), 0.0),
            "net_expectancy_pct": _safe_float(expectancy_profile.get("net_expectancy_pct"), 0.0),
            "actual_mfe_pct": _safe_float(trade.get("max_unrealized_pct"), 0.0),
            "actual_mae_pct": _safe_float(trade.get("min_unrealized_pct"), 0.0),
            "hold_sec": _safe_float(trade.get("hold_sec"), 0.0),
            "exit_reason": trade.get("exit_reason") or trade.get("reason") or trade.get("post_buy_thesis_reason") or trade.get("status"),
            "data_quality_state": trade.get("data_quality_state"),
            "tradeability_regime": trade.get("tradeability_regime"),
            "lifecycle_expected_mfe_pct": _safe_float(lifecycle_gate.get("expected_mfe_pct"), 0.0),
            "lifecycle_durable_confirmation": bool(lifecycle_gate.get("durable_confirmation", False)),
            "max_after_sell_pct_observed": max_after,
            "time_to_max_after_sell_sec": time_to_max,
            "classification": classification,
            "samples_after_sell": len(later),
            "post_sell_tracker_samples": 1 if tracker else 0,
            "post_sell_tracker_event": tracker.get("event") if tracker else "",
            "post_sell_tracker_reasons": tracker.get("reasons", tracker.get("learning_reasons", [])) if tracker else [],
            "reentry_actionable_by_v88_rules": reentry_actionable,
            "post_sell_tracker_last_after_sell_pct": _safe_float(tracker.get("last_after_sell_pct"), 0.0) if tracker else 0.0,
            "post_sell_tracker_pullback_from_max_pct": max(0.0, tracker_max_after - (_safe_float(tracker.get("last_after_sell_pct"), 0.0) if tracker else 0.0)),
            "post_loss_tracker_samples": 1 if loss_tracker else 0,
            "post_loss_classification": str(loss_tracker.get("classification", "")) if loss_tracker else "",
            "post_loss_max_after_sell_pct": _safe_float(loss_tracker.get("max_after_sell_pct"), 0.0) if loss_tracker else 0.0,
            "post_loss_time_to_max_after_sell_sec": _safe_float(loss_tracker.get("time_to_max_after_sell_sec"), 0.0) if loss_tracker else 0.0,
            "post_loss_max_vs_entry_pct": _safe_float(loss_tracker.get("max_vs_entry_pct"), 0.0) if loss_tracker else 0.0,
            "post_loss_last_vs_entry_pct": _safe_float(loss_tracker.get("last_vs_entry_pct"), 0.0) if loss_tracker else 0.0,
            "post_loss_reentry_actionable": bool(loss_tracker.get("post_loss_reentry_actionable", False)) if loss_tracker else False,
            "post_loss_learning_reasons": loss_tracker.get("learning_reasons", []) if loss_tracker else [],
        }
        per_trade.append(row)
        by_family[movement_family].append(max_after)
        by_type[movement_type].append(max_after)
        by_lifecycle_phase[str(lifecycle.get("phase", "unknown"))].append(max_after)
        by_lifecycle_verdict[str(lifecycle.get("verdict", "unknown"))].append(max_after)
        by_lifecycle_subtype[str(lifecycle.get("reclaim_subtype", ""))].append(max_after)
        by_playbook_signature[playbook_signature].append(net_realized)
        by_path_classification[path_classification].append(net_realized)
        expectancy_calibration.append({
            "predicted_net_expectancy_pct": _safe_float(expectancy_profile.get("net_expectancy_pct"), 0.0),
            "actual_net_pnl_pct": net_realized,
            "expected_mfe_pct": _safe_float(path_profile.get("expected_mfe_p50_pct"), 0.0),
            "actual_mfe_pct": _safe_float(trade.get("max_unrealized_pct"), 0.0),
            "expected_mae_pct": _safe_float(path_profile.get("expected_mae_p50_pct"), 0.0),
            "actual_mae_pct": _safe_float(trade.get("min_unrealized_pct"), 0.0),
        })

    def summarize(groups: Dict[str, List[float]]) -> Dict[str, Any]:
        out: Dict[str, Any] = {}
        for key, vals in groups.items():
            if not vals:
                continue
            out[key] = {
                "count": len(vals),
                "avg_max_after_sell_pct": sum(vals) / len(vals),
                "median_max_after_sell_pct": statistics.median(vals),
                "hit_1pct_after_sell": sum(1 for v in vals if v >= 0.01),
                "hit_2pct_after_sell": sum(1 for v in vals if v >= 0.02),
            }
        return out

    def summarize_playbook(groups: Dict[str, List[float]]) -> Dict[str, Any]:
        out: Dict[str, Any] = {}
        for key, vals in groups.items():
            if not vals:
                continue
            losses = sum(1 for v in vals if v < 0)
            wins = sum(1 for v in vals if v > 0)
            out[key] = {
                "count": len(vals),
                "avg_realized_pct": sum(vals) / len(vals),
                "win_rate": wins / len(vals),
                "losses": losses,
                "wins": wins,
                "degraded_candidate": len(vals) >= 3 and (losses >= 2 or (sum(vals) / len(vals)) <= -0.0025),
            }
        return out

    def summarize_pnl_groups(groups: Dict[str, List[float]]) -> Dict[str, Any]:
        out: Dict[str, Any] = {}
        for key, vals in groups.items():
            if not vals:
                continue
            profits = sum(v for v in vals if v > 0)
            losses_abs = abs(sum(v for v in vals if v < 0))
            out[key] = {
                "count": len(vals),
                "avg_net_pnl_pct": sum(vals) / len(vals),
                "median_net_pnl_pct": statistics.median(vals),
                "win_rate": sum(1 for v in vals if v > 0) / len(vals),
                "profit_factor": profits / losses_abs if losses_abs > 0 else (999.0 if profits > 0 else 0.0),
            }
        return out

    prediction_rows = [row for row in expectancy_calibration if row["predicted_net_expectancy_pct"] or row["actual_net_pnl_pct"]]
    expectancy_summary = {
        "sample_count": len(prediction_rows),
        "avg_predicted_net_expectancy_pct": (sum(r["predicted_net_expectancy_pct"] for r in prediction_rows) / len(prediction_rows)) if prediction_rows else 0.0,
        "avg_actual_net_pnl_pct": (sum(r["actual_net_pnl_pct"] for r in prediction_rows) / len(prediction_rows)) if prediction_rows else 0.0,
        "avg_expected_mfe_pct": (sum(r["expected_mfe_pct"] for r in prediction_rows) / len(prediction_rows)) if prediction_rows else 0.0,
        "avg_actual_mfe_pct": (sum(r["actual_mfe_pct"] for r in prediction_rows) / len(prediction_rows)) if prediction_rows else 0.0,
        "avg_expected_mae_pct": (sum(r["expected_mae_pct"] for r in prediction_rows) / len(prediction_rows)) if prediction_rows else 0.0,
        "avg_actual_mae_pct": (sum(r["actual_mae_pct"] for r in prediction_rows) / len(prediction_rows)) if prediction_rows else 0.0,
        "warning": "heuristic probabilities/expectancies require out-of-sample calibration",
    }
    counterfactual = run_counterfactual_decision_replay(events)

    return {
        "source": str(source),
        "runtime_log_included": include_runtime_log,
        "runtime_log_note": "botafin.log is optional because audited archives can expand beyond 3.7 GB; structured journals remain the default replay source",
        "closed_trades": len(trades),
        "events_loaded": len(events),
        "movement_events": len(movement_events),
        "post_sell_tracker_events": len(post_sell_events),
        "post_loss_recovery_events": len(post_loss_events),
        "active_opportunity_cost_events": len(opportunity_cost_events),
        "calibration_events": len(calibration_events),
        "buy_decision_explained_events": len(buy_decision_events),
        "trade_outcome_explained_events": len(trade_outcome_events),
        "log_timezone": "Europe/Bucharest",
        "per_trade": per_trade,
        "by_movement_family": summarize(by_family),
        "by_movement_type": summarize(by_type),
        "by_lifecycle_phase": summarize(by_lifecycle_phase),
        "by_lifecycle_verdict": summarize(by_lifecycle_verdict),
        "by_lifecycle_reclaim_subtype": summarize(by_lifecycle_subtype),
        "by_playbook_signature_realized": summarize_playbook(by_playbook_signature),
        "by_trade_path_net_result": summarize_pnl_groups(by_path_classification),
        "expectancy_calibration": expectancy_summary,
        "counterfactual_decision_replay": counterfactual,
        "top_runner_missed": sorted(per_trade, key=lambda r: r["max_after_sell_pct_observed"], reverse=True)[:20],
        "top_reentry_actionable_v88": [r for r in sorted(per_trade, key=lambda r: r["max_after_sell_pct_observed"], reverse=True) if r.get("reentry_actionable_by_v88_rules")][:20],
        "top_post_loss_recovery": [r for r in sorted(per_trade, key=lambda r: r.get("post_loss_max_after_sell_pct", 0.0), reverse=True) if r.get("post_loss_tracker_samples")][:20],
        "top_post_loss_reentry_actionable": [r for r in sorted(per_trade, key=lambda r: r.get("post_loss_max_after_sell_pct", 0.0), reverse=True) if r.get("post_loss_reentry_actionable")][:20],
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("source", help="TEKEL logs directory or zip")
    parser.add_argument("--output", "-o", default="", help="Optional output JSON path")
    parser.add_argument(
        "--include-runtime-log",
        action="store_true",
        help="Also stream botafin.log. This can process several GB and is intentionally opt-in.",
    )
    args = parser.parse_args()
    report = analyze(Path(args.source), include_runtime_log=args.include_runtime_log)
    text = json.dumps(report, indent=2, ensure_ascii=False, default=str)
    if args.output:
        Path(args.output).write_text(text, encoding="utf-8")
    print(text)


if __name__ == "__main__":
    main()
