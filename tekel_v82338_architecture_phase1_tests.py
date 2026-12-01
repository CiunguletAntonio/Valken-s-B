#!/usr/bin/env python3
from __future__ import annotations

from decimal import Decimal
from pathlib import Path

from tekel_market_context import summarize_market_context_rows
from tekel_authority_contract import authority_fields, registered_stage_count
from tekel_v8232_execution_reliability_tests import app


def _observed_row(symbol: str, f30m: float, f1h: float, movement: str = "reclaim_continuation") -> dict:
    return {
        "symbol": symbol,
        "trade_symbol": f"{symbol}USDC",
        "scan_status": "watch",
        "reason": "test_observed",
        "f30m": f30m,
        "f1h": f1h,
        "movement_type": movement,
        "movement_next_focus": "retest",
        "market_returns_known": True,
        "movement_observation_known": True,
        "trade_qv24h": 1_000_000,
    }


def _deferred_row(symbol: str) -> dict:
    return {
        "symbol": symbol,
        "trade_symbol": f"{symbol}USDC",
        "scan_status": "deferred",
        "reason": "rest_scan_budget_deferred_live_priority_rotation",
        "f30m": 0.0,
        "f1h": 0.0,
        "movement_type": "unknown",
        "movement_next_focus": "none",
        "market_returns_known": False,
        "movement_observation_known": False,
        "trade_qv24h": 1_000_000,
    }


def test_qualified_market_context_does_not_treat_deferred_as_flat() -> None:
    rows = [_observed_row("A", 0.02, 0.03), _observed_row("B", -0.01, -0.02)]
    rows.extend(_deferred_row(f"D{i}") for i in range(8))
    out = summarize_market_context_rows(rows)
    assert out["legacy"]["positive_30m_ratio"] == 0.1
    assert out["qualified"]["positive_30m_ratio"] == 0.5
    assert out["coverage"]["return_observation_count"] == 2
    assert out["coverage"]["return_unknown_count"] == 8
    assert out["coverage"]["return_coverage_ratio"] == 0.2
    assert out["coverage"]["deferred_count"] == 8


def test_legacy_callers_without_observation_flag_remain_backward_compatible() -> None:
    rows = [
        {"f30m": 0.01, "f1h": 0.02, "movement_type": "reclaim_continuation", "movement_next_focus": "retest"},
        {"f30m": -0.01, "f1h": -0.02, "movement_type": "no_actionable_edge", "movement_next_focus": "none"},
    ]
    out = summarize_market_context_rows(rows)
    assert out["coverage"]["return_observation_count"] == 2
    assert out["qualified"]["positive_30m_ratio"] == out["legacy"]["positive_30m_ratio"] == 0.5


def test_live_market_context_requires_truthful_rolling_coverage() -> None:
    rows = [_observed_row(f"L{i}", 0.015, 0.025) for i in range(5)]
    rows.extend(_deferred_row(f"D{i}") for i in range(95))
    rolling = {
        "rows": [_observed_row(f"R{i}", 0.015, 0.025) for i in range(80)],
        "observed_count": 80, "expected_universe_count": 100, "coverage_ratio": 0.80,
    }
    snap = app._build_market_context_snapshot(rows, [], 1_000.0, False, rolling_window_snapshot=rolling)
    assert snap["legacy_positive_30m_ratio"] == 0.05
    assert snap["qualified_positive_30m_ratio"] == 1.0
    assert snap["positive_30m_ratio"] == 1.0
    assert snap["live_authority_basis"] == "rolling_observed_rows"
    assert snap["market_stress_state"] == "CONSTRUCTIVE"
    assert snap["legacy_market_stress_state"] == "COLD_SELECTIVE"


def test_market_context_docstring_declares_rolling_live_authority() -> None:
    doc = app._build_market_context_snapshot.__doc__ or ""
    assert "rolling" in doc.lower()
    assert "live market-regime authority" in doc.lower()


def test_build_scan_row_source_marks_unknown_vs_observed_explicitly() -> None:
    source = Path(app.__file__).read_text(encoding="utf-8")
    start = source.index("def build_scan_row(")
    end = source.index("worker_context = {", start)
    block = source[start:end]
    assert '"market_returns_known": False' in block
    assert '"movement_observation_known": False' in block
    assert '"market_returns_known": True' in block
    assert '"movement_observation_known": True' in block



def test_authority_registry_makes_gate_power_explicit_without_changing_gate_logic() -> None:
    assert registered_stage_count() >= 15
    canonical = authority_fields("canonical_admission")
    assert canonical["plane"] == "strategy"
    assert canonical["authority"] == "HARD_GATE"
    assert canonical["decision_effect"] == "can_block_buy"
    assert canonical["live_authority"] is True
    unknown = authority_fields("future_unregistered_stage")
    assert unknown["authority"] == "UNKNOWN"
    assert unknown["live_authority"] is False


def test_blocked_counterfactual_carries_authority_metadata() -> None:
    source = Path(app.__file__).read_text(encoding="utf-8")
    start = source.index("def _record_blocked_counterfactual_locked")
    end = source.index("def _sync_research_dataset_health_locked", start)
    block = source[start:end]
    assert '"blocked_authority": decision_authority_fields(stage)' in block
    assert 'blocked_authority=decision_authority_fields(stage)' in block

def test_behavior_freeze_keeps_live_allocation_and_staged_oco_contract() -> None:
    assert app.TRADE_BALANCE_PCT == Decimal("0.98")
    assert app.OCO_DECISION_TRIGGER_PCT == Decimal("0.012")
    assert app.FALLBACK_TARGET_MIN_PCT == Decimal("0.012")
    assert app.FALLBACK_TARGET_MAX_PCT == Decimal("0.015")
    assert app.OCO_TARGET_MIN_PCT == Decimal("0.020")
    assert app.OCO_TARGET_MAX_PCT == Decimal("0.025")
    assert app.OCO_STOP_TRIGGER_PCT == Decimal("0.010")


def main() -> None:
    tests = [value for name, value in sorted(globals().items()) if name.startswith("test_") and callable(value)]
    for test in tests:
        test()
        print(f"PASS {test.__name__}")
    print(f"TEKEL V8.23.38 architecture phase-1 regressions: {len(tests)}/{len(tests)} PASS")


if __name__ == "__main__":
    main()
