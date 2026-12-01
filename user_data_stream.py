import hmac
import hashlib
import json
import ssl
import threading
import time
import uuid
from collections import deque
from typing import Any, Callable, Deque, Dict, Optional
from urllib.parse import urlencode


class UserDataStreamManager:
    """Binance Spot WebSocket API user-data subscription.

    The manager is intentionally non-blocking. Trading remains safe if the stream
    is unavailable because REST reconciliation stays in place, but when the stream
    is healthy, order lifecycle events are available to the monitor faster than
    periodic REST polling.
    """

    def __init__(
        self,
        *,
        enabled: bool,
        ws_api_url: str,
        api_key: str,
        api_secret: str,
        reconnect_sec: float = 5.0,
        ssl_verify: bool = True,
        ca_bundle: str = "auto",
        timestamp_offset_provider: Optional[Callable[[], int]] = None,
        recv_window_ms: int = 5000,
        subscription_ack_timeout_sec: float = 8.0,
        max_tracked_orders: int = 2000,
        order_retention_sec: float = 86400.0,
        max_tracked_lists: int = 500,
        cooldown_until_provider: Optional[Callable[[], float]] = None,
        rate_limit_callback: Optional[Callable[[int, float, str], None]] = None,
        rate_limit_429_fallback_sec: float = 5.0,
        rate_limit_418_fallback_sec: float = 120.0,
        rate_limit_max_cooldown_sec: float = 259200.0,
        log: Optional[Callable[..., None]] = None,
        max_events: int = 500,
    ) -> None:
        self.enabled = bool(enabled)
        self.ws_api_url = (ws_api_url or "wss://ws-api.binance.com/ws-api/v3").strip().rstrip("/")
        self.api_key = (api_key or "").strip()
        self.api_secret = (api_secret or "").strip()
        self.reconnect_sec = max(1.0, float(reconnect_sec or 5.0))
        self.ssl_verify = bool(ssl_verify)
        self.ca_bundle = (ca_bundle or "auto").strip()
        self._timestamp_offset_provider = timestamp_offset_provider
        self.recv_window_ms = min(60000, max(1000, int(recv_window_ms or 5000)))
        self.subscription_ack_timeout_sec = max(1.0, min(60.0, float(subscription_ack_timeout_sec or 8.0)))
        self.max_tracked_orders = max(100, int(max_tracked_orders or 2000))
        self.order_retention_sec = max(300.0, float(order_retention_sec or 86400.0))
        self.max_tracked_lists = max(20, int(max_tracked_lists or 500))
        self._cooldown_until_provider = cooldown_until_provider
        self._rate_limit_callback = rate_limit_callback
        self._rate_limit_429_fallback_sec = max(1.0, float(rate_limit_429_fallback_sec or 5.0))
        self._rate_limit_418_fallback_sec = max(1.0, float(rate_limit_418_fallback_sec or 120.0))
        self._rate_limit_max_cooldown_sec = max(60.0, float(rate_limit_max_cooldown_sec or 259200.0))
        self._rate_limit_cooldown_until_ts = 0.0
        self._rate_limit_reason = ""
        self._log = log
        self._lock = threading.RLock()
        self._thread: Optional[threading.Thread] = None
        self._ws: Any = None
        self._stop = threading.Event()
        self._started = False
        self._connected = False
        self._subscribed = False
        self._subscription_id: Optional[int] = None
        self._subscription_request_id = ""
        self._subscription_sent_monotonic = 0.0
        self._subscription_timer: Optional[threading.Timer] = None
        self._subscription_ack_timeout_count = 0
        self._last_message_ts = 0.0
        self._last_event_ts = 0.0
        self._last_error = ""
        self._connect_count = 0
        self._message_count = 0
        self._execution_report_count = 0
        self._list_status_count = 0
        self._balance_event_count = 0
        self._events: Deque[Dict[str, Any]] = deque(maxlen=max(50, int(max_events or 500)))
        self._orders_by_client_id: Dict[str, Dict[str, Any]] = {}
        self._orders_by_order_id: Dict[str, Dict[str, Any]] = {}
        self._lists_by_order_list_id: Dict[str, Dict[str, Any]] = {}
        # Aggregate TRADE execution reports per order so fee accounting survives
        # later REST GET /order responses, which do not include the fills array.
        self._fills_by_order_id: Dict[str, list[Dict[str, Any]]] = {}
        self._fills_by_client_id: Dict[str, list[Dict[str, Any]]] = {}
        self._cache_prune_count = 0

    def _emit(self, level: str, event: str, **fields: Any) -> None:
        if self._log:
            try:
                self._log(level, event, **fields)
                return
            except Exception:
                pass
        print(json.dumps({"event": event, **fields}, default=str))

    def _build_ssl_options(self) -> Dict[str, Any]:
        if not self.ssl_verify:
            return {"cert_reqs": ssl.CERT_NONE, "check_hostname": False}
        sslopt: Dict[str, Any] = {"cert_reqs": ssl.CERT_REQUIRED, "check_hostname": True}
        ca_path = ""
        if self.ca_bundle and self.ca_bundle.lower() not in {"auto", "certifi"}:
            ca_path = self.ca_bundle
        else:
            try:
                import certifi  # type: ignore
                ca_path = certifi.where()
            except Exception as exc:
                self._emit("warning", "user_data_stream_certifi_unavailable", error=str(exc))
        if ca_path:
            sslopt["ca_certs"] = ca_path
        return sslopt

    def _cancel_subscription_timer_locked(self) -> None:
        timer = self._subscription_timer
        self._subscription_timer = None
        if timer is not None:
            try:
                timer.cancel()
            except Exception:
                pass

    def _arm_subscription_timer_locked(self, request_id: str, ws: Any) -> None:
        self._cancel_subscription_timer_locked()
        timer = threading.Timer(
            self.subscription_ack_timeout_sec,
            self._on_subscription_ack_timeout,
            args=(str(request_id), ws),
        )
        timer.daemon = True
        self._subscription_timer = timer
        timer.start()

    def _on_subscription_ack_timeout(self, request_id: str, ws: Any) -> None:
        close_ws = None
        with self._lock:
            if (
                self._stop.is_set()
                or self._subscribed
                or not self._connected
                or self._subscription_request_id != str(request_id)
                or self._ws is not ws
            ):
                return
            self._subscription_ack_timeout_count += 1
            self._last_error = "user_data_stream_subscription_ack_timeout"
            self._subscribed = False
            self._subscription_timer = None
            close_ws = self._ws
        self._emit(
            "error",
            "user_data_stream_subscription_ack_timeout",
            request_id=request_id,
            timeout_sec=self.subscription_ack_timeout_sec,
        )
        if close_ws is not None:
            try:
                close_ws.close()
            except Exception as exc:
                self._emit("warning", "user_data_stream_ack_timeout_close_failed", error=str(exc))

    def _signature(self, params: Dict[str, Any]) -> str:
        query = urlencode(sorted((k, str(v)) for k, v in params.items()))
        return hmac.new(self.api_secret.encode("utf-8"), query.encode("utf-8"), hashlib.sha256).hexdigest()

    def start(self) -> None:
        if not self.enabled:
            self._emit("info", "user_data_stream_disabled")
            return
        if not self.api_key or not self.api_secret:
            self._emit("warning", "user_data_stream_not_started_missing_credentials")
            return
        with self._lock:
            if self._started and self._thread is not None and self._thread.is_alive():
                return
            # Recover from a worker that terminated before clearing its flags.
            self._started = False
            self._connected = False
            self._subscribed = False
            self._subscription_id = None
            self._subscription_request_id = ""
            self._subscription_sent_monotonic = 0.0
            self._cancel_subscription_timer_locked()
            self._ws = None
            self._stop.clear()
            self._started = True
            self._thread = threading.Thread(target=self._run_forever, name="botafin-user-data-stream", daemon=True)
            thread = self._thread
        thread.start()
        self._emit("info", "user_data_stream_thread_started", ws_api_url=self.ws_api_url)

    def stop(self, join_timeout: float = 10.0) -> None:
        self._stop.set()
        ws = None
        with self._lock:
            ws = self._ws
        if ws is not None:
            try:
                ws.close()
            except Exception as exc:
                self._emit("warning", "user_data_stream_close_failed", error=str(exc))
        thread = self._thread
        if thread is not None and thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout=max(0.0, float(join_timeout)))
            if thread.is_alive():
                self._emit("warning", "user_data_stream_thread_join_timeout", join_timeout=join_timeout)
        with self._lock:
            worker_alive = bool(self._thread is not None and self._thread.is_alive())
            self._cancel_subscription_timer_locked()
            self._started = worker_alive
            self._connected = False
            self._subscribed = False
            self._subscription_request_id = ""
            self._subscription_sent_monotonic = 0.0
            if not worker_alive:
                self._ws = None
                self._thread = None
            else:
                self._last_error = self._last_error or "user_data_stream_stop_join_timeout"

    @staticmethod
    def _nested_retry_after(payload: Dict[str, Any]) -> Any:
        if not isinstance(payload, dict):
            return None
        if payload.get("retryAfter") not in (None, ""):
            return payload.get("retryAfter")
        for key in ("error", "data", "result"):
            nested = payload.get(key)
            if isinstance(nested, dict) and nested.get("retryAfter") not in (None, ""):
                return nested.get("retryAfter")
        return None

    def _resolve_rate_limit_wait(self, status_code: int, payload: Dict[str, Any]) -> float:
        now = time.time()
        fallback = self._rate_limit_418_fallback_sec if int(status_code) == 418 else self._rate_limit_429_fallback_sec
        raw = self._nested_retry_after(payload)
        delay = 0.0
        if raw not in (None, ""):
            try:
                value = float(raw)
                if value >= 1_000_000_000_000:
                    delay = (value / 1000.0) - now
                elif value >= 1_000_000_000:
                    delay = value - now
                else:
                    delay = value
            except Exception:
                delay = 0.0
        return min(self._rate_limit_max_cooldown_sec, max(float(fallback), max(0.0, delay)))

    def _external_cooldown_until(self) -> float:
        if self._cooldown_until_provider is None:
            return 0.0
        try:
            return max(0.0, float(self._cooldown_until_provider() or 0.0))
        except Exception as exc:
            self._emit("warning", "user_data_stream_cooldown_provider_failed", error=str(exc))
            return 0.0

    def _cooldown_remaining(self) -> float:
        now = time.time()
        return max(0.0, max(self._rate_limit_cooldown_until_ts, self._external_cooldown_until()) - now)

    def _arm_rate_limit_cooldown(self, status_code: int, payload: Dict[str, Any]) -> float:
        wait_sec = self._resolve_rate_limit_wait(status_code, payload)
        until_ts = time.time() + wait_sec
        with self._lock:
            self._rate_limit_cooldown_until_ts = max(self._rate_limit_cooldown_until_ts, until_ts)
            self._rate_limit_reason = f"ws_api_http_{int(status_code)}"
            self._subscribed = False
        if self._rate_limit_callback is not None:
            try:
                self._rate_limit_callback(int(status_code), wait_sec, "user_data_stream_ws_api")
            except Exception as exc:
                self._emit("warning", "user_data_stream_rate_limit_callback_failed", error=str(exc))
        self._emit(
            "critical" if int(status_code) == 418 else "warning",
            "user_data_stream_rate_limit_cooldown_armed",
            status_code=int(status_code),
            wait_sec=wait_sec,
            until_ts=until_ts,
        )
        return wait_sec

    def _prune_order_caches_locked(self, now: Optional[float] = None) -> None:
        """Bound long-running User Data Stream order/fill memory.

        Active/non-terminal orders are retained. Terminal rows older than the
        retention window are removed first, then the oldest terminal rows are
        evicted until the configured cap is met. REST remains authoritative for
        any history no longer held in memory.
        """
        when = float(now or time.time())
        cutoff = when - self.order_retention_sec
        terminal_statuses = {"FILLED", "CANCELED", "REJECTED", "EXPIRED", "EXPIRED_IN_MATCH"}
        remove_order_ids: set[str] = set()

        for order_id, row in self._orders_by_order_id.items():
            status = str(row.get("status") or "").upper()
            received_ts = float(row.get("received_ts") or 0.0)
            if status in terminal_statuses and received_ts > 0 and received_ts < cutoff:
                remove_order_ids.add(str(order_id))

        remaining = len(self._orders_by_order_id) - len(remove_order_ids)
        if remaining > self.max_tracked_orders:
            terminal_rows = sorted(
                (
                    (float(row.get("received_ts") or 0.0), str(order_id))
                    for order_id, row in self._orders_by_order_id.items()
                    if str(order_id) not in remove_order_ids
                    and str(row.get("status") or "").upper() in terminal_statuses
                ),
                key=lambda item: item[0],
            )
            for _received_ts, order_id in terminal_rows:
                if remaining <= self.max_tracked_orders:
                    break
                remove_order_ids.add(order_id)
                remaining -= 1

        removed_client_ids: set[str] = set()
        for order_id in remove_order_ids:
            row = self._orders_by_order_id.pop(order_id, None) or {}
            self._fills_by_order_id.pop(order_id, None)
            client_aliases = {
                str(row.get("client_order_id") or ""),
                str(row.get("original_client_order_id") or ""),
            }
            # Include any historical alias that still points at the same order;
            # cancel events can legitimately create more than one client id.
            client_aliases.update(
                client_id
                for client_id, client_row in self._orders_by_client_id.items()
                if str(client_row.get("order_id") or "") == str(order_id)
            )
            for client_id in client_aliases:
                if not client_id:
                    continue
                removed_client_ids.add(client_id)
                self._orders_by_client_id.pop(client_id, None)
                self._fills_by_client_id.pop(client_id, None)

        # Client-only rows can exist briefly before an order id is available.
        client_rows = sorted(
            (
                (float(row.get("received_ts") or 0.0), client_id, row)
                for client_id, row in self._orders_by_client_id.items()
            ),
            key=lambda item: item[0],
        )
        client_limit = self.max_tracked_orders
        for received_ts, client_id, row in client_rows:
            status = str(row.get("status") or "").upper()
            if (
                (status in terminal_statuses and received_ts > 0 and received_ts < cutoff)
                or (len(self._orders_by_client_id) > client_limit and status in terminal_statuses)
            ):
                self._orders_by_client_id.pop(client_id, None)
                self._fills_by_client_id.pop(client_id, None)
                removed_client_ids.add(client_id)

        list_rows = sorted(
            (
                (
                    float(row.get("received_ts") or 0.0),
                    list_id,
                    str((row.get("raw") or {}).get("L") or (row.get("raw") or {}).get("listOrderStatus") or "").upper(),
                )
                for list_id, row in self._lists_by_order_list_id.items()
            ),
            key=lambda item: item[0],
        )
        terminal_list_statuses = {"ALL_DONE", "REJECT"}
        for received_ts, list_id, list_status in list_rows:
            if (
                list_status in terminal_list_statuses
                and (received_ts < cutoff or len(self._lists_by_order_list_id) > self.max_tracked_lists)
            ):
                self._lists_by_order_list_id.pop(list_id, None)

        removed = len(remove_order_ids) + len(removed_client_ids)
        if removed:
            self._cache_prune_count += removed

    def _run_forever(self) -> None:
        try:
            import websocket  # type: ignore
        except Exception as exc:
            with self._lock:
                self._last_error = str(exc)
                self._started = False
                self._connected = False
                self._subscribed = False
                if self._thread is threading.current_thread():
                    self._thread = None
            self._emit("error", "user_data_stream_dependency_missing", error=str(exc), package="websocket-client")
            return
        while not self._stop.is_set():
            cooldown_remaining = self._cooldown_remaining()
            if cooldown_remaining > 0:
                self._emit(
                    "warning",
                    "user_data_stream_reconnect_deferred_rate_limit_cooldown",
                    remaining_sec=round(cooldown_remaining, 3),
                    reason=self._rate_limit_reason,
                )
                self._stop.wait(cooldown_remaining)
                continue
            try:
                ws = websocket.WebSocketApp(
                    self.ws_api_url,
                    on_open=lambda _ws: self._on_open(_ws),
                    on_message=lambda _ws, msg: self._on_message(msg),
                    on_error=lambda _ws, err: self._on_error(err),
                    on_close=lambda _ws, code, msg: self._on_close(code, msg),
                )
                with self._lock:
                    self._ws = ws
                ws.run_forever(ping_interval=15, ping_timeout=10, sslopt=self._build_ssl_options())
            except Exception as exc:
                self._last_error = str(exc)
                self._emit("error", "user_data_stream_run_failed", error=str(exc))
            finally:
                with self._lock:
                    self._ws = None
            if not self._stop.is_set():
                self._stop.wait(self.reconnect_sec)

    def _on_open(self, ws: Any) -> None:
        with self._lock:
            # Bind the callback socket defensively.  WebSocketApp normally
            # assigns it before invoking on_open, but making the invariant
            # local prevents ACK-timeout recovery from depending on caller
            # ordering and keeps direct/test invocations safe.
            self._ws = ws
            self._connect_count += 1
            self._connected = True
            self._subscribed = False
            self._subscription_id = None
            self._cancel_subscription_timer_locked()
            self._last_error = ""
        self._emit("info", "user_data_stream_connected", connect_count=self._connect_count)
        try:
            offset_ms = 0
            if self._timestamp_offset_provider is not None:
                try:
                    offset_ms = int(self._timestamp_offset_provider() or 0)
                except Exception as exc:
                    self._emit("warning", "user_data_stream_offset_provider_failed", error=str(exc))
            ts = int(time.time() * 1000) + offset_ms
            params: Dict[str, Any] = {"apiKey": self.api_key, "timestamp": ts, "recvWindow": self.recv_window_ms}
            params["signature"] = self._signature(params)
            request_id = str(uuid.uuid4())
            request = {
                "id": request_id,
                "method": "userDataStream.subscribe.signature",
                "params": params,
            }
            with self._lock:
                self._subscription_request_id = request_id
                self._subscription_sent_monotonic = time.monotonic()
            ws.send(json.dumps(request, separators=(",", ":")))
            with self._lock:
                if self._subscription_request_id == request_id and not self._subscribed:
                    self._arm_subscription_timer_locked(request_id, ws)
            self._emit("info", "user_data_stream_subscribe_sent", request_id=request["id"])
        except Exception as exc:
            with self._lock:
                self._last_error = str(exc)
                self._subscription_request_id = ""
                self._subscription_sent_monotonic = 0.0
                self._cancel_subscription_timer_locked()
            self._emit("error", "user_data_stream_subscribe_send_failed", error=str(exc))
            try:
                ws.close()
            except Exception as close_exc:
                self._emit("warning", "user_data_stream_subscribe_failure_close_failed", error=str(close_exc))

    def _on_error(self, error: Any) -> None:
        self._last_error = str(error)
        self._emit("warning", "user_data_stream_error", error=str(error))

    def _on_close(self, code: Any, message: Any) -> None:
        with self._lock:
            self._cancel_subscription_timer_locked()
            self._connected = False
            self._subscribed = False
            self._subscription_id = None
            self._subscription_request_id = ""
            self._subscription_sent_monotonic = 0.0
        self._emit("warning", "user_data_stream_closed", code=code, message=message)

    def _normalize_event(self, payload: Any) -> Optional[Dict[str, Any]]:
        if not isinstance(payload, dict):
            return None
        if "event" in payload and isinstance(payload.get("event"), dict):
            return payload.get("event")
        if "e" in payload:
            return payload
        return None

    @staticmethod
    def _status_code(payload: Any) -> int:
        """Parse a WebSocket API status without letting malformed frames escape.

        Binance controls these frames, but a proxy/truncated response must not
        terminate the WebSocket callback thread through ``int(...)``.
        """
        if not isinstance(payload, dict):
            return 0
        try:
            return int(payload.get("status") or 0)
        except (TypeError, ValueError, OverflowError):
            return 0

    def _reject_malformed_subscription_ack(self, payload: Dict[str, Any], reason: str) -> None:
        """Fail the current session closed when a subscription ACK is unusable."""
        with self._lock:
            self._last_error = reason
            self._cancel_subscription_timer_locked()
            self._subscription_request_id = ""
            self._subscription_sent_monotonic = 0.0
            self._subscribed = False
            ws = self._ws
        self._emit("error", "user_data_stream_malformed_subscription_ack", reason=reason, payload=payload)
        if ws is not None:
            try:
                ws.close()
            except Exception as exc:
                self._emit("warning", "user_data_stream_malformed_ack_close_failed", error=str(exc))

    def _on_message(self, message: str) -> None:
        now = time.time()
        try:
            payload = json.loads(message)
        except Exception:
            return
        with self._lock:
            self._message_count += 1
            self._last_message_ts = now
        status_code = self._status_code(payload)
        if isinstance(payload, dict) and status_code == 200 and isinstance(payload.get("result"), dict):
            result = payload.get("result") or {}
            if "subscriptionId" in result:
                try:
                    subscription_id = int(result["subscriptionId"])
                except (TypeError, ValueError, OverflowError):
                    self._reject_malformed_subscription_ack(payload, "invalid_subscription_id")
                    return
                with self._lock:
                    response_id = str(payload.get("id") or "")
                    expected_id = self._subscription_request_id
                    if expected_id and response_id != expected_id:
                        self._emit(
                            "warning",
                            "user_data_stream_unexpected_subscription_ack",
                            response_id=response_id,
                            expected_id=expected_id,
                        )
                        return
                    self._cancel_subscription_timer_locked()
                    self._subscription_id = subscription_id
                    self._subscribed = True
                    self._subscription_request_id = ""
                    self._subscription_sent_monotonic = 0.0
                self._emit("info", "user_data_stream_subscribed", subscription_id=result.get("subscriptionId"))
                return
        if isinstance(payload, dict) and status_code in {418, 429}:
            with self._lock:
                self._last_error = json.dumps(payload, default=str)
                self._cancel_subscription_timer_locked()
                self._subscription_request_id = ""
                self._subscription_sent_monotonic = 0.0
            self._arm_rate_limit_cooldown(status_code, payload)
            with self._lock:
                ws = self._ws
            if ws is not None:
                try:
                    ws.close()
                except Exception as exc:
                    self._emit("warning", "user_data_stream_rate_limit_close_failed", error=str(exc))
            return
        if isinstance(payload, dict) and payload.get("status") and status_code != 200:
            with self._lock:
                self._last_error = json.dumps(payload, default=str)
                self._cancel_subscription_timer_locked()
                self._subscription_request_id = ""
                self._subscription_sent_monotonic = 0.0
                self._subscribed = False
                ws = self._ws
            self._emit("error", "user_data_stream_subscribe_or_session_error", payload=payload)
            # The subscription request is not retried on the same session. Close
            # it so the worker reconnects and signs a fresh timestamped request.
            if ws is not None:
                try:
                    ws.close()
                except Exception as exc:
                    self._emit("warning", "user_data_stream_error_close_failed", error=str(exc))
            return
        event = self._normalize_event(payload)
        if not event:
            return
        event_type = str(event.get("e", ""))
        with self._lock:
            self._events.append(event)
            self._last_event_ts = now
        if event_type == "executionReport":
            self._handle_execution_report(event)
        elif event_type == "listStatus":
            self._handle_list_status(event)
        elif event_type in {"outboundAccountPosition", "balanceUpdate"}:
            with self._lock:
                self._balance_event_count += 1
            self._emit("info", "user_data_balance_event", event_type=event_type, event_time=event.get("E"))
        else:
            self._emit("info", "user_data_stream_event", event_type=event_type, payload=event)

    def _handle_execution_report(self, event: Dict[str, Any]) -> None:
        normalized = {
            "symbol": event.get("s"),
            "order_id": event.get("i"),
            "client_order_id": event.get("c"),
            # Binance may assign a new cancel-request client id in ``c`` and
            # report the order's prior identity in ``C``. Both identities must
            # resolve to the same newest lifecycle event; otherwise a cached NEW
            # row can shadow the later CANCELED row forever.
            "original_client_order_id": event.get("C"),
            "side": event.get("S"),
            "order_type": event.get("o"),
            "execution_type": event.get("x"),
            "status": event.get("X"),
            "time_in_force": event.get("f"),
            "orig_qty": event.get("q"),
            "price": event.get("p"),
            "last_executed_qty": event.get("l"),
            "executed_qty": event.get("z"),
            "last_executed_price": event.get("L"),
            "last_quote_qty": event.get("Y"),
            "cummulative_quote_qty": event.get("Z"),
            "last_commission": event.get("n"),
            "last_commission_asset": event.get("N"),
            "trade_id": event.get("t"),
            "order_list_id": event.get("g"),
            "event_time_ms": event.get("E"),
            "transaction_time_ms": event.get("T"),
            "raw": event,
            "received_ts": time.time(),
        }
        cid = str(normalized.get("client_order_id") or "")
        original_cid = str(normalized.get("original_client_order_id") or "")
        oid = str(normalized.get("order_id") or "")
        with self._lock:
            self._execution_report_count += 1
            fill_rows: list[Dict[str, Any]] = []
            if oid and oid != "None":
                fill_rows = self._fills_by_order_id.setdefault(oid, [])
            elif cid:
                fill_rows = self._fills_by_client_id.setdefault(cid, [])
            if str(normalized.get("execution_type") or "") == "TRADE" and str(normalized.get("last_executed_qty") or "0") not in {"", "0", "0.0"}:
                fill = {
                    "price": normalized.get("last_executed_price") or "0",
                    "qty": normalized.get("last_executed_qty") or "0",
                    "quoteQty": normalized.get("last_quote_qty") or "0",
                    "commission": normalized.get("last_commission") or "0",
                    "commissionAsset": normalized.get("last_commission_asset") or "",
                    "tradeId": normalized.get("trade_id"),
                    "time": normalized.get("transaction_time_ms") or normalized.get("event_time_ms"),
                }
                # Deduplicate reconnect/replay events by trade id when possible.
                trade_id = str(fill.get("tradeId") or "")
                if not trade_id or not any(str(row.get("tradeId") or "") == trade_id for row in fill_rows):
                    fill_rows.append(fill)
            normalized["fills"] = list(fill_rows)
            client_aliases = {value for value in (cid, original_cid) if value and value != "None"}
            for client_alias in client_aliases:
                existing = self._orders_by_client_id.get(client_alias)
                if existing is None or self._order_event_sort_key(normalized) >= self._order_event_sort_key(existing):
                    self._orders_by_client_id[client_alias] = normalized
                if fill_rows:
                    self._fills_by_client_id[client_alias] = fill_rows
            if oid and oid != "None":
                existing = self._orders_by_order_id.get(oid)
                if existing is None or self._order_event_sort_key(normalized) >= self._order_event_sort_key(existing):
                    self._orders_by_order_id[oid] = normalized
                if fill_rows:
                    self._fills_by_order_id[oid] = fill_rows
            self._prune_order_caches_locked(normalized["received_ts"])
        self._emit(
            "info",
            "user_data_execution_report",
            symbol=normalized.get("symbol"),
            order_id=normalized.get("order_id"),
            client_order_id=cid,
            original_client_order_id=original_cid,
            side=normalized.get("side"),
            execution_type=normalized.get("execution_type"),
            status=normalized.get("status"),
            executed_qty=normalized.get("executed_qty"),
            cumulative_quote_qty=normalized.get("cummulative_quote_qty"),
            last_commission=normalized.get("last_commission"),
            last_commission_asset=normalized.get("last_commission_asset"),
            accumulated_fill_count=len(normalized.get("fills") or []),
            transaction_time_ms=normalized.get("transaction_time_ms"),
        )

    @staticmethod
    def _order_event_sort_key(event: Dict[str, Any]) -> tuple[float, float, int, float]:
        """Order exchange events by exchange time and terminality.

        Reconnects can replay an older NEW/PARTIALLY_FILLED event after a terminal
        event. Receipt time alone would regress the cache, so exchange timestamps
        are authoritative and terminal status wins exact-timestamp ties.
        """
        status_rank = {
            "NEW": 1,
            "PENDING_NEW": 1,
            "PARTIALLY_FILLED": 2,
            "PENDING_CANCEL": 3,
            "CANCELED": 4,
            "REJECTED": 4,
            "EXPIRED": 4,
            "EXPIRED_IN_MATCH": 4,
            "FILLED": 5,
        }
        event_time = float(event.get("event_time_ms") or 0.0)
        transaction_time = float(event.get("transaction_time_ms") or 0.0)
        status = str(event.get("status") or "").upper()
        received_ts = float(event.get("received_ts") or 0.0)
        return event_time, transaction_time, status_rank.get(status, 0), received_ts

    def _handle_list_status(self, event: Dict[str, Any]) -> None:
        order_list_id = str(event.get("g") or event.get("orderListId") or "")
        with self._lock:
            self._list_status_count += 1
            if order_list_id:
                self._lists_by_order_list_id[order_list_id] = {"raw": event, "received_ts": time.time()}
            self._prune_order_caches_locked()
        self._emit(
            "info",
            "user_data_list_status",
            symbol=event.get("s"),
            order_list_id=order_list_id,
            list_status_type=event.get("l"),
            list_order_status=event.get("L"),
            contingency_type=event.get("c"),
        )

    def get_order_event(self, *, order_id: Optional[int] = None, client_order_id: Optional[str] = None) -> Optional[Dict[str, Any]]:
        with self._lock:
            candidates: list[Dict[str, Any]] = []
            if client_order_id:
                row = self._orders_by_client_id.get(str(client_order_id))
                if row:
                    candidates.append(row)
            if order_id is not None:
                row = self._orders_by_order_id.get(str(order_id))
                if row:
                    candidates.append(row)
            if candidates:
                return dict(max(candidates, key=self._order_event_sort_key))
        return None

    @staticmethod
    def event_as_rest_order(event: Dict[str, Any]) -> Dict[str, Any]:
        original_client_order_id = str(event.get("original_client_order_id") or "")
        current_client_order_id = str(event.get("client_order_id") or "")
        return {
            "symbol": event.get("symbol"),
            "orderId": event.get("order_id"),
            # Preserve the bot-owned order identity through cancel events. The
            # newly assigned cancel request id remains available for audit.
            "clientOrderId": original_client_order_id or current_client_order_id,
            "origClientOrderId": original_client_order_id,
            "cancelClientOrderId": current_client_order_id if original_client_order_id else "",
            "side": event.get("side"),
            "type": event.get("order_type"),
            "status": event.get("status"),
            "timeInForce": event.get("time_in_force"),
            "origQty": event.get("orig_qty") or "0",
            "executedQty": event.get("executed_qty") or "0",
            "price": event.get("price") or event.get("last_executed_price") or "0",
            "cummulativeQuoteQty": event.get("cummulative_quote_qty") or "0",
            "cumulativeQuoteQty": event.get("cummulative_quote_qty") or "0",
            "orderListId": event.get("order_list_id"),
            "transactTime": event.get("transaction_time_ms") or event.get("event_time_ms"),
            "updateTime": event.get("event_time_ms"),
            "fills": list(event.get("fills") or []),
            "_source": "user_data_execution_report",
            "_received_ts": event.get("received_ts"),
        }

    def status(self) -> Dict[str, Any]:
        with self._lock:
            now = time.time()
            return {
                "enabled": self.enabled,
                "started": self._started,
                "connected": self._connected,
                "subscribed": self._subscribed,
                "subscription_id": self._subscription_id,
                "subscription_request_pending": bool(self._subscription_request_id),
                "subscription_request_age_sec": round(time.monotonic() - self._subscription_sent_monotonic, 3) if self._subscription_sent_monotonic else None,
                "subscription_ack_timeout_sec": self.subscription_ack_timeout_sec,
                "subscription_ack_timeout_count": self._subscription_ack_timeout_count,
                "last_message_age_sec": round(now - self._last_message_ts, 3) if self._last_message_ts else None,
                "last_event_age_sec": round(now - self._last_event_ts, 3) if self._last_event_ts else None,
                "last_error": self._last_error,
                "connect_count": self._connect_count,
                "message_count": self._message_count,
                "execution_report_count": self._execution_report_count,
                "list_status_count": self._list_status_count,
                "balance_event_count": self._balance_event_count,
                "tracked_orders": len(self._orders_by_order_id),
                "tracked_client_orders": len(self._orders_by_client_id),
                "tracked_order_limit": self.max_tracked_orders,
                "order_retention_sec": self.order_retention_sec,
                "tracked_order_lists": len(self._lists_by_order_list_id),
                "tracked_order_list_limit": self.max_tracked_lists,
                "cache_prune_count": self._cache_prune_count,
                "rate_limit_cooldown_until_ts": max(self._rate_limit_cooldown_until_ts, self._external_cooldown_until()),
                "rate_limit_cooldown_remaining_sec": round(self._cooldown_remaining(), 3),
                "rate_limit_reason": self._rate_limit_reason,
            }
