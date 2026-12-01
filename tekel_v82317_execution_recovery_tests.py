#!/usr/bin/env python3
from __future__ import annotations

import json
from decimal import Decimal
from typing import Any

import tekel_v8232_execution_reliability_tests as legacy
from tekel_binance_order_safety import (
    CLIENT_ORDER_ID_MAX_LEN,
    CLIENT_ORDER_ID_RE,
    DETERMINISTIC_REJECT,
    EXECUTION_UNCERTAIN,
    LOCAL_FAILURE,
    build_client_order_id,
    classify_mutation_exception,
)
from tekel_expectancy_calibration import build_calibration_artifact
from tekel_state_schema import CURRENT_SCHEMA_VERSION, migrate_state_payload

app = legacy.app
patched = legacy.patched
reset = legacy.reset
noop = legacy.noop


def _active_trade() -> Any:
    trade = legacy._active_sell_trade()
    trade.status = "SELLING"
    trade.sell_order_id = 303
    trade.sell_client_order_id = "revsell_AAA_303"
    trade.target_sell_price = 11.0
    trade.buy_qty = 10.0
    trade.net_buy_qty = 10.0
    trade.available_base_qty = 10.0
    trade.protected_qty = 10.0
    return trade


def _exchange_info() -> dict[str, Any]:
    return {
        "symbol": "AAAUSDC", "status": "TRADING", "baseAsset": "AAA", "quoteAsset": "USDC",
        "isSpotTradingAllowed": True,
        "filters": [
            {"filterType": "PRICE_FILTER", "minPrice": "0.001", "maxPrice": "1000", "tickSize": "0.001"},
            {"filterType": "LOT_SIZE", "minQty": "0.001", "maxQty": "100000", "stepSize": "0.001"},
            {"filterType": "MARKET_LOT_SIZE", "minQty": "0", "maxQty": "0", "stepSize": "0"},
            {"filterType": "NOTIONAL", "minNotional": "0", "maxNotional": "0", "applyMinToMarket": False, "applyMaxToMarket": False},
        ],
    }


def test_client_order_ids_are_legal_for_penguusdc_and_all_runtime_prefixes() -> None:
    for prefix in ("adaptive_sell", "timeout_sell", "floor", "revsell", "revbuy", "runner", "ocotarget", "ocofloor", "rescue"):
        cid = build_client_order_id(prefix, "PENGUUSDC", "1786459485106")
        assert len(cid) <= CLIENT_ORDER_ID_MAX_LEN, (prefix, cid, len(cid))
        assert CLIENT_ORDER_ID_RE.fullmatch(cid), (prefix, cid)
    runtime_cid = app.build_runtime_client_order_id("adaptive_sell", "PENGUUSDC")
    assert len(runtime_cid) <= 36
    assert runtime_cid.startswith("adaptive_sell_"), runtime_cid
    assert app._is_bot_sell_client_order_id(runtime_cid)


def test_adaptive_exit_id_preserves_buy_link_for_restart_recovery() -> None:
    buy_id = "revbuy_PENGU_1786459485106"
    sell_id = app.build_linked_client_order_id("adaptive_sell", "PENGU", buy_id)
    assert len(sell_id) <= 36, sell_id
    assert sell_id.startswith("adaptive_sell_"), sell_id
    assert app.infer_buy_client_id_from_sell_client_id(sell_id) == buy_id, (sell_id, app.infer_buy_client_id_from_sell_client_id(sell_id))


def test_mutation_error_classifier_distinguishes_reject_from_uncertainty() -> None:
    reject = classify_mutation_exception(app.BinanceAPIError(400, {"code": -1100, "msg": "illegal clientOrderId"}))
    assert reject.classification == DETERMINISTIC_REJECT, reject
    timeout = classify_mutation_exception(app.BinanceAPIError(504, {"code": -1007, "msg": "timeout"}))
    assert timeout.classification == EXECUTION_UNCERTAIN, timeout
    server = classify_mutation_exception(app.BinanceAPIError(500, {"code": -1000, "msg": "internal"}))
    assert server.classification == EXECUTION_UNCERTAIN, server
    local = classify_mutation_exception(ValueError("local validation"))
    assert local.classification == LOCAL_FAILURE, local


def test_market_exit_prevalidation_blocks_legacy_37_char_id_before_cancel() -> None:
    reset(); app.ACTIVE_TRADE = _active_trade()
    legacy_id = "adaptive_sell_PENGUUSDC_1786459485106"
    assert len(legacy_id) == 37
    app.ACTIVE_TRADE.exit_client_order_id = legacy_id
    q = {"symbol":"AAAUSDC","orderId":303,"clientOrderId":"revsell_AAA_303","side":"SELL","status":"NEW","origQty":"10","executedQty":"0","cummulativeQuoteQty":"0"}
    canceled = {"called": 0}
    def cancel(*_a:Any, **_k:Any)->None: canceled["called"] += 1
    with patched(
        _user_data_order_snapshot=lambda *a, **k: q,
        query_order=lambda *a, **k: q,
        cancel_order=cancel,
        _get_symbol_info=lambda _s: _exchange_info(),
        save_runtime_state_locked=lambda *a, **k: True,
        log_event=noop,
    ):
        ok = app.exit_active_trade_with_market_sell("AAAUSDC", 303, "adaptive_hold_recovery_exit")
    assert ok is False
    assert canceled["called"] == 0
    assert app.ACTIVE_TRADE.status == "SELLING"
    assert app.ACTIVE_TRADE.sell_order_id == 303


def test_deterministic_market_reject_restores_protection_not_unknown() -> None:
    reset(); app.ACTIVE_TRADE = _active_trade()
    q_new = {"symbol":"AAAUSDC","orderId":303,"clientOrderId":"revsell_AAA_303","side":"SELL","status":"NEW","origQty":"10","executedQty":"0","cummulativeQuoteQty":"0"}
    q_cancel = dict(q_new); q_cancel["status"] = "CANCELED"
    queries = {"n": 0}; cancel_count = {"n": 0}; restore_count = {"n": 0}
    def query(*_a:Any, **_k:Any)->dict[str,Any]:
        queries["n"] += 1
        return q_new if queries["n"] == 1 else q_cancel
    def cancel(*_a:Any, **_k:Any)->None: cancel_count["n"] += 1
    def restore()->None:
        restore_count["n"] += 1
        app.ACTIVE_TRADE.status = "SELLING"
        app.ACTIVE_TRADE.sell_order_id = 404
        app.ACTIVE_TRADE.sell_client_order_id = "revsell_AAA_404"
        app.ACTIVE_TRADE.protection_state = "PROTECTION_ACTIVE"
    with patched(
        _user_data_order_snapshot=lambda *a, **k: None,
        query_order=query,
        cancel_order=cancel,
        _get_symbol_info=lambda _s: _exchange_info(),
        get_asset_balance_detail=lambda _a: (Decimal("10"), Decimal("0")),
        get_market_snapshot=lambda _s: {"bid": Decimal("10"), "price": Decimal("10"), "source": "test"},
        place_spot_order=lambda **_k: (_ for _ in ()).throw(app.BinanceAPIError(400, {"code":-1100,"msg":"bad id"})),
        retry_protect_unprotected_position_once=restore,
        save_runtime_state_locked=lambda *a, **k: True,
        log_event=noop,
        record_perf_metric=noop,
    ):
        ok = app.exit_active_trade_with_market_sell("AAAUSDC", 303, "adaptive_hold_recovery_exit")
    assert ok is False
    assert cancel_count["n"] == 1
    assert restore_count["n"] == 1
    assert app.ACTIVE_TRADE.status == "SELLING"
    assert app.ACTIVE_TRADE.status != "SELL_STATUS_UNKNOWN"



def test_post_cancel_local_revalidation_failure_restores_protection() -> None:
    reset(); app.ACTIVE_TRADE = _active_trade()
    q_new = {"symbol":"AAAUSDC","orderId":303,"clientOrderId":"revsell_AAA_303","side":"SELL","status":"NEW","origQty":"10","executedQty":"0","cummulativeQuoteQty":"0"}
    q_cancel = dict(q_new); q_cancel["status"] = "CANCELED"
    queries={"n":0}; validations={"n":0}; restores={"n":0}
    def query(*_a:Any, **_k:Any)->dict[str,Any]:
        queries["n"] += 1
        return q_new if queries["n"] == 1 else q_cancel
    def validate(*_a:Any, **_k:Any)->dict[str,Any]:
        validations["n"] += 1
        if validations["n"] == 1:
            return {"quantity":"10","capped_by_max_qty":False}
        raise ValueError("balance/filter changed after cancel")
    def reprotect()->None:
        restores["n"] += 1
        app.ACTIVE_TRADE.status="SELLING"
        app.ACTIVE_TRADE.sell_order_id=909
        app.ACTIVE_TRADE.sell_client_order_id="revsell_AAA_909"
        app.ACTIVE_TRADE.protected_qty=10.0
        app.ACTIVE_TRADE.protection_state="PROTECTION_ACTIVE"
    with patched(
        _user_data_order_snapshot=lambda *a, **k: None,
        query_order=query,
        cancel_order=lambda *a, **k: None,
        validate_market_sell_order=validate,
        get_asset_balance_detail=lambda _a:(Decimal("10"), Decimal("0")),
        retry_protect_unprotected_position_once=reprotect,
        save_runtime_state_locked=lambda *a, **k: True,
        require_runtime_state_persisted_locked=lambda *a, **k: None,
        log_event=noop,
    ):
        ok=app.exit_active_trade_with_market_sell("AAAUSDC",303,"adaptive_hold_recovery_exit")
    assert ok is False
    assert validations["n"] == 2
    assert restores["n"] == 1
    assert app.ACTIVE_TRADE.status == "SELLING"
    assert app.ACTIVE_TRADE.sell_order_id == 909
    assert app.ACTIVE_TRADE.status != "SELL_STATUS_UNKNOWN"

def test_transport_timeout_can_enter_bounded_uncertain_state() -> None:
    reset(); app.ACTIVE_TRADE = _active_trade()
    q = {"symbol":"AAAUSDC","orderId":303,"clientOrderId":"revsell_AAA_303","side":"SELL","status":"CANCELED","origQty":"10","executedQty":"0","cummulativeQuoteQty":"0"}
    with patched(
        _user_data_order_snapshot=lambda *a, **k: None,
        query_order=lambda *a, **k: q,
        _get_symbol_info=lambda _s: _exchange_info(),
        get_asset_balance_detail=lambda _a: (Decimal("10"), Decimal("0")),
        get_market_snapshot=lambda _s: {"bid": Decimal("10"), "price": Decimal("10"), "source": "test"},
        place_spot_order=lambda **_k: (_ for _ in ()).throw(app.BinanceAPIError(504, {"code":-1007,"msg":"timeout"})),
        recover_submitted_sell_by_client_id=lambda *a, **k: None,
        save_runtime_state_locked=lambda *a, **k: True,
        log_event=noop,
        record_perf_metric=noop,
    ):
        ok = app.exit_active_trade_with_market_sell("AAAUSDC", 303, "adaptive_hold_recovery_exit")
    assert ok is True
    assert app.ACTIVE_TRADE.status == "SELL_STATUS_UNKNOWN"
    assert app.ACTIVE_TRADE.uncertain_exit_attempt_count >= 1
    assert app.ACTIVE_TRADE.uncertain_exit_next_retry_ts > 0


def test_invalid_legacy_exit_id_skips_direct_lookup_and_reprotects_full_inventory() -> None:
    reset(); app.ACTIVE_TRADE = _active_trade()
    app.ACTIVE_TRADE.status = "SELL_STATUS_UNKNOWN"
    app.ACTIVE_TRADE.exit_client_order_id = "adaptive_sell_PENGUUSDC_1786459485106"
    direct = {"n": 0}; reprotect = {"n": 0}
    def direct_lookup(*_a:Any, **_k:Any)->None:
        direct["n"] += 1
        raise AssertionError("invalid clientOrderId must never be queried")
    def reprotect_fn()->None:
        reprotect["n"] += 1
        app.ACTIVE_TRADE.status = "SELLING"
        app.ACTIVE_TRADE.sell_order_id = 505
        app.ACTIVE_TRADE.sell_client_order_id = "revsell_AAA_505"
    with patched(
        recover_submitted_sell_by_client_id=direct_lookup,
        get_asset_balance_detail=lambda _a:(Decimal("10"), Decimal("0")),
        get_open_orders=lambda *_a, **_k: [],
        get_my_trades=lambda *_a, **_k: [],
        retry_protect_unprotected_position_once=reprotect_fn,
        save_runtime_state_locked=lambda *a, **k: True,
        log_event=noop,
    ):
        resolved = app.resolve_uncertain_exit_sell_once(force=True)
    assert resolved is True
    assert direct["n"] == 0
    assert reprotect["n"] == 1
    assert app.ACTIVE_TRADE.status == "SELLING"
    assert app.ACTIVE_TRADE.exit_client_order_id == ""



def test_full_inventory_with_post_exit_trade_activity_requires_reconciliation() -> None:
    reset(); app.ACTIVE_TRADE = _active_trade()
    app.ACTIVE_TRADE.status = "SELL_STATUS_UNKNOWN"
    app.ACTIVE_TRADE.exit_client_order_id = "adaptive_sell_AAA_1786459485106"
    app.ACTIVE_TRADE.uncertain_exit_first_ts = 1786459485.106
    reprotect={"n":0}
    with patched(
        recover_submitted_sell_by_client_id=lambda *a, **k: None,
        get_asset_balance_detail=lambda _a:(Decimal("10"), Decimal("0")),
        get_open_orders=lambda *_a, **_k: [],
        get_my_trades=lambda *_a, **_k: [{
            "symbol":"AAAUSDC","id":1,"orderId":808,"price":"10","qty":"10",
            "quoteQty":"100","commission":"0","commissionAsset":"USDC",
            "time":1786459490000,"isBuyer":False,
        }],
        retry_protect_unprotected_position_once=lambda: reprotect.__setitem__("n", reprotect["n"]+1),
        save_runtime_state_locked=lambda *a, **k: True,
        log_event=noop,
    ):
        resolved=app.resolve_uncertain_exit_sell_once(force=True)
    assert resolved is False
    assert reprotect["n"] == 0
    assert app.ACTIVE_TRADE.status == "STATE_RECOVERY_REQUIRED"
    assert "post-exit activity" in app.ACTIVE_TRADE.error

def test_external_open_sell_is_detected_instead_of_duplicate_exit() -> None:
    reset(); app.ACTIVE_TRADE = _active_trade()
    app.ACTIVE_TRADE.status = "SELL_STATUS_UNKNOWN"
    app.ACTIVE_TRADE.exit_client_order_id = "adaptive_sell_PENGUUSDC_1786459485106"
    external = {"symbol":"AAAUSDC","orderId":777,"clientOrderId":"ios_d4342c662abe41d59d86a11f5f2b75f1","side":"SELL","status":"NEW","origQty":"10","executedQty":"0"}
    with patched(
        get_asset_balance_detail=lambda _a:(Decimal("0"), Decimal("10")),
        get_open_orders=lambda *_a, **_k:[external],
        save_runtime_state_locked=lambda *a, **k: True,
        log_event=noop,
    ):
        resolved = app.resolve_uncertain_exit_sell_once(force=True)
    assert resolved is True
    assert app.ACTIVE_TRADE.status == "AWAITING_MANUAL_RECONCILE"


def test_startup_impl_refuses_to_confirm_unresolved_unknown_exit() -> None:
    reset(); trade = _active_trade(); trade.status = "SELL_STATUS_UNKNOWN"; trade.exit_client_order_id = "timeout_sell_AAA_123"
    app.ACTIVE_TRADE = trade
    snap = app.asdict(app.ACTIVE_TRADE)
    with patched(resolve_uncertain_exit_sell_once=lambda **_k: False):
        try:
            app._reconcile_active_trade_on_startup_impl(snap)
        except RuntimeError as exc:
            assert "startup_uncertain_exit_not_reconciled" in str(exc) or "startup_open_orders_lookup_failed" in str(exc)
        else:
            raise AssertionError("startup must not confirm unresolved SELL_STATUS_UNKNOWN")


def test_estimated_bnb_fee_rows_contribute_with_reduced_weight() -> None:
    rows=[]
    for i in range(20):
        rows.append({
            "ts": 1000+i, "decision_trace_id": f"d{i}", "path_classification":"DIRECT_CONTINUATION",
            "pnl_data_quality":"EXACT_FILLS_ESTIMATED_THIRD_ASSET_FEE",
            "realized_net_pnl_pct":0.01 if i%2==0 else -0.003,
            "predicted_probability_tp_before_invalidation":0.55,
            "net_expectancy_pct":0.001,
            "expected_mfe_p50_pct":0.009,"expected_mae_p50_pct":0.004,"expected_time_to_mfe_sec":1200,
            "max_unrealized_pct":0.013 if i%2==0 else 0.003,"min_unrealized_pct":-0.003,"hold_sec":1800,"target_pct":0.012,
        })
    artifact=build_calibration_artifact(rows,min_total_samples=20,min_group_samples=5,max_holdout_brier=1.0,max_probability_bias=1.0)
    assert artifact["sample_count"]==20, artifact
    assert abs(float(artifact["effective_sample_count"])-17.0)<1e-9, artifact
    assert artifact["status"]!="INSUFFICIENT_DATA", artifact


def test_authoritative_exit_reason_outranks_thesis_reason() -> None:
    row={"exit_reason_code":"adaptive_hold_recovery_exit","post_buy_thesis_reason":"entry_profile_still_structurally_valid","gross_pnl_pct":-0.001,"realized_net_pnl_pct":-0.002}
    app._normalize_closed_trade_outcome(row)
    assert row["exit_reason"]=="adaptive_hold_recovery_exit", row


def test_post_loss_tracker_uses_net_fee_aware_loss() -> None:
    reset(); app.POST_LOSS_RECOVERY.clear()
    row={
        "symbol":"AAA","trade_symbol":"AAAUSDC","buy_price":10.0,"sell_price":9.995,"buy_ts":1.0,"sell_ts":2.0,
        "gross_pnl_pct":-0.0005,"pnl_pct_vs_buy":-0.0005,"realized_net_pnl_pct":-0.0022,"net_pnl_pct":-0.0022,
        "max_unrealized_pct":0.001,"min_unrealized_pct":-0.003,"hold_sec":1000,
    }
    with patched(POST_LOSS_RECOVERY_TRACKER_ENABLED=True, POST_LOSS_RECOVERY_MIN_LOSS_PCT=Decimal("-0.001"), append_research_journal=lambda *a,**k:True, log_event=noop):
        app._start_post_loss_recovery_tracker_locked(row)
    assert app.POST_LOSS_RECOVERY, "net loss should start tracker even when gross price loss is smaller"
    tracker=next(iter(app.POST_LOSS_RECOVERY.values()))
    assert abs(float(tracker["realized_net_pct"])+0.0022)<1e-12
    assert float(tracker["roundtrip_fee_drag_pct"])>0


def test_blocked_counterfactual_profile_is_compact_and_hashed() -> None:
    huge={"action":"watch","reason":"x","net_expectancy_pct":-0.004,"nested":{"blob":"y"*50000},"other":"z"*50000}
    compact=app._compact_counterfactual_profile(huge)
    encoded=json.dumps(compact)
    assert "profile_sha256" in compact
    assert len(encoded)<5000, len(encoded)
    assert "y"*100 not in encoded


def test_broad_stream_no_longer_subscribes_removed_all_market_bookticker() -> None:
    import market_stream
    manager=market_stream.MarketStreamCache(
        enabled=False, base_url="wss://stream.binance.com:9443", stale_sec=5, reconnect_sec=5
    )
    url=manager._stream_url()
    assert "!miniTicker@arr" in url
    assert "!bookTicker" not in url


def test_state_schema_v7_migrates_exit_recovery_fields() -> None:
    payload={"schema_version":6,"active_trade":{"status":"SELL_STATUS_UNKNOWN","symbol":"PENGUUSDC"},"close_effects_outbox":{}}
    migrated, report=migrate_state_payload(payload)
    assert CURRENT_SCHEMA_VERSION==12
    assert migrated["schema_version"]==12
    trade=migrated["active_trade"]
    assert trade["exit_reason_code"]==""
    assert trade["uncertain_exit_attempt_count"]==0
    assert "v6_to_v7_authoritative_exit_and_bounded_uncertain_recovery" in report["migrations_applied"]


def test_timeout_exit_delegates_to_hardened_market_exit_owner() -> None:
    reset(); app.ACTIVE_TRADE=_active_trade(); app.ACTIVE_TRADE.buy_ts=1.0
    app.ACTIVE_TRADE.adaptive_hold_updated_ts=app.time.time()
    app.ACTIVE_TRADE.adaptive_hold_recommended_horizon_sec=1.0
    app.ACTIVE_TRADE.adaptive_hold_profile_json=json.dumps({
        "action":"exit","state":"EXIT","recommended_horizon_sec":1.0,
        "exit_reason_codes":["absolute_adaptive_hold_horizon_expired"],
    })
    captured={}
    def owner(symbol:str, oid:int, reason:str, detail:dict[str,Any])->bool:
        captured.update({"symbol":symbol,"oid":oid,"reason":reason,"detail":detail}); return True
    with patched(exit_active_trade_with_market_sell=owner, log_event=noop):
        app.force_market_sell_after_timeout("AAAUSDC",303)
    assert captured["reason"]=="adaptive_hold_timeout_market_exit"
    assert captured["oid"]==303


def main() -> None:
    tests=[name for name,obj in sorted(globals().items()) if name.startswith("test_") and callable(obj)]
    for name in tests:
        globals()[name]()
    print({"tekel_v82317_execution_recovery_tests":"ok","tests":len(tests)})

if __name__=="__main__":
    main()
