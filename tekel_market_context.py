#!/usr/bin/env python3
"""Pure market-context aggregation for TEKEL.

This module owns market-breadth measurement, not order execution.  It keeps the
historical all-scan-row view for replay, a current-cycle observed-only view for
diagnostics, and a rolling observed-only window that V8.23.41 can use as the
live market-regime input once coverage is sufficient.

V8.23.41 reliability rule:
- deferred/timeout/error rows are never reinterpreted as zero-return observations
  for the live rolling view;
- only actually observed deep-scan rows enter the rolling population;
- live authority remains fail-closed until the rolling population reaches the
  configured minimum coverage;
- legacy/current-cycle views remain logged so the behavior change is auditable.
"""
from __future__ import annotations

import math
import threading
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence


UNKNOWN_MOVEMENTS = {"", "unknown", "no_actionable_edge", "fake_bounce_or_exhaustion"}
UNKNOWN_FOCUS = {"", "unknown", "none", "null", "None"}


def _f(value: Any, default: float = 0.0) -> float:
    try:
        out = float(value)
    except (TypeError, ValueError):
        return default
    return out if math.isfinite(out) else default


def _b(value: Any, default: bool = False) -> bool:
    if isinstance(value, bool):
        return value
    if value is None:
        return default
    text = str(value).strip().lower()
    if text in {"1", "true", "yes", "on"}:
        return True
    if text in {"0", "false", "no", "off"}:
        return False
    return default


def _population_dispersion(values: Sequence[float]) -> float:
    if len(values) < 2:
        return 0.0
    mean = sum(values) / len(values)
    return math.sqrt(sum((value - mean) ** 2 for value in values) / len(values))


def row_has_current_return_observation(row: Mapping[str, Any]) -> bool:
    """Whether this row contains fresh 30m/1h return evidence for this scan.

    New production rows write ``market_returns_known`` explicitly.  Legacy
    callers/tests do not have the field; they are treated as observed to keep
    backward compatibility for direct pure-function use and old replay fixtures.
    """
    if "market_returns_known" in row:
        return _b(row.get("market_returns_known"), False)
    return True


def row_has_current_movement_observation(row: Mapping[str, Any]) -> bool:
    """Whether movement classification was actually evaluated this cycle."""
    if "movement_observation_known" in row:
        return _b(row.get("movement_observation_known"), False)
    return row_has_current_return_observation(row)


def _summarize_numeric_population(rows: Sequence[Mapping[str, Any]]) -> Dict[str, Any]:
    count = len(rows)
    denominator = max(1, count)
    f30_values = [_f(row.get("f30m", 0.0)) for row in rows]
    f1h_values = [_f(row.get("f1h", 0.0)) for row in rows]

    pos_30m = sum(1 for value in f30_values if value > 0)
    pos_1h = sum(1 for value in f1h_values if value > 0)
    negative_30m = sum(1 for value in f30_values if value < -0.001)
    negative_1h = sum(1 for value in f1h_values if value < -0.001)
    strong_30m = sum(1 for value in f30_values if value >= 0.012)
    strong_1h = sum(1 for value in f1h_values if value >= 0.020)
    weak_30m = sum(1 for value in f30_values if value <= -0.012)
    weak_1h = sum(1 for value in f1h_values if value <= -0.010)

    return {
        "observation_count": count,
        "positive_30m_count": pos_30m,
        "positive_30m_ratio": pos_30m / denominator,
        "positive_1h_count": pos_1h,
        "positive_1h_ratio": pos_1h / denominator,
        "negative_30m_count": negative_30m,
        "negative_30m_ratio": negative_30m / denominator,
        "negative_1h_count": negative_1h,
        "negative_1h_ratio": negative_1h / denominator,
        "strong_30m_count": strong_30m,
        "strong_30m_ratio": strong_30m / denominator,
        "strong_1h_count": strong_1h,
        "strong_1h_ratio": strong_1h / denominator,
        "weak_30m_count": weak_30m,
        "weak_30m_ratio": weak_30m / denominator,
        "weak_1h_count": weak_1h,
        "weak_1h_ratio": weak_1h / denominator,
        "dispersion_30m_pct": _population_dispersion(f30_values),
        "dispersion_1h_pct": _population_dispersion(f1h_values),
    }


def summarize_market_context_rows(scan_rows: Iterable[Mapping[str, Any]]) -> Dict[str, Any]:
    """Return legacy and qualified market-context populations.

    ``legacy`` intentionally reproduces the former behavior: every scan row is
    placed in the breadth denominator, including deferred rows whose return
    placeholders are 0.0.

    ``qualified`` uses only rows that explicitly contain a current deep-scan
    return observation. It remains a current-cycle diagnostic; V8.23.41 live
    market-regime authority comes from the rolling observed-only population.
    """
    rows: List[Mapping[str, Any]] = [row for row in scan_rows if isinstance(row, Mapping)]
    legacy = _summarize_numeric_population(rows)

    qualified_rows = [row for row in rows if row_has_current_return_observation(row)]
    qualified = _summarize_numeric_population(qualified_rows)

    movement_rows = [row for row in rows if row_has_current_movement_observation(row)]
    legacy_actionable = sum(
        1 for row in rows
        if str(row.get("movement_type", "")) not in UNKNOWN_MOVEMENTS
    )
    qualified_actionable = sum(
        1 for row in movement_rows
        if str(row.get("movement_type", "")) not in UNKNOWN_MOVEMENTS
    )

    legacy_movement_counts: Dict[str, int] = {}
    legacy_focus_counts: Dict[str, int] = {}
    qualified_movement_counts: Dict[str, int] = {}
    qualified_focus_counts: Dict[str, int] = {}

    for row in rows:
        movement = str(row.get("movement_type", "unknown"))
        focus = str(row.get("movement_next_focus", "none"))
        legacy_movement_counts[movement] = legacy_movement_counts.get(movement, 0) + 1
        legacy_focus_counts[focus] = legacy_focus_counts.get(focus, 0) + 1

    for row in movement_rows:
        movement = str(row.get("movement_type", "unknown"))
        focus = str(row.get("movement_next_focus", "none"))
        qualified_movement_counts[movement] = qualified_movement_counts.get(movement, 0) + 1
        qualified_focus_counts[focus] = qualified_focus_counts.get(focus, 0) + 1

    legacy_denominator = max(1, len(rows))
    movement_denominator = max(1, len(movement_rows))
    total = len(rows)
    observed = len(qualified_rows)
    movement_observed = len(movement_rows)

    return {
        "pairs_seen": total,
        "legacy": {
            **legacy,
            "actionable_movement_count": legacy_actionable,
            "actionable_movement_ratio": legacy_actionable / legacy_denominator,
            "movement_type_counts": legacy_movement_counts,
            "focus_counts": legacy_focus_counts,
        },
        "qualified": {
            **qualified,
            "actionable_movement_count": qualified_actionable,
            "actionable_movement_ratio": qualified_actionable / movement_denominator,
            "movement_type_counts": qualified_movement_counts,
            "focus_counts": qualified_focus_counts,
        },
        "coverage": {
            "return_observation_count": observed,
            "return_unknown_count": max(0, total - observed),
            "return_coverage_ratio": (observed / total) if total else 0.0,
            "movement_observation_count": movement_observed,
            "movement_unknown_count": max(0, total - movement_observed),
            "movement_coverage_ratio": (movement_observed / total) if total else 0.0,
            "deferred_count": sum(1 for row in rows if str(row.get("scan_status", "")) == "deferred"),
            "error_count": sum(1 for row in rows if str(row.get("scan_status", "")) == "error"),
            "filtered_without_deep_features_count": sum(
                1 for row in rows
                if str(row.get("scan_status", "")) == "filtered" and not row_has_current_return_observation(row)
            ),
        },
        "qualified_rows": qualified_rows,
        "movement_rows": movement_rows,
    }



class RollingMarketContextWindow:
    """Accumulate the latest *observed* market row per symbol across scan cycles.

    The REST deep-scan scheduler only refreshes a subset of the universe in any
    one cycle. Treating the other symbols as 0-return observations biases market
    breadth. This cache keeps only rows that actually carried current return
    evidence and expires them aggressively, so a rolling multi-cycle view can
    represent most of the universe without extra Binance requests.

    The class owns measurement only. The caller decides whether coverage is
    sufficient to grant live market-regime authority.
    """

    def __init__(self, *, max_age_sec: float = 180.0) -> None:
        self.max_age_sec = max(30.0, float(max_age_sec))
        self._lock = threading.RLock()
        self._rows: Dict[str, tuple[float, Dict[str, Any]]] = {}

    @staticmethod
    def _key(row: Mapping[str, Any]) -> str:
        return str(row.get("symbol") or row.get("trade_symbol") or row.get("scan_symbol") or "").upper().strip()

    def reset(self) -> None:
        with self._lock:
            self._rows.clear()

    def update(
        self,
        rows: Iterable[Mapping[str, Any]],
        *,
        now_ts: float,
        expected_universe_count: int = 0,
        expected_symbols: Optional[Iterable[str]] = None,
    ) -> Dict[str, Any]:
        now = float(now_ts)
        with self._lock:
            for row in rows:
                if not isinstance(row, Mapping) or not row_has_current_return_observation(row):
                    continue
                key = self._key(row)
                if not key:
                    continue
                stored = dict(row)
                stored["market_returns_known"] = True
                stored["market_context_observed_ts"] = now
                self._rows[key] = (now, stored)

            cutoff = now - self.max_age_sec
            stale = [key for key, (ts, _row) in self._rows.items() if ts < cutoff]
            for key in stale:
                self._rows.pop(key, None)

            fresh_rows = [dict(row) for _ts, row in self._rows.values()]

        expected_symbol_set = {str(symbol or "").upper().strip() for symbol in (expected_symbols or []) if str(symbol or "").strip()}
        if expected_symbol_set:
            fresh_rows = [row for row in fresh_rows if self._key(row) in expected_symbol_set]
            expected = len(expected_symbol_set)
            coverage_basis = "explicit_observable_symbol_universe"
        else:
            expected = max(0, int(expected_universe_count or 0))
            coverage_basis = "expected_universe_count"
        observed = len(fresh_rows)
        coverage = (observed / expected) if expected > 0 else (1.0 if observed else 0.0)
        oldest_age = 0.0
        newest_age = 0.0
        if fresh_rows:
            ages = [max(0.0, now - float(row.get("market_context_observed_ts") or now)) for row in fresh_rows]
            oldest_age = max(ages)
            newest_age = min(ages)
        return {
            "rows": fresh_rows,
            "observed_count": observed,
            "expected_universe_count": expected,
            "coverage_ratio": min(1.0, coverage),
            "coverage_basis": coverage_basis,
            "max_age_sec": self.max_age_sec,
            "oldest_observation_age_sec": oldest_age,
            "newest_observation_age_sec": newest_age,
        }

def dominant_non_unknown(
    counts: Mapping[str, int],
    excluded: set[str],
    default: str = "unknown",
) -> str:
    """Return the most common non-placeholder label from a count map."""
    for key, _count in sorted(counts.items(), key=lambda item: item[1], reverse=True):
        if str(key) not in excluded:
            return str(key)
    return default
