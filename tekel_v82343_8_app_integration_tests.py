"""Offline integration of provenance, admission diagnostics and pre-submit trace."""
from __future__ import annotations

from decimal import Decimal
from pathlib import Path
import tempfile
import time
from unittest.mock import patch

from tekel_market_data_provenance import compare_kline_snapshots, kline_temporal_snapshot
import tekel_release_packager
from tekel_v8232_execution_reliability_tests import app, patched, reset


def _rows():
    return [[900000, "10", "11", "9", "10", "2", 1799999, "20", 3, "1", "10", "0"]]


def test_provisional_and_closed_bars_have_explicit_time_contract():
    provisional = kline_temporal_snapshot(_rows(), observed_at_ts=990.0)
    assert provisional["last_bar_closed"] is False
    assert provisional["last_bar_elapsed_fraction"] == 0.1
    assert provisional["receipt_time_proven"] is False
    closed = kline_temporal_snapshot(_rows(), observed_at_ts=1800.0)
    assert closed["last_bar_closed"] is True
    assert closed["last_fully_closed_open_time_ms"] == 900000
    assert closed["decision_effect"] == "observation_only_no_buy_authority"


def test_cache_provenance_does_not_relabel_old_volume_with_current_time():
    rows = _rows()
    key = ("AAAUSDT", app.INTERVAL, app.KLINES_LIMIT)
    with patched(KLINE_CACHE={key: (990.0, rows)}), patch.object(app.time, "time", return_value=1200.0):
        result = app._kline_time_provenance("AAAUSDT", rows)
    assert result["time_basis"] == "matching_cache_receipt"
    assert result["observed_at_ts"] == 990.0
    assert result["last_bar_elapsed_fraction"] == 0.1
    assert result["receipt_time_proven"] is True


def test_unknown_candle_times_and_cross_quote_alignment_are_not_invented():
    unknown = kline_temporal_snapshot([["broken"]], observed_at_ts=990.0)
    assert unknown["state"] == "UNKNOWN"
    first = kline_temporal_snapshot(_rows(), observed_at_ts=990.0)
    second_rows = _rows()
    second_rows[0][0] = 1800000
    second_rows[0][6] = 2699999
    second = kline_temporal_snapshot(second_rows, observed_at_ts=1890.0)
    result = compare_kline_snapshots(first, second)
    assert result["state"] == "DIFFERENT_BAR"
    assert result["atomic_receipt_proven"] is False
    assert compare_kline_snapshots(first, unknown)["state"] == "UNKNOWN"


def test_real_ui_endpoints_explain_payoff_without_activating_calibration():
    reset()
    with app.app.test_client() as client:
        health = client.get("/api/health").get_json()
        overview = client.get("/api/ui/overview").get_json()
    for payload in (health, overview):
        result = payload["entry_payoff_feasibility"]
        assert result["observation_only"] is True
        assert result["entry_authority"] is False
        assert result["status"] == "PARTIALLY_FEASIBLE"
        assert result["net_edge_upper_bound_at_current_cost_pct"] == 0.0007
        assert result["canonical_minimum_net_edge_pct"] == 0.0006
        assert result["has_feasible_branch"] is True
    assert health["expectancy_calibration"]["runtime_activation"] == "shadow_only"


def test_prebuy_veto_preserves_selected_lineage_and_never_submits_order():
    reset()
    now = time.time()
    candidate = {
        "symbol": "AAA", "trade_symbol": "AAAUSDC", "scan_symbol": "AAAUSDT",
        "detect_ts": now - 90, "detect_price": 10.0, "selection_ts": now - 0.02,
        "decision_trace_id": "decision-selected", "opportunity_cycle_id": "cycle-original",
        "source_scan_ts": now - 3, "source_scan_cycle_id": 44,
        "origin_funnel_trace_id": "origin-funnel", "movement_type": "reclaim_continuation",
    }
    evidence = []
    def record(level, event, **fields):
        evidence.append((event, fields))
    live = {"action": "watch", "entry_verdict": "WAIT_EXPANSION",
            "entry_verdict_reasons": ["quiet_reclaim_needs_current_expansion_tape_quote_and_book"],
            "micro_profile": {"evaluated_ts": now}}
    with patched(
        AUTO_TRADING_ENABLED=True,
        _is_runner_prearm_candidate=lambda _: (False, Decimal("0.015"), "fixed_limit"),
        _current_data_quality_profile=lambda: {"action": "allow"},
        _classify_instant_execution_trigger=lambda _: live,
        INSTANT_ENGINE_ENABLED=True, log_event=record,
    ), patch.object(app, "place_spot_order", side_effect=AssertionError("No order on veto")) as order:
        app._place_buy_and_sell_for_candidate(candidate)
        order.assert_not_called()
    veto = next(fields for event, fields in evidence if event == "instant_pre_buy_blocked")
    assert veto["decision_trace_id"] == "decision-selected"
    assert veto["opportunity_cycle_id"] == "cycle-original"
    assert veto["source_scan_cycle_id"] == 44
    assert veto["pre_submit_evaluated_ts"] == now
    assert veto["decision_selected_ts"] == now - 0.02
    assert app.ACTIVE_TRADE.status == "IDLE"


def test_packager_rejects_external_symlinks_before_overwriting_release():
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        source = root / "project"
        source.mkdir()
        outside = root / "external.py"
        outside.write_text("not_a_release_file = True\n")
        (source / "linked.py").symlink_to(outside)
        output = root / "release.zip"
        output.write_bytes(b"previous-artifact")
        with patch.object(tekel_release_packager, "ROOT", source):
            try:
                tekel_release_packager.build(output)
            except RuntimeError as error:
                assert "symlink" in str(error)
            else:
                raise AssertionError("External symlink was packaged")
        assert output.read_bytes() == b"previous-artifact"


def test_packager_rejects_credentials_in_example_config():
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        (root / ".env.example").write_text("BINANCE_API_KEY=synthetic-secret\n")
        with patch.object(tekel_release_packager, "ROOT", root):
            try:
                tekel_release_packager.build(root / "release.zip")
            except RuntimeError as error:
                assert "BINANCE_API_KEY" in str(error)
            else:
                raise AssertionError("Credential-bearing template was packaged")
