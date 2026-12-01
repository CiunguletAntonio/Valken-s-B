"""Adaptive post-BUY hold/recovery decision engine for TEKEL.

This module is intentionally pure: it never sends orders, reads Binance, mutates
runtime state or touches files.  It converts the current position path, live
microstructure, market context and capital-opportunity information into one
post-BUY recommendation.  The orchestrator in ``app.py`` remains the single
owner of exchange side effects.

Percentages are fractional values: +1.2% == 0.012, -1% == -0.01.
"""
from __future__ import annotations

from typing import Any, Dict, List, Mapping

from tekel_type_contracts import dict_or_empty


STATE_INITIAL_DISCOVERY = "INITIAL_DISCOVERY"
STATE_NORMAL_HOLD = "NORMAL_HOLD"
STATE_RECOVERY_HOLD = "RECOVERY_HOLD"
STATE_RECOVERY_CAPTURE = "RECOVERY_CAPTURE"
STATE_RECOVERY_EXIT = "RECOVERY_EXIT"
STATE_EXTENDED_HOLD = "EXTENDED_HOLD"
STATE_EXCEPTIONAL_RECOVERY = "EXCEPTIONAL_RECOVERY"
STATE_TARGET_MANAGED = "TARGET_MANAGED"
STATE_EXIT = "EXIT"

ACTION_HOLD = "hold"
ACTION_EXIT = "exit"


def _f(value: Any, default: float = 0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return float(default)


def _b(value: Any) -> bool:
    return bool(value)


def _clamp(value: float, low: float = 0.0, high: float = 1.0) -> float:
    return max(low, min(high, float(value)))


def _normalize_thesis_state(value: Any) -> str:
    """Normalize the verbose runtime thesis vocabulary used by the orchestrator.

    V8.23.29 compared only short labels such as ``FAILED`` and ``NEW_CYCLE``.
    Live state, however, persists values such as ``THESIS_FAILED`` and
    ``NEW_CYCLE_REQUIRED``.  Keeping one canonical vocabulary prevents a failed
    thesis from being scored as an unknown/neutral state.
    """
    raw = str(value or "UNKNOWN").strip().upper().replace("-", "_").replace(" ", "_")
    aliases = {
        "THESIS_HEALTHY_PROGRESSING": "PROGRESSING",
        "THESIS_PROGRESSING": "PROGRESSING",
        "HEALTHY_PROGRESSING": "PROGRESSING",
        "THESIS_STALLED": "STALLED",
        "THESIS_VALID_BUT_STALLED": "STALLED",
        "THESIS_DEGRADING": "DEGRADING",
        "THESIS_DEGRADED": "DEGRADING",
        "DEGRADED": "DEGRADING",
        "THESIS_FAILED": "FAILED",
        "NEW_CYCLE_REQUIRED": "NEW_CYCLE",
        "THESIS_NEW_CYCLE_REQUIRED": "NEW_CYCLE",
    }
    if raw in aliases:
        return aliases[raw]
    if raw.startswith("THESIS_"):
        raw = raw[len("THESIS_"):]
    if raw.endswith("_REQUIRED"):
        raw = raw[:-len("_REQUIRED")]
    return raw if raw in {"PROGRESSING", "STALLED", "DEGRADING", "FAILED", "NEW_CYCLE"} else "UNKNOWN"


def _market_profile(market: Mapping[str, Any]) -> Dict[str, Any]:
    explicit_coverage = "rolling_coverage_sufficient" in market
    authority_valid = bool(
        (not explicit_coverage or _b(market.get("rolling_coverage_sufficient")))
        and str(market.get("live_authority_basis") or "") != "insufficient_rolling_coverage"
        and str(market.get("market_stress_state") or "") != "UNKNOWN_STALE"
    )
    if not authority_valid:
        return {
            "heat": "unknown",
            "positive_30m_ratio": 0.0,
            "positive_1h_ratio": 0.0,
            "weak_1h_ratio": 0.0,
            "cold": False,
            "constructive": False,
            "shock": False,
            "authority_valid": False,
            "authority_reason": "market_context_non_authoritative",
        }
    heat = str(market.get("market_heat") or "unknown").lower()
    p30 = _f(market.get("positive_30m_ratio"), 0.0)
    p1h = _f(market.get("positive_1h_ratio"), 0.0)
    weak_1h = _f(market.get("weak_1h_count"), 0.0)
    pairs = max(1.0, _f(market.get("pairs_seen"), 1.0))
    weak_ratio = weak_1h / pairs
    cold = heat in {"cold_or_distribution", "cold_distribution", "cold/distribution", "cold", "distribution"} or (
        p30 <= 0.055 and p1h <= 0.065
    )
    constructive = heat in {"constructive_rotation", "constructive rotation", "constructive"} or (
        p30 >= 0.12 and p1h >= 0.10
    )
    shock = bool(cold and (p30 <= 0.04 or p1h <= 0.05 or weak_ratio >= 0.20))
    return {
        "heat": heat,
        "positive_30m_ratio": p30,
        "positive_1h_ratio": p1h,
        "weak_1h_ratio": weak_ratio,
        "cold": cold,
        "constructive": constructive,
        "shock": shock,
        "authority_valid": True,
        "authority_reason": "market_context_authoritative_or_legacy_unspecified",
    }


def _microstructure_profile(live: Mapping[str, Any]) -> Dict[str, Any]:
    tape = dict_or_empty(live.get("tape_profile"))
    depth = dict_or_empty(live.get("depth_profile"))

    tape_trades_30s = int(_f(live.get("tape_trades_30s"), _f(tape.get("tape_trades_30s"), 0.0)))
    tape_available = bool(live.get("tape_available", False)) and tape_trades_30s > 0
    depth_available = bool(live.get("depth_available", False))

    buy3 = _f(tape.get("taker_buy_ratio_3s"), _f(live.get("tape_buy_ratio_3s"), 0.5))
    buy10 = _f(tape.get("taker_buy_ratio_10s"), _f(live.get("tape_buy_ratio_10s"), 0.5))
    buy30 = _f(tape.get("taker_buy_ratio_30s"), _f(live.get("tape_buy_ratio_30s"), 0.5))
    ret3 = _f(tape.get("tape_ret_3s"), _f(live.get("ret_3s"), 0.0))
    ret10 = _f(tape.get("tape_ret_10s"), _f(live.get("ret_10s"), 0.0))

    bid3 = _f(depth.get("bid_notional_change_3s"), _f(live.get("bid_notional_change_3s"), 0.0))
    bid10 = _f(depth.get("bid_notional_change_10s"), _f(live.get("bid_notional_change_10s"), 0.0))
    ask3 = _f(depth.get("ask_notional_change_3s"), _f(live.get("ask_notional_change_3s"), 0.0))
    imbalance = _f(depth.get("depth_imbalance"), _f(live.get("depth_imbalance"), 0.0))

    bid_refill = _b(live.get("bid_refill_now"))
    microbook = _b(live.get("microbook_support"))
    tape_sell = _b(live.get("tape_sell_pressure"))
    depth_sell = _b(live.get("depth_sell_pressure"))
    fading = _b(live.get("depth_fading_now"))
    aggregate_reawakening = _b(live.get("reawakening_now"))
    price_reawakening = _b(live.get("price_reawakening_now"))
    tape_reawakening = _b(live.get("tape_reawakening_now"))
    book_reawakening = _b(live.get("book_reawakening_now"))

    fresh_buying = bool(tape_available and ((buy3 >= 0.60 and buy10 >= 0.62) or (buy10 >= 0.67 and buy30 >= 0.64)))
    fresh_selling = bool(tape_available and (tape_sell or (buy3 <= 0.40 and buy10 <= 0.46)))
    book_support = bool(depth_available and (bid_refill or microbook or (imbalance >= 0.12 and bid10 >= -0.08)))
    book_failure = bool(depth_available and (depth_sell or fading or (bid3 <= -0.35 and not bid_refill)))
    # A changing order book alone is not evidence that price/tape recovered.
    # V8.23.29 treated ``book_reawakening_now`` as sufficient, which could mask
    # a still-falling position. Require a second, independent live dimension.
    joint_reawakening = bool(
        aggregate_reawakening
        and (price_reawakening or tape_reawakening)
        and (book_reawakening or book_support)
    )
    improving = bool(
        joint_reawakening
        or (fresh_buying and book_support)
        or (tape_available and depth_available and ret3 > 0 and ret10 >= 0 and bid10 > -0.05)
    )
    deteriorating = bool(fresh_selling and book_failure)

    return {
        "tape_buy_ratio_3s": buy3,
        "tape_buy_ratio_10s": buy10,
        "tape_buy_ratio_30s": buy30,
        "ret_3s": ret3,
        "ret_10s": ret10,
        "bid_notional_change_3s": bid3,
        "bid_notional_change_10s": bid10,
        "ask_notional_change_3s": ask3,
        "depth_imbalance": imbalance,
        "tape_available": tape_available,
        "depth_available": depth_available,
        "tape_trades_30s": tape_trades_30s,
        "bid_refill_now": bid_refill,
        "microbook_support": microbook,
        "fresh_buying": fresh_buying,
        "fresh_selling": fresh_selling,
        "book_support": book_support,
        "book_failure": book_failure,
        "aggregate_reawakening": aggregate_reawakening,
        "price_reawakening": price_reawakening,
        "tape_reawakening": tape_reawakening,
        "book_reawakening": book_reawakening,
        "joint_reawakening": joint_reawakening,
        "improving": improving,
        "deteriorating": deteriorating,
    }


def _recovery_ratio(current: float, mae: float) -> float:
    """Fraction of the maximum adverse excursion that has already been recovered."""
    if mae >= -1e-12:
        return 1.0 if current >= 0 else 0.0
    # Example: MAE=-2%, current=-0.5% -> 75% recovered.
    return _clamp((current - mae) / abs(mae))


def _structural_score(
    health: str,
    thesis_state: str,
    micro: Mapping[str, Any],
    market: Mapping[str, Any],
    current: float,
    mfe: float,
) -> float:
    score = 0.50
    health_delta = {
        "confirming": 0.20,
        "delayed_but_valid": 0.12,
        "watch": 0.00,
        "weakening": -0.08,
        "degraded": -0.18,
        "failed": -0.32,
    }
    state_delta = {
        "PROGRESSING": 0.18,
        "STALLED": -0.04,
        "DEGRADING": -0.15,
        "FAILED": -0.28,
        "NEW_CYCLE": -0.08,
    }
    score += health_delta.get(health, 0.0)
    score += state_delta.get(thesis_state.upper(), 0.0)
    if micro.get("improving"):
        score += 0.15
    if micro.get("book_support"):
        score += 0.08
    if micro.get("deteriorating"):
        score -= 0.22
    elif micro.get("book_failure"):
        score -= 0.10
    if market.get("constructive"):
        score += 0.05
    if current > 0:
        score += min(0.10, current * 5.0)
    if mfe >= 0.006:
        score += 0.05
    return _clamp(score)


def _probabilities(
    *,
    current: float,
    mfe: float,
    mae: float,
    target: float,
    recovery_ratio: float,
    structural: float,
    micro: Mapping[str, Any],
    market: Mapping[str, Any],
    age_sec: float,
    config: Mapping[str, Any],
) -> Dict[str, float]:
    target_progress = _clamp(max(0.0, mfe) / max(target, 1e-9))
    current_progress = _clamp(max(0.0, current) / max(target, 1e-9))
    time_ref = max(1.0, _f(config.get("normal_horizon_sec"), 10 * 3600.0))
    time_decay = _clamp(age_sec / time_ref)

    target_probability = (
        0.18
        + 0.30 * structural
        + 0.23 * target_progress
        + 0.10 * current_progress
        + (0.08 if micro.get("improving") else 0.0)
        + (0.05 if market.get("constructive") else 0.0)
        - 0.14 * time_decay
        - (0.08 if micro.get("deteriorating") else 0.0)
    )
    recovery_probability = (
        0.18
        + 0.28 * structural
        + 0.28 * recovery_ratio
        + (0.12 if micro.get("improving") else 0.0)
        + (0.08 if market.get("shock") else 0.0)
        - (0.10 if micro.get("deteriorating") else 0.0)
    )
    if current >= 0:
        recovery_probability = max(recovery_probability, 0.75)
    return {
        "target_probability": _clamp(target_probability, 0.02, 0.92),
        "recovery_probability": _clamp(recovery_probability, 0.02, 0.95),
    }


def _recommended_horizon(
    age_sec: float,
    structural: float,
    recovery_probability: float,
    market: Mapping[str, Any],
    current: float,
    config: Mapping[str, Any],
) -> float:
    base = _f(config.get("base_hold_sec"), 4 * 3600.0)
    normal = _f(config.get("normal_horizon_sec"), 10 * 3600.0)
    extended = _f(config.get("extended_horizon_sec"), 16 * 3600.0)
    exceptional = _f(config.get("exceptional_horizon_sec"), 25 * 3600.0)

    horizon = max(base, normal)
    if market.get("shock") and structural >= 0.35 and recovery_probability >= 0.45:
        horizon = extended
    elif structural >= 0.62 and recovery_probability >= 0.58:
        horizon = max(normal, extended if current < 0 else normal)

    if (
        market.get("shock")
        and structural >= 0.48
        and recovery_probability >= 0.58
        and age_sec >= extended * 0.80
        and current > _f(config.get("exceptional_max_loss_pct"), -0.025)
    ):
        horizon = exceptional
    return horizon


def evaluate_adaptive_hold(
    trade: Mapping[str, Any],
    live_profile: Mapping[str, Any],
    market_context: Mapping[str, Any],
    capital_competition: Mapping[str, Any],
    config: Mapping[str, Any],
) -> Dict[str, Any]:
    """Return the adaptive hold/exit recommendation for one active position."""
    if not bool(config.get("enabled", True)):
        return {
            "enabled": False,
            "state": STATE_NORMAL_HOLD,
            "action": ACTION_HOLD,
            "reason_codes": ["adaptive_hold_disabled"],
        }

    age = max(0.0, _f(trade.get("age_sec"), 0.0))
    current = _f(trade.get("unrealized_pct"), 0.0)
    mfe = _f(trade.get("max_unrealized_pct"), current)
    mae = _f(trade.get("min_unrealized_pct"), current)
    target = max(1e-6, _f(config.get("target_pct"), 0.012))
    emergency = min(-1e-6, _f(config.get("emergency_stop_pct"), -0.04))
    health = str(trade.get("thesis_health") or "unknown").lower()
    thesis_state_raw = str(trade.get("thesis_progress_state") or "unknown")
    thesis_state = _normalize_thesis_state(thesis_state_raw)

    initial = _f(config.get("initial_discovery_sec"), 3600.0)
    strategic_min = _f(config.get("strategic_min_hold_sec"), 2 * 3600.0)
    base_hold = _f(config.get("base_hold_sec"), 4 * 3600.0)
    normal_horizon = _f(config.get("normal_horizon_sec"), 10 * 3600.0)
    extended_horizon = _f(config.get("extended_horizon_sec"), 16 * 3600.0)
    exceptional_horizon = _f(config.get("exceptional_horizon_sec"), 25 * 3600.0)

    market = _market_profile(market_context)
    micro = _microstructure_profile(live_profile)
    recovery_ratio = _recovery_ratio(current, mae)
    structural = _structural_score(health, thesis_state, micro, market, current, mfe)
    probabilities = _probabilities(
        current=current,
        mfe=mfe,
        mae=mae,
        target=target,
        recovery_ratio=recovery_ratio,
        structural=structural,
        micro=micro,
        market=market,
        age_sec=age,
        config=config,
    )
    target_probability = probabilities["target_probability"]
    recovery_probability = probabilities["recovery_probability"]
    horizon = _recommended_horizon(age, structural, recovery_probability, market, current, config)

    reasons: List[str] = []
    exit_reasons: List[str] = []
    state = STATE_NORMAL_HOLD
    action = ACTION_HOLD

    # The normal TP/profit-runner remains authoritative near/above the target.
    if age < exceptional_horizon and current > emergency and (
        current >= target * _f(config.get("target_managed_threshold_ratio"), 0.82) or mfe >= target
    ):
        state = STATE_TARGET_MANAGED
        reasons.append("target_zone_managed_by_profit_protection")
        return {
            "enabled": True,
            "state": state,
            "action": action,
            "recommended_horizon_sec": horizon,
            "target_probability": target_probability,
            "recovery_probability": recovery_probability,
            "structural_health": structural,
            "recovery_ratio": recovery_ratio,
            "thesis_state_raw": thesis_state_raw,
            "thesis_state_normalized": thesis_state,
            "entry_drawdown_risk": str(trade.get("entry_drawdown_risk") or "unknown").lower(),
            "strategic_base_hold_sec": base_hold,
            "pre_base_exit_suppressed": False,
            "market_attribution": "market_shock" if market["shock"] else market["heat"],
            "reason_codes": reasons,
            "exit_reason_codes": [],
            "microstructure": micro,
            "market": market,
        }

    severe_micro_failure = bool(micro["deteriorating"] and not micro["book_support"])
    thesis_failed = health == "failed" or thesis_state == "FAILED"
    thesis_degraded = health in {"degraded", "failed"} or thesis_state in {"DEGRADING", "FAILED", "NEW_CYCLE"}
    # A broad market shock explains part of the adverse move, but it must not
    # become a blanket exemption from thesis failure. Patience is justified only
    # while the position itself still shows recovery-capable structure.
    market_recovery_supported = bool(
        (market["shock"] or market["cold"])
        and structural >= _f(config.get("market_shock_min_structural_health"), 0.42)
        and recovery_probability >= _f(config.get("market_shock_min_recovery_probability"), 0.50)
        and (micro["improving"] or micro["book_support"])
        and not micro["deteriorating"]
    )
    market_responsible = market_recovery_supported

    # The independent emergency boundary is the only loss exit before the
    # four-hour strategic floor. A noisy tape/thesis classifier must not shorten
    # the explicitly configured base hold as happened on UNI in the live audit.
    early_structural_exit = bool(
        age >= _f(config.get("early_structural_exit_min_age_sec"), 30 * 60.0)
        and age >= base_hold
        and current <= _f(config.get("early_structural_exit_loss_pct"), -0.022)
        and mfe <= _f(config.get("early_structural_exit_max_mfe_pct"), 0.0025)
        and thesis_failed
        and severe_micro_failure
        and not market_responsible
    )
    if early_structural_exit:
        state = STATE_EXIT
        action = ACTION_EXIT
        exit_reasons.append("early_multi_factor_structural_invalidation")

    if action == ACTION_HOLD and age < initial:
        state = STATE_INITIAL_DISCOVERY
        reasons.append("initial_discovery_no_strategic_exit")
    elif action == ACTION_HOLD and age < strategic_min:
        state = STATE_NORMAL_HOLD
        reasons.append("strategic_min_hold_not_reached")
    elif action == ACTION_HOLD and age < base_hold:
        state = STATE_RECOVERY_HOLD if current < 0 or thesis_degraded else STATE_NORMAL_HOLD
        reasons.append("base_hold_window_active")

    # Recovery exit: after a meaningful drawdown the system may accept returned
    # capital near break-even/profit rather than insisting on +1.2% indefinitely.
    recovery_exit_min_age = max(base_hold, _f(config.get("recovery_exit_min_age_sec"), base_hold))
    recovery_exit_floor = _f(config.get("recovery_exit_near_breakeven_pct"), -0.0015)
    recovery_exit_target_prob = _f(config.get("recovery_exit_max_target_probability"), 0.44)
    recovery_exit_recovered = _f(config.get("recovery_exit_min_recovery_ratio"), 0.68)
    recovery_exit_min_mae = _f(config.get("recovery_exit_min_prior_drawdown_pct"), -0.008)
    near_target_mfe = _f(config.get("near_target_mfe_pct"), 0.0085)
    near_target_giveback = _f(config.get("near_target_giveback_pct"), 0.0045)

    recovered_capital_base = bool(
        # Before the normal horizon, the authoritative +1.2% LIMIT/OCO owns a
        # recovery. Accepting merely returned capital too early recreated the
        # same asymmetric payoff that the adaptive hold was meant to repair.
        age >= max(recovery_exit_min_age, normal_horizon)
        and mae <= recovery_exit_min_mae
        and recovery_ratio >= recovery_exit_recovered
        and current >= recovery_exit_floor
        and target_probability <= recovery_exit_target_prob
    )
    near_target_decay = bool(
        age >= recovery_exit_min_age
        and mfe >= near_target_mfe
        and (mfe - current) >= near_target_giveback
        and current >= _f(config.get("near_target_exit_min_current_pct"), 0.0010)
        and target_probability <= _f(config.get("near_target_exit_max_target_probability"), 0.52)
    )

    # V8.23.18 RECOVERY_CAPTURE: do not sell simply because a recovery threshold
    # has been crossed while the recovery leg itself is still accelerating.
    capture_enabled = bool(config.get("recovery_capture_enabled", True))
    velocity_1m = _f(trade.get("recovery_velocity_1m_pct"), 0.0)
    velocity_3m = _f(trade.get("recovery_velocity_3m_pct"), 0.0)
    velocity_5m = _f(trade.get("recovery_velocity_5m_pct"), 0.0)
    velocity_samples = int(_f(trade.get("recovery_velocity_sample_count"), 0.0))
    capture_active_before = bool(trade.get("adaptive_recovery_capture_active", False))
    now_ts = _f(trade.get("now_ts"), age)
    capture_started_ts = _f(trade.get("adaptive_recovery_capture_started_ts"), 0.0)
    capture_peak_before = _f(trade.get("adaptive_recovery_capture_peak_pct"), current)
    capture_floor_before = _f(trade.get("adaptive_recovery_capture_floor_pct"), current)
    capture_min_v3 = _f(config.get("recovery_capture_min_velocity_3m_pct"), 0.0005)
    capture_min_v5 = _f(config.get("recovery_capture_min_velocity_5m_pct"), 0.0008)
    capture_max_neg_v1 = _f(config.get("recovery_capture_max_negative_velocity_1m_pct"), -0.00035)
    capture_gap = max(1e-6, _f(config.get("recovery_capture_trailing_gap_pct"), 0.0015))
    capture_max_sec = max(60.0, _f(config.get("recovery_capture_max_sec"), 1800.0))
    recovery_accelerating = bool(
        velocity_samples >= 3
        and velocity_3m >= capture_min_v3
        and velocity_5m >= capture_min_v5
        and velocity_1m >= capture_max_neg_v1
    )
    capture_active = capture_active_before
    capture_started_out = capture_started_ts
    capture_peak = max(current, capture_peak_before if capture_active_before else current)
    capture_floor = max(capture_floor_before if capture_active_before else current - capture_gap, capture_peak - capture_gap)
    capture_age = max(0.0, now_ts - capture_started_ts) if capture_started_ts > 0 else 0.0
    capture_holding = False

    if action == ACTION_HOLD and capture_enabled and capture_active_before:
        capture_holding = True
        state = STATE_RECOVERY_CAPTURE
        reasons.append("recovery_capture_active")
        if age >= base_hold and current <= capture_floor and current < capture_peak - 1e-12:
            action = ACTION_EXIT
            state = STATE_RECOVERY_EXIT
            capture_holding = False
            capture_active = False
            exit_reasons.append("recovery_capture_trailing_floor_breached")
        elif age >= base_hold and capture_age >= capture_max_sec and not recovery_accelerating:
            action = ACTION_EXIT
            state = STATE_RECOVERY_EXIT
            capture_holding = False
            capture_active = False
            exit_reasons.append("recovery_capture_window_expired")
    elif action == ACTION_HOLD and capture_enabled and recovered_capital_base and recovery_accelerating:
        capture_active = True
        capture_holding = True
        state = STATE_RECOVERY_CAPTURE
        capture_started_out = now_ts
        capture_peak = current
        capture_floor = current - capture_gap
        reasons.append("recovered_capital_accelerating_capture_armed")
    elif action == ACTION_HOLD and (recovered_capital_base or near_target_decay):
        # Ordinary recovery exit remains available when the recovery leg is not
        # accelerating enough to justify capture.
        if not micro["improving"] or near_target_decay:
            state = STATE_RECOVERY_EXIT
            action = ACTION_EXIT
            if recovered_capital_base:
                exit_reasons.append("recovered_capital_window_target_probability_degraded")
            if near_target_decay:
                exit_reasons.append("near_target_recovery_profit_release")

    # A partial-MFE failure is strategic, not an emergency. It can therefore act
    # only after the normal 10-hour horizon; the +1.2% LIMIT/OCO and the -4%
    # emergency boundary remain authoritative before then.
    partial_mfe_failure = bool(
        bool(config.get("partial_mfe_failure_exit_enabled", True))
        and age >= max(normal_horizon, _f(config.get("partial_mfe_failure_min_age_sec"), normal_horizon))
        and mfe >= _f(config.get("partial_mfe_failure_min_mfe_pct"), 0.0045)
        and (mfe - current) >= _f(config.get("partial_mfe_failure_min_giveback_pct"), 0.0100)
        and current <= _f(config.get("partial_mfe_failure_max_current_pct"), -0.0050)
        and thesis_degraded
        and structural <= _f(config.get("partial_mfe_failure_max_structural_health"), 0.45)
        and target_probability <= _f(config.get("partial_mfe_failure_max_target_probability"), 0.48)
        and recovery_probability <= _f(config.get("partial_mfe_failure_max_recovery_probability"), 0.48)
        and not micro["improving"]
        and not micro["book_support"]
        and not recovery_accelerating
        and not market_responsible
    )
    no_followthrough_failure = bool(
        bool(config.get("no_followthrough_exit_enabled", True))
        and age >= max(base_hold, _f(config.get("no_followthrough_min_age_sec"), base_hold))
        and mfe <= _f(config.get("no_followthrough_max_mfe_pct"), 0.0025)
        and current <= _f(config.get("no_followthrough_max_current_pct"), -0.0150)
        and thesis_failed
        and structural <= _f(config.get("no_followthrough_max_structural_health"), 0.30)
        and target_probability <= _f(config.get("no_followthrough_max_target_probability"), 0.34)
        and recovery_probability <= _f(config.get("no_followthrough_max_recovery_probability"), 0.40)
        and not micro["improving"]
        and not micro["book_support"]
        and not recovery_accelerating
        and not market_responsible
    )
    if action == ACTION_HOLD and not capture_holding and (partial_mfe_failure or no_followthrough_failure):
        state = STATE_EXIT
        action = ACTION_EXIT
        if partial_mfe_failure:
            exit_reasons.append("partial_mfe_failed_continuation_after_strategic_window")
        if no_followthrough_failure:
            exit_reasons.append("confirmed_no_followthrough_after_discovery_window")

    # After the base four-hour window, thesis failure can become a strategic exit,
    # but only when recovery/market evidence no longer justifies patience.
    post_base_failure = bool(
        age >= base_hold
        and current <= _f(config.get("post_base_failure_current_loss_pct"), -0.0250)
        and mfe <= _f(config.get("post_base_failure_max_mfe_pct"), 0.0040)
        and thesis_failed
        and severe_micro_failure
        and structural <= _f(config.get("post_base_failure_max_structural_health"), 0.22)
        and recovery_probability <= _f(config.get("post_base_failure_max_recovery_probability"), 0.30)
        and not market_responsible
    )
    alternative_actionable = bool(capital_competition.get("actionable", False))
    opportunity_exit = bool(
        age >= base_hold
        and alternative_actionable
        and current <= _f(config.get("opportunity_exit_max_current_pct"), -0.0025)
        and structural <= _f(config.get("opportunity_exit_max_structural_health"), 0.42)
        and recovery_probability <= _f(config.get("opportunity_exit_max_recovery_probability"), 0.46)
    )
    if action == ACTION_HOLD and not capture_holding and (post_base_failure or opportunity_exit):
        state = STATE_EXIT
        action = ACTION_EXIT
        if post_base_failure:
            exit_reasons.append("adaptive_thesis_exhausted_after_base_hold")
        if opportunity_exit:
            exit_reasons.append("net_superior_executable_alternative_after_base_hold")

    # Final hierarchy invariant: no adaptive/non-target loss exit may escape
    # before the four-hour floor. The emergency check below intentionally
    # overrides this suppression.
    pre_base_exit_suppressed = bool(age < base_hold and action == ACTION_EXIT and current > emergency)
    if pre_base_exit_suppressed:
        action = ACTION_HOLD
        state = STATE_RECOVERY_HOLD if current < 0 or thesis_degraded else STATE_NORMAL_HOLD
        exit_reasons = []
        reasons.append("strategic_base_hold_suppressed_non_emergency_exit")

    # Time horizons are dynamic.  Ten hours is normal, 16h is available for a
    # healthy/recovering trade, and 25h only for exceptional market displacement.
    if action == ACTION_HOLD and not capture_holding:
        if age < base_hold:
            pass
        elif age < normal_horizon:
            state = STATE_RECOVERY_HOLD if current < 0 else STATE_NORMAL_HOLD
            reasons.append("adaptive_hold_inside_normal_horizon")
        elif age < extended_horizon:
            if horizon >= extended_horizon and recovery_probability >= 0.45 and structural >= 0.34:
                state = STATE_EXTENDED_HOLD
                reasons.append("extended_hold_supported_by_recovery_or_market_context")
            else:
                state = STATE_EXIT
                action = ACTION_EXIT
                exit_reasons.append("normal_horizon_expired_without_extension_evidence")
        elif age < exceptional_horizon:
            if horizon >= exceptional_horizon and market["shock"] and recovery_probability >= 0.56 and structural >= 0.46:
                state = STATE_EXCEPTIONAL_RECOVERY
                reasons.append("exceptional_market_shock_recovery_hold")
            else:
                state = STATE_EXIT
                action = ACTION_EXIT
                exit_reasons.append("extended_horizon_expired")
        else:
            state = STATE_EXIT
            action = ACTION_EXIT
            exit_reasons.append("absolute_adaptive_hold_horizon_expired")

    # Absolute exposure is independent of the reason that first selected EXIT.
    if age >= exceptional_horizon and "absolute_adaptive_hold_horizon_expired" not in exit_reasons:
        state = STATE_EXIT
        action = ACTION_EXIT
        capture_holding = False
        capture_active = False
        exit_reasons.append("absolute_adaptive_hold_horizon_expired")

    # A strategic loss sale needs independent, currently observable evidence.
    # Missing tape/depth is uncertainty, not selling pressure, and the passage
    # of 10/16 hours alone is never a thesis failure.  The emergency boundary
    # and the absolute exposure cap remain independent safety invariants.
    loss_exit_evidence: List[str] = []
    if thesis_failed or thesis_degraded:
        loss_exit_evidence.append("thesis_failure_or_degradation")
    if current <= _f(config.get("loss_exit_adverse_price_pct"), -0.015) or (
        mfe - current >= _f(config.get("loss_exit_giveback_pct"), 0.010)
    ):
        loss_exit_evidence.append("adverse_price_path")
    if micro.get("tape_available") and micro.get("fresh_selling"):
        loss_exit_evidence.append("fresh_tape_selling")
    if micro.get("depth_available") and micro.get("book_failure"):
        loss_exit_evidence.append("fresh_depth_failure")
    stalled_recovery = bool(
        velocity_samples >= 3
        and velocity_1m <= _f(config.get("loss_exit_max_velocity_1m_pct"), 0.0)
        and velocity_3m <= _f(config.get("loss_exit_max_velocity_3m_pct"), 0.0)
        and velocity_5m <= _f(config.get("loss_exit_max_velocity_5m_pct"), 0.0)
    )
    if stalled_recovery:
        loss_exit_evidence.append("stalled_recovery_path")
    if alternative_actionable:
        loss_exit_evidence.append("net_superior_executable_alternative")
    minimum_loss_exit_evidence = max(3, int(_f(config.get("loss_exit_min_evidence_dimensions"), 3.0)))
    # A weak book must not overrule simultaneous buyer dominance on the tape.
    # This exact conflict occurred in the audited SOL loss: depth was adverse,
    # while 3s/10s taker flow was buying.  Treat the dimensions as contradictory
    # until tape confirms selling or the fresh-buying impulse disappears.
    contradictory_fresh_buying = bool(micro.get("fresh_buying") and not micro.get("fresh_selling"))
    live_loss_evidence = bool(
        "fresh_tape_selling" in loss_exit_evidence
        or (
            "fresh_depth_failure" in loss_exit_evidence
            and not contradictory_fresh_buying
        )
    )
    bypass_evidence_gate = bool(
        current <= emergency
        or "absolute_adaptive_hold_horizon_expired" in exit_reasons
        or "recovery_capture_trailing_floor_breached" in exit_reasons
        or "recovery_capture_window_expired" in exit_reasons
    )
    suppressed_exit_reasons: List[str] = []
    if (
        action == ACTION_EXIT
        and current < 0
        and not bypass_evidence_gate
        and (len(set(loss_exit_evidence)) < minimum_loss_exit_evidence or not live_loss_evidence)
    ):
        suppressed_exit_reasons = list(exit_reasons)
        exit_reasons = []
        action = ACTION_HOLD
        state = STATE_EXTENDED_HOLD if age >= normal_horizon else STATE_RECOVERY_HOLD
        reasons.append("loss_exit_suppressed_insufficient_independent_evidence")
        if not live_loss_evidence:
            reasons.append("loss_exit_requires_fresh_tape_or_depth_failure")
        if contradictory_fresh_buying:
            reasons.append("loss_exit_suppressed_conflicting_fresh_buying")

    # Safety invariant: the adaptive engine never asks to continue past the
    # emergency loss threshold.  The orchestrator's independent emergency stop
    # executes before this recommendation, but the profile remains honest.
    if current <= emergency:
        state = STATE_EXIT
        action = ACTION_EXIT
        if "emergency_stop_threshold_reached" not in exit_reasons:
            exit_reasons.append("emergency_stop_threshold_reached")

    return {
        "enabled": True,
        "state": state,
        "action": action,
        "age_sec": age,
        "recommended_horizon_sec": min(exceptional_horizon, horizon),
        "target_pct": target,
        "current_unrealized_pct": current,
        "max_unrealized_pct": mfe,
        "min_unrealized_pct": mae,
        "target_probability": target_probability,
        "recovery_probability": recovery_probability,
        "structural_health": structural,
        "thesis_state_raw": thesis_state_raw,
        "thesis_state_normalized": thesis_state,
        "entry_drawdown_risk": str(trade.get("entry_drawdown_risk") or "unknown").lower(),
        "strategic_base_hold_sec": base_hold,
        "pre_base_exit_suppressed": pre_base_exit_suppressed,
        "recovery_ratio": recovery_ratio,
        "market_attribution": "market_shock" if market["shock"] else ("market_cold" if market["cold"] else market["heat"]),
        "market_responsible": market_responsible,
        "market_recovery_supported": market_recovery_supported,
        "reason_codes": reasons,
        "exit_reason_codes": exit_reasons,
        "suppressed_exit_reason_codes": suppressed_exit_reasons,
        "loss_exit_evidence": loss_exit_evidence,
        "loss_exit_evidence_count": len(set(loss_exit_evidence)),
        "loss_exit_min_evidence_dimensions": minimum_loss_exit_evidence,
        "loss_exit_live_evidence_confirmed": live_loss_evidence,
        "loss_exit_conflicting_fresh_buying": contradictory_fresh_buying,
        "loss_exit_evidence_gate_bypassed": bypass_evidence_gate,
        "microstructure": micro,
        "market": market,
        "capital_competition_actionable": alternative_actionable,
        "recovery_velocity_1m_pct": velocity_1m,
        "recovery_velocity_3m_pct": velocity_3m,
        "recovery_velocity_5m_pct": velocity_5m,
        "recovery_velocity_sample_count": velocity_samples,
        "recovery_accelerating": recovery_accelerating,
        "recovery_capture_active": capture_active,
        "recovery_capture_started_age_sec": capture_started_out,
        "recovery_capture_peak_pct": capture_peak,
        "recovery_capture_floor_pct": capture_floor,
        "legacy_post_buy_signals_are_advisory": True,
    }
