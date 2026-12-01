#!/usr/bin/env python3
from __future__ import annotations

import json
import tempfile
from pathlib import Path

from tekel_funnel_trace import (
    BLOCK,
    DEFERRED,
    NOT_EVALUATED,
    PASS,
    FunnelTraceJournal,
    finalize_trace,
    mark_not_evaluated_after,
    new_trace,
    record_stage,
)

VERSION = "TEKEL_V8_23_43_8_STREAM_TIME_ADMISSION_CONTRACTS"


def _trace(cycle: str = "c1"):
    trace = new_trace(
        cycle_id=cycle,
        ts=1000.0,
        symbol="AAA",
        scan_symbol="AAAUSDT",
        trade_symbol="AAAUSDC",
        analysis_price=1.0,
        trade_price=1.001,
    )
    record_stage(trace, "universe_pair", PASS)
    return trace


def test_terminal_block_marks_downstream_not_evaluated() -> None:
    trace = _trace()
    record_stage(trace, "rest_scan_budget", PASS)
    record_stage(trace, "scan_worker_execution", PASS)
    record_stage(trace, "ticker_pair_available", PASS)
    record_stage(trace, "scan_quote_volume", BLOCK, reason="scan_quote_volume_below_minimum")
    mark_not_evaluated_after(trace, "scan_quote_volume", reason="not_reached_after:scan_quote_volume_below_minimum")
    row = finalize_trace(trace, terminal_stage="scan_quote_volume", terminal_outcome=BLOCK, terminal_reason="scan_quote_volume_below_minimum")
    assert row["terminal_stage"] == "scan_quote_volume"
    assert row["terminal_outcome"] == BLOCK
    assert row["candidate_emitted"] is False
    later = [x for x in row["stages"] if x["stage"] == "advanced_detection"]
    assert later and later[0]["outcome"] == NOT_EVALUATED


def test_deferred_is_not_strategy_rejection() -> None:
    trace = _trace()
    record_stage(trace, "rest_scan_budget", DEFERRED, reason="rest_scan_budget_deferred_live_priority_rotation")
    mark_not_evaluated_after(trace, "rest_scan_budget", reason="not_reached_after:budget")
    row = finalize_trace(trace, terminal_stage="rest_scan_budget", terminal_outcome=DEFERRED, terminal_reason="rest_scan_budget_deferred_live_priority_rotation")
    assert row["terminal_outcome"] == DEFERRED
    assert row["blocked_stage_count"] == 0
    assert row["not_evaluated_stage_count"] > 0


def test_candidate_trace_has_origin_identity_without_changing_live_decision_id() -> None:
    trace = _trace()
    trace["deep_scan_selected"] = True
    for stage in ("rest_scan_budget", "scan_worker_execution", "ticker_pair_available", "scan_quote_volume", "trade_quote_volume", "change_24h_upper", "change_24h_lower", "daily_filter", "trade_price_valid", "analysis_klines", "feature_engineering", "legacy_reversal_detection", "candidate_transition"):
        record_stage(trace, stage, PASS)
    candidate = {"status": "Reclaim Continuation"}
    row = finalize_trace(trace, terminal_stage="candidate_transition", terminal_outcome=PASS, terminal_reason="Reclaim Continuation", candidate=candidate)
    assert row["candidate_emitted"] is True
    assert row["decision_trace_id"] == ""
    assert row["funnel_trace_id"].startswith("funnel_")


def test_journal_is_fail_open_and_change_deduplicated() -> None:
    with tempfile.TemporaryDirectory() as td:
        path = Path(td) / "funnel.jsonl"
        journal = FunnelTraceJournal(path, heartbeat_sec=900.0, price_heartbeat_sec=60.0, max_bytes=1024 * 1024, backup_count=2)
        trace = _trace()
        record_stage(trace, "rest_scan_budget", DEFERRED, reason="budget")
        mark_not_evaluated_after(trace, "rest_scan_budget", reason="budget")
        row = finalize_trace(trace, terminal_stage="rest_scan_budget", terminal_outcome=DEFERRED, terminal_reason="budget")
        first = journal.record_cycle(cycle_id="c1", traces=[row], ts=1000.0)
        assert first["written"] is True and first["snapshot_mode"] == "full_structural_heartbeat"
        second = journal.record_cycle(cycle_id="c2", traces=[row], ts=1010.0)
        assert second["written"] is False and second["reason"] == "no_funnel_change"
        third = journal.record_cycle(cycle_id="c3", traces=[row], ts=1901.0)
        assert third["written"] is True and third["snapshot_mode"] == "full_structural_heartbeat"
        lines = path.read_text(encoding="utf-8").splitlines()
        assert len(lines) == 2
        payload = json.loads(lines[-1])
        assert payload["decision_effect"] == "research_only_no_live_authority"


def test_app_source_has_full_funnel_contract() -> None:
    source = Path("app.py").read_text(encoding="utf-8")
    assert VERSION in source
    assert 'PRE_CANDIDATE_FUNNEL_ENABLED = _env_truthy("BOTAFIN_PRE_CANDIDATE_FUNNEL_ENABLED", "1")' in source
    assert 'decision_effect="research_only_no_live_authority"' in source
    for stage in ("scan_quote_volume", "trade_quote_volume", "daily_filter", "legacy_reversal_detection", "candidate_transition"):
        assert f'"{stage}"' in source
    assert "funnel_candidate_lineage_bound" in source


def test_env_defaults_enable_research_only_funnel() -> None:
    for name in (".env", ".env.example"):
        text = Path(name).read_text(encoding="utf-8")
        assert "BOTAFIN_PRE_CANDIDATE_FUNNEL_ENABLED=1" in text
        assert "BOTAFIN_PRE_CANDIDATE_FUNNEL_HEARTBEAT_SEC=900" in text
        assert "BOTAFIN_PRE_CANDIDATE_FUNNEL_PRICE_HEARTBEAT_SEC=60" in text


def test_ui_release_identity_is_synchronized() -> None:
    html = Path("templates/index.html").read_text(encoding="utf-8")
    assert VERSION in html


def test_global_pause_is_recorded_without_symbol_rejection() -> None:
    with tempfile.TemporaryDirectory() as td:
        path = Path(td) / "funnel.jsonl"
        journal = FunnelTraceJournal(path, heartbeat_sec=900.0, price_heartbeat_sec=60.0, max_bytes=1024 * 1024, backup_count=2)
        result = journal.record_global_pause(
            cycle_id="c-global",
            reason="startup_reconciliation_unconfirmed",
            universe_count=247,
            active_trade_status="IDLE",
            context={"retry_sec": 5.0},
            ts=1000.0,
        )
        assert result["written"] is True
        payload = json.loads(path.read_text(encoding="utf-8").splitlines()[0])
        assert payload["event"] == "pre_candidate_funnel_global_pause"
        assert payload["reason"] == "startup_reconciliation_unconfirmed"
        assert payload["universe_count"] == 247
        assert payload["decision_effect"] == "research_only_no_live_authority"


def test_sampled_funnel_analysis_respects_target_before_stop_order() -> None:
    from tekel_funnel_analysis import build_episodes, evaluate_episodes

    traces = [
        {
            "ts": 1000.0,
            "symbol": "AAA",
            "scan_symbol": "AAAUSDT",
            "trade_symbol": "AAAUSDC",
            "trade_price": 100.0,
            "terminal_stage": "daily_filter",
            "terminal_outcome": "BLOCK",
            "terminal_reason": "daily_gain_filter",
            "coverage": "deep_scan_no_candidate",
            "funnel_trace_id": "f1",
            "candidate_emitted": False,
        },
        {"ts": 1060.0, "symbol": "AAA", "trade_price": 102.2, "terminal_stage": "daily_filter", "terminal_outcome": "BLOCK", "terminal_reason": "daily_gain_filter", "candidate_emitted": False},
        {"ts": 1120.0, "symbol": "AAA", "trade_price": 95.0, "terminal_stage": "daily_filter", "terminal_outcome": "BLOCK", "terminal_reason": "daily_gain_filter", "candidate_emitted": False},
        {
            "ts": 2000.0,
            "symbol": "BBB",
            "scan_symbol": "BBBUSDT",
            "trade_symbol": "BBBUSDC",
            "trade_price": 100.0,
            "terminal_stage": "scan_quote_volume",
            "terminal_outcome": "BLOCK",
            "terminal_reason": "scan_quote_volume_below_minimum",
            "coverage": "deep_scan_no_candidate",
            "funnel_trace_id": "f2",
            "candidate_emitted": False,
        },
        {"ts": 2060.0, "symbol": "BBB", "trade_price": 95.0, "terminal_stage": "scan_quote_volume", "terminal_outcome": "BLOCK", "terminal_reason": "scan_quote_volume_below_minimum", "candidate_emitted": False},
        {"ts": 2120.0, "symbol": "BBB", "trade_price": 103.0, "terminal_stage": "scan_quote_volume", "terminal_outcome": "BLOCK", "terminal_reason": "scan_quote_volume_below_minimum", "candidate_emitted": False},
    ]
    episodes = build_episodes(traces)
    outcomes = evaluate_episodes(traces, episodes, horizon_sec=3600.0, target_pct=0.02, stop_pct=-0.04)
    by_symbol = {row["symbol"]: row for row in outcomes}
    assert by_symbol["AAA"]["target_before_stop"] is True
    assert by_symbol["BBB"]["target_before_stop"] is False
    assert by_symbol["AAA"]["live_calibration_eligible"] is False
