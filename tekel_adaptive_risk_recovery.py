#!/usr/bin/env python3
"""Adaptive post-loss and drawdown recovery policy for TEKEL.

The module is intentionally pure: it never touches Binance, persistence or global
runtime state.  It classifies market stress, derives a bounded recovery posture
from realised outcomes/equity and evaluates *temporary* premium-entry evidence.
A normal loss must never become a blanket trading ban.
"""
from __future__ import annotations

from typing import Any, Dict, Mapping, Sequence
import math
import time

from tekel_unified_decision import (
    PATH_DELAYED,
    PATH_DIRECT,
    PATH_RETEST,
    normalize_trade_path_classification,
)


def _f(value: Any, default: float = 0.0) -> float:
    try:
        out = float(value)
    except (TypeError, ValueError):
        return default
    return out if math.isfinite(out) else default


def _i(value: Any, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _b(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    return str(value or "").strip().lower() in {"1", "true", "yes", "on"}


def _m(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def classify_market_stress(
    market_context: Mapping[str, Any],
    *,
    now_ts: float | None = None,
    max_age_sec: float = 420.0,
    require_live_authority: bool = True,
) -> Dict[str, Any]:
    """Classify actionable market stress without treating low breadth as a crash.

    The distinction matters after a loss: a flat/selective market should tighten
    selection, while a broad sell-off/high-dispersion tape deserves a longer
    defensive window. Missing/stale context is explicit rather than guessed.
    """
    now = time.time() if now_ts is None else float(now_ts)
    ts = _f(market_context.get("ts"), 0.0)
    age = max(0.0, now - ts) if ts > 0 else float("inf")
    pairs = max(1, _i(market_context.get("pairs_seen"), 0))
    p30 = _f(market_context.get("positive_30m_ratio"), 0.0)
    p1h = _f(market_context.get("positive_1h_ratio"), 0.0)
    strong30 = _f(market_context.get("strong_30m_ratio"), 0.0)
    weak30 = _f(
        market_context.get("weak_30m_ratio"),
        _i(market_context.get("weak_30m_count"), 0) / pairs,
    )
    weak1h = _f(
        market_context.get("weak_1h_ratio"),
        _i(market_context.get("weak_1h_count"), 0) / pairs,
    )
    neg30 = _f(
        market_context.get("negative_30m_ratio"),
        _i(market_context.get("negative_30m_count"), 0) / pairs,
    )
    dispersion30 = _f(market_context.get("dispersion_30m_pct"), 0.0)
    dispersion1h = _f(market_context.get("dispersion_1h_pct"), 0.0)
    actionable = _f(market_context.get("actionable_movement_ratio"), 0.0)
    heat = str(market_context.get("market_heat") or "unknown")

    reasons: list[str] = []
    explicit_coverage = "rolling_coverage_sufficient" in market_context
    coverage_valid = _b(market_context.get("rolling_coverage_sufficient")) if explicit_coverage else True
    authority_basis = str(market_context.get("live_authority_basis") or "")
    declared_state = str(market_context.get("market_stress_state") or "")
    authority_invalid = bool(
        require_live_authority
        and (
            (explicit_coverage and not coverage_valid)
            or authority_basis.startswith("insufficient_")
            or declared_state == "UNKNOWN_STALE"
        )
    )
    if authority_invalid:
        state = "UNKNOWN_STALE"
        severity = 2
        reasons.append("market_context_live_authority_invalid")
    elif ts <= 0 or age > max_age_sec:
        state = "UNKNOWN_STALE"
        severity = 2
        reasons.append("market_context_missing_or_stale")
    # The TEKEL universe is deliberately broad.  In the audited runtime its
    # positive breadth normally lived in the 1%-26% band, so the former 50%
    # constructive / 25% cold thresholds classified 98.6% of fresh samples as
    # COLD_SELECTIVE and therefore carried almost no information.  These bands
    # use both ordinary breadth and the genuinely weak/strong tails instead.
    elif weak30 >= 0.08 or weak1h >= 0.12 or (
        neg30 >= 0.20 and weak30 >= 0.03 and p30 <= 0.06
    ):
        state = "BROAD_SELL_OFF"
        severity = 4
        reasons.append("broad_downside_participation")
    elif dispersion30 >= 0.007 and strong30 >= 0.05 and weak30 >= 0.03:
        state = "CHAOTIC_ROTATION"
        severity = 4
        reasons.append("high_cross_section_dispersion_with_both_tails")
    elif (
        (p30 <= 0.055 and p1h <= 0.075 and actionable <= 0.05)
        or (heat == "cold_or_distribution" and p30 <= 0.10 and p1h <= 0.10)
    ):
        state = "COLD_SELECTIVE"
        severity = 2
        reasons.append("breadth_thin_but_not_broad_selloff")
    elif (
        (p30 >= 0.14 and p1h >= 0.10 and neg30 <= 0.12)
        or (actionable >= 0.12 and p30 >= 0.10 and neg30 <= 0.12)
        or (heat == "hot_rotation" and weak30 < 0.04 and weak1h < 0.08)
    ):
        state = "CONSTRUCTIVE"
        severity = 0
        reasons.append("breadth_constructive")
    else:
        state = "MIXED_ROTATION"
        severity = 1
        reasons.append("mixed_cross_section")

    return {
        "state": state,
        "severity": severity,
        "reasons": reasons,
        "fresh": bool(ts > 0 and age <= max_age_sec),
        "age_sec": None if not math.isfinite(age) else round(age, 3),
        "positive_30m_ratio": round(p30, 6),
        "positive_1h_ratio": round(p1h, 6),
        "negative_30m_ratio": round(neg30, 6),
        "weak_30m_ratio": round(weak30, 6),
        "weak_1h_ratio": round(weak1h, 6),
        "strong_30m_ratio": round(strong30, 6),
        "dispersion_30m_pct": round(dispersion30, 6),
        "dispersion_1h_pct": round(dispersion1h, 6),
        "actionable_movement_ratio": round(actionable, 6),
        "market_heat": heat,
        "authority_valid": bool(not authority_invalid and ts > 0 and age <= max_age_sec),
        "authority_reason": "live_authority_valid" if (not authority_invalid and ts > 0 and age <= max_age_sec) else reasons[0],
        "coverage_sufficient": coverage_valid,
        "live_authority_basis": authority_basis or "legacy_or_unspecified_context",
    }


def market_regime_entry_requirements(
    market_state: str,
    market_heat: str,
    entry_drawdown_risk: str,
    config: Mapping[str, Any] | None = None,
) -> Dict[str, Any]:
    """Numerical floors shared by the real gate and its feasibility telemetry.

    These are the existing V43.7 formulas, extracted without changing values or
    comparison precision.  Meeting these floors is necessary, never sufficient
    for an entry: context authority, path structure and live confirmation are
    still checked by ``evaluate_market_regime_entry``.
    """
    cfg = dict(config or {})
    minimum_edge = max(0.0, _f(cfg.get("minimum_net_edge_pct"), 0.0006))
    drawdown_risk = str(entry_drawdown_risk or "low").strip().lower()
    if drawdown_risk not in {"low", "moderate", "high", "severe"}:
        drawdown_risk = "moderate"
    risk_premiums = {
        "low": max(0.0, _f(cfg.get("low_risk_edge_premium_pct"), 0.0)),
        "moderate": max(0.0, _f(cfg.get("moderate_risk_edge_premium_pct"), 0.0004)),
        "high": max(0.0, _f(cfg.get("high_risk_edge_premium_pct"), 0.0008)),
        "severe": max(0.0, _f(cfg.get("severe_risk_edge_premium_pct"), 0.0012)),
    }
    state = str(market_state or "UNKNOWN_STALE")
    heat = str(market_heat or "unknown").lower()
    required_edge = minimum_edge
    required_probability = 0.0
    if state == "UNKNOWN_STALE":
        # The real gate stops at missing/stale authority before heat branches.
        pass
    elif state == "BROAD_SELL_OFF":
        required_edge = max(minimum_edge * 2.0, 0.0012)
        required_probability = 0.58
    elif state == "CHAOTIC_ROTATION":
        required_edge = max(minimum_edge * 1.5, 0.0009)
        required_probability = 0.56
    elif state == "COLD_SELECTIVE":
        required_probability = 0.54
    elif heat == "hot_rotation":
        required_edge = max(minimum_edge * 1.25, 0.00075)
        required_probability = 0.54
    premium = risk_premiums[drawdown_risk]
    required_edge = max(required_edge, minimum_edge + premium)
    return {
        "minimum_net_edge_pct": minimum_edge,
        "entry_drawdown_risk": drawdown_risk,
        "entry_drawdown_edge_premium_pct": premium,
        "required_net_edge_pct": required_edge,
        "required_probability": required_probability,
    }


def evaluate_market_regime_entry(
    candidate: Mapping[str, Any],
    market_context: Mapping[str, Any],
    *,
    now_ts: float | None = None,
    config: Mapping[str, Any] | None = None,
) -> Dict[str, Any]:
    """Apply a non-compensatory market-regime gate to an otherwise valid entry.

    Market breadth is not used as a blanket trading switch.  Constructive and
    ordinary mixed rotation retain the canonical strategy.  Cold, broad-selloff,
    chaotic and hot-short-covering tapes require progressively stronger
    *individual* evidence.  In particular, a few seconds of bullish tape cannot
    manufacture positive expectancy or justify a stale peak chase.
    """
    cfg = dict(config or {})
    enabled = _b(cfg.get("enabled", True))
    now = time.time() if now_ts is None else float(now_ts)
    market = classify_market_stress(
        market_context,
        now_ts=now,
        max_age_sec=max(30.0, _f(cfg.get("market_context_max_age_sec"), 420.0)),
    )
    if not enabled:
        return {
            "enabled": False,
            "blocked": False,
            "reasons": ["market_regime_entry_guard_disabled"],
            "market": market,
        }

    path = _m(candidate.get("trade_path_profile"))
    expectancy = _m(candidate.get("net_expectancy_profile"))
    instant = _m(candidate.get("instant_execution_profile"))
    lifecycle = _m(candidate.get("lifecycle_gate_profile"))
    tape = _m(instant.get("tape_profile"))
    depth = _m(instant.get("depth_profile"))
    entry_drawdown = _m(candidate.get("entry_drawdown_profile"))

    classification_input = str(path.get("classification") or "UNKNOWN").upper()
    classification = normalize_trade_path_classification(classification_input)
    directness = _f(path.get("directness_score"), 0.0)
    shakeout = _f(path.get("shakeout_risk_score"), 100.0)
    distribution = _f(path.get("distribution_risk_score"), 100.0)
    edge = _f(expectancy.get("net_expectancy_pct"), -1.0)
    edge_ceiling = _f(expectancy.get("net_edge_upper_bound_at_current_cost_pct"), float("inf"))
    probability = _f(expectancy.get("probability_tp_before_invalidation"), 0.0)
    signal_age = _f(candidate.get("signal_age_sec"), _f(instant.get("slow_signal_age_sec"), 999999.0))
    at_peak = bool(
        path.get("at_local_peak", False)
        or lifecycle.get("at_local_peak", False)
        or instant.get("at_local_peak", False)
    )
    micro_retest = _b(instant.get("micro_retest_confirmed"))
    tape_buy_ratio = _f(
        instant.get("tape_buy_ratio_10s"),
        _f(tape.get("taker_buy_ratio_10s"), 0.0),
    )
    tape_buy_ratio_30s = _f(
        instant.get("tape_buy_ratio_30s"),
        _f(tape.get("taker_buy_ratio_30s"), 0.0),
    )
    tape_trades_30s = _i(
        instant.get("tape_trades_30s"),
        _i(tape.get("tape_trades_30s"), 0),
    )
    tape_quote_10s = _f(
        instant.get("tape_quote_10s"),
        _f(tape.get("tape_quote_10s"), 0.0),
    )
    tape_quote_30s = _f(
        instant.get("tape_quote_30s"),
        _f(tape.get("tape_quote_30s"), 0.0),
    )
    quote_concentration_10s_vs_30s = (
        tape_quote_10s / tape_quote_30s if tape_quote_30s > 0 else float("inf")
    )
    bid_change_10s = _f(
        instant.get("bid_notional_change_10s"),
        _f(depth.get("bid_notional_change_10s"), 0.0),
    )
    # A classification label is historical context, not proof that the current
    # entry instant actually retested.  Only the live micro trigger may exempt a
    # direct continuation from durability/peak-chase protection.
    controlled_live_retest = bool(micro_retest)
    strong_live = bool(
        str(instant.get("action") or "watch").lower() == "allow"
        and _b(instant.get("tape_available"))
        and _b(instant.get("depth_available"))
        and tape_buy_ratio >= _f(cfg.get("minimum_live_tape_buy_ratio_10s"), 0.60)
        and not _b(instant.get("tape_sell_pressure"))
        and not _b(instant.get("depth_sell_pressure"))
        and not _b(instant.get("depth_fading_now"))
        and (
            micro_retest
            or _b(instant.get("microbook_support"))
            or _b(instant.get("bid_refill_now"))
        )
    )

    trade_symbol = str(candidate.get("trade_symbol") or "").upper()
    base_symbol = str(candidate.get("symbol") or "").upper()
    leaders: set[str] = set()
    for key in ("top_30m", "top_1h"):
        raw_rows = market_context.get(key)
        if not isinstance(raw_rows, list):
            continue
        for row in raw_rows:
            if not isinstance(row, Mapping):
                continue
            leaders.add(str(row.get("trade_symbol") or "").upper())
            leaders.add(str(row.get("symbol") or "").upper())
    relative_leader = bool(
        (trade_symbol and trade_symbol in leaders)
        or (base_symbol and base_symbol in leaders)
    )

    drawdown_risk_input = str(
        entry_drawdown.get("risk")
        or candidate.get("entry_drawdown_risk")
        or "low"
    )
    state = str(market.get("state") or "UNKNOWN_STALE")
    heat = str(market.get("market_heat") or "unknown").lower()
    requirements = market_regime_entry_requirements(state, heat, drawdown_risk_input, cfg)
    drawdown_risk = str(requirements["entry_drawdown_risk"])
    risk_edge_premium = float(requirements["entry_drawdown_edge_premium_pct"])
    controlled_path = classification in {PATH_RETEST, PATH_DELAYED}
    direct_path = classification == PATH_DIRECT
    reasons: list[str] = []
    required_edge = float(requirements["required_net_edge_pct"])
    required_probability = float(requirements["required_probability"])

    shakeout_hard_watch_score = max(0.0, _f(cfg.get("path_shakeout_hard_watch_score"), 20.0))
    if shakeout >= shakeout_hard_watch_score:
        reasons.append("path_shakeout_risk_exceeds_hard_watch_floor")
    if direct_path and at_peak and not micro_retest:
        reasons.append("direct_continuation_at_local_peak_requires_live_micro_retest")

    if not market.get("fresh", False) or state == "UNKNOWN_STALE":
        reasons.append("market_regime_context_missing_or_stale")
    elif state == "BROAD_SELL_OFF":
        if not controlled_path:
            reasons.append("broad_selloff_requires_controlled_retest")
        if not relative_leader:
            reasons.append("broad_selloff_requires_relative_leadership")
        if directness < 82.0 or distribution > 8.0:
            reasons.append("broad_selloff_path_quality_below_premium_floor")
        if not strong_live:
            reasons.append("broad_selloff_live_tape_and_book_not_jointly_confirmed")
    elif state == "CHAOTIC_ROTATION":
        if not strong_live:
            reasons.append("chaotic_rotation_requires_joint_live_confirmation")
        if direct_path and at_peak and not micro_retest:
            reasons.append("chaotic_rotation_blocks_direct_peak_chase")
    elif state == "COLD_SELECTIVE":
        if not relative_leader:
            reasons.append("cold_selective_requires_relative_leadership")
        if not strong_live:
            reasons.append("cold_selective_requires_joint_live_confirmation")
        if direct_path:
            if at_peak:
                reasons.append("cold_selective_blocks_direct_entry_at_local_peak")
            if signal_age > _f(cfg.get("cold_direct_max_signal_age_sec"), 600.0):
                reasons.append("cold_selective_direct_signal_too_old")
            if directness < 85.0 or shakeout > 15.0 or distribution > 8.0:
                reasons.append("cold_selective_direct_path_below_premium_floor")
        elif controlled_path:
            if directness < 72.0 or distribution > 15.0:
                reasons.append("cold_selective_retest_path_below_premium_floor")
        else:
            reasons.append("cold_selective_requires_direct_leader_or_controlled_retest")
    elif heat == "hot_rotation":
        # A broad short-covering burst can make market breadth look constructive
        # while an individual alt is already distributing.  Require real edge,
        # book support and a non-chasing path.
        if not strong_live:
            reasons.append("hot_rotation_requires_joint_live_confirmation")
        if direct_path and at_peak and not micro_retest:
            reasons.append("hot_rotation_blocks_direct_peak_chase")

    # Entry-drawdown risk is non-compensatory. A few seconds of aggressive tape
    # can choose *when* to execute, but may not manufacture the economic edge
    # needed by a moderate/high-risk setup.
    # The shared requirements already applied this risk premium, unchanged.

    # Direct continuation must represent durable participation, not a five- or
    # nine-print terminal burst. Explicit controlled retests remain eligible
    # because they prove structure through a separate path.
    direct_durability_required = bool(direct_path and not controlled_live_retest)
    direct_durability_confirmed = bool(
        not direct_durability_required
        or (
            tape_trades_30s >= max(1, _i(cfg.get("direct_min_tape_trades_30s"), 12))
            and tape_buy_ratio_30s >= _f(cfg.get("direct_min_tape_buy_ratio_30s"), 0.60)
            and quote_concentration_10s_vs_30s <= _f(cfg.get("direct_max_quote_concentration_10s_vs_30s"), 0.85)
            and (
                bid_change_10s >= _f(cfg.get("direct_min_bid_notional_change_10s"), -0.08)
                or _b(instant.get("bid_refill_now"))
            )
        )
    )
    if not direct_durability_confirmed:
        reasons.append("direct_continuation_live_participation_not_durable")

    if edge < required_edge:
        reasons.append("market_regime_net_edge_below_required_floor")
        if edge_ceiling < required_edge:
            reasons.append("configured_payoff_upper_bound_below_market_regime_floor")
    if probability < required_probability:
        reasons.append("market_regime_probability_below_required_floor")

    return {
        "enabled": True,
        "blocked": bool(reasons),
        "blocked_reason": "market_regime_entry_watch" if reasons else "",
        "reasons": reasons or ["market_regime_entry_contract_satisfied"],
        "market": market,
        "market_state": state,
        "market_heat": heat,
        "path_classification": classification,
        "path_classification_input": classification_input,
        "legacy_path_alias_applied": classification_input != classification,
        "directness_score": directness,
        "shakeout_risk_score": shakeout,
        "shakeout_hard_watch_score": shakeout_hard_watch_score,
        "distribution_risk_score": distribution,
        "at_local_peak": at_peak,
        "signal_age_sec": signal_age,
        "net_expectancy_pct": edge,
        "required_net_edge_pct": required_edge,
        "net_edge_upper_bound_at_current_cost_pct": edge_ceiling if math.isfinite(edge_ceiling) else None,
        "entry_drawdown_risk": drawdown_risk,
        "entry_drawdown_edge_premium_pct": risk_edge_premium,
        "probability_tp_before_invalidation": probability,
        "required_probability": required_probability,
        "strong_live_confirmation": strong_live,
        "direct_durability_required": direct_durability_required,
        "direct_durability_confirmed": direct_durability_confirmed,
        "controlled_live_retest": controlled_live_retest,
        "tape_trades_30s": tape_trades_30s,
        "tape_buy_ratio_30s": tape_buy_ratio_30s,
        "tape_quote_concentration_10s_vs_30s": None if not math.isfinite(quote_concentration_10s_vs_30s) else round(quote_concentration_10s_vs_30s, 6),
        "bid_notional_change_10s": bid_change_10s,
        "relative_strength_leader": relative_leader,
        "policy": "market_regime_tightens_entry_quality_independently_of_position_sizing",
    }


def build_adaptive_risk_recovery_profile(
    *,
    recent_results: Sequence[Mapping[str, Any]],
    market_context: Mapping[str, Any],
    last_realized_trade_ts: float,
    last_realized_pnl_pct: float,
    consecutive_losses: int,
    daily_realized_pnl_pct: float,
    daily_losing_trades: int,
    equity_drawdown_pct: float,
    equity_episode_active: bool,
    equity_rearm_count: int = 0,
    now_ts: float | None = None,
    config: Mapping[str, Any] | None = None,
) -> Dict[str, Any]:
    """Return the live risk posture after a loss without blanket deactivation.

    NORMAL       - standard strategy.
    CAUTION      - mild temporary premium-entry requirements.
    DEFENSIVE    - stronger temporary requirements; trades still allowed.
    EQUITY_RECOVERY - persistent mild tightening while account DD remains open.
    HARD_HALT    - reserved for repeated/catastrophic loss combinations.
    """
    cfg = dict(config or {})
    now = time.time() if now_ts is None else float(now_ts)
    market = classify_market_stress(
        market_context,
        now_ts=now,
        max_age_sec=_f(cfg.get("market_context_max_age_sec"), 420.0),
    )
    last_ts = max(0.0, _f(last_realized_trade_ts, 0.0))
    last_pnl = _f(last_realized_pnl_pct, 0.0)
    consecutive = max(0, _i(consecutive_losses, 0))
    daily_pnl = _f(daily_realized_pnl_pct, 0.0)
    daily_losses = max(0, _i(daily_losing_trades, 0))
    dd = _f(equity_drawdown_pct, 0.0)
    age = max(0.0, now - last_ts) if last_ts > 0 else float("inf")

    material_loss = _f(cfg.get("material_loss_pct"), -0.0060)
    large_loss = _f(cfg.get("large_loss_pct"), -0.0180)
    severe_loss = _f(cfg.get("severe_loss_pct"), -0.0350)
    caution_sec = max(60.0, _f(cfg.get("caution_sec"), 30 * 60.0))
    defensive_sec = max(caution_sec, _f(cfg.get("defensive_sec"), 90 * 60.0))
    stressed_sec = max(defensive_sec, _f(cfg.get("stressed_sec"), 2 * 3600.0))

    recent = [row for row in recent_results if isinstance(row, Mapping)]
    rolling_window = max(3, _i(cfg.get("rolling_window"), 8))
    recent = recent[-rolling_window:]
    rolling_net = sum(_f(row.get("pnl_pct"), 0.0) for row in recent)
    rolling_losses = sum(1 for row in recent if _f(row.get("pnl_pct"), 0.0) < 0)

    hard_consecutive = max(2, _i(cfg.get("hard_consecutive_losses"), 3))
    hard_daily = _f(cfg.get("hard_daily_net_pct"), -0.08)
    hard_rolling = _f(cfg.get("hard_rolling_net_pct"), -0.08)
    hard_equity = _f(cfg.get("hard_equity_drawdown_pct"), -0.15)
    hard_min_rolling_samples = max(3, _i(cfg.get("hard_min_rolling_samples"), 4))
    hard_halt_sec = max(15 * 60.0, _f(cfg.get("hard_halt_sec"), 2 * 3600.0))
    # A circuit breaker is a bounded event, not a persistent verdict on the
    # account. Once the last-loss halt window expires, repeated-loss evidence
    # continues to tighten admission through DEFENSIVE/EQUITY_RECOVERY.
    hard_window_active = bool(last_ts > 0 and math.isfinite(age) and age < hard_halt_sec)

    hard_reasons: list[str] = []
    if hard_window_active and consecutive >= hard_consecutive:
        hard_reasons.append("consecutive_loss_circuit_breaker")
    if hard_window_active and daily_pnl <= hard_daily and daily_losses >= 2:
        hard_reasons.append("severe_daily_realized_loss")
    if hard_window_active and len(recent) >= hard_min_rolling_samples and rolling_net <= hard_rolling and rolling_losses >= 3:
        hard_reasons.append("severe_cross_session_rolling_loss")
    if hard_window_active and dd <= hard_equity and (consecutive >= 2 or equity_rearm_count >= 1):
        hard_reasons.append("catastrophic_equity_drawdown_with_repeated_loss")

    reasons: list[str] = []
    recovery_window_sec = 0.0
    state = "NORMAL"
    if hard_reasons:
        state = "HARD_HALT"
        reasons.extend(hard_reasons)
        recovery_window_sec = max(stressed_sec, hard_halt_sec)
    elif last_pnl < 0 and last_ts > 0:
        if last_pnl <= severe_loss or consecutive >= 2:
            state = "DEFENSIVE"
            recovery_window_sec = defensive_sec
            reasons.append("severe_or_repeated_realized_loss")
        elif last_pnl <= large_loss:
            state = "DEFENSIVE"
            recovery_window_sec = max(caution_sec, defensive_sec * 0.67)
            reasons.append("large_realized_loss")
        elif last_pnl <= material_loss:
            state = "CAUTION"
            recovery_window_sec = caution_sec
            reasons.append("material_realized_loss")
        else:
            state = "CAUTION"
            recovery_window_sec = max(10 * 60.0, caution_sec * 0.5)
            reasons.append("small_realized_loss_short_review_window")

        if market["state"] in {"BROAD_SELL_OFF", "CHAOTIC_ROTATION"}:
            state = "DEFENSIVE"
            recovery_window_sec = max(recovery_window_sec, stressed_sec)
            reasons.append("market_stress_extends_defensive_window")
        elif market["state"] in {"COLD_SELECTIVE", "UNKNOWN_STALE"} and state == "CAUTION":
            recovery_window_sec = max(recovery_window_sec, caution_sec)
            reasons.append("thin_or_uncertain_breadth_requires_premium_entries")

        if math.isfinite(age) and age >= recovery_window_sec:
            if equity_episode_active:
                state = "EQUITY_RECOVERY"
                reasons.append("time_window_expired_but_equity_drawdown_episode_open")
            else:
                state = "NORMAL"
                reasons.append("bounded_post_loss_window_expired")
    elif equity_episode_active:
        state = "EQUITY_RECOVERY"
        reasons.append("equity_drawdown_episode_open_without_recent_loss_window")

    if state == "EQUITY_RECOVERY" and market["state"] in {"BROAD_SELL_OFF", "CHAOTIC_ROTATION"}:
        state = "DEFENSIVE"
        reasons.append("equity_recovery_plus_market_stress")

    if state == "NORMAL":
        tier = "normal"
    elif state in {"CAUTION", "EQUITY_RECOVERY"}:
        tier = "premium"
    elif state == "DEFENSIVE":
        tier = "strict_premium"
    else:
        tier = "halt"

    window_until = last_ts + recovery_window_sec if last_ts > 0 and recovery_window_sec > 0 else 0.0
    return {
        "enabled": bool(cfg.get("enabled", True)),
        "state": state,
        "admission_tier": tier,
        "hard_block": state == "HARD_HALT",
        "hard_block_reasons": hard_reasons,
        "reasons": reasons,
        "market": market,
        "last_realized_trade_ts": last_ts,
        "last_realized_pnl_pct": last_pnl,
        "last_loss_age_sec": None if not math.isfinite(age) else round(age, 3),
        "recovery_window_sec": round(recovery_window_sec, 3),
        "recovery_window_until_ts": window_until,
        "consecutive_losses": consecutive,
        "daily_realized_pnl_pct": daily_pnl,
        "daily_losing_trades": daily_losses,
        "rolling_sample_count": len(recent),
        "rolling_net_pnl_pct": round(rolling_net, 8),
        "rolling_losses": rolling_losses,
        "equity_drawdown_pct": dd,
        "equity_episode_active": bool(equity_episode_active),
        "equity_rearm_count": max(0, _i(equity_rearm_count, 0)),
    }


def recovery_candidate_requirements(profile: Mapping[str, Any], config: Mapping[str, Any] | None = None) -> Dict[str, Any]:
    """Translate the recovery posture into explicit, non-composite requirements."""
    cfg = dict(config or {})
    state = str(profile.get("state") or "NORMAL")
    market_state = str(_m(profile.get("market")).get("state") or "UNKNOWN_STALE")
    if state == "NORMAL":
        return {"enabled": False, "state": state}

    if state in {"CAUTION", "EQUITY_RECOVERY"}:
        req = {
            "min_net_edge_pct": _f(cfg.get("caution_min_net_edge_pct"), 0.0010),
            "min_probability": _f(cfg.get("caution_min_probability"), 0.52),
            "min_directness": _f(cfg.get("caution_min_directness"), 68.0),
            "max_expected_mae_pct": _f(cfg.get("caution_max_expected_mae_pct"), 0.0130),
            "min_trade_qv24h": _f(cfg.get("caution_min_trade_qv24h"), 350_000.0),
            "require_healthy_data": True,
            "require_live_participation": False,
        }
    else:
        req = {
            "min_net_edge_pct": _f(cfg.get("defensive_min_net_edge_pct"), 0.0016),
            "min_probability": _f(cfg.get("defensive_min_probability"), 0.55),
            "min_directness": _f(cfg.get("defensive_min_directness"), 74.0),
            "max_expected_mae_pct": _f(cfg.get("defensive_max_expected_mae_pct"), 0.0110),
            "min_trade_qv24h": _f(cfg.get("defensive_min_trade_qv24h"), 500_000.0),
            "require_healthy_data": True,
            "require_live_participation": True,
        }
    if market_state in {"BROAD_SELL_OFF", "CHAOTIC_ROTATION"}:
        req.update({
            "min_net_edge_pct": max(req["min_net_edge_pct"], _f(cfg.get("stress_min_net_edge_pct"), 0.0022)),
            "min_probability": max(req["min_probability"], _f(cfg.get("stress_min_probability"), 0.58)),
            "min_directness": max(req["min_directness"], _f(cfg.get("stress_min_directness"), 80.0)),
            "max_expected_mae_pct": min(req["max_expected_mae_pct"], _f(cfg.get("stress_max_expected_mae_pct"), 0.0095)),
            "min_trade_qv24h": max(req["min_trade_qv24h"], _f(cfg.get("stress_min_trade_qv24h"), 750_000.0)),
            "require_live_participation": True,
        })
    return {"enabled": True, "state": state, "market_state": market_state, **req}


def evaluate_recovery_candidate(
    candidate: Mapping[str, Any],
    profile: Mapping[str, Any],
    config: Mapping[str, Any] | None = None,
) -> Dict[str, Any]:
    """Evaluate only the *extra* temporary requirements used during recovery.

    This is deliberately not a composite score.  Every rejection is an explicit
    missing evidence item and exceptional liquidity/peak cases may be rescued only
    by stronger live/path/expectancy evidence, never by bypassing the base strategy.
    """
    req = recovery_candidate_requirements(profile, config)
    if not req.get("enabled"):
        return {"enabled": False, "blocked": False, "state": "NORMAL", "reasons": []}
    if bool(profile.get("hard_block")):
        return {
            "enabled": True,
            "blocked": True,
            "state": profile.get("state"),
            "reasons": list(profile.get("hard_block_reasons") or ["adaptive_risk_hard_halt"]),
            "requirements": req,
        }

    path = _m(candidate.get("trade_path_profile"))
    exp = _m(candidate.get("net_expectancy_profile"))
    data = _m(candidate.get("data_quality_profile"))
    liq = _m(candidate.get("liquidity_profile"))
    vol = _m(candidate.get("volume_vitality_profile"))
    instant = _m(candidate.get("instant_execution_profile"))
    timing = _m(candidate.get("entry_timing_profile"))

    edge = _f(exp.get("net_expectancy_pct"), -1.0)
    prob = _f(exp.get("probability_tp_before_invalidation"), 0.0)
    directness = _f(path.get("directness_score"), 0.0)
    mae = _f(path.get("expected_mae_p50_pct"), 1.0)
    trade_qv = _f(candidate.get("trade_qv24h"), _f(liq.get("trade_qv24h"), 0.0))
    path_class = str(path.get("classification") or "")
    data_state = str(data.get("state") or "")
    strong_live = bool(
        instant.get("strong_live_participation")
        or (instant.get("tape_buyer_dominance") and instant.get("microbook_support"))
        or (instant.get("reawakening_now") and instant.get("micro_retest_confirmed"))
    )
    controlled_retest = bool(
        instant.get("controlled_retest_from_slow_engine")
        or instant.get("micro_retest_confirmed")
        or path_class == "CONTROLLED_RETEST"
        or "RETEST" in path_class.upper()
    )
    at_peak = bool(path.get("at_local_peak") or timing.get("at_alert_peak") or instant.get("peak_chase_now"))
    execution_participation = str(vol.get("execution_participation") or candidate.get("execution_participation") or "")
    trade_15m_quality = str(vol.get("trade_15m_quality") or "")

    reasons: list[str] = []
    if req.get("require_healthy_data") and data_state != "HEALTHY":
        reasons.append("recovery_requires_healthy_live_data")
    if edge < _f(req.get("min_net_edge_pct"), 0.0):
        reasons.append("recovery_net_expectancy_below_premium_floor")
    if prob < _f(req.get("min_probability"), 0.0):
        reasons.append("recovery_target_probability_below_premium_floor")
    if mae > _f(req.get("max_expected_mae_pct"), 1.0):
        reasons.append("recovery_expected_mae_too_large")

    min_directness = _f(req.get("min_directness"), 0.0)
    if directness < min_directness and not controlled_retest:
        reasons.append("recovery_requires_stronger_directness_or_controlled_retest")

    min_qv = _f(req.get("min_trade_qv24h"), 0.0)
    liquidity_rescue = bool(
        strong_live
        and directness >= min_directness + 6.0
        and edge >= _f(req.get("min_net_edge_pct"), 0.0) * 1.5
        and prob >= _f(req.get("min_probability"), 0.0) + 0.03
    )
    if trade_qv < min_qv and not liquidity_rescue:
        reasons.append("recovery_execution_liquidity_not_premium")

    if req.get("require_live_participation") and not strong_live and not controlled_retest:
        reasons.append("recovery_requires_live_participation_or_confirmed_retest")
    if execution_participation and execution_participation != "healthy" and not strong_live:
        reasons.append("recovery_execution_participation_not_healthy")
    if trade_15m_quality == "dead" and not strong_live:
        reasons.append("recovery_dead_trade_pair_recent_volume_without_live_rescue")

    peak_rescue = bool(
        strong_live
        and directness >= min_directness + 8.0
        and edge >= _f(req.get("min_net_edge_pct"), 0.0) * 1.25
        and prob >= _f(req.get("min_probability"), 0.0) + 0.02
    )
    if at_peak and not peak_rescue:
        reasons.append("recovery_rejects_peak_chase_without_exceptional_live_evidence")

    return {
        "enabled": True,
        "blocked": bool(reasons),
        "state": profile.get("state"),
        "market_state": _m(profile.get("market")).get("state"),
        "reasons": reasons,
        "requirements": req,
        "observed": {
            "net_expectancy_pct": edge,
            "probability_tp_before_invalidation": prob,
            "directness_score": directness,
            "expected_mae_p50_pct": mae,
            "trade_qv24h": trade_qv,
            "data_state": data_state,
            "strong_live_participation": strong_live,
            "controlled_retest": controlled_retest,
            "at_peak": at_peak,
            "execution_participation": execution_participation,
            "trade_15m_quality": trade_15m_quality,
            "liquidity_rescue": liquidity_rescue,
            "peak_rescue": peak_rescue,
        },
    }
