#!/usr/bin/env python3
"""Research-only full pre-candidate funnel tracing for TEKEL.

This module has deliberately zero live trading authority. It records what the
existing pipeline actually evaluated, what was skipped/deferred, and why later
stages were never reached. It never changes candidate eligibility, sizing,
BUY/SELL/OCO behavior, exchange state, or risk limits.
"""
from __future__ import annotations

import hashlib
import json
import os
import threading
import time
from copy import deepcopy
from pathlib import Path
from typing import Any, Dict, Iterable, List, Mapping, MutableMapping, Optional, Sequence

SCHEMA_VERSION = 3

PASS = "PASS"
BLOCK = "BLOCK"
DEFERRED = "DEFERRED"
SKIPPED = "SKIPPED"
ERROR = "ERROR"
NOT_EVALUATED = "NOT_EVALUATED"
NOT_APPLICABLE = "NOT_APPLICABLE"
WATCH = "WATCH"

# Canonical chronological order. Stages that are conditional still appear so
# the audit can distinguish "not reached" from "reached but condition false".
PRE_CANDIDATE_STAGES: tuple[str, ...] = (
    "universe_pair",
    "rest_scan_budget",
    "scan_worker_execution",
    "ticker_pair_available",
    "scan_quote_volume",
    "trade_quote_volume",
    "change_24h_upper",
    "change_24h_lower",
    "daily_filter",
    "trade_price_valid",
    "analysis_klines",
    "feature_engineering",
    "legacy_reversal_detection",
    "trade_pair_confirmation",
    "advanced_detection",
    "reclaim_continuation",
    "fresh_ignition",
    "movement_classification",
    "volume_intelligence_5m",
    "candidate_transition",
)


def _safe_scalar(value: Any) -> Any:
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, Mapping):
        return {str(k): _safe_scalar(v) for k, v in list(value.items())[:40]}
    if isinstance(value, (list, tuple, set)):
        return [_safe_scalar(v) for v in list(value)[:40]]
    return str(value)


def make_funnel_trace_id(cycle_id: Any, symbol: str, scan_symbol: str, trade_symbol: str) -> str:
    raw = f"{cycle_id}|{symbol.upper()}|{scan_symbol.upper()}|{trade_symbol.upper()}"
    return "funnel_" + hashlib.sha256(raw.encode("utf-8")).hexdigest()[:20]


def new_trace(
    *,
    cycle_id: Any,
    ts: float,
    symbol: str,
    scan_symbol: str,
    trade_symbol: str,
    analysis_price: float = 0.0,
    trade_price: float = 0.0,
) -> Dict[str, Any]:
    return {
        "schema_version": SCHEMA_VERSION,
        "decision_effect": "research_only_no_live_authority",
        "funnel_trace_id": make_funnel_trace_id(cycle_id, symbol, scan_symbol, trade_symbol),
        "cycle_id": str(cycle_id),
        "ts": float(ts),
        "symbol": str(symbol),
        "scan_symbol": str(scan_symbol),
        "trade_symbol": str(trade_symbol),
        "analysis_price": float(analysis_price or 0.0),
        "trade_price": float(trade_price or 0.0),
        "decision_trace_id": "",
        "opportunity_cycle_id": "",
        "candidate_emitted": False,
        "candidate_status": "",
        "stages": [],
        "terminal_stage": "",
        "terminal_outcome": "",
        "terminal_reason": "",
        "deep_scan_selected": False,
        "coverage": "ticker_only",
    }


def record_stage(
    trace: MutableMapping[str, Any],
    stage: str,
    outcome: str,
    *,
    reason: str = "",
    evidence: Optional[Mapping[str, Any]] = None,
    authority: str = "research_observation",
    terminal: Optional[bool] = None,
) -> None:
    row = {
        "stage": str(stage),
        "outcome": str(outcome),
        "reason": str(reason or ""),
        "authority": str(authority),
        "live_authority": False,
        "evidence": _safe_scalar(dict(evidence or {})),
    }
    trace["last_stage_attempted"] = str(stage)
    stages = trace.setdefault("stages", [])
    if isinstance(stages, list):
        stages.append(row)
    should_terminal = outcome in {BLOCK, DEFERRED, SKIPPED, ERROR} if terminal is None else bool(terminal)
    if should_terminal:
        trace["terminal_stage"] = str(stage)
        trace["terminal_outcome"] = str(outcome)
        trace["terminal_reason"] = str(reason or outcome.lower())


def mark_not_evaluated_after(trace: MutableMapping[str, Any], stage: str, *, reason: str) -> None:
    try:
        index = PRE_CANDIDATE_STAGES.index(stage)
    except ValueError:
        return
    existing = {str(r.get("stage")) for r in trace.get("stages", []) if isinstance(r, Mapping)}
    for later in PRE_CANDIDATE_STAGES[index + 1 :]:
        if later in existing:
            continue
        record_stage(trace, later, NOT_EVALUATED, reason=reason)


def finalize_trace(
    trace: MutableMapping[str, Any],
    *,
    terminal_stage: str = "",
    terminal_outcome: str = "",
    terminal_reason: str = "",
    candidate: Optional[Mapping[str, Any]] = None,
) -> Dict[str, Any]:
    if terminal_stage:
        trace["terminal_stage"] = str(terminal_stage)
    if terminal_outcome:
        trace["terminal_outcome"] = str(terminal_outcome)
    if terminal_reason:
        trace["terminal_reason"] = str(terminal_reason)
    if candidate:
        trace["candidate_emitted"] = True
        trace["candidate_status"] = str(candidate.get("status", ""))
        trace["decision_trace_id"] = str(candidate.get("decision_trace_id", "") or "")
        trace["opportunity_cycle_id"] = str(candidate.get("opportunity_cycle_id", "") or "")
        trace["coverage"] = "deep_scan_candidate"
    elif bool(trace.get("deep_scan_selected")):
        trace["coverage"] = "deep_scan_no_candidate"
    rows = [r for r in trace.get("stages", []) if isinstance(r, Mapping)]
    trace["evaluated_stage_count"] = sum(1 for r in rows if r.get("outcome") != NOT_EVALUATED)
    trace["not_evaluated_stage_count"] = sum(1 for r in rows if r.get("outcome") == NOT_EVALUATED)
    trace["blocked_stage_count"] = sum(1 for r in rows if r.get("outcome") == BLOCK)
    trace["deferred_stage_count"] = sum(1 for r in rows if r.get("outcome") == DEFERRED)
    trace["error_stage_count"] = sum(1 for r in rows if r.get("outcome") == ERROR)
    return dict(trace)


def compact_trace(trace: Mapping[str, Any]) -> Dict[str, Any]:
    """Serialize one trace without repeating downstream NOT_EVALUATED objects.

    V8.23.40 proved that writing ~18 identical ``NOT_EVALUATED`` dictionaries
    for every deferred symbol dominated disk usage.  The canonical stage order
    is fixed in ``PRE_CANDIDATE_STAGES``, so V8.23.41 stores evaluated stage
    rows normally and represents unreached stages as a compact name vector plus
    their common reason.  No audit information is lost: every stage name and
    its NOT_EVALUATED status remain explicit.
    """
    evaluated: List[Dict[str, Any]] = []
    not_evaluated: List[str] = []
    not_eval_reasons: Dict[str, str] = {}
    for row in trace.get("stages", []):
        if not isinstance(row, Mapping):
            continue
        stage = str(row.get("stage") or "")
        outcome = str(row.get("outcome") or "")
        reason = str(row.get("reason") or "")
        if outcome == NOT_EVALUATED:
            if stage:
                not_evaluated.append(stage)
                if reason:
                    not_eval_reasons[stage] = reason
            continue
        evaluated.append({
            "stage": stage,
            "outcome": outcome,
            "reason": reason,
            "evidence": _safe_scalar(row.get("evidence", {})),
        })

    unique_reasons = sorted(set(not_eval_reasons.values()))
    common_not_eval_reason = unique_reasons[0] if len(unique_reasons) == 1 else ""
    payload = {
        "funnel_trace_id": trace.get("funnel_trace_id"),
        "cycle_id": trace.get("cycle_id"),
        "ts": trace.get("ts"),
        "symbol": trace.get("symbol"),
        "scan_symbol": trace.get("scan_symbol"),
        "trade_symbol": trace.get("trade_symbol"),
        "analysis_price": trace.get("analysis_price"),
        "trade_price": trace.get("trade_price"),
        "coverage": trace.get("coverage"),
        "deep_scan_selected": bool(trace.get("deep_scan_selected", False)),
        "candidate_emitted": bool(trace.get("candidate_emitted", False)),
        "candidate_status": trace.get("candidate_status", ""),
        "decision_trace_id": trace.get("decision_trace_id", ""),
        "opportunity_cycle_id": trace.get("opportunity_cycle_id", ""),
        "terminal_stage": trace.get("terminal_stage", ""),
        "terminal_outcome": trace.get("terminal_outcome", ""),
        "terminal_reason": trace.get("terminal_reason", ""),
        "evaluated_stage_count": trace.get("evaluated_stage_count", 0),
        "not_evaluated_stage_count": trace.get("not_evaluated_stage_count", 0),
        "stages": evaluated,
        "not_evaluated_stages": not_evaluated,
        "not_evaluated_reason": common_not_eval_reason,
    }
    if not_evaluated and not common_not_eval_reason:
        payload["not_evaluated_reasons_by_stage"] = not_eval_reasons
    return payload


def terminal_fingerprint(trace: Mapping[str, Any]) -> str:
    payload = {
        "terminal_stage": trace.get("terminal_stage", ""),
        "terminal_outcome": trace.get("terminal_outcome", ""),
        "terminal_reason": trace.get("terminal_reason", ""),
        "candidate_emitted": bool(trace.get("candidate_emitted", False)),
        "candidate_status": trace.get("candidate_status", ""),
        "coverage": trace.get("coverage", ""),
        "stages": [
            (r.get("stage"), r.get("outcome"), r.get("reason", ""))
            for r in trace.get("stages", [])
            if isinstance(r, Mapping)
        ],
    }
    return hashlib.sha256(json.dumps(payload, sort_keys=True, default=str).encode("utf-8")).hexdigest()[:20]


class FunnelTraceJournal:
    """Compact, fail-open, research-only batch journal.

    To avoid turning observability into a latency source, the main loop submits
    one already-built list per cycle. The journal emits every changed terminal
    state and periodically a full heartbeat snapshot. Errors never propagate to
    trading callers.
    """

    def __init__(
        self,
        path: Path,
        *,
        heartbeat_sec: float = 900.0,
        price_heartbeat_sec: float = 60.0,
        max_bytes: int = 64 * 1024 * 1024,
        backup_count: int = 20,
    ) -> None:
        self.path = Path(path)
        # Structural snapshots are expensive; sampled price paths are stored in a
        # separate compact vector at a much higher frequency.
        self.heartbeat_sec = max(60.0, float(heartbeat_sec))
        self.price_heartbeat_sec = max(10.0, float(price_heartbeat_sec))
        self.max_bytes = max(1024 * 1024, int(max_bytes))
        self.backup_count = max(1, int(backup_count))
        self._lock = threading.RLock()
        self._last_fingerprint: Dict[str, str] = {}
        self._last_full_ts = 0.0
        self._last_price_ts = 0.0
        self.last_error = ""
        self.write_count = 0
        self.trace_count = 0

    def _rotate_locked(self, incoming_bytes: int) -> None:
        if not self.path.exists() or self.path.stat().st_size + incoming_bytes <= self.max_bytes:
            return
        oldest = self.path.with_name(f"{self.path.name}.{self.backup_count}")
        if oldest.exists():
            oldest.unlink()
        for idx in range(self.backup_count - 1, 0, -1):
            src = self.path.with_name(f"{self.path.name}.{idx}")
            dst = self.path.with_name(f"{self.path.name}.{idx + 1}")
            if src.exists():
                os.replace(src, dst)
        os.replace(self.path, self.path.with_name(f"{self.path.name}.1"))

    def record_cycle(self, *, cycle_id: Any, traces: Sequence[Mapping[str, Any]], ts: Optional[float] = None) -> Dict[str, Any]:
        now = float(ts if ts is not None else time.time())
        try:
            compact = [compact_trace(t) for t in traces]
            with self._lock:
                full = (now - self._last_full_ts) >= self.heartbeat_sec or not self._last_fingerprint
                price_due = (now - self._last_price_ts) >= self.price_heartbeat_sec or self._last_price_ts <= 0
                selected: List[Dict[str, Any]] = []
                changed_count = 0
                for row in compact:
                    symbol = str(row.get("symbol") or row.get("trade_symbol") or "")
                    fp = terminal_fingerprint(row)
                    if full or self._last_fingerprint.get(symbol) != fp:
                        selected.append(row)
                        if self._last_fingerprint.get(symbol) != fp:
                            changed_count += 1
                    self._last_fingerprint[symbol] = fp

                if not selected and not full and not price_due:
                    return {
                        "written": False,
                        "reason": "no_funnel_change",
                        "cycle_id": str(cycle_id),
                        "trace_count": len(compact),
                        "changed_count": 0,
                        "last_error": self.last_error,
                    }

                terminal_counts: Dict[str, int] = {}
                stage_counts: Dict[str, int] = {}
                if selected or full:
                    for row in compact:
                        outcome = str(row.get("terminal_outcome") or "NONE")
                        terminal_counts[outcome] = terminal_counts.get(outcome, 0) + 1
                        stage = str(row.get("terminal_stage") or "none")
                        stage_counts[stage] = stage_counts.get(stage, 0) + 1

                # Compact price vector preserves sampled MFE/MAE reconstruction
                # without repeating ~20-stage structures for the whole universe.
                price_samples: List[List[Any]] = []
                if price_due:
                    for row in compact:
                        price = row.get("trade_price")
                        try:
                            price_value = float(price or 0.0)
                        except (TypeError, ValueError):
                            price_value = 0.0
                        if price_value <= 0:
                            continue
                        price_samples.append([
                            str(row.get("symbol") or ""),
                            str(row.get("trade_symbol") or ""),
                            price_value,
                        ])

                if full:
                    mode = "full_structural_heartbeat"
                elif selected and price_due:
                    mode = "changed_plus_price"
                elif selected:
                    mode = "changed_only"
                else:
                    mode = "price_only"

                payload = {
                    "schema_version": SCHEMA_VERSION,
                    "event": "pre_candidate_funnel_cycle",
                    "decision_effect": "research_only_no_live_authority",
                    "ts": now,
                    "cycle_id": str(cycle_id),
                    "snapshot_mode": mode,
                    "universe_trace_count": len(compact),
                    "written_trace_count": len(selected),
                    "changed_count": changed_count,
                    "candidate_count": sum(1 for r in compact if r.get("candidate_emitted")),
                    "deep_scan_count": sum(1 for r in compact if r.get("deep_scan_selected")),
                    "terminal_outcome_counts": terminal_counts,
                    "terminal_stage_counts": stage_counts,
                    "price_sample_count": len(price_samples),
                    "traces": selected,
                    "price_samples": price_samples,
                }
                self.path.parent.mkdir(parents=True, exist_ok=True)
                line = json.dumps(payload, ensure_ascii=False, separators=(",", ":"), default=str) + "\n"
                encoded = line.encode("utf-8")
                self._rotate_locked(len(encoded))
                with self.path.open("a", encoding="utf-8") as handle:
                    handle.write(line)
                    handle.flush()
                    os.fsync(handle.fileno())
                self.last_error = ""
                self.write_count += 1
                self.trace_count += len(selected)
                if full:
                    self._last_full_ts = now
                if price_due:
                    self._last_price_ts = now
                return {
                    "written": True,
                    "cycle_id": str(cycle_id),
                    "snapshot_mode": mode,
                    "trace_count": len(compact),
                    "written_trace_count": len(selected),
                    "changed_count": changed_count,
                    "candidate_count": payload["candidate_count"],
                    "deep_scan_count": payload["deep_scan_count"],
                    "price_sample_count": len(price_samples),
                    "last_error": "",
                }
        except Exception as exc:
            self.last_error = f"{type(exc).__name__}:{exc}"
            return {
                "written": False,
                "reason": "funnel_journal_error",
                "cycle_id": str(cycle_id),
                "trace_count": len(traces),
                "error": self.last_error,
            }

    def record_global_pause(
        self,
        *,
        cycle_id: Any,
        reason: str,
        universe_count: int,
        active_trade_status: str = "",
        context: Optional[Mapping[str, Any]] = None,
        ts: Optional[float] = None,
    ) -> Dict[str, Any]:
        """Record one cycle-wide reason that prevented per-symbol evaluation.

        This is deliberately separate from symbol traces.  Global operational
        stops such as startup reconciliation, rate limiting, a network circuit,
        or missing market context should not be misclassified as a strategy
        rejection repeated hundreds of times.
        """
        now = float(ts if ts is not None else time.time())
        try:
            payload = {
                "schema_version": SCHEMA_VERSION,
                "event": "pre_candidate_funnel_global_pause",
                "decision_effect": "research_only_no_live_authority",
                "ts": now,
                "cycle_id": str(cycle_id),
                "reason": str(reason or "global_pause"),
                "universe_count": max(0, int(universe_count or 0)),
                "active_trade_status": str(active_trade_status or ""),
                "context": _safe_scalar(dict(context or {})),
            }
            with self._lock:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                line = json.dumps(payload, ensure_ascii=False, separators=(",", ":"), default=str) + "\n"
                encoded = line.encode("utf-8")
                self._rotate_locked(len(encoded))
                with self.path.open("a", encoding="utf-8") as handle:
                    handle.write(line)
                    handle.flush()
                    os.fsync(handle.fileno())
                self.last_error = ""
                self.write_count += 1
            return {"written": True, "cycle_id": str(cycle_id), "reason": payload["reason"]}
        except Exception as exc:
            self.last_error = f"{type(exc).__name__}:{exc}"
            return {
                "written": False,
                "reason": "funnel_global_pause_journal_error",
                "cycle_id": str(cycle_id),
                "error": self.last_error,
            }

    def snapshot(self) -> Dict[str, Any]:
        with self._lock:
            return {
                "decision_effect": "research_only_no_live_authority",
                "write_count": self.write_count,
                "trace_count": self.trace_count,
                "tracked_symbols": len(self._last_fingerprint),
                "last_full_ts": self._last_full_ts,
                "last_error": self.last_error,
                "heartbeat_sec": self.heartbeat_sec,
                "path": str(self.path),
            }
