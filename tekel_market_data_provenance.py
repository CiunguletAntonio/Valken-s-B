"""Time provenance for provisional exchange candles; no trading authority.

The existing strategy consumes provisional bars. Describe their phase explicitly
without replacing those features with completed future candles or silently
changing volume thresholds.
"""
from __future__ import annotations

import math
from typing import Any, Sequence


def kline_temporal_snapshot(
    rows: Sequence[Sequence[Any]], *, observed_at_ts: float,
) -> dict[str, Any]:
    """Describe raw exchange open/close times at the caller's observation time."""
    result: dict[str, Any] = {
        "schema_version": 1,
        "decision_effect": "observation_only_no_buy_authority",
        "observed_at_ts": observed_at_ts if math.isfinite(observed_at_ts) else None,
        "receipt_time_proven": False,
        "rows": len(rows),
        "state": "UNKNOWN",
    }
    if not rows or not math.isfinite(observed_at_ts) or observed_at_ts <= 0:
        result["reason"] = "candle_times_unavailable"
        return result
    try:
        times = [(int(row[0]), int(row[6])) for row in rows]
    except (IndexError, TypeError, ValueError, OverflowError):
        result["reason"] = "candle_times_invalid"
        return result
    if any(opening < 0 or closing < opening for opening, closing in times) or any(
        left[0] >= right[0] for left, right in zip(times, times[1:])
    ):
        result["reason"] = "candle_times_not_strictly_ordered"
        return result
    now_ms = observed_at_ts * 1000
    opening, closing = times[-1]
    elapsed = min(1.0, max(0.0, (now_ms - opening) / (closing + 1 - opening)))
    closed = [start for start, end in times if end < now_ms]
    result.update(
        state="CLOSED" if closing < now_ms else "PROVISIONAL",
        reason="raw_exchange_bar_times_observed",
        last_open_time_ms=opening,
        last_close_time_ms=closing,
        last_bar_closed=closing < now_ms,
        last_bar_elapsed_fraction=elapsed,
        last_fully_closed_open_time_ms=closed[-1] if closed else None,
        recent_open_times_ms=[start for start, _ in times[-6:]],
        first_open_time_ms=times[0][0],
        known_bar_duration_ms=closing + 1 - opening,
    )
    return result


def compare_kline_snapshots(
    analysis: dict[str, Any], execution: dict[str, Any],
) -> dict[str, Any]:
    """Compare candle identities; matching bars do not imply atomic receipts."""
    analysis_open = analysis.get("last_open_time_ms")
    execution_open = execution.get("last_open_time_ms")
    known = analysis_open is not None and execution_open is not None
    aligned = known and analysis_open == execution_open
    return {
        "decision_effect": "observation_only_no_buy_authority",
        "state": "SAME_BAR" if aligned else "DIFFERENT_BAR" if known else "UNKNOWN",
        "analysis_open_time_ms": analysis_open,
        "execution_open_time_ms": execution_open,
        "both_last_bars_closed": bool(
            known and analysis.get("last_bar_closed") and execution.get("last_bar_closed")
        ),
        "atomic_receipt_proven": False,
    }
