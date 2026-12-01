#!/usr/bin/env python3
"""V8.23.27 regressions: adaptive post-loss recovery without blanket trade bans."""
from __future__ import annotations

from contextlib import contextmanager
from decimal import Decimal
from pathlib import Path
from typing import Any, Iterator
from unittest.mock import patch
import time as std_time

import app
from tekel_adaptive_risk_recovery import (
    build_adaptive_risk_recovery_profile,
    classify_market_stress,
    evaluate_recovery_candidate,
)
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


def market_context(*, now: float, p30: float=.15, p1h: float=.10, weak30: float=.01, weak1h: float=.02,
                   neg30: float=.20, strong30: float=.02, d30: float=.006, d1h: float=.008, heat: str='mixed_rotation') -> dict[str, Any]:
    return {
        'ts': now, 'pairs_seen': 250, 'positive_30m_ratio': p30, 'positive_1h_ratio': p1h,
        'weak_30m_ratio': weak30, 'weak_1h_ratio': weak1h, 'negative_30m_ratio': neg30,
        'strong_30m_ratio': strong30, 'dispersion_30m_pct': d30, 'dispersion_1h_pct': d1h,
        'market_heat': heat,
    }


def cfg() -> dict[str, Any]:
    return app._adaptive_risk_recovery_config()


def premium_candidate() -> dict[str, Any]:
    return {
        'trade_qv24h': 1_500_000.0,
        'trade_path_profile': {
            'classification': 'DIRECT_CONTINUATION', 'directness_score': 88.0,
            'expected_mae_p50_pct': 0.006, 'at_local_peak': False,
        },
        'net_expectancy_profile': {
            'net_expectancy_pct': 0.0042, 'probability_tp_before_invalidation': 0.68,
        },
        'data_quality_profile': {'state': 'HEALTHY'},
        'liquidity_profile': {'trade_qv24h': 1_500_000.0},
        'volume_vitality_profile': {'execution_participation': 'healthy', 'trade_15m_quality': 'healthy'},
        'instant_execution_profile': {'strong_live_participation': True, 'tape_buyer_dominance': True, 'microbook_support': True},
        'entry_timing_profile': {'at_alert_peak': False},
    }


def weak_candidate() -> dict[str, Any]:
    return {
        'trade_qv24h': 120_000.0,
        'trade_path_profile': {'classification': 'DIRECT_CONTINUATION', 'directness_score': 61.0, 'expected_mae_p50_pct': 0.018, 'at_local_peak': True},
        'net_expectancy_profile': {'net_expectancy_pct': 0.0004, 'probability_tp_before_invalidation': 0.48},
        'data_quality_profile': {'state': 'HEALTHY'},
        'liquidity_profile': {'trade_qv24h': 120_000.0},
        'volume_vitality_profile': {'execution_participation': 'weak', 'trade_15m_quality': 'dead'},
        'instant_execution_profile': {'strong_live_participation': False},
        'entry_timing_profile': {'at_alert_peak': True},
    }


def test_market_classifier_distinguishes_thin_breadth_from_broad_selloff() -> None:
    now = 100_000.0
    cold = classify_market_stress(market_context(now=now, p30=.03, p1h=.05, weak30=.01, weak1h=.03, neg30=.30, heat='cold_or_distribution'), now_ts=now)
    selloff = classify_market_stress(market_context(now=now, p30=.08, p1h=.10, weak30=.18, weak1h=.22, neg30=.72, d30=.02, d1h=.025, heat='cold_or_distribution'), now_ts=now)
    assert cold['state'] == 'COLD_SELECTIVE'
    assert selloff['state'] == 'BROAD_SELL_OFF'


def test_single_severe_loss_is_defensive_but_trade_eligible() -> None:
    now = 100_000.0
    profile = build_adaptive_risk_recovery_profile(
        recent_results=[{'pnl_pct': -0.04128}], market_context=market_context(now=now, p30=.03, p1h=.05, heat='cold_or_distribution'),
        last_realized_trade_ts=now-60, last_realized_pnl_pct=-0.04128, consecutive_losses=1,
        daily_realized_pnl_pct=-0.04128, daily_losing_trades=1, equity_drawdown_pct=-0.0864,
        equity_episode_active=True, now_ts=now, config=cfg(),
    )
    assert profile['state'] == 'DEFENSIVE'
    assert profile['hard_block'] is False
    assert profile['recovery_window_sec'] <= 2*3600
    assert evaluate_recovery_candidate(premium_candidate(), profile, cfg())['blocked'] is False
    weak = evaluate_recovery_candidate(weak_candidate(), profile, cfg())
    assert weak['blocked'] is True
    assert 'recovery_net_expectancy_below_premium_floor' in weak['reasons']


def test_chaotic_or_broad_selloff_extends_strict_window_to_two_hours_without_blackout() -> None:
    now = 200_000.0
    profile = build_adaptive_risk_recovery_profile(
        recent_results=[{'pnl_pct': -0.02}], market_context=market_context(now=now, p30=.08, p1h=.10, weak30=.15, weak1h=.20, neg30=.70, d30=.025, d1h=.03),
        last_realized_trade_ts=now-120, last_realized_pnl_pct=-0.02, consecutive_losses=1,
        daily_realized_pnl_pct=-0.02, daily_losing_trades=1, equity_drawdown_pct=-0.05,
        equity_episode_active=False, now_ts=now, config=cfg(),
    )
    assert profile['market']['state'] == 'BROAD_SELL_OFF'
    assert profile['state'] == 'DEFENSIVE'
    assert profile['recovery_window_sec'] == float(app.ADAPTIVE_RISK_STRESSED_SEC)
    assert profile['hard_block'] is False


def test_hard_halt_requires_repeated_severe_risk_and_expires_by_age() -> None:
    now = 300_000.0
    rows = [{'pnl_pct': -0.03}, {'pnl_pct': -0.025}, {'pnl_pct': -0.03}]
    live = build_adaptive_risk_recovery_profile(
        recent_results=rows, market_context=market_context(now=now), last_realized_trade_ts=now-60,
        last_realized_pnl_pct=-0.03, consecutive_losses=3, daily_realized_pnl_pct=-0.085,
        daily_losing_trades=3, equity_drawdown_pct=-0.12, equity_episode_active=True, now_ts=now, config=cfg(),
    )
    assert live['state'] == 'HARD_HALT' and live['hard_block'] is True
    expired = build_adaptive_risk_recovery_profile(
        recent_results=rows, market_context=market_context(now=now), last_realized_trade_ts=now-(float(app.ADAPTIVE_RISK_HARD_HALT_SEC)+10),
        last_realized_pnl_pct=-0.03, consecutive_losses=3, daily_realized_pnl_pct=-0.085,
        daily_losing_trades=3, equity_drawdown_pct=-0.12, equity_episode_active=True, now_ts=now, config=cfg(),
    )
    assert expired['hard_block'] is False
    assert expired['state'] in {'EQUITY_RECOVERY', 'DEFENSIVE'}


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
    app.EQUITY_LAST_ERROR = ''


def test_ordinary_minus_eight_equity_drawdown_enters_recovery_not_hard_stop() -> None:
    reset_equity()
    app.CONSECUTIVE_LOSSES = 1
    app.META['market_context'] = market_context(now=400_000.0)
    with patched(
        EQUITY_DRAWDOWN_GUARD_ENABLED=True, EQUITY_MAX_DRAWDOWN_PCT=Decimal('-0.08'),
        EQUITY_DRAWDOWN_RECOVERY_CLEAR_PCT=Decimal('-0.06'), EQUITY_DRAWDOWN_REARM_DELTA_PCT=Decimal('0.04'),
        EQUITY_FAIL_ON_UNRESOLVED_ASSETS=True, _account_equity_usdc_snapshot=lambda: {'equity_usdc': Decimal('91.4'), 'components': [], 'unresolved': []},
        save_runtime_state_locked=lambda *a, **k: True, log_event=lambda *a, **k: None,
    ), patch.object(app.time, 'time', return_value=400_000.0):
        out = app.refresh_equity_drawdown_guard(force=True)
    assert out['mode'] == 'RECOVERY_TRADING'
    assert app.EQUITY_DRAWDOWN_STOP_UNTIL_TS == 0.0
    assert app.EQUITY_DRAWDOWN_EPISODE_ACTIVE is True


def test_single_sei_like_loss_does_not_block_trade_start() -> None:
    fixed = 500_000.0
    saved = {
        'LAST_REALIZED_TRADE_TS': app.LAST_REALIZED_TRADE_TS, 'LAST_REALIZED_PNL_PCT': app.LAST_REALIZED_PNL_PCT,
        'CONSECUTIVE_LOSSES': app.CONSECUTIVE_LOSSES, 'DAILY_RISK_REALIZED_PNL_PCT': app.DAILY_RISK_REALIZED_PNL_PCT,
        'DAILY_RISK_CLOSED_TRADES': app.DAILY_RISK_CLOSED_TRADES, 'DAILY_RISK_LOSING_TRADES': app.DAILY_RISK_LOSING_TRADES,
        'GLOBAL_RISK_RECENT_RESULTS': list(app.GLOBAL_RISK_RECENT_RESULTS), 'EQUITY_DRAWDOWN_PCT': app.EQUITY_DRAWDOWN_PCT,
        'EQUITY_DRAWDOWN_EPISODE_ACTIVE': app.EQUITY_DRAWDOWN_EPISODE_ACTIVE, 'EQUITY_DRAWDOWN_REARM_COUNT': app.EQUITY_DRAWDOWN_REARM_COUNT,
    }
    try:
        app.LAST_REALIZED_TRADE_TS=fixed-120
        app.LAST_REALIZED_PNL_PCT=-0.04128
        app.CONSECUTIVE_LOSSES=1
        app.DAILY_RISK_REALIZED_PNL_PCT=-0.04128
        app.DAILY_RISK_CLOSED_TRADES=1
        app.DAILY_RISK_LOSING_TRADES=1
        app.DAILY_RISK_DAY_KEY=app._utc_day_key(fixed)
        app.GLOBAL_RISK_RECENT_RESULTS=[{'ts':fixed-120,'pnl_pct':-0.04128}]
        app.EQUITY_DRAWDOWN_PCT=-0.04128
        app.EQUITY_DRAWDOWN_EPISODE_ACTIVE=True
        app.EQUITY_DRAWDOWN_REARM_COUNT=0
        app.META['market_context']=market_context(now=fixed, p30=.03, p1h=.05, heat='cold_or_distribution')
        with patched(
            AUTO_TRADING_ENABLED=True, STARTUP_RECONCILED=True, STATE_RECOVERY_REQUIRED=False,
            STATE_PERSISTENCE_HEALTHY=True, CLOSE_EFFECTS_OUTBOX={}, EQUITY_DRAWDOWN_GUARD_ENABLED=True,
            EQUITY_REQUIRE_FRESH_FOR_BUY=True, EQUITY_DATA_HEALTHY=True, EQUITY_DRAWDOWN_STOP_UNTIL_TS=0.0,
            LIVE_CANARY_MAX_CLOSED_TRADES=0, GLOBAL_RISK_GUARD_ENABLED=True, GLOBAL_RISK_STOP_UNTIL_TS=0.0,
            GLOBAL_RISK_STOP_REASON='', DAILY_RISK_GUARD_ENABLED=True, DAILY_RISK_STOP_UNTIL_TS=0.0,
            DAILY_RISK_STOP_REASON='', BINANCE_RATE_LIMIT_COOLDOWN_UNTIL_TS=0.0,
        ), patch.object(app.time, 'time', return_value=fixed):
            assert app.trade_start_block_reason_locked() == ''
            assert app._current_adaptive_risk_recovery_profile_locked(fixed)['state'] == 'DEFENSIVE'
    finally:
        for key,value in saved.items(): setattr(app,key,value)


def test_v10_migration_neutralizes_legacy_fixed_stops_but_keeps_equity_episode() -> None:
    payload = {
        'schema_version': 10, 'active_trade': {}, 'trade_history': [], 'global_risk_recent_results': [{'pnl_pct':-.041}],
        'close_effects_outbox': {}, 'post_sell_continuation': {}, 'post_loss_recovery': {},
        'post_loss_cooldown_until_ts': 999999.0, 'daily_risk_stop_until_ts': 999999.0,
        'global_risk_stop_until_ts': 999999.0, 'equity_drawdown_stop_until_ts': 999999.0,
        'equity_drawdown_episode_active': True, 'equity_drawdown_pct': -.086, 'last_equity_usdc': 91.4,
    }
    out,audit=migrate_state_payload(payload)
    assert CURRENT_SCHEMA_VERSION == 12 and out['schema_version'] == 12
    assert out['equity_drawdown_episode_active'] is True
    assert out['post_loss_cooldown_until_ts'] == 0.0
    assert out['daily_risk_stop_until_ts'] == 0.0
    assert out['global_risk_stop_until_ts'] == 0.0
    assert out['equity_drawdown_stop_until_ts'] == 0.0
    assert 'v10_to_v11_adaptive_post_loss_risk_recovery_semantics' in audit['migrations_applied']


def test_market_context_snapshot_exposes_stress_inputs() -> None:
    rows=[]
    for i in range(100):
        rows.append({'f30m': -.02 if i<15 else (.01 if i<20 else -.0005), 'f1h': -.015 if i<20 else 0.0,
                     'scan_status':'watch','alert_state':'','entry_readiness':'','movement_type':'no_actionable_edge','movement_next_focus':'none','trade_qv24h':100000})
    snap=app._build_market_context_snapshot(rows, [], 600_000.0, False)
    assert snap['weak_30m_ratio'] == .15
    assert snap['weak_1h_ratio'] == .20
    assert snap['market_stress_state'] == 'BROAD_SELL_OFF'
    assert snap['dispersion_30m_pct'] > 0


def test_ui_names_adaptive_recovery_states_not_old_fixed_cooldown() -> None:
    html=(Path(app.__file__).parent/'templates'/'index.html').read_text(encoding='utf-8')
    assert 'Recovery defensiv' in html
    assert 'Recovery selectiv' in html
    assert 'Halt risc sever' in html
    assert 'label: "Cooldown risc"' not in html


def main() -> None:
    tests=[v for n,v in sorted(globals().items()) if n.startswith('test_') and callable(v)]
    for test in tests: test()
    print(f'V8.23.27 adaptive risk recovery regressions: {len(tests)}/{len(tests)} PASS')


if __name__=='__main__':
    main()
