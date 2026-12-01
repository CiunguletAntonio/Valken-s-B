"""TEKEL Movement Phase & Trade Lifecycle Gate.

Pure audit/decision module used immediately before BUY. It does not execute
orders, does not size positions and does not replace the existing strategy. It
answers a narrower trader question: is this exact entry still in a tradable
phase, or is it a late/chase/exhausted version of a setup that looked good
earlier?
"""
from __future__ import annotations

from typing import Any, Dict, List, Mapping, Tuple

from tekel_unified_decision import (
    PATH_DELAYED,
    PATH_DIRECT,
    PATH_DISTRIBUTION,
    PATH_INSUFFICIENT,
    PATH_RETEST,
    PATH_SHAKEOUT,
    assess_trade_path,
    build_net_executable_expectancy,
)


def _f(value: Any, default: float = 0.0) -> float:
    try:
        if value is None:
            return default
        return float(value)
    except Exception:
        return default


def _s(value: Any, default: str = "") -> str:
    if value is None:
        return default
    return str(value)


def _b(value: Any) -> bool:
    return bool(value)


def _add_unique(items: List[str], value: str) -> None:
    if value and value not in items:
        items.append(value)


def _nested(mapping: Mapping[str, Any], key: str) -> Dict[str, Any]:
    value = mapping.get(key)
    return value if isinstance(value, dict) else {}


def _movement_phase(candidate: Mapping[str, Any], instant: Mapping[str, Any], cfg: Mapping[str, Any]) -> Tuple[str, str, List[str]]:
    movement_type = _s(candidate.get("movement_type"), "unknown").lower()
    status = _s(candidate.get("status"), "").lower()
    readiness = _s(candidate.get("entry_readiness"), "").lower()
    volume_state = _s(candidate.get("volume_state"), _s(candidate.get("volume_quality"), "unknown")).lower()
    post_sell_reentry_allowed = _b(candidate.get("post_sell_reentry_allowed"))
    post_loss_reentry_allowed = _b(candidate.get("post_loss_reentry_allowed"))

    age_sec = _f(candidate.get("age_sec"), _f(instant.get("slow_signal_age_sec"), 0.0))
    buy_ready_age_sec = _f(candidate.get("buy_ready_age_sec"), _f(instant.get("buy_ready_age_sec"), 0.0))
    drift = _f(candidate.get("drift_from_first"), 0.0)
    max_drift = _f(candidate.get("max_drift_from_first"), 0.0)
    pullback_from_alert_peak = max(0.0, max_drift - drift)
    upper_wick = _f(candidate.get("upper_wick"), 0.0)

    ret_30 = _f(instant.get("ret_30s"), 0.0)
    ret_60 = _f(instant.get("ret_60s"), 0.0)
    price_position = _f(instant.get("price_position_0_1"), 0.5)
    pullback_from_stream_peak = _f(instant.get("pullback_from_peak_pct"), 0.0)
    reawakening_now = _b(instant.get("reawakening_now"))
    micro_retest_confirmed = _b(instant.get("micro_retest_confirmed"))
    current_expansion = _b(instant.get("current_price_expansion_now"))
    historical_drift_only = _b(instant.get("historical_drift_only"))
    quiet_execution_confirmed = _b(instant.get("quiet_execution_confirmed"))
    peak_chase_now = _b(instant.get("peak_chase_now"))
    depth_sell_pressure = _b(instant.get("depth_sell_pressure"))
    tape_sell_pressure = _b(instant.get("tape_sell_pressure"))
    depth_fading_now = _b(instant.get("depth_fading_now"))
    has_controlled_retest = _b(instant.get("controlled_retest_from_slow_engine"))

    reasons: List[str] = []
    phase = "WATCH"
    subtype = "generic_watch"

    old_signal = age_sec >= _f(cfg.get("max_signal_age_sec"), 1500.0) or buy_ready_age_sec >= _f(cfg.get("max_buy_ready_age_sec"), 900.0)
    aged_buy_ready = buy_ready_age_sec >= _f(cfg.get("aged_buy_ready_sec"), 600.0)
    at_local_peak = price_position >= _f(cfg.get("peak_price_position_min"), 0.88) and pullback_from_stream_peak >= -_f(cfg.get("peak_pullback_abs_max_pct"), 0.0018)
    peak_chase_extended_from_alert = max_drift >= _f(cfg.get("peak_chase_min_max_drift_pct"), 0.0180)
    old_extended_from_alert = max_drift >= _f(cfg.get("old_reclaim_extended_min_max_drift_pct"), 0.0120)
    meaningful_alert_pullback = pullback_from_alert_peak >= _f(cfg.get("controlled_retest_min_pullback_pct"), 0.0020)
    lost_micro_trend = (ret_30 <= -_f(cfg.get("failed_reclaim_ret30_abs_pct"), 0.0012) or ret_60 < -_f(cfg.get("failed_reclaim_ret60_abs_pct"), 0.0008)) and not micro_retest_confirmed
    exhaustion_pressure = bool(depth_sell_pressure or tape_sell_pressure or depth_fading_now or upper_wick >= _f(cfg.get("exhaustion_upper_wick_pct"), 0.0120))
    extended_peak_chase = (
        peak_chase_now
        or (at_local_peak and not micro_retest_confirmed and (old_signal or peak_chase_extended_from_alert or exhaustion_pressure))
    )

    if post_sell_reentry_allowed:
        if micro_retest_confirmed or (reawakening_now and meaningful_alert_pullback):
            return "SECOND_CYCLE", "post_sell_second_cycle", ["post_sell_continuation_reentry_is_new_cycle_candidate"]
        return "WAIT_SECOND_CYCLE", "post_sell_reentry_wait_retest", ["post_sell_reentry_requires_retest_or_reawakening"]

    if post_loss_reentry_allowed:
        if micro_retest_confirmed and meaningful_alert_pullback:
            return "CONTROLLED_RETEST", "post_loss_shakeout_retest", ["post_loss_recovery_reentry_after_controlled_retest"]
        if reawakening_now and current_expansion and not exhaustion_pressure:
            return "SECOND_CYCLE", "post_loss_second_cycle", ["post_loss_recovery_has_reawakening_and_current_expansion"]
        return "WAIT_SHAKEOUT_RETEST", "post_loss_wait_shakeout_retest", ["post_loss_recovery_requires_higher_low_or_micro_retest"]

    if movement_type == "fresh_momentum_ignition" or "fresh momentum" in status:
        if extended_peak_chase or (ret_60 >= _f(cfg.get("fresh_exhaustion_ret60_pct"), 0.0200) and at_local_peak and not micro_retest_confirmed):
            phase, subtype = "PEAK_CHASE", "fresh_ignition_peak_chase"
            reasons.append("fresh_ignition_extended_at_peak_without_reset")
        elif reawakening_now and current_expansion and not exhaustion_pressure:
            phase, subtype = "FRESH_IGNITION", "fresh_ignition_live_expansion"
            reasons.append("fresh_ignition_has_current_price_tape_book_alignment")
        elif micro_retest_confirmed:
            phase, subtype = "CONTROLLED_RETEST", "fresh_ignition_retest_entry"
            reasons.append("fresh_ignition_retest_confirmed")
        else:
            phase, subtype = "PRE_IGNITION", "fresh_ignition_watch_for_expansion"
            reasons.append("fresh_ignition_not_yet_executable")
        return phase, subtype, reasons

    if movement_type == "reclaim_continuation" or "reclaim continuation" in status:
        if lost_micro_trend or (exhaustion_pressure and not micro_retest_confirmed and not reawakening_now):
            phase, subtype = "FAILED_RECLAIM", "reclaim_failed_or_distributed"
            reasons.append("reclaim_lost_micro_trend_or_seller_control")
        elif extended_peak_chase:
            phase, subtype = "PEAK_CHASE", "reclaim_late_peak_chase"
            reasons.append("reclaim_extended_at_local_peak_without_micro_retest")
        elif old_signal and historical_drift_only:
            phase, subtype = "LATE_RECLAIM", "reclaim_historical_drift_only"
            reasons.append("old_reclaim_has_historical_drift_without_current_expansion")
        elif old_signal and old_extended_from_alert and not micro_retest_confirmed:
            phase, subtype = "LATE_RECLAIM", "reclaim_old_extended_without_new_cycle"
            reasons.append("old_extended_reclaim_requires_new_cycle_not_burst")
        elif old_signal and not micro_retest_confirmed and not (reawakening_now and current_expansion):
            phase, subtype = "LATE_RECLAIM", "reclaim_old_without_new_cycle"
            reasons.append("old_reclaim_needs_retest_or_fresh_cycle")
        elif aged_buy_ready and old_signal and at_local_peak and not micro_retest_confirmed:
            phase, subtype = "PEAK_CHASE", "reclaim_aged_buy_ready_at_peak"
            reasons.append("aged_old_buy_ready_reclaim_at_peak")
        elif micro_retest_confirmed and meaningful_alert_pullback:
            phase, subtype = "CONTROLLED_RETEST", "reclaim_retest_continuation"
            reasons.append("reclaim_has_controlled_pullback_and_micro_retest")
        elif reawakening_now and current_expansion and not exhaustion_pressure and not old_signal:
            phase, subtype = "EARLY_CONTINUATION", "reclaim_impulse_continuation"
            reasons.append("reclaim_has_fresh_impulse_continuation")
        elif has_controlled_retest and not micro_retest_confirmed:
            phase, subtype = "WAIT_RETEST", "reclaim_slow_retest_unconfirmed"
            reasons.append("slow_retest_seen_but_live_micro_retest_missing")
        elif volume_state in {"quiet_absorption_valid", "quiet_absorption", "mixed_volume_watch", "mixed"} and not quiet_execution_confirmed:
            phase, subtype = "RECLAIM_ABSORPTION_WATCH", "reclaim_absorption_watch"
            reasons.append("quiet_or_mixed_reclaim_requires_execution_transition")
        else:
            phase, subtype = "WAIT_DURABILITY", "reclaim_wait_durable_continuation"
            reasons.append("reclaim_needs_durable_confirmation")
        return phase, subtype, reasons

    if movement_type in {"quiet_absorption_direct_run", "pre_reversal_absorption"}:
        if quiet_execution_confirmed and (reawakening_now or micro_retest_confirmed):
            return "EARLY_CONTINUATION", "quiet_absorption_reawakening", ["quiet_absorption_transitioned_to_execution"]
        return "PRE_IGNITION", "quiet_absorption_watch", ["quiet_absorption_is_watch_until_reawakening"]

    if movement_type == "reversal_control_shift":
        if micro_retest_confirmed:
            return "CONTROLLED_RETEST", "control_shift_retest", ["control_shift_micro_retest_confirmed"]
        if reawakening_now and current_expansion and not exhaustion_pressure:
            return "EARLY_CONTINUATION", "control_shift_continuation", ["control_shift_current_expansion_confirmed"]
        return "WAIT_DURABILITY", "control_shift_wait_confirmation", ["control_shift_needs_durable_confirmation"]

    if readiness in {"ready", "high_confidence_ready"} and reawakening_now and not exhaustion_pressure:
        return "EARLY_CONTINUATION", "generic_ready_continuation", ["ready_candidate_has_live_continuation"]
    return phase, subtype, reasons or ["movement_phase_not_executable_yet"]


def evaluate_lifecycle_gate(candidate: Mapping[str, Any], instant: Mapping[str, Any], config: Mapping[str, Any]) -> Dict[str, Any]:
    """Evaluate movement phase, durability and minimum executable expectancy.

    The returned action is non-compensatory: a rejected phase cannot be rescued by
    a high taker-buy ratio or a passive bid. ALLOW means the existing instant
    profile may proceed; it never opens a trade by itself.
    """
    if not bool(config.get("enabled", True)):
        return {
            "enabled": False,
            "action": "allow",
            "verdict": "ALLOW",
            "phase": "DISABLED",
            "reclaim_subtype": "disabled",
            "risk": "low",
            "reasons": ["lifecycle_gate_disabled"],
            "reject_reasons": [],
        }

    phase, subtype, phase_reasons = _movement_phase(candidate, instant, config)
    reasons: List[str] = list(phase_reasons)
    reject_reasons: List[str] = []

    # V8.23: the canonical lifecycle consumes one shared trade-path thesis.
    # Directional confirmation alone is no longer enough to label every reclaim
    # as direct EARLY_CONTINUATION. The path layer never opens a trade; it may
    # only keep the canonical lifecycle in watch/retest or distribution states.
    path_profile = assess_trade_path(candidate, instant, _nested(config, "trade_path"))
    path_classification = _s(path_profile.get("classification"), PATH_INSUFFICIENT)
    if phase == "EARLY_CONTINUATION":
        if path_classification == PATH_RETEST:
            phase, subtype = "CONTROLLED_RETEST", "path_confirmed_controlled_retest"
            _add_unique(reasons, "trade_path_reclassified_early_continuation_as_controlled_retest")
        elif path_classification == PATH_SHAKEOUT:
            phase, subtype = "WAIT_SHAKEOUT_RETEST", "path_requires_shakeout_or_retest"
            _add_unique(reasons, "trade_path_requires_shakeout_or_retest_before_buy")
        elif path_classification == PATH_DELAYED:
            phase, subtype = "WAIT_DURABILITY", "path_delayed_breakout_watch"
            _add_unique(reasons, "trade_path_is_delayed_breakout_not_direct_continuation")
        elif path_classification == PATH_DISTRIBUTION:
            phase, subtype = "FAILED_RECLAIM", "path_distribution_risk"
            _add_unique(reasons, "trade_path_detected_distribution_risk")
        elif path_classification == PATH_INSUFFICIENT:
            phase, subtype = "WAIT_DURABILITY", "path_insufficient_evidence"
            _add_unique(reasons, "trade_path_evidence_insufficient")
    elif phase in {"FRESH_IGNITION", "SECOND_CYCLE"} and path_classification == PATH_DISTRIBUTION:
        phase, subtype = "EXHAUSTION_RISK", "path_distribution_risk"
        _add_unique(reasons, "trade_path_distribution_overrides_directional_trigger")
    elif phase == "CONTROLLED_RETEST" and path_classification == PATH_DIRECT:
        _add_unique(reasons, "controlled_retest_has_direct_reawakening")

    # Audit values recomputed here so the final profile is self-contained.
    age_sec = _f(candidate.get("age_sec"), _f(instant.get("slow_signal_age_sec"), 0.0))
    buy_ready_age_sec = _f(candidate.get("buy_ready_age_sec"), _f(instant.get("buy_ready_age_sec"), 0.0))
    drift = _f(candidate.get("drift_from_first"), 0.0)
    max_drift = _f(candidate.get("max_drift_from_first"), 0.0)
    pullback_from_alert_peak = max(0.0, max_drift - drift)
    old_signal = age_sec >= _f(config.get("max_signal_age_sec"), 1500.0) or buy_ready_age_sec >= _f(config.get("max_buy_ready_age_sec"), 900.0)
    aged_buy_ready = buy_ready_age_sec >= _f(config.get("aged_buy_ready_sec"), 600.0)
    extended_from_alert = max_drift >= _f(config.get("late_reclaim_min_max_drift_pct"), 0.0075)
    price_position_for_audit = _f(instant.get("price_position_0_1"), 0.5)
    pullback_from_stream_peak_for_audit = _f(instant.get("pullback_from_peak_pct"), 0.0)
    at_local_peak = price_position_for_audit >= _f(config.get("peak_price_position_min"), 0.88) and pullback_from_stream_peak_for_audit >= -_f(config.get("peak_pullback_abs_max_pct"), 0.0018)

    tape_profile = _nested(instant, "tape_profile")
    tape_available = _b(instant.get("tape_available")) or _b(tape_profile.get("available"))
    tape_quote_10 = _f(instant.get("tape_quote_10s"), _f(tape_profile.get("tape_quote_10s"), 0.0))
    tape_quote_30 = _f(instant.get("tape_quote_30s"), _f(tape_profile.get("tape_quote_30s"), 0.0))
    tape_quote_60 = _f(instant.get("tape_quote_60s"), _f(tape_profile.get("tape_quote_60s"), 0.0))
    tape_buy_ratio_10 = _f(instant.get("tape_buy_ratio_10s"), _f(tape_profile.get("taker_buy_ratio_10s"), 0.5))
    tape_buy_ratio_30 = _f(instant.get("tape_buy_ratio_30s"), _f(tape_profile.get("taker_buy_ratio_30s"), 0.5))
    tape_buy_ratio_60 = _f(instant.get("tape_buy_ratio_60s"), _f(tape_profile.get("taker_buy_ratio_60s"), 0.5))
    tape_ret_30 = _f(instant.get("tape_ret_30s"), _f(tape_profile.get("tape_ret_30s"), 0.0))
    tape_ret_60 = _f(instant.get("tape_ret_60s"), _f(tape_profile.get("tape_ret_60s"), 0.0))
    quote_accel = _f(instant.get("tape_quote_acceleration"), _f(tape_profile.get("quote_acceleration_10v60"), 1.0))

    depth_available = _b(instant.get("depth_available"))
    depth_imbalance = _f(instant.get("depth_imbalance"), 0.0)
    bid_change = _f(instant.get("bid_notional_change_10s"), 0.0)
    ask_change = _f(instant.get("ask_notional_change_10s"), 0.0)
    top_ask_ratio = _f(instant.get("top_ask_ratio"), 0.0)
    depth_fading = _b(instant.get("depth_fading_now"))
    microbook_support = _b(instant.get("microbook_support"))
    bid_refill = _b(instant.get("bid_refill_now"))

    ret_30 = _f(instant.get("ret_30s"), 0.0)
    ret_60 = _f(instant.get("ret_60s"), 0.0)
    current_expansion = _b(instant.get("current_price_expansion_now"))
    micro_retest = _b(instant.get("micro_retest_confirmed"))
    reawakening = _b(instant.get("reawakening_now"))
    historical_only = _b(instant.get("historical_drift_only"))

    durable_tape = bool(
        tape_available
        and tape_quote_30 >= _f(config.get("durability_min_tape_quote_30s"), 250.0)
        and tape_quote_60 >= _f(config.get("durability_min_tape_quote_60s"), 450.0)
        and tape_buy_ratio_30 >= _f(config.get("durability_min_buy_ratio_30s"), 0.56)
        and tape_buy_ratio_60 >= _f(config.get("durability_min_buy_ratio_60s"), 0.52)
        and tape_ret_30 >= -_f(config.get("durability_max_negative_tape_ret_30s"), 0.0003)
        and tape_ret_60 >= -_f(config.get("durability_max_negative_tape_ret_60s"), 0.0005)
    )
    strong_book_absorption = bool(
        microbook_support
        and depth_imbalance >= _f(config.get("durability_strong_depth_imbalance"), 0.20)
        and tape_quote_60 >= _f(config.get("durability_min_tape_quote_60s"), 450.0)
        and tape_buy_ratio_60 >= _f(config.get("durability_min_buy_ratio_60s"), 0.52)
    )
    ask_build_ok = bool(
        ask_change <= bid_change + _f(config.get("durability_max_ask_build_over_bid_refill"), 0.05)
        or strong_book_absorption
    )
    durable_book = bool(
        depth_available
        and not depth_fading
        and (microbook_support or bid_refill or depth_imbalance >= _f(config.get("durability_min_depth_imbalance"), 0.03))
        and ask_build_ok
        and top_ask_ratio <= _f(config.get("durability_max_top_ask_ratio"), 0.62)
    )
    price_acceptance = bool((ret_30 >= _f(config.get("durability_min_ret_30s"), 0.0) and ret_60 >= -0.0006) or micro_retest or reawakening)
    durable_confirmation = bool(durable_tape and durable_book and price_acceptance)

    # V8.23: use the shared path estimate instead of a near-constant phase value.
    # Fallbacks preserve compatibility when the path engine is explicitly disabled.
    expected_mfe = _f(path_profile.get("expected_mfe_p50_pct"), 0.0)
    if expected_mfe <= 0:
        expected_mfe = 0.0060 if phase == "FRESH_IGNITION" else (0.0050 if phase == "EARLY_CONTINUATION" else (0.0047 if phase == "CONTROLLED_RETEST" else 0.0020))

    if not durable_tape:
        expected_mfe -= 0.0006
        _add_unique(reasons, "durable_tape_not_confirmed")
    if not durable_book:
        expected_mfe -= 0.0005
        _add_unique(reasons, "durable_book_not_confirmed")
    if not price_acceptance:
        expected_mfe -= 0.0005
        _add_unique(reasons, "price_acceptance_not_confirmed")
    if historical_only:
        expected_mfe -= 0.0010
        _add_unique(reasons, "historical_move_not_current_edge")
    if quote_accel < _f(config.get("durability_min_quote_acceleration"), 0.90) and not micro_retest:
        expected_mfe -= 0.0005
        _add_unique(reasons, "quote_flow_not_accelerating")
    expected_mfe = max(0.0, expected_mfe)

    expectancy_profile = build_net_executable_expectancy(path_profile, instant, _nested(config, "net_expectancy"))
    min_expected_mfe = _f(config.get("min_expected_mfe_pct"), 0.0040)
    allowed_phases = set(config.get("allow_phases", ["FRESH_IGNITION", "EARLY_CONTINUATION", "CONTROLLED_RETEST", "SECOND_CYCLE"]))
    reject_phases = {"LATE_RECLAIM", "PEAK_CHASE", "EXHAUSTION_RISK", "FAILED_RECLAIM"}

    if phase in reject_phases:
        action = "watch"
        verdict = "REJECT_" + phase
        risk = "severe" if phase in {"FAILED_RECLAIM", "PEAK_CHASE"} else "high"
        reject_reasons.append("movement_phase_not_buyable")
    elif phase not in allowed_phases:
        action = "watch"
        verdict = "WAIT_" + phase
        risk = "moderate"
        reject_reasons.append("movement_phase_requires_more_confirmation")
    elif str(path_profile.get("action", "allow")) != "allow":
        action = "watch"
        verdict = "WAIT_TRADE_PATH"
        risk = "high" if path_classification in {PATH_SHAKEOUT, PATH_DISTRIBUTION} else "moderate"
        reject_reasons.extend(list(path_profile.get("reject_reasons", [])) or ["trade_path_not_executable_now"])
    elif not durable_confirmation and bool(config.get("require_durability_for_buy", True)):
        action = "watch"
        verdict = "WAIT_DURABILITY"
        risk = "high" if phase in {"EARLY_CONTINUATION", "FRESH_IGNITION"} else "moderate"
        reject_reasons.append("durability_confirmation_missing")
    elif expected_mfe < min_expected_mfe:
        action = "watch"
        verdict = "WAIT_EXPECTANCY"
        risk = "moderate"
        reject_reasons.append("expected_mfe_below_minimum_executable_edge")
    elif str(expectancy_profile.get("action", "allow")) != "allow":
        action = "watch"
        verdict = "WAIT_NET_EXPECTANCY"
        risk = "moderate"
        reject_reasons.extend(list(expectancy_profile.get("reasons", [])) or ["net_executable_expectancy_insufficient"])
    else:
        action = "allow"
        verdict = "ALLOW"
        risk = "low"
        _add_unique(reasons, "movement_phase_lifecycle_allows_buy")

    return {
        "enabled": True,
        "action": action,
        "verdict": verdict,
        "phase": phase,
        "reclaim_subtype": subtype,
        "risk": risk,
        "reasons": reasons,
        "reject_reasons": reject_reasons,
        "durable_confirmation": durable_confirmation,
        "durable_tape": durable_tape,
        "durable_book": durable_book,
        "price_acceptance": price_acceptance,
        "expected_mfe_pct": round(expected_mfe, 6),
        "expected_mfe_p75_pct": path_profile.get("expected_mfe_p75_pct"),
        "expected_mae_p50_pct": path_profile.get("expected_mae_p50_pct"),
        "expected_time_to_mfe_sec": path_profile.get("expected_time_to_mfe_sec"),
        "min_expected_mfe_pct": min_expected_mfe,
        "trade_path_profile": path_profile,
        "trade_path_classification": path_classification,
        "net_expectancy_profile": expectancy_profile,
        "signal_age_sec": age_sec,
        "buy_ready_age_sec": buy_ready_age_sec,
        "old_signal": old_signal,
        "aged_buy_ready": aged_buy_ready,
        "drift_from_first_pct": drift,
        "max_drift_from_first_pct": max_drift,
        "pullback_from_alert_peak_pct": pullback_from_alert_peak,
        "extended_from_alert": extended_from_alert,
        "at_local_peak": at_local_peak,
        "tape_quote_10s": tape_quote_10,
        "tape_quote_30s": tape_quote_30,
        "tape_quote_60s": tape_quote_60,
        "tape_buy_ratio_10s": tape_buy_ratio_10,
        "tape_buy_ratio_30s": tape_buy_ratio_30,
        "tape_buy_ratio_60s": tape_buy_ratio_60,
        "tape_ret_30s": tape_ret_30,
        "tape_ret_60s": tape_ret_60,
        "depth_imbalance": depth_imbalance,
        "strong_book_absorption": strong_book_absorption,
        "ask_build_ok": ask_build_ok,
        "bid_notional_change_10s": bid_change,
        "ask_notional_change_10s": ask_change,
        "top_ask_ratio": top_ask_ratio,
        "current_expansion": current_expansion,
        "reawakening_now": reawakening,
        "micro_retest_confirmed": micro_retest,
    }
