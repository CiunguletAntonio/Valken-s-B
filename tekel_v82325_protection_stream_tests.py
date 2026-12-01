#!/usr/bin/env python3
"""V8.23.25 regressions for post-BUY idempotency and stream heartbeat safety."""
from __future__ import annotations

import os
import sys
import threading
import time
import types
from contextlib import contextmanager
from decimal import Decimal
from typing import Any, Iterator


def _install_dependency_stubs() -> None:
    """Provide import-only stand-ins when the validation host lacks pinned deps."""
    try:
        __import__("requests")
    except ModuleNotFoundError:
        requests_stub = types.ModuleType("requests")

        class RequestException(Exception):
            pass

        class RequestsResponse:
            status_code = 200
            headers: dict[str, str] = {}

            def json(self) -> dict[str, Any]:
                return {}

        class Session:
            def __init__(self) -> None:
                self.headers: dict[str, str] = {}

            def mount(self, *_args: Any, **_kwargs: Any) -> None:
                return None

            def request(self, *_args: Any, **_kwargs: Any) -> RequestsResponse:
                raise AssertionError("network is forbidden in deterministic tests")

        requests_stub.RequestException = RequestException  # type: ignore[attr-defined]
        requests_stub.Response = RequestsResponse  # type: ignore[attr-defined]
        requests_stub.Session = Session  # type: ignore[attr-defined]
        adapters_stub = types.ModuleType("requests.adapters")
        adapters_stub.HTTPAdapter = lambda *_a, **_k: object()  # type: ignore[attr-defined]
        sys.modules["requests"] = requests_stub
        sys.modules["requests.adapters"] = adapters_stub

    try:
        __import__("websocket")
    except ModuleNotFoundError:
        websocket_stub = types.ModuleType("websocket")

        class WebSocketApp:
            def __init__(self, *_args: Any, **_kwargs: Any) -> None:
                return None

            def run_forever(self, **_kwargs: Any) -> None:
                raise AssertionError("websocket network is forbidden in deterministic tests")

        websocket_stub.WebSocketApp = WebSocketApp  # type: ignore[attr-defined]
        sys.modules["websocket"] = websocket_stub

    try:
        __import__("certifi")
    except ModuleNotFoundError:
        certifi_stub = types.ModuleType("certifi")
        certifi_stub.where = lambda: ""  # type: ignore[attr-defined]
        sys.modules["certifi"] = certifi_stub

    try:
        __import__("flask")
    except ModuleNotFoundError:
        flask_stub = types.ModuleType("flask")

        class Response:
            def __init__(self, value: Any, status_code: int = 200) -> None:
                self.status_code = int(status_code)
                self.headers: dict[str, str] = {}
                self._value = value
                if isinstance(value, bytes):
                    self.data = value
                elif isinstance(value, str):
                    self.data = value.encode("utf-8")
                else:
                    import json

                    self.data = json.dumps(value, default=str).encode("utf-8")

            def get_json(self) -> Any:
                return self._value

            def get_data(self, as_text: bool = False) -> Any:
                return self.data.decode("utf-8") if as_text else self.data

        class Flask:
            def __init__(self, *_args: Any, **_kwargs: Any) -> None:
                self.routes: dict[str, Any] = {}
                self.after_request_handlers: list[Any] = []

            def route(self, path: str, **_kwargs: Any):
                def decorator(fn: Any) -> Any:
                    self.routes[path] = fn
                    return fn

                return decorator

            def after_request(self, fn: Any) -> Any:
                self.after_request_handlers.append(fn)
                return fn

            def test_client(self) -> Any:
                owner = self

                class Client:
                    def __enter__(self) -> "Client":
                        return self

                    def __exit__(self, *_args: Any) -> None:
                        return None

                    def get(self, path: str, **_kwargs: Any) -> Response:
                        value = owner.routes[path]()
                        status = 200
                        if isinstance(value, tuple):
                            value, status = value[0], int(value[1])
                        response = value if isinstance(value, Response) else Response(value, status)
                        for handler in owner.after_request_handlers:
                            response = handler(response)
                        return response

                return Client()

            def run(self, *_args: Any, **_kwargs: Any) -> None:
                raise AssertionError("server must not run during validation")

        flask_stub.Flask = Flask  # type: ignore[attr-defined]
        flask_stub.jsonify = lambda value=None, **kwargs: value if value is not None else kwargs  # type: ignore[attr-defined]
        flask_stub.render_template = lambda name, **_k: (  # type: ignore[attr-defined]
            __import__("pathlib").Path.cwd() / "templates" / str(name)
        ).read_text(encoding="utf-8")
        sys.modules["flask"] = flask_stub


os.environ.update(
    {
        "BINANCE_TRADING_ENABLED": "0",
        "BOTAFIN_LIVE_CONFIRMATION": "",
        "BOTAFIN_PAPER_TRADING_ENABLED": "0",
        "BOTAFIN_ASYNC_LOGGING": "0",
        "BINANCE_API_KEY": "",
        "BINANCE_API_SECRET": "",
    }
)
_install_dependency_stubs()

import app  # noqa: E402
from market_stream import MarketStreamCache  # noqa: E402
from tekel_binance_order_safety import (  # noqa: E402
    DETERMINISTIC_REJECT,
    EXECUTION_UNCERTAIN,
    classify_mutation_exception,
)


@contextmanager
def patched(**replacements: Any) -> Iterator[None]:
    originals = {name: getattr(app, name) for name in replacements}
    try:
        for name, value in replacements.items():
            setattr(app, name, value)
        yield
    finally:
        for name, value in originals.items():
            setattr(app, name, value)


def noop(*_args: Any, **_kwargs: Any) -> None:
    return None


def reset_trade(status: str = "BUYING") -> None:
    app.ACTIVE_TRADE = app.ActiveTrade(
        status=status,
        symbol="AAAUSDC",
        base_asset="AAA",
        scan_symbol="AAAUSDT",
        buy_submitted_ts=time.time(),
    )
    app.META["scan_paused"] = True
    app.META["active_trade_status"] = status
    app.META["last_trade_error"] = ""
    app.STARTUP_RECONCILED = True


def buy_fill() -> dict[str, Any]:
    return {
        "symbol": "AAAUSDC",
        "orderId": 101,
        "clientOrderId": "revbuy_AAA_1787401392255",
        "status": "FILLED",
        "executedQty": "5",
        "cummulativeQuoteQty": "50",
        "transactTime": 1787401392000,
        "fills": [
            {
                "tradeId": 1,
                "price": "10",
                "qty": "5",
                "quoteQty": "50",
                "commission": "0",
                "commissionAsset": "USDC",
                "time": 1787401392000,
            }
        ],
    }


def open_sell(order_id: int = 202) -> dict[str, Any]:
    return {
        "symbol": "AAAUSDC",
        "orderId": order_id,
        "clientOrderId": "revsell_AAA_1787401392255",
        "status": "NEW",
        "origQty": "5",
        "executedQty": "0",
        "price": "10.12",
    }


def test_duplicate_binance_client_identity_requires_reconciliation() -> None:
    duplicate = app.BinanceAPIError(400, {"code": -2010, "msg": "Duplicate order sent."})
    classified = classify_mutation_exception(duplicate)
    assert classified.classification == EXECUTION_UNCERTAIN
    assert classified.reason == "duplicate_client_order_id_requires_identity_reconciliation"

    ordinary_reject = app.BinanceAPIError(400, {"code": -2010, "msg": "Account has insufficient balance"})
    assert classify_mutation_exception(ordinary_reject).classification == DETERMINISTIC_REJECT


def test_concurrent_buy_fill_observers_submit_exactly_one_protective_sell() -> None:
    reset_trade()
    submit_count = 0
    submit_lock = threading.Lock()
    barrier = threading.Barrier(3)
    failures: list[BaseException] = []

    def place_once(
        _symbol: str,
        _base_asset: str,
        _sell_qty: Decimal,
        _target_price: Decimal,
        client_order_id: str | None = None,
    ) -> dict[str, Any]:
        nonlocal submit_count
        with submit_lock:
            submit_count += 1
        time.sleep(0.05)
        row = open_sell()
        row["clientOrderId"] = client_order_id or row["clientOrderId"]
        return row

    def worker() -> None:
        try:
            barrier.wait()
            app.protect_position_after_buy_response("AAAUSDC", "AAA", buy_fill())
        except BaseException as exc:  # pragma: no cover - diagnostic capture
            failures.append(exc)

    with patched(
        get_asset_balance_detail=lambda _asset: (Decimal("5"), Decimal("0")),
        _build_sell_plan=lambda *_a, **_k: (Decimal("5"), Decimal("10.12")),
        _place_limit_sell_order=place_once,
        save_runtime_state_locked=lambda *_a, **_k: True,
        require_runtime_state_persisted_locked=lambda *_a, **_k: True,
        log_event=noop,
        log_event_delta=noop,
        record_perf_metric=noop,
    ):
        workers = [threading.Thread(target=worker) for _ in range(2)]
        for thread in workers:
            thread.start()
        barrier.wait()
        for thread in workers:
            thread.join(timeout=3)

    assert not failures, failures
    assert submit_count == 1, submit_count
    assert app.ACTIVE_TRADE.status == "SELLING"
    assert app.ACTIVE_TRADE.sell_order_id == 202
    assert app.ACTIVE_TRADE.protection_state == "PROTECTION_ACTIVE"


def test_duplicate_submit_response_adopts_exact_existing_order() -> None:
    recovered = open_sell(303)
    calls: list[str] = []

    def rejected_submit(**_kwargs: Any) -> dict[str, Any]:
        raise app.BinanceAPIError(400, {"code": -2010, "msg": "Duplicate order sent."})

    with patched(
        validate_limit_sell_order=lambda *_a, **_k: None,
        place_spot_order=rejected_submit,
        recover_submitted_sell_by_client_id=lambda _symbol, cid: calls.append(cid) or recovered,
        log_event=noop,
    ):
        result = app._place_limit_sell_order(
            "AAAUSDC",
            "AAA",
            Decimal("5"),
            Decimal("10.12"),
            client_order_id="revsell_AAA_1787401392255",
        )

    assert result["orderId"] == 303
    assert calls == ["revsell_AAA_1787401392255"]


def test_false_unprotected_state_with_known_order_id_reconciles_open_sell() -> None:
    reset_trade("POSITION_UNPROTECTED")
    app.ACTIVE_TRADE.buy_order_id = 101
    app.ACTIVE_TRADE.buy_client_order_id = "revbuy_AAA_1787401392255"
    app.ACTIVE_TRADE.buy_price = 10.0
    app.ACTIVE_TRADE.buy_qty = 5.0
    app.ACTIVE_TRADE.net_buy_qty = 5.0
    app.ACTIVE_TRADE.available_base_qty = 5.0
    app.ACTIVE_TRADE.sell_order_id = 202
    app.ACTIVE_TRADE.sell_client_order_id = "revsell_AAA_1787401392255"
    app.ACTIVE_TRADE.protection_state = "PROTECTION_FAILED"

    with patched(
        find_open_bot_sell_order=lambda *_a, **_k: open_sell(202),
        save_runtime_state_locked=lambda *_a, **_k: True,
        log_event=noop,
    ):
        app.monitor_active_trade_once()

    assert app.ACTIVE_TRADE.status == "SELLING"
    assert app.ACTIVE_TRADE.sell_order_id == 202
    assert app.ACTIVE_TRADE.protection_state == "PROTECTION_RECONCILED"
    assert app.ACTIVE_TRADE.error == ""

    staged_calls: list[int] = []
    with patched(
        force_market_sell_after_timeout=lambda *_a, **_k: False,
        _user_data_order_snapshot=lambda *_a, **_k: open_sell(202),
        query_order=lambda *_a, **_k: open_sell(202),
        maybe_log_active_trade_heartbeat=noop,
        reconcile_manual_or_external_position_once=lambda *_a, **_k: False,
        maybe_exit_on_emergency_position_loss=lambda *_a, **_k: False,
        maybe_exit_on_post_buy_thesis_failure=lambda *_a, **_k: False,
        maybe_enforce_runner_profit_floor=lambda *_a, **_k: False,
        maybe_extend_profit_target=lambda *_a, **_k: staged_calls.append(1) or False,
        log_event=noop,
    ):
        app.monitor_active_trade_once()
    assert staged_calls == [1], "staged OCO controller must be reachable after reconciliation"


def test_fixed_limit_contract_and_quote_pairs() -> None:
    assert app.TRADE_BALANCE_PCT == Decimal("0.98")
    assert app.TAKE_PROFIT_PCT == Decimal("0.015")
    assert app.FIXED_LIMIT_EXIT_POLICY is True
    assert app.STAGED_OCO_RUNNER_ENABLED is False
    assert app.STAGED_OCO_PREEVALUATION_TRIGGER_PCT == Decimal("0.0100")
    assert app.STAGED_OCO_CONFIRMATION_CYCLES == 2


def _capture_stream_run(method_name: str) -> dict[str, Any]:
    captured: dict[str, Any] = {}
    manager = MarketStreamCache(
        enabled=True,
        base_url="wss://example.invalid",
        stale_sec=5,
        reconnect_sec=1,
        live_tape_enabled=True,
        live_depth_enabled=False,
        log=lambda *_a, **_k: None,
    )

    class FakeWebSocketApp:
        def __init__(self, *_args: Any, **_kwargs: Any) -> None:
            return None

        def run_forever(self, **kwargs: Any) -> None:
            captured.update(kwargs)
            manager._stop.set()

    previous = sys.modules.get("websocket")
    websocket_stub = types.ModuleType("websocket")
    websocket_stub.WebSocketApp = FakeWebSocketApp  # type: ignore[attr-defined]
    sys.modules["websocket"] = websocket_stub
    try:
        getattr(manager, method_name)()
    finally:
        if previous is None:
            sys.modules.pop("websocket", None)
        else:
            sys.modules["websocket"] = previous
    return captured


def test_public_market_and_tape_use_binance_server_heartbeat() -> None:
    for method_name in ("_run_forever", "_run_tape_forever"):
        kwargs = _capture_stream_run(method_name)
        assert kwargs.get("ping_interval") == 0, (method_name, kwargs)
        assert "ping_timeout" not in kwargs, (method_name, kwargs)

    status = MarketStreamCache(
        enabled=True,
        base_url="wss://example.invalid",
        stale_sec=5,
        reconnect_sec=1,
        log=lambda *_a, **_k: None,
    ).status()
    assert status["server_heartbeat_mode"] is True
    assert status["client_ping_interval_sec"] == 0
    assert status["live_tape"]["server_heartbeat_mode"] is True


def main() -> int:
    tests = [value for name, value in sorted(globals().items()) if name.startswith("test_") and callable(value)]
    for test in tests:
        test()
        print(f"PASS {test.__name__}")
    print(f"V8.23.25 protection/stream regressions: {len(tests)}/{len(tests)} PASS")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
