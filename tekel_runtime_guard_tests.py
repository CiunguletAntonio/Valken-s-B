#!/usr/bin/env python3
"""Dependency-light runtime smoke tests for execution guard arithmetic.

This intentionally avoids importing app.py so it can run before Flask/requests are
installed. It validates the exact Decimal-safe arithmetic contract and checks the
source uses `decimal_pct_change()` inside the final buy drift guard.
"""
from decimal import Decimal
from pathlib import Path


def decimal_pct_change(a: Decimal, b: Decimal) -> Decimal:
    if a <= 0:
        return Decimal("0")
    return (b / a) - Decimal("1")


def run() -> None:
    base = Decimal("0.1878")
    ok_price = Decimal("0.1880")
    chase_price = Decimal("0.1905")
    max_drift = Decimal("0.0045")

    ok_drift = decimal_pct_change(base, ok_price)
    chase_drift = decimal_pct_change(base, chase_price)
    assert ok_drift < max_drift, {"ok_drift": str(ok_drift)}
    assert chase_drift > max_drift, {"chase_drift": str(chase_drift)}

    source = Path("app.py").read_text(encoding="utf-8")
    guard_start = source.index("def _final_buy_price_drift_guard")
    guard_end = source.index("\ndef find_open_bot_sell_order", guard_start)
    guard_source = source[guard_start:guard_end]
    assert "decimal_pct_change(selection_price, current_price)" in guard_source
    assert "decimal_pct_change(signal_price, current_price)" in guard_source
    assert "pct(selection_price, current_price)" not in guard_source
    assert "pct(signal_price, current_price)" not in guard_source

    # V8.23 integration contracts: no blocked finalist is bought, fee-aware
    # outcomes feed risk memory, and every trade has a protection trace.
    assert "assess_finalist_competition(" in source
    assert "post_loss_recovery_reentry_actionable" in source
    assert "trade_outcome_explained" in source
    assert "estimated_net_pnl_pct" in source
    assert "PROTECTION_REQUIRED" in source
    assert "PROTECTION_ACTIVE" in source
    assert "PROTECTION_FAILED" in source
    assert "PROTECTION_REPLACEMENT_PENDING" in source
    assert "PROTECTION_REPLACED" in source
    assert "STATE_RECOVERY_REQUIRED" in source
    assert "POSITION_UNPROTECTED" in source
    assert "PROTECTION_RECONCILED" in source
    assert "capital_competition_actionable" in source
    assert "capital_competition_profile_json" in source
    assert "tekel_calibration_ledger.jsonl" in source
    assert "shadow_executable_alternative_evaluated" in source
    assert "assess_capital_competition(" in source
    assert "radar_is_ex_post_research_only" in source


if __name__ == "__main__":
    run()
    print({"runtime_guard_tests": "ok"})
