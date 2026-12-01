#!/usr/bin/env python3
"""Canonical shadow gate-evaluation records for TEKEL.

This module deliberately contains *no strategy logic*.  It only defines the
shape and aggregation rules used to observe every candidate gate after the
first live veto.  Live authority remains in the existing pipeline until a
future, evidence-backed migration explicitly changes it.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence

ALLOW = "ALLOW"
WATCH = "WATCH"
BLOCK = "BLOCK"
ERROR = "ERROR"
SKIPPED = "SKIPPED"


@dataclass(frozen=True)
class GateDecision:
    stage: str
    gate: str
    outcome: str
    blocked: bool
    reasons: tuple[str, ...]
    authority: str
    decision_effect: str
    owner_target: str
    live_authority: bool
    evaluated: bool = True
    error: str = ""
    evidence: Optional[Mapping[str, Any]] = None

    def to_dict(self) -> Dict[str, Any]:
        row = asdict(self)
        row["reasons"] = list(self.reasons)
        if row.get("evidence") is None:
            row["evidence"] = {}
        else:
            row["evidence"] = dict(row["evidence"])
        return row


def make_decision(
    *,
    stage: str,
    gate: str,
    blocked: bool,
    reasons: Iterable[Any] = (),
    authority: Mapping[str, Any] | None = None,
    evidence: Mapping[str, Any] | None = None,
    outcome: str | None = None,
    evaluated: bool = True,
    error: str = "",
) -> GateDecision:
    auth = dict(authority or {})
    normalized_reasons = tuple(str(x) for x in reasons if str(x))
    if outcome is None:
        outcome = BLOCK if blocked else ALLOW
    return GateDecision(
        stage=str(stage),
        gate=str(gate),
        outcome=str(outcome),
        blocked=bool(blocked),
        reasons=normalized_reasons,
        authority=str(auth.get("authority", "UNKNOWN")),
        decision_effect=str(auth.get("decision_effect", "unknown")),
        owner_target=str(auth.get("owner_target", "unassigned")),
        live_authority=bool(auth.get("live_authority", False)),
        evaluated=bool(evaluated),
        error=str(error or ""),
        evidence=dict(evidence or {}),
    )


def error_decision(
    *,
    stage: str,
    gate: str,
    authority: Mapping[str, Any] | None,
    error: BaseException | str,
) -> GateDecision:
    return make_decision(
        stage=stage,
        gate=gate,
        blocked=False,
        reasons=("shadow_gate_evaluation_error",),
        authority=authority,
        outcome=ERROR,
        evaluated=False,
        error=str(error),
    )


def skipped_decision(
    *,
    stage: str,
    gate: str,
    authority: Mapping[str, Any] | None,
    reason: str,
) -> GateDecision:
    return make_decision(
        stage=stage,
        gate=gate,
        blocked=False,
        reasons=(reason,),
        authority=authority,
        outcome=SKIPPED,
        evaluated=False,
    )


def summarize_gate_matrix(
    decisions: Sequence[GateDecision],
    *,
    live_first_blocker_stage: str = "",
    live_first_blocker_reason: str = "",
) -> Dict[str, Any]:
    rows = [d.to_dict() for d in decisions]
    blockers = [d for d in decisions if d.evaluated and d.blocked]
    errors = [d for d in decisions if d.outcome == ERROR]
    skipped = [d for d in decisions if d.outcome == SKIPPED]
    shadow_first = blockers[0] if blockers else None
    blocker_stages = [d.stage for d in blockers]
    live_stage = str(live_first_blocker_stage or "")
    live_reason = str(live_first_blocker_reason or "")

    # "unique veto" is a decision-time structural fact only.  Whether that veto
    # was economically useful is attached later by the outcome tracker.
    unique_veto = len(blockers) == 1
    redundant_veto = len(blockers) > 1
    live_matches_shadow_first = (not live_stage) or bool(shadow_first and shadow_first.stage == live_stage)

    return {
        "schema_version": 1,
        "evaluated_gate_count": sum(1 for d in decisions if d.evaluated),
        "gate_count": len(decisions),
        "blocker_count": len(blockers),
        "blocker_stages": blocker_stages,
        "unique_veto_at_decision": unique_veto,
        "redundant_veto_at_decision": redundant_veto,
        "shadow_first_blocker_stage": shadow_first.stage if shadow_first else "",
        "shadow_first_blocker_gate": shadow_first.gate if shadow_first else "",
        "shadow_first_blocker_reasons": list(shadow_first.reasons) if shadow_first else [],
        "live_first_blocker_stage": live_stage,
        "live_first_blocker_reason": live_reason,
        "live_matches_shadow_first": live_matches_shadow_first,
        "error_count": len(errors),
        "error_stages": [d.stage for d in errors],
        "skipped_count": len(skipped),
        "skipped_stages": [d.stage for d in skipped],
        "all_passed": bool(decisions) and not blockers and not errors,
        "decisions": rows,
    }


def attach_live_first_blocker(
    matrix: Mapping[str, Any] | None,
    *,
    stage: str,
    reason: str,
) -> Dict[str, Any]:
    """Return a copy with the observed live first blocker attached.

    This function never changes gate outcomes; it only reconciles the live
    pipeline result with the precomputed shadow matrix.
    """
    src = dict(matrix or {})
    src["live_first_blocker_stage"] = str(stage or "")
    src["live_first_blocker_reason"] = str(reason or "")
    shadow_first = str(src.get("shadow_first_blocker_stage", "") or "")
    src["live_matches_shadow_first"] = (not stage) or (shadow_first == str(stage or ""))
    return src
