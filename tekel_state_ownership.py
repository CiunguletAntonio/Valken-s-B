#!/usr/bin/env python3
"""Pure state/exchange-truth ownership contracts for TEKEL.

V8.23.39 begins extracting *decisions about state* from ``app.py`` while leaving
all mutations and Binance I/O at the existing orchestration boundary.  This is
intentional: a pure owner can be replayed/tested without silently performing an
exchange action.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
from decimal import Decimal
from typing import Any, Dict, Mapping


@dataclass(frozen=True)
class RecoveryTransition:
    action: str
    required: bool
    reason: str
    previous_required: bool
    previous_reason: str
    armed_ts: float
    duration_sec: float
    should_log: bool

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


def arm_recovery_transition(
    *,
    previous_required: bool,
    previous_reason: str,
    next_reason: str,
    now_ts: float,
    existing_armed_ts: float = 0.0,
) -> RecoveryTransition:
    reason = str(next_reason or "state_recovery_required")
    prev_reason = str(previous_reason or "")
    armed_ts = float(existing_armed_ts or 0.0) if previous_required else float(now_ts)
    if armed_ts <= 0:
        armed_ts = float(now_ts)
    return RecoveryTransition(
        action="ARM",
        required=True,
        reason=reason,
        previous_required=bool(previous_required),
        previous_reason=prev_reason,
        armed_ts=armed_ts,
        duration_sec=0.0,
        should_log=(not previous_required) or prev_reason != reason,
    )


def clear_recovery_transition(
    *,
    previous_required: bool,
    previous_reason: str,
    now_ts: float,
    armed_ts: float = 0.0,
) -> RecoveryTransition:
    start = float(armed_ts or 0.0)
    duration = max(0.0, float(now_ts) - start) if start > 0 else 0.0
    return RecoveryTransition(
        action="CLEAR",
        required=False,
        reason="",
        previous_required=bool(previous_required),
        previous_reason=str(previous_reason or ""),
        armed_ts=0.0,
        duration_sec=duration,
        should_log=bool(previous_required or previous_reason),
    )


@dataclass(frozen=True)
class PersistedSymbolExchangeTruth:
    symbol: str
    base_asset: str
    symbol_present_in_exchange_universe: bool
    matching_open_order_count: int
    base_free: Decimal
    base_locked: Decimal
    base_total: Decimal
    action: str
    reason: str

    @property
    def has_exposure(self) -> bool:
        return self.matching_open_order_count > 0 or self.base_total > 0

    @property
    def may_clear_local_state(self) -> bool:
        return self.action == "CLEAR_STALE_LOCAL_STATE"

    def to_dict(self) -> Dict[str, Any]:
        return {
            "symbol": self.symbol,
            "base_asset": self.base_asset,
            "symbol_present_in_exchange_universe": self.symbol_present_in_exchange_universe,
            "matching_open_order_count": self.matching_open_order_count,
            "base_free": str(self.base_free),
            "base_locked": str(self.base_locked),
            "base_total": str(self.base_total),
            "has_exposure": self.has_exposure,
            "action": self.action,
            "reason": self.reason,
            "may_clear_local_state": self.may_clear_local_state,
        }


def classify_persisted_symbol_exchange_truth(
    *,
    symbol: str,
    base_asset: str,
    symbol_present_in_exchange_universe: bool,
    matching_open_order_count: int,
    base_free: Decimal | str | float | int,
    base_locked: Decimal | str | float | int,
) -> PersistedSymbolExchangeTruth:
    free = Decimal(str(base_free or 0))
    locked = Decimal(str(base_locked or 0))
    total = free + locked
    count = max(0, int(matching_open_order_count or 0))
    present = bool(symbol_present_in_exchange_universe)
    if present:
        action = "NORMAL_RECONCILIATION"
        reason = "persisted_symbol_present_in_exchange_universe"
    elif count > 0 or total > 0:
        action = "HARD_RECOVERY"
        reason = "persisted_symbol_absent_exchange_universe_with_exposure"
    else:
        action = "CLEAR_STALE_LOCAL_STATE"
        reason = "persisted_symbol_absent_exchange_universe_zero_exposure"
    return PersistedSymbolExchangeTruth(
        symbol=str(symbol or "").upper().strip(),
        base_asset=str(base_asset or "").upper().strip(),
        symbol_present_in_exchange_universe=present,
        matching_open_order_count=count,
        base_free=free,
        base_locked=locked,
        base_total=total,
        action=action,
        reason=reason,
    )


def recovery_invariant_snapshot(
    *,
    active_status: str,
    recovery_required: bool,
    recovery_reason: str,
    persistence_healthy: bool,
) -> Dict[str, Any]:
    violations: list[str] = []
    status = str(active_status or "IDLE")
    reason = str(recovery_reason or "")
    if recovery_required and status == "IDLE":
        violations.append("idle_with_recovery_lock")
    if recovery_required and not reason:
        violations.append("recovery_required_without_reason")
    if (not recovery_required) and reason:
        violations.append("recovery_reason_without_lock")
    if (not persistence_healthy) and not recovery_required:
        violations.append("persistence_unhealthy_without_recovery_lock")
    return {
        "active_status": status,
        "recovery_required": bool(recovery_required),
        "recovery_reason": reason,
        "persistence_healthy": bool(persistence_healthy),
        "violations": violations,
        "healthy": not violations,
    }
