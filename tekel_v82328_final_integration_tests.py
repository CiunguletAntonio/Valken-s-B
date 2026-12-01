#!/usr/bin/env python3
"""V8.23.28 final integration regressions.

These tests close the last cross-mode risk inconsistency found during the final
release audit: paper trading must keep a physically separate ledger while using
the same adaptive post-loss semantics as live trading.
"""
from __future__ import annotations

import json
import os
import subprocess
import tempfile
from contextlib import contextmanager
from decimal import Decimal
from pathlib import Path
from typing import Any, Iterator

import app
from tekel_paper_engine import PaperEngine


@contextmanager
def patched_app(**values: Any) -> Iterator[None]:
    previous = {name: getattr(app, name) for name in values}
    try:
        for name, value in values.items():
            setattr(app, name, value)
        yield
    finally:
        for name, value in previous.items():
            setattr(app, name, value)


def _engine(td: str, **kwargs: Any) -> PaperEngine:
    return PaperEngine(
        Path(td) / "paper_state.json",
        Path(td) / "paper_journal.jsonl",
        starting_usdc=Decimal("100"),
        fee_rate=Decimal("0"),
        slippage_pct=Decimal("0"),
        max_daily_closed_trades=0,
        max_daily_losing_trades=0,
        **kwargs,
    )


def _close_loss(engine: PaperEngine, *, buy_ts: float, sell_ts: float, sell_price: str = "9.6") -> dict[str, Any]:
    engine.buy(
        symbol="AAAUSDC",
        base_asset="AAA",
        market_price=Decimal("10"),
        spend_usdc=Decimal("98"),
        target_pct=Decimal("0.012"),
        stop_pct=Decimal("-0.05"),
        ts=buy_ts,
    )
    return engine.sell(market_price=Decimal(sell_price), reason="test_loss", ts=sell_ts)


def test_release_identity_retains_v82328_integration_contracts() -> None:
    assert app.APP_VERSION == "TEKEL_V8_23_43_8_STREAM_TIME_ADMISSION_CONTRACTS"


def test_single_paper_loss_does_not_blackout_trading() -> None:
    with tempfile.TemporaryDirectory() as td:
        engine = _engine(td)
        closed = _close_loss(engine, buy_ts=1000.0, sell_ts=1100.0)
        assert closed["realized_net_pnl_pct"] < -0.035
        assert engine.consecutive_losses == 1
        assert engine.risk_block_reason(now=1101.0) == ""
        snap = engine.snapshot()
        assert float(snap["last_realized_pnl_pct"]) < -0.035
        assert len(snap["recent_results"]) == 1


def test_paper_profile_uses_paper_ledger_not_live_loss_globals() -> None:
    with tempfile.TemporaryDirectory() as td:
        engine = _engine(td)
        # Poison live globals. Paper scope must remain NORMAL before a paper loss.
        with patched_app(
            PAPER_TRADING_ENABLED=True,
            AUTO_TRADING_ENABLED=False,
            PAPER_ENGINE=engine,
            LAST_REALIZED_TRADE_TS=1099.0,
            LAST_REALIZED_PNL_PCT=-0.50,
            CONSECUTIVE_LOSSES=9,
            DAILY_RISK_REALIZED_PNL_PCT=-0.50,
            DAILY_RISK_LOSING_TRADES=9,
            EQUITY_DRAWDOWN_PCT=-0.50,
            EQUITY_DRAWDOWN_EPISODE_ACTIVE=True,
            EQUITY_DRAWDOWN_REARM_COUNT=9,
        ):
            before = app._current_adaptive_risk_recovery_profile_locked(1100.0)
            assert before["risk_scope"] == "paper"
            assert before["state"] == "NORMAL", before
            _close_loss(engine, buy_ts=1101.0, sell_ts=1200.0)
            after = app._current_adaptive_risk_recovery_profile_locked(1201.0)
            assert after["risk_scope"] == "paper"
            assert after["state"] == "DEFENSIVE", after
            assert after["hard_block"] is False


def test_live_profile_never_consumes_paper_loss_ledger() -> None:
    with tempfile.TemporaryDirectory() as td:
        engine = _engine(td)
        _close_loss(engine, buy_ts=1000.0, sell_ts=1100.0)
        with patched_app(
            PAPER_TRADING_ENABLED=True,
            AUTO_TRADING_ENABLED=True,
            PAPER_ENGINE=engine,
            LAST_REALIZED_TRADE_TS=0.0,
            LAST_REALIZED_PNL_PCT=0.0,
            CONSECUTIVE_LOSSES=0,
            DAILY_RISK_REALIZED_PNL_PCT=0.0,
            DAILY_RISK_LOSING_TRADES=0,
            EQUITY_DRAWDOWN_PCT=0.0,
            EQUITY_DRAWDOWN_EPISODE_ACTIVE=False,
            EQUITY_DRAWDOWN_REARM_COUNT=0,
            GLOBAL_RISK_RECENT_RESULTS=[],
        ):
            profile = app._current_adaptive_risk_recovery_profile_locked(1200.0)
            assert profile["risk_scope"] == "live"
            assert profile["state"] == "NORMAL", profile


def test_repeated_paper_losses_arm_bounded_hard_halt_only() -> None:
    with tempfile.TemporaryDirectory() as td:
        engine = _engine(
            td,
            max_drawdown_pct=Decimal("-0.90"),
            max_daily_realized_loss_pct=Decimal("-0.90"),
            stop_after_consecutive_losses=3,
            hard_halt_sec=7200,
        )
        # Use a moderate 2% loss so two losses do not trip any other hard rule.
        for idx in range(3):
            buy_ts = 1000.0 + idx * 100.0
            engine.buy(
                symbol="AAAUSDC", base_asset="AAA", market_price=Decimal("10"),
                spend_usdc=min(Decimal("20"), engine.free_usdc),
                target_pct=Decimal("0.012"), stop_pct=Decimal("-0.05"), ts=buy_ts,
            )
            engine.sell(market_price=Decimal("9.8"), reason="test_loss", ts=buy_ts + 10.0)
        last_ts = engine.last_realized_trade_ts
        assert engine.risk_block_reason(now=last_ts + 1.0) == "paper_consecutive_loss_hard_halt_active"
        assert engine.risk_block_reason(now=last_ts + 7201.0) == ""


def test_paper_risk_ledger_survives_restart_without_live_state() -> None:
    with tempfile.TemporaryDirectory() as td:
        engine = _engine(td)
        _close_loss(engine, buy_ts=1000.0, sell_ts=1100.0)
        restarted = _engine(td)
        snap = restarted.snapshot()
        assert snap["schema_version"] == 4
        assert snap["consecutive_losses"] == 1
        assert float(snap["last_realized_trade_ts"]) == 1100.0
        assert float(snap["last_realized_pnl_pct"]) < -0.035
        assert len(snap["recent_results"]) == 1


def test_future_paper_state_schema_fails_closed() -> None:
    with tempfile.TemporaryDirectory() as td:
        state = Path(td) / "paper_state.json"
        journal = Path(td) / "paper_journal.jsonl"
        state.write_text(json.dumps({"schema_version": PaperEngine.STATE_SCHEMA_VERSION + 1}), encoding="utf-8")
        engine = PaperEngine(state, journal, starting_usdc=Decimal("100"))
        snap = engine.snapshot()
        assert snap["recovery_required"] is True
        assert snap["state_healthy"] is False
        assert "newer_than_supported" in snap["last_state_error"]
        assert engine.risk_block_reason() == "paper_state_recovery_required"


def test_app_paper_engine_constructor_disables_legacy_daily_count_blackouts() -> None:
    source = Path(app.__file__).read_text(encoding="utf-8")
    ctor = source[source.index("PAPER_ENGINE = PaperEngine("): source.index("RESEARCH_OUTCOME_TRACKER = ResearchOutcomeTracker(")]
    assert "max_drawdown_pct=ADAPTIVE_RISK_HARD_EQUITY_DRAWDOWN_PCT" in ctor
    assert "max_daily_realized_loss_pct=ADAPTIVE_RISK_HARD_DAILY_NET_PCT" in ctor
    assert "max_daily_closed_trades=0" in ctor
    assert "max_daily_losing_trades=0" in ctor
    assert "hard_halt_sec=ADAPTIVE_RISK_HARD_HALT_SEC" in ctor


def test_canary_preflight_validates_effective_process_env_and_endpoint_security() -> None:
    source = Path("start_live_canary_mac.sh").read_text(encoding="utf-8")
    assert "env.update({str(k): clean(v) for k, v in os.environ.items()})" in source
    assert "validate_live_endpoint_security" in source
    for contract in (
        "BOTAFIN_WS_SSL_VERIFY",
        "BOTAFIN_PERSISTENCE_FAIL_CLOSED_ENABLED",
        "BOTAFIN_EQUITY_DRAWDOWN_GUARD_ENABLED",
        "BOTAFIN_EQUITY_FAIL_ON_UNRESOLVED_ASSETS",
        "BOTAFIN_EMERGENCY_POSITION_STOP_ENABLED",
    ):
        assert contract in source

    env_path = Path(".env")
    previous = env_path.read_bytes() if env_path.exists() else None
    env_path.write_text(
        "\n".join([
            "BINANCE_TRADING_ENABLED=1",
            "BOTAFIN_LIVE_CONFIRMATION=I_UNDERSTAND_REAL_BINANCE_ORDERS",
            "BOTAFIN_PAPER_TRADING_ENABLED=0",
            "BOTAFIN_USER_DATA_STREAM_ENABLED=1",
            "BOTAFIN_USER_DATA_STREAM_REQUIRE=1",
            "BOTAFIN_WS_SSL_VERIFY=1",
            "BOTAFIN_PERSISTENCE_FAIL_CLOSED_ENABLED=1",
            "BOTAFIN_EQUITY_DRAWDOWN_GUARD_ENABLED=1",
            "BOTAFIN_EQUITY_FAIL_ON_UNRESOLVED_ASSETS=1",
            "BOTAFIN_EMERGENCY_POSITION_STOP_ENABLED=1",
            "BOTAFIN_LIVE_CANARY_MAX_CLOSED_TRADES=1",
            "BOTAFIN_DYNAMIC_POSITION_SIZING_ENABLED=0",
            "BOTAFIN_LIVE_CANARY_MAX_NOTIONAL_USDC=0",
            "BOTAFIN_BINANCE_ACCOUNT_LOCK_ID=test-account",
            "BINANCE_API_KEY=test-key",
            "BINANCE_API_SECRET=test-secret",
        ]) + "\n",
        encoding="utf-8",
    )
    try:
        env = {k: v for k, v in os.environ.items() if not (k.startswith("BOTAFIN_") or k.startswith("BINANCE_"))}
        env["BOTAFIN_WS_SSL_VERIFY"] = "0"
        env["BOTAFIN_BINANCE_BASE_URL"] = "https://attacker.invalid"
        result = subprocess.run(
            ["bash", "start_live_canary_mac.sh", "--check-only"],
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        output = result.stdout + result.stderr
        assert result.returncode != 0
        assert "BOTAFIN_WS_SSL_VERIFY" in output
        assert "rest_host_not_official:attacker.invalid" in output
    finally:
        if previous is None:
            env_path.unlink(missing_ok=True)
        else:
            env_path.write_bytes(previous)


def run() -> None:
    tests = [value for name, value in sorted(globals().items()) if name.startswith("test_") and callable(value)]
    for test in tests:
        test()
    print({"tekel_v82328_final_integration_tests": "ok", "tests": len(tests)})


if __name__ == "__main__":
    run()
