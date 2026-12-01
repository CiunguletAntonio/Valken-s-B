#!/usr/bin/env python3
from __future__ import annotations

import json
import tempfile
from dataclasses import asdict
from pathlib import Path
from typing import Any
from unittest.mock import patch

from tekel_v8232_execution_reliability_tests import app, noop, patched, reset

VERSION = "TEKEL_V8_23_43_8_STREAM_TIME_ADMISSION_CONTRACTS"


def _fake_live_symbol() -> dict[str, Any]:
    return {
        "symbol": "BTCUSDC",
        "status": "TRADING",
        "baseAsset": "BTC",
        "quoteAsset": "USDC",
        "isSpotTradingAllowed": True,
        "filters": [],
    }


def _stale_aaa_trade() -> Any:
    return app.ActiveTrade(
        status="SELLING",
        symbol="AAAUSDC",
        base_asset="AAA",
        scan_symbol="AAAUSDT",
        buy_ts=1700000000.0,
        buy_price=10.784313725490197,
        buy_qty=10.0,
        gross_buy_qty=10.0,
        net_buy_qty=10.0,
        available_base_qty=10.0,
        protected_qty=10.0,
        sell_order_id=840,
        sell_client_order_id="revsell_AAA_1700000000",
        sell_order_status="NEW",
        target_sell_price=11.0,
        recovered_position=True,
    )


def test_invalid_persisted_symbol_zero_exposure_clears_without_symbol_query() -> None:
    reset()
    app.ACTIVE_TRADE = _stale_aaa_trade()
    app.EXCHANGE_SYMBOLS = {"BTCUSDC": _fake_live_symbol()}
    query_called = {"value": False}
    events: list[tuple[str, str, dict[str, Any]]] = []

    def forbidden_query(*_args: Any, **_kwargs: Any) -> dict[str, Any]:
        query_called["value"] = True
        raise AssertionError("invalid persisted symbol must be resolved from full-account truth before /api/v3/order")

    app.STARTUP_RECONCILED = False
    app.STARTUP_RECONCILE_IN_PROGRESS = False
    with patched(
        AUTO_TRADING_ENABLED=True,
        query_order=forbidden_query,
        get_open_orders=lambda: [],
        get_account_info=lambda: {"balances": [{"asset": "USDC", "free": "100", "locked": "0"}]},
        _recover_live_position_from_account_balances=lambda *_a, **_k: False,
        save_runtime_state_locked=lambda *_a, **_k: True,
        log_event=lambda level, event, **fields: events.append((level, event, fields)),
        log_event_delta=lambda *_a, **_k: None,
    ):
        app.reconcile_active_trade_on_startup()

    assert query_called["value"] is False
    assert app.STARTUP_RECONCILED is True
    assert app.ACTIVE_TRADE.status == "IDLE"
    assert app.ACTIVE_TRADE.symbol == ""
    assert app.STATE_RECOVERY_REQUIRED is False
    assert any(event == "startup_invalid_persisted_symbol_cleared" for _, event, _ in events)


def test_invalid_persisted_symbol_with_material_balance_stays_fail_closed() -> None:
    reset()
    app.ACTIVE_TRADE = _stale_aaa_trade()
    app.EXCHANGE_SYMBOLS = {"BTCUSDC": _fake_live_symbol()}
    with patched(
        get_open_orders=lambda: [],
        get_account_info=lambda: {"balances": [{"asset": "AAA", "free": "10", "locked": "0"}]},
        save_runtime_state_locked=lambda *_a, **_k: True,
        log_event=noop,
    ):
        handled = app._reconcile_persisted_symbol_absent_from_exchange_universe(app.asdict(app.ACTIVE_TRADE))

    assert handled is True
    assert app.ACTIVE_TRADE.status == "STATE_RECOVERY_REQUIRED"
    assert app.STATE_RECOVERY_REQUIRED is True
    assert app.STATE_RECOVERY_REASON == "startup_persisted_symbol_absent_exchange_universe_with_exposure"
    assert app.ACTIVE_TRADE.symbol == "AAAUSDC"


def test_test_process_runtime_directory_is_not_distribution_logs() -> None:
    assert app.TEST_RUNTIME is True
    assert app.RUNTIME_PROVENANCE_KIND == "test"
    assert app.LOG_DIR.resolve() != (app.BASE_DIR / "logs").resolve()


def test_persisted_state_records_runtime_provenance() -> None:
    reset()
    captured: dict[str, Any] = {}

    def capture_write(_path: Path, _tmp: Path, payload: dict[str, Any], mode: int = 0o600) -> None:
        captured.update(payload)

    fake_usage = type("Usage", (), {"free": 10 * 1024 * 1024 * 1024})()
    with patched(_atomic_write_json_file=capture_write, log_event=noop), patch.object(app.shutil, "disk_usage", lambda _p: fake_usage):
        with app.STATE_LOCK:
            assert app.save_runtime_state_locked("test_provenance") is True

    provenance = captured.get("runtime_provenance")
    assert isinstance(provenance, dict)
    assert provenance.get("kind") == "test"
    assert provenance.get("app_version") == VERSION
    assert Path(str(provenance.get("runtime_dir"))).resolve() == app.LOG_DIR.resolve()



def test_unmarked_legacy_test_state_loaded_from_disk_is_cleared_by_exchange_truth() -> None:
    """Regression for the exact V8.23.35 release incident.

    Older contaminated artifacts have no runtime_provenance marker, so they must
    first load exactly as a legacy runtime state and then be resolved only from
    live exchange truth.  A nonexistent persisted symbol plus zero account
    exposure is stale local state, not a real position.
    """
    reset()
    stale = _stale_aaa_trade()
    with tempfile.TemporaryDirectory(prefix="tekel_v82336_legacy_state_") as td:
        state_path = Path(td) / "botafin_state.json"
        legacy_path = Path(td) / "state.json"
        state_path.write_text(
            json.dumps({
                "schema_version": int(app.CURRENT_SCHEMA_VERSION),
                "active_trade": asdict(stale),
                "trade_history": [],
            }),
            encoding="utf-8",
        )
        with patched(
            STATE_FILE=state_path,
            LEGACY_STATE_FILE=legacy_path,
            log_event=noop,
            flush_close_effects_outbox_once=noop,
        ):
            app.load_runtime_state_from_disk()

    assert app.ACTIVE_TRADE.status == "SELLING"
    assert app.ACTIVE_TRADE.symbol == "AAAUSDC"
    assert app.ACTIVE_TRADE.sell_order_id == 840

    app.EXCHANGE_SYMBOLS = {"BTCUSDC": _fake_live_symbol()}
    query_called = {"value": False}

    def forbidden_query(*_args: Any, **_kwargs: Any) -> dict[str, Any]:
        query_called["value"] = True
        raise AssertionError("legacy impossible symbol must be resolved before symbol-specific order query")

    app.STARTUP_RECONCILED = False
    app.STARTUP_RECONCILE_IN_PROGRESS = False
    with patched(
        AUTO_TRADING_ENABLED=True,
        query_order=forbidden_query,
        get_open_orders=lambda: [],
        get_account_info=lambda: {"balances": [{"asset": "USDC", "free": "100", "locked": "0"}]},
        _recover_live_position_from_account_balances=lambda *_a, **_k: False,
        save_runtime_state_locked=lambda *_a, **_k: True,
        log_event=noop,
        log_event_delta=lambda *_a, **_k: None,
    ):
        app.reconcile_active_trade_on_startup()

    assert query_called["value"] is False
    assert app.STARTUP_RECONCILED is True
    assert app.ACTIVE_TRADE.status == "IDLE"
    assert app.ACTIVE_TRADE.symbol == ""
    assert app.STATE_RECOVERY_REQUIRED is False


def test_test_runtime_cannot_become_live_even_with_credentials() -> None:
    reset()
    with patched(
        AUTO_TRADING_ENABLED=True,
        LIVE_TRADING_REQUESTED=True,
        LIVE_TRADING_CONFIRMED=True,
        CREDENTIALS_READY=True,
        TEST_RUNTIME=True,
        VALIDATION_SANDBOX=False,
    ):
        try:
            app.assert_live_credentials_ready()
        except RuntimeError as exc:
            assert "forbidden in TEKEL test/validation runtime isolation mode" in str(exc)
        else:
            raise AssertionError("test runtime must never be allowed to become a live Binance runtime")

def test_version_contract() -> None:
    assert app.APP_VERSION == VERSION


def main() -> None:
    tests = [value for name, value in sorted(globals().items()) if name.startswith("test_") and callable(value)]
    for test in tests:
        test()
    print({"tekel_v82336_release_state_isolation_tests": "ok", "tests": len(tests)})


if __name__ == "__main__":
    main()
