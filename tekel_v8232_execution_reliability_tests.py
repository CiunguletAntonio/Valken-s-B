#!/usr/bin/env python3
from __future__ import annotations
import json, os, sys, tempfile, time, types
from contextlib import contextmanager
from decimal import Decimal
from pathlib import Path
from typing import Any, Iterator, cast
from unittest.mock import patch
from tekel_test_support import endpoint_json


def _install_flask_stub() -> None:
    try:
        __import__('flask'); return
    except ModuleNotFoundError:
        pass
    m=types.ModuleType('flask')
    class FlaskStub:
        def __init__(self,*a:Any,**k:Any): self.routes={}; self.after_callbacks=[]
        def route(self,path:str,**k:Any):
            def deco(fn:Any): self.routes[path]=fn; return fn
            return deco
        def after_request(self,fn:Any): self.after_callbacks.append(fn); return fn
        def test_client(self):
            owner=self
            class ResponseStub:
                def __init__(self,value:Any):
                    self.value=value
                    self.status_code=200
                    self.headers={}
                    if isinstance(value,(dict,list)):
                        self.data=json.dumps(value).encode('utf-8')
                    else:
                        self.data=str(value).encode('utf-8')
                def get_json(self): return self.value if isinstance(self.value,(dict,list)) else None
                def get_data(self,as_text:bool=False): return self.data.decode('utf-8') if as_text else self.data
            class ClientStub:
                def __enter__(self): return self
                def __exit__(self,*args:Any): return False
                def get(self,path:str):
                    if path not in owner.routes: raise KeyError(path)
                    response=ResponseStub(owner.routes[path]())
                    for callback in owner.after_callbacks:
                        response=callback(response)
                    return response
            return ClientStub()
        def run(self,*a:Any,**k:Any): raise AssertionError('server must not run')
    m.__dict__['Flask'] = FlaskStub
    m.__dict__['jsonify'] = lambda value=None,**kwargs: value if value is not None else kwargs
    m.__dict__['render_template_string'] = lambda template,**kwargs: template
    m.__dict__['render_template'] = lambda template,**kwargs: (Path(__file__).resolve().parent / 'templates' / template).read_text(encoding='utf-8')
    sys.modules['flask']=m


_TEST_RUNTIME_DIR = tempfile.mkdtemp(prefix='tekel_direct_test_runtime_')


def _import_app():
    os.environ.update({
        'BINANCE_TRADING_ENABLED':'0','BOTAFIN_LIVE_CONFIRMATION':'','BOTAFIN_PAPER_TRADING_ENABLED':'0',
        'BINANCE_API_KEY':'','BINANCE_API_SECRET':'','BOTAFIN_ASYNC_LOGGING':'0',
        'BOTAFIN_RUNTIME_DIR':_TEST_RUNTIME_DIR,'BOTAFIN_TEST_RUNTIME':'1',
    })
    _install_flask_stub()
    import app
    return app

app=_import_app()

@contextmanager
def patched(**kwargs:Any)->Iterator[None]:
    originals={k:getattr(app,k) for k in kwargs}
    try:
        for k,v in kwargs.items(): setattr(app,k,v)
        yield
    finally:
        for k,v in originals.items(): setattr(app,k,v)

def noop(*a:Any,**k:Any)->None: return None

def reset() -> None:
    app.ENTRY_CONTEXT.clear()
    app.ENTRY_LAST_INPUT_WATERMARK=None
    app.ENTRY_RETRY_NOT_BEFORE_MONO=0.0
    app.META.pop("entry_evaluator", None)
    app.ACTIVE_TRADE=app.ActiveTrade()
    app.TRADE_HISTORY.clear()
    app.CLOSE_EFFECTS_OUTBOX.clear()
    app.POST_SELL_CONTINUATION.clear()
    app.POST_LOSS_RECOVERY.clear()
    app.STATE_PERSISTENCE_HEALTHY=True
    app.STATE_REJECTED_FILE=None
    app.STATE_RECOVERY_REQUIRED=False
    app.STATE_RECOVERY_REASON=''
    app.BINANCE_RATE_LIMIT_COOLDOWN_UNTIL_TS=0.0
    app.BINANCE_RATE_LIMIT_COOLDOWN_REASON=''
    app.META['scan_paused']=False
    app.META['trade_start_block_reason']=''
    app.META['active_trade_status']='IDLE'
    app.STARTUP_RECONCILED=True
    app.STARTUP_RECONCILE_IN_PROGRESS=False
    app.STARTUP_RECONCILE_LAST_ATTEMPT_TS=0.0
    app.STARTUP_RECONCILE_LAST_ERROR=''
    # Deterministic exchange metadata for execution-path tests. Stronger
    # production validation must never fall through to a real Binance request.
    app.EXCHANGE_SYMBOLS['AAAUSDC']={
        'symbol':'AAAUSDC','status':'TRADING','baseAsset':'AAA','quoteAsset':'USDC',
        'baseAssetPrecision':8,'quoteAssetPrecision':8,'isSpotTradingAllowed':True,
        'quoteOrderQtyMarketAllowed':True,'orderTypes':['MARKET','LIMIT'],
        'filters':[
            {'filterType':'PRICE_FILTER','minPrice':'0.00000001','maxPrice':'1000000','tickSize':'0.00000001'},
            {'filterType':'LOT_SIZE','minQty':'0.00000001','maxQty':'1000000000','stepSize':'0.00000001'},
            {'filterType':'MARKET_LOT_SIZE','minQty':'0','maxQty':'0','stepSize':'0'},
            {'filterType':'NOTIONAL','minNotional':'0','maxNotional':'0','applyMinToMarket':False,'applyMaxToMarket':False},
        ],
    }


def buy_order(status:str='PARTIALLY_FILLED', qty:str='5', quote:str='50')->dict[str,Any]:
    return {'symbol':'AAAUSDC','orderId':101,'clientOrderId':'buy-101','status':status,
            'executedQty':qty,'cummulativeQuoteQty':quote,'transactTime':1700000000000,
            'fills':[{'tradeId':1,'price':'10','qty':qty,'quoteQty':quote,'commission':'0.005','commissionAsset':'AAA','time':1700000000000}]}

def sell_order(status:str, qty:str, quote:str, trade_id:int, orig:str='10')->dict[str,Any]:
    return {'symbol':'AAAUSDC','orderId':202,'clientOrderId':'sell-202','status':status,
            'origQty':orig,'executedQty':qty,'cummulativeQuoteQty':quote,'updateTime':1700000100000+trade_id,
            'fills':[{'tradeId':trade_id,'price':'11','qty':qty,'quoteQty':quote,'commission':'0','commissionAsset':'USDC','time':1700000100000+trade_id}]}


def test_partial_buy_timeout_never_resets_inventory()->None:
    reset(); app.ACTIVE_TRADE=app.ActiveTrade(status='BUYING',symbol='AAAUSDC',base_asset='AAA',scan_symbol='AAAUSDT')
    with patched(BUY_FILL_WAIT_MAX_SEC=-1.0,_buy_timeout_cancel_and_reconcile=lambda *a,**k:None,
                 _summarize_binance_order=lambda *a,**k:(_ for _ in ()).throw(AssertionError('partial adoption must persist before network hydration')),
                 save_runtime_state_locked=lambda *a,**k:True,log_event=noop):
        app.protect_position_after_buy_response('AAAUSDC','AAA',buy_order())
    assert app.ACTIVE_TRADE.status=='BUY_PARTIAL_UNCERTAIN', app.ACTIVE_TRADE
    assert app.ACTIVE_TRADE.buy_order_id==101
    assert Decimal(str(app.ACTIVE_TRADE.gross_buy_qty))==Decimal('5')
    assert app.META['scan_paused'] is True


def test_terminal_partial_buy_is_protected()->None:
    reset(); app.ACTIVE_TRADE=app.ActiveTrade(status='BUYING',symbol='AAAUSDC',base_asset='AAA',scan_symbol='AAAUSDT')
    captured={}
    def plan(symbol: str, qty: Decimal, buy_price: Decimal, target_pct: Decimal=app.TAKE_PROFIT_PCT):
        captured['qty']=qty; return qty, Decimal('10.12')
    def place(symbol:str, base_asset:str, sell_qty:Decimal, target_price:Decimal, client_order_id:str|None=None):
        return {'orderId':303,'clientOrderId':client_order_id or 'sell','status':'NEW','origQty':str(sell_qty),'executedQty':'0','price':str(target_price)}
    with patched(get_asset_balance_detail=lambda a:(Decimal('4.995'),Decimal('0')),_build_sell_plan=plan,
                 _place_limit_sell_order=place,save_runtime_state_locked=lambda *a,**k:True,log_event=noop,record_perf_metric=noop):
        app.protect_position_after_buy_response('AAAUSDC','AAA',buy_order(status='CANCELED'))
    assert app.ACTIVE_TRADE.status=='SELLING'
    assert captured['qty']==Decimal('4.995')
    assert Decimal(str(app.ACTIVE_TRADE.protected_qty))==Decimal('4.995')
    assert app.ACTIVE_TRADE.quantity_reconciliation_required is False


def _active_sell_trade()->Any:
    return app.ActiveTrade(status='SELLING',symbol='AAAUSDC',base_asset='AAA',scan_symbol='AAAUSDT',
        detect_ts=1699999900,detect_price=9.8,buy_ts=1700000000,buy_transact_time=1700000000,
        buy_price=10,buy_qty=10,buy_quote_qty=100,gross_buy_qty=10,net_buy_qty=10,
        available_base_qty=10,protected_qty=10,target_sell_price=11,sell_order_id=202,
        buy_fee_quality='EXACT_FILLS',accounting_data_quality='EXACT_FILLS')


def test_partial_sell_is_not_closed()->None:
    reset(); app.ACTIVE_TRADE=_active_sell_trade()
    with patched(save_runtime_state_locked=lambda *a,**k:True,log_event=noop):
        app.finalize_active_trade_from_order(sell_order('PARTIALLY_FILLED','5','55',1))
    assert app.ACTIVE_TRADE.status=='SELL_PARTIAL'
    assert Decimal(str(app.ACTIVE_TRADE.residual_base_qty))==Decimal('5')
    assert not app.TRADE_HISTORY
    assert app.META['scan_paused'] is True


def test_cumulative_sell_only_closes_after_full_inventory()->None:
    reset(); app.ACTIVE_TRADE=_active_sell_trade()
    with patched(save_runtime_state_locked=lambda *a,**k:True,log_event=noop,
                 append_trade_journal=noop,_append_calibration_outcome=noop,
                 _start_post_sell_continuation_tracker_locked=noop,_start_post_loss_recovery_tracker_locked=noop,
                 register_closed_trade_outcome_locked=noop,
                 _apply_execution_accounting_to_history=lambda row,snap,order:(order,None)):
        app.finalize_active_trade_from_order(sell_order('PARTIALLY_FILLED','5','55',1))
        assert app.ACTIVE_TRADE.status=='SELL_PARTIAL'
        # Same exchange order reaches FILLED; second event contains only the second exact fill.
        app.finalize_active_trade_from_order(sell_order('FILLED','5','55',2))
    assert app.ACTIVE_TRADE.status=='IDLE'
    assert len(app.TRADE_HISTORY)==1
    assert app.TRADE_HISTORY[0]['status']=='CLOSED'
    assert Decimal(str(app.TRADE_HISTORY[0]['sell_qty']))==Decimal('10')


def test_persistence_failure_blocks_new_orders()->None:
    reset()
    fake_usage=types.SimpleNamespace(total=1,used=1,free=0)
    with patch.object(app.shutil,'disk_usage',lambda p:fake_usage), patched(log_event=noop):
        with app.STATE_LOCK:
            ok=app.save_runtime_state_locked('forced_disk_full')
    assert ok is False
    assert app.STATE_PERSISTENCE_HEALTHY is False
    assert app.STATE_RECOVERY_REQUIRED is True
    with app.STATE_LOCK:
        assert app.trade_start_block_reason_locked()=='state_recovery_required'


def test_corrupt_state_enters_recovery_lock()->None:
    reset()
    with tempfile.TemporaryDirectory() as td:
        bad=Path(td)/'state.json'; bad.write_text('{broken',encoding='utf-8')
        missing=Path(td)/'legacy.json'
        with patched(STATE_FILE=bad,LEGACY_STATE_FILE=missing,log_event=noop):
            app.load_runtime_state_from_disk()
    assert app.ACTIVE_TRADE.status=='STATE_RECOVERY_REQUIRED'
    assert app.STATE_RECOVERY_REQUIRED is True
    assert app.META['scan_paused'] is True


def test_paper_mode_uses_paper_risk_guard()->None:
    reset()
    class P:
        def snapshot(self): return {'position':None}
        def risk_block_reason(self): return 'paper_daily_stop'
    picked={'called':False}
    def pick(*a,**k): picked['called']=True; return {'trade_symbol':'AAAUSDC'}
    with patched(AUTO_TRADING_ENABLED=False,PAPER_TRADING_ENABLED=True,PAPER_ENGINE=P(),
                 trade_start_block_reason_locked=lambda:'live_guard_must_not_be_used',
                 _pick_best_alert_candidate_locked=pick,log_event=noop):
        app.maybe_start_trade()
    assert picked['called'] is False


def test_retry_after_parser()->None:
    class R:
        headers={'Retry-After':'3'}
        def json(self): return {'retryAfter':9999999999999}
    assert app._retry_after_seconds(cast(Any, R()), R().json(), fallback_sec=1)>=3


def test_user_stream_uses_server_offset_and_recv_window()->None:
    import user_data_stream as uds
    sent=[]
    class WS:
        def send(self,p): sent.append(json.loads(p))
    mgr=uds.UserDataStreamManager(enabled=True,ws_api_url='wss://x',api_key='k',api_secret='s',
        timestamp_offset_provider=lambda:1234,recv_window_ms=4321,log=lambda *a,**k:None)
    with patch.object(uds.time,'time',lambda:1000.0): mgr._on_open(WS())
    params=sent[0]['params']
    assert params['timestamp']==1000000+1234
    assert params['recvWindow']==4321


def test_equity_drawdown_guard_arms_and_blocks()->None:
    reset()
    app.EQUITY_HIGH_WATERMARK_USDC=100.0; app.EQUITY_DATA_HEALTHY=True
    with patched(EQUITY_DRAWDOWN_GUARD_ENABLED=True,EQUITY_MAX_DRAWDOWN_PCT=Decimal('-0.10'),
                 _account_equity_usdc_snapshot=lambda:{'equity_usdc':Decimal('85'),'components':[],'unresolved':[]},
                 save_runtime_state_locked=lambda *a,**k:True,log_event=noop):
        out=app.refresh_equity_drawdown_guard(force=True)
        assert Decimal(str(out['drawdown_pct']))<=Decimal('-0.15')
        assert out['mode']=='RECOVERY_TRADING' and app.EQUITY_DRAWDOWN_STOP_UNTIL_TS==0.0
        with app.STATE_LOCK: assert app.trade_start_block_reason_locked()==''



def test_persistence_recovery_lock_clears_only_after_successful_save()->None:
    reset()
    app.STATE_PERSISTENCE_HEALTHY=False
    app.STATE_RECOVERY_REQUIRED=True
    app.STATE_RECOVERY_REASON="state_persist_failed:disk_full"
    with tempfile.TemporaryDirectory() as td:
        state=Path(td)/"state.json"; tmp=Path(td)/"state.tmp"; log_dir=Path(td)
        fake_usage=types.SimpleNamespace(total=10_000_000_000,used=1,free=9_000_000_000)
        with patched(STATE_FILE=state,STATE_TMP_FILE=tmp,LOG_DIR=log_dir,log_event=noop), patch.object(app.shutil,'disk_usage',lambda p:fake_usage):
            with app.STATE_LOCK: ok=app.save_runtime_state_locked("storage_restored")
    assert ok is True
    assert app.STATE_PERSISTENCE_HEALTHY is True
    assert app.STATE_RECOVERY_REQUIRED is False


def test_user_stream_stop_closes_socket_and_joins_thread()->None:
    import user_data_stream as uds
    calls={'close':0,'join':0}
    class WS:
        def close(self): calls['close']+=1
    class T:
        def is_alive(self): return calls['join']==0
        def join(self,timeout=None): calls['join']+=1
    mgr=uds.UserDataStreamManager(enabled=True,ws_api_url='wss://x',api_key='k',api_secret='s',log=lambda *a,**k:None)
    mgr._ws=WS(); mgr._thread=cast(Any, T()); mgr._started=True
    mgr.stop(join_timeout=0.01)
    assert calls=={'close':1,'join':1}
    assert mgr._ws is None and mgr._started is False


def test_paper_journal_rotation_is_bounded()->None:
    from tekel_paper_engine import PaperEngine
    with tempfile.TemporaryDirectory() as td:
        state=Path(td)/'state.json'; journal=Path(td)/'journal.jsonl'
        engine=PaperEngine(state,journal,starting_usdc=Decimal('100'),journal_max_bytes=100_000,journal_backup_count=2)
        # Enforce a small test threshold after constructor safety clamping.
        engine.journal_max_bytes=250
        for i in range(30): engine._journal('event',index=i,payload='x'*40)
        assert journal.exists()
        assert journal.with_name('journal.jsonl.1').exists()
        assert not journal.with_name('journal.jsonl.3').exists()


def test_sell_rest_cumulative_without_fills_adds_only_delta()->None:
    reset(); app.ACTIVE_TRADE=_active_sell_trade()
    with patched(save_runtime_state_locked=lambda *a,**k:True,log_event=noop,
                 append_trade_journal=noop,_append_calibration_outcome=noop,
                 _start_post_sell_continuation_tracker_locked=noop,_start_post_loss_recovery_tracker_locked=noop,
                 register_closed_trade_outcome_locked=noop,
                 _apply_execution_accounting_to_history=lambda row,snap,order:(order,None),
                 CREDENTIALS_READY=False):
        app.finalize_active_trade_from_order(sell_order('PARTIALLY_FILLED','5','55',11))
        final={'symbol':'AAAUSDC','orderId':202,'clientOrderId':'sell-202','status':'FILLED',
               'origQty':'10','executedQty':'10','cummulativeQuoteQty':'110','updateTime':1700000200000,'fills':[]}
        app.finalize_active_trade_from_order(final)
    assert app.ACTIVE_TRADE.status=='IDLE'
    assert len(app.TRADE_HISTORY)==1
    assert Decimal(str(app.TRADE_HISTORY[0]['sell_qty']))==Decimal('10')


def test_paper_engine_consecutive_loss_hard_halt_is_bounded_and_persistent()->None:
    from tekel_paper_engine import PaperEngine
    with tempfile.TemporaryDirectory() as td:
        state=Path(td)/'state.json'; journal=Path(td)/'journal.jsonl'
        engine=PaperEngine(
            state,journal,starting_usdc=Decimal('100'),
            max_drawdown_pct=Decimal('-0.90'),max_daily_realized_loss_pct=Decimal('-0.90'),
            max_daily_closed_trades=10,max_daily_losing_trades=10,stop_after_consecutive_losses=2,
        )
        for _ in range(2):
            engine.buy(symbol='AAAUSDC',base_asset='AAA',market_price=Decimal('10'),spend_usdc=Decimal('10'),target_pct=Decimal('0.01'),stop_pct=Decimal('-0.05'))
            engine.sell(market_price=Decimal('9'),reason='test_loss')
        assert engine.risk_block_reason()=='paper_consecutive_loss_hard_halt_active'
        restarted=PaperEngine(
            state,journal,starting_usdc=Decimal('100'),
            max_drawdown_pct=Decimal('-0.90'),max_daily_realized_loss_pct=Decimal('-0.90'),
            max_daily_closed_trades=10,max_daily_losing_trades=10,stop_after_consecutive_losses=2,
        )
        assert restarted.risk_block_reason()=='paper_consecutive_loss_hard_halt_active'
        assert restarted.risk_block_reason(now=restarted.last_realized_trade_ts + restarted.hard_halt_sec + 1)==''


def test_corrupt_paper_state_fails_closed()->None:
    from tekel_paper_engine import PaperEngine
    with tempfile.TemporaryDirectory() as td:
        state=Path(td)/'state.json'; journal=Path(td)/'journal.jsonl'
        state.write_text('{broken',encoding='utf-8')
        engine=PaperEngine(state,journal,starting_usdc=Decimal('100'))
        snap=engine.snapshot()
        assert snap['recovery_required'] is True
        assert snap['state_healthy'] is False
        assert engine.risk_block_reason()=='paper_state_recovery_required'


def test_dust_threshold_never_performs_network_lookup()->None:
    saved=dict(app.EXCHANGE_SYMBOLS)
    try:
        app.EXCHANGE_SYMBOLS.clear()
        with patched(_get_symbol_info=lambda *_a,**_k:(_ for _ in ()).throw(AssertionError('network metadata lookup forbidden'))):
            assert app._dust_threshold_for_symbol('AAAUSDC')==Decimal('0')
    finally:
        app.EXCHANGE_SYMBOLS.clear(); app.EXCHANGE_SYMBOLS.update(saved)


def test_trade_and_research_journals_use_bounded_rotation()->None:
    with tempfile.TemporaryDirectory() as td:
        trade=Path(td)/'trades.jsonl'; research=Path(td)/'research.jsonl'
        with patched(TRADE_JOURNAL_FILE=trade,LOG_MAX_BYTES=250,LOG_BACKUP_COUNT=2,log_event=noop):
            for i in range(30):
                app.append_trade_journal({'index':i,'payload':'x'*40})
                app.append_research_journal(research,{'index':i,'payload':'y'*40},'test')
        assert trade.exists() and trade.with_name('trades.jsonl.1').exists()
        assert research.exists() and research.with_name('research.jsonl.1').exists()
        assert not trade.with_name('trades.jsonl.3').exists()
        assert not research.with_name('research.jsonl.3').exists()


def _finalize_patches():
    return patched(
        save_runtime_state_locked=lambda *a,**k:True,log_event=noop,
        append_trade_journal=noop,_append_calibration_outcome=noop,
        _start_post_sell_continuation_tracker_locked=noop,
        _start_post_loss_recovery_tracker_locked=noop,
        register_closed_trade_outcome_locked=noop,
        _apply_execution_accounting_to_history=lambda row,snap,order:(order,None),
        CREDENTIALS_READY=False,
    )


def test_duplicate_sell_fill_is_deduplicated()->None:
    reset(); app.ACTIVE_TRADE=_active_sell_trade()
    with _finalize_patches():
        event=sell_order('PARTIALLY_FILLED','5','55',77)
        app.finalize_active_trade_from_order(event)
        app.finalize_active_trade_from_order(event)
    assert app.ACTIVE_TRADE.status=='SELL_PARTIAL'
    assert Decimal(str(app.ACTIVE_TRADE.cumulative_sell_qty))==Decimal('5')
    assert Decimal(str(app.ACTIVE_TRADE.residual_base_qty))==Decimal('5')
    assert not app.TRADE_HISTORY


def test_replacement_sell_orders_accumulate_without_inventory_loss()->None:
    reset(); app.ACTIVE_TRADE=_active_sell_trade()
    with _finalize_patches():
        app.finalize_active_trade_from_order(sell_order('PARTIALLY_FILLED','5','55',81))
        second=sell_order('FILLED','5','55',82)
        second['orderId']=303; second['clientOrderId']='sell-303'
        app.finalize_active_trade_from_order(second)
    assert app.ACTIVE_TRADE.status=='IDLE'
    assert len(app.TRADE_HISTORY)==1
    assert Decimal(str(app.TRADE_HISTORY[0]['sell_qty']))==Decimal('10')


def test_sell_base_commission_consumes_residual_inventory()->None:
    reset(); app.ACTIVE_TRADE=_active_sell_trade()
    order={
        'symbol':'AAAUSDC','orderId':404,'clientOrderId':'sell-404','status':'FILLED',
        'origQty':'9.9','executedQty':'9.9','cummulativeQuoteQty':'108.9','updateTime':1700000300000,
        'fills':[{'tradeId':91,'price':'11','qty':'9.9','quoteQty':'108.9','commission':'0.1','commissionAsset':'AAA','time':1700000300000}],
    }
    with _finalize_patches():
        app.finalize_active_trade_from_order(order)
    assert app.ACTIVE_TRADE.status=='IDLE'
    assert len(app.TRADE_HISTORY)==1
    assert Decimal(str(app.TRADE_HISTORY[0]['sell_qty']))==Decimal('9.9')


def test_buy_timeout_without_observed_fill_remains_uncertain()->None:
    reset(); app.ACTIVE_TRADE=app.ActiveTrade(status='BUYING',symbol='AAAUSDC',base_asset='AAA')
    latest={'symbol':'AAAUSDC','orderId':505,'clientOrderId':'buy-505','status':'NEW','executedQty':'0','cummulativeQuoteQty':'0'}
    with patched(cancel_order=lambda *a,**k:(_ for _ in ()).throw(RuntimeError('cancel_timeout')),
                 query_order=lambda *a,**k:(_ for _ in ()).throw(RuntimeError('query_timeout')),
                 save_runtime_state_locked=lambda *a,**k:True,log_event=noop):
        result=app._buy_timeout_cancel_and_reconcile('AAAUSDC','AAA',505,latest)
    assert result is None
    assert app.ACTIVE_TRADE.status=='BUY_SUBMIT_UNCERTAIN'
    assert app.META['scan_paused'] is True


def test_partial_buy_without_fills_is_durable_and_reconciliation_required()->None:
    reset(); app.ACTIVE_TRADE=app.ActiveTrade(status='BUYING',symbol='AAAUSDC',base_asset='AAA',scan_symbol='AAAUSDT')
    order=buy_order(); order.pop('fills',None)
    with patched(BUY_FILL_WAIT_MAX_SEC=-1.0,_buy_timeout_cancel_and_reconcile=lambda *a,**k:None,
                 save_runtime_state_locked=lambda *a,**k:True,log_event=noop):
        app.protect_position_after_buy_response('AAAUSDC','AAA',order)
    assert app.ACTIVE_TRADE.status=='BUY_PARTIAL_UNCERTAIN'
    assert Decimal(str(app.ACTIVE_TRADE.gross_buy_qty))==Decimal('5')
    assert app.ACTIVE_TRADE.quantity_reconciliation_required is True
    assert app.ACTIVE_TRADE.buy_fee_quality=='MISSING_FILLS'


def test_market_stream_stop_closes_and_joins_all_workers()->None:
    from market_stream import MarketStreamCache
    calls={'close':0,'join':0}
    class WS:
        def close(self): calls['close']+=1
    class T:
        def is_alive(self): return calls['join']<3
        def join(self,timeout=None): calls['join']+=1
    stream=MarketStreamCache(enabled=True,base_url='wss://x',stale_sec=5,reconnect_sec=1,log=lambda *a,**k:None)
    stream._ws=WS(); stream._tape_ws=WS(); stream._depth_ws=WS()
    stream._thread=cast(Any, T()); stream._tape_thread=cast(Any, T()); stream._depth_thread=cast(Any, T()); stream._started=True
    stream.stop(join_timeout=0.01)
    assert calls=={'close':3,'join':3}
    assert stream._started is False


def test_paper_daily_roll_does_not_double_count_sold_position()->None:
    from tekel_paper_engine import PaperEngine
    with tempfile.TemporaryDirectory() as td:
        engine=PaperEngine(
            Path(td)/'state.json',Path(td)/'journal.jsonl',starting_usdc=Decimal('100'),
            max_drawdown_pct=Decimal('-0.90'),max_daily_realized_loss_pct=Decimal('-0.90'),
            max_daily_closed_trades=10,max_daily_losing_trades=10,stop_after_consecutive_losses=10,
        )
        buy_ts=1_700_000_000.0
        engine.buy(symbol='AAAUSDC',base_asset='AAA',market_price=Decimal('10'),spend_usdc=Decimal('10'),target_pct=Decimal('0.01'),stop_pct=Decimal('-0.05'),ts=buy_ts)
        engine.sell(market_price=Decimal('9'),reason='next_day_exit',ts=buy_ts+86_400)
        start=Decimal(str(engine.daily_start_equity_usdc))
        assert Decimal('90') < start < Decimal('105'), start
        assert engine.daily_closed_trades==1


def test_equity_snapshot_values_usdt_cross_routes()->None:
    account={'balances':[{'asset':'USDC','free':'100','locked':'0'},{'asset':'XYZ','free':'2','locked':'0'}]}
    tickers=[{'symbol':'XYZUSDT','price':'10'},{'symbol':'USDCUSDT','price':'1'}]
    with patched(get_account_info=lambda:account,public_get_json=lambda *a,**k:tickers):
        snap=app._account_equity_usdc_snapshot()
    assert Decimal(str(snap['equity_usdc']))==Decimal('120')
    assert not snap['unresolved']


def test_equity_guard_fails_closed_on_unresolved_assets()->None:
    reset(); app.EQUITY_DATA_HEALTHY=True; app.EQUITY_LAST_ERROR=''
    with patched(EQUITY_DRAWDOWN_GUARD_ENABLED=True,EQUITY_FAIL_ON_UNRESOLVED_ASSETS=True,
                 _account_equity_usdc_snapshot=lambda:{'equity_usdc':Decimal('100'),'components':[],'unresolved':[{'asset':'XYZ','qty':'1'}]},
                 log_event=noop):
        out=app.refresh_equity_drawdown_guard(force=True)
    assert out['healthy'] is False
    assert app.EQUITY_DATA_HEALTHY is False
    assert 'unresolved_account_equity_assets' in app.EQUITY_LAST_ERROR


def test_startup_uncertain_buy_query_failure_never_clears_state()->None:
    reset(); app.STARTUP_RECONCILED=False
    app.ACTIVE_TRADE=app.ActiveTrade(
        status='BUY_SUBMIT_UNCERTAIN',symbol='AAAUSDC',base_asset='AAA',scan_symbol='AAAUSDT',
        buy_order_id=606,buy_client_order_id='buy-606',quantity_reconciliation_required=True,
    )
    with patched(AUTO_TRADING_ENABLED=True,query_order=lambda *a,**k:(_ for _ in ()).throw(RuntimeError('startup_query_timeout')),
                 save_runtime_state_locked=lambda *a,**k:True,log_event=noop):
        app.reconcile_active_trade_on_startup()
    assert app.ACTIVE_TRADE.status=='BUY_SUBMIT_UNCERTAIN'
    assert app.ACTIVE_TRADE.buy_order_id==606
    assert app.ACTIVE_TRADE.symbol=='AAAUSDC'
    assert app.META['scan_paused'] is True


def test_startup_terminal_partial_buy_is_adopted_and_protected()->None:
    reset(); app.STARTUP_RECONCILED=False
    app.ACTIVE_TRADE=app.ActiveTrade(
        status='BUY_PARTIAL_UNCERTAIN',symbol='AAAUSDC',base_asset='AAA',scan_symbol='AAAUSDT',
        buy_order_id=607,buy_client_order_id='buy-607',quantity_reconciliation_required=True,
    )
    observed={}
    terminal=buy_order(status='CANCELED',qty='5',quote='50'); terminal['orderId']=607; terminal['clientOrderId']='buy-607'
    def protect(symbol:str,base_asset:str,order:dict[str,Any])->None:
        observed.update(symbol=symbol,base_asset=base_asset,order=order)
    with patched(AUTO_TRADING_ENABLED=True,query_order=lambda *a,**k:terminal,
                 protect_position_after_buy_response=protect,save_runtime_state_locked=lambda *a,**k:True,log_event=noop):
        app.reconcile_active_trade_on_startup()
    assert observed['symbol']=='AAAUSDC'
    assert Decimal(str(app.ACTIVE_TRADE.gross_buy_qty))==Decimal('5')
    assert app.ACTIVE_TRADE.buy_order_id==607
    assert app.META['scan_paused'] is True


def test_startup_zero_fill_buy_clears_only_after_terminal_confirmation()->None:
    reset(); app.STARTUP_RECONCILED=False
    app.ACTIVE_TRADE=app.ActiveTrade(
        status='BUY_SUBMIT_UNCERTAIN',symbol='AAAUSDC',base_asset='AAA',scan_symbol='AAAUSDT',
        buy_order_id=608,buy_client_order_id='buy-608',quantity_reconciliation_required=True,
    )
    terminal={'symbol':'AAAUSDC','orderId':608,'clientOrderId':'buy-608','status':'CANCELED','executedQty':'0','cummulativeQuoteQty':'0'}
    with patched(AUTO_TRADING_ENABLED=True,query_order=lambda *a,**k:terminal,
                 save_runtime_state_locked=lambda *a,**k:True,log_event=noop):
        app.reconcile_active_trade_on_startup()
    assert app.ACTIVE_TRADE.status=='IDLE'
    assert app.ACTIVE_TRADE.symbol==''
    assert app.META['scan_paused'] is False


def test_trade_start_exception_after_client_id_reservation_never_resets_buy_state()->None:
    reset()
    candidate={'trade_symbol':'AAAUSDC','symbol':'AAA'}
    def start_then_fail(_candidate:dict[str,Any])->None:
        app.ACTIVE_TRADE.status='BUYING'
        app.ACTIVE_TRADE.symbol='AAAUSDC'
        app.ACTIVE_TRADE.base_asset='AAA'
        app.ACTIVE_TRADE.buy_client_order_id='buy-reserved-before-timeout'
        raise RuntimeError('submit_path_failed_after_identity_reserved')
    with patched(AUTO_TRADING_ENABLED=True,TRADING_RUNTIME_READY=True,EQUITY_DRAWDOWN_GUARD_ENABLED=False,
                 WEBSOCKET_ENABLED=False,WEBSOCKET_REQUIRE=False,USER_DATA_STREAM_REQUIRE=False,
                 active_trade_in_progress=lambda:False,trade_start_block_reason_locked=lambda:'',
                 _pick_best_alert_candidate_locked=lambda **k:candidate,
                 _place_buy_and_sell_for_candidate=start_then_fail,save_runtime_state_locked=lambda *a,**k:True,log_event=noop):
        app.maybe_start_trade()
    assert app.ACTIVE_TRADE.status=='POSITION_UNPROTECTED'
    assert app.ACTIVE_TRADE.symbol=='AAAUSDC'
    assert app.ACTIVE_TRADE.buy_client_order_id=='buy-reserved-before-timeout'
    assert app.META['scan_paused'] is True


def _partially_consumed_trade_for_exit()->Any:
    trade=_active_sell_trade()
    trade.sell_order_id=303
    trade.sell_client_order_id='revsell_AAA_303'
    trade.cumulative_sell_qty=5.0
    trade.cumulative_sell_quote_qty=55.0
    trade.residual_base_qty=5.0
    trade.available_base_qty=5.0
    trade.protected_qty=5.0
    trade.sell_execution_ledger_json=json.dumps([
        {'orderId':202,'tradeId':501,'price':'11','qty':'5','quoteQty':'55','commission':'0','commissionAsset':'USDC','time':1700000000500}
    ])
    return trade


def test_market_exit_sizes_from_cumulative_residual_not_original_buy_qty()->None:
    reset(); app.ACTIVE_TRADE=_partially_consumed_trade_for_exit()
    captured={}
    current={'symbol':'AAAUSDC','orderId':303,'clientOrderId':'revsell_AAA_303','side':'SELL','status':'CANCELED','origQty':'5','executedQty':'0','cummulativeQuoteQty':'0','fills':[]}
    def place(**kwargs:Any)->dict[str,Any]:
        captured.update(kwargs)
        return sell_order('FILLED','5','55',502,orig='5')
    with patched(_user_data_order_snapshot=lambda *a,**k:None,query_order=lambda *a,**k:current,
                 _get_symbol_info=lambda s:{'status':'TRADING','quoteAsset':'USDC','isSpotTradingAllowed':True,'filters':[{'filterType':'LOT_SIZE','stepSize':'0.001','minQty':'0.001'},{'filterType':'PRICE_FILTER','tickSize':'0.001'}]},
                 get_asset_balance_detail=lambda a:(Decimal('5'),Decimal('0')),get_market_snapshot=lambda s:{'bid':Decimal('10'),'price':Decimal('10'),'source':'test'},place_spot_order=place,
                 finalize_active_trade_from_order=lambda *a,**k:None,save_runtime_state_locked=lambda *a,**k:True,log_event=noop,record_perf_metric=noop):
        ok=app.exit_active_trade_with_market_sell('AAAUSDC',303,'test_exit')
    assert ok is True
    assert Decimal(str(captured['quantity']))==Decimal('5')


def test_timeout_exit_sizes_from_cumulative_residual_not_original_buy_qty()->None:
    reset(); app.ACTIVE_TRADE=_partially_consumed_trade_for_exit(); app.ACTIVE_TRADE.buy_ts=1.0
    app.ACTIVE_TRADE.adaptive_hold_updated_ts=time.time()
    app.ACTIVE_TRADE.adaptive_hold_recommended_horizon_sec=0.0
    app.ACTIVE_TRADE.adaptive_hold_profile_json=json.dumps({
        'action':'exit','state':'EXIT','recommended_horizon_sec':0.0,
        'exit_reason_codes':['absolute_adaptive_hold_horizon_expired'],
    })
    captured={}
    current={'symbol':'AAAUSDC','orderId':303,'clientOrderId':'revsell_AAA_303','side':'SELL','status':'CANCELED','origQty':'5','executedQty':'0','cummulativeQuoteQty':'0','fills':[]}
    def place(**kwargs:Any)->dict[str,Any]:
        captured.update(kwargs)
        return sell_order('FILLED','5','55',503,orig='5')
    with patched(MAX_HOLD_SEC=0,query_order=lambda *a,**k:current,cancel_order=noop,
                 _get_symbol_info=lambda s:{'status':'TRADING','quoteAsset':'USDC','isSpotTradingAllowed':True,'filters':[{'filterType':'LOT_SIZE','stepSize':'0.001','minQty':'0.001'},{'filterType':'PRICE_FILTER','tickSize':'0.001'}]},
                 get_asset_balance_detail=lambda a:(Decimal('5'),Decimal('0')),get_market_snapshot=lambda s:{'bid':Decimal('10'),'price':Decimal('10'),'source':'test'},place_spot_order=place,
                 _hydrate_order_fills=lambda order,symbol:order,finalize_active_trade_from_order=lambda *a,**k:None,
                 save_runtime_state_locked=lambda *a,**k:True,log_event=noop):
        app.force_market_sell_after_timeout('AAAUSDC',303)
    assert Decimal(str(captured['quantity']))==Decimal('5')


def test_reconciled_zero_inventory_can_close_cumulative_canceled_sell()->None:
    reset(); app.ACTIVE_TRADE=_active_sell_trade()
    canceled=sell_order('CANCELED','10','110',601); canceled['side']='SELL'
    with patched(save_runtime_state_locked=lambda *a,**k:True,log_event=noop,
                 append_trade_journal=noop,_append_calibration_outcome=noop,
                 _start_post_sell_continuation_tracker_locked=noop,_start_post_loss_recovery_tracker_locked=noop,
                 register_closed_trade_outcome_locked=noop,
                 _apply_execution_accounting_to_history=lambda row,snap,order:(order,None)):
        app.finalize_active_trade_from_order(canceled,inventory_zero_confirmed=True,completion_reason='balance_zero_test')
    assert app.ACTIVE_TRADE.status=='IDLE'
    assert app.TRADE_HISTORY[0]['sell_completion_mode']=='exchange_inventory_zero_reconciled'


def test_state_schema_v5_adds_pending_exchange_identity_fields()->None:
    from tekel_state_schema import migrate_state_payload,CURRENT_SCHEMA_VERSION
    payload={'schema_version':3,'active_trade':{'status':'IDLE'}}
    migrated,report=migrate_state_payload(payload)
    assert CURRENT_SCHEMA_VERSION==12
    assert migrated['schema_version']==12
    assert migrated['active_trade']['cumulative_sell_base_commission_qty']==0.0
    assert 'v3_to_v4_cumulative_sell_base_commission_inventory' in report['migrations_applied']
    assert 'v4_to_v5_pending_exchange_identity_fields' in report['migrations_applied']
    assert migrated['active_trade']['pending_sell_client_order_id']==''


def test_uncertain_market_sell_lookup_failure_stays_blocked()->None:
    reset(); app.ACTIVE_TRADE=_partially_consumed_trade_for_exit()
    app.ACTIVE_TRADE.status='SELL_STATUS_UNKNOWN'
    app.ACTIVE_TRADE.exit_client_order_id='timeout_sell_AAA_900'
    with patched(recover_submitted_sell_by_client_id=lambda *a,**k:(_ for _ in ()).throw(RuntimeError('lookup_failed')),
                 save_runtime_state_locked=lambda *a,**k:True,log_event=noop):
        assert app.resolve_uncertain_exit_sell_once() is False
    assert app.ACTIVE_TRADE.status=='SELL_STATUS_UNKNOWN'
    assert app.ACTIVE_TRADE.exit_client_order_id=='timeout_sell_AAA_900'
    assert app.META['scan_paused'] is True


def test_uncertain_market_sell_recovery_closes_only_with_cumulative_ledger()->None:
    reset(); app.ACTIVE_TRADE=_partially_consumed_trade_for_exit()
    app.ACTIVE_TRADE.status='SELL_STATUS_UNKNOWN'
    app.ACTIVE_TRADE.exit_client_order_id='timeout_sell_AAA_901'
    market=sell_order('FILLED','5','55',702,orig='5')
    market['orderId']=901; market['clientOrderId']='timeout_sell_AAA_901'; market['side']='SELL'
    with patched(recover_submitted_sell_by_client_id=lambda *a,**k:market,
                 save_runtime_state_locked=lambda *a,**k:True,log_event=noop,
                 append_trade_journal=noop,_append_calibration_outcome=noop,
                 _start_post_sell_continuation_tracker_locked=noop,_start_post_loss_recovery_tracker_locked=noop,
                 register_closed_trade_outcome_locked=noop,
                 _apply_execution_accounting_to_history=lambda row,snap,order:(order,None)):
        app.resolve_uncertain_exit_sell_once()
    assert app.ACTIVE_TRADE.status=='IDLE'
    assert len(app.TRADE_HISTORY)==1
    assert Decimal(str(app.TRADE_HISTORY[0]['sell_qty']))==Decimal('10')


def test_monitor_prioritizes_uncertain_market_exit_before_old_limit_order()->None:
    reset(); app.ACTIVE_TRADE=_partially_consumed_trade_for_exit()
    app.ACTIVE_TRADE.status='SELL_STATUS_UNKNOWN'
    app.ACTIVE_TRADE.exit_client_order_id='timeout_sell_AAA_902'
    called={'resolve':0}
    def resolve(**_kwargs:Any)->bool: called['resolve']+=1; app.ACTIVE_TRADE.status='SELLING'; return True
    with patched(resolve_uncertain_exit_sell_once=resolve,
                 force_market_sell_after_timeout=lambda *a,**k:(_ for _ in ()).throw(AssertionError('old limit must not be processed first'))):
        app.monitor_active_trade_once()
    assert called['resolve']==1


def test_startup_prioritizes_uncertain_market_exit_before_old_limit_order()->None:
    reset(); app.STARTUP_RECONCILED=False; app.ACTIVE_TRADE=_partially_consumed_trade_for_exit()
    app.ACTIVE_TRADE.status='EXITING'
    app.ACTIVE_TRADE.exit_client_order_id='timeout_sell_AAA_903'
    called={'resolve':0}
    def resolve(**_kwargs:Any)->bool: called['resolve']+=1; app.ACTIVE_TRADE.status='SELLING'; return True
    with patched(AUTO_TRADING_ENABLED=True,resolve_uncertain_exit_sell_once=resolve,
                 query_order=lambda *a,**k:(_ for _ in ()).throw(AssertionError('old limit must not be queried first'))):
        app.reconcile_active_trade_on_startup()
    assert called['resolve']==1


def test_market_exit_submit_and_recovery_failure_persists_unknown_status()->None:
    reset(); app.ACTIVE_TRADE=_partially_consumed_trade_for_exit()
    current={'symbol':'AAAUSDC','orderId':303,'clientOrderId':'revsell_AAA_303','side':'SELL','status':'CANCELED','origQty':'5','executedQty':'0','cummulativeQuoteQty':'0','fills':[]}
    with patched(_user_data_order_snapshot=lambda *a,**k:None,query_order=lambda *a,**k:current,
                 _get_symbol_info=lambda s:{'status':'TRADING','quoteAsset':'USDC','isSpotTradingAllowed':True,'filters':[{'filterType':'LOT_SIZE','stepSize':'0.001','minQty':'0.001'}]},
                 get_asset_balance_detail=lambda a:(Decimal('5'),Decimal('0')),
                 get_market_snapshot=lambda s:{'bid':Decimal('10'),'price':Decimal('10'),'source':'test'},
                 place_spot_order=lambda **k:(_ for _ in ()).throw(app.BinanceAPIError(504, {'code':-1007,'msg':'submit timeout execution unknown'})),
                 recover_submitted_sell_by_client_id=lambda *a,**k:(_ for _ in ()).throw(RuntimeError('lookup_timeout')),
                 save_runtime_state_locked=lambda *a,**k:True,log_event=noop,record_perf_metric=noop):
        ok=app.exit_active_trade_with_market_sell('AAAUSDC',303,'test_uncertain')
    assert ok is True
    assert app.ACTIVE_TRADE.status=='SELL_STATUS_UNKNOWN'
    assert app.ACTIVE_TRADE.exit_client_order_id
    assert app.META['scan_paused'] is True


def test_startup_recovery_state_is_not_cleared_from_zero_balance_alone()->None:
    reset(); app.STARTUP_RECONCILED=False
    app.ACTIVE_TRADE=app.ActiveTrade(
        status='STATE_RECOVERY_REQUIRED',symbol='AAAUSDC',base_asset='AAA',
        quantity_reconciliation_required=True,execution_uncertainty_reason='startup_buy_missing_exchange_identity',
        error='manual reconciliation required',
    )
    with patched(AUTO_TRADING_ENABLED=True,get_asset_balance_detail=lambda a:(Decimal('0'),Decimal('0')),
                 save_runtime_state_locked=lambda *a,**k:True,log_event=noop):
        app.reconcile_active_trade_on_startup()
    assert app.ACTIVE_TRADE.status=='STATE_RECOVERY_REQUIRED'
    assert app.ACTIVE_TRADE.symbol=='AAAUSDC'
    assert app.META['scan_paused'] is True


def test_live_credentials_require_mandatory_execution_guardrails()->None:
    reset()
    with patched(
        LIVE_TRADING_REQUESTED=True, LIVE_TRADING_CONFIRMED=True,
        AUTO_TRADING_ENABLED=True, CREDENTIALS_READY=True,
        TEST_RUNTIME=False, VALIDATION_SANDBOX=False,
        PERSISTENCE_FAIL_CLOSED_ENABLED=False,
        EQUITY_DRAWDOWN_GUARD_ENABLED=False,
        EQUITY_FAIL_ON_UNRESOLVED_ASSETS=False,
        USER_DATA_STREAM_ENABLED=False, USER_DATA_STREAM_REQUIRE=False,
    ):
        try:
            app.assert_live_credentials_ready()
        except RuntimeError as exc:
            message=str(exc)
        else:
            raise AssertionError('live must be blocked when mandatory guardrails are disabled')
    assert 'BOTAFIN_PERSISTENCE_FAIL_CLOSED_ENABLED=1' in message
    assert 'BOTAFIN_EQUITY_DRAWDOWN_GUARD_ENABLED=1' in message
    assert 'BOTAFIN_EQUITY_FAIL_ON_UNRESOLVED_ASSETS=1' in message
    assert 'BOTAFIN_USER_DATA_STREAM_ENABLED=1' in message
    assert 'BOTAFIN_USER_DATA_STREAM_REQUIRE=1' in message


def test_live_credentials_accept_complete_guardrail_set()->None:
    reset()
    with patched(
        LIVE_TRADING_REQUESTED=True, LIVE_TRADING_CONFIRMED=True,
        AUTO_TRADING_ENABLED=True, CREDENTIALS_READY=True,
        TEST_RUNTIME=False, VALIDATION_SANDBOX=False,
        PERSISTENCE_FAIL_CLOSED_ENABLED=True,
        EQUITY_DRAWDOWN_GUARD_ENABLED=True,
        EQUITY_FAIL_ON_UNRESOLVED_ASSETS=True,
        USER_DATA_STREAM_ENABLED=True, USER_DATA_STREAM_REQUIRE=True,
        BINANCE_ACCOUNT_LOCK_ID="test-account",
    ):
        app.assert_live_credentials_ready()


def test_protective_sell_open_order_fallback_runs_after_client_lookup_error()->None:
    reset()
    recovered={
        'symbol':'AAAUSDC','orderId':777,'clientOrderId':'revsell_AAA_777',
        'side':'SELL','status':'NEW','origQty':'5','executedQty':'0',
        'cummulativeQuoteQty':'0','fills':[],
    }
    with patched(
        place_spot_order=lambda **k:(_ for _ in ()).throw(app.BinanceAPIError(504, {'code':-1007,'msg':'submit timeout execution unknown'})),
        recover_submitted_sell_by_client_id=lambda *a,**k:(_ for _ in ()).throw(RuntimeError('signed_lookup_failed')),
        find_open_sell_order_by_client_id=lambda *a,**k:recovered,
        log_event=noop,
    ):
        result=app._place_limit_sell_order('AAAUSDC','AAA',Decimal('5'),Decimal('11'),'revsell_AAA_777')
    assert result['orderId']==777
    assert result['status']=='NEW'


def test_market_exit_does_not_touch_exchange_after_persistence_failure()->None:
    reset(); app.ACTIVE_TRADE=_active_sell_trade()
    called={'query':0,'place':0}
    def query(*a:Any,**k:Any): called['query']+=1; raise AssertionError('exchange query must not run')
    def place(**k:Any): called['place']+=1; raise AssertionError('exchange order must not run')
    with patched(save_runtime_state_locked=lambda *a,**k:False,query_order=query,place_spot_order=place,log_event=noop):
        ok=app.exit_active_trade_with_market_sell('AAAUSDC',202,'persist_failure_test')
    assert ok is False
    assert called=={'query':0,'place':0}


def test_protective_sell_not_submitted_when_identity_cannot_be_persisted()->None:
    reset(); app.ACTIVE_TRADE=app.ActiveTrade(status='BUYING',symbol='AAAUSDC',base_asset='AAA',scan_symbol='AAAUSDT')
    called={'place':0}
    def save(reason:str='')->bool:
        return reason!='initial_protection_submit_started'
    def place(*a:Any,**k:Any): called['place']+=1; raise AssertionError('SELL must not be submitted')
    with patched(
        get_asset_balance_detail=lambda a:(Decimal('4.995'),Decimal('0')),
        _build_sell_plan=lambda *a,**k:(Decimal('4.995'),Decimal('10.12')),
        _place_limit_sell_order=place,save_runtime_state_locked=save,
        log_event=noop,record_perf_metric=noop,
    ):
        app.protect_position_after_buy_response('AAAUSDC','AAA',buy_order(status='CANCELED'))
    assert called['place']==0
    assert app.ACTIVE_TRADE.status=='STATE_RECOVERY_REQUIRED'
    assert app.ACTIVE_TRADE.sell_client_order_id.startswith('revsell_')
    assert app.META['scan_paused'] is True


def test_pre_submit_buying_status_alone_is_not_treated_as_exchange_inventory()->None:
    reset()
    candidate={'trade_symbol':'AAAUSDC','symbol':'AAA'}
    def fail_before_identity(_candidate:dict[str,Any])->None:
        app.ACTIVE_TRADE.status='BUYING'
        app.ACTIVE_TRADE.symbol='AAAUSDC'
        app.ACTIVE_TRADE.base_asset='AAA'
        raise RuntimeError('pre_submit_validation_failed')
    with patched(
        AUTO_TRADING_ENABLED=True,TRADING_RUNTIME_READY=True,EQUITY_DRAWDOWN_GUARD_ENABLED=False,
        active_trade_in_progress=lambda:False,trade_start_block_reason_locked=lambda:'',
        _pick_best_alert_candidate_locked=lambda **k:candidate,
        _place_buy_and_sell_for_candidate=fail_before_identity,
        save_runtime_state_locked=lambda *a,**k:True,log_event=noop,
    ):
        app.maybe_start_trade()
    assert app.ACTIVE_TRADE.status=='IDLE'
    assert app.ACTIVE_TRADE.symbol==''
    assert app.META['scan_paused'] is False


def _pending_replacement_trade()->Any:
    trade=_active_sell_trade()
    trade.pending_sell_client_order_id='revext_AAA_pending'
    trade.pending_replace_old_order_id=202
    trade.pending_exchange_started_ts=app.time.time()
    return trade


def test_pending_replacement_exact_new_order_is_recovered_without_duplicate()->None:
    reset(); app.ACTIVE_TRADE=_pending_replacement_trade()
    new_order={
        'symbol':'AAAUSDC','orderId':808,'clientOrderId':'revext_AAA_pending',
        'side':'SELL','status':'NEW','origQty':'10','executedQty':'0','price':'11.5',
    }
    with patched(
        _query_sell_by_client_id_once=lambda symbol,cid:new_order if cid=='revext_AAA_pending' else None,
        get_asset_balance_detail=lambda asset:(Decimal('0'),Decimal('10')),
        save_runtime_state_locked=lambda *a,**k:True,log_event=noop,
    ):
        assert app.resolve_pending_protection_identity_once() is True
    assert app.ACTIVE_TRADE.sell_order_id==808
    assert app.ACTIVE_TRADE.sell_client_order_id=='revext_AAA_pending'
    assert app.ACTIVE_TRADE.pending_sell_client_order_id==''
    assert app.ACTIVE_TRADE.status=='SELLING'


def test_pending_replacement_old_order_still_active_is_restored_safely()->None:
    reset(); app.ACTIVE_TRADE=_pending_replacement_trade()
    old={
        'symbol':'AAAUSDC','orderId':202,'clientOrderId':'revsell_AAA_old',
        'side':'SELL','status':'NEW','origQty':'10','executedQty':'0','price':'11',
    }
    with patched(
        _query_sell_by_client_id_once=lambda *a,**k:None,query_order=lambda *a,**k:old,
        get_asset_balance_detail=lambda asset:(Decimal('0'),Decimal('10')),
        save_runtime_state_locked=lambda *a,**k:True,log_event=noop,
    ):
        assert app.resolve_pending_protection_identity_once() is True
    assert app.ACTIVE_TRADE.sell_order_id==202
    assert app.ACTIVE_TRADE.sell_client_order_id=='revsell_AAA_old'
    assert app.ACTIVE_TRADE.pending_sell_client_order_id==''
    assert app.ACTIVE_TRADE.status=='SELLING'



def test_pending_replacement_old_order_inventory_mismatch_stays_fail_closed()->None:
    reset(); app.ACTIVE_TRADE=_pending_replacement_trade()
    old={
        'symbol':'AAAUSDC','orderId':202,'clientOrderId':'revsell_AAA_old',
        'side':'SELL','status':'NEW','origQty':'10','executedQty':'0','price':'11',
    }
    with patched(
        _query_sell_by_client_id_once=lambda *a,**k:None,query_order=lambda *a,**k:old,
        get_asset_balance_detail=lambda asset:(Decimal('0'),Decimal('5')),
        EXCHANGE_UNCERTAINTY_HOLD_SEC=30,save_runtime_state_locked=lambda *a,**k:True,log_event=noop,
    ):
        assert app.resolve_pending_protection_identity_once() is True
    assert app.ACTIVE_TRADE.status=='STATE_RECOVERY_REQUIRED'
    assert app.ACTIVE_TRADE.pending_sell_client_order_id=='revext_AAA_pending'
    assert app.ACTIVE_TRADE.sell_client_order_id!='revsell_AAA_old'


def test_pending_replacement_unresolved_remains_fail_closed_during_hold()->None:
    reset(); app.ACTIVE_TRADE=_pending_replacement_trade()
    with patched(
        _query_sell_by_client_id_once=lambda *a,**k:None,query_order=lambda *a,**k:{'status':'CANCELED','executedQty':'0'},
        EXCHANGE_UNCERTAINTY_HOLD_SEC=30,save_runtime_state_locked=lambda *a,**k:True,log_event=noop,
    ):
        assert app.resolve_pending_protection_identity_once() is True
    assert app.ACTIVE_TRADE.status=='STATE_RECOVERY_REQUIRED'
    assert app.ACTIVE_TRADE.pending_sell_client_order_id=='revext_AAA_pending'
    assert app.META['scan_paused'] is True


def test_pending_oco_orders_are_reconstructed_from_exact_client_ids()->None:
    reset(); app.ACTIVE_TRADE=_active_sell_trade()
    app.ACTIVE_TRADE.pending_replace_old_order_id=202
    app.ACTIVE_TRADE.pending_oco_list_client_order_id='oco_AAA_pending'
    app.ACTIVE_TRADE.pending_oco_target_client_order_id='ocotarget_AAA_pending'
    app.ACTIVE_TRADE.pending_oco_floor_client_order_id='ocofloor_AAA_pending'
    app.ACTIVE_TRADE.pending_exchange_started_ts=app.time.time()
    target={'symbol':'AAAUSDC','orderId':901,'orderListId':9901,'clientOrderId':'ocotarget_AAA_pending','side':'SELL','status':'NEW','origQty':'10','executedQty':'0','price':'12'}
    floor={'symbol':'AAAUSDC','orderId':902,'orderListId':9901,'clientOrderId':'ocofloor_AAA_pending','side':'SELL','status':'NEW','origQty':'10','executedQty':'0','price':'10.4','stopPrice':'10.5'}
    with patched(
        _query_sell_by_client_id_once=lambda symbol,cid:target if cid.startswith('ocotarget') else floor,
        get_asset_balance_detail=lambda asset:(Decimal('0'),Decimal('10')),
        save_runtime_state_locked=lambda *a,**k:True,log_event=noop,
    ):
        assert app.resolve_pending_protection_identity_once() is True
    assert app.ACTIVE_TRADE.runner_protection_mode=='OCO'
    assert app.ACTIVE_TRADE.oco_target_order_id==901
    assert app.ACTIVE_TRADE.oco_floor_order_id==902
    assert app.ACTIVE_TRADE.pending_oco_target_client_order_id==''
    assert app.ACTIVE_TRADE.status=='SELLING'


def test_cancel_replace_timeout_never_falls_through_to_second_order_when_pending_is_handled()->None:
    reset(); app.ACTIVE_TRADE=_active_sell_trade()
    calls={'cancel_replace':0,'cancel':0,'place':0}
    def cancel_replace(*a:Any,**k:Any): calls['cancel_replace']+=1; raise RuntimeError('response_lost')
    def resolve(*_a:Any,**_k:Any)->bool:
        app.ACTIVE_TRADE.sell_client_order_id=app.ACTIVE_TRADE.pending_sell_client_order_id
        app.ACTIVE_TRADE.status='SELLING'
        app._clear_pending_exchange_identity_locked()
        return True
    with patched(
        TARGET_REPLACE_USE_CANCEL_REPLACE=True,cancel_replace_limit_sell_order=cancel_replace,
        resolve_pending_protection_identity_once=resolve,
        cancel_order=lambda *a,**k:calls.__setitem__('cancel',calls['cancel']+1),
        _place_limit_sell_order=lambda *a,**k:calls.__setitem__('place',calls['place']+1),
        save_runtime_state_locked=lambda *a,**k:True,record_perf_metric=noop,log_event=noop,
    ):
        ok=app.replace_active_sell_order_target(
            'AAAUSDC','AAA',202,Decimal('10'),Decimal('11'),Decimal('11.5'),
            'revext','test_replace','extend',{},False,
        )
    assert ok is True
    assert calls=={'cancel_replace':1,'cancel':0,'place':0}


def test_cancel_then_new_timeout_does_not_submit_blind_fallback()->None:
    reset(); app.ACTIVE_TRADE=_active_sell_trade()
    calls={'place':0,'resolve':0}
    canceled={'symbol':'AAAUSDC','orderId':202,'clientOrderId':'revsell_AAA_old','side':'SELL','status':'CANCELED','origQty':'10','executedQty':'0','price':'11'}
    def place(*a:Any,**k:Any): calls['place']+=1; raise app.BinanceAPIError(504, {'code':-1007,'msg':'timeout'})
    def resolve(*_a:Any,**_k:Any)->bool:
        calls['resolve']+=1
        app.ACTIVE_TRADE.status='STATE_RECOVERY_REQUIRED'
        return True
    with patched(
        TARGET_REPLACE_USE_CANCEL_REPLACE=False,cancel_order=lambda *a,**k:canceled,query_order=lambda *a,**k:canceled,
        _place_limit_sell_order=place,resolve_pending_protection_identity_once=resolve,
        save_runtime_state_locked=lambda *a,**k:True,record_perf_metric=noop,log_event=noop,
    ):
        ok=app.replace_active_sell_order_target(
            'AAAUSDC','AAA',202,Decimal('10'),Decimal('11'),Decimal('11.5'),
            'revext','test_replace','extend',{},False,
        )
    assert ok is True
    assert calls=={'place':1,'resolve':1}
    assert app.ACTIVE_TRADE.status=='STATE_RECOVERY_REQUIRED'


def test_cached_preflight_never_masks_required_user_stream_failure()->None:
    reset()
    class FakeUserStream:
        def status(self)->dict[str,Any]:
            return {'started':True,'connected':False,'subscribed':False,'last_error':'disconnected'}
    with patched(
        AUTO_TRADING_ENABLED=True,TRADING_RUNTIME_READY=True,LIVE_PREFLIGHT_OK_TS=app.time.time(),
        LIVE_PREFLIGHT_CACHE_SEC=300,WEBSOCKET_ENABLED=False,WEBSOCKET_REQUIRE=False,
        USER_DATA_STREAM_ENABLED=True,USER_DATA_STREAM_REQUIRE=True,USER_DATA_STREAM=FakeUserStream(),
        wait_for_required_market_stream=lambda *a,**k:{},assert_live_credentials_ready=noop,
        sync_binance_time=noop,
        wait_for_required_user_data_stream=lambda *a,**k:(_ for _ in ()).throw(RuntimeError('User-data stream required but not healthy')),
        log_event=noop,
    ):
        try:
            app.preflight_live_trading_environment()
        except RuntimeError as exc:
            assert 'User-data stream required but not healthy' in str(exc)
        else:
            raise AssertionError('cached preflight must fail when required user stream is unhealthy')
        assert app.TRADING_RUNTIME_READY is False


def test_trade_start_rechecks_required_user_stream_immediately_before_candidate()->None:
    reset()
    class FakeUserStream:
        def status(self)->dict[str,Any]:
            return {'started':True,'connected':False,'subscribed':False,'last_error':'lost'}
    class FakeMarketStream:
        def status(self)->dict[str,Any]:
            return {'healthy':True,'started':True,'last_error':''}
    calls={'candidate':0}
    def pick(*a:Any,**k:Any)->Any:
        calls['candidate']+=1
        return {'symbol':'AAA'}
    with patched(
        AUTO_TRADING_ENABLED=True,PAPER_TRADING_ENABLED=False,TRADING_RUNTIME_READY=True,
        WEBSOCKET_ENABLED=False,WEBSOCKET_REQUIRE=False,USER_DATA_STREAM_ENABLED=True,USER_DATA_STREAM_REQUIRE=True,
        USER_DATA_STREAM=FakeUserStream(),MARKET_STREAM=FakeMarketStream(),
        _pick_best_alert_candidate_locked=pick,log_event=noop,
    ):
        app.maybe_start_trade()
        assert calls['candidate']==0
        assert app.TRADING_RUNTIME_READY is False
        assert app.META['trade_start_block_reason']=='required_execution_stream_unhealthy'


def test_live_preflight_persistence_failure_does_not_leave_runtime_ready()->None:
    reset()
    class HealthyUserStream:
        def status(self)->dict[str,Any]:
            return {'started':True,'connected':True,'subscribed':True,'last_error':''}
    account={'canTrade':True,'permissions':['SPOT'],'balances':[{'asset':'USDC','free':'100'}]}
    with patched(
        AUTO_TRADING_ENABLED=True,TRADING_RUNTIME_READY=False,LIVE_PREFLIGHT_OK_TS=0.0,
        WEBSOCKET_ENABLED=False,WEBSOCKET_REQUIRE=False,USER_DATA_STREAM_ENABLED=True,USER_DATA_STREAM_REQUIRE=True,
        USER_DATA_STREAM=HealthyUserStream(),wait_for_required_market_stream=lambda *a,**k:{},
        assert_live_credentials_ready=noop,sync_binance_time=noop,
        wait_for_required_user_data_stream=lambda *a,**k:HealthyUserStream().status(),
        get_account_info=lambda:account,save_runtime_state_locked=lambda *a,**k:False,
        log_event=noop,record_perf_metric=noop,
    ):
        try:
            app.preflight_live_trading_environment()
        except RuntimeError as exc:
            assert 'live_preflight_state_persistence_failed' in str(exc)
        else:
            raise AssertionError('preflight must fail when state cannot be persisted')
        assert app.TRADING_RUNTIME_READY is False
        assert app.META['trading_runtime_ready'] is False


def test_user_stream_subscription_error_forces_reconnect()->None:
    from user_data_stream import UserDataStreamManager
    class FakeWS:
        def __init__(self)->None: self.closed=0
        def close(self)->None: self.closed+=1
    ws=FakeWS()
    mgr=UserDataStreamManager(enabled=True,ws_api_url='wss://example',api_key='k',api_secret='s',log=noop)
    mgr._ws=ws
    mgr._connected=True
    mgr._subscribed=True
    mgr._on_message(json.dumps({'status':400,'error':{'code':-1021}}))
    assert ws.closed==1
    assert mgr.status()['subscribed'] is False
    assert mgr.status()['last_error']


def test_user_stream_stop_timeout_keeps_worker_visible_and_non_restartable()->None:
    from user_data_stream import UserDataStreamManager
    class FakeThread:
        def __init__(self)->None: self.joins=0
        def is_alive(self)->bool: return True
        def join(self,timeout:float=0.0)->None: self.joins+=1
    class FakeWS:
        def close(self)->None: return None
    mgr=UserDataStreamManager(enabled=True,ws_api_url='wss://example',api_key='k',api_secret='s',log=noop)
    worker=FakeThread()
    mgr._thread=worker  # type: ignore[assignment]
    mgr._ws=FakeWS()
    mgr._started=True
    mgr.stop(join_timeout=0)
    assert mgr.status()['started'] is True
    assert mgr._thread is worker
    assert 'join_timeout' in mgr.status()['last_error']


def test_market_stream_stop_timeout_keeps_worker_visible()->None:
    from market_stream import MarketStreamCache
    class FakeThread:
        def is_alive(self)->bool: return True
        def join(self,timeout:float=0.0)->None: return None
    class FakeWS:
        def close(self)->None: return None
    mgr=MarketStreamCache(enabled=True,base_url='wss://example',stale_sec=5,reconnect_sec=1,live_tape_enabled=False,live_depth_enabled=False,log=noop)
    worker=FakeThread()
    mgr._thread=worker  # type: ignore[assignment]
    mgr._ws=FakeWS()
    mgr._started=True
    mgr.stop(join_timeout=0)
    assert mgr.status()['started'] is True
    assert mgr._thread is worker
    assert 'join_timeout' in mgr.status()['last_error']


def test_paper_successful_save_clears_transient_recovery_on_disk()->None:
    from tekel_paper_engine import PaperEngine
    with tempfile.TemporaryDirectory() as td:
        root=Path(td)
        engine=PaperEngine(root/'paper.json',root/'paper.jsonl')
        engine.state_healthy=False
        engine.recovery_required=True
        engine.last_state_error='paper_state_save_failed:OSError:disk_was_full'
        engine._save()
        raw=json.loads((root/'paper.json').read_text())
        assert raw['state_healthy'] is True
        assert raw['recovery_required'] is False
        assert raw['last_state_error']==''
        restored=PaperEngine(root/'paper.json',root/'paper.jsonl')
        snap=restored.snapshot()
        assert snap['state_healthy'] is True
        assert snap['recovery_required'] is False
        assert snap['last_state_error']==''


def test_http_retry_aborts_immediately_when_shutdown_is_requested()->None:
    import threading
    class Response:
        status_code=429
        headers={'Retry-After':'60'}
        text='rate limited'
        def json(self)->dict[str,Any]: return {'retryAfter':60}
    class Session:
        def __init__(self)->None: self.calls=0
        def get(self,*a:Any,**k:Any)->Response:
            self.calls+=1
            return Response()
    event=threading.Event(); event.set()
    fake=Session()
    with patched(session=fake,SHUTDOWN_EVENT=event,record_perf_metric=noop,log_event=noop):
        try:
            app._request('GET','https://example.invalid',retries=3)
        except RuntimeError as exc:
            assert 'shutdown_requested_during_binance_retry' in str(exc)
        else:
            raise AssertionError('retry must abort when shutdown is armed')
    assert fake.calls==1


def test_coordinated_shutdown_can_retry_after_worker_join_timeout()->None:
    import threading
    class FlakyStream:
        def __init__(self,linger_once:bool)->None:
            self.linger_once=linger_once
            self.calls=0
            self.alive=True
        def stop(self,join_timeout:float=0.0)->None:
            self.calls+=1
            if not self.linger_once or self.calls>=2:
                self.alive=False
        def status(self)->dict[str,Any]:
            return {'started':self.alive}
    user=FlakyStream(True); market=FlakyStream(False)
    event=threading.Event()
    with patched(
        USER_DATA_STREAM=user,MARKET_STREAM=market,SCAN_THREAD=None,
        SHUTDOWN_EVENT=event,SHUTDOWN_COMPLETED=False,SHUTDOWN_IN_PROGRESS=False,
        persist_runtime_state=lambda *a,**k:True,LOG_QUEUE_LISTENER=None,log_event=noop,
    ):
        app.coordinated_shutdown('first_attempt')
        assert app.SHUTDOWN_COMPLETED is False
        assert app.SHUTDOWN_IN_PROGRESS is False
        assert event.is_set()
        app.coordinated_shutdown('second_attempt')
        assert app.SHUTDOWN_COMPLETED is True
        assert app.SHUTDOWN_IN_PROGRESS is False
        assert user.calls==2


def test_user_data_stream_wait_allows_async_subscription_to_become_healthy()->None:
    reset()
    class SequencedUserStream:
        def __init__(self)->None: self.calls=0
        def start(self)->None: return None
        def status(self)->dict[str,Any]:
            self.calls+=1
            if self.calls < 3:
                return {'enabled':True,'started':True,'connected':True,'subscribed':False,'last_error':''}
            return {'enabled':True,'started':True,'connected':True,'subscribed':True,'last_error':''}
    stream=SequencedUserStream()
    import threading
    event=threading.Event()
    with patched(
        AUTO_TRADING_ENABLED=True,USER_DATA_STREAM_ENABLED=True,USER_DATA_STREAM_REQUIRE=True,
        USER_DATA_STREAM_CONNECT_TIMEOUT_SEC=1.0,USER_DATA_STREAM=stream,SHUTDOWN_EVENT=event,
        start_user_data_stream=lambda:stream.start(),log_event=noop,
    ):
        out=app.wait_for_required_user_data_stream('test_async_subscribe')
    assert out['subscribed'] is True
    assert stream.calls>=3
    assert app.META['user_data_stream_live_gate_ok'] is True


def test_live_preflight_syncs_binance_time_before_user_stream_wait()->None:
    reset()
    calls:list[str]=[]
    account={'canTrade':True,'permissions':['SPOT'],'balances':[{'asset':'USDC','free':'100'}]}
    class HealthyUserStream:
        def status(self)->dict[str,Any]:
            return {'started':True,'connected':True,'subscribed':True,'last_error':''}
    def sync(*a:Any,**k:Any)->None: calls.append('sync')
    def wait_user(*a:Any,**k:Any)->dict[str,Any]:
        calls.append('user_wait')
        assert calls.index('sync') < calls.index('user_wait')
        return HealthyUserStream().status()
    with patched(
        AUTO_TRADING_ENABLED=True,TRADING_RUNTIME_READY=False,LIVE_PREFLIGHT_OK_TS=0.0,
        WEBSOCKET_ENABLED=False,WEBSOCKET_REQUIRE=False,USER_DATA_STREAM_ENABLED=True,USER_DATA_STREAM_REQUIRE=True,
        USER_DATA_STREAM=HealthyUserStream(),wait_for_required_market_stream=lambda *a,**k:{},
        assert_live_credentials_ready=noop,sync_binance_time=sync,wait_for_required_user_data_stream=wait_user,
        get_account_info=lambda:account,save_runtime_state_locked=lambda *a,**k:True,
        log_event=noop,record_perf_metric=noop,
    ):
        app.preflight_live_trading_environment()
    assert calls==['sync','user_wait']
    assert app.TRADING_RUNTIME_READY is True


def test_trade_mutation_5xx_is_not_blindly_retried()->None:
    import threading
    class Response:
        status_code=503
        headers={}
        text='service unavailable'
        def json(self)->dict[str,Any]: return {'code':-1007,'msg':'Timeout waiting for response from backend server.'}
    calls={'n':0}
    def request(*a:Any,**k:Any)->Response:
        calls['n']+=1
        return Response()
    event=threading.Event()
    with patched(
        BINANCE_API_KEY='k',BINANCE_API_SECRET='s',PRIVATE_REQUEST_RETRIES=3,
        BINANCE_TIME_SYNC_TS=1.0,BINANCE_TIME_OFFSET_MS=0,SHUTDOWN_EVENT=event,
        sync_binance_time=noop,_request=request,_signed_url=lambda path,params:'https://example.invalid',
        record_perf_metric=noop,log_event=noop,
    ):
        try:
            app.signed_request('POST','/api/v3/order',{'symbol':'AAAUSDC','newClientOrderId':'buy_unknown_1'})
        except app.BinanceAPIError as exc:
            assert exc.status_code==503
        else:
            raise AssertionError('ambiguous exchange mutation must surface without retry')
    assert calls['n']==1, calls


def test_signed_get_5xx_can_retry_safely()->None:
    import threading
    class Response:
        def __init__(self,status:int,payload:dict[str,Any])->None:
            self.status_code=status; self._payload=payload; self.headers={}; self.text=json.dumps(payload)
        def json(self)->dict[str,Any]: return self._payload
    replies=[Response(503,{'code':-1007,'msg':'unknown'}),Response(200,{'balances':[]})]
    calls={'n':0}
    def request(*a:Any,**k:Any)->Response:
        calls['n']+=1
        return replies.pop(0)
    event=threading.Event()
    with patched(
        BINANCE_API_KEY='k',BINANCE_API_SECRET='s',PRIVATE_REQUEST_RETRIES=3,
        BINANCE_TIME_SYNC_TS=1.0,BINANCE_TIME_OFFSET_MS=0,SHUTDOWN_EVENT=event,
        sync_binance_time=noop,_request=request,_signed_url=lambda path,params:'https://example.invalid',
        _retry_after_seconds=lambda *a,**k:0.0,record_perf_metric=noop,log_event=noop,
    ):
        out=app.signed_request('GET','/api/v3/account',{})
    assert out=={'balances':[]}
    assert calls['n']==2, calls


def test_unrelated_open_sell_is_not_attached_as_protection()->None:
    unrelated={'symbol':'AAAUSDC','side':'SELL','orderId':77,'clientOrderId':'manual_77',
               'origQty':'2','executedQty':'0','status':'NEW','price':'11'}
    with patched(get_open_orders=lambda symbol=None:[unrelated],log_event=noop):
        assert app.find_any_open_sell_order_for_position('AAAUSDC',Decimal('10')) is None
        assert app.find_open_bot_sell_order('AAAUSDC','AAA',Decimal('10')) is None


def test_partially_filled_open_sell_matches_remaining_inventory()->None:
    partial={'symbol':'AAAUSDC','side':'SELL','orderId':78,'clientOrderId':'revsell_AAA_78',
             'origQty':'10','executedQty':'5','status':'PARTIALLY_FILLED','price':'11'}
    with patched(get_open_orders=lambda symbol=None:[partial],log_event=noop):
        found=app.find_any_open_sell_order_for_position('AAAUSDC',Decimal('5'))
        assert found is partial
        found_bot=app.find_open_bot_sell_order('AAAUSDC','AAA',Decimal('5'))
        assert found_bot is partial


def test_startup_non_bot_open_sell_enters_manual_reconcile_lock()->None:
    reset()
    manual={'symbol':'AAAUSDC','side':'SELL','orderId':79,'clientOrderId':'manual_sell_79',
            'origQty':'10','executedQty':'2','status':'PARTIALLY_FILLED','price':'11'}
    with patched(
        LIVE_POSITION_RECOVERY_ENABLED=True,
        _recover_open_oco_trade_from_orders=lambda orders:False,
        save_runtime_state_locked=lambda *a,**k:True,log_event=noop,
    ):
        handled=app._recover_live_position_from_account_balances('test_manual',open_orders=[manual])
    assert handled is True
    assert app.ACTIVE_TRADE.status=='AWAITING_MANUAL_RECONCILE'
    assert app.STATE_RECOVERY_REQUIRED is True
    assert app.META['scan_paused'] is True
    assert Decimal(str(app.ACTIVE_TRADE.residual_base_qty))==Decimal('8')


def test_startup_multiple_bot_sells_fail_closed_as_ambiguous()->None:
    reset()
    orders=[
        {'symbol':'AAAUSDC','side':'SELL','orderId':80,'clientOrderId':'revsell_AAA_80','origQty':'5','executedQty':'0','status':'NEW','price':'11'},
        {'symbol':'AAAUSDC','side':'SELL','orderId':81,'clientOrderId':'runner_AAA_81','origQty':'5','executedQty':'0','status':'NEW','price':'12'},
    ]
    with patched(
        LIVE_POSITION_RECOVERY_ENABLED=True,
        _recover_open_oco_trade_from_orders=lambda rows:False,
        save_runtime_state_locked=lambda *a,**k:True,log_event=noop,
    ):
        handled=app._recover_live_position_from_account_balances('test_multiple',open_orders=orders)
    assert handled is True
    assert app.ACTIVE_TRADE.status=='STATE_RECOVERY_REQUIRED'
    assert app.STATE_RECOVERY_REQUIRED is True
    assert app.META['scan_paused'] is True


def test_matching_manual_sell_is_observed_without_bot_ownership()->None:
    reset()
    app.ACTIVE_TRADE=app.ActiveTrade(
        status='POSITION_UNPROTECTED',symbol='AAAUSDC',base_asset='AAA',scan_symbol='AAAUSDT',
        buy_price=10,buy_qty=10,available_base_qty=10,residual_base_qty=10,
    )
    manual={'symbol':'AAAUSDC','side':'SELL','orderId':82,'clientOrderId':'manual_sell_82',
            'origQty':'10','executedQty':'0','status':'NEW','price':'11'}
    with patched(
        find_open_bot_sell_order=lambda *a,**k:None,
        find_any_open_sell_order_for_position=lambda *a,**k:manual,
        save_runtime_state_locked=lambda *a,**k:True,log_event=noop,
    ):
        app.retry_protect_unprotected_position_once()
    assert app.ACTIVE_TRADE.status=='AWAITING_MANUAL_RECONCILE'
    assert app.ACTIVE_TRADE.sell_order_id is None
    assert app.ACTIVE_TRADE.sell_client_order_id==''
    assert app.META['scan_paused'] is True


def test_startup_single_bot_sell_with_extra_inventory_fails_closed()->None:
    reset()
    order={'symbol':'AAAUSDC','side':'SELL','orderId':83,'clientOrderId':'revsell_AAA_83',
           'origQty':'5','executedQty':'0','status':'NEW','price':'11'}
    account={'balances':[{'asset':'AAA','free':'5','locked':'5'}]}
    with patched(
        LIVE_POSITION_RECOVERY_ENABLED=True,
        _recover_open_oco_trade_from_orders=lambda rows:False,
        get_account_info=lambda:account,
        save_runtime_state_locked=lambda *a,**k:True,log_event=noop,
    ):
        handled=app._recover_live_position_from_account_balances('test_extra_inventory',open_orders=[order])
    assert handled is True
    assert app.ACTIVE_TRADE.status=='STATE_RECOVERY_REQUIRED'
    assert app.STATE_RECOVERY_REQUIRED is True
    assert app.META['scan_paused'] is True


def test_startup_single_bot_sell_requires_account_quantity_match_before_adoption()->None:
    reset()
    order={'symbol':'AAAUSDC','side':'SELL','orderId':84,'clientOrderId':'revsell_AAA_1700000000',
           'origQty':'5','executedQty':'0','status':'NEW','price':'11'}
    account={'balances':[{'asset':'AAA','free':'0','locked':'5'}]}
    with patched(
        LIVE_POSITION_RECOVERY_ENABLED=True,
        _recover_open_oco_trade_from_orders=lambda rows:False,
        get_account_info=lambda:account,get_ticker_price_decimal=lambda symbol:Decimal('10'),
        save_runtime_state_locked=lambda *a,**k:True,log_event=noop,
    ):
        handled=app._recover_live_position_from_account_balances('test_matching_inventory',open_orders=[order])
    assert handled is True
    assert app.ACTIVE_TRADE.status=='SELLING'
    assert app.STATE_RECOVERY_REQUIRED is False
    assert Decimal(str(app.ACTIVE_TRADE.buy_qty))==Decimal('5')
    assert app.ACTIVE_TRADE.sell_order_id==84


def _oco_orders(qty:str='5')->list[dict[str,Any]]:
    return [
        {'symbol':'AAAUSDC','side':'SELL','orderId':90,'orderListId':900,'clientOrderId':'ocotarget_AAA_1700000000',
         'origQty':qty,'executedQty':'0','status':'NEW','price':'11','stopPrice':'0'},
        {'symbol':'AAAUSDC','side':'SELL','orderId':91,'orderListId':900,'clientOrderId':'ocofloor_AAA_1700000000',
         'origQty':qty,'executedQty':'0','status':'NEW','price':'10.4','stopPrice':'10.5'},
    ]


def test_startup_incomplete_oco_fails_closed()->None:
    reset()
    rows=_oco_orders()[:1]
    with patched(save_runtime_state_locked=lambda *a,**k:True,log_event=noop):
        handled=app._recover_open_oco_trade_from_orders(rows)
    assert handled is True
    assert app.ACTIVE_TRADE.status=='STATE_RECOVERY_REQUIRED'
    assert app.STATE_RECOVERY_REQUIRED is True


def test_startup_oco_inventory_mismatch_fails_closed()->None:
    reset(); rows=_oco_orders('5')
    with patched(
        get_account_info=lambda:{'balances':[{'asset':'AAA','free':'5','locked':'5'}]},
        query_order=lambda *a,**k:(_ for _ in ()).throw(RuntimeError('buy lookup unavailable')),
        save_runtime_state_locked=lambda *a,**k:True,log_event=noop,
    ):
        handled=app._recover_open_oco_trade_from_orders(rows)
    assert handled is True
    assert app.ACTIVE_TRADE.status=='STATE_RECOVERY_REQUIRED'
    assert app.STATE_RECOVERY_REQUIRED is True


def test_startup_complete_oco_requires_matching_account_inventory()->None:
    reset(); rows=_oco_orders('5')
    with patched(
        get_account_info=lambda:{'balances':[{'asset':'AAA','free':'0','locked':'5'}]},
        query_order=lambda *a,**k:(_ for _ in ()).throw(RuntimeError('buy lookup unavailable')),
        save_runtime_state_locked=lambda *a,**k:True,log_event=noop,
    ):
        handled=app._recover_open_oco_trade_from_orders(rows)
    assert handled is True
    assert app.ACTIVE_TRADE.status=='SELLING'
    assert app.STATE_RECOVERY_REQUIRED is False
    assert app.ACTIVE_TRADE.runner_protection_mode=='OCO'
    assert Decimal(str(app.ACTIVE_TRADE.protected_qty))==Decimal('5')
    assert app.ACTIVE_TRADE.oco_target_order_id==90
    assert app.ACTIVE_TRADE.oco_floor_order_id==91


def test_matching_bot_sell_with_extra_open_sell_is_ambiguous()->None:
    rows=[
        {'symbol':'AAAUSDC','side':'SELL','orderId':85,'clientOrderId':'revsell_AAA_85','origQty':'5','executedQty':'0','status':'NEW','price':'11'},
        {'symbol':'AAAUSDC','side':'SELL','orderId':86,'clientOrderId':'manual_extra_86','origQty':'1','executedQty':'0','status':'NEW','price':'12'},
    ]
    with patched(get_open_orders=lambda symbol=None:rows,log_event=noop):
        assert app.find_open_bot_sell_order('AAAUSDC','AAA',Decimal('5')) is None
        assert app.find_any_open_sell_order_for_position('AAAUSDC',Decimal('5')) is None


def test_retry_after_parser_preserves_long_ban_and_epoch_units()->None:
    class R:
        def __init__(self, headers:dict[str,str]|None=None)->None: self.headers=headers or {}
    with patch.object(app.time,'time',lambda:1_700_000_000.0), patched(RATE_LIMIT_MAX_COOLDOWN_SEC=259200):
        assert app._retry_after_seconds(cast(Any, R({'Retry-After':'259200'})),{},1)==259200
        epoch_sec=1_700_000_120
        assert 119.9 <= app._retry_after_seconds(cast(Any, R()),{'retryAfter':epoch_sec},1) <= 120.1
        epoch_ms=1_700_000_180_000
        assert 179.9 <= app._retry_after_seconds(cast(Any, R()),{'retryAfter':epoch_ms},1) <= 180.1


def test_http_418_arms_global_cooldown_and_blocks_all_followup_network()->None:
    reset()
    class Response:
        status_code=418
        headers={'Retry-After':'7200'}
        text='banned'
        def json(self)->dict[str,Any]: return {'code':-1003,'msg':'IP banned'}
    class Session:
        def __init__(self)->None: self.calls=0
        def get(self,*a:Any,**k:Any)->Response:
            self.calls+=1; return Response()
    fake=Session()
    with patched(session=fake,SHUTDOWN_EVENT=types.SimpleNamespace(is_set=lambda:False,wait=lambda sec:False),
                 save_runtime_state_locked=lambda *a,**k:True,record_perf_metric=noop,log_event=noop):
        first=app._request('GET','https://example.invalid/api/v3/account',retries=3)
        assert first.status_code==418
        assert fake.calls==1
        assert app._rate_limit_cooldown_remaining_sec()>7100
        try:
            app._request('GET','https://example.invalid/api/v3/time',retries=3)
        except app.BinanceRateLimitCooldownError as exc:
            assert exc.remaining_sec>7100
        else:
            raise AssertionError('global rate-limit cooldown must block the second network call')
        assert fake.calls==1
    reset()


def test_rate_limit_cooldown_blocks_trade_start_gate()->None:
    reset()
    app.BINANCE_RATE_LIMIT_COOLDOWN_UNTIL_TS=app.time.time()+60
    app.BINANCE_RATE_LIMIT_COOLDOWN_REASON='http_429:test'
    with app.STATE_LOCK:
        assert app.trade_start_block_reason_locked()=='binance_rate_limit_cooldown_active'
    reset()


def test_partial_buy_persistence_failure_aborts_before_poll_or_cancel()->None:
    reset(); app.ACTIVE_TRADE=app.ActiveTrade(status='BUYING',symbol='AAAUSDC',base_asset='AAA',scan_symbol='AAAUSDT')
    calls={'followup':0}
    def fail_save(reason:str='')->bool:
        app.STATE_PERSISTENCE_HEALTHY=False; app.STATE_RECOVERY_REQUIRED=True
        return False
    def forbidden(*a:Any,**k:Any)->Any:
        calls['followup']+=1
        raise AssertionError('no exchange follow-up is allowed after partial BUY persistence failure')
    with patched(save_runtime_state_locked=fail_save,query_order=forbidden,_buy_timeout_cancel_and_reconcile=forbidden,log_event=noop):
        try:
            app.protect_position_after_buy_response('AAAUSDC','AAA',buy_order())
        except RuntimeError as exc:
            assert 'state_persistence_required_before_exchange_action' in str(exc)
        else:
            raise AssertionError('partial BUY must abort when durable state cannot be written')
    assert calls['followup']==0
    assert app.STATE_RECOVERY_REQUIRED is True


def test_terminal_buy_persistence_failure_aborts_before_balance_and_protection()->None:
    reset(); app.ACTIVE_TRADE=app.ActiveTrade(status='BUYING',symbol='AAAUSDC',base_asset='AAA',scan_symbol='AAAUSDT')
    order=buy_order(status='FILLED')
    accounting=app.summarize_order(order,side='BUY',base_asset='AAA',quote_asset='USDC',price_resolver=lambda *a:(Decimal('0'),'test'))
    calls={'balance':0,'sell':0}
    def selective_save(reason:str='')->bool:
        if reason=='buy_filled_recorded_before_sell_plan':
            app.STATE_PERSISTENCE_HEALTHY=False; app.STATE_RECOVERY_REQUIRED=True
            return False
        return True
    def balance(*a:Any,**k:Any)->Any:
        calls['balance']+=1; raise AssertionError('balance query must not run after persistence failure')
    def sell(*a:Any,**k:Any)->Any:
        calls['sell']+=1; raise AssertionError('protective SELL must not run after persistence failure')
    with patched(save_runtime_state_locked=selective_save,_summarize_binance_order=lambda *a,**k:(order,accounting),
                 get_asset_balance_detail=balance,_place_limit_sell_order=sell,log_event=noop):
        try:
            app.protect_position_after_buy_response('AAAUSDC','AAA',order)
        except RuntimeError as exc:
            assert 'buy_filled_recorded_before_sell_plan' in str(exc)
        else:
            raise AssertionError('terminal BUY flow must abort before balance/protection')
    assert calls=={'balance':0,'sell':0}
    assert app.STATE_RECOVERY_REQUIRED is True


def test_maybe_start_trade_persistence_failure_stays_recovery_not_unprotected()->None:
    reset()
    def fail_flow(candidate:dict[str,Any])->None:
        app.ACTIVE_TRADE.buy_client_order_id='reserved_but_not_submitted'
        app.STATE_PERSISTENCE_HEALTHY=False
        app.STATE_RECOVERY_REQUIRED=True
        raise RuntimeError('state_persistence_required_before_exchange_action:buy_client_id_reserved_before_submit')
    with patched(AUTO_TRADING_ENABLED=True,TRADING_RUNTIME_READY=True,WEBSOCKET_ENABLED=False,USER_DATA_STREAM_REQUIRE=False,
                 EQUITY_DRAWDOWN_GUARD_ENABLED=False,_pick_best_alert_candidate_locked=lambda **k:{'symbol':'AAA','trade_symbol':'AAAUSDC'},
                 _place_buy_and_sell_for_candidate=fail_flow,log_event=noop):
        app.maybe_start_trade()
    assert app.ACTIVE_TRADE.status=='STATE_RECOVERY_REQUIRED'
    assert app.ACTIVE_TRADE.status!='POSITION_UNPROTECTED'
    assert app.META['scan_paused'] is True


def test_rate_limit_cooldown_roundtrips_runtime_state()->None:
    reset()
    with tempfile.TemporaryDirectory() as td:
        root=Path(td); state=root/'state.json'; tmp=root/'state.tmp'; legacy=root/'legacy.json'
        fake_usage=types.SimpleNamespace(total=10_000_000_000,used=1,free=9_000_000_000)
        app.BINANCE_RATE_LIMIT_COOLDOWN_UNTIL_TS=app.time.time()+600
        app.BINANCE_RATE_LIMIT_COOLDOWN_REASON='http_429:roundtrip'
        with patched(STATE_FILE=state,STATE_TMP_FILE=tmp,LEGACY_STATE_FILE=legacy,LOG_DIR=root,log_event=noop), patch.object(app.shutil,'disk_usage',lambda p:fake_usage):
            with app.STATE_LOCK: assert app.save_runtime_state_locked('rate_limit_roundtrip') is True
            app.BINANCE_RATE_LIMIT_COOLDOWN_UNTIL_TS=0.0; app.BINANCE_RATE_LIMIT_COOLDOWN_REASON=''
            app.load_runtime_state_from_disk()
        assert app.BINANCE_RATE_LIMIT_COOLDOWN_UNTIL_TS>app.time.time()+590
        assert app.BINANCE_RATE_LIMIT_COOLDOWN_REASON=='http_429:roundtrip'
    reset()


def test_market_exit_pre_cancel_snapshot_persistence_failure_blocks_cancel()->None:
    reset(); app.ACTIVE_TRADE=_active_sell_trade(); app.ACTIVE_TRADE.sell_client_order_id='revsell_AAA_202'
    calls={'cancel':0,'market':0}
    q=sell_order('NEW','0','0',301); q['clientOrderId']='revsell_AAA_202'; q['origQty']='10'; q['fills']=[]
    def selective_save(reason:str='')->bool:
        if reason.startswith('market_exit_pre_cancel_sell_snapshot:'):
            app.STATE_PERSISTENCE_HEALTHY=False; app.STATE_RECOVERY_REQUIRED=True
            return False
        return True
    def cancel(*a:Any,**k:Any)->Any:
        calls['cancel']+=1; raise AssertionError('cancel must not run after persistence failure')
    def market(*a:Any,**k:Any)->Any:
        calls['market']+=1; raise AssertionError('market SELL must not run after persistence failure')
    with patched(save_runtime_state_locked=selective_save,_user_data_order_snapshot=lambda *a,**k:None,
                 query_order=lambda *a,**k:q,cancel_order=cancel,place_spot_order=market,log_event=noop):
        ok=app.exit_active_trade_with_market_sell('AAAUSDC',202,'test_persist_barrier')
    assert ok is False
    assert calls=={'cancel':0,'market':0}
    assert app.STATE_RECOVERY_REQUIRED is True


def test_timeout_pre_cancel_snapshot_persistence_failure_blocks_cancel()->None:
    reset(); app.ACTIVE_TRADE=_active_sell_trade(); app.ACTIVE_TRADE.sell_client_order_id='revsell_AAA_202'; app.ACTIVE_TRADE.buy_ts=1.0
    app.ACTIVE_TRADE.adaptive_hold_updated_ts=time.time()
    app.ACTIVE_TRADE.adaptive_hold_recommended_horizon_sec=1.0
    app.ACTIVE_TRADE.adaptive_hold_profile_json=json.dumps({
        'action':'exit','state':'EXIT','recommended_horizon_sec':1.0,
        'exit_reason_codes':['absolute_adaptive_hold_horizon_expired'],
    })
    calls={'cancel':0,'market':0}
    q=sell_order('NEW','0','0',302); q['clientOrderId']='revsell_AAA_202'; q['origQty']='10'; q['fills']=[]
    def selective_save(reason:str='')->bool:
        if reason.startswith('market_exit_pre_cancel_sell_snapshot:adaptive_hold_timeout_market_exit'):
            app.STATE_PERSISTENCE_HEALTHY=False; app.STATE_RECOVERY_REQUIRED=True
            return False
        return True
    def cancel(*a:Any,**k:Any)->Any:
        calls['cancel']+=1; raise AssertionError('timeout cancel must not run after persistence failure')
    def market(*a:Any,**k:Any)->Any:
        calls['market']+=1; raise AssertionError('timeout market SELL must not run after persistence failure')
    with patched(MAX_HOLD_SEC=1,save_runtime_state_locked=selective_save,query_order=lambda *a,**k:q,
                 cancel_order=cancel,place_spot_order=market,log_event=noop):
        app.force_market_sell_after_timeout('AAAUSDC',202)
    assert calls=={'cancel':0,'market':0}
    assert app.STATE_RECOVERY_REQUIRED is True


def test_pending_oco_single_leg_never_clears_recovery()->None:
    reset(); app.ACTIVE_TRADE=_active_sell_trade()
    app.ACTIVE_TRADE.pending_replace_old_order_id=202
    app.ACTIVE_TRADE.pending_oco_list_client_order_id='oco_AAA_pending'
    app.ACTIVE_TRADE.pending_oco_target_client_order_id='ocotarget_AAA_pending'
    app.ACTIVE_TRADE.pending_oco_floor_client_order_id='ocofloor_AAA_pending'
    app.ACTIVE_TRADE.pending_exchange_started_ts=app.time.time()
    target={'symbol':'AAAUSDC','orderId':911,'orderListId':9911,'clientOrderId':'ocotarget_AAA_pending','side':'SELL','status':'NEW','origQty':'10','executedQty':'0','price':'12'}
    old={'symbol':'AAAUSDC','orderId':202,'clientOrderId':'revsell_AAA_old','side':'SELL','status':'CANCELED','origQty':'10','executedQty':'0','price':'11'}
    with patched(
        _query_sell_by_client_id_once=lambda symbol,cid:target if cid.startswith('ocotarget') else None,
        query_order=lambda *a,**k:old,EXCHANGE_UNCERTAINTY_HOLD_SEC=30,
        save_runtime_state_locked=lambda *a,**k:True,log_event=noop,
    ):
        assert app.resolve_pending_protection_identity_once() is True
    assert app.ACTIVE_TRADE.status=='STATE_RECOVERY_REQUIRED'
    assert app.ACTIVE_TRADE.pending_oco_target_client_order_id=='ocotarget_AAA_pending'
    assert app.ACTIVE_TRADE.pending_oco_floor_client_order_id=='ocofloor_AAA_pending'
    assert app.ACTIVE_TRADE.runner_protection_mode!='OCO'


def test_pending_oco_order_list_mismatch_stays_fail_closed()->None:
    reset(); app.ACTIVE_TRADE=_active_sell_trade()
    app.ACTIVE_TRADE.pending_replace_old_order_id=202
    app.ACTIVE_TRADE.pending_oco_list_client_order_id='oco_AAA_pending'
    app.ACTIVE_TRADE.pending_oco_target_client_order_id='ocotarget_AAA_pending'
    app.ACTIVE_TRADE.pending_oco_floor_client_order_id='ocofloor_AAA_pending'
    app.ACTIVE_TRADE.pending_exchange_started_ts=app.time.time()
    target={'symbol':'AAAUSDC','orderId':921,'orderListId':9921,'clientOrderId':'ocotarget_AAA_pending','side':'SELL','status':'NEW','origQty':'10','executedQty':'0','price':'12'}
    floor={'symbol':'AAAUSDC','orderId':922,'orderListId':9922,'clientOrderId':'ocofloor_AAA_pending','side':'SELL','status':'NEW','origQty':'10','executedQty':'0','price':'10.4','stopPrice':'10.5'}
    old={'symbol':'AAAUSDC','orderId':202,'clientOrderId':'revsell_AAA_old','side':'SELL','status':'CANCELED','origQty':'10','executedQty':'0','price':'11'}
    with patched(
        _query_sell_by_client_id_once=lambda symbol,cid:target if cid.startswith('ocotarget') else floor,
        query_order=lambda *a,**k:old,EXCHANGE_UNCERTAINTY_HOLD_SEC=30,
        save_runtime_state_locked=lambda *a,**k:True,log_event=noop,
    ):
        assert app.resolve_pending_protection_identity_once() is True
    assert app.ACTIVE_TRADE.status=='STATE_RECOVERY_REQUIRED'
    assert app.ACTIVE_TRADE.pending_oco_target_client_order_id!=''
    assert app.ACTIVE_TRADE.runner_protection_mode!='OCO'


def test_pending_oco_inventory_mismatch_stays_fail_closed()->None:
    reset(); app.ACTIVE_TRADE=_active_sell_trade()
    app.ACTIVE_TRADE.pending_replace_old_order_id=202
    app.ACTIVE_TRADE.pending_oco_list_client_order_id='oco_AAA_pending'
    app.ACTIVE_TRADE.pending_oco_target_client_order_id='ocotarget_AAA_pending'
    app.ACTIVE_TRADE.pending_oco_floor_client_order_id='ocofloor_AAA_pending'
    app.ACTIVE_TRADE.pending_exchange_started_ts=app.time.time()
    target={'symbol':'AAAUSDC','orderId':931,'orderListId':9931,'clientOrderId':'ocotarget_AAA_pending','side':'SELL','status':'NEW','origQty':'10','executedQty':'0','price':'12'}
    floor={'symbol':'AAAUSDC','orderId':932,'orderListId':9931,'clientOrderId':'ocofloor_AAA_pending','side':'SELL','status':'NEW','origQty':'10','executedQty':'0','price':'10.4','stopPrice':'10.5'}
    old={'symbol':'AAAUSDC','orderId':202,'clientOrderId':'revsell_AAA_old','side':'SELL','status':'CANCELED','origQty':'10','executedQty':'0','price':'11'}
    with patched(
        _query_sell_by_client_id_once=lambda symbol,cid:target if cid.startswith('ocotarget') else floor,
        get_asset_balance_detail=lambda asset:(Decimal('5'),Decimal('10')),
        query_order=lambda *a,**k:old,EXCHANGE_UNCERTAINTY_HOLD_SEC=30,
        save_runtime_state_locked=lambda *a,**k:True,log_event=noop,
    ):
        assert app.resolve_pending_protection_identity_once() is True
    assert app.ACTIVE_TRADE.status=='STATE_RECOVERY_REQUIRED'
    assert app.ACTIVE_TRADE.pending_oco_floor_client_order_id!=''
    assert app.ACTIVE_TRADE.runner_protection_mode!='OCO'


def test_pending_replacement_quantity_mismatch_never_clears_recovery()->None:
    reset(); app.ACTIVE_TRADE=_pending_replacement_trade()
    wrong={'symbol':'AAAUSDC','orderId':809,'clientOrderId':'revext_AAA_pending',
           'side':'SELL','status':'NEW','origQty':'5','executedQty':'0','price':'11.5'}
    old={'symbol':'AAAUSDC','orderId':202,'clientOrderId':'revsell_AAA_old',
         'side':'SELL','status':'CANCELED','origQty':'10','executedQty':'0','price':'11'}
    with patched(
        _query_sell_by_client_id_once=lambda symbol,cid:wrong,query_order=lambda *a,**k:old,
        get_asset_balance_detail=lambda asset:(Decimal('0'),Decimal('10')),
        EXCHANGE_UNCERTAINTY_HOLD_SEC=30,save_runtime_state_locked=lambda *a,**k:True,log_event=noop,
    ):
        assert app.resolve_pending_protection_identity_once() is True
    assert app.ACTIVE_TRADE.status=='STATE_RECOVERY_REQUIRED'
    assert app.ACTIVE_TRADE.pending_sell_client_order_id=='revext_AAA_pending'
    assert app.ACTIVE_TRADE.sell_order_id==202





def test_health_and_state_expose_rate_limit_cooldown()->None:
    reset()
    app.BINANCE_RATE_LIMIT_COOLDOWN_UNTIL_TS=app.time.time()+90
    app.BINANCE_RATE_LIMIT_COOLDOWN_REASON='api_429:test'
    health=endpoint_json(app, '/api/health')
    state=endpoint_json(app, '/api/state')
    assert health['binance_rate_limit_cooldown_remaining_sec']>=85
    assert health['binance_rate_limit_cooldown_reason']=='api_429:test'
    assert state['meta']['binance_rate_limit_cooldown_remaining_sec']>=85
    assert state['meta']['binance_rate_limit_cooldown_reason']=='api_429:test'


def test_user_data_stream_rate_limit_response_arms_shared_cooldown()->None:
    from user_data_stream import UserDataStreamManager
    callbacks=[]
    class WS:
        def __init__(self): self.closed=False
        def close(self): self.closed=True
    ws=WS()
    mgr=UserDataStreamManager(
        enabled=True,ws_api_url='wss://example',api_key='k',api_secret='s',
        rate_limit_callback=lambda status,wait,source:callbacks.append((status,wait,source)),
        rate_limit_429_fallback_sec=5,rate_limit_max_cooldown_sec=3600,log=noop,
    )
    mgr._ws=ws
    retry_after_ms=int((app.time.time()+60)*1000)
    mgr._on_message(json.dumps({'status':429,'retryAfter':retry_after_ms,'error':{'code':-1003}}))
    status=mgr.status()
    assert ws.closed is True
    assert callbacks and callbacks[0][0]==429
    assert callbacks[0][1]>=55
    assert callbacks[0][2]=='user_data_stream_ws_api'
    assert status['rate_limit_cooldown_remaining_sec']>=55


def test_user_data_stream_obeys_external_process_cooldown()->None:
    from user_data_stream import UserDataStreamManager
    until=app.time.time()+120
    mgr=UserDataStreamManager(
        enabled=True,ws_api_url='wss://example',api_key='k',api_secret='s',
        cooldown_until_provider=lambda:until,log=noop,
    )
    assert mgr._cooldown_remaining()>=115
    assert mgr.status()['rate_limit_cooldown_remaining_sec']>=115



def test_user_data_stream_callback_updates_persistent_app_cooldown()->None:
    reset()
    callback=app.USER_DATA_STREAM._rate_limit_callback
    assert callback is not None
    with patched(save_runtime_state_locked=lambda *a,**k:True,log_event=noop):
        callback(429,60.0,'user_data_stream_ws_api')
    assert app.BINANCE_RATE_LIMIT_COOLDOWN_UNTIL_TS>=app.time.time()+55
    assert app.BINANCE_RATE_LIMIT_COOLDOWN_REASON=='api_429:user_data_stream_ws_api'
    assert app.META['trade_start_block_reason']=='binance_rate_limit_cooldown_active'


def test_expired_rate_limit_cooldown_clears_runtime_metadata()->None:
    reset()
    app.BINANCE_RATE_LIMIT_COOLDOWN_UNTIL_TS=app.time.time()-1
    app.BINANCE_RATE_LIMIT_COOLDOWN_REASON='http_418:test'
    app.META['binance_rate_limit_cooldown_until_ts']=app.BINANCE_RATE_LIMIT_COOLDOWN_UNTIL_TS
    app.META['binance_rate_limit_cooldown_reason']=app.BINANCE_RATE_LIMIT_COOLDOWN_REASON
    app.META['trade_start_block_reason']='binance_rate_limit_cooldown_active'
    app._raise_if_binance_rate_limit_cooldown_active()
    assert app.BINANCE_RATE_LIMIT_COOLDOWN_UNTIL_TS==0.0
    assert app.BINANCE_RATE_LIMIT_COOLDOWN_REASON==''
    assert app.META['binance_rate_limit_cooldown_remaining_sec']==0.0
    assert app.META['trade_start_block_reason']==''


def test_ambiguous_initial_protective_sell_keeps_pending_identity()->None:
    reset(); app.ACTIVE_TRADE=app.ActiveTrade(status='BUYING',symbol='AAAUSDC',base_asset='AAA',scan_symbol='AAAUSDT')
    captured={'called':0,'pending':''}
    def plan(symbol:str,qty:Decimal,buy_price:Decimal,target_pct:Decimal=app.TAKE_PROFIT_PCT):
        return qty,Decimal('10.12')
    def uncertain(*a:Any,**k:Any)->Any:
        raise app.BinanceAPIError(504,{'code':-1007,'msg':'simulated unknown protective submit'})
    def retain(error:str,reason:str)->None:
        captured['called']+=1; captured['pending']=app.ACTIVE_TRADE.pending_sell_client_order_id
        with app.STATE_LOCK:
            app.set_state_recovery_required_locked(reason,'STATE_RECOVERY_REQUIRED')
    with patched(
        get_asset_balance_detail=lambda a:(Decimal('4.995'),Decimal('0')),_build_sell_plan=plan,
        _place_limit_sell_order=uncertain,retain_uncertain_protection_submission_locked_state=retain,
        save_runtime_state_locked=lambda *a,**k:True,log_event=noop,record_perf_metric=noop,
    ):
        app.protect_position_after_buy_response('AAAUSDC','AAA',buy_order(status='CANCELED'))
    assert captured['called']==1
    assert captured['pending'].startswith('revsell_')
    assert app.ACTIVE_TRADE.status=='STATE_RECOVERY_REQUIRED'
    assert app.ACTIVE_TRADE.pending_sell_client_order_id==captured['pending']


def test_ambiguous_reprotect_sell_keeps_pending_identity()->None:
    reset(); app.ACTIVE_TRADE=app.ActiveTrade(
        status='POSITION_UNPROTECTED',symbol='AAAUSDC',base_asset='AAA',scan_symbol='AAAUSDT',
        buy_client_order_id='buy_AAA_1',buy_qty=10.0,buy_price=10.0,target_sell_price=0,
        available_base_qty=10.0,net_buy_qty=10.0,gross_buy_qty=10.0,
    )
    captured={'called':0,'pending':''}
    def uncertain(*a:Any,**k:Any)->Any:
        raise app.BinanceAPIError(504,{'code':-1007,'msg':'simulated unknown reprotect submit'})
    def retain(error:str,reason:str)->None:
        captured['called']+=1; captured['pending']=app.ACTIVE_TRADE.pending_sell_client_order_id
        with app.STATE_LOCK:
            app.set_state_recovery_required_locked(reason,'STATE_RECOVERY_REQUIRED')
    with patched(
        find_open_bot_sell_order=lambda *a,**k:None,find_any_open_sell_order_for_position=lambda *a,**k:None,
        get_asset_balance_detail=lambda a:(Decimal('10'),Decimal('0')),_dust_threshold_for_symbol=lambda s:Decimal('0.0001'),
        _build_sell_plan=lambda *a,**k:(Decimal('10'),Decimal('11')),_place_limit_sell_order=uncertain,
        retain_uncertain_protection_submission_locked_state=retain,save_runtime_state_locked=lambda *a,**k:True,
        log_event=noop,
    ):
        app.retry_protect_unprotected_position_once()
    assert captured['called']==1
    assert captured['pending'].startswith('revsell_')
    assert app.ACTIVE_TRADE.status=='STATE_RECOVERY_REQUIRED'
    assert app.ACTIVE_TRADE.pending_sell_client_order_id==captured['pending']


def test_uncertain_protection_helper_never_marks_position_unprotected()->None:
    reset(); app.ACTIVE_TRADE=_active_sell_trade()
    app.ACTIVE_TRADE.pending_sell_client_order_id='revsell_AAA_uncertain'
    app.ACTIVE_TRADE.pending_exchange_started_ts=app.time.time()
    with patched(resolve_pending_protection_identity_once=lambda:False,save_runtime_state_locked=lambda *a,**k:True,log_event=noop):
        app.retain_uncertain_protection_submission_locked_state('unknown exchange result','protective_submit_unknown')
    assert app.ACTIVE_TRADE.status=='STATE_RECOVERY_REQUIRED'
    assert app.ACTIVE_TRADE.pending_sell_client_order_id=='revsell_AAA_uncertain'
    assert app.ACTIVE_TRADE.protection_state=='PROTECTION_SUBMIT_UNCERTAIN'


def main()->None:
    tests=[v for k,v in globals().items() if k.startswith('test_') and callable(v)]
    for fn in tests: fn()
    print({'tekel_v8232_execution_reliability_tests':'ok','tests':len(tests)})

if __name__=='__main__': main()
