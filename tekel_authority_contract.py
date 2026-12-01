#!/usr/bin/env python3
"""Explicit authority metadata for TEKEL decision stages.

V8.23.38 introduces this module as a *descriptive contract only*.  It does not
change gate outcomes.  Its purpose is to make runtime/research evidence answer
three separate questions that were previously conflated:

1. Which subsystem owns the observation?
2. Can the stage affect live BUY/SELL authority?
3. Where should the logic live after modularization?

The registry is intentionally small and canonical.  Unknown stages remain
visible as UNKNOWN instead of silently acquiring authority.
"""
from __future__ import annotations

from dataclasses import dataclass, asdict
from typing import Any, Dict, Mapping


@dataclass(frozen=True)
class AuthorityDescriptor:
    stage: str
    plane: str
    authority: str
    decision_effect: str
    owner_target: str
    live_authority: bool
    notes: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


_GATE_AUTHORITY: Dict[str, AuthorityDescriptor] = {
    "stale_rebase": AuthorityDescriptor(
        "stale_rebase", "strategy", "HARD_GATE", "can_block_buy",
        "strategy/admission", True, "Rejects stale/unrebasable opportunity state.",
    ),
    "liquidity": AuthorityDescriptor(
        "liquidity", "strategy", "HARD_GATE", "can_block_buy",
        "strategy/admission", True, "Static executability/liquidity admission.",
    ),
    "historical_volume_hard_block": AuthorityDescriptor(
        "historical_volume_hard_block", "strategy", "HARD_GATE", "can_block_buy",
        "strategy/admission", True, "Historical volume vitality hard veto.",
    ),
    "advanced_detection": AuthorityDescriptor(
        "advanced_detection", "strategy", "HARD_GATE", "can_block_buy",
        "strategy/admission", True, "Advanced detection can keep a candidate in WATCH.",
    ),
    "entry_drawdown": AuthorityDescriptor(
        "entry_drawdown", "strategy", "HARD_GATE", "can_block_buy",
        "strategy/admission", True, "Pre-live entry geometry/drawdown risk gate.",
    ),
    "post_sell_reentry": AuthorityDescriptor(
        "post_sell_reentry", "strategy", "HARD_GATE", "can_block_buy",
        "strategy/admission", True, "Re-entry memory gate after prior exit.",
    ),
    "volume_live_confirmation": AuthorityDescriptor(
        "volume_live_confirmation", "strategy", "HARD_GATE", "can_block_buy",
        "strategy/admission", True, "Live volume confirmation gate.",
    ),
    "entry_drawdown_live_revalidation": AuthorityDescriptor(
        "entry_drawdown_live_revalidation", "strategy", "HARD_GATE", "can_block_buy",
        "strategy/admission", True, "Live revalidation of entry drawdown geometry.",
    ),
    "canonical_admission": AuthorityDescriptor(
        "canonical_admission", "strategy", "HARD_GATE", "can_block_buy",
        "strategy/admission", True, "Canonical path/expectancy admission bundle.",
    ),
    "market_regime_admission": AuthorityDescriptor(
        "market_regime_admission", "strategy+risk", "HARD_GATE", "can_block_buy",
        "strategy/admission", True, "Market context can tighten otherwise valid entries.",
    ),
    "data_quality": AuthorityDescriptor(
        "data_quality", "safety", "HARD_GATE", "can_block_buy",
        "runtime/safety", True, "Fail-closed required-data quality gate.",
    ),
    "instant_execution": AuthorityDescriptor(
        "instant_execution", "strategy", "HARD_GATE", "can_block_buy",
        "strategy/admission", True, "Final live timing/microstructure veto.",
    ),
    "tradeability_regime": AuthorityDescriptor(
        "tradeability_regime", "strategy+risk", "HARD_GATE", "can_block_buy",
        "risk", True, "Recent realized playbook performance posture.",
    ),
    "adaptive_risk_recovery": AuthorityDescriptor(
        "adaptive_risk_recovery", "risk", "HARD_GATE", "can_block_buy",
        "risk", True, "Temporary risk posture after realized losses/drawdown.",
    ),
    "playbook_performance": AuthorityDescriptor(
        "playbook_performance", "strategy", "HARD_GATE", "can_block_buy",
        "strategy/admission", True, "Performance-memory gate for current playbook signature.",
    ),
    "candidate_pipeline": AuthorityDescriptor(
        "candidate_pipeline", "strategy", "HARD_GATE", "can_block_buy",
        "strategy/admission", True, "Fallback label for a blocking candidate-stage decision.",
    ),
}

_UNKNOWN = AuthorityDescriptor(
    "unknown", "unknown", "UNKNOWN", "unknown", "unassigned", False,
    "Stage is not registered; audit before granting live authority.",
)


def authority_for_stage(stage: str) -> AuthorityDescriptor:
    key = str(stage or "candidate_pipeline").strip()
    return _GATE_AUTHORITY.get(key, AuthorityDescriptor(
        key or _UNKNOWN.stage,
        _UNKNOWN.plane,
        _UNKNOWN.authority,
        _UNKNOWN.decision_effect,
        _UNKNOWN.owner_target,
        _UNKNOWN.live_authority,
        _UNKNOWN.notes,
    ))


def authority_fields(stage: str) -> Dict[str, Any]:
    """Serializable authority metadata for structured logs/research rows."""
    return authority_for_stage(stage).to_dict()


def registered_stage_count() -> int:
    return len(_GATE_AUTHORITY)


def registered_authorities() -> Mapping[str, AuthorityDescriptor]:
    return dict(_GATE_AUTHORITY)
