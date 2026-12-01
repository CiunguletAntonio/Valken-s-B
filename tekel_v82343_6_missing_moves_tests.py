"""Integration regressions for proved discovery/subscription defects; no I/O."""
from unittest.mock import patch

import market_stream
from tekel_v8232_execution_reliability_tests import app


def _cache():
    return market_stream.MarketStreamCache(
        enabled=True, base_url='wss://stream.binance.com:9443', stale_sec=5, reconnect_sec=5,
        live_tape_max_symbols=40, live_depth_max_symbols=16,
        watchlist_stability_min_sec=120, watchlist_overlap_hold_ratio=.8,
        tape_symbol_warmup_sec=8, depth_symbol_warmup_sec=2,
    )


def _symbols():
    return [f'ASSET{i:02d}USDC' for i in range(40)]


def test_ordinary_asset_names_do_not_imply_leverage():
    for symbol in ['JUPUSDC', 'JUPUSDT', 'SYRUPUSDC', 'SYRUPUSDT', 'NEWSYRUPUSDC', 'SUNDOWNUSDC']:
        assert app._is_excluded_symbol(symbol) is False, symbol


def test_exact_leveraged_product_catalog_still_excluded_on_both_quotes():
    assert len(app.LEVERAGED_PRODUCT_BASES) == 50
    for base in app.LEVERAGED_PRODUCT_BASES:
        for quote in ['USDC', 'USDT']:
            assert app._is_excluded_symbol(base + quote) is True, (base, quote)


def test_noncritical_newcomer_becomes_observable_after_existing_hold():
    clock = [1000.0]
    original = _symbols()
    with patch.object(market_stream.time, 'time', side_effect=lambda: clock[0]):
        cache = _cache()
        cache.set_tape_watchlist(original, reason='pre_selection_signal_alerts')
        clock[0] += 120.001
        cache.set_tape_watchlist(['NEWUSDC', *original[:-1]], reason='pre_selection_signal_alerts')
        assert 'NEWUSDC' in cache._tape_watchlist
        assert 'NEWUSDC' in cache._depth_watchlist
        assert len(cache._tape_watchlist) == 40
        assert len(cache._depth_watchlist) == 16


def test_same_tape_pool_can_reprioritize_depth_after_hold():
    clock = [1000.0]
    original = _symbols()
    with patch.object(market_stream.time, 'time', side_effect=lambda: clock[0]):
        cache = _cache()
        cache.set_tape_watchlist(original, reason='pre_selection_signal_alerts')
        assert original[30] not in cache._depth_watchlist
        clock[0] += 120.001
        cache.set_tape_watchlist([original[30], *[s for s in original if s != original[30]]],
                                 reason='post_filter_candidate_pool')
        assert cache._tape_watchlist == set(original)
        assert original[30] in cache._depth_watchlist


def test_existing_stability_budget_prevents_noncritical_churn():
    clock = [1000.0]
    original = _symbols()
    with patch.object(market_stream.time, 'time', side_effect=lambda: clock[0]):
        cache = _cache()
        cache.set_tape_watchlist(original, reason='pre_selection_signal_alerts')
        for second in [1, 30, 60, 119.999]:
            clock[0] = 1000 + second
            cache.set_tape_watchlist(['NEWUSDC', *original[:-1]], reason='pre_selection_signal_alerts')
            assert cache._tape_watchlist == set(original)
            assert cache._last_watchlist_update_ts == 1000


def test_active_position_priority_is_not_delayed_by_stability():
    clock = [1000.0]
    original = _symbols()
    with patch.object(market_stream.time, 'time', side_effect=lambda: clock[0]):
        cache = _cache()
        cache.set_tape_watchlist(original, reason='pre_selection_signal_alerts')
        clock[0] += 1
        cache.set_tape_watchlist(['ACTIVEUSDC', *original[:-1]], reason='active_position_pin')
        assert 'ACTIVEUSDC' in cache._tape_watchlist
        assert 'ACTIVEUSDC' in cache._depth_watchlist


def test_identical_watchlist_is_idempotent_after_long_idle():
    clock = [1000.0]
    with patch.object(market_stream.time, 'time', side_effect=lambda: clock[0]):
        cache = _cache()
        cache.set_tape_watchlist(_symbols(), reason='pre_selection_signal_alerts')
        clock[0] += 3600
        cache.set_tape_watchlist(_symbols(), reason='pre_selection_signal_alerts')
        assert cache._last_watchlist_update_ts == 1000
