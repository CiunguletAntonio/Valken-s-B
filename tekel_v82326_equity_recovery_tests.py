#!/usr/bin/env python3
"""Compatibility regressions retained from V8.23.26 under V8.23.27 adaptive recovery semantics."""
from __future__ import annotations

from contextlib import contextmanager
from decimal import Decimal
from typing import Any, Iterator
import json
import tempfile
from pathlib import Path
from unittest.mock import patch

import app
from tekel_adaptive_hold_engine import evaluate_adaptive_hold
from tekel_state_schema import CURRENT_SCHEMA_VERSION, migrate_state_payload


@contextmanager
def patched(**values: Any) -> Iterator[None]:
    previous = {name: getattr(app, name) for name in values}
    try:
        for name, value in values.items():
            setattr(app, name, value)
        yield
    finally:
        for name, value in previous.items():
            setattr(app, name, value)


def reset_equity() -> None:
    app.EQUITY_HIGH_WATERMARK_USDC = 100.0
    app.LAST_EQUITY_USDC = 100.0
    app.LAST_EQUITY_CHECK_TS = 0.0
    app.EQUITY_DRAWDOWN_PCT = 0.0
    app.EQUITY_DRAWDOWN_STOP_UNTIL_TS = 0.0
    app.EQUITY_DRAWDOWN_EPISODE_ACTIVE = False
    app.EQUITY_DRAWDOWN_BREACH_TS = 0.0
    app.EQUITY_DRAWDOWN_BREACH_EQUITY_USDC = 0.0
    app.EQUITY_DRAWDOWN_REARM_ANCHOR_USDC = 0.0
    app.EQUITY_DRAWDOWN_EPISODE_FLOOR_USDC = 0.0
    app.EQUITY_DRAWDOWN_LAST_REARM_TS = 0.0
    app.EQUITY_DRAWDOWN_REARM_COUNT = 0
    app.EQUITY_DRAWDOWN_RECOVERY_MODE_ENTERED_TS = 0.0
    app.EQUITY_DATA_HEALTHY = True
    app.EQUITY_LAST_ERROR = ""


def snap(value: str):
    return {"equity_usdc": Decimal(value), "components": [], "unresolved": []}


def base_patch(equity: str):
    return patched(
        EQUITY_DRAWDOWN_GUARD_ENABLED=True,
        EQUITY_MAX_DRAWDOWN_PCT=Decimal("-0.08"),
        EQUITY_DRAWDOWN_RECOVERY_CLEAR_PCT=Decimal("-0.06"),
        EQUITY_DRAWDOWN_REARM_DELTA_PCT=Decimal("0.02"),
        EQUITY_DRAWDOWN_COOLDOWN_SEC=100,
        EQUITY_FAIL_ON_UNRESOLVED_ASSETS=True,
        _account_equity_usdc_snapshot=lambda: snap(equity),
        save_runtime_state_locked=lambda *a, **k: True,
        log_event=lambda *a, **k: None,
    )


def test_breach_arms_once_and_refresh_does_not_slide_deadline() -> None:
    reset_equity()
    with base_patch("90"), patch.object(app.time, "time", return_value=1000.0):
        first = app.refresh_equity_drawdown_guard(force=True)
    assert first["mode"] == "RECOVERY_TRADING"
    assert app.EQUITY_DRAWDOWN_STOP_UNTIL_TS == 0.0
    with base_patch("90"), patch.object(app.time, "time", return_value=1060.0):
        second = app.refresh_equity_drawdown_guard(force=True)
    assert second["mode"] == "RECOVERY_TRADING"
    assert app.EQUITY_DRAWDOWN_STOP_UNTIL_TS == 0.0, "ordinary equity drawdown must not become a fixed/sliding blackout"


def test_expired_adaptive_cooldown_cannot_bypass_live_equity_limit() -> None:
    reset_equity()
    with base_patch("90"), patch.object(app.time, "time", return_value=1000.0):
        app.refresh_equity_drawdown_guard(force=True)
    with base_patch("90"), patch.object(app.time, "time", return_value=1101.0):
        out = app.refresh_equity_drawdown_guard(force=True)
    assert out["mode"] == "RECOVERY_TRADING"
    assert app.EQUITY_DRAWDOWN_EPISODE_ACTIVE is True
    assert app.EQUITY_DRAWDOWN_STOP_UNTIL_TS == 0.0
    with patched(
        AUTO_TRADING_ENABLED=True, STARTUP_RECONCILED=True, STATE_RECOVERY_REQUIRED=False,
        STATE_PERSISTENCE_HEALTHY=True, CLOSE_EFFECTS_OUTBOX={}, EQUITY_DRAWDOWN_GUARD_ENABLED=True,
        EQUITY_REQUIRE_FRESH_FOR_BUY=True, EQUITY_DATA_HEALTHY=True,
        LIVE_CANARY_MAX_CLOSED_TRADES=0, GLOBAL_RISK_GUARD_ENABLED=False,
        DAILY_RISK_GUARD_ENABLED=False, POST_LOSS_COOLDOWN_ENABLED=False,
    ), patch.object(app.time, "time", return_value=1101.0):
        assert app.trade_start_block_reason_locked() == "live_equity_drawdown_entry_limit"


def test_material_new_equity_low_rearms_new_bounded_cooldown() -> None:
    reset_equity()
    with base_patch("90"), patch.object(app.time, "time", return_value=1000.0):
        app.refresh_equity_drawdown_guard(force=True)
    with base_patch("87"), patch.object(app.time, "time", return_value=1101.0):
        out = app.refresh_equity_drawdown_guard(force=True)
    assert out["mode"] == "RECOVERY_TRADING"
    assert app.EQUITY_DRAWDOWN_REARM_COUNT == 0
    assert app.EQUITY_DRAWDOWN_STOP_UNTIL_TS == 0.0
    assert app.EQUITY_DRAWDOWN_REARM_ANCHOR_USDC == 90.0


def test_recovery_hysteresis_closes_episode() -> None:
    reset_equity()
    with base_patch("90"), patch.object(app.time, "time", return_value=1000.0):
        app.refresh_equity_drawdown_guard(force=True)
    with base_patch("95"), patch.object(app.time, "time", return_value=1050.0):
        out = app.refresh_equity_drawdown_guard(force=True)
    assert out["mode"] == "NORMAL"
    assert app.EQUITY_DRAWDOWN_EPISODE_ACTIVE is False
    assert app.EQUITY_DRAWDOWN_STOP_UNTIL_TS == 0.0


def test_v9_state_migrates_to_persistent_equity_episode_contract() -> None:
    payload = {
        "schema_version": 9, "active_trade": {}, "trade_history": [], "global_risk_recent_results": [],
        "close_effects_outbox": {}, "post_sell_continuation": {}, "post_loss_recovery": {},
        "equity_drawdown_pct": -0.085, "equity_drawdown_stop_until_ts": 2000.0,
        "last_equity_usdc": 91.5,
    }
    out, audit = migrate_state_payload(payload)
    assert CURRENT_SCHEMA_VERSION == 12
    assert out["schema_version"] == 12
    assert out["equity_drawdown_episode_active"] is True
    assert out["equity_drawdown_rearm_anchor_usdc"] == 91.5
    assert "v9_to_v10_bounded_equity_drawdown_episode_state" in audit["migrations_applied"]


def test_legacy_sliding_stop_is_repaired_on_real_runtime_state_load() -> None:
    reset_equity()
    fixed_now = 100_000.0
    legacy = {
        "schema_version": 9,
        "active_trade": {},
        "trade_history": [],
        "global_risk_recent_results": [],
        "close_effects_outbox": {},
        "post_sell_continuation": {},
        "post_loss_recovery": {},
        "playbook_performance_ledger": {},
        "last_realized_trade_ts": 1_000.0,
        "last_realized_pnl_pct": -0.04,
        "consecutive_losses": 2,
        "post_loss_cooldown_until_ts": 0.0,
        "daily_risk_day_key": "1970-01-02",
        "daily_risk_realized_pnl_pct": 0.0,
        "daily_risk_closed_trades": 0,
        "daily_risk_losing_trades": 0,
        "daily_risk_stop_until_ts": 0.0,
        "daily_risk_stop_reason": "",
        "global_risk_stop_until_ts": 0.0,
        "global_risk_stop_reason": "",
        "binance_rate_limit_cooldown_until_ts": 0.0,
        "binance_rate_limit_cooldown_reason": "",
        "equity_high_watermark_usdc": 100.0,
        "last_equity_usdc": 91.0,
        "last_equity_check_ts": 99_900.0,
        "equity_drawdown_pct": -0.09,
        # Legacy bug: every refresh had pushed this to now + 24h.
        "equity_drawdown_stop_until_ts": fixed_now + 86_400.0,
    }
    with tempfile.TemporaryDirectory() as td:
        state = Path(td) / "state.json"
        state.write_text(json.dumps(legacy), encoding="utf-8")
        with patched(
            STATE_FILE=state,
            LEGACY_STATE_FILE=Path(td) / "legacy.json",
            EQUITY_DRAWDOWN_COOLDOWN_SEC=86_400,
            EQUITY_DRAWDOWN_LEGACY_MIGRATION_GRACE_SEC=1_800,
            GLOBAL_RISK_ROLLING_WINDOW=8,
            log_event=lambda *a, **k: None,
            flush_close_effects_outbox_once=lambda: None,
            persist_runtime_state=lambda *a, **k: True,
        ), patch.object(app.time, "time", return_value=fixed_now):
            app.load_runtime_state_from_disk()
    assert app.EQUITY_DRAWDOWN_EPISODE_ACTIVE is True
    assert app.EQUITY_DRAWDOWN_STOP_UNTIL_TS == 0.0
    assert app.EQUITY_DRAWDOWN_RECOVERY_MODE_ENTERED_TS >= 1_000.0
    assert app._equity_drawdown_mode(fixed_now) == "RECOVERY_TRADING"


def test_recovery_ui_contract_exposes_distinct_operational_states() -> None:
    html = (Path(app.__file__).parent / "templates" / "index.html").read_text(encoding="utf-8")
    assert 'label: "Cooldown risc"' not in html
    assert 'label: "Recovery selectiv"' in html
    assert 'label: "Recovery defensiv"' in html
    assert 'equity_drawdown_mode' in html


def test_cold_market_is_not_blanket_excuse_for_failed_trade_after_base_hold() -> None:
    cfg = app._adaptive_hold_config()
    row = evaluate_adaptive_hold(
        {
            "age_sec": 5 * 3600, "unrealized_pct": -0.026, "max_unrealized_pct": 0.001,
            "min_unrealized_pct": -0.030, "thesis_health": "failed", "thesis_progress_state": "FAILED",
        },
        {
            "tape_available": True, "depth_available": True, "tape_trades_30s": 30,
            "tape_buy_ratio_3s": 0.35, "tape_buy_ratio_10s": 0.40,
            "tape_sell_pressure": True, "depth_sell_pressure": True, "depth_fading_now": True,
        },
        {"market_heat": "cold_distribution", "positive_30m_ratio": 0.03, "positive_1h_ratio": 0.04, "weak_1h_count": 30, "pairs_seen": 100},
        {}, cfg,
    )
    assert row["market"]["shock"] is True
    assert row["market_recovery_supported"] is False
    assert row["market_responsible"] is False
    assert row["action"] == "exit"
    assert "early_multi_factor_structural_invalidation" in row["exit_reason_codes"]


def main() -> None:
    tests = [value for name, value in sorted(globals().items()) if name.startswith("test_") and callable(value)]
    for test in tests:
        test()
    print(f"V8.23.26 compatibility regressions under V8.23.27: {len(tests)}/{len(tests)} PASS")


if __name__ == "__main__":
    main()
