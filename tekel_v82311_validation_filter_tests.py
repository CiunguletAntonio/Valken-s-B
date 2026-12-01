#!/usr/bin/env python3
from __future__ import annotations

import os
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

from tekel_v8232_execution_reliability_tests import app
from tekel_validation_sandbox import MARKER, sanitized_environment
from tekel_test_support import endpoint_json


def _expect_runtime_error(callable_obj, contains: str) -> None:
    try:
        callable_obj()
        raise AssertionError(f"expected RuntimeError containing {contains!r}")
    except RuntimeError as exc:
        assert contains in str(exc), str(exc)


def _symbol_info(*, filters: list[dict] | None = None) -> dict:
    return {
        "symbol": "AAAUSDC",
        "status": "TRADING",
        "baseAsset": "AAA",
        "quoteAsset": "USDC",
        "baseAssetPrecision": 8,
        "quoteAssetPrecision": 8,
        "isSpotTradingAllowed": True,
        "quoteOrderQtyMarketAllowed": True,
        "orderTypes": ["MARKET", "LIMIT"],
        "filters": filters or [],
    }


def _full_filters() -> list[dict]:
    return [
        {"filterType": "PRICE_FILTER", "minPrice": "0.01", "maxPrice": "100", "tickSize": "0.01"},
        {"filterType": "LOT_SIZE", "minQty": "0.1", "maxQty": "50", "stepSize": "0.1"},
        {"filterType": "MARKET_LOT_SIZE", "minQty": "0.5", "maxQty": "20", "stepSize": "0.5"},
        {
            "filterType": "NOTIONAL",
            "minNotional": "5",
            "maxNotional": "1000",
            "applyMinToMarket": True,
            "applyMaxToMarket": True,
        },
    ]


def _daily_row(open_price: str, close_price: str) -> list:
    return [0, open_price, open_price, close_price, close_price, 0, 0, 0]


def test_extract_symbol_filters_covers_upper_bounds_and_market_lot_size() -> None:
    filters = app.extract_symbol_filters(_symbol_info(filters=_full_filters()))
    assert filters["minPrice"] == Decimal("0.01")
    assert filters["maxPrice"] == Decimal("100")
    assert filters["minQty"] == Decimal("0.1")
    assert filters["maxQty"] == Decimal("50")
    assert filters["marketStepSize"] == Decimal("0.5")
    assert filters["marketMinQty"] == Decimal("0.5")
    assert filters["marketMaxQty"] == Decimal("20")
    assert filters["minNotional"] == Decimal("5")
    assert filters["maxNotional"] == Decimal("1000")
    assert filters["applyMinToMarket"] is True
    assert filters["applyMaxToMarket"] is True


def test_market_quantity_constraints_prefer_market_filter() -> None:
    filters = app.extract_symbol_filters(_symbol_info(filters=_full_filters()))
    assert app.market_quantity_constraints(filters) == (Decimal("0.5"), Decimal("0.5"), Decimal("20"))


def test_market_quantity_constraints_fall_back_when_market_filter_disabled() -> None:
    raw = _full_filters()
    raw[2] = {"filterType": "MARKET_LOT_SIZE", "minQty": "0", "maxQty": "0", "stepSize": "0"}
    filters = app.extract_symbol_filters(_symbol_info(filters=raw))
    assert app.market_quantity_constraints(filters) == (Decimal("0.1"), Decimal("0.1"), Decimal("50"))


def test_market_sell_quantity_plan_rounds_and_caps_per_order() -> None:
    filters = app.extract_symbol_filters(_symbol_info(filters=_full_filters()))
    plan = app.build_market_sell_quantity_plan(filters, Decimal("23.27"))
    assert plan["requested_qty"] == Decimal("23.27")
    assert plan["bounded_qty"] == Decimal("20")
    assert plan["quantity"] == Decimal("20")
    assert plan["capped_by_max_qty"] is True
    assert plan["sellable"] is True
    too_small = app.build_market_sell_quantity_plan(filters, Decimal("0.49"))
    assert too_small["quantity"] == Decimal("0.0")
    assert too_small["sellable"] is False


def test_daily_filter_rejects_incomplete_history() -> None:
    with patch.object(app, "get_daily_klines", return_value=[_daily_row("1", "1")] * 3):
        _expect_runtime_error(lambda: app.symbol_had_day_over_25pct_last_3_closed("AAAUSDT"), "insufficient_history")


def test_daily_filter_rejects_malformed_or_invalid_candles() -> None:
    malformed = [[0, "1"]] + [_daily_row("1", "1")] * 3
    with patch.object(app, "get_daily_klines", return_value=malformed):
        _expect_runtime_error(lambda: app.symbol_had_day_over_25pct_last_3_closed("AAAUSDT"), "malformed_candle")
    invalid = [_daily_row("0", "1")] + [_daily_row("1", "1")] * 3
    with patch.object(app, "get_daily_klines", return_value=invalid):
        _expect_runtime_error(lambda: app.symbol_had_day_over_25pct_last_3_closed("AAAUSDT"), "invalid_ohlc")


def test_daily_filter_detects_only_closed_daily_pumps() -> None:
    rows = [
        _daily_row("1", "1.05"),
        _daily_row("1", "1.30"),
        _daily_row("1", "1.02"),
        _daily_row("1", "2.00"),  # current open candle must be ignored
    ]
    with patch.object(app, "get_daily_klines", return_value=rows):
        assert app.symbol_had_day_over_25pct_last_3_closed("AAAUSDT") is True
    current_only = [_daily_row("1", "1.05")] * 3 + [_daily_row("1", "2.00")]
    with patch.object(app, "get_daily_klines", return_value=current_only):
        assert app.symbol_had_day_over_25pct_last_3_closed("AAAUSDT") is False


def test_daily_filter_refresh_persists_unknown_and_fails_closed() -> None:
    pairs = [("AAA", "AAAUSDT", "AAAUSDC"), ("BBB", "BBBUSDT", "BBBUSDC")]
    with (
        patch.object(app, "SYMBOL_PAIRS", pairs),
        patch.object(app, "DAILY_FILTER_CACHE", {}),
        patch.object(app, "DAILY_FILTER_CACHE_TS", 0.0),
        patch.object(app, "DAILY_FILTER_CACHE_DAY_KEY", ""),
        patch.object(app, "META", {}),
        patch.object(app, "symbol_had_day_over_25pct_last_3_closed", side_effect=[RuntimeError("network"), True]),
        patch.object(app, "log_event", lambda *_a, **_k: None),
        patch.object(app, "log_event_delta", lambda *_a, **_k: None),
    ):
        app.refresh_daily_filter_cache(force=True)
        assert app.DAILY_FILTER_CACHE == {"AAAUSDT": None, "BBBUSDT": True}
        assert app.META["daily_filter_unknown_symbols"] == 1
        assert app.META["daily_filter_data_healthy"] is False
        assert app.daily_filter_block_reason("AAAUSDT") == "daily_filter_data_unavailable"
        assert app.daily_filter_block_reason("BBBUSDT") == "daily_gain_filter"
        assert app.daily_filter_block_reason("MISSINGUSDT") == "daily_filter_data_unavailable"


def test_buy_preflight_enforces_market_notional_bounds() -> None:
    info = _symbol_info(filters=_full_filters())
    with patch.object(app, "_get_symbol_info", return_value=info):
        _expect_runtime_error(lambda: app.validate_trade_symbol_before_buy("AAAUSDC", Decimal("4.99")), "below MARKET minNotional")
        _expect_runtime_error(lambda: app.validate_trade_symbol_before_buy("AAAUSDC", Decimal("1000.01")), "above MARKET maxNotional")
        app.validate_trade_symbol_before_buy("AAAUSDC", Decimal("100"))


def test_buy_preflight_respects_notional_market_flags() -> None:
    raw = _full_filters()
    raw[-1] = {
        "filterType": "NOTIONAL",
        "minNotional": "50",
        "maxNotional": "60",
        "applyMinToMarket": False,
        "applyMaxToMarket": False,
    }
    with patch.object(app, "_get_symbol_info", return_value=_symbol_info(filters=raw)):
        app.validate_trade_symbol_before_buy("AAAUSDC", Decimal("1"))
        app.validate_trade_symbol_before_buy("AAAUSDC", Decimal("1000"))


def test_limit_sell_plan_enforces_qty_price_and_notional_upper_bounds() -> None:
    info = _symbol_info(filters=_full_filters())
    with patch.object(app, "_get_symbol_info", return_value=info):
        _expect_runtime_error(lambda: app._build_sell_plan("AAAUSDC", Decimal("51"), Decimal("1")), "above maxQty")
        _expect_runtime_error(lambda: app._build_sell_plan("AAAUSDC", Decimal("10"), Decimal("100")), "above maxPrice")
        _expect_runtime_error(lambda: app._build_sell_plan("AAAUSDC", Decimal("0.1"), Decimal("1")), "below minNotional")
        _expect_runtime_error(lambda: app._build_sell_plan("AAAUSDC", Decimal("20"), Decimal("50")), "above maxNotional")


def test_limit_sell_plan_returns_tick_and_lot_aligned_values() -> None:
    info = _symbol_info(filters=_full_filters())
    with patch.object(app, "_get_symbol_info", return_value=info):
        qty, price = app._build_sell_plan("AAAUSDC", Decimal("10.09"), Decimal("2"), Decimal("0.012"))
    assert qty == Decimal("10.0")
    assert price == Decimal("2.03")


def test_market_exit_paths_use_shared_market_quantity_plan() -> None:
    source = Path(app.__file__).read_text(encoding="utf-8")
    assert source.count("validate_market_sell_order(") >= 3  # definition + pre-cancel + pre-submit
    assert "market_exit_quantity_capped_by_market_lot_size" in source
    timeout_body = source[source.index("def force_market_sell_after_timeout"):source.index("def ", source.index("def force_market_sell_after_timeout") + 4)]
    assert "exit_active_trade_with_market_sell(" in timeout_body
    assert "place_spot_order(" not in timeout_body


def test_release_validation_is_disposable_and_scrubs_inherited_secrets() -> None:
    root = Path(__file__).resolve().parent
    script = (root / "validate_release.sh").read_text(encoding="utf-8")
    assert "tekel_validation_sandbox.py" in script
    assert "compileall" not in script
    assert "tekel_compile_check.py" in script
    with patch.dict(os.environ, {"BINANCE_API_KEY": "secret", "BOTAFIN_TEST_SECRET": "secret", "API_KEY": "secret"}, clear=False):
        env = sanitized_environment(root)
    assert env[MARKER] == "1"
    assert env["BINANCE_TRADING_ENABLED"] == "0"
    assert env["BOTAFIN_PAPER_TRADING_ENABLED"] == "0"
    assert "BINANCE_API_KEY" not in env
    assert "BOTAFIN_TEST_SECRET" not in env
    assert "API_KEY" not in env



def test_notional_filters_keep_limit_and_market_constraints_separate() -> None:
    raw = [
        {"filterType": "MIN_NOTIONAL", "minNotional": "10", "applyToMarket": False},
        {
            "filterType": "NOTIONAL",
            "minNotional": "5",
            "maxNotional": "500",
            "applyMinToMarket": True,
            "applyMaxToMarket": False,
        },
    ]
    filters = app.extract_symbol_filters(_symbol_info(filters=raw))
    assert filters["minNotional"] == Decimal("10")
    assert filters["maxNotional"] == Decimal("500")
    assert filters["marketMinNotional"] == Decimal("5")
    assert filters["marketMaxNotional"] == Decimal("0")


def test_daily_filter_retries_only_unknown_symbols_without_resetting_full_ttl() -> None:
    pairs = [("AAA", "AAAUSDT", "AAAUSDC"), ("BBB", "BBBUSDT", "BBBUSDC")]
    calls: list[str] = []

    def evaluate(symbol: str) -> bool:
        calls.append(symbol)
        if symbol == "AAAUSDT" and calls.count(symbol) == 1:
            raise RuntimeError("transient")
        return symbol == "BBBUSDT"

    with (
        patch.object(app, "SYMBOL_PAIRS", pairs),
        patch.object(app, "DAILY_FILTER_CACHE", {}),
        patch.object(app, "DAILY_FILTER_CACHE_TS", 0.0),
        patch.object(app, "DAILY_FILTER_CACHE_DAY_KEY", ""),
        patch.object(app, "DAILY_FILTER_UNKNOWN_RETRY_TS", 0.0),
        patch.object(app, "META", {}),
        patch.object(app.time, "time", side_effect=[1000.0, 1301.0]),
        patch.object(app, "symbol_had_day_over_25pct_last_3_closed", side_effect=evaluate),
        patch.object(app, "log_event", lambda *_a, **_k: None),
        patch.object(app, "log_event_delta", lambda *_a, **_k: None),
    ):
        app.refresh_daily_filter_cache(force=True)
        assert app.DAILY_FILTER_CACHE == {"AAAUSDT": None, "BBBUSDT": True}
        assert app.DAILY_FILTER_CACHE_TS == 1000.0
        app.refresh_daily_filter_cache(force=False)
        assert calls == ["AAAUSDT", "BBBUSDT", "AAAUSDT"]
        assert app.DAILY_FILTER_CACHE == {"AAAUSDT": False, "BBBUSDT": True}
        assert app.DAILY_FILTER_CACHE_TS == 1000.0
        assert app.DAILY_FILTER_UNKNOWN_RETRY_TS == 1301.0
        assert app.META["daily_filter_last_refresh_scope"] == "unknown_retry"


def test_buy_preflight_rejects_unprotectable_estimated_base_quantity() -> None:
    info = _symbol_info(filters=_full_filters())
    with patch.object(app, "_get_symbol_info", return_value=info):
        _expect_runtime_error(
            lambda: app.validate_trade_symbol_before_buy("AAAUSDC", Decimal("100"), Decimal("4")),
            "above marketMaxQty",
        )

    raw = _full_filters()
    raw[2] = {"filterType": "MARKET_LOT_SIZE", "minQty": "0.5", "maxQty": "200", "stepSize": "0.5"}
    with patch.object(app, "_get_symbol_info", return_value=_symbol_info(filters=raw)):
        _expect_runtime_error(
            lambda: app.validate_trade_symbol_before_buy("AAAUSDC", Decimal("100"), Decimal("1")),
            "cannot be protected by one LIMIT SELL",
        )


def test_central_limit_and_oco_validators_enforce_exchange_alignment() -> None:
    info = _symbol_info(filters=_full_filters())
    with patch.object(app, "_get_symbol_info", return_value=info):
        _expect_runtime_error(
            lambda: app.validate_limit_sell_order("AAAUSDC", Decimal("10.05"), Decimal("2.03"), context="test"),
            "not aligned to stepSize",
        )
        _expect_runtime_error(
            lambda: app.validate_limit_sell_order("AAAUSDC", Decimal("10"), Decimal("2.031"), context="test"),
            "not aligned to tickSize",
        )
        app.validate_oco_sell_order(
            "AAAUSDC", Decimal("10"), Decimal("3.00"), Decimal("2.00"), Decimal("1.99")
        )
        _expect_runtime_error(
            lambda: app.validate_oco_sell_order(
                "AAAUSDC", Decimal("10"), Decimal("3.00"), Decimal("2.005"), Decimal("1.99")
            ),
            "OCO stop price not aligned",
        )


def test_flask_routes_register_and_render_under_installed_runtime() -> None:
    # Use the real Flask test client when Flask is installed; retain the
    # historical dependency-stub fallback for a deliberately minimal audit
    # interpreter. This prevents a stub-only PASS from masking runtime defects.
    health = endpoint_json(app, "/api/health")
    assert health.get("version") == app.APP_VERSION
    endpoint_json(app, "/api/state")

def run() -> None:
    tests = [value for name, value in sorted(globals().items()) if name.startswith("test_") and callable(value)]
    for test in tests:
        test()
    print({"tekel_v82311_validation_filter_tests": "ok", "tests": len(tests)})


if __name__ == "__main__":
    run()
