"""Regression tests for research isolation and the entry replay contract."""

from __future__ import annotations

from contextlib import contextmanager
from copy import deepcopy
from dataclasses import asdict
from types import SimpleNamespace
from typing import Any

from tekel_unified_decision import assess_trade_path
from tekel_v8232_execution_reliability_tests import app, noop, patched


@contextmanager
def selection_runtime(**overrides: Any):
    clock = SimpleNamespace(value=1_000.0)
    row = app.ReversalRow(
        symbol="AAA", scan_symbol="AAAUSDT", trade_symbol="AAAUSDC",
        last_price=103.0, qv24h=20_000_000, trade_qv24h=10_000_000,
        f3h=0.0, f2h=0.0, f1h=0.0, f30m=0.0,
        vol_ratio=1.0, vol_ratio_2bars=1.0, clean=1.0,
        breakout=False, higher_low=True, dist_from_low_2h=0.0,
        upper_wick=0.0, score=20.0, status="Reclaim Continuation",
        segments={}, btc_1h=0.0, btc_4h=0.0, btc_blocked=False,
    )
    row.alert_state = "BUY_READY"
    row.buy_allowed_by_maturity = True
    row.origin_funnel_trace_id = "funnel-current"
    item = {
        "first_seen_ts": 100.0, "first_price": 100.0,
        "origin_signal_ts": 100.0, "origin_signal_price": 100.0,
        "cycle_funnel_trace_id": "funnel-original",
        "origin_funnel_trace_id": "funnel-original", "alert_state": "BUY_READY",
        "last_live_trigger_ts": 900.0, "last_live_trigger_state": "TRIGGER_NOW",
        "last_live_trigger_profile": {"state": "TRIGGER_NOW"},
        "last_buy_ready_transition_ts": 800.0, "first_buy_ready_ts": 800.0,
    }
    persisted: list[str] = []
    events: list[tuple[str, dict[str, Any]]] = []
    subscriptions: list[str] = []
    options = dict(
        time=SimpleNamespace(time=lambda: clock.value),
        ALERT_LOG={"AAA": item}, ROWS={"AAA": row},
        SCAN_ROWS={"AAA": {"alert_state": "BUY_READY"}}, META={},
        FINALIST_HOLD_STATE={},
        OBSERVATION_FINALIST_HOLD_STATES={"research": {}, "shadow_active_capital": {}, "shadow_scan": {}},
        WEBSOCKET_ENABLED=False,
        _refresh_live_tape_watchlist_from_candidates=lambda *a, reason, **k: subscriptions.append(reason),
        build_liquidity_profile=lambda *a: {"immediate_ok": True},
        _sync_candidate_lifecycle_static_audit=noop,
        _classify_signal_progress_quality=lambda *a: {},
        _classify_entry_drawdown_risk=lambda *a: {},
        _classify_stale_opportunity_rebase=lambda *a: {},
        _legacy_entry_guard_audit_profile=lambda *a: {},
        _attach_shadow_gate_matrix_locked=noop,
        _record_blocked_counterfactual_locked=noop,
        _should_block_entry_drawdown_risk=lambda *a: False,
        _post_sell_reentry_profile_locked=lambda *a: {},
        _current_data_quality_profile=lambda: {"action": "allow"},
        _classify_instant_execution_trigger=lambda *a: {"action": "allow", "state": "TRIGGER_NOW"},
        _sync_unified_candidate_profiles=noop,
        _volume_live_confirmation_block=lambda *a: {},
        _entry_drawdown_live_revalidation_block=lambda *a: {},
        _canonical_candidate_admission_block=lambda *a: {},
        _market_regime_candidate_admission_block=lambda *a: {},
        _instant_execution_should_block=lambda *a: False,
        _tradeability_profile_snapshot_locked=lambda: {"state": "NORMAL"},
        _tradeability_candidate_admission_block=lambda *a: {},
        _adaptive_risk_recovery_profile_snapshot_locked=lambda *a: {"state": "NORMAL"},
        evaluate_recovery_candidate=lambda *a: {},
        _playbook_performance_profile_locked=lambda *a: {},
        _playbook_probation_admission_block=lambda *a: {},
        _current_market_heat_locked=lambda: "normal",
        SELECTION_ROUTER_ENABLED=False,
        _capital_slot_dominance_guard_locked=lambda *a: {},
        log_event=lambda level, event, **kw: events.append((event, kw)),
        log_event_delta=lambda level, event, **kw: events.append((event, kw)),
        persist_alert_state_locked=lambda reason, **kw: persisted.append(reason),
    )
    options.update(overrides)
    with patched(**options):
        yield clock, item, row, persisted, events, subscriptions


def test_research_and_shadow_cannot_commit_rebase_or_rewrite_live_rows() -> None:
    def stale(*_args: Any) -> dict[str, Any]:
        return {"rebase_required": True, "reason": "stale"}

    with selection_runtime(_classify_stale_opportunity_rebase=stale) as (clock, item, row, persisted, events, subscriptions):
        original = deepcopy(item), asdict(row), deepcopy(app.SCAN_ROWS)
        with app.STATE_LOCK:
            for mode in ("research", "shadow_active_capital", "shadow_scan"):
                assert app._pick_best_alert_candidate_locked(decision_mode=mode) is None
            assert (item, asdict(row), app.SCAN_ROWS) == original
            assert not persisted and not subscriptions
            observations = [data for event, data in events if event == "candidate_stale_opportunity_rebase_observed"]
            assert {data["decision_mode"] for data in observations} == {"research", "shadow_active_capital", "shadow_scan"}
            assert all(not data["rebase_committed"] and data["next_signal_lineage"] is None for data in observations)

            assert app._pick_best_alert_candidate_locked(decision_mode="live_entry") is None
            assert item["origin_signal_ts"] == 100.0 and item["origin_signal_price"] == 100.0
            assert item["first_seen_ts"] == clock.value and item["first_price"] == 103.0
            assert item["last_buy_ready_transition_ts"] == item["last_live_trigger_ts"] == 0.0
            assert item["last_live_trigger_profile"] == {}
            assert item["last_strategy_signal_ts"] == clock.value
            assert item["alert_state"] == row.alert_state == app.SCAN_ROWS["AAA"]["alert_state"] == "NEW"
            assert persisted == ["stale_opportunity_rebased"]

            clock.value += 5.0
            row.last_price = 104.0
            row.origin_funnel_trace_id = "funnel-next-observation"
            assert app._pick_best_alert_candidate_locked(decision_mode="live_entry") is None
        committed = [data for event, data in events if event == "candidate_stale_opportunity_rebased"]
        assert len(committed) == 2
        assert committed[1]["previous_signal_lineage"] == {
            **committed[0]["next_signal_lineage"], "observed_funnel_trace_id": "funnel-next-observation",
        }
        assert committed[1]["next_signal_lineage"]["origin_signal_price"] == 100.0
        assert committed[1]["next_signal_lineage"]["origin_funnel_trace_id"] == "funnel-original"
        assert committed[1]["next_signal_lineage"]["cycle_signal_price"] == 104.0
        assert committed[1]["next_signal_lineage"]["cycle_funnel_trace_id"] == "funnel-next-observation"


def test_observations_do_not_change_live_finalist_release_or_trigger_clock() -> None:
    def compete(*_args: Any) -> dict[str, Any]:
        return {"hold_recommended": True, "hold_competitor": {"trade_symbol": "BBBUSDC"}}

    def simulate(interleaved: bool):
        with selection_runtime(
            assess_finalist_competition=compete,
            FINALIST_MAX_HOLD_SEC=3.0,
            FINALIST_HOLD_COOLDOWN_SEC=4.0,
        ) as (clock, item, _row, persisted, _events, subscriptions), app.STATE_LOCK:
            assert app._pick_best_alert_candidate_locked() is None
            live_state = deepcopy(app.FINALIST_HOLD_STATE)
            assert live_state["started_ts"] == 1_000.0
            if interleaved:
                clock.value = 1_001.0
                live_meta = deepcopy(app.META)
                subscription_count = len(subscriptions)
                assert app._pick_best_alert_candidate_locked(decision_mode="research") is None
                assert app._pick_best_alert_candidate_locked(decision_mode="shadow_active_capital") is None
                assert item["last_live_trigger_ts"] == 1_000.0
                assert app.FINALIST_HOLD_STATE == live_state and app.META == live_meta
                assert len(subscriptions) == subscription_count and not persisted

            clock.value = 1_003.0
            result = app._pick_best_alert_candidate_locked()
            assert result is not None
            assert result["finalist_competition_profile"]["bounded_hold_released"]
            if interleaved:
                clock.value = 1_004.0
                observed = app._pick_best_alert_candidate_locked(decision_mode="research")
                assert observed and observed["shadow_only"]
                assert item["last_live_trigger_ts"] == app.FINALIST_HOLD_STATE["last_release_ts"] == 1_003.0
            return result["trade_symbol"], result["selection_ts"], result["decision_trace_id"]

    assert simulate(interleaved=False) == simulate(interleaved=True)


def test_paper_execution_preserves_its_own_rebase_and_waits_for_new_confirmation() -> None:
    with selection_runtime(
        _classify_stale_opportunity_rebase=lambda *_: {"rebase_required": True},
    ) as (_clock, item, row, persisted, _events, _subscriptions), app.STATE_LOCK:
        assert app._pick_best_alert_candidate_locked(decision_mode="paper_entry") is None
        assert not row.buy_allowed_by_maturity and item["alert_state"] == "NEW"
        assert persisted == ["stale_opportunity_rebased"]


def test_legacy_rebase_without_origin_history_is_not_relabelled() -> None:
    item = {"first_seen_ts": 200.0, "first_price": 101.0, "rebase_count": 2,
            "origin_funnel_trace_id": "legacy-ambiguous-trace",
            "previous_stale_alert_snapshot": {"first_seen_ts": 100.0, "first_price": 100.0}}
    missing = app._alert_signal_lineage(item, "current", "funnel-now")
    assert missing["origin_signal_ts"] is None and missing["origin_signal_price"] is None
    assert missing["cycle_signal_ts"] == 200.0 and missing["cycle_signal_price"] == 101.0
    assert missing["origin_funnel_trace_id"] == missing["cycle_funnel_trace_id"] == ""
    assert missing["observed_funnel_trace_id"] == "funnel-now"
    item["rebase_count"] = 1
    recovered = app._alert_signal_lineage(item, "current")
    assert recovered["origin_signal_ts"] == 100.0 and recovered["origin_signal_price"] == 100.0


def test_replay_captures_age_and_volume_used_by_live_trade_path() -> None:
    candidate = {
        "symbol": "AAA", "trade_symbol": "AAAUSDC", "scan_symbol": "AAAUSDT",
        "movement_type": "reclaim_continuation", "status": "Reclaim Continuation",
        "age_sec": 1200.0, "signal_age_sec": 80.0, "volume_state": "volume_on_rejection",
        "volume_quality": "strong", "instant_execution_profile": {"slow_signal_age_sec": 80.0},
        "entry_signal_lineage": {"origin_signal_ts": 10.0, "cycle_signal_ts": 20.0},
    }
    snapshot = app._counterfactual_decision_input(candidate)
    assert snapshot["schema_version"] == 2
    assert snapshot["candidate"]["age_sec"] == 1200.0
    assert snapshot["candidate"]["volume_state"] == "volume_on_rejection"
    assert snapshot["entry_signal_lineage"] == candidate["entry_signal_lineage"]
    expected = assess_trade_path(candidate, snapshot["instant"], snapshot["trade_path_config"])
    assert assess_trade_path(snapshot["candidate"], snapshot["instant"], snapshot["trade_path_config"]) == expected
