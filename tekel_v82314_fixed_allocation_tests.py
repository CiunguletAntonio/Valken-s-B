#!/usr/bin/env python3
from __future__ import annotations

from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

from tekel_v8232_execution_reliability_tests import app


def test_fixed_spend_uses_exact_98_percent_then_floors_to_cent() -> None:
    cases = {
        Decimal("14.23903243"): Decimal("13.95"),
        Decimal("100"): Decimal("98.00"),
        Decimal("1000"): Decimal("980.00"),
        Decimal("10.21"): Decimal("10.00"),
        Decimal("0"): Decimal("0.00"),
        Decimal("-5"): Decimal("0.00"),
    }
    for free, expected in cases.items():
        assert app._fixed_trade_spend_from_free_usdc(free) == expected, (free, expected)


def test_strategy_quality_cannot_reduce_fixed_allocation() -> None:
    weak_candidate = {
        "trade_path_profile": {"classification": "CONTROLLED_RETEST", "expected_mae_p50_pct": 0.20},
        "net_expectancy_profile": {"net_expectancy_pct": -1.0},
        "data_quality_profile": {"state": "DEGRADED"},
        "playbook_performance_profile": {"status": "REQUIRE_STRONGER_CONFIRMATION"},
    }
    strong_candidate = {
        "trade_path_profile": {"classification": "DIRECT_CONTINUATION", "expected_mae_p50_pct": 0.001},
        "net_expectancy_profile": {"net_expectancy_pct": 1.0},
        "data_quality_profile": {"state": "HEALTHY"},
        "playbook_performance_profile": {"status": "NORMAL"},
    }
    with patch.object(app, "DYNAMIC_POSITION_SIZING_ENABLED", True), \
         patch.object(app, "LIVE_CANARY_MAX_NOTIONAL_USDC", Decimal("1")), \
         patch.object(app, "POSITION_SIZE_MAX_RISK_PCT_OF_FREE_USDC", Decimal("0.0001")):
        weak = app._candidate_allocation_profile(weak_candidate, Decimal("100"))
        strong = app._candidate_allocation_profile(strong_candidate, Decimal("100"))
    assert Decimal(weak["spend_quote_decimal"]) == Decimal("98.00")
    assert Decimal(strong["spend_quote_decimal"]) == Decimal("98.00")
    assert weak["mode"] == strong["mode"] == "FIXED_98_PCT_FREE_USDC"


def test_legacy_caps_are_not_present_in_allocation_implementation() -> None:
    source = Path(app.__file__).read_text(encoding="utf-8")
    start = source.index("def _candidate_allocation_profile")
    end = source.index("def _realized_today_usdc_locked", start)
    function_source = source[start:end]
    forbidden = (
        "risk_cap_quote =",
        "POSITION_SIZE_MAX_RISK_PCT_OF_FREE_USDC /",
        "LIVE_CANARY_MAX_NOTIONAL_USDC > 0",
        "POSITION_SIZE_RETEST_MULTIPLIER",
        "POSITION_SIZE_DEGRADED_DATA_MULTIPLIER",
        "net_edge_quality_scaled",
    )
    for token in forbidden:
        assert token not in function_source, token


def test_capital_and_exchange_preflight_run_before_buying_state() -> None:
    source = Path(app.__file__).read_text(encoding="utf-8")
    start = source.index("def _place_buy_and_sell_for_candidate")
    end = source.index("def _place_paper_trade_for_candidate", start)
    flow = source[start:end]
    balance_at = flow.index('usdc_free = get_asset_free_balance("USDC")')
    spend_at = flow.index("_live_entry_allocation_profile_locked(usdc_free)", balance_at)
    exchange_at = flow.index("validate_trade_symbol_before_buy", spend_at)
    buying_at = flow.index('ACTIVE_TRADE.status = "BUYING"')
    assert balance_at < spend_at < exchange_at < buying_at
    assert "risk_adjusted_position_size_computed" not in flow


def test_live_configuration_disables_dynamic_and_notional_cap() -> None:
    root = Path(app.__file__).parent
    config_paths = [root / ".env.example"]
    if (root / ".env").exists():
        config_paths.insert(0, root / ".env")
    for config_path in config_paths:
        env = config_path.read_text(encoding="utf-8")
        assert "BOTAFIN_DYNAMIC_POSITION_SIZING_ENABLED=0" in env
        assert "BOTAFIN_LIVE_CANARY_MAX_NOTIONAL_USDC=0" in env
    launcher = (root / "start_live_canary_mac.sh").read_text(encoding="utf-8")
    assert "allocation: risk-capped, maximum 98% of real free USDC" in launcher
    assert "max notional: <=30 USDC" not in launcher


def test_minimum_free_balance_math_matches_fixed_policy() -> None:
    minimum_free = app._minimum_free_usdc_for_fixed_trade()
    assert minimum_free == Decimal("10.20408164")
    assert app._fixed_trade_spend_from_free_usdc(minimum_free) == Decimal("10.00")
    assert app._fixed_trade_spend_from_free_usdc(minimum_free - Decimal("0.00000001")) == Decimal("9.99")


def run() -> None:
    tests = [value for name, value in sorted(globals().items()) if name.startswith("test_") and callable(value)]
    for test in tests:
        test()
        print(f"PASS {test.__name__}")
    print(f"TEKEL V8.23.14 fixed-allocation tests passed: {len(tests)}")


if __name__ == "__main__":
    run()
