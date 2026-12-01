#!/usr/bin/env python3
"""Pure profit-protection policy for TEKEL.

The module deliberately owns no network, persistence or Binance mutation.  It
turns fresh post-buy evidence into a deterministic action and order geometry;
``app.py`` remains the only execution owner.  This separation makes the
economics, stage reachability and monotonic profit-floor contract replayable.

Percentages are decimal fractions throughout: ``Decimal("0.012")`` is +1.2%.
The live V8.23.33 contract is deliberately narrower than the legacy staged
runner: start with a full +2% LIMIT, decide at +1.2%, then protect the complete
position with a +2..2.5% / +1% OCO or a +1.2..1.5% fallback LIMIT when
the evidence supports a transition. Otherwise keep the confirmed LIMIT.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
from decimal import Decimal
from typing import Any, Dict, Iterable, Tuple


ACTION_WAIT = "WAIT_BELOW_DECISION_ZONE"
ACTION_KEEP_STANDARD = "KEEP_STANDARD_LIMIT"
ACTION_SPLIT_CORE_RUNNER = "SPLIT_CORE_AND_RUNNER_OCO"
ACTION_FULL_RUNNER = "FULL_POSITION_RUNNER_OCO"
ACTION_FALLBACK_LIMIT = "REPRICE_FULL_POSITION_FALLBACK_LIMIT"
ACTION_HOLD_STAGE = "HOLD_CURRENT_RUNNER_STAGE"
ACTION_ADVANCE_STAGE = "ADVANCE_RUNNER_OCO_STAGE"

STRENGTH_BLOCKED = "blocked"
STRENGTH_WEAK = "weak"
STRENGTH_MEDIUM = "medium"
STRENGTH_STRONG = "strong"
STRENGTH_EXCEPTIONAL = "exceptional"

EXACT_DECISION_TRIGGER_PCT = Decimal("0.0120")
EXACT_OCO_TARGET_MIN_PCT = Decimal("0.0200")
EXACT_OCO_TARGET_MID_PCT = Decimal("0.0225")
EXACT_OCO_TARGET_MAX_PCT = Decimal("0.0250")
EXACT_OCO_STOP_TRIGGER_PCT = Decimal("0.0100")
EXACT_FALLBACK_TARGET_MIN_PCT = Decimal("0.0120")
EXACT_FALLBACK_TARGET_MID_PCT = Decimal("0.0135")
EXACT_FALLBACK_TARGET_MAX_PCT = Decimal("0.0150")


def _d(value: Any, fallback: str = "0") -> Decimal:
    """Convert a value to a finite Decimal without accepting NaN/Infinity."""
    try:
        out = Decimal(str(value))
    except Exception:
        out = Decimal(fallback)
    return out if out.is_finite() else Decimal(fallback)


def _clamp(value: Decimal, low: Decimal, high: Decimal) -> Decimal:
    return min(high, max(low, value))


@dataclass(frozen=True)
class RunnerStage:
    """One monotonic OCO target/floor rung."""

    number: int
    decision_trigger_pct: Decimal
    target_pct: Decimal
    floor_min_pct: Decimal
    floor_max_pct: Decimal
    desired_net_floor_pct: Decimal
    trailing_delta_bips: int
    minimum_score: int
    exceptional_only: bool = False


DEFAULT_STAGES: Tuple[RunnerStage, ...] = (
    RunnerStage(
        number=1,
        decision_trigger_pct=Decimal("0.0095"),
        target_pct=Decimal("0.0200"),
        floor_min_pct=Decimal("0.0055"),
        floor_max_pct=Decimal("0.0075"),
        desired_net_floor_pct=Decimal("0.0035"),
        trailing_delta_bips=45,
        minimum_score=7,
    ),
    RunnerStage(
        number=2,
        decision_trigger_pct=Decimal("0.0160"),
        target_pct=Decimal("0.0300"),
        floor_min_pct=Decimal("0.0120"),
        floor_max_pct=Decimal("0.0140"),
        desired_net_floor_pct=Decimal("0.0100"),
        trailing_delta_bips=45,
        minimum_score=9,
    ),
    RunnerStage(
        number=3,
        decision_trigger_pct=Decimal("0.0245"),
        target_pct=Decimal("0.0400"),
        floor_min_pct=Decimal("0.0190"),
        floor_max_pct=Decimal("0.0210"),
        desired_net_floor_pct=Decimal("0.0170"),
        trailing_delta_bips=50,
        minimum_score=10,
    ),
    RunnerStage(
        number=4,
        decision_trigger_pct=Decimal("0.0340"),
        target_pct=Decimal("0.0500"),
        floor_min_pct=Decimal("0.0270"),
        floor_max_pct=Decimal("0.0300"),
        desired_net_floor_pct=Decimal("0.0250"),
        trailing_delta_bips=55,
        minimum_score=14,
        exceptional_only=True,
    ),
)


@dataclass(frozen=True)
class RunnerEvidence:
    """Normalized evidence for changing existing exchange protection."""

    data_fresh: bool
    exact_cost_basis: bool
    order_clean_new: bool
    tape_available: bool
    tape_buyer_continuation: bool
    tape_sell_pressure: bool
    depth_available: bool
    depth_support: bool
    ask_wall_pressure: bool
    not_exhausted: bool
    thesis_healthy: bool
    price_accelerating: bool
    relative_strength: bool
    fast_arrival: bool
    fresh_ignition: bool
    market_regime: str
    continuation_score: int
    expected_mfe_pct: Decimal
    expected_mae_pct: Decimal
    pullback_from_peak_pct: Decimal
    micro_volatility_pct: Decimal


@dataclass(frozen=True)
class RunnerDecision:
    """Deterministic policy result consumed by the execution state machine."""

    action: str
    strength: str
    stage: int
    target_pct: Decimal
    floor_pct: Decimal
    trailing_delta_bips: int
    continuation_probability: Decimal
    expected_runner_value_pct: Decimal
    comparison_value_pct: Decimal
    incremental_edge_pct: Decimal
    runner_fraction: Decimal
    reasons: Tuple[str, ...]
    blockers: Tuple[str, ...]

    def to_dict(self) -> Dict[str, Any]:
        row = asdict(self)
        row["continuation_probability_source"] = (
            "heuristic_runner_evidence" if self.continuation_probability > 0 else "not_evaluated"
        )
        for key, value in tuple(row.items()):
            if isinstance(value, Decimal):
                row[key] = float(value)
            elif isinstance(value, tuple):
                row[key] = list(value)
        return row


def stage_by_number(number: int, stages: Iterable[RunnerStage] = DEFAULT_STAGES) -> RunnerStage | None:
    return next((stage for stage in stages if stage.number == int(number)), None)


def next_stage(current_stage: int, stages: Iterable[RunnerStage] = DEFAULT_STAGES) -> RunnerStage | None:
    return stage_by_number(max(0, int(current_stage)) + 1, stages)


def _hard_blockers(evidence: RunnerEvidence, max_pullback_pct: Decimal) -> Tuple[str, ...]:
    blockers = []
    if not evidence.data_fresh:
        blockers.append("runner_data_not_fresh")
    if not evidence.exact_cost_basis:
        blockers.append("runner_cost_basis_not_exact")
    if not evidence.order_clean_new:
        blockers.append("active_sell_not_clean_new")
    if not evidence.tape_available:
        blockers.append("runner_tape_unavailable")
    elif not evidence.tape_buyer_continuation:
        blockers.append("runner_tape_buyer_control_not_confirmed")
    if not evidence.depth_available:
        blockers.append("runner_depth_unavailable")
    elif not evidence.depth_support:
        blockers.append("runner_bid_support_or_refill_not_confirmed")
    if evidence.tape_sell_pressure:
        blockers.append("runner_tape_sell_pressure")
    if evidence.ask_wall_pressure:
        blockers.append("runner_ask_wall_pressure")
    if not evidence.not_exhausted:
        blockers.append("runner_price_action_exhausted")
    if not evidence.thesis_healthy:
        blockers.append("runner_thesis_not_healthy")
    if evidence.pullback_from_peak_pct > max_pullback_pct:
        blockers.append("runner_pullback_from_peak_too_large")
    regime = str(evidence.market_regime or "unknown").lower()
    if regime in {"", "unknown", "unknown_stale_market_context", "stale"}:
        blockers.append("runner_market_context_not_fresh_or_classified")
    elif regime in {"risk_off", "distribution"}:
        blockers.append("runner_market_regime_distribution_risk")
    elif regime == "cold_or_distribution":
        # A thin market is not itself proof that the held coin cannot continue.
        # It does, however, require the position to be a fresh, accelerating
        # relative-strength outlier.  Tape/depth support is already mandatory
        # above, so these are additional non-compensatory conditions.
        if not evidence.relative_strength:
            blockers.append("runner_cold_market_relative_strength_not_confirmed")
        if not evidence.price_accelerating:
            blockers.append("runner_cold_market_acceleration_not_confirmed")
        if not evidence.fast_arrival:
            blockers.append("runner_cold_market_arrival_not_fresh")
    return tuple(blockers)


def evidence_score(evidence: RunnerEvidence) -> int:
    """Blend the existing continuation score with non-compensatory live facts."""
    score = int(evidence.continuation_score)
    if evidence.tape_buyer_continuation:
        score += 1
    if evidence.depth_support:
        score += 1
    if evidence.price_accelerating:
        score += 1
    if evidence.relative_strength:
        score += 1
    if evidence.fast_arrival:
        score += 1
    if evidence.fresh_ignition and evidence.tape_buyer_continuation and evidence.depth_support:
        score += 1
    regime = str(evidence.market_regime or "unknown").lower()
    if regime in {"cold_or_distribution", "risk_off", "distribution"}:
        score -= 2
    elif regime in {"hot_rotation", "constructive_rotation", "risk_on"}:
        score += 1
    return score


def strength_from_score(score: int, *, exceptional_confirmed: bool) -> str:
    if score >= 14 and exceptional_confirmed:
        return STRENGTH_EXCEPTIONAL
    if score >= 10:
        return STRENGTH_STRONG
    if score >= 7:
        return STRENGTH_MEDIUM
    return STRENGTH_WEAK


def continuation_probability(score: int, evidence: RunnerEvidence) -> Decimal:
    """Conservative, bounded probability used only for incremental EV gating.

    This is intentionally not presented as a calibrated market probability.  It
    is an execution-policy prior that must still pass all hard blockers.
    """
    probability = Decimal("0.18") + Decimal(max(0, min(16, score))) * Decimal("0.035")
    if evidence.price_accelerating and evidence.tape_buyer_continuation:
        probability += Decimal("0.04")
    if evidence.relative_strength:
        probability += Decimal("0.025")
    if evidence.depth_support:
        probability += Decimal("0.025")
    if evidence.expected_mfe_pct >= Decimal("0.020"):
        probability += Decimal("0.03")
    if evidence.expected_mae_pct >= Decimal("0.020"):
        probability -= Decimal("0.04")
    if str(evidence.market_regime).lower() in {"cold_or_distribution", "risk_off", "distribution"}:
        probability -= Decimal("0.06")
    return _clamp(probability, Decimal("0.05"), Decimal("0.88"))


def fee_aware_stage_floor(
    stage: RunnerStage,
    *,
    score: int,
    roundtrip_fee_pct: Decimal,
    floor_execution_gap_pct: Decimal,
    previous_floor_pct: Decimal,
) -> Decimal:
    """Return a reachable gross floor that never lowers and protects net profit."""
    fee_required = (
        stage.desired_net_floor_pct
        + max(Decimal("0"), roundtrip_fee_pct)
        + max(Decimal("0"), floor_execution_gap_pct)
    )
    score_lift = Decimal(max(0, min(4, score - stage.minimum_score))) * Decimal("0.0005")
    candidate = max(stage.floor_min_pct + score_lift, fee_required, previous_floor_pct)
    # A previous stage floor is an invariant even if it exceeds the preferred
    # band of the new stage.  The upper band only caps a newly introduced lift.
    if previous_floor_pct <= stage.floor_max_pct:
        candidate = max(fee_required, min(candidate, stage.floor_max_pct))
    return max(previous_floor_pct, candidate)


def trailing_delta_for_stage(stage: RunnerStage, evidence: RunnerEvidence) -> int:
    """Widen the trail modestly in noisy tape while remaining within policy bands."""
    volatility_bips = int(max(Decimal("0"), evidence.micro_volatility_pct) * Decimal("10000") * Decimal("0.65"))
    extra = min(10, max(0, volatility_bips - stage.trailing_delta_bips))
    return min(60, max(30, stage.trailing_delta_bips + extra))


def expected_value_pct(
    *,
    target_pct: Decimal,
    floor_pct: Decimal,
    probability: Decimal,
    roundtrip_fee_pct: Decimal,
    transition_cost_pct: Decimal,
) -> Decimal:
    p = _clamp(probability, Decimal("0"), Decimal("1"))
    gross = p * target_pct + (Decimal("1") - p) * floor_pct
    return gross - max(Decimal("0"), roundtrip_fee_pct) - max(Decimal("0"), transition_cost_pct)


def _exact_oco_target_pct(score: int, evidence: RunnerEvidence) -> Decimal:
    """Map confirmed continuation strength into the requested +2..2.5% band."""
    expected_mfe = max(Decimal("0"), evidence.expected_mfe_pct)
    if score >= 12 and (
        expected_mfe >= EXACT_OCO_TARGET_MAX_PCT
        or (evidence.fresh_ignition and evidence.relative_strength)
    ):
        return EXACT_OCO_TARGET_MAX_PCT
    if score >= 9 and (
        expected_mfe >= EXACT_OCO_TARGET_MID_PCT
        or evidence.fresh_ignition
        or evidence.relative_strength
    ):
        return EXACT_OCO_TARGET_MID_PCT
    return EXACT_OCO_TARGET_MIN_PCT


def _exact_fallback_target_pct(score: int, probability: Decimal, blockers: Tuple[str, ...]) -> Decimal:
    """Select a deterministic capture target inside the requested +1.2..1.5% band.

    Called only with fresh evidence and confirmed order and cost basis. A
    still-constructive but insufficiently rapid profile can capture more upside.
    """
    if blockers or score < 5:
        return EXACT_FALLBACK_TARGET_MIN_PCT
    if score < 7 or probability < Decimal("0.48"):
        return EXACT_FALLBACK_TARGET_MID_PCT
    return EXACT_FALLBACK_TARGET_MAX_PCT


def _decide_exact_profit_protection(
    *,
    current_stage: int,
    current_unrealized_pct: Decimal,
    previous_floor_pct: Decimal,
    current_target_pct: Decimal,
    roundtrip_fee_pct: Decimal,
    transition_cost_pct: Decimal,
    minimum_incremental_edge_pct: Decimal,
    evidence: RunnerEvidence,
    decision_trigger_pct: Decimal,
    max_pullback_pct: Decimal,
) -> RunnerDecision:
    """Implement the V8.23.33 whole-position contract without legacy splitting."""
    economics = (
        current_unrealized_pct, previous_floor_pct, current_target_pct, roundtrip_fee_pct,
        transition_cost_pct, minimum_incremental_edge_pct, decision_trigger_pct,
        max_pullback_pct, evidence.expected_mfe_pct, evidence.expected_mae_pct,
        evidence.pullback_from_peak_pct,
    )
    if not all(value.is_finite() for value in economics) or min(
        roundtrip_fee_pct, transition_cost_pct, minimum_incremental_edge_pct
    ) < 0:
        return RunnerDecision(
            ACTION_HOLD_STAGE if current_stage >= 1 else ACTION_KEEP_STANDARD,
            STRENGTH_BLOCKED, current_stage,
            current_target_pct if current_target_pct.is_finite() else Decimal("0"),
            previous_floor_pct if previous_floor_pct.is_finite() else Decimal("0"), 0,
            Decimal("0"), Decimal("0"), Decimal("0"), Decimal("0"), Decimal("0"),
            ("runner_economics_invalid_keep_existing_protection",), ("runner_economics_invalid",),
        )
    blockers = _hard_blockers(evidence, max_pullback_pct)
    score = evidence_score(evidence)
    exceptional_confirmed = bool(
        evidence.fresh_ignition
        and evidence.price_accelerating
        and evidence.relative_strength
        and evidence.tape_buyer_continuation
        and evidence.depth_support
        and str(evidence.market_regime).lower() not in {"cold_or_distribution", "risk_off", "distribution"}
    )
    strength = STRENGTH_BLOCKED if blockers else strength_from_score(
        score, exceptional_confirmed=exceptional_confirmed
    )

    # Once the one allowed OCO promotion happened, this exact contract never
    # chases +3/+4/+5% legacy stages or lowers the +1% stop.
    if current_stage >= 1:
        return RunnerDecision(
            ACTION_HOLD_STAGE, strength, current_stage, current_target_pct,
            max(previous_floor_pct, EXACT_OCO_STOP_TRIGGER_PCT), 0,
            Decimal("0"), Decimal("0"), Decimal("0"), Decimal("0"), Decimal("1"),
            ("exact_oco_terminal_stage_held",), blockers,
        )

    if current_unrealized_pct < decision_trigger_pct:
        return RunnerDecision(
            ACTION_WAIT, strength, 1, EXACT_OCO_TARGET_MIN_PCT,
            previous_floor_pct, 0, Decimal("0"), Decimal("0"), Decimal("0"),
            Decimal("0"), Decimal("0"), ("waiting_for_exact_1_2pct_decision_trigger",), blockers,
        )

    # Missing data and order/accounting uncertainty cannot establish a reason
    # to lower an already confirmed target. Re-evaluate on the next fresh cycle.
    missing_evidence = not (evidence.data_fresh and evidence.tape_available and evidence.depth_available)
    if missing_evidence or "runner_market_context_not_fresh_or_classified" in blockers:
        return RunnerDecision(
            ACTION_KEEP_STANDARD, strength, current_stage, current_target_pct, previous_floor_pct, 0,
            Decimal("0"), Decimal("0"), Decimal("0"), Decimal("0"), Decimal("0"),
            ("runner_live_evidence_unavailable_keep_confirmed_limit",), blockers,
        )
    if not (evidence.order_clean_new and evidence.exact_cost_basis):
        return RunnerDecision(
            ACTION_KEEP_STANDARD, strength, current_stage, current_target_pct, previous_floor_pct, 0,
            Decimal("0"), Decimal("0"), Decimal("0"), Decimal("0"), Decimal("0"),
            ("runner_order_or_cost_basis_unconfirmed_keep_existing_protection",), blockers,
        )

    probability = continuation_probability(score, evidence)
    rapid_motion_confirmed = bool(
        evidence.price_accelerating
        and evidence.tape_buyer_continuation
        and evidence.depth_support
        and (evidence.fast_arrival or evidence.fresh_ignition or evidence.relative_strength)
    )
    upside_supported = bool(
        evidence.expected_mfe_pct >= EXACT_OCO_TARGET_MIN_PCT
        or evidence.fresh_ignition
        or (evidence.relative_strength and score >= 9)
    )
    promote = bool(
        not blockers
        and score >= 7
        and probability >= Decimal("0.50")
        and rapid_motion_confirmed
        and upside_supported
    )

    if not promote:
        fallback_target = _exact_fallback_target_pct(score, probability, blockers)
        reason = "hard_blocker_requires_profit_capture" if blockers else "rapid_continuation_not_confirmed"
        return RunnerDecision(
            ACTION_FALLBACK_LIMIT, strength, 0, fallback_target, Decimal("0"), 0,
            probability, Decimal("0"), fallback_target - max(Decimal("0"), roundtrip_fee_pct),
            Decimal("0"), Decimal("1"),
            (reason, "full_position_fallback_target_selected"), blockers,
        )

    target_pct = _exact_oco_target_pct(score, evidence)
    runner_value = expected_value_pct(
        target_pct=target_pct,
        floor_pct=EXACT_OCO_STOP_TRIGGER_PCT,
        probability=probability,
        roundtrip_fee_pct=roundtrip_fee_pct,
        transition_cost_pct=transition_cost_pct,
    )
    fallback_comparison = _exact_fallback_target_pct(score, probability, ()) - max(
        Decimal("0"), roundtrip_fee_pct
    )
    incremental_edge = runner_value - fallback_comparison
    if incremental_edge < minimum_incremental_edge_pct:
        return RunnerDecision(
            ACTION_KEEP_STANDARD, strength, current_stage, current_target_pct, previous_floor_pct, 0,
            probability, runner_value, fallback_comparison, incremental_edge, Decimal("0"),
            ("exact_oco_incremental_edge_below_minimum_keep_confirmed_limit",), (),
        )
    return RunnerDecision(
        ACTION_FULL_RUNNER, strength, 1, target_pct, EXACT_OCO_STOP_TRIGGER_PCT, 0,
        probability, runner_value, fallback_comparison, incremental_edge,
        Decimal("1"),
        (
            "rapid_continuation_confirmed",
            "full_position_oco_required",
            "fixed_1pct_stop_trigger_required",
            "exact_oco_minimum_incremental_edge_met",
        ),
        (),
    )


def decide_staged_runner(
    *,
    current_stage: int,
    current_unrealized_pct: Decimal,
    previous_floor_pct: Decimal,
    current_target_pct: Decimal,
    standard_target_pct: Decimal,
    roundtrip_fee_pct: Decimal,
    transition_cost_pct: Decimal,
    minimum_incremental_edge_pct: Decimal,
    floor_execution_gap_pct: Decimal = Decimal("0.0015"),
    medium_split_enabled: bool,
    medium_runner_fraction: Decimal,
    evidence: RunnerEvidence,
    preevaluation_trigger_pct: Decimal = Decimal("0.0080"),
    max_pullback_pct: Decimal = Decimal("0.0035"),
    stages: Tuple[RunnerStage, ...] = DEFAULT_STAGES,
    runner_probability_calibrated: bool = True,
    exact_profit_protection_contract: bool = False,
    exact_decision_trigger_pct: Decimal = EXACT_DECISION_TRIGGER_PCT,
) -> RunnerDecision:
    """Choose standard TP, split runner, full runner or a monotonic stage advance."""
    if exact_profit_protection_contract:
        return _decide_exact_profit_protection(
            current_stage=max(0, int(current_stage)),
            current_unrealized_pct=current_unrealized_pct,
            previous_floor_pct=previous_floor_pct,
            current_target_pct=current_target_pct,
            roundtrip_fee_pct=roundtrip_fee_pct,
            transition_cost_pct=transition_cost_pct,
            minimum_incremental_edge_pct=minimum_incremental_edge_pct,
            evidence=evidence,
            decision_trigger_pct=exact_decision_trigger_pct,
            max_pullback_pct=max_pullback_pct,
        )
    current_stage = max(0, int(current_stage))
    stage = next_stage(current_stage, stages)
    if stage is None:
        return RunnerDecision(
            ACTION_HOLD_STAGE, STRENGTH_EXCEPTIONAL, current_stage,
            current_target_pct, previous_floor_pct, 0, Decimal("0"), Decimal("0"),
            Decimal("0"), Decimal("0"), Decimal("1"),
            ("runner_terminal_stage_reached",), (),
        )

    if current_unrealized_pct < preevaluation_trigger_pct:
        return RunnerDecision(
            ACTION_WAIT, STRENGTH_WEAK, current_stage, current_target_pct,
            previous_floor_pct, 0, Decimal("0"), Decimal("0"), Decimal("0"),
            Decimal("0"), Decimal("0"), ("below_runner_preevaluation_zone",), (),
        )

    blockers = _hard_blockers(evidence, max_pullback_pct)
    score = evidence_score(evidence)
    exceptional_confirmed = bool(
        evidence.fresh_ignition
        and evidence.price_accelerating
        and evidence.relative_strength
        and evidence.tape_buyer_continuation
        and evidence.depth_support
        and str(evidence.market_regime).lower() not in {"cold_or_distribution", "risk_off", "distribution"}
    )
    strength = STRENGTH_BLOCKED if blockers else strength_from_score(score, exceptional_confirmed=exceptional_confirmed)

    if current_unrealized_pct < stage.decision_trigger_pct:
        return RunnerDecision(
            ACTION_WAIT, strength, stage.number, stage.target_pct,
            previous_floor_pct, 0, Decimal("0"), Decimal("0"), Decimal("0"),
            Decimal("0"), Decimal("0"), ("preevaluated_waiting_for_stage_trigger",), blockers,
        )

    if blockers or score < stage.minimum_score or (stage.exceptional_only and not exceptional_confirmed):
        action = ACTION_KEEP_STANDARD if current_stage == 0 else ACTION_HOLD_STAGE
        reasons = ["hard_blocker_keeps_existing_exchange_protection"] if blockers else ["continuation_score_below_stage_requirement"]
        if stage.exceptional_only and not exceptional_confirmed:
            reasons.append("exceptional_stage_requires_fresh_ignition_confirmation")
        return RunnerDecision(
            action, strength, current_stage, current_target_pct,
            previous_floor_pct, 0, Decimal("0"), Decimal("0"), Decimal("0"),
            Decimal("0"), Decimal("0"), tuple(reasons), blockers,
        )

    probability = continuation_probability(score, evidence)
    floor_pct = fee_aware_stage_floor(
        stage,
        score=score,
        roundtrip_fee_pct=roundtrip_fee_pct,
        floor_execution_gap_pct=floor_execution_gap_pct,
        previous_floor_pct=previous_floor_pct,
    )
    trailing_bips = trailing_delta_for_stage(stage, evidence)
    runner_value = expected_value_pct(
        target_pct=stage.target_pct,
        floor_pct=max(Decimal("0"), floor_pct - max(Decimal("0"), floor_execution_gap_pct)),
        probability=probability,
        roundtrip_fee_pct=roundtrip_fee_pct,
        transition_cost_pct=transition_cost_pct,
    )
    if current_stage == 0:
        comparison = standard_target_pct - max(Decimal("0"), roundtrip_fee_pct)
    else:
        comparison = expected_value_pct(
            target_pct=current_target_pct,
            floor_pct=max(Decimal("0"), previous_floor_pct - max(Decimal("0"), floor_execution_gap_pct)),
            probability=probability,
            roundtrip_fee_pct=roundtrip_fee_pct,
            transition_cost_pct=Decimal("0"),
        )
    incremental = runner_value - comparison
    if incremental < minimum_incremental_edge_pct:
        return RunnerDecision(
            ACTION_KEEP_STANDARD if current_stage == 0 else ACTION_HOLD_STAGE,
            strength, current_stage, current_target_pct, previous_floor_pct, 0,
            probability, runner_value, comparison, incremental, Decimal("0"),
            ("incremental_runner_edge_below_giveback_and_transition_cost",), (),
        )

    split_required = bool(
        current_stage == 0
        and medium_split_enabled
        and (strength == STRENGTH_MEDIUM or not runner_probability_calibrated)
    )
    if split_required:
        fraction = _clamp(medium_runner_fraction, Decimal("0.10"), Decimal("0.50"))
        split_incremental = incremental * fraction
        if split_incremental < minimum_incremental_edge_pct * Decimal("0.25"):
            return RunnerDecision(
                ACTION_KEEP_STANDARD, strength, 0, standard_target_pct,
                Decimal("0"), 0, probability, runner_value, comparison,
                split_incremental, Decimal("0"),
                ("split_runner_edge_too_small_after_position_weighting",), (),
            )
        split_reasons = (
            ("uncalibrated_continuation_keeps_core_at_standard_tp", "runner_leg_has_positive_incremental_edge")
            if not runner_probability_calibrated else
            ("medium_continuation_keeps_core_at_standard_tp", "runner_leg_has_positive_incremental_edge")
        )
        return RunnerDecision(
            ACTION_SPLIT_CORE_RUNNER, strength, stage.number, stage.target_pct,
            floor_pct, trailing_bips, probability, runner_value, comparison,
            split_incremental, fraction,
            split_reasons, (),
        )

    action = ACTION_FULL_RUNNER if current_stage == 0 else ACTION_ADVANCE_STAGE
    return RunnerDecision(
        action, strength, stage.number, stage.target_pct, floor_pct,
        trailing_bips, probability, runner_value, comparison, incremental,
        Decimal("1"),
        ("continuation_evidence_confirmed", "fee_aware_monotonic_floor_confirmed", "incremental_runner_edge_positive"), (),
    )


def split_sell_quantity(
    *,
    total_qty: Decimal,
    runner_fraction: Decimal,
    step_size: Decimal,
    min_qty: Decimal,
    min_notional: Decimal,
    standard_price: Decimal,
    runner_target_price: Decimal,
) -> Dict[str, Any]:
    """Create an exact, dust-free core/runner allocation or reject the split."""
    total = _d(total_qty)
    step = _d(step_size, "0.00000001")
    if total <= 0 or step <= 0:
        return {"allowed": False, "reason": "invalid_total_or_step_size"}
    units = int(total / step)
    runner_units = int(Decimal(units) * _clamp(_d(runner_fraction), Decimal("0.10"), Decimal("0.50")))
    core_units = units - runner_units
    runner_qty = Decimal(runner_units) * step
    core_qty = Decimal(core_units) * step
    if runner_qty <= 0 or core_qty <= 0 or core_qty + runner_qty != Decimal(units) * step:
        return {"allowed": False, "reason": "split_rounding_cannot_preserve_quantity"}
    minimum_qty = max(Decimal("0"), _d(min_qty))
    if core_qty < minimum_qty or runner_qty < minimum_qty:
        return {"allowed": False, "reason": "split_leg_below_min_qty", "core_qty": core_qty, "runner_qty": runner_qty}
    minimum_notional = max(Decimal("0"), _d(min_notional))
    core_notional = core_qty * _d(standard_price)
    runner_notional = runner_qty * _d(runner_target_price)
    if core_notional < minimum_notional or runner_notional < minimum_notional:
        return {
            "allowed": False,
            "reason": "split_leg_below_min_notional",
            "core_qty": core_qty,
            "runner_qty": runner_qty,
            "core_notional": core_notional,
            "runner_notional": runner_notional,
        }
    return {
        "allowed": True,
        "reason": "split_quantity_exact_and_exchange_sellable",
        "total_qty": Decimal(units) * step,
        "core_qty": core_qty,
        "runner_qty": runner_qty,
        "core_notional": core_notional,
        "runner_notional": runner_notional,
    }
