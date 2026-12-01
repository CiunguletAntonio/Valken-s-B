#!/usr/bin/env python3
from __future__ import annotations

import json
import tempfile
import time
from pathlib import Path

from market_stream import MarketStreamCache
from tekel_market_context import RollingMarketContextWindow
from tekel_funnel_trace import DEFERRED, PASS, FunnelTraceJournal, finalize_trace, mark_not_evaluated_after, new_trace, record_stage
from tekel_funnel_analysis import build_episodes, evaluate_episodes, iter_traces
from tekel_gate_value_analysis import analyze as analyze_gate_value
from tekel_v8232_execution_reliability_tests import app

VERSION = "TEKEL_V8_23_43_8_STREAM_TIME_ADMISSION_CONTRACTS"


def _observed(symbol: str, f30m: float = 0.02, f1h: float = 0.03) -> dict:
    return {
        "symbol": symbol,
        "scan_symbol": f"{symbol}USDT",
        "trade_symbol": f"{symbol}USDC",
        "scan_status": "watch",
        "f30m": f30m,
        "f1h": f1h,
        "movement_type": "reclaim_continuation",
        "movement_next_focus": "retest",
        "market_returns_known": True,
        "movement_observation_known": True,
        "trade_qv24h": 1_000_000,
    }


def _deferred(symbol: str) -> dict:
    return {
        "symbol": symbol,
        "scan_symbol": f"{symbol}USDT",
        "trade_symbol": f"{symbol}USDC",
        "scan_status": "deferred",
        "f30m": 0.0,
        "f1h": 0.0,
        "movement_type": "unknown",
        "movement_next_focus": "none",
        "market_returns_known": False,
        "movement_observation_known": False,
        "trade_qv24h": 1_000_000,
    }


def test_rolling_market_context_accumulates_real_observations_across_rotation() -> None:
    window = RollingMarketContextWindow(max_age_sec=180)
    snap1 = window.update([_observed(f"A{i}") for i in range(70)], now_ts=1000, expected_universe_count=247)
    snap2 = window.update([_observed(f"B{i}") for i in range(70)], now_ts=1020, expected_universe_count=247)
    snap3 = window.update([_observed(f"C{i}") for i in range(70)], now_ts=1040, expected_universe_count=247)
    assert snap1["observed_count"] == 70
    assert snap2["observed_count"] == 140
    assert snap3["observed_count"] == 210
    assert snap3["coverage_ratio"] > 0.80


def test_live_market_context_uses_rolling_observed_rows_when_coverage_is_sufficient() -> None:
    current = [_observed(f"L{i}") for i in range(5)] + [_deferred(f"D{i}") for i in range(95)]
    rolling = {
        "rows": [_observed(f"R{i}") for i in range(80)],
        "observed_count": 80,
        "expected_universe_count": 100,
        "coverage_ratio": 0.80,
        "oldest_observation_age_sec": 50.0,
        "newest_observation_age_sec": 1.0,
    }
    snap = app._build_market_context_snapshot(current, [], 1000.0, False, rolling_window_snapshot=rolling)
    assert snap["live_authority_basis"] == "rolling_observed_rows"
    assert snap["rolling_coverage_sufficient"] is True
    assert snap["positive_30m_ratio"] == 1.0
    assert snap["legacy_positive_30m_ratio"] == 0.05
    assert snap["market_stress_state"] == "CONSTRUCTIVE"
    assert snap["legacy_market_stress_state"] == "COLD_SELECTIVE"


def test_live_market_context_fails_closed_during_rolling_warmup() -> None:
    current = [_observed("A")] + [_deferred(f"D{i}") for i in range(9)]
    rolling = {"rows": [_observed("A")], "observed_count": 1, "expected_universe_count": 10, "coverage_ratio": 0.1}
    snap = app._build_market_context_snapshot(current, [], 1000.0, False, rolling_window_snapshot=rolling)
    assert snap["live_authority_basis"] == "insufficient_rolling_coverage"
    assert snap["rolling_coverage_sufficient"] is False
    assert snap["market_stress_state"] == "UNKNOWN_STALE"
    assert "market_context_insufficient_rolling_coverage" in snap["market_stress_profile"]["reasons"]


def _trace(cycle: str, price: float = 1.0) -> dict:
    tr = new_trace(cycle_id=cycle, ts=1000.0, symbol="AAA", scan_symbol="AAAUSDT", trade_symbol="AAAUSDC", analysis_price=price, trade_price=price)
    record_stage(tr, "universe_pair", PASS)
    record_stage(tr, "rest_scan_budget", DEFERRED, reason="budget")
    mark_not_evaluated_after(tr, "rest_scan_budget", reason="budget")
    return finalize_trace(tr, terminal_stage="rest_scan_budget", terminal_outcome=DEFERRED, terminal_reason="budget")


def test_funnel_journal_separates_structural_and_price_heartbeats() -> None:
    with tempfile.TemporaryDirectory() as td:
        path = Path(td) / "tekel_pre_candidate_funnel.jsonl"
        journal = FunnelTraceJournal(path, heartbeat_sec=900, price_heartbeat_sec=60, max_bytes=1024 * 1024, backup_count=2)
        row = _trace("c1", 1.0)
        first = journal.record_cycle(cycle_id="c1", traces=[row], ts=1000.0)
        assert first["snapshot_mode"] == "full_structural_heartbeat"
        second = journal.record_cycle(cycle_id="c2", traces=[row], ts=1061.0)
        assert second["snapshot_mode"] == "price_only"
        payloads = [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines()]
        assert payloads[0]["schema_version"] == 3
        first_trace = payloads[0]["traces"][0]
        assert first_trace["not_evaluated_stages"]
        assert all(stage["outcome"] != "NOT_EVALUATED" for stage in first_trace["stages"])
        assert payloads[1]["traces"] == []
        assert payloads[1]["price_sample_count"] == 1
        assert payloads[1]["price_samples"][0][0] == "AAA"


def test_funnel_analysis_consumes_compact_price_samples_without_creating_fake_episodes() -> None:
    with tempfile.TemporaryDirectory() as td:
        path = Path(td) / "tekel_pre_candidate_funnel.jsonl"
        journal = FunnelTraceJournal(path, heartbeat_sec=900, price_heartbeat_sec=60, max_bytes=1024 * 1024, backup_count=2)
        row = _trace("c1", 100.0)
        journal.record_cycle(cycle_id="c1", traces=[row], ts=1000.0)
        row2 = _trace("c2", 102.5)
        journal.record_cycle(cycle_id="c2", traces=[row2], ts=1061.0)
        rows = list(iter_traces(path))
        episodes = build_episodes(rows)
        assert len(episodes) == 1
        outcomes = evaluate_episodes(rows, episodes, horizon_sec=3600, target_pct=0.02, stop_pct=-0.04)
        assert outcomes and outcomes[0]["target_before_stop"] is True


class _FakeWS:
    def __init__(self) -> None:
        self.sent: list[dict] = []
        self.close_count = 0
    def send(self, payload: str) -> None:
        self.sent.append(json.loads(payload))
    def close(self) -> None:
        self.close_count += 1


def _stream() -> MarketStreamCache:
    return MarketStreamCache(
        enabled=True, base_url="wss://stream.binance.com:9443", stale_sec=5, reconnect_sec=1,
        live_tape_enabled=True, live_depth_enabled=True, live_tape_max_symbols=40,
        live_depth_max_symbols=16, watchlist_stability_min_sec=0, watchlist_overlap_hold_ratio=0,
        stream_control_ack_timeout_sec=1.0, log=lambda *_a, **_k: None,
    )


def test_depth_subscription_ack_timeout_reconciles_before_reconnect() -> None:
    stream = _stream(); ws = _FakeWS()
    stream._depth_ws = ws; stream._depth_connected = True; stream._depth_watchlist = {"AAAUSDC"}
    name = stream._depth_stream_names(["AAAUSDC"])[0]
    assert stream._send_stream_control(ws, "SUBSCRIBE", [name], stream_type="depth")
    first_id = ws.sent[-1]["id"]
    stream._pending_subscription_requests[first_id]["sent_ts"] = time.monotonic() - 2.0
    assert stream._check_stream_control_timeouts(stream_type="depth") is True
    assert ws.close_count == 0
    assert ws.sent[-1]["method"] == "LIST_SUBSCRIPTIONS"
    query_id = ws.sent[-1]["id"]
    stream._on_depth_message(json.dumps({"result": [name], "id": query_id}))
    assert name in stream._depth_subscribed_streams
    assert ws.close_count == 0
    status = stream.status()["live_depth"]
    assert status["subscription_reconciliation_requested_count"] >= 1
    assert status["subscription_reconciliation_success_count"] >= 1


def test_subscription_reconciliation_timeout_remains_fail_closed() -> None:
    stream = _stream(); ws = _FakeWS()
    stream._depth_ws = ws; stream._depth_connected = True; stream._depth_watchlist = {"AAAUSDC"}
    assert stream._send_stream_control(ws, "LIST_SUBSCRIPTIONS", [], stream_type="depth")
    query_id = ws.sent[-1]["id"]
    stream._pending_subscription_requests[query_id]["sent_ts"] = time.monotonic() - 2.0
    assert stream._check_stream_control_timeouts(stream_type="depth") is True
    assert ws.close_count == 1
    assert stream._depth_reconnect.is_set()



def test_gate_value_analysis_joins_outcomes_and_deduplicates_opportunities() -> None:
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        rows = [
            {
                "event": "blocked_counterfactual_opened", "decision_key": "d1",
                "opportunity_cycle_id": "o1", "blocked_stage": "advanced_detection",
                "all_blocking_gate_stages": ["advanced_detection", "market_regime_admission"],
                "unique_veto_at_decision": False, "redundant_veto_at_decision": True,
            },
            {
                "event": "blocked_counterfactual_outcome_finalized", "decision_key": "d1",
                "opportunity_cycle_id": "o1", "close_reason": "research_target_hit",
                "max_unrealized_pct": 0.025, "min_unrealized_pct": -0.005,
                "time_to_target_sec": 120.0,
            },
            {
                "event": "blocked_counterfactual_opened", "decision_key": "d2",
                "opportunity_cycle_id": "o1", "blocked_stage": "market_regime_admission",
                "all_blocking_gate_stages": ["market_regime_admission"],
                "unique_veto_at_decision": True, "redundant_veto_at_decision": False,
            },
            {
                "event": "blocked_counterfactual_outcome_finalized", "decision_key": "d2",
                "opportunity_cycle_id": "o1", "close_reason": "research_stop_hit",
                "max_unrealized_pct": 0.001, "min_unrealized_pct": -0.041,
                "time_to_target_sec": 0.0,
            },
        ]
        lines = []
        for idx, row in enumerate(rows):
            lines.append(f"2026-09-27 12:00:0{idx},000 | INFO | " + json.dumps(row, separators=(",", ":")))
        (root / "botafin.log").write_text("\n".join(lines) + "\n", encoding="utf-8")
        report = analyze_gate_value(root)
        assert report["joined_decision_count"] == 2
        assert report["deduplicated_opportunity_count"] == 1
        assert report["statistical_contract"]["live_calibration_eligible"] is False
        by_stage = {row["gate_stage"]: row for row in report["gate_participation_opportunity_deduplicated"]}
        assert by_stage["advanced_detection"]["decision_count"] == 1
        assert by_stage["market_regime_admission"]["target_hit_count"] == 1

def test_release_identity_and_trading_contracts_are_preserved() -> None:
    assert app.APP_VERSION == VERSION
    assert str(app.TRADE_BALANCE_PCT) == "0.98"
    assert app.OCO_DECISION_TRIGGER_PCT == app.Decimal("0.0120")
    assert app.OCO_TARGET_MIN_PCT == app.Decimal("0.0200")
    assert app.OCO_TARGET_MAX_PCT == app.Decimal("0.0250")
    assert app.OCO_STOP_TRIGGER_PCT == app.Decimal("0.0100")
    assert app.MARKET_CONTEXT_ROLLING_MAX_AGE_SEC == 600.0
    assert app.MARKET_CONTEXT_MIN_LIVE_COVERAGE_RATIO == 0.60
    assert app.PRE_CANDIDATE_FUNNEL_HEARTBEAT_SEC == 900.0
    assert app.PRE_CANDIDATE_FUNNEL_PRICE_HEARTBEAT_SEC == 60.0


def main() -> None:
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    for test in tests:
        test(); print(f"PASS {test.__name__}")
    print(f"TEKEL V8.23.41 regressions: {len(tests)}/{len(tests)} PASS")


if __name__ == "__main__":
    main()
