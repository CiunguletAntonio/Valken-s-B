from __future__ import annotations

from tekel_v8232_execution_reliability_tests import app
from tekel_unified_decision import PATH_RETEST, PATH_SHAKEOUT, assess_trade_path

VERSION = "TEKEL_V8_23_43_8_STREAM_TIME_ADMISSION_CONTRACTS"


def _path_config() -> dict:
    return {
        "enabled": True,
        "require_live_evidence": True,
        "direct_allow_score": 58.0,
        "shakeout_watch_score": 48.0,
        "distribution_reject_score": 50.0,
        "minimum_reset_pullback_pct": 0.0015,
        "controlled_retest_min_pullback_pct": 0.0012,
        "controlled_retest_max_pullback_pct": 0.018,
        "vertical_extension_guard_enabled": True,
        "vertical_min_max_drift_pct": 0.0100,
        "vertical_min_current_drift_pct": 0.0080,
        "vertical_min_ret_30s_pct": 0.0050,
        "vertical_min_ret_60s_pct": 0.0050,
    }


def _instant(**overrides) -> dict:
    base = {
        "tape_available": True,
        "depth_available": True,
        "tape_buy_ratio_10s": 0.72,
        "tape_buy_ratio_30s": 0.66,
        "tape_buy_ratio_60s": 0.60,
        "tape_quote_acceleration": 1.25,
        "tape_quote_30s": 1200.0,
        "tape_quote_60s": 2200.0,
        "depth_imbalance": 0.25,
        "bid_notional_change_10s": 0.20,
        "ask_notional_change_10s": 0.02,
        "microbook_support": True,
        "bid_refill_now": True,
        "ret_3s": 0.0002,
        "ret_10s": 0.0006,
        "ret_30s": 0.0015,
        "ret_60s": 0.0010,
        "price_position_0_1": 0.82,
        "pullback_from_peak_pct": -0.0030,
        "spread_pct": 0.0002,
        "micro_retest_confirmed": True,
        "controlled_retest_from_slow_engine": False,
        "reawakening_now": True,
        "current_price_expansion_now": True,
        "tape_sell_pressure": False,
        "depth_sell_pressure": False,
        "depth_fading_now": False,
        "historical_drift_only": False,
        "peak_chase_now": False,
    }
    base.update(overrides)
    return base


def _candidate(**overrides) -> dict:
    base = {
        "movement_type": "reclaim_continuation",
        "status": "Reclaim Continuation",
        "volume_state": "constructive_multi_tf_volume",
        "volume_direction": "continuation",
        "volume_quality": "strong",
        "seller_control": "strong",
        "reclaim_quality": "strong",
        "entry_readiness": "ready",
        "drift_from_first": 0.008,
        "max_drift_from_first": 0.012,
        "min_drift_from_first": 0.0,
        "upper_wick": 0.002,
        "f30m": 0.005,
        "age_sec": 180.0,
        "buy_ready_age_sec": 90.0,
        "signal_progress_profile": {"state": "healthy"},
    }
    base.update(overrides)
    return base


def test_release_identity_v82343() -> None:
    assert app.APP_VERSION == VERSION


def test_signed_stream_pullback_is_preserved_as_positive_retest_magnitude() -> None:
    result = assess_trade_path(
        _candidate(drift_from_first=0.008, max_drift_from_first=0.012),
        _instant(pullback_from_peak_pct=-0.0040),
        _path_config(),
    )
    assert result["stream_pullback_raw_pct"] == -0.004
    assert result["stream_pullback_pct"] == 0.004
    assert result["retest_reset_candidate"] is True
    assert result["live_controlled_retest"] is True
    assert result["classification"] == PATH_RETEST, result


def test_apt_like_vertical_burst_cannot_be_rescued_by_microstructure() -> None:
    result = assess_trade_path(
        _candidate(
            drift_from_first=0.011527,
            max_drift_from_first=0.012630,
            signal_progress_profile={"state": "expanding"},
        ),
        _instant(
            pullback_from_peak_pct=-0.002776,
            ret_10s=0.007561,
            ret_30s=0.007807,
            ret_60s=0.007070,
            tape_buy_ratio_10s=0.772,
            tape_buy_ratio_30s=0.766,
            tape_buy_ratio_60s=0.681,
            tape_quote_acceleration=4.385,
            depth_imbalance=0.739,
            bid_notional_change_10s=4.843,
        ),
        _path_config(),
    )
    assert result["late_vertical_extension_without_structural_reset"] is True, result
    assert result["live_controlled_retest"] is False, result
    assert result["classification"] == PATH_SHAKEOUT, result
    assert result["action"] == "watch", result
    assert "late_vertical_extension_without_structural_reset" in result["reasons"]


def test_controlled_retest_winner_geometry_remains_allowed() -> None:
    result = assess_trade_path(
        _candidate(drift_from_first=0.01837, max_drift_from_first=0.02039),
        _instant(
            pullback_from_peak_pct=-0.002879,
            ret_10s=0.001627,
            ret_30s=0.001265,
            ret_60s=0.000722,
        ),
        _path_config(),
    )
    assert result["late_vertical_extension_without_structural_reset"] is False, result
    assert result["classification"] == PATH_RETEST, result
    assert result["action"] == "allow"



def test_flat_buy_ready_reclaim_cannot_be_rescued_by_short_micro_burst() -> None:
    result = assess_trade_path(
        _candidate(
            drift_from_first=0.001314,
            max_drift_from_first=0.001479,
            buy_ready_age_sec=422.0,
            age_sec=497.0,
            volume_quality="constructive",
            volume_direction="neutral",
        ),
        _instant(
            micro_retest_confirmed=False,
            pullback_from_peak_pct=-0.000164,
            ret_10s=0.000240,
            ret_30s=0.001049,
            ret_60s=0.000796,
        ),
        _path_config(),
    )
    assert result["flat_ready_reclaim_without_reset"] is True, result
    assert result["classification"] == PATH_SHAKEOUT, result
    assert result["action"] == "watch", result
    assert "flat_buy_ready_reclaim_requires_reset" in result["reasons"]

def test_dormant_liquidity_peak_reclaim_requires_retest() -> None:
    profile = app._classify_entry_timing_geometry(_candidate(
        drift_from_first=0.00648,
        max_drift_from_first=0.00648,
        volume_quality="dormant_liquid",
        seller_control="fragile",
        volume_state="constructive_multi_tf_volume",
        buy_ready_age_sec=48.0,
        age_sec=123.0,
    ))
    assert profile["at_alert_peak"] is True
    assert profile["has_retest"] is False
    assert profile["risk"] in {"high", "severe"}, profile
    assert "dormant_liquidity_peak_reclaim_requires_reset" in profile["reasons"]

    aggregate = app._classify_entry_drawdown_risk(_candidate(
        drift_from_first=0.00648,
        max_drift_from_first=0.00648,
        min_drift_from_first=0.001418,
        volume_quality="dormant_liquid",
        volume_state="constructive_multi_tf_volume",
        seller_control="fragile",
        buy_ready_age_sec=48.0,
        age_sec=123.0,
    ))
    assert aggregate["risk"] in {"high", "severe"}, aggregate
    assert app._should_block_entry_drawdown_risk(aggregate) is True


def test_moderate_timing_risk_cannot_be_downgraded_to_low_by_aggregate() -> None:
    profile = app._classify_entry_drawdown_risk(_candidate(
        drift_from_first=0.001314,
        max_drift_from_first=0.001479,
        min_drift_from_first=-0.000442,
        volume_quality="constructive",
        volume_state="constructive_multi_tf_volume",
        volume_direction="neutral",
        seller_control="strong",
        buy_ready_age_sec=422.0,
        age_sec=497.0,
    ))
    assert profile["entry_timing_profile"]["risk"] == "moderate", profile
    assert profile["risk"] == "moderate", profile
    assert "entry_timing_risk_preserved_as_aggregate_floor" in profile["reasons"]


def test_terminal_fill_completes_sampled_path_extrema_for_learning() -> None:
    row = {
        "buy_price": 100.0,
        "sell_price": 101.69,
        "max_unrealized_pct": 0.0019,
        "min_unrealized_pct": -0.0030,
    }
    app._complete_closed_trade_path_extrema_with_terminal_fill(row)
    assert abs(row["terminal_fill_return_pct"] - 0.0169) < 1e-9
    assert abs(row["max_unrealized_pct"] - 0.0169) < 1e-9
    assert row["min_unrealized_pct"] == -0.0030
    assert row["path_extrema_terminal_fill_completed"] is True
    assert row["path_extrema_observation_basis"] == "heartbeat_plus_terminal_fill"
