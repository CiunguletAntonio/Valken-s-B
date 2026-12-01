"""TEKEL V8.23 unified decision intelligence.

Pure, deterministic decision helpers shared by lifecycle, selection, risk and
post-buy management.  The module never places orders and never bypasses an
existing guard.  Its purpose is to make the same trade thesis explainable from
first detection through exit/recovery.
"""
from __future__ import annotations

import hashlib
import time
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple


PATH_DIRECT = "DIRECT_CONTINUATION"
PATH_SHAKEOUT = "SHAKEOUT_FIRST"
PATH_RETEST = "CONTROLLED_RETEST"
PATH_DELAYED = "DELAYED_BREAKOUT"
# Persisted/research payloads from earlier consumers used this spelling.  The
# producer remains DELAYED_BREAKOUT; consumers normalize only this known alias.
PATH_DELAYED_LEGACY = "DELAYED_CONTINUATION"
PATH_DISTRIBUTION = "DISTRIBUTION_RISK"
PATH_INSUFFICIENT = "INSUFFICIENT_EVIDENCE"


def normalize_trade_path_classification(value: Any) -> str:
    """Use the producer's identity while accepting the historical delayed alias.

    This normalizes a label, not evidence: lifecycle readiness, live retest,
    expectancy, freshness and market-risk gates remain independent.
    """
    classification = str(value or "UNKNOWN").upper()
    return PATH_DELAYED if classification == PATH_DELAYED_LEGACY else classification

STATE_DETECTED = "DETECTED"
STATE_WATCHING = "WATCHING"
STATE_MATURING = "MATURING"
STATE_ENTRY_READY = "ENTRY_READY"
STATE_EXECUTION_HELD = "EXECUTION_HELD"
STATE_EXECUTABLE = "EXECUTABLE"
STATE_SELECTED = "SELECTED"

DATA_HEALTHY = "HEALTHY"
DATA_DEGRADED = "DEGRADED"
DATA_STALE = "STALE"
DATA_INSUFFICIENT = "INSUFFICIENT"
DATA_UNSAFE = "UNSAFE"

THESIS_PROGRESSING = "THESIS_HEALTHY_PROGRESSING"
THESIS_STALLED = "THESIS_VALID_BUT_STALLED"
THESIS_DEGRADING = "THESIS_DEGRADING"
THESIS_FAILED = "THESIS_FAILED"
THESIS_NEW_CYCLE = "NEW_CYCLE_REQUIRED"

TRANSIENT_FINALIST_HOLDS = {
    "instant_execution_watch",
    "entry_drawdown_risk_watch",
    "volume_intelligence_watch",
    "advanced_detection_watch",
    "capital_slot_dominance_watch",
    "single_candidate_live_edge_watch",
    "path_wait_shakeout_retest",
    "path_wait_delayed_breakout",
    "data_quality_watch",
    "net_expectancy_watch",
    "tradeability_regime_watch",
}


def _f(value: Any, default: float = 0.0) -> float:
    try:
        if value is None:
            return default
        return float(value)
    except Exception:
        return default


def _i(value: Any, default: int = 0) -> int:
    try:
        if value is None:
            return default
        return int(value)
    except Exception:
        return default


def _b(value: Any) -> bool:
    return bool(value)


def _s(value: Any, default: str = "") -> str:
    if value is None:
        return default
    return str(value)


def _nested(mapping: Mapping[str, Any], key: str) -> Dict[str, Any]:
    value = mapping.get(key)
    return value if isinstance(value, dict) else {}


def _clamp(value: float, low: float, high: float) -> float:
    return max(low, min(high, value))


def _unique(values: Iterable[str]) -> List[str]:
    out: List[str] = []
    for value in values:
        value = str(value or "").strip()
        if value and value not in out:
            out.append(value)
    return out


def decision_trace_id(symbol: str, first_detection_ts: Any, movement_type: str = "", cycle: Any = 0) -> str:
    """Stable, non-secret trace id for one opportunity lifecycle."""
    raw = f"{str(symbol).upper()}|{_f(first_detection_ts):.3f}|{movement_type}|{_i(cycle)}"
    digest = hashlib.sha1(raw.encode("utf-8", errors="replace"), usedforsecurity=False).hexdigest()[:14]
    return f"td_{digest}"


def build_data_quality_profile(
    market_status: Mapping[str, Any],
    user_status: Mapping[str, Any],
    perf: Mapping[str, Any],
    config: Mapping[str, Any],
) -> Dict[str, Any]:
    """Aggregate live-data integrity into explicit fail-closed states.

    INSUFFICIENT means a required feed never initialized; STALE means a previously
    initialized feed is too old; UNSAFE means a required current feed is unhealthy;
    DEGRADED remains usable only when config explicitly permits it.
    """
    enabled = bool(config.get("enabled", True))
    if not enabled:
        return {"enabled": False, "state": DATA_HEALTHY, "action": "allow", "reasons": ["data_quality_guard_disabled"]}

    tape = _nested(market_status, "live_tape")
    depth = _nested(market_status, "live_depth")
    insufficient: List[str] = []
    stale: List[str] = []
    unsafe: List[str] = []
    degraded: List[str] = []

    require_market = bool(config.get("require_market", True))
    require_tape = bool(config.get("require_tape", True))
    require_depth = bool(config.get("require_depth", True))
    require_user = bool(config.get("require_user_data", False))
    max_age = _f(config.get("max_age_sec"), 5.0)

    def inspect_feed(name: str, status: Mapping[str, Any], required: bool, *, healthy_key: str = "healthy") -> None:
        if not required:
            return
        connect_count = _i(status.get("connect_count"), 0)
        raw_age = status.get("last_message_age_sec")
        age = _f(raw_age, 999999.0)
        if connect_count <= 0 and raw_age is None:
            insufficient.append(f"required_{name}_never_initialized")
        elif not _b(status.get(healthy_key)):
            unsafe.append(f"required_{name}_unhealthy")
        elif age > max_age:
            stale.append(f"required_{name}_stale")

    inspect_feed("market_stream", market_status, require_market)
    inspect_feed("live_tape", tape, require_tape)
    inspect_feed("live_depth", depth, require_depth)

    user_age_raw = user_status.get("last_message_age_sec")
    user_age = _f(user_age_raw, 999999.0)
    if require_user:
        if _i(user_status.get("connect_count"), 0) <= 0 and user_age_raw is None:
            insufficient.append("required_user_data_stream_never_initialized")
        elif not (_b(user_status.get("connected")) and _b(user_status.get("subscribed"))):
            unsafe.append("required_user_data_stream_unavailable")
        elif user_age_raw is not None and user_age > max_age:
            stale.append("required_user_data_stream_stale")

    if market_status.get("last_error"):
        degraded.append("market_stream_recent_error")
    if tape.get("last_error"):
        degraded.append("live_tape_recent_error")
    if depth.get("last_error"):
        degraded.append("live_depth_recent_error")
    if user_status.get("last_error"):
        degraded.append("user_data_stream_recent_error")

    http = _nested(perf, "binance_http_request")
    signed = _nested(perf, "binance_signed_endpoint")
    http_count = max(1, _i(http.get("count"), 0))
    signed_count = max(1, _i(signed.get("count"), 0))
    http_error_rate = _i(http.get("errors"), 0) / http_count
    signed_error_rate = _i(signed.get("errors"), 0) / signed_count
    if http_error_rate >= _f(config.get("degraded_http_error_rate"), 0.08):
        degraded.append("public_rest_error_rate_degraded")
    if signed_error_rate >= _f(config.get("degraded_signed_error_rate"), 0.05):
        degraded.append("signed_rest_error_rate_degraded")
    if _f(http.get("last_sec"), 0.0) >= _f(config.get("degraded_rest_latency_sec"), 2.0):
        degraded.append("recent_rest_latency_degraded")

    if insufficient:
        state, action, reasons = DATA_INSUFFICIENT, "watch", insufficient
    elif stale:
        state, action, reasons = DATA_STALE, "watch", stale
    elif unsafe:
        state, action, reasons = DATA_UNSAFE, "watch", unsafe
    elif degraded:
        state = DATA_DEGRADED
        action = "allow" if bool(config.get("allow_degraded", True)) else "watch"
        reasons = degraded
    else:
        state, action, reasons = DATA_HEALTHY, "allow", ["all_required_live_data_healthy"]

    return {
        "enabled": True,
        "state": state,
        "action": action,
        "reasons": _unique(reasons),
        "market_age_sec": _f(market_status.get("last_message_age_sec"), 999999.0),
        "tape_age_sec": _f(tape.get("last_message_age_sec"), 999999.0),
        "depth_age_sec": _f(depth.get("last_message_age_sec"), 999999.0),
        "user_age_sec": user_age,
        "market_healthy": _b(market_status.get("healthy")),
        "tape_healthy": _b(tape.get("healthy")),
        "depth_healthy": _b(depth.get("healthy")),
        "user_connected": _b(user_status.get("connected")),
        "user_subscribed": _b(user_status.get("subscribed")),
        "market_connect_count": _i(market_status.get("connect_count"), 0),
        "tape_connect_count": _i(tape.get("connect_count"), 0),
        "depth_connect_count": _i(depth.get("connect_count"), 0),
        "user_connect_count": _i(user_status.get("connect_count"), 0),
        "http_error_rate": round(http_error_rate, 6),
        "signed_error_rate": round(signed_error_rate, 6),
    }


def assess_trade_path(candidate: Mapping[str, Any], instant: Mapping[str, Any], config: Mapping[str, Any]) -> Dict[str, Any]:
    """Classify the most likely path after entry, not merely current direction.

    This is a structural heuristic, not a trained probability model.  Returned
    probabilities are explicitly labelled heuristic and must be calibrated by
    replay/calibration ledgers before being treated as statistical estimates.
    """
    if not bool(config.get("enabled", True)):
        return {
            "enabled": False,
            "classification": PATH_DIRECT,
            "action": "allow",
            "confidence": "disabled",
            "directness_score": 50.0,
            "shakeout_risk_score": 0.0,
            "distribution_risk_score": 0.0,
            "expected_mfe_p50_pct": 0.005,
            "expected_mfe_p75_pct": 0.010,
            "expected_mae_p50_pct": 0.007,
            "expected_time_to_mfe_sec": 1800,
            "heuristic_probability_tp_before_invalidation": 0.50,
            "reasons": ["trade_path_engine_disabled"],
            "reject_reasons": [],
        }

    movement = _s(candidate.get("movement_type"), "unknown").lower()
    status = _s(candidate.get("status"), "").lower()
    volume_state = _s(candidate.get("volume_state"), _s(candidate.get("volume_quality"), "unknown")).lower()
    progress = _nested(candidate, "signal_progress_profile")
    progress_state = _s(progress.get("state"), "unknown").lower()

    drift = _f(candidate.get("drift_from_first"), 0.0)
    max_drift = _f(candidate.get("max_drift_from_first"), 0.0)
    alert_pullback = max(0.0, max_drift - drift)
    upper_wick = _f(candidate.get("upper_wick"), 0.0)
    age_sec = max(_f(candidate.get("age_sec"), 0.0), _f(instant.get("slow_signal_age_sec"), 0.0))
    # Both producers may carry the age.  A missing/zero candidate field must not
    # mask the live instant value, so use the most current non-negative age.
    buy_ready_age_sec = max(_f(candidate.get("buy_ready_age_sec"), 0.0), _f(instant.get("buy_ready_age_sec"), 0.0))

    ret_3 = _f(instant.get("ret_3s"), 0.0)
    ret_10 = _f(instant.get("ret_10s"), 0.0)
    ret_30 = _f(instant.get("ret_30s"), 0.0)
    ret_60 = _f(instant.get("ret_60s"), 0.0)
    price_position = _f(instant.get("price_position_0_1"), 0.5)
    # Instant-engine contract stores pullback from stream peak as a signed delta
    # (negative when price is below the local peak).  V8.23.42 clipped negatives
    # to zero, erasing genuine live retests.  Normalize to positive pullback
    # magnitude while retaining the raw value for audit/backward compatibility.
    raw_stream_pullback = _f(instant.get("pullback_from_peak_pct"), 0.0)
    stream_pullback = abs(raw_stream_pullback) if raw_stream_pullback < 0.0 else max(0.0, raw_stream_pullback)
    spread = max(0.0, _f(instant.get("spread_pct"), 0.0))

    tape = _nested(instant, "tape_profile")
    tape_available = _b(instant.get("tape_available")) or _b(tape.get("available"))
    tape_ratio_10 = _f(instant.get("tape_buy_ratio_10s"), _f(tape.get("taker_buy_ratio_10s"), 0.5))
    tape_ratio_30 = _f(instant.get("tape_buy_ratio_30s"), _f(tape.get("taker_buy_ratio_30s"), 0.5))
    tape_ratio_60 = _f(instant.get("tape_buy_ratio_60s"), _f(tape.get("taker_buy_ratio_60s"), 0.5))
    quote_accel = _f(instant.get("tape_quote_acceleration"), _f(tape.get("quote_acceleration_10v60"), 1.0))
    tape_quote_30 = _f(instant.get("tape_quote_30s"), _f(tape.get("tape_quote_30s"), 0.0))
    tape_quote_60 = _f(instant.get("tape_quote_60s"), _f(tape.get("tape_quote_60s"), 0.0))

    depth_available = _b(instant.get("depth_available"))
    depth_imbalance = _f(instant.get("depth_imbalance"), 0.0)
    bid_change = _f(instant.get("bid_notional_change_10s"), 0.0)
    ask_change = _f(instant.get("ask_notional_change_10s"), 0.0)
    top_ask_ratio = _f(instant.get("top_ask_ratio"), 0.0)

    reawakening = _b(instant.get("reawakening_now"))
    expansion = _b(instant.get("current_price_expansion_now"))
    micro_retest = _b(instant.get("micro_retest_confirmed"))
    slow_retest = _b(instant.get("controlled_retest_from_slow_engine"))
    historical_only = _b(instant.get("historical_drift_only"))
    peak_chase = _b(instant.get("peak_chase_now"))
    tape_sell_pressure = _b(instant.get("tape_sell_pressure"))
    depth_sell_pressure = _b(instant.get("depth_sell_pressure"))
    depth_fading = _b(instant.get("depth_fading_now"))
    microbook_support = _b(instant.get("microbook_support"))
    bid_refill = _b(instant.get("bid_refill_now"))

    controlled_pullback_pre = max(alert_pullback, stream_pullback)
    retest_reset_candidate = bool(
        micro_retest
        and controlled_pullback_pre >= _f(config.get("controlled_retest_min_pullback_pct"), 0.0012)
        and controlled_pullback_pre <= _f(config.get("controlled_retest_max_pullback_pct"), 0.018)
    )
    # APT-class failure: a reclaim already >~1% extended accelerated another
    # ~0.7% in 30-60s, with almost no structural alert-level reset.  The micro
    # book looked excellent because we were buying the vertical burst itself.
    # Microstructure may time a structurally valid setup; it cannot create one.
    late_vertical_extension_without_structural_reset = bool(
        bool(config.get("vertical_extension_guard_enabled", True))
        and movement == "reclaim_continuation"
        and max_drift >= _f(config.get("vertical_min_max_drift_pct"), 0.0100)
        and drift >= _f(config.get("vertical_min_current_drift_pct"), 0.0080)
        and alert_pullback < _f(config.get("minimum_reset_pullback_pct"), 0.0015)
        and ret_30 >= _f(config.get("vertical_min_ret_30s_pct"), 0.0050)
        and ret_60 >= _f(config.get("vertical_min_ret_60s_pct"), 0.0050)
    )
    flat_ready_reclaim_without_reset = bool(
        bool(config.get("flat_ready_guard_enabled", True))
        and movement == "reclaim_continuation"
        and buy_ready_age_sec >= _f(config.get("flat_ready_min_age_sec"), 420.0)
        and max_drift <= _f(config.get("flat_ready_max_drift_pct"), 0.0020)
        and abs(drift) <= _f(config.get("flat_ready_max_drift_pct"), 0.0020)
        and not retest_reset_candidate
    )

    direct = 0.0
    shakeout = 0.0
    distribution = 0.0
    reasons: List[str] = []

    if reawakening:
        direct += 17.0; reasons.append("fresh_reawakening")
    if expansion:
        direct += 15.0; reasons.append("current_price_expansion")
    if micro_retest:
        if retest_reset_candidate and not late_vertical_extension_without_structural_reset:
            direct += 19.0; reasons.append("qualified_live_retest_confirmed")
        else:
            # A local dip/rebound is useful execution evidence, but it is not
            # allowed to earn full retest privilege when structural reset is absent.
            direct += 3.0; reasons.append("micro_retest_without_structural_reset_privilege")
    if tape_available:
        if tape_ratio_10 >= _f(config.get("direct_min_buy_ratio_10s"), 0.60):
            direct += 8.0; reasons.append("strong_10s_buyer_participation")
        if tape_ratio_30 >= _f(config.get("direct_min_buy_ratio_30s"), 0.55):
            direct += 7.0; reasons.append("durable_30s_buyer_participation")
        if tape_ratio_60 >= _f(config.get("direct_min_buy_ratio_60s"), 0.52):
            direct += 5.0
        if quote_accel >= _f(config.get("direct_min_quote_accel"), 1.05):
            direct += 7.0; reasons.append("quote_flow_accelerating")
        if tape_quote_30 <= 0 or tape_quote_60 <= 0:
            shakeout += 5.0
    else:
        shakeout += 12.0; reasons.append("tape_unavailable_for_path")

    if depth_available:
        if depth_imbalance >= _f(config.get("direct_min_depth_imbalance"), 0.08):
            direct += 7.0; reasons.append("constructive_depth_imbalance")
        if bid_refill:
            direct += 7.0; reasons.append("bid_refill_persistent")
        if microbook_support:
            direct += 5.0; reasons.append("microbook_support")
        if ask_change > bid_change + _f(config.get("max_ask_build_over_bid"), 0.08):
            distribution += 10.0; reasons.append("ask_build_exceeds_bid_refill")
        if top_ask_ratio >= _f(config.get("distribution_top_ask_ratio"), 0.70):
            distribution += 12.0; reasons.append("top_ask_wall_concentrated")
    else:
        shakeout += 10.0; reasons.append("depth_unavailable_for_path")

    if ret_30 >= 0:
        direct += 5.0
    else:
        shakeout += min(12.0, abs(ret_30) * 6000.0)
    if ret_60 >= -0.0003:
        direct += 4.0
    else:
        distribution += min(15.0, abs(ret_60) * 5000.0)
    if ret_3 < -0.0010 and ret_10 < 0:
        distribution += 8.0; reasons.append("micro_price_reversal")

    at_peak = price_position >= _f(config.get("peak_position_min"), 0.88)
    extended = max_drift >= _f(config.get("extended_drift_pct"), 0.0100)
    if at_peak and not micro_retest:
        shakeout += 15.0; reasons.append("entry_near_local_peak_without_retest")
    if extended and not micro_retest:
        shakeout += 13.0; reasons.append("extended_from_alert_without_reset")
    if alert_pullback < _f(config.get("minimum_reset_pullback_pct"), 0.0015) and extended and not micro_retest:
        shakeout += 8.0; reasons.append("insufficient_reset_after_alert_peak")
    if stream_pullback >= _f(config.get("controlled_retest_min_pullback_pct"), 0.0012) and stream_pullback <= _f(config.get("controlled_retest_max_pullback_pct"), 0.018):
        if ret_10 >= -0.0005 and not late_vertical_extension_without_structural_reset:
            direct += 5.0
    if late_vertical_extension_without_structural_reset:
        # Non-compensatory structural authority: the strongest tape/book burst
        # cannot rescue a reclaim that is already vertically extended without a
        # meaningful reset.  Keep it in watch until a new/retest geometry exists.
        shakeout += 60.0
        reasons.append("late_vertical_extension_without_structural_reset")
    if flat_ready_reclaim_without_reset:
        # BNB-class capital-occupancy failure: BUY_READY has been flat for long
        # enough that a short live burst is not a new cycle.  Require an actual
        # reset/retest before direct continuation may regain authority.
        shakeout += 52.0
        reasons.append("flat_buy_ready_reclaim_requires_reset")
    if historical_only:
        shakeout += 18.0; reasons.append("historical_move_without_current_edge")
    if peak_chase:
        shakeout += 24.0; reasons.append("peak_chase_geometry")
    if progress_state in {"tired", "stale"}:
        shakeout += 15.0 if progress_state == "tired" else 24.0
        reasons.append(f"signal_progress_{progress_state}")
    if volume_state in {"dead_recent_volume", "execution_volume_watch", "volume_on_rejection"}:
        shakeout += 12.0
        if volume_state == "volume_on_rejection":
            distribution += 14.0
        reasons.append(volume_state)
    if upper_wick >= _f(config.get("distribution_upper_wick_pct"), 0.010):
        distribution += 14.0; reasons.append("upper_wick_rejection_risk")
    if tape_sell_pressure:
        distribution += 25.0; reasons.append("tape_sell_pressure")
    if depth_sell_pressure:
        distribution += 22.0; reasons.append("depth_sell_pressure")
    if depth_fading:
        distribution += 12.0; reasons.append("bid_depth_fading")
    if spread >= _f(config.get("spread_uncertainty_pct"), 0.0030):
        shakeout += 6.0; reasons.append("execution_uncertainty_from_spread")

    direct = _clamp(direct, 0.0, 100.0)
    shakeout = _clamp(shakeout, 0.0, 100.0)
    distribution = _clamp(distribution, 0.0, 100.0)

    controlled_pullback = controlled_pullback_pre
    # A slow/historical pullback is useful context, but it is not executable
    # evidence that the *current* entry retested and recovered.  Only a live
    # micro-retest may earn CONTROLLED_RETEST privileges.  This keeps path
    # semantics aligned with the market-regime and tradeability gates.
    historical_retest_context = bool(slow_retest)
    live_controlled_retest = bool(
        retest_reset_candidate
        and not late_vertical_extension_without_structural_reset
        and distribution < _f(config.get("distribution_reject_score"), 50.0)
        and (ret_10 >= -0.0007 or reawakening)
    )
    controlled_retest = live_controlled_retest
    if historical_retest_context and not live_controlled_retest:
        reasons.append("historical_retest_context_without_live_confirmation")

    required_live = bool(config.get("require_live_evidence", True))
    live_missing = required_live and not tape_available and not depth_available
    if live_missing:
        classification = PATH_INSUFFICIENT
        action = "watch"
        reject_reasons = ["live_evidence_insufficient_for_path"]
    elif distribution >= _f(config.get("distribution_reject_score"), 50.0):
        classification = PATH_DISTRIBUTION
        action = "watch"
        reject_reasons = ["distribution_risk_dominates_continuation"]
    elif controlled_retest:
        classification = PATH_RETEST
        action = "allow"
        reject_reasons = []
    elif direct >= _f(config.get("direct_allow_score"), 58.0) and shakeout < _f(config.get("shakeout_watch_score"), 48.0):
        classification = PATH_DIRECT
        action = "allow"
        reject_reasons = []
    elif shakeout >= _f(config.get("shakeout_watch_score"), 48.0):
        classification = PATH_SHAKEOUT
        action = "watch"
        reject_reasons = ["shakeout_or_retest_likely_before_continuation"]
    elif direct >= _f(config.get("delayed_breakout_min_score"), 34.0):
        classification = PATH_DELAYED
        action = "watch"
        reject_reasons = ["direction_constructive_but_direct_path_unconfirmed"]
    else:
        classification = PATH_INSUFFICIENT
        action = "watch"
        reject_reasons = ["path_evidence_not_strong_enough"]

    base = {
        PATH_DIRECT: (0.0068, 0.0135, 0.0055, 600.0, 0.67),
        PATH_RETEST: (0.0062, 0.0125, 0.0065, 1200.0, 0.63),
        PATH_SHAKEOUT: (0.0042, 0.0090, 0.0120, 3600.0, 0.43),
        PATH_DELAYED: (0.0040, 0.0085, 0.0085, 2400.0, 0.48),
        PATH_DISTRIBUTION: (0.0015, 0.0040, 0.0160, 5400.0, 0.25),
        PATH_INSUFFICIENT: (0.0025, 0.0060, 0.0100, 3000.0, 0.38),
    }[classification]
    p50, p75, mae, time_to_mfe, probability = base
    quality_adj = (direct - 50.0) / 10000.0
    risk_adj = (shakeout + distribution) / 20000.0
    p50 = _clamp(p50 + quality_adj - risk_adj, 0.0005, 0.030)
    p75 = _clamp(p75 + quality_adj * 1.5 - risk_adj * 0.5, p50, 0.050)
    mae = _clamp(mae + (shakeout + distribution - direct) / 10000.0, 0.0025, 0.050)
    probability = _clamp(probability + (direct - shakeout - distribution) / 500.0, 0.10, 0.85)
    if age_sec > _f(config.get("aged_signal_sec"), 900.0) and classification == PATH_DIRECT:
        probability = max(0.10, probability - 0.04)
        time_to_mfe *= 1.20
        reasons.append("aged_signal_reduces_directness_confidence")

    confidence_gap = abs(direct - max(shakeout, distribution))
    confidence = "high" if confidence_gap >= 25 else ("moderate" if confidence_gap >= 10 else "low")
    recommended_state = {
        PATH_DIRECT: "DIRECT_CONTINUATION_READY",
        PATH_RETEST: "CONTROLLED_RETEST_READY",
        PATH_SHAKEOUT: "WAIT_SHAKEOUT_RETEST",
        PATH_DELAYED: "DELAYED_BREAKOUT_WATCH",
        PATH_DISTRIBUTION: "DISTRIBUTION_RISK",
        PATH_INSUFFICIENT: "INSUFFICIENT_EVIDENCE",
    }[classification]

    return {
        "enabled": True,
        "classification": classification,
        "recommended_state": recommended_state,
        "action": action,
        "confidence": confidence,
        "directness_score": round(direct, 4),
        "shakeout_risk_score": round(shakeout, 4),
        "distribution_risk_score": round(distribution, 4),
        "expected_mfe_p50_pct": round(p50, 6),
        "expected_mfe_p75_pct": round(p75, 6),
        "expected_mae_p50_pct": round(mae, 6),
        "expected_time_to_mfe_sec": round(time_to_mfe, 3),
        "heuristic_probability_tp_before_invalidation": round(probability, 6),
        "heuristic_not_calibrated_probability": True,
        "reasons": _unique(reasons),
        "reject_reasons": reject_reasons,
        "movement_type": movement,
        "status": status,
        "at_local_peak": at_peak,
        "extended_from_alert": extended,
        "alert_pullback_pct": round(alert_pullback, 6),
        "stream_pullback_pct": round(stream_pullback, 6),
        "stream_pullback_raw_pct": round(raw_stream_pullback, 6),
        "late_vertical_extension_without_structural_reset": late_vertical_extension_without_structural_reset,
        "flat_ready_reclaim_without_reset": flat_ready_reclaim_without_reset,
        "retest_reset_candidate": retest_reset_candidate,
        "buy_ready_age_sec": round(buy_ready_age_sec, 3),
        "ret_3s": ret_3,
        "ret_10s": ret_10,
        "ret_30s": ret_30,
        "ret_60s": ret_60,
        "tape_available": tape_available,
        "depth_available": depth_available,
        "tape_buy_ratio_10s": tape_ratio_10,
        "tape_buy_ratio_30s": tape_ratio_30,
        "tape_buy_ratio_60s": tape_ratio_60,
        "quote_acceleration": quote_accel,
        "depth_imbalance": depth_imbalance,
        "bid_notional_change_10s": bid_change,
        "ask_notional_change_10s": ask_change,
        "spread_pct": spread,
        "live_controlled_retest": live_controlled_retest,
        "historical_retest_context": historical_retest_context,
        "retest_evidence_source": "live_microstructure" if live_controlled_retest else ("historical_context_only" if historical_retest_context else "none"),
    }


def build_net_executable_expectancy(
    path_profile: Mapping[str, Any],
    instant: Mapping[str, Any],
    config: Mapping[str, Any],
) -> Dict[str, Any]:
    """Conservative fee/slippage-aware expectancy for admission.

    Heuristic path probabilities are not treated as calibrated forecasts.  They
    are explicitly shrunk toward a conservative prior and capped until an
    independently validated chronological calibration artifact is available.
    Upside is capped at the actual target and downside is never allowed to be a
    token floor that is materially smaller than the trade objective.
    """
    if not bool(config.get("enabled", True)):
        return {"enabled": False, "action": "allow", "net_expectancy_pct": 0.0, "reasons": ["net_expectancy_disabled"]}

    p50 = max(0.0, _f(path_profile.get("expected_mfe_p50_pct"), 0.0))
    p75 = max(p50, _f(path_profile.get("expected_mfe_p75_pct"), p50))
    mae = abs(_f(path_profile.get("expected_mae_p50_pct"), 0.01))
    raw_probability = _clamp(_f(path_profile.get("heuristic_probability_tp_before_invalidation"), 0.5), 0.0, 1.0)
    target = max(0.0001, _f(config.get("target_pct"), 0.012))
    fee_rate = max(0.0, _f(config.get("fee_rate"), 0.001))
    spread = max(0.0, _f(instant.get("spread_pct"), _f(path_profile.get("spread_pct"), 0.0)))
    slippage_buffer = max(0.0, _f(config.get("slippage_buffer_pct"), 0.00035))
    uncertainty_buffer = max(0.0, _f(config.get("uncertainty_buffer_pct"), 0.00040))

    calibration_applied = bool(path_profile.get("calibration_applied", False))
    calibration_sample_count = max(0, int(_f(path_profile.get("calibration_sample_count"), 0.0)))
    min_calibrated_samples = max(1, int(_f(config.get("minimum_calibrated_samples"), 20.0)))
    validated_probability = calibration_applied and calibration_sample_count >= min_calibrated_samples

    prior_probability = _clamp(_f(config.get("heuristic_prior_probability"), 0.55), 0.0, 1.0)
    heuristic_weight = _clamp(_f(config.get("heuristic_probability_weight"), 0.50), 0.0, 1.0)
    heuristic_cap = _clamp(_f(config.get("heuristic_probability_cap"), 0.68), 0.0, 1.0)
    if validated_probability:
        effective_probability = raw_probability
        probability_policy = "validated_calibration_probability"
    else:
        capped = min(raw_probability, heuristic_cap)
        effective_probability = prior_probability + heuristic_weight * (capped - prior_probability)
        effective_probability = _clamp(effective_probability, 0.0, heuristic_cap)
        probability_policy = "heuristic_probability_shrunk_and_capped"

    # No admission may book upside above the actual target.  The p50/p75 model
    # can still lower realizable upside when the path does not support the full
    # objective.
    realizable_upside = min(target, max(p50, p75))
    minimum_adverse = max(
        _f(config.get("minimum_adverse_pct"), 0.0040),
        target * _f(config.get("minimum_adverse_target_fraction"), 0.75),
    )
    adverse_cost = max(mae, minimum_adverse)
    gross_expectancy = effective_probability * realizable_upside - (1.0 - effective_probability) * adverse_cost
    execution_cost = fee_rate * 2.0 + spread * _f(config.get("spread_cost_fraction"), 0.50) + slippage_buffer + uncertainty_buffer
    net_expectancy = gross_expectancy - execution_cost
    minimum_net_edge = _f(config.get("minimum_net_edge_pct"), 0.0010)
    minimum_probability = _f(config.get("minimum_probability"), 0.48)
    # An optimistic bound assumes the full target, minimum downside and the
    # best probability this model can produce at the current execution cost.
    probability_ceiling = (
        1.0 if validated_probability
        else _clamp(prior_probability + heuristic_weight * (heuristic_cap - prior_probability), 0.0, heuristic_cap)
    )
    edge_ceiling = probability_ceiling * target - (1.0 - probability_ceiling) * minimum_adverse - execution_cost

    reasons: List[str] = [probability_policy, "realizable_upside_capped_at_trade_target", "adverse_cost_target_anchored"]
    if net_expectancy >= minimum_net_edge and effective_probability >= minimum_probability:
        action = "allow"
        reasons.append("net_executable_expectancy_above_required_margin")
    elif net_expectancy > 0:
        action = "watch"
        reasons.append("positive_but_insufficient_net_edge")
    else:
        action = "watch"
        reasons.append("expected_edge_does_not_cover_total_execution_cost")
    if action == "watch" and edge_ceiling < minimum_net_edge:
        reasons.append("configured_payoff_upper_bound_below_required_edge")

    return {
        "enabled": True,
        "action": action,
        "gross_expectancy_pct": round(gross_expectancy, 6),
        "net_expectancy_pct": round(net_expectancy, 6),
        "minimum_net_edge_pct": minimum_net_edge,
        "model_probability_ceiling": probability_ceiling,
        "net_edge_upper_bound_at_current_cost_pct": round(edge_ceiling, 8),
        "target_pct": target,
        "calibration_status": path_profile.get("calibration_status", "HEURISTIC_ONLY"),
        "calibration_applied": calibration_applied,
        "calibration_sample_count": calibration_sample_count,
        "minimum_calibrated_samples": min_calibrated_samples,
        "heuristic_not_calibrated_probability": not validated_probability,
        "probability_policy": probability_policy,
        "raw_probability_tp_before_invalidation": round(raw_probability, 6),
        "probability_tp_before_invalidation": round(effective_probability, 6),
        "heuristic_prior_probability": prior_probability,
        "heuristic_probability_weight": heuristic_weight,
        "heuristic_probability_cap": heuristic_cap,
        "realizable_upside_pct": round(realizable_upside, 6),
        "expected_adverse_pct": round(adverse_cost, 6),
        "minimum_adverse_pct": round(minimum_adverse, 6),
        "minimum_probability": minimum_probability,
        "estimated_round_trip_fee_pct": round(fee_rate * 2.0, 6),
        "estimated_spread_cost_pct": round(spread * _f(config.get("spread_cost_fraction"), 0.50), 6),
        "slippage_buffer_pct": slippage_buffer,
        "uncertainty_buffer_pct": uncertainty_buffer,
        "total_execution_cost_pct": round(execution_cost, 6),
        "reasons": reasons,
    }


def normalized_candidate_state(
    candidate: Mapping[str, Any],
    *,
    blocked_reason: str = "",
    lifecycle_action: str = "allow",
    path_action: str = "allow",
    expectancy_action: str = "allow",
    data_action: str = "allow",
    selected: bool = False,
) -> Dict[str, Any]:
    """Make ENTRY_READY vs EXECUTABLE semantics explicit."""
    readiness = _s(candidate.get("entry_readiness"), "not_ready").lower()
    alert_state = _s(candidate.get("alert_state"), "WATCHING").upper()
    strategic_ready = readiness in {"ready", "high_confidence_ready"} or alert_state == "BUY_READY"
    hold_reason = str(blocked_reason or "")

    if selected:
        state = STATE_SELECTED
    elif strategic_ready and all(action == "allow" for action in (lifecycle_action, path_action, expectancy_action, data_action)) and not hold_reason:
        state = STATE_EXECUTABLE
    elif strategic_ready:
        state = STATE_EXECUTION_HELD
    elif alert_state == "MATURING":
        state = STATE_MATURING
    elif alert_state in {"WATCHING", "DETERIORATED"}:
        state = STATE_WATCHING
    else:
        state = STATE_DETECTED

    return {
        "state": state,
        "strategic_entry_ready": strategic_ready,
        # Selection is an orthogonal lifecycle fact, not the negation of
        # execution eligibility.  A selected candidate must still expose the
        # exact permission that allowed it to reach order submission.
        "execution_eligible": bool(
            strategic_ready
            and all(action == "allow" for action in (lifecycle_action, path_action, expectancy_action, data_action))
            and not hold_reason
        ),
        "selected": state == STATE_SELECTED,
        "hold_reason": hold_reason,
        "legacy_entry_readiness": candidate.get("entry_readiness"),
        "legacy_alert_state": candidate.get("alert_state"),
        "lifecycle_action": lifecycle_action,
        "path_action": path_action,
        "expectancy_action": expectancy_action,
        "data_action": data_action,
    }


def _candidate_quality(candidate: Mapping[str, Any], config: Mapping[str, Any]) -> Tuple[float, Dict[str, Any]]:
    router = _f(candidate.get("selection_router_score"), 0.0)
    lifecycle = _nested(candidate, "lifecycle_gate_profile")
    path = _nested(candidate, "trade_path_profile") or _nested(lifecycle, "trade_path_profile")
    expectancy = _nested(candidate, "net_expectancy_profile") or _nested(lifecycle, "net_expectancy_profile")
    data_quality = _nested(candidate, "data_quality_profile")
    directness = _f(path.get("directness_score"), 0.0)
    shakeout = _f(path.get("shakeout_risk_score"), 0.0)
    distribution = _f(path.get("distribution_risk_score"), 0.0)
    net_edge = _f(expectancy.get("net_expectancy_pct"), 0.0)
    data_penalty = _f(config.get("degraded_data_penalty"), 8.0) if data_quality.get("state") == DATA_DEGRADED else 0.0
    quality = (
        router
        + directness * _f(config.get("directness_weight"), 0.35)
        + net_edge * _f(config.get("net_edge_points_per_pct"), 10000.0)
        - shakeout * _f(config.get("shakeout_weight"), 0.20)
        - distribution * _f(config.get("distribution_weight"), 0.30)
        - data_penalty
    )
    return quality, {
        "router_score": router,
        "directness_component": directness * _f(config.get("directness_weight"), 0.35),
        "net_edge_component": net_edge * _f(config.get("net_edge_points_per_pct"), 10000.0),
        "shakeout_penalty": shakeout * _f(config.get("shakeout_weight"), 0.20),
        "distribution_penalty": distribution * _f(config.get("distribution_weight"), 0.30),
        "data_penalty": data_penalty,
        "quality": round(quality, 6),
    }


def assess_finalist_competition(
    executable_candidates: Sequence[Mapping[str, Any]],
    blocked_candidates: Sequence[Mapping[str, Any]],
    config: Mapping[str, Any],
) -> Dict[str, Any]:
    """Compare executable finalists with near-ready held candidates.

    Blocked candidates are never selected here.  They may only justify a bounded
    hold so the single capital slot is not allocated to a materially inferior
    first survivor.
    """
    if not bool(config.get("enabled", True)):
        return {"contract_version": 1, "stage": "pre_buy", "enabled": False, "hold_recommended": False, "selected_index": 0, "reason": "finalist_competition_disabled"}
    if not executable_candidates:
        return {"contract_version": 1, "stage": "pre_buy", "enabled": True, "hold_recommended": False, "selected_index": None, "reason": "no_executable_candidates"}

    ranked_exec: List[Tuple[float, int, Dict[str, Any]]] = []
    for idx, candidate in enumerate(executable_candidates):
        quality, components = _candidate_quality(candidate, config)
        ranked_exec.append((quality, idx, components))
    ranked_exec.sort(key=lambda row: row[0], reverse=True)
    best_quality, best_idx, best_components = ranked_exec[0]
    best = executable_candidates[best_idx]

    near_ready: List[Dict[str, Any]] = []
    for candidate in blocked_candidates:
        blocked_reason = _s(candidate.get("blocked_reason"), "")
        readiness = _s(candidate.get("entry_readiness"), "").lower()
        alert_state = _s(candidate.get("alert_state"), "").upper()
        lifecycle = _nested(candidate, "lifecycle_gate_profile")
        path = _nested(candidate, "trade_path_profile") or _nested(lifecycle, "trade_path_profile")
        transient = blocked_reason in TRANSIENT_FINALIST_HOLDS
        strategically_ready = readiness in {"ready", "high_confidence_ready"} or alert_state == "BUY_READY"
        path_class = _s(path.get("classification"), "")
        still_relevant = path_class not in {PATH_DISTRIBUTION} and lifecycle.get("phase") not in {"FAILED_RECLAIM", "PEAK_CHASE"}
        if not (transient and strategically_ready and still_relevant):
            continue
        quality, components = _candidate_quality(candidate, config)
        near_ready.append({
            "symbol": candidate.get("symbol"),
            "trade_symbol": candidate.get("trade_symbol"),
            "blocked_reason": blocked_reason,
            "quality": round(quality, 6),
            "components": components,
            "path_classification": path_class,
            "lifecycle_phase": lifecycle.get("phase") or candidate.get("lifecycle_phase"),
            "buy_ready_age_sec": _f(candidate.get("buy_ready_age_sec"), 0.0),
        })
    near_ready.sort(key=lambda row: _f(row.get("quality"), -1e9), reverse=True)

    hold_recommended = False
    reason = "best_executable_candidate_wins_competition"
    superior = near_ready[0] if near_ready else None
    margin = _f(config.get("near_ready_superiority_margin"), 12.0)
    best_path = _nested(best, "trade_path_profile") or _nested(_nested(best, "lifecycle_gate_profile"), "trade_path_profile")
    best_is_direct = best_path.get("classification") in {PATH_DIRECT, PATH_RETEST} and _f(best_path.get("directness_score"), 0.0) >= _f(config.get("direct_immunity_score"), 72.0)
    if superior and _f(superior.get("quality"), -1e9) >= best_quality + margin and not best_is_direct:
        hold_recommended = True
        reason = "near_ready_finalist_materially_superior_reserve_slot_temporarily"

    return {
        "contract_version": 1,
        "stage": "pre_buy",
        "requirements": ["executable_candidate", "blocked_candidates_never_selected", "bounded_hold_only"],
        "enabled": True,
        "selected_index": best_idx,
        "selected_symbol": best.get("symbol"),
        "selected_trade_symbol": best.get("trade_symbol"),
        "selected_quality": round(best_quality, 6),
        "selected_components": best_components,
        "executable_count": len(executable_candidates),
        "near_ready_count": len(near_ready),
        "near_ready_finalists": near_ready[:10],
        "hold_recommended": hold_recommended,
        "hold_competitor": superior,
        "reason": reason,
    }


def assess_tradeability_regime(
    recent_results: Sequence[Mapping[str, Any]],
    market_context: Mapping[str, Any],
    config: Mapping[str, Any],
) -> Dict[str, Any]:
    """Classify whether the bot's current playbooks are converting, not only breadth."""
    if not bool(config.get("enabled", True)):
        return {"enabled": False, "state": "UNKNOWN", "action": "normal", "reasons": ["tradeability_regime_disabled"]}
    window = max(3, _i(config.get("window"), 10))
    rows = list(recent_results)[-window:]
    pnl = [_f(row.get("pnl_pct"), 0.0) for row in rows]
    wins = sum(1 for value in pnl if value > 0)
    losses = sum(1 for value in pnl if value < 0)
    count = len(rows)
    avg_pnl = sum(pnl) / count if count else 0.0
    win_rate = wins / count if count else 0.0
    fast_fail = sum(1 for row in rows if "fast_no_followthrough" in _s(row.get("reason") or row.get("exit_reason"), ""))
    fast_fail_rate = fast_fail / count if count else 0.0
    reclaim_count = sum(1 for row in rows if _s(row.get("movement_type"), "").lower() == "reclaim_continuation")
    reclaim_losses = sum(1 for row in rows if _s(row.get("movement_type"), "").lower() == "reclaim_continuation" and _f(row.get("pnl_pct"), 0.0) < 0)
    reclaim_loss_rate = reclaim_losses / reclaim_count if reclaim_count else 0.0

    reasons: List[str] = []
    if count < _i(config.get("minimum_samples"), 4):
        state = "INSUFFICIENT_RECENT_SAMPLE"
        action = "normal"
        reasons.append("not_enough_closed_trades_for_tradeability_adjustment")
    elif fast_fail_rate >= _f(config.get("breakout_failure_rate"), 0.45):
        state = "BREAKOUT_FAILURE_DOMINANT"
        action = "require_retest_or_stronger_directness"
        reasons.append("recent_fast_no_followthrough_rate_high")
    elif reclaim_count >= 3 and reclaim_loss_rate >= _f(config.get("reclaim_loss_rate"), 0.60):
        state = "RETEST_DOMINANT"
        action = "require_retest_or_second_cycle_for_reclaim"
        reasons.append("recent_reclaim_continuations_need_shakeout_or_retest")
    elif avg_pnl <= _f(config.get("low_net_edge_avg_pnl"), -0.0020) and win_rate <= _f(config.get("low_net_edge_win_rate"), 0.40):
        state = "LOW_NET_EDGE"
        action = "raise_net_expectancy_and_path_quality"
        reasons.append("recent_fee_adjusted_expectancy_degraded")
    elif win_rate >= _f(config.get("direct_friendly_win_rate"), 0.58) and avg_pnl > 0:
        state = "DIRECT_CONTINUATION_FRIENDLY"
        action = "normal"
        reasons.append("recent_playbooks_converting_with_positive_expectancy")
    else:
        state = "CHOPPY_ROTATION"
        action = "prefer_controlled_retest_and_reduce_weak_direct_entries"
        reasons.append("recent_outcomes_mixed_or_rotation_unstable")

    return {
        "enabled": True,
        "state": state,
        "action": action,
        "reasons": reasons,
        "sample_count": count,
        "wins": wins,
        "losses": losses,
        "win_rate": round(win_rate, 6),
        "avg_pnl_pct": round(avg_pnl, 6),
        "fast_fail_rate": round(fast_fail_rate, 6),
        "reclaim_count": reclaim_count,
        "reclaim_loss_rate": round(reclaim_loss_rate, 6),
        "market_heat": market_context.get("market_heat") or market_context.get("regime"),
    }


def assess_thesis_progress(
    trade: Mapping[str, Any],
    live_profile: Mapping[str, Any],
    metrics: Mapping[str, Any],
    config: Mapping[str, Any],
) -> Dict[str, Any]:
    """Update the original path thesis with safety-first deterministic precedence."""
    path = _nested(trade, "trade_path_profile")
    path_class = _s(path.get("classification"), PATH_INSUFFICIENT)
    age = _f(metrics.get("age_sec"), 0.0)
    current = _f(metrics.get("unrealized_pct"), 0.0)
    mfe = _f(metrics.get("max_unrealized_pct"), 0.0)
    mae = _f(metrics.get("min_unrealized_pct"), 0.0)
    expected_time = max(60.0, _f(path.get("expected_time_to_mfe_sec"), _f(config.get("default_expected_time_to_mfe_sec"), 1800.0)))
    expected_mfe = max(0.0001, _f(path.get("expected_mfe_p50_pct"), _f(config.get("default_expected_mfe_pct"), 0.005)))
    expected_mae = max(0.001, _f(path.get("expected_mae_p50_pct"), _f(config.get("default_expected_mae_pct"), 0.008)))
    progress_ratio = mfe / expected_mfe
    time_ratio = age / expected_time
    adverse_ratio = abs(min(0.0, mae)) / expected_mae
    tape_sell = _b(live_profile.get("tape_sell_pressure"))
    depth_sell = _b(live_profile.get("depth_sell_pressure"))
    reawakening = _b(live_profile.get("reawakening_now"))
    micro_retest = _b(live_profile.get("micro_retest_confirmed"))
    data_state = _s(_nested(trade, "data_quality_profile").get("state"), DATA_HEALTHY)

    reasons: List[str] = []
    confidence = "normal"
    if data_state in {DATA_UNSAFE, DATA_INSUFFICIENT, DATA_STALE}:
        state = THESIS_STALLED
        confidence = "unsafe_live_data"
        reasons.append("post_buy_live_data_not_safe_for_confident_thesis_transition")
    elif adverse_ratio >= _f(config.get("failure_adverse_ratio"), 1.35) and progress_ratio < _f(config.get("failure_progress_ratio"), 0.60):
        state = THESIS_FAILED
        reasons.append("realized_adverse_path_exceeded_original_thesis")
    elif age >= expected_time * _f(config.get("new_cycle_time_multiple"), 2.5) and progress_ratio < 0.75:
        state = THESIS_NEW_CYCLE
        reasons.append("original_entry_cycle_expired_without_expected_progress")
    elif (tape_sell or depth_sell) and progress_ratio < 0.70 and adverse_ratio >= _f(config.get("degrading_adverse_ratio"), 0.85):
        state = THESIS_DEGRADING
        reasons.append("live_flow_deteriorated_before_expected_progress")
    elif path_class in {PATH_RETEST, PATH_SHAKEOUT} and age <= expected_time * 1.5 and adverse_ratio <= 1.15 and (micro_retest or reawakening or not (tape_sell or depth_sell)):
        state = THESIS_STALLED
        reasons.append("original_path_allows_controlled_retest_or_shakeout")
    elif time_ratio >= _f(config.get("stalled_time_multiple"), 1.30) and progress_ratio < _f(config.get("stalled_progress_ratio"), 0.55):
        state = THESIS_STALLED
        reasons.append("position_valid_but_progress_slower_than_expected")
    elif mfe >= expected_mfe and current >= -expected_mae * 0.35:
        state = THESIS_PROGRESSING
        reasons.append("realized_progress_meets_original_path_expectation")
    else:
        state = THESIS_STALLED
        reasons.append("thesis_alive_but_not_yet_proven")

    return {
        "state": state,
        "decision_confidence": confidence,
        "data_quality_state": data_state,
        "original_path_classification": path_class,
        "age_sec": round(age, 3),
        "expected_time_to_mfe_sec": round(expected_time, 3),
        "time_progress_ratio": round(time_ratio, 6),
        "expected_mfe_p50_pct": expected_mfe,
        "realized_mfe_pct": mfe,
        "mfe_progress_ratio": round(progress_ratio, 6),
        "expected_mae_p50_pct": expected_mae,
        "realized_mae_pct": mae,
        "adverse_path_ratio": round(adverse_ratio, 6),
        "current_unrealized_pct": current,
        "reawakening_now": reawakening,
        "micro_retest_confirmed": micro_retest,
        "tape_sell_pressure": tape_sell,
        "depth_sell_pressure": depth_sell,
        "reasons": reasons,
    }


def assess_capital_competition(
    trade: Mapping[str, Any],
    thesis_progress: Mapping[str, Any],
    alternative: Mapping[str, Any],
    config: Mapping[str, Any],
    *,
    now_ts: Optional[float] = None,
) -> Dict[str, Any]:
    """Compare one active position with a *fully executable* shadow alternative.

    The function never recommends a switch from ex-post radar movement.  The
    alternative must come from the same admission/selection pipeline, be fresh,
    use healthy/degraded live data, and remain shadow-only.  Switching costs are
    deliberately conservative because the one-position model would incur an
    extra exit and a new round trip.
    """
    enabled = bool(config.get("enabled", True))
    now_value = _f(now_ts, time.time())
    thesis_state = _s(thesis_progress.get("state"), THESIS_STALLED)
    original_expectancy = _nested(trade, "net_expectancy_profile")
    original_path = _nested(trade, "trade_path_profile")
    original_net_edge = _f(original_expectancy.get("net_expectancy_pct"), 0.0)
    current_unrealized = _f(thesis_progress.get("current_unrealized_pct"), 0.0)
    progress_ratio = _f(thesis_progress.get("mfe_progress_ratio"), 0.0)
    adverse_ratio = _f(thesis_progress.get("adverse_path_ratio"), 0.0)

    # Entry fee is sunk.  Remaining edge is therefore a conservative estimate of
    # the still-unrealized thesis, not a reconstruction of historical PnL.
    state_multiplier = {
        THESIS_PROGRESSING: 1.00,
        THESIS_STALLED: 0.35,
        THESIS_DEGRADING: 0.05,
        THESIS_FAILED: -0.35,
        THESIS_NEW_CYCLE: -0.10,
    }.get(thesis_state, 0.20)
    progress_credit = min(max(progress_ratio, 0.0), 1.25) * max(0.0, original_net_edge) * 0.20
    adverse_penalty = max(0.0, adverse_ratio - 0.65) * max(
        0.001,
        abs(_f(original_path.get("expected_mae_p50_pct"), 0.008)),
    ) * 0.35
    current_remaining_edge = original_net_edge * state_multiplier + progress_credit - adverse_penalty
    if current_unrealized < 0:
        current_remaining_edge += current_unrealized * _f(config.get("current_loss_weight"), 0.20)

    alt_present = bool(alternative)
    alt_ts = _f(alternative.get("observed_ts"), 0.0)
    alt_age = max(0.0, now_value - alt_ts) if alt_ts > 0 else 999999.0
    max_age = max(1.0, _f(config.get("alternative_max_age_sec"), 90.0))
    alt_state = _s(alternative.get("normalized_entry_state"), "")
    alt_data_state = _s(alternative.get("data_quality_state"), DATA_INSUFFICIENT)
    alt_shadow_only = bool(alternative.get("shadow_only", False))
    alt_fully_executable = bool(alternative.get("fully_executable", False))
    alt_edge = _f(alternative.get("net_expectancy_pct"), 0.0)
    active_symbol = _s(trade.get("symbol") or trade.get("trade_symbol"), "").upper()
    alt_symbol = _s(alternative.get("trade_symbol") or alternative.get("symbol"), "").upper()

    reasons: List[str] = []
    reject_reasons: List[str] = []
    if not enabled:
        return {
            "contract_version": 1,
            "stage": "post_buy",
            "requirements": ["fully_executable_shadow_alternative", "net_edge_after_switch_cost", "no_radar_bypass"],
            "enabled": False,
            "actionable": False,
            "action": "hold_current",
            "reasons": ["post_buy_capital_competition_disabled"],
        }
    if not alt_present:
        reject_reasons.append("no_shadow_executable_alternative")
    if alt_age > max_age:
        reject_reasons.append("shadow_alternative_stale")
    if alt_state not in {STATE_EXECUTABLE, STATE_SELECTED}:
        reject_reasons.append("alternative_not_execution_eligible")
    if alt_data_state not in {DATA_HEALTHY, DATA_DEGRADED}:
        reject_reasons.append("alternative_data_quality_not_safe")
    if not alt_shadow_only:
        reject_reasons.append("alternative_not_from_shadow_pipeline")
    if not alt_fully_executable:
        reject_reasons.append("alternative_did_not_pass_full_admission")
    if active_symbol and alt_symbol and active_symbol == alt_symbol:
        reject_reasons.append("alternative_is_active_symbol")
    if alt_edge <= 0:
        reject_reasons.append("alternative_net_expectancy_not_positive")

    fee_rate = max(0.0, _f(config.get("fee_rate"), 0.001))
    switch_cost = fee_rate * max(1.0, _f(config.get("switch_fee_legs"), 2.0))
    switch_cost += max(0.0, _f(config.get("switch_cost_buffer_pct"), 0.0006))
    alternative_edge_after_switch = alt_edge - switch_cost
    edge_delta = alternative_edge_after_switch - current_remaining_edge
    min_delta = max(0.0, _f(config.get("minimum_net_edge_delta_pct"), 0.0020))
    thesis_allows_comparison = thesis_state in {
        THESIS_STALLED,
        THESIS_DEGRADING,
        THESIS_FAILED,
        THESIS_NEW_CYCLE,
    }
    if not thesis_allows_comparison:
        reject_reasons.append("current_thesis_progressing_not_switch_eligible")
    if edge_delta < min_delta:
        reject_reasons.append("alternative_edge_delta_below_switch_threshold")

    actionable = not reject_reasons
    if actionable:
        reasons.extend([
            "alternative_passed_full_shadow_admission",
            "current_thesis_not_progressing",
            "alternative_net_edge_covers_switching_cost_and_required_delta",
        ])
        action = "capital_switch_candidate"
    else:
        reasons.append("hold_current_position_no_valid_net_superior_executable_alternative")
        action = "hold_current"

    return {
        "contract_version": 1,
        "stage": "post_buy",
        "requirements": ["fully_executable_shadow_alternative", "net_edge_after_switch_cost", "no_radar_bypass"],
        "enabled": True,
        "actionable": actionable,
        "action": action,
        "reasons": _unique(reasons),
        "reject_reasons": _unique(reject_reasons),
        "thesis_progress_state": thesis_state,
        "active_trade_symbol": active_symbol,
        "current_remaining_edge_pct": round(current_remaining_edge, 8),
        "current_unrealized_pct": round(current_unrealized, 8),
        "original_net_expectancy_pct": round(original_net_edge, 8),
        "alternative_symbol": alternative.get("symbol"),
        "alternative_trade_symbol": alternative.get("trade_symbol"),
        "alternative_decision_trace_id": alternative.get("decision_trace_id"),
        "alternative_observed_ts": alt_ts,
        "alternative_age_sec": round(alt_age, 3),
        "alternative_max_age_sec": max_age,
        "alternative_normalized_entry_state": alt_state,
        "alternative_data_quality_state": alt_data_state,
        "alternative_path_classification": alternative.get("trade_path_classification"),
        "alternative_net_expectancy_pct": round(alt_edge, 8),
        "switching_cost_pct": round(switch_cost, 8),
        "alternative_edge_after_switch_pct": round(alternative_edge_after_switch, 8),
        "net_edge_delta_pct": round(edge_delta, 8),
        "minimum_net_edge_delta_pct": min_delta,
        "alternative_shadow_only": alt_shadow_only,
        "alternative_fully_executable": alt_fully_executable,
    }

def calibration_outcome_record(history_row: Mapping[str, Any]) -> Dict[str, Any]:
    """Compact outcome row consumed by replay/shadow calibration."""
    lifecycle = _nested(history_row, "movement_lifecycle") or _nested(history_row, "lifecycle_gate_profile")
    path = _nested(history_row, "trade_path_profile") or _nested(lifecycle, "trade_path_profile")
    expectancy = _nested(history_row, "net_expectancy_profile") or _nested(lifecycle, "net_expectancy_profile")
    thesis = _nested(history_row, "thesis_progress_profile")
    capital = _nested(thesis, "capital_competition")
    return {
        "event": "calibration_outcome",
        "ts": _f(history_row.get("sell_ts"), time.time()),
        "decision_trace_id": history_row.get("decision_trace_id"),
        "symbol": history_row.get("symbol"),
        "trade_symbol": history_row.get("trade_symbol"),
        "movement_type": history_row.get("movement_type"),
        "lifecycle_phase": lifecycle.get("phase") or history_row.get("lifecycle_phase"),
        "path_classification": path.get("classification"),
        "path_directness_score": path.get("directness_score"),
        "path_shakeout_risk_score": path.get("shakeout_risk_score"),
        "expected_mfe_p50_pct": path.get("expected_mfe_p50_pct"),
        "expected_mae_p50_pct": path.get("expected_mae_p50_pct"),
        "expected_time_to_mfe_sec": path.get("expected_time_to_mfe_sec"),
        "net_expectancy_pct": expectancy.get("net_expectancy_pct"),
        "predicted_probability_tp_before_invalidation": expectancy.get("probability_tp_before_invalidation"),
        "target_pct": expectancy.get("target_pct"),
        "calibration_status": expectancy.get("calibration_status", path.get("calibration_status")),
        "calibration_applied": expectancy.get("calibration_applied", path.get("calibration_applied", False)),
        "calibration_sample_count": expectancy.get("calibration_sample_count", path.get("calibration_sample_count", 0)),
        "pnl_pct": history_row.get("realized_net_pnl_pct", history_row.get("pnl_pct")),
        "realized_net_pnl_pct": history_row.get("realized_net_pnl_pct"),
        "pnl_data_quality": history_row.get("pnl_data_quality"),
        "learning_eligible": history_row.get("learning_eligible", True),
        "accounting_quarantined": history_row.get("accounting_quarantined", False),
        "gross_pnl_pct": history_row.get("gross_pnl_pct"),
        "max_unrealized_pct": history_row.get("max_unrealized_pct"),
        "min_unrealized_pct": history_row.get("min_unrealized_pct"),
        "hold_sec": history_row.get("hold_sec"),
        "exit_reason": history_row.get("exit_reason_code") or history_row.get("exit_reason") or history_row.get("reason"),
        "staged_runner_state": _nested(history_row, "staged_profit_runner").get("state"),
        "thesis_progress_state": thesis.get("state") or history_row.get("thesis_progress_state"),
        "capital_competition_actionable": capital.get("actionable", False),
        "capital_competition_alternative_trade_symbol": capital.get("alternative_trade_symbol"),
        "capital_competition_net_edge_delta_pct": capital.get("net_edge_delta_pct"),
        "post_loss_classification": history_row.get("post_loss_classification"),
        "post_sell_classification": history_row.get("post_sell_classification"),
    }
