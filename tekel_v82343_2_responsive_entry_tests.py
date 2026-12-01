"""Entry scheduling regressions. Synthetic feeds, no network or real orders."""
from __future__ import annotations

from contextlib import contextmanager
import copy
import threading
from types import SimpleNamespace

from tekel_v8232_execution_reliability_tests import app, patched, reset, noop


class Feed:
    count = 1

    def status(self):
        return {"mini_update_count": self.count, "connect_count": 1,
                "live_tape": {"agg_trade_count": self.count, "connect_count": 1},
                "live_depth": {"depth_update_count": self.count, "connect_count": 1}}

    def set_tape_watchlist(self, *_a, **_k):
        raise AssertionError("fast reevaluation must not rotate subscriptions")


@contextmanager
def runtime(**overrides):
    reset()
    clock = SimpleNamespace(value=1_000_000.0)
    feed = Feed()
    options = dict(
        AUTO_TRADING_ENABLED=True, PAPER_TRADING_ENABLED=False, PAPER_ENGINE=None,
        TRADING_RUNTIME_READY=True, STARTUP_RECONCILED=True,
        ENTRY_REEVALUATION_ENABLED=True, SHUTDOWN_EVENT=threading.Event(),
        ENTRY_START_LOCK=threading.Lock(), ENTRY_CONTEXT={"source_scan_ts": clock.value, "cycle_id": "scan-1"},
        ENTRY_LAST_INPUT_WATERMARK=None, ENTRY_RETRY_NOT_BEFORE_MONO=0.0,
        MARKET_STREAM=feed, USER_DATA_STREAM=SimpleNamespace(status=lambda: {}),
        EQUITY_DRAWDOWN_GUARD_ENABLED=False,
        is_market_stream_healthy=lambda *_: True, is_user_data_stream_healthy=lambda *_: True,
        time=SimpleNamespace(time=lambda: clock.value, monotonic=lambda: clock.value),
        trade_start_block_reason_locked=lambda: "", log_event=noop, log_event_delta=noop,
        save_runtime_state_locked=lambda *_a, **_k: True,
    )
    options.update(overrides)
    with patched(**options):
        app.META["market_analysis_mode"] = "normal_scan"
        app.META["scan_paused"] = False
        app.ALERT_LOG.clear()
        app.ALERT_LOG["AAA"] = {"cycles_seen": 3}
        yield clock, feed


def test_short_live_window_between_slow_scans_is_observed_without_new_signal():
    def simulate(fast):
        with runtime() as (clock, feed):
            origin = clock.value
            selections, submissions = [], []

            def select(**options):
                selections.append(clock.value - origin)
                if 4 <= clock.value - origin < 7:
                    return {"symbol": "AAA", "trade_symbol": "AAAUSDC"}
                return None

            def submit(candidate):
                submissions.append((clock.value - origin, candidate["trade_symbol"]))
                app.ACTIVE_TRADE = app.ActiveTrade(status="HOLDING", symbol="AAAUSDC", buy_qty=1)

            with patched(_pick_best_alert_candidate_locked=select, _place_buy_and_sell_for_candidate=submit):
                for second in range(16):
                    clock.value = origin + second
                    feed.count += 1
                    if fast:
                        app._entry_reevaluation_cycle_once()
                    elif second % 15 == 0:
                        app.maybe_start_trade()
            assert app.ALERT_LOG["AAA"]["cycles_seen"] == 3
            return selections, submissions

    assert simulate(False)[1] == []
    _, submissions = simulate(True)
    assert submissions == [(4.0, "AAAUSDC")]


def test_identical_input_is_not_counted_as_new_live_confirmation():
    with runtime() as (clock, feed):
        seen = []
        with patched(_pick_best_alert_candidate_locked=lambda **kw: seen.append(kw)):
            assert app._entry_reevaluation_cycle_once()
            clock.value += 1
            assert not app._entry_reevaluation_cycle_once()
            feed.count += 1
            assert app._entry_reevaluation_cycle_once()
        assert len(seen) == 2
        assert all(x == {"decision_mode": "live_entry", "refresh_subscriptions": False} for x in seen)
        assert app.ALERT_LOG["AAA"]["cycles_seen"] == 3


def test_new_scan_can_be_evaluated_without_a_new_stream_counter():
    with runtime():
        with patched(_pick_best_alert_candidate_locked=lambda **_: None):
            assert app._entry_reevaluation_cycle_once()
            app.ENTRY_CONTEXT["cycle_id"] = "scan-2"
            assert app._entry_reevaluation_cycle_once()


def test_fast_worker_cannot_run_in_paper_or_analysis_mode():
    for options in ({"AUTO_TRADING_ENABLED": False},
                    {"AUTO_TRADING_ENABLED": False, "PAPER_TRADING_ENABLED": True},
                    {"ENTRY_REEVALUATION_ENABLED": False}):
        with runtime(**options):
            assert not app._entry_reevaluation_cycle_once()


def test_startup_preflight_position_outbox_rate_and_shutdown_remain_hard_gates():
    configurations = (
        {"STARTUP_RECONCILED": False}, {"TRADING_RUNTIME_READY": False},
        {"ACTIVE_TRADE": app.ActiveTrade(status="BUY_SUBMIT_UNCERTAIN", symbol="AAAUSDC")},
        {"CLOSE_EFFECTS_OUTBOX": {"pending": {}}},
        {"_rate_limit_cooldown_remaining_sec": lambda: 5.0},
    )
    for options in configurations:
        with runtime(**options):
            with patched(_pick_best_alert_candidate_locked=lambda **_: (_ for _ in ()).throw(AssertionError("gate bypass"))):
                assert not app._entry_reevaluation_cycle_once()
    with runtime():
        app.SHUTDOWN_EVENT.set()
        assert not app._entry_reevaluation_cycle_once()
        assert not app.maybe_start_trade()


def test_restored_heartbeat_does_not_authorize_fast_entries():
    with runtime():
        app.ENTRY_CONTEXT.clear()
        app.META["ts"] = 1_000_000.0
        assert not app._entry_reevaluation_cycle_once()
        assert app.META["entry_evaluator"]["skip_reason"] == "waiting_for_completed_scan"


def test_stale_future_and_paused_contexts_cannot_be_used():
    for delta in (-61.0, 1.0):
        with runtime() as (clock, _):
            app.ENTRY_CONTEXT["source_scan_ts"] = clock.value + delta
            assert not app._entry_reevaluation_cycle_once()
    with runtime():
        app.META["scan_paused"] = True
        assert not app._entry_reevaluation_cycle_once()


def test_risk_guard_is_rechecked_by_shared_trade_owner():
    with runtime(trade_start_block_reason_locked=lambda: "synthetic_daily_loss_stop"):
        with patched(_pick_best_alert_candidate_locked=lambda **_: (_ for _ in ()).throw(AssertionError("risk bypass"))):
            app._entry_reevaluation_cycle_once()
        assert app.META["trade_start_block_reason"] == "synthetic_daily_loss_stop"


def test_unhealthy_equity_does_not_accelerate_signed_recovery_requests():
    with runtime(EQUITY_DRAWDOWN_GUARD_ENABLED=True, EQUITY_DATA_HEALTHY=False,
                 refresh_equity_drawdown_guard=lambda **_: (_ for _ in ()).throw(AssertionError("fast signed recovery"))):
        assert not app._entry_reevaluation_cycle_once()
        assert app.META["entry_evaluator"]["skip_reason"] == "equity_data_unhealthy_wait_for_scan_recovery"


def test_unhealthy_required_streams_cannot_submit_from_fast_worker():
    with runtime(is_market_stream_healthy=lambda *_: False):
        with patched(_pick_best_alert_candidate_locked=lambda **_: (_ for _ in ()).throw(AssertionError("stream bypass"))):
            app._entry_reevaluation_cycle_once()
        assert app.TRADING_RUNTIME_READY is False


def test_scan_and_fast_worker_cannot_submit_two_orders_concurrently():
    entered, release = threading.Event(), threading.Event()
    submitted = []
    errors = []
    with runtime():
        def submit(candidate):
            submitted.append(candidate)
            entered.set()
            assert release.wait(timeout=2)
            app.ACTIVE_TRADE = app.ActiveTrade(status="BUY_SUBMIT_UNCERTAIN", symbol="AAAUSDC")

        def first_owner():
            try:
                app.maybe_start_trade()
            except Exception as exc:
                errors.append(str(exc))

        with patched(_pick_best_alert_candidate_locked=lambda **_: {"trade_symbol": "AAAUSDC"},
                     _place_buy_and_sell_for_candidate=submit):
            worker = threading.Thread(target=first_owner)
            worker.start()
            try:
                assert entered.wait(timeout=2)
                assert not app._entry_reevaluation_cycle_once()
            finally:
                release.set()
                worker.join(timeout=2)
            assert not worker.is_alive() and not errors
            assert not app._entry_reevaluation_cycle_once()
    assert len(submitted) == 1


def test_execution_error_uses_old_scan_retry_cadence_instead_of_one_second_retry():
    with runtime() as (clock, feed):
        attempts = []
        def fail(_candidate):
            attempts.append(clock.value)
            raise RuntimeError("synthetic deterministic pre-BUY rejection")
        with patched(_pick_best_alert_candidate_locked=lambda **_: {"trade_symbol": "AAAUSDC"},
                     _place_buy_and_sell_for_candidate=fail, reset_trade_state=noop):
            assert app._entry_reevaluation_cycle_once()
            app.ACTIVE_TRADE = app.ActiveTrade()
            clock.value += 1
            feed.count += 1
            assert not app._entry_reevaluation_cycle_once()
            assert not app.maybe_start_trade()
            clock.value += app.SCAN_EVERY_SEC
            assert app._entry_reevaluation_cycle_once()
        assert len(attempts) == 2


def test_owner_is_released_and_backoff_set_after_unhandled_selection_error():
    with runtime():
        with patched(_pick_best_alert_candidate_locked=lambda **_: (_ for _ in ()).throw(RuntimeError("synthetic selection failure"))):
            try:
                app._entry_reevaluation_cycle_once()
            except RuntimeError:
                pass
            else:
                raise AssertionError("expected selection error")
        assert not app.ENTRY_START_LOCK.locked()
        assert app.ENTRY_LAST_INPUT_WATERMARK is None
        assert app.ENTRY_RETRY_NOT_BEFORE_MONO > app.time.monotonic()


def test_real_maturity_gate_does_not_increment_cycles_or_rotate_subscriptions():
    row = app.ReversalRow(
        symbol="AAA", scan_symbol="AAAUSDT", trade_symbol="AAAUSDC",
        last_price=0.0, qv24h=20_000_000, trade_qv24h=10_000_000,
        f3h=0.0, f2h=0.0, f1h=0.0, f30m=0.0,
        vol_ratio=0.0, vol_ratio_2bars=0.0, clean=0.0,
        breakout=False, higher_low=False, dist_from_low_2h=0.0,
        upper_wick=0.0, score=0.0, status="Reclaim Continuation",
        segments={}, btc_1h=0.0, btc_4h=0.0, btc_blocked=False,
    )
    row.maturity_reason = "waiting_for_maturity"
    with runtime():
        app.ROWS.clear()
        app.ROWS["AAA"] = row
        before = copy.deepcopy(app.ALERT_LOG["AAA"])
        with patched(build_liquidity_profile=lambda *_: {"immediate_ok": True},
                     _sync_candidate_lifecycle_static_audit=noop,
                     _classify_signal_progress_quality=lambda *_: {},
                     _classify_entry_drawdown_risk=lambda *_: {},
                     _classify_stale_opportunity_rebase=lambda *_: {},
                     _legacy_entry_guard_audit_profile=lambda *_: {},
                     _attach_shadow_gate_matrix_locked=noop,
                     _record_blocked_counterfactual_locked=noop,
                     _candidate_ranking_log_row=lambda c, **_: c,
                     _classify_instant_execution_trigger=lambda *_: (_ for _ in ()).throw(AssertionError("maturity bypass"))):
            for _ in range(3):
                assert app._pick_best_alert_candidate_locked(refresh_subscriptions=False) is None
        assert app.ALERT_LOG["AAA"]["cycles_seen"] == before["cycles_seen"]
        assert row.buy_allowed_by_maturity is False


def test_health_exposes_worker_state_without_modifying_ui_policy_contract():
    with runtime():
        data = app.app.test_client().get("/api/health").get_json()
        assert data["entry_evaluator"]["enabled"] is True
        assert data["entry_evaluator"]["poll_sec"] == 1
        assert data["entry_evaluator"]["worker_alive"] is False
        assert app._ui_contract_snapshot()["single_active_trade"] is True


def test_shutdown_cannot_report_completed_while_entry_owner_thread_is_alive():
    class Worker:
        name = "synthetic-entry-worker"
        alive = True
        joins = 0
        def is_alive(self):
            return self.alive
        def join(self, timeout):
            self.joins += 1

    worker = Worker()
    stream = SimpleNamespace(stop=noop, status=lambda: {"started": False})
    with runtime(ENTRY_REEVALUATION_THREAD=worker, SCAN_THREAD=None, ACTIVE_TRADE_MONITOR_THREAD=None,
                 MARKET_STREAM=stream, USER_DATA_STREAM=stream, SHUTDOWN_COMPLETED=False,
                 SHUTDOWN_IN_PROGRESS=False, persist_runtime_state=lambda *_: True,
                 stop_log_queue_listener_once=noop):
        app.coordinated_shutdown("synthetic_test")
        assert worker.joins == 1 and app.SHUTDOWN_COMPLETED is False
        worker.alive = False
        app.coordinated_shutdown("synthetic_retry")
        assert app.SHUTDOWN_COMPLETED is True

