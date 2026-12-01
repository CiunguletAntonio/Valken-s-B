#!/usr/bin/env python3
from __future__ import annotations
import time
from decimal import Decimal

import tekel_v8232_execution_reliability_tests as legacy
from tekel_adaptive_hold_engine import evaluate_adaptive_hold, STATE_RECOVERY_CAPTURE
from tekel_state_schema import CURRENT_SCHEMA_VERSION, migrate_state_payload

app=legacy.app
patched=legacy.patched
reset=legacy.reset
noop=legacy.noop


def active_trade(age_sec: float=3600.0):
    t=legacy._active_sell_trade()
    t.status='SELLING'; t.sell_order_id=303; t.sell_client_order_id='revsell_AAA_123'; t.buy_ts=time.time()-age_sec; t.buy_transact_time=t.buy_ts
    t.buy_qty=10.0; t.net_buy_qty=10.0; t.available_base_qty=10.0; t.protected_qty=10.0
    return t


def test_schema_v7_to_v8_capture_fields():
    m,r=migrate_state_payload({'schema_version':7,'active_trade':{'status':'IDLE'}})
    assert CURRENT_SCHEMA_VERSION==12 and m['schema_version']==12
    assert m['active_trade']['adaptive_recovery_capture_active'] is False
    assert 'v7_to_v8_adaptive_recovery_capture_state' in r['migrations_applied']


def test_hard_timeout_does_not_sell_at_11h_when_adaptive_horizon_is_16h():
    reset(); app.ACTIVE_TRADE=active_trade(11*3600); app.ACTIVE_TRADE.adaptive_hold_recommended_horizon_sec=16*3600
    called={'n':0}
    with patched(ADAPTIVE_HOLD_ENABLED=True, exit_active_trade_with_market_sell=lambda *a,**k: called.__setitem__('n',called['n']+1) or True, log_event=noop):
        assert app.force_market_sell_after_timeout('AAAUSDC',303) is False
    assert called['n']==0


def test_hard_timeout_fires_after_adaptive_16h():
    reset(); app.ACTIVE_TRADE=active_trade(16*3600+5); app.ACTIVE_TRADE.adaptive_hold_recommended_horizon_sec=16*3600
    app.ACTIVE_TRADE.adaptive_hold_updated_ts=time.time()
    app.ACTIVE_TRADE.adaptive_hold_profile_json=app.compact_audit_json({
        'action':'exit','state':'EXIT','recommended_horizon_sec':16*3600,
        'exit_reason_codes':['extended_horizon_expired'],
        'loss_exit_confirmation_confirmed':True,
        'loss_exit_confirmation_count':app.ADAPTIVE_HOLD_LOSS_EXIT_CONFIRMATION_CYCLES,
    }, 4000)
    called={'n':0}
    with patched(ADAPTIVE_HOLD_ENABLED=True, exit_active_trade_with_market_sell=lambda *a,**k: called.__setitem__('n',called['n']+1) or True, log_event=noop):
        assert app.force_market_sell_after_timeout('AAAUSDC',303) is True
    assert called['n']==1


def test_legacy_timeout_applies_when_adaptive_disabled():
    reset(); app.ACTIVE_TRADE=active_trade(10*3600+5)
    called={'n':0}
    with patched(ADAPTIVE_HOLD_ENABLED=False, exit_active_trade_with_market_sell=lambda *a,**k: called.__setitem__('n',called['n']+1) or True, log_event=noop):
        assert app.force_market_sell_after_timeout('AAAUSDC',303) is True
    assert called['n']==1


def test_monitor_stops_same_cycle_when_timeout_owner_takes_exit():
    reset(); app.ACTIVE_TRADE=active_trade(20*3600)
    queried={'n':0}
    with patched(force_market_sell_after_timeout=lambda *a,**k: True,
                 maybe_log_active_trade_heartbeat=noop,
                 query_order=lambda *a,**k: queried.__setitem__('n',queried['n']+1), log_event=noop):
        app.monitor_active_trade_once()
    assert queried['n']==0


def _adaptive_trade(**kw):
    d={'age_sec':10.6*3600,'unrealized_pct':-0.0006,'max_unrealized_pct':0.002,'min_unrealized_pct':-0.007,'thesis_health':'watch','thesis_progress_state':'STALLED'}
    d.update(kw); return d


def _capture_cfg():
    c=app._adaptive_hold_config().copy(); c.update({'recovery_exit_min_prior_drawdown_pct':-0.0035,'recovery_exit_max_target_probability':0.60}); return c


def test_avax_accelerating_recovery_arms_capture_instead_of_exit():
    trade=_adaptive_trade(recovery_velocity_1m_pct=0.0012,recovery_velocity_3m_pct=0.0028,recovery_velocity_5m_pct=0.0042,recovery_velocity_sample_count=3)
    r=evaluate_adaptive_hold(trade,{}, {}, {}, _capture_cfg())
    assert r['action']=='hold' and r['state']==STATE_RECOVERY_CAPTURE, r
    assert r['recovery_capture_active'] is True


def test_capture_raises_trailing_floor():
    trade=_adaptive_trade(unrealized_pct=0.0025,recovery_velocity_1m_pct=0.001,recovery_velocity_3m_pct=0.002,recovery_velocity_5m_pct=0.003,recovery_velocity_sample_count=3,adaptive_recovery_capture_active=True,adaptive_recovery_capture_started_ts=7000,adaptive_recovery_capture_peak_pct=0.001,adaptive_recovery_capture_floor_pct=-0.0005)
    r=evaluate_adaptive_hold(trade,{}, {}, {}, _capture_cfg())
    assert r['state']==STATE_RECOVERY_CAPTURE and r['recovery_capture_floor_pct']>0.0005, r


def test_capture_exits_on_trailing_floor_reversal():
    trade=_adaptive_trade(unrealized_pct=-0.0008,recovery_velocity_1m_pct=-0.001,recovery_velocity_3m_pct=0.0,recovery_velocity_5m_pct=0.001,recovery_velocity_sample_count=3,adaptive_recovery_capture_active=True,adaptive_recovery_capture_started_ts=7000,adaptive_recovery_capture_peak_pct=0.0010,adaptive_recovery_capture_floor_pct=-0.0005)
    r=evaluate_adaptive_hold(trade,{}, {}, {}, _capture_cfg())
    assert r['action']=='exit' and 'recovery_capture_trailing_floor_breached' in r['exit_reason_codes'], r


def _strong_instant_peak(at_peak=True):
    return {'action':'allow','price_position_0_1':0.905,'micro_retest_confirmed':False,'bid_refill_now':False,'tape_buy_ratio_10s':0.98,
            'tape_profile':{'taker_buy_ratio_3s':0.98,'taker_buy_ratio_10s':0.98},'depth_profile':{'bid_notional_change_3s':-0.66},
            'lifecycle_gate_profile':{'at_local_peak':at_peak}}


def test_avax_freshness_v2_blocks_peak_severe_bid_depletion_even_strong_tape():
    c={'trade_path_profile':{'action':'allow','classification':app.PATH_DIRECT},'net_expectancy_profile':{'action':'allow'},'instant_execution_profile':_strong_instant_peak(True),'lifecycle_gate_profile':{'at_local_peak':True}}
    r=app._canonical_candidate_admission_block(c)
    assert r['blocked'] and r['blocked_reason']=='direct_continuation_peak_severe_bid_depletion', r


def test_severe_bid_depletion_away_from_peak_is_not_global_hard_block():
    c={'trade_path_profile':{'action':'allow','classification':app.PATH_DIRECT},'net_expectancy_profile':{'action':'allow'},'instant_execution_profile':_strong_instant_peak(False),'lifecycle_gate_profile':{'at_local_peak':False}}
    r=app._canonical_candidate_admission_block(c)
    assert r['blocked'] is False, r


def test_unowned_material_balance_is_not_auto_adopted_by_default():
    reset(); app.ACTIVE_TRADE=app.ActiveTrade()
    info={'balances':[{'asset':'AAA','free':'10','locked':'0'}]}
    with patched(LIVE_POSITION_RECOVERY_ENABLED=True,LIVE_POSITION_RECOVERY_ALLOW_UNOWNED_BALANCE_ADOPTION=False,SYMBOL_PAIRS=[('AAA','AAAUSDT','AAAUSDC')],get_open_orders=lambda:[],get_account_info=lambda:info,get_ticker_price_decimal=lambda s:Decimal('10'),_dust_threshold_for_symbol=lambda s:Decimal('0.001'),_position_recovery_threshold=lambda s:Decimal('10'),require_runtime_state_persisted_locked=lambda *a,**k:None,log_event=noop):
        assert app._recover_live_position_from_account_balances('test',strict_exchange_check=True) is True
    assert app.ACTIVE_TRADE.status=='STATE_RECOVERY_REQUIRED'
    assert app.ACTIVE_TRADE.recovered_position is True


def test_unowned_balance_opt_in_preserves_legacy_adoption_path():
    reset(); app.ACTIVE_TRADE=app.ActiveTrade(); called={'n':0}
    info={'balances':[{'asset':'AAA','free':'10','locked':'0'}]}
    with patched(LIVE_POSITION_RECOVERY_ENABLED=True,LIVE_POSITION_RECOVERY_ALLOW_UNOWNED_BALANCE_ADOPTION=True,SYMBOL_PAIRS=[('AAA','AAAUSDT','AAAUSDC')],get_open_orders=lambda:[],get_account_info=lambda:info,get_ticker_price_decimal=lambda s:Decimal('10'),_dust_threshold_for_symbol=lambda s:Decimal('0.001'),_position_recovery_threshold=lambda s:Decimal('10'),_recover_unprotected_position_from_balance_candidate=lambda *a,**k: called.__setitem__('n',called['n']+1) or True,log_event=noop):
        assert app._recover_live_position_from_account_balances('test',strict_exchange_check=True) is True
    assert called['n']==1


def test_startup_awaiting_manual_reconcile_does_not_blind_reprotect():
    reset(); app.ACTIVE_TRADE=active_trade(); app.ACTIVE_TRADE.status='AWAITING_MANUAL_RECONCILE'
    snap=app.asdict(app.ACTIVE_TRADE); reprotect={'n':0}
    with patched(reconcile_manual_or_external_position_once=lambda **k:False,retry_protect_unprotected_position_once=lambda:reprotect.__setitem__('n',reprotect['n']+1)):
        try: app._reconcile_active_trade_on_startup_impl(snap)
        except RuntimeError as e: assert 'startup_manual_reconcile_not_resolved' in str(e)
        else: raise AssertionError('must stay unconfirmed')
    assert reprotect['n']==0


def test_invalid_legacy_pending_id_is_never_queried():
    reset(); app.ACTIVE_TRADE=active_trade(); app.ACTIVE_TRADE.pending_sell_client_order_id='adaptive_sell_PENGUUSDC_1786459485106'; app.ACTIVE_TRADE.pending_exchange_started_ts=time.time()-100
    q={'n':0}
    with patched(_query_sell_by_client_id_once=lambda *a,**k: q.__setitem__('n',q['n']+1),query_order=lambda *a,**k:{'status':'CANCELED'},save_runtime_state_locked=lambda *a,**k:True,require_runtime_state_persisted_locked=lambda *a,**k:None,log_event=noop):
        assert app.resolve_pending_protection_identity_once(force=True) is True
    assert q['n']==0
    assert app.ACTIVE_TRADE.status=='POSITION_UNPROTECTED'


def test_pending_identity_missing_start_ts_initializes_clock():
    reset(); app.ACTIVE_TRADE=active_trade(); app.ACTIVE_TRADE.pending_sell_client_order_id='revsell_AAA_123'; app.ACTIVE_TRADE.pending_exchange_started_ts=0
    with patched(_query_sell_by_client_id_once=lambda *a,**k:None,query_order=lambda *a,**k:{'status':'CANCELED'},save_runtime_state_locked=lambda *a,**k:True,require_runtime_state_persisted_locked=lambda *a,**k:None,log_event=noop):
        app.resolve_pending_protection_identity_once(force=True)
    assert app.ACTIVE_TRADE.pending_exchange_started_ts>0
    assert app.ACTIVE_TRADE.status=='STATE_RECOVERY_REQUIRED'


def test_pending_resolver_throttles_without_force():
    reset(); app.ACTIVE_TRADE=active_trade(); app.ACTIVE_TRADE.pending_sell_client_order_id='revsell_AAA_123'; app.ACTIVE_TRADE.pending_exchange_started_ts=time.time(); q={'n':0}
    app._PENDING_PROTECTION_LAST_ATTEMPT_TS=0
    with patched(_query_sell_by_client_id_once=lambda *a,**k: q.__setitem__('n',q['n']+1) or None,query_order=lambda *a,**k:{'status':'NEW','orderId':303,'origQty':'10','executedQty':'0'},save_runtime_state_locked=lambda *a,**k:True,require_runtime_state_persisted_locked=lambda *a,**k:None,log_event=noop):
        app.resolve_pending_protection_identity_once(force=False); first=q['n']; app.resolve_pending_protection_identity_once(force=False)
    assert first>=1 and q['n']==first


def test_cancel_replace_compound_cancel_success_new_failure_is_detected():
    e=app.BinanceAPIError(409,{'code':-2021,'msg':'partial','data':{'cancelResult':'SUCCESS','newOrderResult':'FAILURE'}})
    assert app._cancel_replace_new_order_definitely_failed(e) is True


def test_restore_limit_success_returns_protected_selling():
    reset(); app.ACTIVE_TRADE=active_trade()
    with patched(_place_limit_sell_order=lambda *a,**k:{'orderId':909,'clientOrderId':k.get('client_order_id','')},require_runtime_state_persisted_locked=lambda *a,**k:None,log_event=noop):
        assert app._restore_limit_after_replacement_failure('AAAUSDC','AAA',Decimal('10'),Decimal('11'),'revbuy_AAA_123',1,'test') is True
    assert app.ACTIVE_TRADE.status=='SELLING' and app.ACTIVE_TRADE.protection_state=='PROTECTION_ACTIVE' and app.ACTIVE_TRADE.sell_order_id==909


def test_restore_limit_timeout_stays_recovery_required_not_duplicate():
    reset(); app.ACTIVE_TRADE=active_trade()
    with patched(_place_limit_sell_order=lambda *a,**k:(_ for _ in ()).throw(app.BinanceAPIError(504,{'code':-1007,'msg':'timeout'})),require_runtime_state_persisted_locked=lambda *a,**k:None,log_event=noop):
        assert app._restore_limit_after_replacement_failure('AAAUSDC','AAA',Decimal('10'),Decimal('11'),'revbuy_AAA_123',1,'test') is False
    assert app.ACTIVE_TRADE.status=='STATE_RECOVERY_REQUIRED' and app.ACTIVE_TRADE.pending_sell_client_order_id


def test_recovery_metrics_require_real_time_span():
    reset(); app.ACTIVE_TRADE=active_trade(); now=time.time()
    with patched(compact_audit_json=app.compact_audit_json):
        with app.STATE_LOCK:
            a=app._adaptive_recovery_metrics_locked(now,-0.004)
            b=app._adaptive_recovery_metrics_locked(now+30,-0.003)
    assert a['recovery_velocity_sample_count']==0 and b['recovery_velocity_sample_count']==0


def test_v18_config_defaults_fail_closed():
    assert app.LIVE_POSITION_RECOVERY_ALLOW_UNOWNED_BALANCE_ADOPTION is False
    assert app.ADAPTIVE_HOLD_RECOVERY_CAPTURE_ENABLED is True
    assert app.PENDING_PROTECTION_RETRY_SEC>=1
    assert app.DIRECT_CONTINUATION_SEVERE_BID_DECAY_3S<=-0.5



def test_target_replacement_deterministic_reject_restores_old_limit():
    reset(); app.ACTIVE_TRADE=active_trade(); calls={'restore':0}
    canceled={'symbol':'AAAUSDC','orderId':303,'clientOrderId':'revsell_AAA_123','side':'SELL','status':'CANCELED','origQty':'10','executedQty':'0','price':'11'}
    def restore(*a,**k): calls['restore']+=1; app.ACTIVE_TRADE.status='SELLING'; app.ACTIVE_TRADE.protection_state='PROTECTION_ACTIVE'; return True
    with patched(TARGET_REPLACE_USE_CANCEL_REPLACE=False,validate_limit_sell_order=lambda *a,**k:None,cancel_order=lambda *a,**k:None,query_order=lambda *a,**k:canceled,_place_limit_sell_order=lambda *a,**k:(_ for _ in ()).throw(app.BinanceAPIError(400,{'code':-1100,'msg':'reject'})),_restore_limit_after_replacement_failure=restore,save_runtime_state_locked=lambda *a,**k:True,record_perf_metric=noop,log_event=noop):
        ok=app.replace_active_sell_order_target('AAAUSDC','AAA',303,Decimal('10'),Decimal('11'),Decimal('11.5'),'revext','test','extend',{},False)
    assert ok is True and calls['restore']==1


def test_target_replacement_timeout_reconciles_without_blind_restore():
    reset(); app.ACTIVE_TRADE=active_trade(); calls={'restore':0,'resolve':0}
    canceled={'symbol':'AAAUSDC','orderId':303,'clientOrderId':'revsell_AAA_123','side':'SELL','status':'CANCELED','origQty':'10','executedQty':'0','price':'11'}
    def resolve(*a,**k): calls['resolve']+=1; app.ACTIVE_TRADE.status='STATE_RECOVERY_REQUIRED'; return True
    with patched(TARGET_REPLACE_USE_CANCEL_REPLACE=False,validate_limit_sell_order=lambda *a,**k:None,cancel_order=lambda *a,**k:None,query_order=lambda *a,**k:canceled,_place_limit_sell_order=lambda *a,**k:(_ for _ in ()).throw(app.BinanceAPIError(504,{'code':-1007,'msg':'timeout'})),_restore_limit_after_replacement_failure=lambda *a,**k:calls.__setitem__('restore',calls['restore']+1) or True,resolve_pending_protection_identity_once=resolve,save_runtime_state_locked=lambda *a,**k:True,record_perf_metric=noop,log_event=noop):
        ok=app.replace_active_sell_order_target('AAAUSDC','AAA',303,Decimal('10'),Decimal('11'),Decimal('11.5'),'revext','test','extend',{},False)
    assert ok is True and calls['resolve']==1 and calls['restore']==0


def test_cancel_replace_partial_cancel_success_new_failure_restores():
    reset(); app.ACTIVE_TRADE=active_trade(); calls={'restore':0}
    err=app.BinanceAPIError(409,{'code':-2021,'msg':'partial','data':{'cancelResult':'SUCCESS','newOrderResult':'FAILURE'}})
    with patched(TARGET_REPLACE_USE_CANCEL_REPLACE=True,validate_limit_sell_order=lambda *a,**k:None,cancel_replace_limit_sell_order=lambda *a,**k:(_ for _ in ()).throw(err),_restore_limit_after_replacement_failure=lambda *a,**k:calls.__setitem__('restore',calls['restore']+1) or True,save_runtime_state_locked=lambda *a,**k:True,record_perf_metric=noop,log_event=noop):
        ok=app.replace_active_sell_order_target('AAAUSDC','AAA',303,Decimal('10'),Decimal('11'),Decimal('11.5'),'revext','test','extend',{},False)
    assert ok is True and calls['restore']==1


def test_oco_deterministic_reject_after_cancel_restores_limit():
    reset(); app.ACTIVE_TRADE=active_trade(); app.ACTIVE_TRADE.buy_client_order_id='revbuy_AAA_123'; calls={'restore':0}
    with patched(FIXED_LIMIT_EXIT_POLICY=False, PROFIT_RUNNER_OCO_ENABLED=True,validate_oco_sell_order=lambda *a,**k:None,_runner_floor_prices=lambda *a,**k:(Decimal('10.5'),Decimal('10.49')),cancel_order=lambda *a,**k:None,place_oco_sell_order=lambda **k:(_ for _ in ()).throw(app.BinanceAPIError(400,{'code':-1100,'msg':'reject'})),_restore_limit_after_replacement_failure=lambda *a,**k:calls.__setitem__('restore',calls['restore']+1) or True,save_runtime_state_locked=lambda *a,**k:True,record_perf_metric=noop,log_event=noop):
        ok=app._try_upgrade_runner_to_oco_floor('AAAUSDC','AAA',303,Decimal('10'),Decimal('11'),Decimal('10'),Decimal('10.8'),Decimal('0.012'),'test')
    assert ok is True and calls['restore']==1


def test_oco_success_response_parse_failure_reconciles_no_blind_restore():
    reset(); app.ACTIVE_TRADE=active_trade(); app.ACTIVE_TRADE.buy_client_order_id='revbuy_AAA_123'; calls={'restore':0,'resolve':0}
    def resolve(*a,**k): calls['resolve']+=1; app.ACTIVE_TRADE.status='STATE_RECOVERY_REQUIRED'; return True
    with patched(FIXED_LIMIT_EXIT_POLICY=False, PROFIT_RUNNER_OCO_ENABLED=True,validate_oco_sell_order=lambda *a,**k:None,_runner_floor_prices=lambda *a,**k:(Decimal('10.5'),Decimal('10.49')),cancel_order=lambda *a,**k:None,place_oco_sell_order=lambda **k:{'orderListId':900,'orders':[]},resolve_pending_protection_identity_once=resolve,_restore_limit_after_replacement_failure=lambda *a,**k:calls.__setitem__('restore',calls['restore']+1) or True,save_runtime_state_locked=lambda *a,**k:True,record_perf_metric=noop,log_event=noop):
        ok=app._try_upgrade_runner_to_oco_floor('AAAUSDC','AAA',303,Decimal('10'),Decimal('11'),Decimal('10'),Decimal('10.8'),Decimal('0.012'),'test')
    assert ok is True and calls['resolve']==1 and calls['restore']==0


def test_startup_transient_sell_query_preserves_recorded_sell_identity():
    reset(); app.ACTIVE_TRADE=active_trade(); snap=app.asdict(app.ACTIVE_TRADE); old_id=app.ACTIVE_TRADE.sell_order_id; old_cid=app.ACTIVE_TRADE.sell_client_order_id
    with patched(query_order=lambda *a,**k:(_ for _ in ()).throw(ConnectionError('network down')),_recover_live_position_from_account_balances=lambda *a,**k:False,save_runtime_state_locked=lambda *a,**k:True,require_runtime_state_persisted_locked=lambda *a,**k:None,log_event=noop):
        try: app._reconcile_active_trade_on_startup_impl(snap)
        except RuntimeError: pass
    assert app.ACTIVE_TRADE.sell_order_id==old_id and app.ACTIVE_TRADE.sell_client_order_id==old_cid
    assert app.ACTIVE_TRADE.status=='SELLING'


def test_unowned_balance_recovery_lock_survives_restart_without_reprotect():
    reset(); app.ACTIVE_TRADE=active_trade(); app.ACTIVE_TRADE.status='STATE_RECOVERY_REQUIRED'; app.ACTIVE_TRADE.execution_uncertainty_reason='unowned_material_balance_requires_manual_reconciliation:test'; snap=app.asdict(app.ACTIVE_TRADE); rp={'n':0}
    with patched(get_open_orders=lambda:[],_recover_live_position_from_account_balances=lambda *a,**k:True,retry_protect_unprotected_position_once=lambda:rp.__setitem__('n',rp['n']+1),save_runtime_state_locked=lambda *a,**k:True,require_runtime_state_persisted_locked=lambda *a,**k:None,log_event=noop):
        try: app._reconcile_active_trade_on_startup_impl(snap)
        except RuntimeError: pass
    assert rp['n']==0 and app.ACTIVE_TRADE.status=='STATE_RECOVERY_REQUIRED'


def test_cancel_replace_normal_response_cancel_success_new_failure_is_detected():
    response={'code':-2021,'msg':'partial','data':{'cancelResult':'SUCCESS','newOrderResult':'FAILURE'}}
    assert app._cancel_replace_new_order_definitely_failed(response) is True


def test_cancel_replace_normal_response_partial_success_restores_immediately():
    reset(); app.ACTIVE_TRADE=active_trade(); calls={'restore':0}
    response={'code':-2021,'msg':'partial','data':{'cancelResult':'SUCCESS','newOrderResult':'FAILURE'}}
    with patched(TARGET_REPLACE_USE_CANCEL_REPLACE=True,validate_limit_sell_order=lambda *a,**k:None,cancel_replace_limit_sell_order=lambda *a,**k:response,_restore_limit_after_replacement_failure=lambda *a,**k:calls.__setitem__('restore',calls['restore']+1) or True,save_runtime_state_locked=lambda *a,**k:True,record_perf_metric=noop,log_event=noop):
        ok=app.replace_active_sell_order_target('AAAUSDC','AAA',303,Decimal('10'),Decimal('11'),Decimal('11.5'),'revext','test','extend',{},False)
    assert ok is True and calls['restore']==1


def test_reprotect_deterministic_reject_does_not_enter_uncertain_recovery():
    reset(); app.ACTIVE_TRADE=active_trade(); app.ACTIVE_TRADE.status='POSITION_UNPROTECTED'; app.ACTIVE_TRADE.symbol='AAAUSDC'; app.ACTIVE_TRADE.base_asset='AAA'; app.ACTIVE_TRADE.buy_price=10.0; app.ACTIVE_TRADE.buy_qty=10.0; app.ACTIVE_TRADE.target_sell_price=11.0
    uncertain={'n':0}
    filters={'stepSize':Decimal('1'),'minQty':Decimal('1'),'minNotional':Decimal('1'),'tickSize':Decimal('0.01')}
    with patched(find_open_bot_sell_order=lambda *a,**k:None,find_any_open_sell_order_for_position=lambda *a,**k:None,get_asset_balance_detail=lambda *a,**k:(Decimal('10'),Decimal('0')),_dust_threshold_for_symbol=lambda *a,**k:Decimal('0.001'),_get_symbol_info=lambda *a,**k:{},extract_symbol_filters=lambda *a,**k:filters,require_runtime_state_persisted_locked=lambda *a,**k:None,save_runtime_state_locked=lambda *a,**k:True,_place_limit_sell_order=lambda *a,**k:(_ for _ in ()).throw(app.BinanceAPIError(400,{'code':-1100,'msg':'reject'})),retain_uncertain_protection_submission_locked_state=lambda *a,**k:uncertain.__setitem__('n',uncertain['n']+1),log_event=noop):
        app.retry_protect_unprotected_position_once()
    assert uncertain['n']==0
    assert app.ACTIVE_TRADE.status=='POSITION_UNPROTECTED'
    assert not app.ACTIVE_TRADE.pending_sell_client_order_id


def test_initial_protection_deterministic_reject_does_not_enter_uncertain_recovery():
    reset(); app.ACTIVE_TRADE=app.ActiveTrade(status='BUYING',symbol='AAAUSDC',base_asset='AAA',scan_symbol='AAAUSDT')
    uncertain={'n':0}
    def plan(symbol,qty,buy_price,target_pct=app.TAKE_PROFIT_PCT): return qty,Decimal('10.12')
    with patched(get_asset_balance_detail=lambda a:(Decimal('4.995'),Decimal('0')),_build_sell_plan=plan,_place_limit_sell_order=lambda *a,**k:(_ for _ in ()).throw(app.BinanceAPIError(400,{'code':-1100,'msg':'reject'})),retain_uncertain_protection_submission_locked_state=lambda *a,**k:uncertain.__setitem__('n',uncertain['n']+1),save_runtime_state_locked=lambda *a,**k:True,require_runtime_state_persisted_locked=lambda *a,**k:None,log_event=noop,record_perf_metric=noop):
        app.protect_position_after_buy_response('AAAUSDC','AAA',legacy.buy_order(status='CANCELED'))
    assert uncertain['n']==0
    assert app.ACTIVE_TRADE.status=='POSITION_UNPROTECTED'
    assert not app.ACTIVE_TRADE.pending_sell_client_order_id


def test_material_bnb_balance_without_bot_ownership_is_not_silently_ignored():
    reset(); app.ACTIVE_TRADE=app.ActiveTrade()
    info={'balances':[{'asset':'BNB','free':'0.10','locked':'0'}]}
    with patched(LIVE_POSITION_RECOVERY_ENABLED=True,LIVE_POSITION_RECOVERY_ALLOW_UNOWNED_BALANCE_ADOPTION=False,SYMBOL_PAIRS=[('BNB','BNBUSDT','BNBUSDC')],get_open_orders=lambda:[],get_account_info=lambda:info,get_ticker_price_decimal=lambda s:Decimal('800'),_dust_threshold_for_symbol=lambda s:Decimal('0.0001'),_position_recovery_threshold=lambda s:Decimal('10'),require_runtime_state_persisted_locked=lambda *a,**k:None,log_event=noop):
        assert app._recover_live_position_from_account_balances('bnb_material_test',strict_exchange_check=True) is True
    assert app.ACTIVE_TRADE.status=='STATE_RECOVERY_REQUIRED'
    assert app.ACTIVE_TRADE.base_asset=='BNB'


def test_full_startup_remains_unreconciled_for_unowned_material_balance():
    reset(); app.ACTIVE_TRADE=app.ActiveTrade(); app.STARTUP_RECONCILED=False; app.STARTUP_RECONCILE_IN_PROGRESS=False
    info={'balances':[{'asset':'AAA','free':'10','locked':'0'}]}
    with patched(AUTO_TRADING_ENABLED=True,LIVE_POSITION_RECOVERY_ENABLED=True,LIVE_POSITION_RECOVERY_ALLOW_UNOWNED_BALANCE_ADOPTION=False,SYMBOL_PAIRS=[('AAA','AAAUSDT','AAAUSDC')],get_open_orders=lambda *a,**k:[],get_account_info=lambda:info,get_ticker_price_decimal=lambda s:Decimal('10'),_dust_threshold_for_symbol=lambda s:Decimal('0.001'),_position_recovery_threshold=lambda s:Decimal('10'),require_runtime_state_persisted_locked=lambda *a,**k:None,save_runtime_state_locked=lambda *a,**k:True,log_event=noop):
        app.reconcile_active_trade_on_startup()
    assert app.STARTUP_RECONCILED is False
    assert app.ACTIVE_TRADE.status=='STATE_RECOVERY_REQUIRED'

def main():
    tests=[(n,o) for n,o in sorted(globals().items()) if n.startswith('test_') and callable(o)]
    for _n,o in tests:
        o()
    print({'tekel_v82318_residual_safety_tests':'ok','tests':len(tests)})
if __name__=='__main__': main()
