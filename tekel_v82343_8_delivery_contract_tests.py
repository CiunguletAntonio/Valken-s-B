"""Independent invariants with isolated lazy app imports and fake exchange I/O."""
from __future__ import annotations

import ast
from decimal import Decimal
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parent


def assignment(path: Path, name: str):
    tree = ast.parse(path.read_text(encoding="utf-8"))
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(isinstance(target, ast.Name) and target.id == name for target in node.targets):
            if isinstance(node.value, ast.Constant):
                return node.value.value
            if (isinstance(node.value, ast.Call) and isinstance(node.value.func, ast.Name)
                    and node.value.func.id == "Decimal" and len(node.value.args) == 1):
                return Decimal(ast.literal_eval(node.value.args[0]))
    raise AssertionError(f"Literal release assignment missing: {path.name}:{name}")


def env_defaults() -> dict[str, str]:
    values = {}
    for raw in (ROOT / ".env.example").read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        assert key not in values, f"Duplicate default setting: {key}"
        values[key] = value.split("#", 1)[0].strip().strip('"').strip("'")
    return values


def test_backend_ui_and_dependency_tool_identify_same_438_release() -> None:
    version = assignment(ROOT / "app.py", "APP_VERSION")
    assert isinstance(version, str) and re.fullmatch(r"TEKEL_V8_23_43_8_[A-Z0-9_]+", version), version
    assert assignment(ROOT / "tekel_dependency_check.py", "APP_VERSION") == version
    html = (ROOT / "templates/index.html").read_text(encoding="utf-8")
    match = re.search(r'const EXPECTED_APP_VERSION = "([^"]+)"', html)
    assert match and match.group(1) == version


def test_installer_selects_438_manifest_not_the_historical_manifest() -> None:
    name = assignment(ROOT / "tekel_update_installer.py", "MANIFEST_NAME")
    assert isinstance(name, str)
    assert name == "TEKEL_V8_23_43_8_MANIFEST.json", name
    document = json.loads((ROOT / name).read_text(encoding="utf-8"))
    assert document["release_version"] == assignment(ROOT / "app.py", "APP_VERSION")
    assert document["state_schema_version"] == assignment(ROOT / "tekel_state_schema.py", "CURRENT_SCHEMA_VERSION")
    assert document["payload_files"], "Update manifest must cover actual payload files"
    protected = {".env", "logs", ".venv", "venv", "env", ".vscode", ".git", ".tekel_update_backups"}
    names = [row["path"] for row in document["payload_files"]]
    assert len(names) == len({name.casefold() for name in names})
    assert not any(set(Path(name).parts) & protected for name in names)


def test_update_wrapper_defaults_to_existing_437_directory_without_invoking_installer() -> None:
    # A fake python3 reports arguments; the actual installer and target never run.
    with tempfile.TemporaryDirectory(prefix="tekel438_wrapper_review_") as temporary:
        root = Path(temporary).resolve()
        release, fakebin = root / "tekel43_8_work", root / "fakebin"
        release.mkdir()
        fakebin.mkdir()
        script = release / "install_update_mac.sh"
        shutil.copy2(ROOT / script.name, script)
        fakepython = fakebin / "python3"
        fakepython.write_text('#!/bin/sh\nprintf "%s\\n" "$@"\n', encoding="utf-8")
        fakepython.chmod(0o755)
        env = dict(os.environ, PATH=str(fakebin) + os.pathsep + os.environ.get("PATH", ""))
        result = subprocess.run(["bash", str(script)], cwd=release, env=env, text=True, capture_output=True, check=False, timeout=10)
        assert result.returncode == 0, result.stderr
        arguments = result.stdout.splitlines()
        assert arguments[:2] == [str(release / "tekel_update_installer.py"), "--target"]
        assert Path(arguments[2]).resolve() == root / "tekel43_7_work", arguments
        assert not (root / "tekel43_7_work").exists(), "Wrapper review must not mutate a target"


def test_release_keeps_fixed_limit_target_and_cash_allocation_cap() -> None:
    assert assignment(ROOT / "app.py", "TAKE_PROFIT_PCT") == Decimal("0.015")
    assert assignment(ROOT / "app.py", "TRADE_BALANCE_PCT") == Decimal("0.98")
    assert assignment(ROOT / "app.py", "FIXED_LIMIT_EXIT_POLICY") is True


def test_distribution_default_risk_limits_are_preserved() -> None:
    values = env_defaults()
    expected = {
        "BOTAFIN_POSITION_SIZE_MAX_RISK_PCT_OF_FREE_USDC": Decimal("0.0125"),
        "BOTAFIN_DAILY_RISK_MAX_REALIZED_LOSS_PCT": Decimal("-0.0250"),
        "BOTAFIN_EQUITY_MAX_DRAWDOWN_PCT": Decimal("-0.08"),
        "BOTAFIN_EMERGENCY_POSITION_STOP_PCT": Decimal("-0.0200"),
        "BOTAFIN_EMERGENCY_POSITION_STOP_MIN_AGE_SEC": Decimal("30"),
        "BOTAFIN_MAX_HOLD_SEC": Decimal("36000"),
        "BOTAFIN_ABSOLUTE_POSITION_HOLD_SEC": Decimal("43200"),
    }
    for key, expected_value in expected.items():
        assert Decimal(values[key]) == expected_value, key


def test_state_schema_is_unchanged_and_distributed_credentials_are_empty() -> None:
    assert assignment(ROOT / "tekel_state_schema.py", "CURRENT_SCHEMA_VERSION") == 12
    values = env_defaults()
    for key in ("BINANCE_API_KEY", "BINANCE_API_SECRET", "API_KEY", "API_SECRET", "SECRET_KEY"):
        assert not values.get(key, ""), f"Nonempty credential default: {key}"


def _real_price_history_profile(span_sec: float, points: int) -> dict:
    """Feed the real receiver-store API without starting a socket or worker."""
    from unittest.mock import patch
    from market_stream import MarketStreamCache

    now = 100_000.0
    stream = MarketStreamCache(enabled=True, base_url="wss://unused.example.invalid",
                               stale_sec=5, reconnect_sec=1, history_sec=180,
                               max_history_points_per_symbol=720)
    stream._market_connected = True
    stream._market_connection_open_ts = now - span_sec
    stream._connect_count = 1
    clock = [now - span_sec]
    with patch("market_stream.time.time", side_effect=lambda: clock[0]):
        for index in range(points):
            clock[0] = now - span_sec + span_sec * index / (points - 1)
            price = Decimal("100") + Decimal("2") * Decimal(index) / Decimal(points - 1)
            stream._upsert("BTCUSDC", last_price=price, bid=price - Decimal("0.01"),
                           ask=price + Decimal("0.01"), source="synthetic_receiver_fixture")
        return stream.momentum_profile("BTCUSDC", windows_sec=(3, 10, 30, 60))


def test_actual_36s_producer_cannot_become_neutral_60s_allow_in_classifier() -> None:
    # Lazy import is safe only under the project's isolated test runner/conftest.
    import app
    from unittest.mock import patch

    profile = _real_price_history_profile(36.0, 720)
    assert profile["available"] is True
    assert profile["ret_60s"] is None
    assert profile["window_coverage"]["60"]["complete"] is False
    assert all(profile["window_coverage"][str(w)]["complete"] for w in (3, 10, 30))
    candidate = {"symbol": "BTC", "trade_symbol": "BTCUSDC", "scan_symbol": "BTCUSDT",
                 "movement_type": "reclaim_continuation", "volume_state": "quiet_absorption_valid",
                 "first_seen_ts": 99_970.0, "first_buy_ready_ts": 99_999.0}
    with patch.object(app, "INSTANT_ENGINE_ENABLED", True), patch("app.time.time", return_value=100_000.0):
        verdict = app._classify_instant_execution_trigger(candidate, micro_profile=profile)
    assert verdict["action"] == "watch"
    assert verdict["state"] == "MOMENTUM_WINDOW_WARMUP"
    assert verdict["entry_verdict"] == "WAIT_WINDOW_COVERAGE"
    assert verdict["incomplete_momentum_windows_sec"] == [60]
    assert "required_momentum_window_incomplete" in verdict["reasons"]
    assert verdict["micro_profile"]["ret_60s"] is None


def test_complete_long_history_passes_coverage_guard_despite_raw_720_point_cap() -> None:
    import app
    from unittest.mock import patch

    profile = _real_price_history_profile(90.0, 1801)
    assert profile["raw_history_points"] == 720
    assert profile["history_span_sec"] >= 60
    assert all(profile["window_coverage"][str(w)]["complete"] for w in (3, 10, 30, 60))
    assert profile["ret_60s"] is not None
    candidate = {"symbol": "BTC", "trade_symbol": "BTCUSDC", "scan_symbol": "BTCUSDT",
                 "movement_type": "reclaim_continuation", "volume_state": "quiet_absorption_valid"}
    with patch.object(app, "INSTANT_ENGINE_ENABLED", True), patch("app.time.time", return_value=100_000.0):
        verdict = app._classify_instant_execution_trigger(candidate, micro_profile=profile)
    # Other entry gates may still WATCH; the test does not create BUY authority.
    assert verdict.get("state") != "MOMENTUM_WINDOW_WARMUP"
    assert "required_momentum_window_incomplete" not in verdict.get("reasons", [])


def _confirmed_preselected_wiring_fixture(*, stale: bool = False, expired_trigger: bool = False) -> dict:
    """Exercise real gates/execution with explicit synthetic provider responses.

    This is a preselected-candidate integration test. Market prediction,
    selection/ranking, transport and actual exchange fills are not simulated.
    """
    import app
    from copy import deepcopy
    from contextlib import ExitStack
    import time
    from unittest.mock import patch

    now = time.time()
    health_age = 6.0 if stale else 0.01
    feed_health = {"enabled": True, "started": True, "worker_alive": True,
                   "healthy": not stale, "connected": True, "connect_count": 1,
                   "last_message_age_sec": health_age, "last_error": ""}
    status = {**feed_health, "market_worker_alive": True, "cached_symbols": 246,
              "stream_control_watchdog_alive": True,
              "live_tape": dict(feed_health),
              "live_depth": dict(feed_health, processor_alive=True)}
    coverage = {str(w): {"complete": True, "requested_window_sec": w,
                         "anchor_ts": now - w, "evaluated_ts": now,
                         "actual_duration_sec": w} for w in (3, 10, 30, 60)}
    tape = {"available": True, "age_sec": 0.01, "evaluated_ts": now,
            "tape_trades_3s": 50, "tape_trades_10s": 120, "tape_trades_30s": 300,
            "tape_quote_3s": 2000, "tape_quote_10s": 5000, "tape_quote_30s": 12000,
            "tape_quote_60s": 18000, "taker_buy_ratio_3s": 0.90,
            "taker_buy_ratio_10s": 0.85, "taker_buy_ratio_30s": 0.8,
            "taker_buy_ratio_60s": 0.75, "tape_ret_3s": 0.001,
            "tape_ret_10s": 0.002, "tape_ret_30s": 0.003, "tape_ret_60s": 0.004,
            "quote_acceleration_10v60": 1.66, "window_coverage": deepcopy(coverage)}
    depth = {"available": True, "age_sec": 0.01, "evaluated_ts": now,
             "depth_updates_3s": 30, "depth_updates_10s": 100, "depth_updates_30s": 300,
             "bid_notional": 100000.0, "ask_notional": 10000.0,
             "depth_imbalance": 0.81, "bid_notional_change_3s": 0.1,
             "bid_notional_change_10s": 0.1, "bid_notional_change_30s": 0.1,
             "ask_notional_change_3s": -0.1, "ask_notional_change_10s": -0.1,
             "ask_notional_change_30s": -0.1, "top_ask_ratio": 0.10,
             "best_bid": "10", "best_ask": "10.000001", "window_coverage": deepcopy(coverage)}
    micro = {"available": True, "symbol": "AAAUSDC", "last_price": "10",
             "bid": "10", "ask": "10.000001", "spread_pct": 0.0000001,
             "age_sec": 0.01, "history_points": 1000, "history_span_sec": 120,
             "temporal_contract_version": 2, "window_coverage": coverage,
             "source_generation": 1, "evaluated_ts": now,
             "ret_3s": 0.001, "ret_10s": 0.002, "ret_30s": 0.003,
             "ret_60s": 0.004, "updates_10s": 100, "updates_30s": 300,
             "pullback_from_peak_pct": -0.001, "price_position_0_1": 0.65}

    class MarketProvider:
        def status(self): return deepcopy(status)
        def momentum_profile(self, *args, **kwargs):
            if expired_trigger:
                return {"available": False, "reason": "stream_snapshot_stale", "age_sec": 6.0,
                        "temporal_contract_version": 2, "evaluated_ts": now,
                        "window_coverage": {str(w): {"complete": False} for w in (3, 10, 30, 60)}}
            return deepcopy(micro)
        def tape_profile(self, *args, **kwargs): return deepcopy(tape)
        def depth_profile(self, *args, **kwargs): return deepcopy(depth)

    class UserProvider:
        def status(self): return dict(feed_health, subscribed=True)
        def order_snapshot(self, *args, **kwargs): return None

    candidate = {"symbol": "AAA", "trade_symbol": "AAAUSDC", "scan_symbol": "AAAUSDT",
                 "status": "Reclaim Continuation", "movement_type": "reclaim_continuation",
                 "entry_readiness": "ready", "alert_state": "BUY_READY", "score": 20,
                 "detect_ts": now - 20, "detect_price": 10.0,
                 "first_detection_ts": now - 60, "first_detection_price": 10.0,
                 "first_seen_ts": now - 60, "first_buy_ready_ts": now - 1,
                 "last_buy_ready_transition_ts": now - 1, "last_buy_ready_ts": now - 1,
                 "selection_ts": now - 0.02, "selection_price": 10.0,
                 "decision_trace_id": "independent-wiring-decision", "opportunity_cycle_id": "independent-wiring-cycle",
                 "source_scan_ts": now - 0.5, "source_scan_cycle_id": 123,
                 "origin_funnel_trace_id": "independent-origin", "cycles_seen": 12,
                 "volume_state": "quiet_absorption_valid", "volume_quality": "strong",
                 "volume_direction": "continuation", "drift_from_first": 0.003,
                 "max_drift_from_first": 0.004, "f30m": 0.006, "f1h": 0.009,
                 "volume_vitality_profile": {"state": "quiet_absorption_valid", "live_confirmation_required": True,
                                              "reference_trade_usdc": 50.0, "execution_participation": "healthy"},
                 "upper_wick": 0.00004, "entry_drawdown_profile": {"risk": "low", "points": 0, "reasons": []}}
    market = {"ts": now, "pairs_seen": 246, "positive_30m_ratio": 0.2,
              "positive_1h_ratio": 0.15, "negative_30m_ratio": 0.05,
              "weak_30m_ratio": 0.005, "weak_1h_ratio": 0.01,
              "strong_30m_ratio": 0.02, "dispersion_30m_pct": 0.004,
              "market_heat": "constructive_rotation", "market_stress_state": "CONSTRUCTIVE",
              "rolling_coverage_sufficient": True, "rolling_return_coverage_ratio": 1.0,
              "live_authority_basis": "independent_synthetic_confirmed_provider",
              "top_30m": [{"symbol": "AAA", "trade_symbol": "AAAUSDC"}]}
    info = {"symbol": "AAAUSDC", "status": "TRADING", "baseAsset": "AAA", "quoteAsset": "USDC",
            "baseAssetPrecision": 8, "quoteAssetPrecision": 8, "isSpotTradingAllowed": True,
            "quoteOrderQtyMarketAllowed": True, "orderTypes": ["MARKET", "LIMIT"],
            "filters": [{"filterType": "PRICE_FILTER", "minPrice": "0.00001", "maxPrice": "1000000", "tickSize": "0.00001"},
                        {"filterType": "LOT_SIZE", "minQty": "0.00001", "maxQty": "1000000", "stepSize": "0.00001"},
                        {"filterType": "MARKET_LOT_SIZE", "minQty": "0.00001", "maxQty": "1000000", "stepSize": "0.00001"},
                        {"filterType": "NOTIONAL", "minNotional": "5", "maxNotional": "1000000", "applyMinToMarket": True, "applyMaxToMarket": True}]}
    orders, requests, events = [], [], []
    balances = {"USDC": (Decimal("100"), Decimal("0")), "AAA": (Decimal("0"), Decimal("0"))}

    def fake_signed(method, path, params=None):
        parameters = dict(params or {})
        requests.append((method, path, parameters))
        if method == "GET" and path == "/api/v3/account":
            return {"canTrade": True, "accountType": "SPOT", "permissions": ["SPOT"],
                    "balances": [{"asset": asset, "free": str(pair[0]), "locked": str(pair[1])} for asset, pair in balances.items()]}
        if method == "POST" and path == "/api/v3/order":
            orders.append(parameters)
            identifier = parameters["newClientOrderId"]
            if parameters["side"] == "BUY":
                assert parameters["type"] == "MARKET" and Decimal(parameters["quoteOrderQty"]) == Decimal("50")
                balances.update(USDC=(Decimal("50"), Decimal("0")), AAA=(Decimal("4.995"), Decimal("0")))
                return {"symbol": "AAAUSDC", "orderId": 101, "clientOrderId": identifier, "status": "FILLED",
                        "executedQty": "5", "cummulativeQuoteQty": "50", "transactTime": int(now * 1000),
                        "fills": [{"tradeId": 1, "price": "10", "qty": "5", "quoteQty": "50",
                                   "commission": "0.005", "commissionAsset": "AAA", "time": int(now * 1000)}]}
            assert parameters["side"] == "SELL" and parameters["type"] == "LIMIT"
            return {"symbol": "AAAUSDC", "orderId": 202, "clientOrderId": identifier,
                    "status": "NEW", "origQty": parameters["quantity"], "executedQty": "0", "price": parameters["price"]}
        raise AssertionError(f"Unexpected fake exchange route: {method} {path}")

    original_log = app.log_event
    def capture_log(level, event, **fields):
        events.append((event, fields))
        return original_log(level, event, **fields)

    with tempfile.TemporaryDirectory(prefix="tekel438_submit_wiring_") as temporary, ExitStack() as stack:
        directory = Path(temporary)
        globals_to_patch = {"AUTO_TRADING_ENABLED": True, "CREDENTIALS_READY": True,
                            "ACTIVE_TRADE": app.ActiveTrade(), "META": {"market_context": market},
                            "MARKET_STREAM": MarketProvider(), "USER_DATA_STREAM": UserProvider(),
                            "EXCHANGE_SYMBOLS": {"AAAUSDC": info}, "TRADE_HISTORY": [],
                            "CLOSE_EFFECTS_OUTBOX": {}, "GLOBAL_RISK_RECENT_RESULTS": [],
                            "PLAYBOOK_PERFORMANCE_LEDGER": {}, "POST_SELL_CONTINUATION": {}, "POST_LOSS_RECOVERY": {},
                            "CONSECUTIVE_LOSSES": 0, "DAILY_RISK_DAY_KEY": app._utc_day_key(now),
                            "DAILY_RISK_CLOSED_TRADES": 0, "DAILY_RISK_LOSING_TRADES": 0,
                            "DAILY_RISK_REALIZED_PNL_PCT": 0.0, "DAILY_RISK_REFERENCE_FREE_USDC": Decimal("0"),
                            "DAILY_RISK_STOP_UNTIL_TS": 0.0, "GLOBAL_RISK_STOP_UNTIL_TS": 0.0,
                            "POST_LOSS_COOLDOWN_UNTIL_TS": 0.0, "EQUITY_DRAWDOWN_STOP_UNTIL_TS": 0.0,
                            "LAST_EQUITY_USDC": 100.0, "EQUITY_HIGH_WATERMARK_USDC": 100.0, "EQUITY_DRAWDOWN_PCT": 0.0,
                            "LAST_EQUITY_CHECK_TS": now, "EQUITY_DATA_HEALTHY": True,
                            "STARTUP_RECONCILED": True, "STATE_PERSISTENCE_HEALTHY": True,
                            "STATE_REJECTED_FILE": None, "STATE_RECOVERY_REQUIRED": False, "STATE_RECOVERY_REASON": "",
                            "STATE_FILE": directory / "state.json", "STATE_TMP_FILE": directory / "state.tmp",
                            "LOG_DIR": directory, "signed_request": fake_signed, "log_event": capture_log}
        for name, value in globals_to_patch.items(): stack.enter_context(patch.object(app, name, value))
        app._place_buy_and_sell_for_candidate(candidate)
        persisted = json.loads((directory / "state.json").read_text()) if (directory / "state.json").exists() else None
        return {"orders": deepcopy(orders), "requests": deepcopy(requests), "events": deepcopy(events),
                "candidate": deepcopy(candidate), "state": deepcopy(app.ACTIVE_TRADE.__dict__), "persisted": persisted}


def test_confirmed_preselected_candidate_uses_real_gates_market_buy_and_fixed_limit_sell() -> None:
    result = _confirmed_preselected_wiring_fixture()
    candidate = result["candidate"]
    assert candidate["canonical_admission_profile"]["blocked"] is False
    assert candidate["market_regime_admission_profile"]["blocked"] is False
    assert candidate["net_expectancy_profile"]["action"] == "allow"
    assert candidate["net_expectancy_profile"]["heuristic_not_calibrated_probability"] is True
    assert candidate["net_expectancy_profile"]["probability_tp_before_invalidation"] == 0.615
    assert [(p["side"], p["type"]) for p in result["orders"]] == [("BUY", "MARKET"), ("SELL", "LIMIT")]
    sell = result["orders"][1]
    assert Decimal(sell["price"]) == Decimal("10.15")
    assert Decimal(sell["quantity"]) == Decimal("4.995")
    assert sell["timeInForce"] == "GTC"
    assert result["state"]["status"] == "SELLING" and result["state"]["protection_state"] == "PROTECTION_ACTIVE"
    assert result["persisted"]["active_trade"]["sell_order_id"] == 202
    assert result["persisted"]["active_trade"]["buy_price_estimated"] is False
    assert any(event == "buy_market_submit" for event, _ in result["events"])
    assert any(event == "limit_sell_submitted" for event, _ in result["events"])


def test_stale_authoritative_provider_prevents_any_submit_on_same_candidate() -> None:
    result = _confirmed_preselected_wiring_fixture(stale=True)
    assert result["orders"] == []
    assert result["state"]["status"] == "IDLE"
    assert any(event == "final_buy_data_quality_pre_inference_blocked" for event, _ in result["events"])


def test_expired_symbol_trigger_is_blocked_even_when_global_feed_health_is_fresh() -> None:
    result = _confirmed_preselected_wiring_fixture(expired_trigger=True)
    assert result["orders"] == []
    assert result["state"]["status"] == "IDLE"
    assert result["candidate"]["pre_submit_data_quality_profile"]["action"] == "allow"
    event = next(fields for name, fields in result["events"] if name == "instant_pre_buy_blocked")
    assert "stream_snapshot_stale" in event["instant_pre_buy_profile"]["reasons"]
