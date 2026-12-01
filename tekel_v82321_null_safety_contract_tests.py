#!/usr/bin/env python3
"""V8.23.21 regressions for dynamic payload and persistent-state contracts."""
from __future__ import annotations

from contextlib import contextmanager
from copy import deepcopy
from decimal import Decimal
import json
from pathlib import Path
import queue
import tempfile
import time
from typing import Any, Iterator
from unittest.mock import patch

import app
from tekel_execution_accounting import OrderAccounting
from tekel_learning_replay import analyze as analyze_learning_replay, run_counterfactual_decision_replay
from tekel_research_outcomes import ResearchOutcomeTracker
from tekel_state_schema import CURRENT_SCHEMA_VERSION, validate_runtime_state_payload
from tekel_type_contracts import dict_list_or_empty, dict_or_empty, list_or_empty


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


def _healthy_market_status(*, processor_alive: bool = True) -> dict[str, Any]:
    return {
        "enabled": True,
        "started": True,
        "market_worker_alive": True,
        "last_error": "",
        "last_message_age_sec": 0.1,
        "cached_symbols": 100,
        "stream_control_watchdog_alive": True,
        "live_tape": {
            "enabled": True,
            "started": True,
            "worker_alive": True,
            "last_error": "",
        },
        "live_depth": {
            "enabled": True,
            "started": True,
            "worker_alive": True,
            "processor_alive": processor_alive,
            "last_error": "",
        },
    }


def test_dynamic_container_helpers_reject_incompatible_values() -> None:
    mapping = {"ok": 1}
    values = [1, 2]
    assert dict_or_empty(mapping) is mapping
    assert dict_or_empty(None) == {}
    assert dict_or_empty([("bad", 1)]) == {}
    assert list_or_empty(values) is values
    assert list_or_empty({"bad": True}) == []
    assert dict_list_or_empty([None, {"a": 1}, "bad", {"b": 2}]) == [{"a": 1}, {"b": 2}]


def test_market_health_rejects_missing_or_corrupt_required_workers() -> None:
    globals_for_health = {
        "WEBSOCKET_ENABLED": True,
        "LIVE_TAPE_ENABLED": True,
        "LIVE_DEPTH_ENABLED": True,
        "WEBSOCKET_STALE_SEC": 5,
        "WEBSOCKET_MIN_CACHED_SYMBOLS": 1,
    }
    with patched_app(**globals_for_health):
        assert app.is_market_stream_healthy(_healthy_market_status()) is True
        bad_tape = deepcopy(_healthy_market_status())
        bad_tape["live_tape"] = None
        assert app.is_market_stream_healthy(bad_tape) is False
        bad_depth = deepcopy(_healthy_market_status())
        bad_depth["live_depth"] = "corrupt"
        assert app.is_market_stream_healthy(bad_depth) is False
        missing_market_worker = deepcopy(_healthy_market_status())
        missing_market_worker.pop("market_worker_alive")
        assert app.is_market_stream_healthy(missing_market_worker) is False
        assert app.is_market_stream_healthy(_healthy_market_status(processor_alive=False)) is False


def test_periodic_health_repairs_missing_depth_processor() -> None:
    class FakeMarket:
        def __init__(self) -> None:
            self.start_count = 0

        def status(self) -> dict[str, Any]:
            return _healthy_market_status(processor_alive=self.start_count > 0)

        def start(self) -> None:
            self.start_count += 1

    market = FakeMarket()
    events: list[str] = []
    with patched_app(
        MARKET_STREAM=market,
        WEBSOCKET_ENABLED=True,
        LIVE_TAPE_ENABLED=True,
        LIVE_DEPTH_ENABLED=True,
        WEBSOCKET_STALE_SEC=5,
        WEBSOCKET_MIN_CACHED_SYMBOLS=1,
        WEBSOCKET_HEALTH_RECHECK_SEC=1,
        LAST_WS_HEALTH_RECHECK_TS=0.0,
        LAST_WS_HEALTH_RESULT=False,
        log_event=lambda _level, event, **_fields: events.append(event),
    ):
        assert app.periodic_market_stream_health(force=True) is True
    assert market.start_count == 1
    assert "market_stream_worker_recovery_requested" in events


def test_persisted_accounting_filters_corrupt_commission_rows() -> None:
    raw = {
        "side": "BUY",
        "base_asset": "AAA",
        "quote_asset": "USDC",
        "gross_base_qty": "10",
        "quote_qty": "20",
        "avg_price": "2",
        "net_base_qty": "9.9",
        "fill_count": 1,
        "data_quality": "EXACT_FILLS",
        "commissions": [None, "bad", {"asset": "AAA", "amount": "0.1", "usdc_value": "0.2"}],
    }
    accounting = app._accounting_from_snapshot(
        {"base_asset": "AAA", "buy_commission_json": app.compact_audit_json(raw, 12000)},
        "BUY",
    )
    assert isinstance(accounting, OrderAccounting)
    assert len(accounting.commissions) == 1
    assert accounting.commissions[0].asset == "AAA"


def test_queue_listener_uses_a_bounded_blocking_sentinel() -> None:
    work_queue: queue.Queue[Any] = queue.Queue(maxsize=1)
    listener = app.DrainingQueueListener(work_queue)
    listener.enqueue_sentinel()
    assert work_queue.get_nowait() is None


def test_playbook_ledger_repairs_in_memory_corrupt_rows_without_crashing() -> None:
    now = time.time()
    signature = "reclaim_continuation|retest|none"
    ledger: Any = {
        signature: {
            "samples": [None, "bad", {"ts": now - 1, "pnl_pct": -0.01}],
            "blocked_until_ts": 0.0,
        }
    }
    history = {
        "movement_type": "reclaim_continuation",
        "movement_lifecycle": {"phase": "RETEST"},
        "trade_path_profile": None,
        "pnl_pct": -0.01,
        "symbol": "AAA",
        "trade_symbol": "AAAUSDC",
    }
    with patched_app(
        PLAYBOOK_PERFORMANCE_LEDGER=ledger,
        PLAYBOOK_PERFORMANCE_GUARD_ENABLED=True,
        PLAYBOOK_PERFORMANCE_MIN_SAMPLES=99,
        log_event=lambda *_args, **_kwargs: None,
    ):
        result = app._register_playbook_outcome_locked(history, -0.01, now_ts=now)
    assert result["enabled"] is True
    assert all(isinstance(row, dict) for row in ledger.values())
    assert all(all(isinstance(sample, dict) for sample in row["samples"]) for row in ledger.values())
    assert len(ledger[signature]["samples"]) == 2


def test_playbook_profile_treats_corrupt_nested_memory_as_empty_evidence() -> None:
    ledger: Any = {
        "reclaim_continuation|retest|none": None,
        "reclaim_continuation|retest|*": {"samples": [None, "bad"]},
    }
    candidate: dict[str, Any] = {
        "movement_type": "reclaim_continuation",
        "lifecycle_phase": "RETEST",
        "lifecycle_gate_profile": None,
        "trade_path_profile": None,
    }
    with patched_app(PLAYBOOK_PERFORMANCE_LEDGER=ledger):
        profile = app._playbook_performance_profile_locked(candidate, now=time.time())
    assert profile["blocked"] is False
    assert profile["sample_count"] == 0


def test_corrupt_unified_profiles_remain_watch_not_executable() -> None:
    candidate: dict[str, Any] = {"trade_symbol": "AAAUSDC"}
    instant: dict[str, Any] = {"lifecycle_gate_profile": None}
    with patched_app(EXPECTANCY_CALIBRATION_ENABLED=False), patch.object(
        app,
        "_current_data_quality_profile",
        return_value={"state": "SAFE", "action": "allow", "reasons": []},
    ):
        app._sync_unified_candidate_profiles(candidate, instant)
    assert isinstance(candidate["trade_path_profile"], dict)
    assert candidate["net_expectancy_profile"]["action"] == "watch"
    assert candidate["normalized_entry_state"] == "WATCHING"


def test_instant_engine_rejects_corrupt_tape_and_depth_profiles() -> None:
    candidate: dict[str, Any] = {
        "trade_symbol": "AAAUSDC",
        "movement_type": "reclaim_continuation",
        "signal_progress_profile": None,
        "entry_drawdown_profile": {"entry_timing_profile": None},
    }
    micro: dict[str, Any] = {
        "available": True,
        "ret_3s": 0.0,
        "ret_10s": 0.0,
        "ret_30s": 0.0,
        "ret_60s": 0.0,
        "spread_pct": 0.0,
        "pullback_from_peak_pct": 0.0,
        "price_position_0_1": 0.5,
        "updates_10s": 10,
        "updates_30s": 30,
        "tape_profile": None,
        "depth_profile": "corrupt",
    }
    with patched_app(
        INSTANT_ENGINE_ENABLED=True,
        LIVE_TAPE_ENABLED=True,
        LIVE_TAPE_REQUIRE_FOR_BUY=True,
    ):
        result = app._classify_instant_execution_trigger(candidate, micro)
    assert result["action"] == "watch"
    assert result["state"] == "TAPE_WAIT_REQUIRED"


def test_shadow_and_profit_profiles_cannot_promote_corrupt_nested_payloads() -> None:
    shadow = app._shadow_executable_alternative_profile(
        {
            "trade_symbol": "AAAUSDC",
            "normalized_entry_state": app.STATE_EXECUTABLE,
            "data_quality_profile": None,
            "trade_path_profile": "bad",
            "net_expectancy_profile": ["bad"],
        },
        "BBBUSD",
    )
    assert shadow["fully_executable"] is False

    class CorruptMarket:
        def momentum_profile(self, *_args: Any, **_kwargs: Any) -> Any:
            return None

        def tape_profile(self, *_args: Any, **_kwargs: Any) -> Any:
            return "bad"

        def depth_profile(self, *_args: Any, **_kwargs: Any) -> Any:
            return ["bad"]

    with patched_app(MARKET_STREAM=CorruptMarket()):
        micro = app._active_trade_profit_continuation_micro_profile("AAAUSDC")
    assert micro["tape_available"] is False
    assert micro["depth_available"] is False
    assert micro["tape_profile"] == {}
    assert micro["depth_profile"] == {}


def test_blocked_gate_snapshot_normalizes_corrupt_profiles() -> None:
    candidate: dict[str, Any] = {
        "data_quality_profile": None,
        "trade_path_profile": "bad",
        "net_expectancy_profile": ["bad"],
    }
    snapshot = app._blocked_gate_profile_snapshot(candidate, "data_quality_watch", "data_quality")
    assert snapshot["profile"] == {}
    assert snapshot["path_action"] == ""
    assert snapshot["expectancy_action"] == ""


def test_missing_volume_intelligence_profile_fails_closed() -> None:
    with patched_app(VOLUME_INTELLIGENCE_ENABLED=True):
        result = app._volume_live_confirmation_block(
            {"trade_symbol": "AAAUSDC", "volume_vitality_profile": None},
            {"tape_available": True, "depth_available": True},
        )
    assert result["blocked"] is True
    assert result["reason"] == "volume_intelligence_profile_missing_fail_closed"


def test_runtime_state_contract_rejects_risk_and_ledger_corruption() -> None:
    base: dict[str, Any] = {"schema_version": CURRENT_SCHEMA_VERSION, "active_trade": {"status": "IDLE"}}
    bad_cases: list[Any] = [
        ["not-a-mapping"],
        {"schema_version": CURRENT_SCHEMA_VERSION, "active_trade": None},
        {**base, "last_realized_pnl_pct": "NaN"},
        {**base, "daily_risk_closed_trades": "not-a-number"},
        {**base, "daily_risk_losing_trades": -1},
        {**base, "active_trade": {"status": "IDLE", "buy_qty": True}},
        {**base, "active_trade": {"status": "IDLE", "buy_order_id": 1.5}},
        {**base, "active_trade": {"status": "IDLE", "runner_active": "yes"}},
        {**base, "active_trade": {"status": 5}},
        {**base, "trade_history": {}},
        {**base, "global_risk_recent_results": [None]},
        {**base, "close_effects_outbox": []},
        {**base, "post_loss_recovery": {"": {}}},
        {**base, "playbook_performance_ledger": []},
        {**base, "playbook_performance_ledger": {"reclaim|retest|none": None}},
        {**base, "playbook_performance_ledger": {"reclaim|retest|none": {"samples": [None]}}},
    ]
    for payload in bad_cases:
        try:
            validate_runtime_state_payload(payload)
        except ValueError as exc:
            assert str(exc).startswith("runtime_state_")
        else:
            raise AssertionError("corrupt safety state was accepted")


def test_corrupt_runtime_state_enters_recovery_before_global_load() -> None:
    with tempfile.TemporaryDirectory() as td:
        state = Path(td) / "state.json"
        state.write_text(
            json.dumps({
                "schema_version": CURRENT_SCHEMA_VERSION,
                "active_trade": {"status": "IDLE"},
                "daily_risk_closed_trades": "corrupt",
            }),
            encoding="utf-8",
        )
        with patched_app(
            STATE_FILE=state,
            LEGACY_STATE_FILE=Path(td) / "missing.json",
            ACTIVE_TRADE=app.ActiveTrade(),
            STATE_PERSISTENCE_HEALTHY=True,
            STATE_RECOVERY_REQUIRED=False,
            STATE_RECOVERY_REASON="",
            log_event=lambda *_args, **_kwargs: None,
        ):
            app.load_runtime_state_from_disk()
            assert app.STATE_PERSISTENCE_HEALTHY is False
            assert app.STATE_RECOVERY_REQUIRED is True
            assert app.ACTIVE_TRADE.status == "STATE_RECOVERY_REQUIRED"
            assert "runtime_state_invalid_number:daily_risk_closed_trades" in app.STATE_RECOVERY_REASON


def test_research_state_load_sanitizes_dynamic_container_rows() -> None:
    with tempfile.TemporaryDirectory() as td:
        state = Path(td) / "research.json"
        journal = Path(td) / "research.jsonl"
        state.write_text(
            json.dumps({
                "schema_version": 3,
                "active": {"good": {"trade_symbol": "AAAUSDC"}, "bad": None},
                "completed_count": 1,
                "recent_completed": [None, {"decision_key": "done"}, "bad"],
                "single_slot_active": None,
                "single_slot_completed_count": 0,
                "single_slot_skipped_count": 0,
                "single_slot_recent_completed": [None, {"decision_key": "single"}],
                "seen_decisions": {"good": 1.0},
                "journal_outbox": {"bad": None},
            }),
            encoding="utf-8",
        )
        tracker = ResearchOutcomeTracker(
            state,
            journal,
            fee_rate=Decimal("0.001"),
            slippage_pct=Decimal("0.0005"),
            max_hold_sec=3600,
        )
        snapshot = tracker.snapshot()
    assert snapshot["state_healthy"] is True
    assert snapshot["active_count"] == 1
    assert len(snapshot["recent_completed"]) == 1
    assert len(snapshot["single_slot_recent_completed"]) == 1
    assert snapshot["journal_outbox_count"] == 0


def test_research_adaptive_proxy_and_diagnostics_filter_corrupt_rows() -> None:
    with tempfile.TemporaryDirectory() as td:
        tracker = ResearchOutcomeTracker(
            Path(td) / "research.json",
            Path(td) / "research.jsonl",
            fee_rate=Decimal("0.001"),
            slippage_pct=Decimal("0.0005"),
            max_hold_sec=3600,
            single_slot_exit_policy={"adaptive_hold_config": app._adaptive_hold_config()},
        )
        row: dict[str, Any] = {
            "entry_ts": 1000.0,
            "current_unrealized_pct": -0.005,
            "max_unrealized_pct": 0.001,
            "min_unrealized_pct": -0.01,
            "adaptive_recovery_samples": [None, "bad", {"ts": 1100.0, "pct": -0.006}],
        }
        tracker._single_slot_proxy_reason(row, age=200.0)
        assert all(isinstance(sample, dict) for sample in row["adaptive_recovery_samples"])
        tracker.recent_completed = [{
            "path_classification": "DIRECT_CONTINUATION",
            "realized_net_pnl_pct": 0.01,
            "predicted_net_expectancy_pct": None,
            "max_unrealized_pct": 0.02,
            "expected_mfe_p50_pct": None,
        }]
        diagnostics = tracker.diagnostics(min_samples=1)
    assert diagnostics["sample_count"] == 1
    assert diagnostics["all_opportunities"]["median_net_expectancy_error_pct"] == 0.0


def test_counterfactual_replay_treats_corrupt_nested_inputs_as_watch() -> None:
    events = [{
        "event": "buy_decision_explained",
        "decision_trace_id": "trace-corrupt",
        "trade_symbol": "AAAUSDC",
        "counterfactual_decision_input": {
            "candidate": None,
            "instant": "bad",
            "trade_path_config": None,
            "net_expectancy_config": None,
            "recorded_data_action": "watch",
        },
    }]
    result = run_counterfactual_decision_replay(events)
    assert result["input_snapshots_available"] == 1
    assert result["rows"][0]["would_admit"] is False
    assert result["rows"][0]["counterfactual_state"] == "WATCHING"


def test_learning_analysis_normalizes_corrupt_historical_profiles() -> None:
    with tempfile.TemporaryDirectory() as td:
        logs = Path(td)
        trade = {
            "symbol": "AAA",
            "trade_symbol": "AAAUSDC",
            "sell_ts": 1000.0,
            "sell_price": 2.0,
            "movement_type": "reclaim_continuation",
            "movement_family": "reclaim",
            "movement_lifecycle": None,
            "instant_execution": {
                "pre_buy_profile": {
                    "lifecycle_phase": "RETEST",
                    "lifecycle_verdict": "ALLOW",
                    "lifecycle_gate_profile": {
                        "trade_path_profile": {"classification": "CONTROLLED_RETEST"},
                        "net_expectancy_profile": {"net_expectancy_pct": 0.01},
                    },
                },
                "selection_profile": "bad",
            },
            "trade_path_profile": None,
            "net_expectancy_profile": "bad",
            "pnl_pct": 0.005,
        }
        (logs / "botafin_trades.jsonl").write_text(json.dumps(trade) + "\n", encoding="utf-8")
        report = analyze_learning_replay(logs)
    assert report["closed_trades"] == 1
    assert report["per_trade"][0]["lifecycle_phase"] == "RETEST"
    assert report["per_trade"][0]["path_classification"] == "CONTROLLED_RETEST"
    assert report["per_trade"][0]["net_expectancy_pct"] == 0.01


def test_type_validation_uses_the_selected_runtime_interpreter() -> None:
    source = Path("validate_types.sh").read_text(encoding="utf-8")
    assert "--pythonpath \"$PYTHON_BIN\"" in source
    assert "requirements-typecheck.lock" in source


def main() -> None:
    tests = [(name, value) for name, value in sorted(globals().items()) if name.startswith("test_") and callable(value)]
    for _name, test in tests:
        test()
    print({"tekel_v82321_null_safety_contract_tests": "ok", "tests": len(tests)})


if __name__ == "__main__":
    main()
