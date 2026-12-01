#!/usr/bin/env python3
from __future__ import annotations

import time
from pathlib import Path
from unittest.mock import patch

from tekel_adaptive_hold_engine import evaluate_adaptive_hold
from tekel_v8232_execution_reliability_tests import app


def cfg() -> dict:
    return app._adaptive_hold_config()


def evaluate(age: float, current: float, mfe: float, mae: float, *, health: str = "watch", thesis: str = "STALLED", live=None, market=None, capital=None) -> dict:
    return evaluate_adaptive_hold(
        {
            "age_sec": age,
            "unrealized_pct": current,
            "max_unrealized_pct": mfe,
            "min_unrealized_pct": mae,
            "thesis_health": health,
            "thesis_progress_state": thesis,
        },
        live or {}, market or {}, capital or {}, cfg(),
    )


def test_doge_like_47m_no_followthrough_is_hold_not_sell() -> None:
    row = evaluate(47 * 60, -0.004553, 0.000142, -0.004553)
    assert row["action"] == "hold"
    assert row["state"] == "INITIAL_DISCOVERY"
    assert not row["exit_reason_codes"]


def test_severe_multi_factor_failure_can_exit_only_after_four_hour_floor() -> None:
    row = evaluate(
        4 * 3600 + 1, -0.025, 0.001, -0.027,
        health="failed", thesis="FAILED",
        live={"tape_available": True, "depth_available": True, "tape_trades_30s": 30, "tape_sell_pressure": True, "depth_sell_pressure": True, "bid_notional_change_3s": -0.50},
        market={"market_heat": "mixed", "positive_30m_ratio": 0.10, "positive_1h_ratio": 0.10},
    )
    assert row["action"] == "exit"
    assert "early_multi_factor_structural_invalidation" in row["exit_reason_codes"]


def test_three_hour_loss_is_recovery_hold() -> None:
    row = evaluate(3 * 3600, -0.009, 0.001, -0.016, health="degraded", thesis="DEGRADING")
    assert row["action"] == "hold"
    assert row["state"] in {"NORMAL_HOLD", "RECOVERY_HOLD"}
    assert "strategic_min_hold_not_reached" in row["reason_codes"]


def test_recovered_capital_window_can_exit_near_break_even() -> None:
    row = evaluate(10 * 3600 + 1, -0.001, 0.003, -0.020, health="degraded", thesis="DEGRADING")
    assert row["action"] == "hold"
    assert "loss_exit_suppressed_insufficient_independent_evidence" in row["reason_codes"]
    assert "recovered_capital_window_target_probability_degraded" in row["suppressed_exit_reason_codes"]


def test_doge_like_moderate_drawdown_recovery_is_not_released_before_normal_horizon() -> None:
    row = evaluate(3 * 3600, -0.00085, 0.000142, -0.004553, health="degraded", thesis="DEGRADING")
    assert row["action"] == "hold"
    assert row["state"] in {"NORMAL_HOLD", "RECOVERY_HOLD"}
    assert "strategic_min_hold_not_reached" in row["reason_codes"]
    assert row["recovery_ratio"] > 0.80
    assert "recovered_capital_window_target_probability_degraded" not in row["exit_reason_codes"]


def test_eleven_hour_healthy_recovery_stays_inside_twelve_hours() -> None:
    row = evaluate(
        11 * 3600, -0.004, 0.007, -0.015,
        health="delayed_but_valid", thesis="PROGRESSING",
        live={"bid_refill_now": True, "tape_buy_ratio_3s": 0.65, "tape_buy_ratio_10s": 0.67},
        market={"market_heat": "constructive_rotation", "positive_30m_ratio": 0.14, "positive_1h_ratio": 0.12},
    )
    assert row["action"] == "hold"
    assert row["state"] == "EXTENDED_HOLD"
    assert row["recommended_horizon_sec"] >= 12 * 3600


def test_eleven_hour_weak_trade_exits_without_extension_evidence() -> None:
    row = evaluate(11 * 3600, -0.010, 0.001, -0.020, health="degraded", thesis="DEGRADING")
    assert row["action"] == "hold"
    assert "normal_horizon_expired_without_extension_evidence" in row["suppressed_exit_reason_codes"]
    assert "loss_exit_requires_fresh_tape_or_depth_failure" in row["reason_codes"]


def test_market_shock_cannot_extend_past_twelve_hours() -> None:
    row = evaluate(
        17 * 3600, -0.010, 0.006, -0.025,
        health="delayed_but_valid", thesis="PROGRESSING",
        live={"bid_refill_now": True, "tape_buy_ratio_3s": 0.65, "tape_buy_ratio_10s": 0.67},
        market={"market_heat": "cold_distribution", "positive_30m_ratio": 0.03, "positive_1h_ratio": 0.04, "weak_1h_count": 30, "pairs_seen": 100},
    )
    assert row["action"] == "exit"
    assert row["state"] == "EXIT"
    assert row["recommended_horizon_sec"] == 12 * 3600


def test_absolute_twenty_five_hour_horizon_exits() -> None:
    row = evaluate(
        26 * 3600, -0.001, 0.009, -0.020,
        health="delayed_but_valid", thesis="PROGRESSING",
        live={"bid_refill_now": True, "tape_buy_ratio_3s": 0.65, "tape_buy_ratio_10s": 0.67},
        market={"market_heat": "cold_distribution", "positive_30m_ratio": 0.03, "positive_1h_ratio": 0.04, "weak_1h_count": 30, "pairs_seen": 100},
    )
    assert row["action"] == "exit"
    assert "absolute_adaptive_hold_horizon_expired" in row["exit_reason_codes"]


def test_target_zone_is_owned_by_profit_protection_not_strategic_sell() -> None:
    row = evaluate(3600, 0.013, 0.014, -0.002, health="confirming", thesis="PROGRESSING")
    assert row["action"] == "hold"
    assert row["state"] == "TARGET_MANAGED"


def _direct_candidate(*, bid_refill: bool = False, retest: bool = False, buy3: float = 0.53, buy10: float = 0.58, bid3: float = -0.51) -> dict:
    return {
        "trade_path_profile": {"classification": app.PATH_DIRECT, "action": "allow", "reasons": []},
        "net_expectancy_profile": {"action": "allow", "reasons": []},
        "instant_execution_profile": {
            "price_position_0_1": 1.0,
            "micro_retest_confirmed": retest,
            "bid_refill_now": bid_refill,
            "tape_profile": {"taker_buy_ratio_3s": buy3, "taker_buy_ratio_10s": buy10},
            "depth_profile": {"bid_notional_change_3s": bid3},
        },
    }


def test_doge_like_direct_continuation_peak_is_blocked() -> None:
    result = app._canonical_candidate_admission_block(_direct_candidate())
    assert result["blocked"] is True
    assert result["blocked_reason"] == "direct_continuation_peak_microflow_deterioration"


def test_exact_doge_flow_deceleration_is_blocked_even_with_strong_10s_ratio() -> None:
    # Live DOGE: ~53.1% 3s vs ~68.7% 10s, bid -51%/3s, local peak, no refill/retest.
    result = app._canonical_candidate_admission_block(
        _direct_candidate(buy3=0.5314, buy10=0.6873, bid3=-0.5115)
    )
    assert result["blocked"] is True
    profile = result["direct_freshness_profile"]
    assert profile["buy_ratio_deceleration_3s_vs_10s"] >= 0.15


def test_direct_continuation_retest_or_refill_prevents_peak_block() -> None:
    assert app._canonical_candidate_admission_block(_direct_candidate(retest=True))["blocked"] is False
    assert app._canonical_candidate_admission_block(_direct_candidate(bid_refill=True))["blocked"] is False


def test_daily_rollover_occurs_before_canary_counter_check() -> None:
    now_day = app._utc_day_key(time.time())
    old_day = "2000-01-01"
    with patch.object(app, "AUTO_TRADING_ENABLED", True), \
         patch.object(app, "STARTUP_RECONCILED", True), \
         patch.object(app, "STATE_RECOVERY_REQUIRED", False), \
         patch.object(app, "STATE_PERSISTENCE_HEALTHY", True), \
         patch.object(app, "CLOSE_EFFECTS_OUTBOX", []), \
         patch.object(app, "EQUITY_DRAWDOWN_GUARD_ENABLED", False), \
         patch.object(app, "LIVE_CANARY_MAX_CLOSED_TRADES", 1), \
         patch.object(app, "DAILY_RISK_DAY_KEY", old_day), \
         patch.object(app, "DAILY_RISK_CLOSED_TRADES", 1), \
         patch.object(app, "GLOBAL_RISK_GUARD_ENABLED", False), \
         patch.object(app, "DAILY_RISK_GUARD_ENABLED", False), \
         patch.object(app, "POST_LOSS_COOLDOWN_ENABLED", False):
        reason = app.trade_start_block_reason_locked()
        assert reason != "live_canary_trade_count_limit_hit"
        assert app.DAILY_RISK_DAY_KEY == now_day
        assert app.DAILY_RISK_CLOSED_TRADES == 0


def test_live_mode_no_longer_disables_counterfactual_research_by_source_contract() -> None:
    source = Path(app.__file__).read_text(encoding="utf-8")
    start = source.index("def _run_instant_research_decision_locked")
    end = source.index("\ndef ", start + 10)
    body = source[start:end]
    assert "or AUTO_TRADING_ENABLED" not in body
    assert "if not INSTANT_RESEARCH_MODE_ENABLED:" in body
    # Scan loop must call research independently of the live-order branch.
    assert "_run_instant_research_decision_locked(ticker_map)" in source


def test_daily_filter_normal_refresh_is_async() -> None:
    source = Path(app.__file__).read_text(encoding="utf-8")
    start = source.index("def refresh_daily_filter_cache")
    end = source.index("\ndef daily_filter_block_reason", start)
    body = source[start:end]
    assert "threading.Thread" in body
    assert "wait = True" in body
    scan_source = Path(app.__file__).read_text(encoding="utf-8")
    assert "refresh_daily_filter_cache(wait=False)" in scan_source
    assert "DAILY_FILTER_REFRESH_RUNNING" in body


def test_live_configuration_uses_adaptive_research_and_no_one_trade_canary() -> None:
    root = Path(app.__file__).parent
    config_paths = [root / ".env.example"]
    if (root / ".env").exists():
        config_paths.insert(0, root / ".env")
    for config_path in config_paths:
        text = config_path.read_text(encoding="utf-8")
        assert "BOTAFIN_ADAPTIVE_HOLD_ENABLED=1" in text
        assert "BOTAFIN_RESEARCH_OUTCOME_MAX_HOLD_SEC=90000" in text
        assert "BOTAFIN_DAILY_FILTER_ASYNC_ENABLED=1" in text
        assert "BOTAFIN_LIVE_CANARY_MAX_CLOSED_TRADES=0" in text



def _install_active_trade_with_adaptive_profile(profile: dict) -> None:
    app.ACTIVE_TRADE = app.ActiveTrade()
    app.ACTIVE_TRADE.status = "SELLING"
    app.ACTIVE_TRADE.symbol = "AAAUSDC"
    app.ACTIVE_TRADE.base_asset = "AAA"
    app.ACTIVE_TRADE.sell_order_id = 12345
    app.ACTIVE_TRADE.buy_qty = 10.0
    app.ACTIVE_TRADE.buy_price = 1.0
    app.ACTIVE_TRADE.adaptive_hold_profile_json = app.compact_audit_json(profile, 12000)
    app.ACTIVE_TRADE.adaptive_hold_action = str(profile.get("action", "hold"))
    app.ACTIVE_TRADE.adaptive_hold_updated_ts = time.time()


def test_post_buy_executor_does_not_sell_when_adaptive_engine_says_hold() -> None:
    _install_active_trade_with_adaptive_profile({
        "state": "INITIAL_DISCOVERY", "action": "hold",
        "reason_codes": ["initial_discovery_no_strategic_exit"], "exit_reason_codes": [],
    })
    with patch.object(app, "POST_BUY_THESIS_FAILURE_EXIT_ENABLED", True), \
         patch.object(app, "ADAPTIVE_HOLD_ENABLED", True), \
         patch.object(app, "exit_active_trade_with_market_sell", side_effect=AssertionError("must not sell")):
        assert app.maybe_exit_on_post_buy_thesis_failure({}) is False


def test_post_buy_executor_sells_only_on_fresh_adaptive_exit_profile() -> None:
    profile = {
        "state": "RECOVERY_EXIT", "action": "exit",
        "reason_codes": [], "exit_reason_codes": ["recovered_capital_window_target_probability_degraded"],
    }
    _install_active_trade_with_adaptive_profile(profile)
    with patch.object(app, "POST_BUY_THESIS_FAILURE_EXIT_ENABLED", True), \
         patch.object(app, "ADAPTIVE_HOLD_ENABLED", True), \
         patch.object(app, "require_runtime_state_persisted_locked", lambda *_a, **_k: None), \
         patch.object(app, "log_event", lambda *_a, **_k: None), \
         patch.object(app, "exit_active_trade_with_market_sell", return_value=True) as sell:
        assert app.maybe_exit_on_post_buy_thesis_failure({}) is True
        assert sell.call_count == 1
        assert sell.call_args.args[2] == "adaptive_hold_recovery_exit"


def test_daily_filter_background_refresh_returns_before_network_work_finishes() -> None:
    pairs = [("AAA", "AAAUSDT", "AAAUSDC"), ("BBB", "BBBUSDT", "BBBUSDC")]
    def slow_eval(symbol: str) -> bool:
        time.sleep(0.12)
        return symbol == "BBBUSDT"
    with patch.object(app, "SYMBOL_PAIRS", pairs), \
         patch.object(app, "DAILY_FILTER_CACHE", {}), \
         patch.object(app, "DAILY_FILTER_CACHE_TS", 0.0), \
         patch.object(app, "DAILY_FILTER_CACHE_DAY_KEY", ""), \
         patch.object(app, "DAILY_FILTER_UNKNOWN_RETRY_TS", 0.0), \
         patch.object(app, "DAILY_FILTER_REFRESH_RUNNING", False), \
         patch.object(app, "DAILY_FILTER_REFRESH_THREAD", None), \
         patch.object(app, "DAILY_FILTER_ASYNC_ENABLED", True), \
         patch.object(app, "DAILY_FILTER_WORKERS", 2), \
         patch.object(app, "symbol_had_day_over_25pct_last_3_closed", side_effect=slow_eval), \
         patch.object(app, "log_event", lambda *_a, **_k: None), \
         patch.object(app, "log_event_delta", lambda *_a, **_k: None):
        started = time.perf_counter()
        app.refresh_daily_filter_cache(wait=False)
        elapsed = time.perf_counter() - started
        assert elapsed < 0.08, elapsed
        thread = app.DAILY_FILTER_REFRESH_THREAD
        assert thread is not None
        thread.join(timeout=2.0)
        assert not thread.is_alive()
        assert app.DAILY_FILTER_CACHE == {"AAAUSDT": False, "BBBUSDT": True}


def test_counterfactual_research_executes_while_live_trading_flag_is_true() -> None:
    calls = []
    with patch.object(app, "AUTO_TRADING_ENABLED", True), \
         patch.object(app, "INSTANT_RESEARCH_MODE_ENABLED", True), \
         patch.object(app, "_refresh_research_outcomes_locked", side_effect=lambda *_a, **_k: calls.append("refresh")), \
         patch.object(app, "_pick_best_alert_candidate_locked", return_value=None), \
         patch.object(app, "log_event", lambda *_a, **_k: None), \
         patch.object(app.time, "time", return_value=10_000.0), \
         patch.object(app, "LAST_INSTANT_RESEARCH_LOG_TS", 10_000.0):
        app._run_instant_research_decision_locked({})
    assert calls == ["refresh"]

def run() -> None:
    tests = [v for n, v in sorted(globals().items()) if n.startswith("test_") and callable(v)]
    for test in tests:
        test()
        print(f"PASS {test.__name__}")
    print(f"TEKEL V8.23.15 adaptive-hold tests passed: {len(tests)}")


if __name__ == "__main__":
    run()
