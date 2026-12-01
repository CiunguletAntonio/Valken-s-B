"""V43.1 integration regressions; no network or exchange mutations."""
from __future__ import annotations

from dataclasses import asdict
from decimal import Decimal as D
import json
import re
import time

from tekel_adaptive_hold_engine import evaluate_adaptive_hold
from tekel_ui_fixture import capture
from tekel_v8232_execution_reliability_tests import app, patched, noop, reset


def _rendered_contract(html):
    match=re.search(r"const EXPECTED_UI_CONTRACT = (.*);",html)
    assert match, "server-rendered release policy missing"
    return json.loads(match[1])


def test_rendered_policy_matches_actual_overview():
    fixture=capture(app.app)
    expected=_rendered_contract(fixture["html"])
    assert expected == fixture["overview"]["ui_contract"] == app._ui_contract_snapshot()
    assert expected["decision_trigger_pct"]==.012
    assert expected["fallback_target_min_pct"]==.012 and expected["fallback_target_max_pct"]==.015
    assert expected["app_version"]==fixture["health"]["version"]


def test_policy_change_does_not_leave_stale_numeric_frontend_contract():
    # UI-only synthetic regression for the V49+ geometry seen in the screenshot.
    with patched(OCO_DECISION_TRIGGER_PCT=D(".015"),FALLBACK_TARGET_MIN_PCT=D(".015"),FALLBACK_TARGET_MAX_PCT=D(".018")):
        fixture=capture(app.app)
    expected=_rendered_contract(fixture["html"])
    assert expected == fixture["overview"]["ui_contract"]
    assert expected["decision_trigger_pct"]==.015 and expected["fallback_target_max_pct"]==.018


def test_dashboard_remains_read_only_and_uncached():
    client=app.app.test_client()
    for endpoint in ("/","/api/ui/overview","/api/health"):
        response=client.get(endpoint)
        assert response.status_code==200 and "no-store" in response.headers["Cache-Control"]
    assert app._ui_contract_snapshot()["read_only"] is True


def test_current_exit_geometry_keeps_original_entry_authority_and_cash_ceiling():
    assert app.TRADE_BALANCE_PCT == D(".98") and app.TAKE_PROFIT_PCT == D(".015")
    assert app.OCO_DECISION_TRIGGER_PCT == D(".012")
    assert app.EMERGENCY_POSITION_STOP_PCT == D("-.02")
    assert not hasattr(app,"REALISTIC_EXPECTANCY_AUTHORITY_ENABLED")
    assert app._ui_contract_snapshot()["single_active_trade"] is True


def _hold(age,current,mfe):
    return evaluate_adaptive_hold({"age_sec":age,"unrealized_pct":current,
        "max_unrealized_pct":mfe,"min_unrealized_pct":-.02}, {}, {}, {}, app._adaptive_hold_config())


def test_absolute_cap_cannot_be_hidden_by_prior_target_touch():
    for current,mfe in ((.02,.03),(-.01,.03),(0,.03)):
        row=_hold(43200,current,mfe)
        assert row["action"]=="exit"
        assert "absolute_adaptive_hold_horizon_expired" in row["exit_reason_codes"]


def test_prior_target_touch_cannot_hide_current_emergency():
    row=_hold(7200,-.041,.03)
    assert row["action"]=="exit" and "emergency_stop_threshold_reached" in row["exit_reason_codes"]


def test_profit_management_remains_active_before_cap():
    row=_hold(43199,.02,.03)
    assert row["action"]=="hold" and row["state"]=="TARGET_MANAGED"


def test_restart_cannot_reset_cap_or_require_stale_strategy_permission():
    reset()
    trade=app.ActiveTrade(status="SELLING",symbol="AAAUSDC",base_asset="AAA",sell_order_id=303,
        buy_ts=time.time()-43201,adaptive_hold_profile_json='{"action":"hold"}')
    app.ACTIVE_TRADE=app.ActiveTrade(**json.loads(json.dumps(asdict(trade))))
    calls=[]
    with patched(exit_active_trade_with_market_sell=lambda *a:calls.append(a) or True,log_event=noop):
        assert app.force_market_sell_after_timeout("AAAUSDC",303) is True
    assert len(calls)==1 and calls[0][3]["effective_max_hold_sec"]==43200


def test_no_new_timeout_owner_before_twelve_hours_with_recovery_recommendation():
    reset()
    app.ACTIVE_TRADE=app.ActiveTrade(status="SELLING",symbol="AAAUSDC",buy_ts=time.time()-43100,
        adaptive_hold_recommended_horizon_sec=43200)
    with patched(exit_active_trade_with_market_sell=lambda *a:(_ for _ in ()).throw(AssertionError("early timeout"))):
        assert app.force_market_sell_after_timeout("AAAUSDC",303) is False


def test_missing_entry_time_does_not_manufacture_an_expired_position():
    reset()
    app.ACTIVE_TRADE=app.ActiveTrade(status="SELLING",symbol="AAAUSDC",sell_order_id=303)
    events=[]
    with patched(log_event_delta=lambda level,event,**k:events.append(event),
        exit_active_trade_with_market_sell=lambda *a:(_ for _ in ()).throw(AssertionError("unknown age sale"))):
        assert app.force_market_sell_after_timeout("AAAUSDC",303) is False
    assert events==["hold_horizon_entry_time_unknown"]
