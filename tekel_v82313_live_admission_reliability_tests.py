#!/usr/bin/env python3
from __future__ import annotations

import tempfile
import time
from decimal import Decimal
from pathlib import Path
from typing import Any, Dict
from unittest.mock import patch

from market_stream import MarketStreamCache
from tekel_research_outcomes import ResearchOutcomeTracker
from tekel_scan_reliability import BoundedScanExecutor
from tekel_v8232_execution_reliability_tests import app


def test_scan_executor_processes_full_selected_universe_in_bounded_waves() -> None:
    executor: BoundedScanExecutor[int, int] = BoundedScanExecutor(max_workers=4, max_inflight=8)
    batch = executor.run_cycle(
        range(70), key_fn=lambda x: x, worker=lambda x: (time.sleep(0.002), x)[1],
        cycle_id=13, deadline_sec=2.0,
    )
    assert batch.submitted == 70
    assert len(batch.completed) == 70
    assert batch.skipped_capacity == []
    assert batch.skipped_inflight == []
    assert batch.timed_out == []
    assert sorted(result for _item, result in batch.completed) == list(range(70))
    assert executor.snapshot()["inflight"] == 0
    executor.shutdown(wait_for_workers=True)


def test_canonical_profiles_replace_stale_nested_allow_and_block_watch() -> None:
    candidate: Dict[str, Any] = {"trade_symbol": "AAAUSDC"}
    instant = {
        "state": "confirmed",
        "lifecycle_gate_profile": {
            "action": "allow",
            "trade_path_profile": {"classification": "DIRECT_CONTINUATION", "action": "allow"},
            "net_expectancy_profile": {"action": "allow", "net_expectancy_pct": 0.01},
        },
    }
    final_expectancy = {
        "action": "watch", "reason": "net_expectancy_below_required_edge",
        "reasons": ["net_expectancy_below_required_edge"], "net_expectancy_pct": 0.00005,
    }
    with patch.object(app, "EXPECTANCY_CALIBRATION_ENABLED", False), \
         patch.object(app, "build_net_executable_expectancy", return_value=final_expectancy), \
         patch.object(app, "_current_data_quality_profile", return_value={"action": "allow", "state": "SAFE", "reasons": []}):
        app._sync_unified_candidate_profiles(candidate, instant)
    nested = candidate["instant_execution_profile"]["lifecycle_gate_profile"]
    assert nested["net_expectancy_profile"]["action"] == "watch"
    assert candidate["lifecycle_gate_profile"]["net_expectancy_profile"]["action"] == "watch"
    rejection = app._canonical_candidate_admission_block(candidate)
    assert rejection["blocked"] is True
    assert rejection["blocked_reason"] == "canonical_net_expectancy_watch"


def test_candidate_pool_source_rechecks_canonical_gate_before_append() -> None:
    source = Path(app.__file__).read_text(encoding="utf-8")
    sync_at = source.index("_sync_unified_candidate_profiles(candidate, instant_profile)", source.index("def _pick_best_alert_candidate_locked"))
    gate_at = source.index("canonical_admission = _canonical_candidate_admission_block(candidate)", sync_at)
    append_at = source.index("candidates.append(candidate)", gate_at)
    assert sync_at < gate_at < append_at


def test_depth_defaults_to_server_heartbeat_and_records_session_uptime() -> None:
    stream = MarketStreamCache(
        enabled=True, base_url="wss://stream.binance.com:9443", stale_sec=5, reconnect_sec=1,
        live_tape_enabled=False, live_depth_enabled=True, live_depth_max_symbols=16,
        live_depth_update_ms=100, depth_client_ping_interval_sec=0,
        depth_client_ping_timeout_sec=0, log=lambda *_a, **_k: None,
    )
    stream._depth_connection_open_ts = time.time() - 5
    stream._depth_connected = True
    stream._on_depth_close(1000, "test")
    status = stream.status()["live_depth"]
    assert status["server_heartbeat_mode"] is True
    assert status["client_ping_interval_sec"] == 0
    assert status["disconnect_count"] == 1
    assert status["last_session_uptime_sec"] >= 4.5


def test_single_slot_fast_no_followthrough_requires_repeated_confirmation() -> None:
    with tempfile.TemporaryDirectory() as temp:
        tracker = ResearchOutcomeTracker(
            Path(temp)/"state.json", Path(temp)/"journal.jsonl",
            fee_rate=Decimal("0"), slippage_pct=Decimal("0"), max_hold_sec=36000,
            single_slot_exit_policy={
                "fast_no_followthrough_enabled": True,
                "fast_no_followthrough_min_age_sec": 300,
                "fast_no_followthrough_max_mfe_pct": 0.0025,
                "fast_no_followthrough_min_current_loss_pct": -0.0035,
                "fast_no_followthrough_min_drawdown_pct": -0.0045,
                "fast_no_followthrough_required_confirmations": 2,
                "fast_no_followthrough_confirmation_spacing_sec": 30,
            },
        )
        candidate = {
            "symbol": "AAA", "scan_symbol": "AAAUSDT", "trade_symbol": "AAAUSDC",
            "decision_trace_id": "trace-a", "opportunity_cycle_id": "cycle-a", "execution_window_id": "window-a",
            "movement_type": "reclaim_continuation", "movement_family": "reclaim", "alert_state": "BUY_READY",
            "entry_readiness": "ready", "trade_path_profile": {"classification": "CONTROLLED_RETEST"},
            "net_expectancy_profile": {"probability_tp_before_invalidation": 0.6, "net_expectancy_pct": 0.002},
        }
        tracker.record_decision(
            decision_key="a", candidate=candidate, instant_profile={"state": "confirmed"},
            entry_bid=Decimal("10"), entry_ask=Decimal("10"), entry_last=Decimal("10"),
            target_pct=Decimal("0.012"), invalidation_pct=Decimal("-0.04"), ts=100,
        )
        assert tracker.mark_prices({"AAAUSDC": {"bid": "9.95", "last": "9.95"}}, ts=500) == []
        assert tracker.mark_prices({"AAAUSDC": {"bid": "9.94", "last": "9.94"}}, ts=520) == []
        closed = tracker.mark_prices({"AAAUSDC": {"bid": "9.94", "last": "9.94"}}, ts=531)
        single = next(row for row in closed if row.get("research_stream") == "SINGLE_SLOT_PRICE_PATH_PROXY")
        assert single["close_reason"].endswith("_confirmed")
        assert single["live_calibration_eligible"] is False


def test_market_context_ignores_unknown_and_none_for_dominance() -> None:
    rows = [
        {"movement_type": "unknown", "movement_next_focus": "none", "f30m": 0, "f1h": 0},
        {"movement_type": "unknown", "movement_next_focus": "none", "f30m": 0, "f1h": 0},
        {"movement_type": "reclaim_continuation", "movement_next_focus": "retest", "f30m": 0.01, "f1h": 0.02},
    ]
    snapshot = app._build_market_context_snapshot(rows, [], 1.0, False)
    assert snapshot["dominant_movement_type"] == "reclaim_continuation"
    assert snapshot["dominant_focus"] == "retest"


def test_release_configuration_is_explicit_and_fail_closed_without_credentials() -> None:
    root = Path(app.__file__).parent
    example = (root / ".env.example").read_text(encoding="utf-8")
    env_path = root / ".env"
    env = env_path.read_text(encoding="utf-8") if env_path.exists() else example
    assert "BINANCE_TRADING_ENABLED=0" in example
    assert "BOTAFIN_PAPER_TRADING_ENABLED=0" in env
    assert "BOTAFIN_LIVE_DEPTH_MAX_SYMBOLS=16" in env
    assert "BOTAFIN_LIVE_DEPTH_CLIENT_PING_INTERVAL_SEC=0" in env
    if "BINANCE_TRADING_ENABLED=1" in env:
        assert "BOTAFIN_LIVE_CONFIRMATION=I_UNDERSTAND_REAL_BINANCE_ORDERS" in env
        assert "BOTAFIN_USER_DATA_STREAM_REQUIRE=1" in env
        assert "BOTAFIN_LIVE_CANARY_MAX_NOTIONAL_USDC=0" in env
        assert "BOTAFIN_DYNAMIC_POSITION_SIZING_ENABLED=0" in env
        assert "BOTAFIN_LIVE_CANARY_MAX_CLOSED_TRADES=0" in env
        assert "BOTAFIN_BINANCE_ACCOUNT_LOCK_ID=main_spot_account" in env
        assert "BINANCE_API_KEY=\n" in env
        assert "BINANCE_API_SECRET=\n" in env
    else:
        assert "BINANCE_TRADING_ENABLED=0" in env


def test_fixed_allocation_uses_98pct_and_ignores_legacy_caps() -> None:
    candidate = {
        "trade_path_profile": {"classification": "CONTROLLED_RETEST", "expected_mae_p50_pct": 0.08},
        "net_expectancy_profile": {"net_expectancy_pct": 0.00001},
        "data_quality_profile": {"state": "DEGRADED"},
        "playbook_performance_profile": {"status": "CAUTION"},
    }
    with patch.object(app, "AUTO_TRADING_ENABLED", True), \
         patch.object(app, "LIVE_CANARY_MAX_NOTIONAL_USDC", Decimal("1")), \
         patch.object(app, "DYNAMIC_POSITION_SIZING_ENABLED", True):
        profile = app._candidate_allocation_profile(candidate, Decimal("14.23903243"))
    assert app._fixed_trade_spend_from_free_usdc(Decimal("14.23903243")) == Decimal("13.95")
    assert Decimal(str(profile["spend_quote_decimal"])) == Decimal("13.95")
    assert profile["mode"] == "FIXED_98_PCT_FREE_USDC"
    assert profile["dynamic_position_sizing_enabled"] is False
    assert profile["risk_cap_quote"] is None
    assert profile["live_canary_max_notional_usdc"] is None



def test_live_canary_trade_count_blocks_second_live_buy() -> None:
    with patch.object(app, "AUTO_TRADING_ENABLED", True), \
         patch.object(app, "LIVE_CANARY_MAX_CLOSED_TRADES", 1), \
         patch.object(app, "DAILY_RISK_CLOSED_TRADES", 1), \
         patch.object(app, "STARTUP_RECONCILED", True), \
         patch.object(app, "STATE_RECOVERY_REQUIRED", False), \
         patch.object(app, "STATE_PERSISTENCE_HEALTHY", True), \
         patch.object(app, "CLOSE_EFFECTS_OUTBOX", {}), \
         patch.object(app, "EQUITY_DRAWDOWN_GUARD_ENABLED", False), \
         patch.object(app, "GLOBAL_RISK_GUARD_ENABLED", False), \
         patch.object(app, "DAILY_RISK_GUARD_ENABLED", False), \
         patch.object(app, "POST_LOSS_COOLDOWN_ENABLED", False), \
         patch.object(app, "BINANCE_RATE_LIMIT_COOLDOWN_UNTIL_TS", 0.0):
        assert app.trade_start_block_reason_locked() == "live_canary_trade_count_limit_hit"


def run() -> None:
    tests = [value for name, value in sorted(globals().items()) if name.startswith("test_") and callable(value)]
    for test in tests:
        test()
        print(f"PASS {test.__name__}")
    print(f"TEKEL V8.23.13 live-admission/reliability tests passed: {len(tests)}")


if __name__ == "__main__":
    run()
