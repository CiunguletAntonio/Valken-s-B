import json
import ssl
import threading
import time
from collections import deque
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Any, Callable, Deque, Dict, Iterable, List, Optional, Set, Tuple


LogFn = Callable[..., None]
PricePoint = Tuple[float, Decimal, Decimal, Decimal, str]


@dataclass
class PriceHistoryBucket:
    """Bounded time coverage without retaining every high-frequency frame."""

    index: int
    first: PricePoint
    last: PricePoint
    low: PricePoint
    high: PricePoint

    def record(self, point: PricePoint) -> None:
        self.last = point
        if point[1] < self.low[1]:
            self.low = point
        if point[1] > self.high[1]:
            self.high = point


@dataclass
class PriceSnapshot:
    symbol: str
    last_price: Decimal
    bid: Decimal
    ask: Decimal
    update_ts: float
    source: str


class MarketStreamCache:
    """Thread-safe Binance Spot WebSocket market cache.

    V8.23.17 keeps the broad miniTicker cache and adds focused
    aggTrade tape + partial depth streams for the current watchlist. The slow
    strategy decides what is interesting; live tape and micro-book decide
    whether BUY is executable now.
    """

    def __init__(
        self,
        *,
        enabled: bool,
        base_url: str,
        stale_sec: float,
        reconnect_sec: float,
        ssl_verify: bool = True,
        ca_bundle: str = "auto",
        history_sec: float = 180.0,
        max_history_points_per_symbol: int = 720,
        live_tape_enabled: bool = True,
        live_tape_max_symbols: int = 40,
        live_tape_history_sec: float = 180.0,
        live_tape_max_points_per_symbol: int = 1000,
        live_depth_enabled: bool = True,
        live_depth_max_symbols: int = 16,
        live_depth_levels: int = 5,
        live_depth_update_ms: int = 100,
        live_depth_history_sec: float = 180.0,
        live_depth_max_points_per_symbol: int = 720,
        watchlist_stability_min_sec: float = 12.0,
        watchlist_overlap_hold_ratio: float = 0.80,
        watchlist_debounce_log_sec: float = 60.0,
        tape_symbol_warmup_sec: float = 8.0,
        depth_symbol_warmup_sec: float = 2.0,
        stream_control_max_per_sec: int = 3,
        stream_control_ack_timeout_sec: float = 10.0,
        depth_processor_idle_sec: float = 0.02,
        depth_processor_lag_warn_sec: float = 0.50,
        depth_client_ping_interval_sec: float = 0.0,
        depth_client_ping_timeout_sec: float = 0.0,
        log: Optional[Callable[..., None]] = None,
    ) -> None:
        self.enabled = bool(enabled)
        self.base_url = (base_url or "wss://stream.binance.com:9443").rstrip("/")
        self.stale_sec = max(1.0, float(stale_sec or 5.0))
        self.reconnect_sec = max(1.0, float(reconnect_sec or 5.0))
        self.ssl_verify = bool(ssl_verify)
        self.ca_bundle = (ca_bundle or "auto").strip()
        self._log = log
        self._lock = threading.RLock()
        self.history_sec = max(10.0, float(history_sec or 180.0))
        self.max_history_points_per_symbol = max(20, int(max_history_points_per_symbol or 720))
        self.live_tape_enabled = bool(live_tape_enabled)
        self.live_tape_max_symbols = max(1, int(live_tape_max_symbols or 40))
        self.live_tape_history_sec = max(10.0, float(live_tape_history_sec or 180.0))
        self.live_tape_max_points_per_symbol = max(20, int(live_tape_max_points_per_symbol or 1000))
        self.live_depth_enabled = bool(live_depth_enabled)
        self.live_depth_max_symbols = max(1, int(live_depth_max_symbols or 40))
        self.live_depth_levels = min(20, max(5, int(live_depth_levels or 5)))
        if self.live_depth_levels not in {5, 10, 20}:
            self.live_depth_levels = 5
        self.live_depth_update_ms = 100 if int(live_depth_update_ms or 100) <= 100 else 1000
        self.live_depth_history_sec = max(10.0, float(live_depth_history_sec or 180.0))
        self.live_depth_max_points_per_symbol = max(20, int(live_depth_max_points_per_symbol or 720))
        self.watchlist_stability_min_sec = max(0.0, float(watchlist_stability_min_sec or 0.0))
        self.watchlist_overlap_hold_ratio = min(1.0, max(0.0, float(watchlist_overlap_hold_ratio or 0.0)))
        self.watchlist_debounce_log_sec = max(1.0, float(watchlist_debounce_log_sec or 60.0))
        self.tape_symbol_warmup_sec = max(0.0, float(tape_symbol_warmup_sec or 0.0))
        self.depth_symbol_warmup_sec = max(0.0, float(depth_symbol_warmup_sec or 0.0))
        # Binance counts JSON control frames together with ping/pong traffic. Keep
        # two messages/second of headroom below the documented 5 msg/s limit
        # because Binance counts both client PING and server-PING PONG frames.
        self.stream_control_max_per_sec = min(3, max(1, int(stream_control_max_per_sec or 3)))
        self.stream_control_ack_timeout_sec = max(1.0, float(stream_control_ack_timeout_sec or 10.0))
        self.depth_processor_idle_sec = min(0.50, max(0.001, float(depth_processor_idle_sec or 0.02)))
        self.depth_processor_lag_warn_sec = max(0.05, float(depth_processor_lag_warn_sec or 0.50))
        self.depth_client_ping_interval_sec = max(0.0, float(depth_client_ping_interval_sec or 0.0))
        self.depth_client_ping_timeout_sec = max(0.0, float(depth_client_ping_timeout_sec or 0.0))
        self._last_watchlist_update_ts = 0.0
        self._last_watchlist_update_reason = ""
        self._prices: Dict[str, PriceSnapshot] = {}
        self._history: Dict[str, Deque[PricePoint]] = {}
        # Keep raw points for exact recent comparisons and at most four
        # representatives per time bucket for older anchors/extrema. Each
        # receiver update is O(1); density cannot silently shorten a 60s window.
        self._history_bucket_limit = max(2, self.max_history_points_per_symbol // 4)
        self._history_bucket_sec = self.history_sec / max(1, self._history_bucket_limit - 2)
        self._history_buckets: Dict[str, Deque[PriceHistoryBucket]] = {}
        self._tape_history: Dict[str, Deque[Dict[str, Any]]] = {}
        self._depth_history: Dict[str, Deque[Dict[str, Any]]] = {}
        self._tape_dropped_through_ts: Dict[str, float] = {}
        self._depth_dropped_through_ts: Dict[str, float] = {}
        self._tape_watchlist: Set[str] = set()
        self._depth_watchlist: Set[str] = set()
        self._tape_symbol_added_ts: Dict[str, float] = {}
        self._depth_symbol_added_ts: Dict[str, float] = {}
        self._tape_subscribed_streams: Set[str] = set()
        self._depth_subscribed_streams: Set[str] = set()
        # A stream is usable only after Binance acknowledges the subscription on
        # the *current* socket generation.  History from an older connection is
        # intentionally retained for audit, but cannot satisfy a live BUY gate.
        self._tape_subscription_ready_ts: Dict[str, float] = {}
        self._depth_subscription_ready_ts: Dict[str, float] = {}
        self._subscription_request_id = 0
        self._tape_connected = False
        self._depth_connected = False
        self._subscription_update_count = 0
        self._subscription_update_failures = 0
        self._subscription_ack_count = 0
        self._subscription_rejection_count = 0
        self._subscription_ack_timeout_count = 0
        self._subscription_reconciliation_requested_count = 0
        self._subscription_reconciliation_success_count = 0
        self._subscription_reconciliation_failure_count = 0
        self._stream_control_timestamps: Dict[str, Deque[float]] = {"tape": deque(), "depth": deque()}
        self._pending_subscription_requests: Dict[int, Dict[str, Any]] = {}
        self._watchlist_debounce_last_log_ts = 0.0
        self._watchlist_debounce_last_fingerprint = ""
        self._watchlist_debounce_suppressed = 0
        self._thread: Optional[threading.Thread] = None
        self._ws: Any = None
        self._tape_thread: Optional[threading.Thread] = None
        self._depth_thread: Optional[threading.Thread] = None
        self._control_thread: Optional[threading.Thread] = None
        self._depth_processor_thread: Optional[threading.Thread] = None
        self._tape_ws: Any = None
        self._depth_ws: Any = None
        self._stop = threading.Event()
        self._tape_reconnect = threading.Event()
        self._depth_reconnect = threading.Event()
        self._depth_pending_event = threading.Event()
        # Coalescing mailbox: at most one pending depth snapshot per symbol.
        # The WebSocket receiver remains fast and never performs Decimal/notional
        # calculations on the ping/pong thread.
        self._depth_pending_latest: Dict[str, Dict[str, Any]] = {}
        self._started = False
        self._market_connected = False
        self._tape_started = False
        self._depth_started = False
        self._market_connection_open_ts = 0.0
        self._tape_connection_open_ts = 0.0
        self._depth_connection_open_ts = 0.0
        self._last_message_ts = 0.0
        self._last_market_data_message_ts = 0.0
        self._last_tape_message_ts = 0.0
        self._last_depth_message_ts = 0.0
        self._last_error = ""
        self._last_tape_error = ""
        self._last_depth_error = ""
        self._connect_count = 0
        self._tape_connect_count = 0
        self._depth_connect_count = 0
        self._message_count = 0
        self._book_update_count = 0
        self._mini_update_count = 0
        self._agg_trade_count = 0
        self._depth_update_count = 0
        self._depth_received_count = 0
        self._depth_coalesced_drop_count = 0
        self._depth_processor_batch_count = 0
        self._depth_processor_error_count = 0
        self._depth_processor_lag_warn_count = 0
        self._depth_processor_last_lag_sec = 0.0
        self._depth_processor_max_lag_sec = 0.0
        self._depth_disconnect_count = 0
        self._depth_last_session_uptime_sec = 0.0
        self._depth_max_session_uptime_sec = 0.0
        self._depth_last_disconnect_ts = 0.0
        self._last_error_log_ts = 0.0
        self._last_error_text = ""
        # Fresh market data and transport liveness have different meanings.
        # A quiet aggTrade subscription is legitimate while server PINGs keep
        # arriving. Binance sends PING every20s; three missed periods establish
        # a bounded transport deadline without client-generated PING traffic.
        self._transport_idle_timeout_sec = max(60.0, self.stream_control_ack_timeout_sec * 2.0)
        self._market_data_idle_timeout_sec = max(10.0, self.stale_sec * 3.0)
        self._transport_open_monotonic: Dict[str, float] = {}
        self._transport_progress_monotonic: Dict[str, float] = {}
        self._market_data_progress_monotonic = 0.0
        self._stalled_reconnect_last_monotonic: Dict[str, float] = {}
        self._stalled_reconnect_attempts: Dict[str, int] = {}
        self._stalled_reconnect_count: Dict[str, int] = {"market": 0, "tape": 0, "depth": 0}
        self._stalled_reconnect_generation: Dict[str, int] = {}
        self._socket_close_workers: Dict[str, threading.Thread] = {}

    def _emit(self, level: str, event: str, **fields: Any) -> None:
        if self._log:
            try:
                self._log(level, event, **fields)
                return
            except Exception:
                pass
        print(json.dumps({"event": event, **fields}, default=str))

    def start(self) -> None:
        if not self.enabled:
            self._emit("info", "websocket_disabled")
            return
        with self._lock:
            market_alive = bool(self._thread is not None and self._thread.is_alive())
            tape_alive = bool(self._tape_thread is not None and self._tape_thread.is_alive())
            depth_alive = bool(self._depth_thread is not None and self._depth_thread.is_alive())
            control_alive = bool(self._control_thread is not None and self._control_thread.is_alive())
            depth_processor_alive = bool(self._depth_processor_thread is not None and self._depth_processor_thread.is_alive())
            required_healthy = (
                market_alive
                and (not self.live_tape_enabled or tape_alive)
                and (not self.live_depth_enabled or (depth_alive and depth_processor_alive))
                and control_alive
            )
            if self._started and required_healthy:
                return
            self._stop.clear()
            self._tape_reconnect.clear()
            self._depth_reconnect.clear()
            market_thread = None
            tape_thread = None
            depth_thread = None
            control_thread = None
            depth_processor_thread = None
            if not market_alive:
                self._thread = threading.Thread(target=self._run_forever, name="botafin-market-stream", daemon=True)
                market_thread = self._thread
            if self.live_tape_enabled and not tape_alive:
                self._tape_thread = threading.Thread(target=self._run_tape_forever, name="botafin-live-tape-stream", daemon=True)
                tape_thread = self._tape_thread
                self._tape_started = True
            if self.live_depth_enabled and not depth_alive:
                self._depth_thread = threading.Thread(target=self._run_depth_forever, name="botafin-live-depth-stream", daemon=True)
                depth_thread = self._depth_thread
                self._depth_started = True
            if self.live_depth_enabled and not depth_processor_alive:
                self._depth_processor_thread = threading.Thread(
                    target=self._run_depth_processor,
                    name="botafin-live-depth-processor",
                    daemon=True,
                )
                depth_processor_thread = self._depth_processor_thread
            if not control_alive:
                self._control_thread = threading.Thread(
                    target=self._run_stream_control_watchdog,
                    name="botafin-stream-control-watchdog",
                    daemon=True,
                )
                control_thread = self._control_thread
            self._started = True
        for thread in (market_thread, tape_thread, depth_thread, depth_processor_thread, control_thread):
            if thread is not None:
                thread.start()
        self._emit(
            "info",
            "websocket_thread_started",
            base_url=self.base_url,
            stale_sec=self.stale_sec,
            ssl_verify=self.ssl_verify,
            ca_bundle=self._resolved_ca_bundle_label(),
            live_tape_enabled=self.live_tape_enabled,
            live_tape_max_symbols=self.live_tape_max_symbols,
            live_depth_enabled=self.live_depth_enabled,
            live_depth_max_symbols=self.live_depth_max_symbols,
            live_depth_levels=self.live_depth_levels,
            live_depth_update_ms=self.live_depth_update_ms,
            depth_processor_idle_sec=self.depth_processor_idle_sec,
            depth_processor_lag_warn_sec=self.depth_processor_lag_warn_sec,
            restarted_missing_workers=not required_healthy,
        )

    def stop(self, join_timeout: float = 10.0) -> None:
        self._stop.set()
        self._depth_pending_event.set()
        for label, ws in (("market", getattr(self, "_ws", None)), ("tape", self._tape_ws), ("depth", self._depth_ws)):
            if ws is None:
                continue
            self._request_socket_close(ws, stream_type=label, reason="shutdown")
        with self._lock:
            close_workers = tuple(("close_" + label, worker) for label, worker in self._socket_close_workers.items())
        for label, thread in (("market", self._thread), ("tape", self._tape_thread), ("depth", self._depth_thread), ("depth_processor", self._depth_processor_thread), ("control", self._control_thread)) + close_workers:
            if thread is None or not thread.is_alive() or thread is threading.current_thread():
                continue
            thread.join(timeout=max(0.0, float(join_timeout)))
            if thread.is_alive():
                self._emit("warning", "websocket_thread_join_timeout", stream=label, join_timeout=join_timeout)
        with self._lock:
            market_alive = bool(self._thread is not None and self._thread.is_alive())
            tape_alive = bool(self._tape_thread is not None and self._tape_thread.is_alive())
            depth_alive = bool(self._depth_thread is not None and self._depth_thread.is_alive())
            control_alive = bool(self._control_thread is not None and self._control_thread.is_alive())
            depth_processor_alive = bool(self._depth_processor_thread is not None and self._depth_processor_thread.is_alive())
            close_alive = any(worker.is_alive() for worker in self._socket_close_workers.values())
            self._started = market_alive or tape_alive or depth_alive or depth_processor_alive or control_alive or close_alive
            self._tape_started = tape_alive
            self._depth_started = depth_alive
            if not market_alive:
                self._ws = None
                self._thread = None
            else:
                self._last_error = self._last_error or "market_stream_stop_join_timeout"
            if not tape_alive:
                self._tape_ws = None
                self._tape_thread = None
            else:
                self._last_tape_error = self._last_tape_error or "live_tape_stop_join_timeout"
            if not depth_alive:
                self._depth_ws = None
                self._depth_thread = None
            else:
                self._last_depth_error = self._last_depth_error or "live_depth_stop_join_timeout"
            if not depth_processor_alive:
                self._depth_processor_thread = None
            else:
                self._last_depth_error = self._last_depth_error or "live_depth_processor_stop_join_timeout"
            if not control_alive:
                self._control_thread = None
            else:
                self._last_error = self._last_error or "stream_control_watchdog_stop_join_timeout"

    def _next_subscription_id_locked(self) -> int:
        self._subscription_request_id += 1
        if self._subscription_request_id >= 2_000_000_000:
            self._subscription_request_id = 1
        return self._subscription_request_id

    @staticmethod
    def _tape_stream_names(symbols: Iterable[str]) -> List[str]:
        return [f"{str(symbol).lower()}@aggTrade" for symbol in symbols if symbol]

    def _depth_stream_names(self, symbols: Iterable[str]) -> List[str]:
        suffix = f"@depth{self.live_depth_levels}"
        if self.live_depth_update_ms <= 100:
            suffix += "@100ms"
        return [f"{str(symbol).lower()}{suffix}" for symbol in symbols if symbol]

    def _reserve_stream_control_slot(self, stream_type: str) -> bool:
        """Reserve a Binance WebSocket control-message slot without burst retries."""
        stream_type = "tape" if stream_type == "tape" else "depth"
        while not self._stop.is_set():
            now = time.monotonic()
            with self._lock:
                history = self._stream_control_timestamps[stream_type]
                while history and now - history[0] >= 1.0:
                    history.popleft()
                if len(history) < self.stream_control_max_per_sec:
                    history.append(now)
                    return True
                wait_sec = max(0.01, 1.0 - (now - history[0]))
            if self._stop.wait(min(wait_sec, 0.25)):
                return False
        return False

    def _clear_pending_stream_controls_locked(self, stream_type: str) -> int:
        request_ids = [
            request_id for request_id, row in self._pending_subscription_requests.items()
            if row.get("stream_type") == stream_type
        ]
        for request_id in request_ids:
            self._pending_subscription_requests.pop(request_id, None)
        return len(request_ids)

    def _send_stream_control(self, ws: Any, method: str, streams: Iterable[str], *, stream_type: str) -> bool:
        method = str(method or "").upper()
        params = [str(item) for item in streams if item]
        if ws is None:
            return False
        if not params and method not in {"LIST_SUBSCRIPTIONS"}:
            return True
        if method == "LIST_SUBSCRIPTIONS":
            with self._lock:
                if any(
                    row.get("stream_type") == stream_type and row.get("method") == "LIST_SUBSCRIPTIONS"
                    for row in self._pending_subscription_requests.values()
                ):
                    return True
        if not self._reserve_stream_control_slot(stream_type):
            return False
        with self._lock:
            request_id = self._next_subscription_id_locked()
            self._pending_subscription_requests[request_id] = {
                "stream_type": stream_type,
                "method": method,
                "streams": list(params),
                "sent_ts": time.monotonic(),
            }
            if method == "LIST_SUBSCRIPTIONS":
                self._subscription_reconciliation_requested_count += 1
        payload = {"method": method, "id": request_id}
        if params:
            payload["params"] = params
        try:
            ws.send(json.dumps(payload, separators=(",", ":")))
            with self._lock:
                self._subscription_update_count += 1
            self._emit(
                "info",
                "live_stream_subscription_update_sent",
                stream_type=stream_type,
                method=method,
                request_id=request_id,
                stream_count=len(params),
                streams=params[:20],
            )
            return True
        except Exception as exc:
            with self._lock:
                self._pending_subscription_requests.pop(request_id, None)
                self._subscription_update_failures += 1
            self._emit(
                "warning",
                "live_stream_subscription_update_failed",
                stream_type=stream_type,
                method=method,
                request_id=request_id,
                stream_count=len(params),
                error=str(exc),
            )
            return False

    def _handle_stream_control_response(self, payload: Any, *, stream_type: str) -> bool:
        if not isinstance(payload, dict) or "id" not in payload:
            return False
        try:
            request_id = int(payload["id"])
        except (TypeError, ValueError):
            return False
        with self._lock:
            pending = self._pending_subscription_requests.get(request_id)
            if not pending or pending.get("stream_type") != stream_type:
                return False
            self._pending_subscription_requests.pop(request_id, None)
        error_payload = payload.get("error")
        rejected = bool(error_payload) or (payload.get("code") not in (None, 0))
        if rejected:
            with self._lock:
                self._subscription_rejection_count += 1
                self._subscription_update_failures += 1
                if stream_type == "tape":
                    self._last_tape_error = f"subscription_rejected:{payload}"
                    ws = self._tape_ws
                    self._tape_reconnect.set()
                else:
                    self._last_depth_error = f"subscription_rejected:{payload}"
                    ws = self._depth_ws
                    self._depth_reconnect.set()
            self._emit(
                "warning", "live_stream_subscription_rejected",
                stream_type=stream_type, request_id=request_id, response=payload,
            )
            try:
                if ws is not None:
                    ws.close()
            except Exception:
                pass
            return True
        method = str(pending.get("method") or "").upper()
        streams = {str(item) for item in pending.get("streams", []) if item}
        ack_ts = time.time()
        if method == "LIST_SUBSCRIPTIONS":
            raw_result = payload.get("result")
            actual_streams = {str(item) for item in raw_result if item} if isinstance(raw_result, list) else set()
            with self._lock:
                target = self._tape_subscribed_streams if stream_type == "tape" else self._depth_subscribed_streams
                ready_map = self._tape_subscription_ready_ts if stream_type == "tape" else self._depth_subscription_ready_ts
                desired_symbols = self._tape_watchlist if stream_type == "tape" else self._depth_watchlist
                desired_streams = set(self._tape_stream_names(desired_symbols)) if stream_type == "tape" else set(self._depth_stream_names(desired_symbols))
                target.clear()
                target.update(actual_streams)
                for symbol in list(ready_map):
                    stream_name = self._tape_stream_names([symbol])[0] if stream_type == "tape" else self._depth_stream_names([symbol])[0]
                    if stream_name not in actual_streams or stream_name not in desired_streams:
                        ready_map.pop(symbol, None)
                for stream_name in actual_streams & desired_streams:
                    symbol = stream_name.split("@", 1)[0].upper()
                    if symbol:
                        ready_map[symbol] = ack_ts
                add_needed = desired_streams - actual_streams
                remove_needed = actual_streams - desired_streams
                self._subscription_ack_count += 1
                self._subscription_reconciliation_success_count += 1
                if stream_type == "tape":
                    self._last_tape_error = ""
                    ws = self._tape_ws
                else:
                    self._last_depth_error = ""
                    ws = self._depth_ws
            self._emit(
                "info", "live_stream_subscription_reconciled",
                stream_type=stream_type, request_id=request_id,
                actual_stream_count=len(actual_streams), desired_stream_count=len(desired_streams),
                add_needed_count=len(add_needed), remove_needed_count=len(remove_needed),
            )
            ok = True
            if add_needed:
                ok = self._send_stream_control(ws, "SUBSCRIBE", sorted(add_needed), stream_type=stream_type) and ok
            if remove_needed:
                ok = self._send_stream_control(ws, "UNSUBSCRIBE", sorted(remove_needed), stream_type=stream_type) and ok
            if not ok:
                with self._lock:
                    self._subscription_reconciliation_failure_count += 1
                    if stream_type == "tape":
                        self._last_tape_error = "subscription_reconciliation_corrective_send_failed"
                        self._tape_reconnect.set()
                    else:
                        self._last_depth_error = "subscription_reconciliation_corrective_send_failed"
                        self._depth_reconnect.set()
                try:
                    if ws is not None:
                        ws.close()
                except Exception:
                    pass
            return True

        corrective_method = ""
        corrective_streams: Set[str] = set()
        with self._lock:
            target = self._tape_subscribed_streams if stream_type == "tape" else self._depth_subscribed_streams
            ready_map = self._tape_subscription_ready_ts if stream_type == "tape" else self._depth_subscription_ready_ts
            desired_symbols = self._tape_watchlist if stream_type == "tape" else self._depth_watchlist
            desired_streams = set(self._tape_stream_names(desired_symbols)) if stream_type == "tape" else set(self._depth_stream_names(desired_symbols))
            if method == "SUBSCRIBE":
                accepted = streams & desired_streams
                stale = streams - desired_streams
                target.update(accepted)
                target.difference_update(stale)
                for stream_name in accepted:
                    symbol = stream_name.split("@", 1)[0].upper()
                    if symbol:
                        ready_map[symbol] = ack_ts
                for stream_name in stale:
                    symbol = stream_name.split("@", 1)[0].upper()
                    if symbol:
                        ready_map.pop(symbol, None)
                if stale:
                    corrective_method = "UNSUBSCRIBE"
                    corrective_streams = stale
            elif method == "UNSUBSCRIBE":
                # The server has removed every acknowledged stream. If the
                # watchlist changed again while the request was in flight,
                # resubscribe the streams that are desired *now* and keep them
                # unavailable until the corrective ACK arrives.
                target.difference_update(streams)
                for stream_name in streams:
                    symbol = stream_name.split("@", 1)[0].upper()
                    if symbol:
                        ready_map.pop(symbol, None)
                needed_again = streams & desired_streams
                if needed_again:
                    corrective_method = "SUBSCRIBE"
                    corrective_streams = needed_again
            self._subscription_ack_count += 1
            ws = self._tape_ws if stream_type == "tape" else self._depth_ws
        self._emit(
            "info", "live_stream_subscription_acknowledged",
            stream_type=stream_type, method=method, request_id=request_id, stream_count=len(streams),
            corrective_method=corrective_method or None, corrective_stream_count=len(corrective_streams),
        )
        if corrective_method and corrective_streams:
            if not self._send_stream_control(ws, corrective_method, sorted(corrective_streams), stream_type=stream_type):
                with self._lock:
                    self._subscription_update_failures += 1
                    if stream_type == "tape":
                        self._last_tape_error = "subscription_ack_reconciliation_failed"
                        self._tape_reconnect.set()
                    else:
                        self._last_depth_error = "subscription_ack_reconciliation_failed"
                        self._depth_reconnect.set()
                try:
                    if ws is not None:
                        ws.close()
                except Exception:
                    pass
        return True

    def _check_stream_control_timeouts(self, *, stream_type: str) -> bool:
        """Reconcile uncertain subscription ACKs before tearing down the socket.

        V8.23.40 closed the depth connection immediately when SUBSCRIBE or
        UNSUBSCRIBE ACKs were not observed within the timeout. Live logs showed
        this was a major source of self-inflicted depth outages. Binance exposes
        LIST_SUBSCRIPTIONS on the same socket, so V8.23.41 first asks the server
        for authoritative subscription state and only reconnects if *that*
        reconciliation also cannot be confirmed.
        """
        now = time.monotonic()
        with self._lock:
            expired = [
                (request_id, dict(row))
                for request_id, row in self._pending_subscription_requests.items()
                if row.get("stream_type") == stream_type
                and now - float(row.get("sent_ts") or now) >= self.stream_control_ack_timeout_sec
            ]
            for request_id, _row in expired:
                self._pending_subscription_requests.pop(request_id, None)
            if not expired:
                return False
            self._subscription_ack_timeout_count += len(expired)
            self._subscription_update_failures += len(expired)
            ws = self._tape_ws if stream_type == "tape" else self._depth_ws
            query_failed = any(str(row.get("method") or "").upper() == "LIST_SUBSCRIPTIONS" for _rid, row in expired)
            if query_failed:
                self._subscription_reconciliation_failure_count += 1
                if stream_type == "tape":
                    self._last_tape_error = "subscription_reconciliation_timeout"
                    self._tape_reconnect.set()
                else:
                    self._last_depth_error = "subscription_reconciliation_timeout"
                    self._depth_reconnect.set()
            else:
                if stream_type == "tape":
                    self._last_tape_error = "subscription_ack_timeout_reconciling"
                else:
                    self._last_depth_error = "subscription_ack_timeout_reconciling"
        self._emit(
            "warning", "live_stream_subscription_ack_timeout",
            stream_type=stream_type,
            request_ids=[request_id for request_id, _ in expired],
            timed_out_methods=[str(row.get("method") or "") for _rid, row in expired],
            timeout_sec=self.stream_control_ack_timeout_sec,
            recovery_action="reconnect" if query_failed else "list_subscriptions_reconcile",
        )
        if not query_failed:
            if self._send_stream_control(ws, "LIST_SUBSCRIPTIONS", [], stream_type=stream_type):
                return True
            with self._lock:
                self._subscription_reconciliation_failure_count += 1
                if stream_type == "tape":
                    self._last_tape_error = "subscription_reconciliation_query_send_failed"
                    self._tape_reconnect.set()
                else:
                    self._last_depth_error = "subscription_reconciliation_query_send_failed"
                    self._depth_reconnect.set()
        if ws is not None:
            self._request_socket_close(ws, stream_type=stream_type, reason="subscription_reconciliation_failed")
        return True

    def _apply_live_subscription_delta(
        self,
        *,
        ws: Any,
        connected: bool,
        old_symbols: Set[str],
        new_symbols: Set[str],
        stream_type: str,
    ) -> bool:
        if not connected or ws is None:
            return True
        if stream_type == "tape":
            added_streams = self._tape_stream_names(sorted(new_symbols - old_symbols))
            removed_streams = self._tape_stream_names(sorted(old_symbols - new_symbols))
        else:
            added_streams = self._depth_stream_names(sorted(new_symbols - old_symbols))
            removed_streams = self._depth_stream_names(sorted(old_symbols - new_symbols))
        # Two control messages at most, safely below Binance's 5-message/sec limit.
        ok_add = self._send_stream_control(ws, "SUBSCRIBE", added_streams, stream_type=stream_type)
        ok_remove = self._send_stream_control(ws, "UNSUBSCRIBE", removed_streams, stream_type=stream_type)
        return bool(ok_add and ok_remove)

    def _emit_watchlist_debounce(self, *, reason: str, note: str = "", **fields: Any) -> None:
        fingerprint = json.dumps({
            "reason": str(reason or ""),
            "note": str(note or ""),
            "proposed_added": fields.get("proposed_added", []),
            "proposed_removed": fields.get("proposed_removed", []),
        }, sort_keys=True, default=str)
        now = time.time()
        with self._lock:
            # The proposed list changes frequently during broad scans. Logging
            # every distinct fingerprint produced tens of thousands of INFO
            # records and starved the audit writer. Bound the event rate even
            # when the proposed set changes; the next emitted row carries the
            # latest state plus the suppression count.
            if now - self._watchlist_debounce_last_log_ts < self.watchlist_debounce_log_sec:
                self._watchlist_debounce_suppressed += 1
                return
            suppressed = self._watchlist_debounce_suppressed
            self._watchlist_debounce_suppressed = 0
            self._watchlist_debounce_last_fingerprint = fingerprint
            self._watchlist_debounce_last_log_ts = now
        self._emit(
            "info", "live_watchlist_update_debounced", reason=reason, note=note or None,
            suppressed_unchanged_repeats=suppressed, **fields,
        )

    def set_tape_watchlist(self, symbols: Iterable[str], *, reason: str = "selection_watchlist") -> None:
        """Update aggTrade/depth subscriptions without tearing down healthy sockets.

        Binance Spot streams support live SUBSCRIBE/UNSUBSCRIBE. Earlier versions
        closed both sockets for every material watchlist change, creating several
        seconds of self-inflicted stale tape exactly when a finalist appeared. The
        desired watchlist is now changed in place; reconnect is only a recovery path
        when the control message itself cannot be sent.
        """
        cleaned: List[str] = []
        for sym in symbols:
            value = str(sym or "").upper().strip()
            if value and value not in cleaned:
                cleaned.append(value)
            if len(cleaned) >= self.live_tape_max_symbols:
                break
        new_set = set(cleaned)
        now = time.time()
        critical_reason = any(token in str(reason or "").lower() for token in (
            "trade_candidate_selected", "pre_buy", "active_trade", "active_pin", "position",
        ))
        with self._lock:
            old_tape_set = set(self._tape_watchlist)
            old_depth_set = set(self._depth_watchlist)
            if old_tape_set and "trade_candidate_selected" not in str(reason or "").lower():
                for sym in sorted(old_tape_set):
                    if sym not in cleaned and len(cleaned) < self.live_tape_max_symbols:
                        cleaned.append(sym)
                new_set = set(cleaned)
            new_depth_set = set(cleaned[: self.live_depth_max_symbols])
            if new_set == old_tape_set and new_depth_set == old_depth_set:
                return
            overlap = len(old_tape_set & new_set) / max(1, len(old_tape_set | new_set)) if old_tape_set and new_set else 0.0
            elapsed = now - self._last_watchlist_update_ts if self._last_watchlist_update_ts else 999999.0
            added_symbols = new_set - old_tape_set
            removed_symbols = old_tape_set - new_set
            material_added = len(added_symbols)
            if not critical_reason and old_tape_set and elapsed < self.watchlist_stability_min_sec:
                self._emit_watchlist_debounce(
                    reason=reason,
                    elapsed_sec=round(elapsed, 3), overlap_ratio=round(overlap, 3),
                    current_count=len(old_tape_set), proposed_count=len(new_set),
                    proposed_added=sorted(added_symbols)[:10], proposed_removed=sorted(removed_symbols)[:10],
                )
                return
            if (
                not critical_reason and old_tape_set
                and overlap >= self.watchlist_overlap_hold_ratio
                and material_added <= max(2, int(self.live_tape_max_symbols * 0.10))
                # Minor overlap changes must not freeze a newcomer or a depth
                # priority rotation indefinitely. Reuse existing stabilization
                # and per-symbol warm-up budgets as an explicit bounded hold.
                and elapsed < max(
                    self.watchlist_stability_min_sec,
                    self.tape_symbol_warmup_sec,
                    self.depth_symbol_warmup_sec,
                )
            ):
                self._emit_watchlist_debounce(
                    reason=reason,
                    elapsed_sec=round(elapsed, 3), overlap_ratio=round(overlap, 3),
                    current_count=len(old_tape_set), proposed_count=len(new_set),
                    proposed_added=sorted(added_symbols)[:10], proposed_removed=sorted(removed_symbols)[:10],
                    note="minor_overlap_change_held_to_preserve_history",
                )
                return
            self._tape_watchlist = new_set
            self._depth_watchlist = new_depth_set
            for symbol in new_set - old_tape_set:
                self._tape_symbol_added_ts[symbol] = now
            for symbol in old_tape_set - new_set:
                self._tape_symbol_added_ts.pop(symbol, None)
            for symbol in new_depth_set - old_depth_set:
                self._depth_symbol_added_ts[symbol] = now
            for symbol in old_depth_set - new_depth_set:
                self._depth_symbol_added_ts.pop(symbol, None)
            self._last_watchlist_update_ts = now
            self._last_watchlist_update_reason = str(reason or "")
            tape_ws = self._tape_ws
            depth_ws = self._depth_ws
            tape_connected = self._tape_connected
            depth_connected = self._depth_connected

        tape_ok = self._apply_live_subscription_delta(
            ws=tape_ws, connected=tape_connected, old_symbols=old_tape_set,
            new_symbols=new_set, stream_type="tape",
        )
        depth_ok = self._apply_live_subscription_delta(
            ws=depth_ws, connected=depth_connected, old_symbols=old_depth_set,
            new_symbols=new_depth_set, stream_type="depth",
        )
        if not tape_ok and tape_ws is not None:
            self._tape_reconnect.set()
            try:
                tape_ws.close()
            except Exception:
                pass
        if not depth_ok and depth_ws is not None:
            self._depth_reconnect.set()
            try:
                depth_ws.close()
            except Exception:
                pass
        self._emit(
            "info", "live_tape_watchlist_updated", reason=reason,
            added=sorted(new_set - old_tape_set), removed=sorted(old_tape_set - new_set),
            count=len(new_set), symbols=cleaned[:20], overlap_ratio=round(overlap, 3),
            update_mode="dynamic_subscription" if tape_connected else "subscribe_on_connect",
        )
        if self.live_depth_enabled:
            self._emit(
                "info", "live_depth_watchlist_updated", reason=reason,
                added=sorted(new_depth_set - old_depth_set), removed=sorted(old_depth_set - new_depth_set),
                count=len(new_depth_set), symbols=sorted(new_depth_set)[:20],
                update_mode="dynamic_subscription" if depth_connected else "subscribe_on_connect",
            )

    def _stream_url(self) -> str:
        # Reuse the same canonical endpoint builder as tape/depth.  Configured
        # bases ending in /ws or /stream are both accepted by the live endpoint
        # preflight; blindly appending /stream here previously produced
        # /ws/stream or /stream/stream for the broad miniTicker connection.
        return f"{self._dynamic_stream_url()}?streams=!miniTicker@arr"

    def _dynamic_stream_url(self) -> str:
        """Use Binance's combined-stream endpoint for dynamic subscriptions.

        Partial book-depth payloads do not carry a symbol in raw mode.  The
        combined `/stream` envelope includes the subscribed stream name, which
        is required to attribute one multi-symbol depth connection safely.
        """
        base = self.base_url.rstrip("/")
        if base.endswith("/stream"):
            return base
        if base.endswith("/ws"):
            base = base[:-3].rstrip("/")
        return f"{base}/stream"

    def _tape_stream_url(self, symbols: Iterable[str] = ()) -> str:
        return self._dynamic_stream_url()

    def _depth_stream_url(self, symbols: Iterable[str] = ()) -> str:
        return self._dynamic_stream_url()

    def _resolved_ca_bundle_label(self) -> str:
        if not self.ssl_verify:
            return "ssl_verification_disabled"
        if self.ca_bundle and self.ca_bundle.lower() not in {"auto", "certifi"}:
            return self.ca_bundle
        return "certifi_auto"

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
                self._emit("warning", "websocket_certifi_unavailable", error=str(exc))
        if ca_path:
            sslopt["ca_certs"] = ca_path
        return sslopt

    def _stream_socket_locked(self, stream_type: str) -> Any:
        return self._ws if stream_type == "market" else self._tape_ws if stream_type == "tape" else self._depth_ws

    def _stream_generation_locked(self, stream_type: str) -> int:
        return self._connect_count if stream_type == "market" else self._tape_connect_count if stream_type == "tape" else self._depth_connect_count

    def _record_transport_open_locked(self, stream_type: str) -> None:
        now = time.monotonic()
        self._transport_open_monotonic[stream_type] = now
        self._transport_progress_monotonic[stream_type] = now
        self._stalled_reconnect_generation.pop(stream_type, None)
        if stream_type == "market":
            self._market_data_progress_monotonic = now

    def _mark_transport_progress(self, stream_type: str, ws: Any = None, *, market_data: bool = False) -> bool:
        with self._lock:
            if ws is not None and self._stream_socket_locked(stream_type) is not ws:
                return False
            now = time.monotonic()
            self._transport_progress_monotonic[stream_type] = now
            self._stalled_reconnect_attempts[stream_type] = 0
            if market_data:
                self._market_data_progress_monotonic = now
                self._last_market_data_message_ts = time.time()
        return True

    def _dispatch_socket_callback(self, stream_type: str, ws: Any, callback: Callable[..., None], *args: Any) -> None:
        """Discard delayed callbacks from a socket replaced by a new generation."""
        with self._lock:
            if self._stream_socket_locked(stream_type) is not ws:
                return
        callback(*args)

    def _request_socket_close(self, ws: Any, *, stream_type: str, reason: str) -> bool:
        """Keep close I/O off the watchdog, with at most one closer per stream.

        websocket-client1.9's close timeout covers waiting for a close frame,
        but its initial send can still block on backpressure. Native abort wakes
        the receiver; an asynchronous closer bounds the watchdog even for a
        nonstandard socket implementation whose close/abort never returns.
        """
        with self._lock:
            previous = self._socket_close_workers.get(stream_type)
            if previous is not None and previous.is_alive():
                return False

            def close_socket() -> None:
                try:
                    if hasattr(ws, "keep_running"):
                        ws.keep_running = False
                    transport = getattr(ws, "sock", None)
                    abort = getattr(transport, "abort", None)
                    if callable(abort):
                        abort()
                    try:
                        ws.close(timeout=1)
                    except TypeError:
                        # Compatibility for local fake/adapter implementations
                        # with close() only; execution remains off watchdog.
                        ws.close()
                except Exception as exc:
                    self._emit("warning", "market_stream_socket_close_failed", stream_type=stream_type, reason=reason, error=str(exc))

            worker = threading.Thread(target=close_socket, name="tekel-close-" + stream_type, daemon=True)
            self._socket_close_workers[stream_type] = worker
        worker.start()
        worker.join(timeout=0.01)
        return True

    def _recover_stalled_connections_once(self) -> int:
        """Invalidate stale generations before closing; never hold a lock on I/O.

        Transport progress includes PING/PONG, not just trades. Fresh heartbeats
        do not make stale prices tradable; per-symbol/data freshness gates remain
        unchanged. A failed close is retried with bounded exponential backoff.
        """
        if self._stop.is_set() or not self.enabled:
            return 0
        now = time.monotonic()
        closes: List[Tuple[str, Any, Dict[str, Any]]] = []
        with self._lock:
            for stream_type, enabled, connected in (
                ("market", self.enabled, self._market_connected),
                ("tape", self.live_tape_enabled, self._tape_connected),
                ("depth", self.live_depth_enabled, self._depth_connected),
            ):
                ws = self._stream_socket_locked(stream_type)
                generation = self._stream_generation_locked(stream_type)
                pending = self._stalled_reconnect_generation.get(stream_type) == generation
                if not enabled or ws is None or (not connected and not pending):
                    continue
                opened = self._transport_open_monotonic.get(stream_type)
                if opened is None:
                    # A legacy test/status fixture has no monotonic baseline.
                    # Start measurement now; never infer it from a wall clock.
                    self._record_transport_open_locked(stream_type)
                    continue
                frame_age = max(0.0, now - self._transport_progress_monotonic.get(stream_type, opened))
                data_age = max(0.0, now - self._market_data_progress_monotonic) if stream_type == "market" else None
                transport_stalled = frame_age >= self._transport_idle_timeout_sec
                market_stalled = data_age is not None and data_age >= self._market_data_idle_timeout_sec
                if not pending and not transport_stalled and not market_stalled:
                    continue
                attempts = self._stalled_reconnect_attempts.get(stream_type, 0)
                backoff = min(60.0, self.reconnect_sec * (2.0 ** min(attempts, 4)))
                previous = self._stalled_reconnect_last_monotonic.get(stream_type)
                if previous is not None and now - previous < backoff:
                    continue
                self._stalled_reconnect_attempts[stream_type] = attempts + 1
                self._stalled_reconnect_last_monotonic[stream_type] = now
                self._stalled_reconnect_count[stream_type] += 1
                self._stalled_reconnect_generation[stream_type] = generation
                reason = "market_data_stale" if market_stalled else "transport_no_progress"
                if stream_type == "market":
                    self._market_connected = False
                    self._last_error = "stalled_reconnect_pending:" + reason
                elif stream_type == "tape":
                    self._tape_connected = False
                    self._last_tape_error = "stalled_reconnect_pending:" + reason
                    self._tape_subscribed_streams.clear()
                    self._tape_subscription_ready_ts.clear()
                    self._clear_pending_stream_controls_locked("tape")
                    self._tape_reconnect.set()
                else:
                    self._depth_connected = False
                    self._last_depth_error = "stalled_reconnect_pending:" + reason
                    self._depth_subscribed_streams.clear()
                    self._depth_subscription_ready_ts.clear()
                    self._depth_pending_latest.clear()
                    self._clear_pending_stream_controls_locked("depth")
                    self._depth_reconnect.set()
                closes.append((stream_type, ws, {
                    "generation": generation, "reason": reason,
                    "transport_age_sec": round(frame_age, 4),
                    "market_data_age_sec": round(data_age, 4) if data_age is not None else None,
                    "deadline_sec": self._market_data_idle_timeout_sec if market_stalled else self._transport_idle_timeout_sec,
                    "attempt": attempts + 1, "retry_backoff_sec": backoff,
                }))
        for stream_type, ws, detail in closes:
            self._emit("warning", "market_stream_stalled_reconnect_requested", stream_type=stream_type, **detail)
            self._request_socket_close(ws, stream_type=stream_type, reason=str(detail["reason"]))
        return len(closes)

    def _run_stream_control_watchdog(self) -> None:
        """Expire missing SUBSCRIBE/UNSUBSCRIBE ACKs even on a silent socket.

        V8.23.8 checked ACK deadlines only from message callbacks.  A connection
        that stopped delivering frames could therefore remain pending forever,
        because no callback existed to run the timeout check.  This independent
        watchdog makes recovery time-bounded and closes the affected socket.
        """
        interval = max(0.10, min(0.50, self.stream_control_ack_timeout_sec / 4.0))
        while not self._stop.is_set():
            self._recover_stalled_connections_once()
            if self.live_tape_enabled:
                self._check_stream_control_timeouts(stream_type="tape")
            if self.live_depth_enabled:
                self._check_stream_control_timeouts(stream_type="depth")
            if self._stop.wait(interval):
                break

    def _run_forever(self) -> None:
        try:
            import websocket  # type: ignore
        except Exception as exc:
            with self._lock:
                self._last_error = str(exc)
                self._started = False
                if self._thread is threading.current_thread():
                    self._thread = None
            self._emit("error", "websocket_dependency_missing", error=str(exc), package="websocket-client")
            return
        while not self._stop.is_set():
            url = self._stream_url()
            self._emit("info", "websocket_connecting", url=url)
            try:
                ws = websocket.WebSocketApp(
                    url,
                    on_open=lambda opened_ws: self._dispatch_socket_callback("market", opened_ws, self._on_open),
                    on_message=lambda active_ws, msg: self._dispatch_socket_callback("market", active_ws, self._on_message, msg),
                    on_error=lambda active_ws, err: self._dispatch_socket_callback("market", active_ws, self._on_error, err),
                    on_close=lambda active_ws, code, msg: self._dispatch_socket_callback("market", active_ws, self._on_close, code, msg),
                    on_ping=lambda active_ws, _payload: self._mark_transport_progress("market", active_ws),
                    on_pong=lambda active_ws, _payload: self._mark_transport_progress("market", active_ws),
                )
                with self._lock:
                    self._ws = ws
                # Binance already sends server PING frames and websocket-client
                # answers them automatically.  A second 15s/10s client heartbeat
                # produced false ping/pong timeouts while the all-market
                # miniTicker callback was processing a large array.  Server
                # heartbeat mode keeps the receiver authoritative without a
                # competing timeout thread.
                ws.run_forever(ping_interval=0, sslopt=self._build_ssl_options())
            except Exception as exc:
                self._last_error = str(exc)
                self._emit("error", "websocket_run_failed", error=str(exc))
            finally:
                with self._lock:
                    self._ws = None
                    self._market_connected = False
            if not self._stop.is_set():
                self._stop.wait(self.reconnect_sec)

    def _run_tape_forever(self) -> None:
        try:
            import websocket  # type: ignore
        except Exception as exc:
            with self._lock:
                self._last_tape_error = str(exc)
                self._tape_started = False
                if self._tape_thread is threading.current_thread():
                    self._tape_thread = None
            self._emit("error", "live_tape_dependency_missing", error=str(exc), package="websocket-client")
            return
        while not self._stop.is_set():
            url = self._tape_stream_url()
            self._emit("info", "live_tape_connecting", url=url, mode="dynamic_subscription")
            try:
                ws = websocket.WebSocketApp(
                    url,
                    on_open=lambda opened_ws: self._dispatch_socket_callback("tape", opened_ws, self._on_tape_open, opened_ws),
                    on_message=lambda active_ws, msg: self._dispatch_socket_callback("tape", active_ws, self._on_tape_message, msg),
                    on_error=lambda active_ws, err: self._dispatch_socket_callback("tape", active_ws, self._on_tape_error, err),
                    on_close=lambda active_ws, code, msg: self._dispatch_socket_callback("tape", active_ws, self._on_tape_close, code, msg),
                    on_ping=lambda active_ws, _payload: self._mark_transport_progress("tape", active_ws),
                    on_pong=lambda active_ws, _payload: self._mark_transport_progress("tape", active_ws),
                )
                with self._lock:
                    self._tape_ws = ws
                # Keep tape on the same Binance server-heartbeat contract as the
                # depth stream; the fail-closed freshness gates remain active.
                ws.run_forever(ping_interval=0, sslopt=self._build_ssl_options())
            except Exception as exc:
                with self._lock:
                    self._last_tape_error = str(exc)
                self._emit("error", "live_tape_run_failed", error=str(exc))
            finally:
                with self._lock:
                    self._tape_connected = False
                    self._tape_subscribed_streams.clear()
                    self._tape_subscription_ready_ts.clear()
                    self._clear_pending_stream_controls_locked("tape")
                    if self._tape_ws is not None:
                        self._tape_ws = None
            if not self._stop.is_set():
                self._stop.wait(max(0.5, self.reconnect_sec))

    def _run_depth_forever(self) -> None:
        try:
            import websocket  # type: ignore
        except Exception as exc:
            with self._lock:
                self._last_depth_error = str(exc)
                self._depth_started = False
                if self._depth_thread is threading.current_thread():
                    self._depth_thread = None
            self._emit("error", "live_depth_dependency_missing", error=str(exc), package="websocket-client")
            return
        while not self._stop.is_set():
            url = self._depth_stream_url()
            self._emit("info", "live_depth_connecting", url=url, mode="dynamic_subscription", levels=self.live_depth_levels, update_ms=self.live_depth_update_ms)
            try:
                ws = websocket.WebSocketApp(
                    url,
                    on_open=lambda opened_ws: self._dispatch_socket_callback("depth", opened_ws, self._on_depth_open, opened_ws),
                    on_message=lambda active_ws, msg: self._dispatch_socket_callback("depth", active_ws, self._on_depth_message, msg),
                    on_error=lambda active_ws, err: self._dispatch_socket_callback("depth", active_ws, self._on_depth_error, err),
                    on_close=lambda active_ws, code, msg: self._dispatch_socket_callback("depth", active_ws, self._on_depth_close, code, msg),
                    on_ping=lambda active_ws, _payload: self._mark_transport_progress("depth", active_ws),
                    on_pong=lambda active_ws, _payload: self._mark_transport_progress("depth", active_ws),
                )
                with self._lock:
                    self._depth_ws = ws
                depth_run_kwargs: Dict[str, Any] = {
                    "ping_interval": self.depth_client_ping_interval_sec,
                    "sslopt": self._build_ssl_options(),
                    "skip_utf8_validation": True,
                }
                if self.depth_client_ping_interval_sec > 0 and self.depth_client_ping_timeout_sec > 0:
                    depth_run_kwargs["ping_timeout"] = min(
                        self.depth_client_ping_timeout_sec,
                        max(0.1, self.depth_client_ping_interval_sec - 0.1),
                    )
                ws.run_forever(**depth_run_kwargs)
            except Exception as exc:
                with self._lock:
                    self._last_depth_error = str(exc)
                self._emit("error", "live_depth_run_failed", error=str(exc))
            finally:
                with self._lock:
                    self._depth_connected = False
                    self._depth_subscribed_streams.clear()
                    self._depth_subscription_ready_ts.clear()
                    self._depth_pending_latest.clear()
                    self._clear_pending_stream_controls_locked("depth")
                    if self._depth_ws is not None:
                        self._depth_ws = None
            if not self._stop.is_set():
                self._stop.wait(max(0.5, self.reconnect_sec))

    def _on_open(self) -> None:
        with self._lock:
            self._connect_count += 1
            self._market_connected = True
            self._market_connection_open_ts = time.time()
            self._record_transport_open_locked("market")
            self._history_buckets.clear()
            self._last_message_ts = 0.0
            self._last_market_data_message_ts = 0.0
            self._last_error = ""
        self._emit("info", "websocket_connected", connect_count=self._connect_count)

    def _on_tape_open(self, ws: Any) -> None:
        with self._lock:
            symbols = sorted(self._tape_watchlist)[: self.live_tape_max_symbols]
            self._tape_connect_count += 1
            connect_count = self._tape_connect_count
            self._last_tape_error = ""
            self._tape_connected = True
            self._tape_connection_open_ts = time.time()
            self._record_transport_open_locked("tape")
            self._last_tape_message_ts = 0.0
            self._tape_subscribed_streams.clear()
            self._tape_subscription_ready_ts.clear()
        streams = self._tape_stream_names(symbols)
        if not self._send_stream_control(ws, "SUBSCRIBE", streams, stream_type="tape"):
            try:
                ws.close()
            except Exception:
                pass
            return
        self._emit(
            "info", "live_tape_connected", connect_count=connect_count, count=len(symbols),
            symbols=symbols[:20], mode="dynamic_subscription",
        )

    def _on_depth_open(self, ws: Any) -> None:
        with self._lock:
            symbols = sorted(self._depth_watchlist)[: self.live_depth_max_symbols]
            self._depth_connect_count += 1
            connect_count = self._depth_connect_count
            self._last_depth_error = ""
            self._depth_connected = True
            self._depth_connection_open_ts = time.time()
            self._record_transport_open_locked("depth")
            self._last_depth_message_ts = 0.0
            self._depth_subscribed_streams.clear()
            self._depth_subscription_ready_ts.clear()
            self._depth_pending_latest.clear()
        streams = self._depth_stream_names(symbols)
        if not self._send_stream_control(ws, "SUBSCRIBE", streams, stream_type="depth"):
            try:
                ws.close()
            except Exception:
                pass
            return
        self._emit(
            "info", "live_depth_connected", connect_count=connect_count, count=len(symbols),
            symbols=symbols[:20], levels=self.live_depth_levels, mode="dynamic_subscription",
        )

    def _on_error(self, error: Any) -> None:
        error_text = str(error)
        self._last_error = error_text
        now = time.time()
        should_log = error_text != self._last_error_text or (now - self._last_error_log_ts) >= 60.0
        if should_log:
            self._last_error_text = error_text
            self._last_error_log_ts = now
            self._emit("warning", "websocket_error", error=error_text, ssl_verify=self.ssl_verify, ca_bundle=self._resolved_ca_bundle_label())

    def _on_tape_error(self, error: Any) -> None:
        self._last_tape_error = str(error)
        self._emit("warning", "live_tape_error", error=str(error), ssl_verify=self.ssl_verify, ca_bundle=self._resolved_ca_bundle_label())

    def _on_depth_error(self, error: Any) -> None:
        self._last_depth_error = str(error)
        self._emit("warning", "live_depth_error", error=str(error), ssl_verify=self.ssl_verify, ca_bundle=self._resolved_ca_bundle_label())

    def _on_close(self, code: Any, message: Any) -> None:
        with self._lock:
            self._market_connected = False
        self._emit("warning", "websocket_closed", code=code, message=message)

    def _on_tape_close(self, code: Any, message: Any) -> None:
        with self._lock:
            self._tape_connected = False
            self._tape_subscribed_streams.clear()
            self._tape_subscription_ready_ts.clear()
            self._clear_pending_stream_controls_locked("tape")
        self._emit("warning", "live_tape_closed", code=code, message=message)

    def _on_depth_close(self, code: Any, message: Any) -> None:
        now = time.time()
        with self._lock:
            uptime = max(0.0, now - float(self._depth_connection_open_ts or now))
            self._depth_connected = False
            self._depth_subscribed_streams.clear()
            self._depth_subscription_ready_ts.clear()
            self._depth_pending_latest.clear()
            self._clear_pending_stream_controls_locked("depth")
            self._depth_disconnect_count += 1
            self._depth_last_session_uptime_sec = uptime
            self._depth_max_session_uptime_sec = max(self._depth_max_session_uptime_sec, uptime)
            self._depth_last_disconnect_ts = now
        self._depth_pending_event.set()
        self._emit(
            "warning", "live_depth_closed", code=code, message=message,
            session_uptime_sec=round(uptime, 3),
            client_ping_interval_sec=self.depth_client_ping_interval_sec,
            server_heartbeat_mode=self.depth_client_ping_interval_sec <= 0,
        )

    @staticmethod
    def _dec(value: Any) -> Decimal:
        try:
            return Decimal(str(value))
        except (InvalidOperation, ValueError, TypeError):
            return Decimal("0")

    def _upsert(self, symbol: str, *, last_price: Optional[Decimal] = None, bid: Optional[Decimal] = None, ask: Optional[Decimal] = None, source: str) -> None:
        if not symbol:
            return
        symbol = symbol.upper()
        now = time.time()
        with self._lock:
            prev = self._prices.get(symbol)
            lp = last_price if last_price is not None and last_price > 0 else (prev.last_price if prev else Decimal("0"))
            b = bid if bid is not None and bid > 0 else (prev.bid if prev else Decimal("0"))
            a = ask if ask is not None and ask > 0 else (prev.ask if prev else Decimal("0"))
            self._prices[symbol] = PriceSnapshot(symbol=symbol, last_price=lp, bid=b, ask=a, update_ts=now, source=source)
            hist = self._history.setdefault(symbol, deque())
            buckets = self._history_buckets.setdefault(symbol, deque())
            if hist and now < hist[-1][0]:
                # Epoch ordering is part of the feature contract. After a wall
                # clock reversal, warm up again rather than sort future samples
                # into a seemingly valid current return.
                hist.clear()
                buckets.clear()
            point = (now, lp, b, a, source)
            hist.append(point)
            bucket_index = int(now / self._history_bucket_sec)
            if buckets and buckets[-1].index == bucket_index:
                buckets[-1].record(point)
            else:
                buckets.append(PriceHistoryBucket(bucket_index, point, point, point, point))
            cutoff = now - self.history_sec
            while hist and (hist[0][0] < cutoff or len(hist) > self.max_history_points_per_symbol):
                hist.popleft()
            while buckets and (buckets[0].last[0] < cutoff or len(buckets) > self._history_bucket_limit):
                buckets.popleft()
            self._last_message_ts = now

    def _record_tape_trade(self, symbol: str, *, price: Decimal, qty: Decimal, trade_ts_ms: Any, buyer_is_maker: bool, aggregate_id: Any) -> None:
        if not symbol or price <= 0 or qty <= 0:
            return
        symbol = symbol.upper()
        now = time.time()
        quote_qty = price * qty
        taker_buy = not bool(buyer_is_maker)
        event = {
            "ts": now,
            "event_ts_ms": trade_ts_ms,
            "symbol": symbol,
            "price": price,
            "qty": qty,
            "quote_qty": quote_qty,
            "taker_buy": taker_buy,
            "buyer_is_maker": bool(buyer_is_maker),
            "aggregate_id": aggregate_id,
        }
        with self._lock:
            hist = self._tape_history.setdefault(symbol, deque())
            hist.append(event)
            cutoff = now - self.live_tape_history_sec
            while hist and (hist[0]["ts"] < cutoff or len(hist) > self.live_tape_max_points_per_symbol):
                dropped = hist.popleft()
                self._tape_dropped_through_ts[symbol] = max(self._tape_dropped_through_ts.get(symbol, 0.0), float(dropped["ts"]))
            self._last_tape_message_ts = now
            self._agg_trade_count += 1
        self._upsert(symbol, last_price=price, source="aggTrade")


    @staticmethod
    def _depth_notional(levels: List[Tuple[Decimal, Decimal]]) -> Decimal:
        total = Decimal("0")
        for price, qty in levels:
            if price > 0 and qty > 0:
                total += price * qty
        return total

    @staticmethod
    def _parse_depth_side(rows: Any) -> List[Tuple[Decimal, Decimal]]:
        out: List[Tuple[Decimal, Decimal]] = []
        if not isinstance(rows, list):
            return out
        for item in rows:
            if not isinstance(item, list) or len(item) < 2:
                continue
            price = MarketStreamCache._dec(item[0])
            qty = MarketStreamCache._dec(item[1])
            if price > 0 and qty >= 0:
                out.append((price, qty))
        return out

    @staticmethod
    def _symbol_from_depth_stream(stream: str) -> str:
        # Combined stream names look like btcusdc@depth5@100ms. Partial depth
        # payloads do not always include symbol, so derive it from the stream name.
        if not stream:
            return ""
        return stream.split("@", 1)[0].upper()

    def _record_depth_snapshot(self, symbol: str, *, bids: List[Tuple[Decimal, Decimal]], asks: List[Tuple[Decimal, Decimal]], event_ts_ms: Any, update_id: Any) -> None:
        if not symbol or not bids or not asks:
            return
        symbol = symbol.upper()
        now = time.time()
        bid_notional = self._depth_notional(bids)
        ask_notional = self._depth_notional(asks)
        total = bid_notional + ask_notional
        imbalance = float((bid_notional - ask_notional) / total) if total > 0 else None
        best_bid = bids[0][0] if bids else Decimal("0")
        best_ask = asks[0][0] if asks else Decimal("0")
        top_bid_notional = bids[0][0] * bids[0][1] if bids else Decimal("0")
        top_ask_notional = asks[0][0] * asks[0][1] if asks else Decimal("0")
        snapshot = {
            "ts": now,
            "event_ts_ms": event_ts_ms,
            "symbol": symbol,
            "best_bid": best_bid,
            "best_ask": best_ask,
            "bid_notional": bid_notional,
            "ask_notional": ask_notional,
            "top_bid_notional": top_bid_notional,
            "top_ask_notional": top_ask_notional,
            "imbalance": imbalance,
            "bids": bids[: self.live_depth_levels],
            "asks": asks[: self.live_depth_levels],
            "update_id": update_id,
        }
        with self._lock:
            hist = self._depth_history.setdefault(symbol, deque())
            hist.append(snapshot)
            cutoff = now - self.live_depth_history_sec
            while hist and (hist[0]["ts"] < cutoff or len(hist) > self.live_depth_max_points_per_symbol):
                dropped = hist.popleft()
                self._depth_dropped_through_ts[symbol] = max(self._depth_dropped_through_ts.get(symbol, 0.0), float(dropped["ts"]))
            self._last_depth_message_ts = now
            self._depth_update_count += 1
        self._upsert(symbol, bid=best_bid, ask=best_ask, source="partialDepth")

    def _queue_depth_payload(self, symbol: str, data: Dict[str, Any], stream: str, received_ts: float) -> None:
        symbol = str(symbol or "").upper().strip()
        if not symbol:
            return
        with self._lock:
            self._depth_received_count += 1
            if symbol in self._depth_pending_latest:
                self._depth_coalesced_drop_count += 1
            self._depth_pending_latest[symbol] = {
                "symbol": symbol,
                "data": data,
                "stream": stream,
                "received_ts": float(received_ts),
                "connection_open_ts": float(self._depth_connection_open_ts or 0.0),
            }
        self._depth_pending_event.set()

    def _process_depth_pending_once(self) -> Dict[str, int]:
        """Drain one coalesced batch. Exposed for deterministic tests/health probes."""
        with self._lock:
            batch = list(self._depth_pending_latest.values())
            self._depth_pending_latest.clear()
            current_open_ts = float(self._depth_connection_open_ts or 0.0)
        if not batch:
            return {"batch_size": 0, "processed": 0, "stale_generation": 0, "errors": 0}
        batch_started = time.time()
        processed = 0
        stale_generation = 0
        errors = 0
        for item in batch:
            if self._stop.is_set():
                break
            try:
                if float(item.get("connection_open_ts", 0.0) or 0.0) != current_open_ts:
                    stale_generation += 1
                    continue
                data = item.get("data")
                if not isinstance(data, dict):
                    continue
                received_ts = float(item.get("received_ts", time.time()) or time.time())
                lag_sec = max(0.0, time.time() - received_ts)
                with self._lock:
                    self._depth_processor_last_lag_sec = lag_sec
                    self._depth_processor_max_lag_sec = max(self._depth_processor_max_lag_sec, lag_sec)
                if lag_sec >= self.depth_processor_lag_warn_sec:
                    with self._lock:
                        self._depth_processor_lag_warn_count += 1
                    self._emit(
                        "warning", "live_depth_processor_lag",
                        symbol=item.get("symbol"), lag_sec=round(lag_sec, 6),
                        batch_size=len(batch), pending_after_batch=0,
                    )
                bids = self._parse_depth_side(data.get("bids") or data.get("b"))
                asks = self._parse_depth_side(data.get("asks") or data.get("a"))
                self._record_depth_snapshot(
                    str(item.get("symbol") or ""), bids=bids, asks=asks,
                    event_ts_ms=data.get("E"), update_id=data.get("lastUpdateId") or data.get("u"),
                )
                processed += 1
            except Exception as exc:
                errors += 1
                with self._lock:
                    self._depth_processor_error_count += 1
                self._emit("warning", "live_depth_processor_error", symbol=item.get("symbol"), error=str(exc))
        with self._lock:
            self._depth_processor_batch_count += 1
        elapsed = time.time() - batch_started
        if elapsed >= self.depth_processor_lag_warn_sec:
            self._emit(
                "warning", "live_depth_processor_slow_batch",
                batch_size=len(batch), processed=processed, elapsed_sec=round(elapsed, 6),
            )
        return {"batch_size": len(batch), "processed": processed, "stale_generation": stale_generation, "errors": errors}

    def _run_depth_processor(self) -> None:
        """Process coalesced depth snapshots off the WebSocket receiver thread."""
        while not self._stop.is_set():
            self._depth_pending_event.wait(self.depth_processor_idle_sec)
            self._depth_pending_event.clear()
            self._process_depth_pending_once()

    def _on_depth_message(self, message: str) -> None:
        self._mark_transport_progress("depth")
        received_ts = time.time()
        try:
            payload = json.loads(message)
        except Exception:
            return
        if self._handle_stream_control_response(payload, stream_type="depth"):
            return
        self._check_stream_control_timeouts(stream_type="depth")
        data = payload.get("data", payload) if isinstance(payload, dict) else payload
        stream = str(payload.get("stream", "")) if isinstance(payload, dict) else ""
        if not isinstance(data, dict):
            return
        sym = str(data.get("s") or self._symbol_from_depth_stream(stream) or "")
        self._queue_depth_payload(sym, data, stream, received_ts)

    def _on_message(self, message: str) -> None:
        self._mark_transport_progress("market")
        try:
            payload = json.loads(message)
        except Exception:
            return
        data = payload.get("data", payload) if isinstance(payload, dict) else payload
        stream = str(payload.get("stream", "")) if isinstance(payload, dict) else ""
        with self._lock:
            self._message_count += 1
        if isinstance(data, list):
            count = 0
            for item in data:
                if not isinstance(item, dict):
                    continue
                sym = str(item.get("s", ""))
                close = self._dec(item.get("c", "0"))
                if sym and close > 0:
                    self._upsert(sym, last_price=close, source="miniTicker")
                    count += 1
            if count:
                self._mark_transport_progress("market", market_data=True)
                with self._lock:
                    self._mini_update_count += count
            return
        if isinstance(data, dict):
            sym = str(data.get("s", ""))
            if not sym:
                return
            if "b" in data or "a" in data or "bookTicker" in stream:
                bid = self._dec(data.get("b", "0"))
                ask = self._dec(data.get("a", "0"))
                last = ask if ask > 0 else bid
                self._mark_transport_progress("market", market_data=True)
                self._upsert(sym, last_price=last, bid=bid, ask=ask, source="bookTicker")
                with self._lock:
                    self._book_update_count += 1
                return
            close = self._dec(data.get("c", "0"))
            if close > 0:
                self._mark_transport_progress("market", market_data=True)
                self._upsert(sym, last_price=close, source="ticker")

    def _on_tape_message(self, message: str) -> None:
        self._mark_transport_progress("tape")
        try:
            payload = json.loads(message)
        except Exception:
            return
        if self._handle_stream_control_response(payload, stream_type="tape"):
            return
        self._check_stream_control_timeouts(stream_type="tape")
        data = payload.get("data", payload) if isinstance(payload, dict) else payload
        if not isinstance(data, dict):
            return
        if data.get("e") not in {"aggTrade", "trade"}:
            return
        sym = str(data.get("s", ""))
        price = self._dec(data.get("p", "0"))
        qty = self._dec(data.get("q", "0"))
        self._record_tape_trade(
            sym,
            price=price,
            qty=qty,
            trade_ts_ms=data.get("T") or data.get("E"),
            buyer_is_maker=bool(data.get("m", False)),
            aggregate_id=data.get("a") or data.get("t"),
        )

    @staticmethod
    def _pct_float(old: Decimal, new: Decimal) -> Optional[float]:
        try:
            if old <= 0 or new <= 0:
                return None
            return float((new / old) - Decimal("1"))
        except Exception:
            return None

    @staticmethod
    def _spread_pct_float(bid: Decimal, ask: Decimal) -> Optional[float]:
        try:
            if bid <= 0 or ask <= 0:
                return None
            mid = (bid + ask) / Decimal("2")
            if mid <= 0:
                return None
            return float((ask - bid) / mid)
        except Exception:
            return None

    @staticmethod
    def _empty_window_coverage(windows: Iterable[int], now: float, reason: str) -> Dict[str, Dict[str, Any]]:
        return {str(window): {
            "requested_window_sec": float(window), "anchor_ts": None,
            "evaluated_ts": now, "actual_duration_sec": None,
            "anchor_lag_sec": None, "complete": False, "end_covered": False,
            "anchor_resolution_sec": None, "reason": reason,
        } for window in windows}

    def _momentum_points_locked(self, symbol: str, *, since_ts: float, now: float) -> Tuple[List[PricePoint], List[PricePoint]]:
        raw = [point for point in self._history.get(symbol, ()) if since_ts <= point[0] <= now]
        raw_start = raw[0][0] if raw else float("inf")
        older: Dict[float, PricePoint] = {}
        for bucket in self._history_buckets.get(symbol, ()):
            for point in (bucket.first, bucket.low, bucket.high, bucket.last):
                if since_ts <= point[0] < raw_start and point[0] <= now:
                    older[point[0]] = point
        # Raw points cover their entire recent span. Older representatives have
        # an explicitly reported resolution; no interpolation/future anchor.
        return [older[key] for key in sorted(older)] + raw, raw

    def momentum_profile(self, symbol: str, *, windows_sec: Iterable[int] = (3, 10, 30, 60), max_age_sec: Optional[float] = None) -> Dict[str, Any]:
        symbol = (symbol or "").upper()
        now = time.time()
        windows = tuple(dict.fromkeys(int(window) for window in windows_sec if int(window) > 0))

        def unavailable(reason: str, **fields: Any) -> Dict[str, Any]:
            return {"available": False, "reason": reason, "symbol": symbol,
                    "temporal_contract_version": 2, "evaluated_ts": now,
                    "window_coverage": self._empty_window_coverage(windows, now, reason), **fields}

        if not symbol:
            return unavailable("empty_symbol")
        max_age = self.stale_sec if max_age_sec is None else float(max_age_sec)
        with self._lock:
            snap = self._prices.get(symbol)
            connection_open_ts = float(self._market_connection_open_ts or 0.0)
            generation = self._connect_count
            connected = bool(self._market_connected)
            hist_raw, raw = self._momentum_points_locked(
                symbol, since_ts=max(connection_open_ts, now - self.history_sec), now=now)
        if not connected:
            return unavailable("market_stream_disconnected")
        if not snap or float(snap.update_ts) < connection_open_ts:
            return unavailable("no_current_connection_stream_snapshot")
        age = now - snap.update_ts
        if age < 0:
            return unavailable("stream_snapshot_from_future", age_sec=round(age, 4))
        if age > max_age:
            return unavailable("stream_snapshot_stale", age_sec=round(age, 4))
        if not hist_raw:
            return unavailable("no_stream_history", age_sec=round(age, 4))
        current_price = snap.last_price if snap.last_price > 0 else (snap.ask if snap.ask > 0 else snap.bid)
        if current_price <= 0:
            return unavailable("invalid_stream_price", age_sec=round(age, 4))
        returns: Dict[str, Optional[float]] = {}
        updates: Dict[str, int] = {}
        coverage: Dict[str, Dict[str, Any]] = {}
        for window in windows:
            target_ts = now - float(window)
            anchor: Optional[PricePoint] = None
            for point in hist_raw:
                if point[0] <= target_ts:
                    anchor = point
                else:
                    break
            end_covered = snap.update_ts >= target_ts
            complete = anchor is not None and end_covered
            duration = now - anchor[0] if anchor is not None else None
            source_resolution = (0.0 if raw and anchor is not None and anchor[0] >= raw[0][0]
                                 else self._history_bucket_sec)
            coverage[str(window)] = {
                "requested_window_sec": float(window),
                "anchor_ts": anchor[0] if anchor is not None else None,
                "evaluated_ts": now, "actual_duration_sec": duration,
                "anchor_lag_sec": target_ts - anchor[0] if anchor is not None else None,
                "complete": complete, "end_covered": end_covered,
                "anchor_resolution_sec": source_resolution if anchor is not None else None,
                "updates_complete": bool(raw and raw[0][0] <= target_ts and end_covered),
                "reason": "full_window" if complete else "insufficient_history" if anchor is None else "no_recent_window_observation",
            }
            returns[f"ret_{window}s"] = self._pct_float(anchor[1], current_price) if complete and anchor is not None else None
            updates[f"updates_{window}s"] = sum(1 for point in raw if point[0] >= target_ts)
        prices = [point[1] for point in hist_raw if point[1] > 0]
        peak = max(prices) if prices else current_price
        trough = min(prices) if prices else current_price
        pullback_from_peak = self._pct_float(peak, current_price) if peak > 0 else None
        bounce_from_trough = self._pct_float(trough, current_price) if trough > 0 else None
        price_position = None
        try:
            if peak > trough:
                price_position = float((current_price - trough) / (peak - trough))
        except Exception:
            price_position = None
        last_sources: List[str] = []
        for point in hist_raw[-12:]:
            if point[4] not in last_sources:
                last_sources.append(point[4])
        profile: Dict[str, Any] = {
            "available": True, "symbol": symbol,
            "last_price": str(current_price), "bid": str(snap.bid), "ask": str(snap.ask),
            "spread_pct": self._spread_pct_float(snap.bid, snap.ask),
            "age_sec": round(age, 4), "source": snap.source,
            "temporal_contract_version": 2, "evaluated_ts": now,
            "source_generation": generation, "window_coverage": coverage,
            "history_points": len(hist_raw), "raw_history_points": len(raw),
            "anchor_history_points": len(hist_raw) - len(raw),
            "history_bucket_resolution_sec": self._history_bucket_sec,
            "history_span_sec": round(hist_raw[-1][0] - hist_raw[0][0], 4) if len(hist_raw) >= 2 else 0.0,
            "peak_price": str(peak), "trough_price": str(trough),
            "pullback_from_peak_pct": pullback_from_peak,
            "bounce_from_trough_pct": bounce_from_trough,
            "price_position_0_1": price_position, "last_sources": last_sources,
        }
        profile.update(returns)
        profile.update(updates)
        return profile

    @staticmethod
    def _event_window_coverage(hist: List[Dict[str, Any]], windows: Iterable[int], *, now: float, ready_ts: float, dropped_through_ts: float, available: bool, reason: str) -> Dict[str, Dict[str, Any]]:
        """Describe observation coverage separately from within-window returns.

        For tape/depth, numeric changes are first-to-last observations *inside*
        the interval. A quiet interval can be fully observed with few trades.
        A count-cap eviction inside the requested interval is explicitly partial.
        """
        coverage: Dict[str, Dict[str, Any]] = {}
        for window in windows:
            target = now - float(window)
            subset = [row for row in hist if target <= float(row["ts"]) <= now]
            first = float(subset[0]["ts"]) if subset else None
            last = float(subset[-1]["ts"]) if subset else None
            truncated = dropped_through_ts >= target
            complete = bool(available and 0 < ready_ts <= target and not truncated)
            coverage[str(window)] = {
                "requested_window_sec": float(window), "evaluated_ts": now,
                "observation_started_ts": ready_ts or None,
                "anchor_ts": first, "last_observation_ts": last,
                "actual_duration_sec": last - first if first is not None and last is not None else None,
                "anchor_lag_sec": target - first if first is not None else None,
                "complete": complete, "retention_truncated": truncated,
                "reason": "complete_event_window" if complete else "retention_truncated" if truncated else reason or "subscription_window_warmup",
                "measurement": "first_to_last_observations_inside_receive_time_window",
            }
        return coverage

    def tape_profile(self, symbol: str, *, windows_sec: Iterable[int] = (3, 10, 30, 60), max_age_sec: Optional[float] = None) -> Dict[str, Any]:
        symbol = (symbol or "").upper()
        now = time.time()
        windows_sec = tuple(dict.fromkeys(int(window) for window in windows_sec if int(window) > 0))
        hist: List[Dict[str, Any]] = []
        ready_ts = 0.0
        dropped_through_ts = 0.0

        def finish(profile: Dict[str, Any]) -> Dict[str, Any]:
            profile["temporal_contract_version"] = 2
            profile["evaluated_ts"] = now
            profile["window_coverage"] = self._event_window_coverage(
                hist, windows_sec, now=now, ready_ts=ready_ts,
                dropped_through_ts=dropped_through_ts,
                available=bool(profile.get("available")), reason=str(profile.get("reason") or "subscription_window_warmup"))
            return profile

        if not symbol:
            return finish({"available": False, "reason": "empty_symbol"})
        max_age = self.stale_sec if max_age_sec is None else float(max_age_sec)
        with self._lock:
            watchlist = set(self._tape_watchlist)
            connected = bool(self._tape_connected)
            subscribed = set(self._tape_subscribed_streams)
            added_ts = float(self._tape_symbol_added_ts.get(symbol, 0.0) or 0.0)
            ack_ts = float(self._tape_subscription_ready_ts.get(symbol, 0.0) or 0.0)
            connection_open_ts = float(self._tape_connection_open_ts or 0.0)
            ready_ts = max(added_ts, ack_ts, connection_open_ts)
            dropped_through_ts = float(self._tape_dropped_through_ts.get(symbol, 0.0))
            hist = [row for row in self._tape_history.get(symbol, deque()) if float(row.get("ts", 0.0)) >= ready_ts]
        if symbol not in watchlist:
            return finish({"available": False, "reason": "symbol_not_in_live_tape_watchlist", "symbol": symbol, "watchlist_size": len(watchlist)})
        if not connected:
            warmup_remaining = max(0.0, self.tape_symbol_warmup_sec - (now - added_ts)) if added_ts > 0 else 0.0
            if warmup_remaining > 0:
                return finish({"available": False, "reason": "aggtrade_tape_internal_warmup", "symbol": symbol, "watchlist_size": len(watchlist), "technical_transition": True, "warmup_remaining_sec": round(warmup_remaining, 4)})
            return finish({"available": False, "reason": "live_tape_disconnected", "symbol": symbol, "watchlist_size": len(watchlist), "technical_transition": True})
        expected_stream = f"{symbol.lower()}@aggTrade"
        if expected_stream not in subscribed or ack_ts <= 0:
            return finish({"available": False, "reason": "aggtrade_subscription_pending", "symbol": symbol, "watchlist_size": len(watchlist), "technical_transition": True})
        if not hist:
            warmup_remaining = max(0.0, self.tape_symbol_warmup_sec - (now - ready_ts)) if ready_ts > 0 else 0.0
            reason = "aggtrade_tape_internal_warmup" if warmup_remaining > 0 else "no_current_subscription_aggtrade_history"
            return finish({
                "available": False, "reason": reason, "symbol": symbol,
                "watchlist_size": len(watchlist), "technical_transition": reason.endswith("internal_warmup"),
                "warmup_remaining_sec": round(warmup_remaining, 4),
            })
        age = now - float(hist[-1]["ts"])
        history_span = float(hist[-1]["ts"]) - float(hist[0]["ts"]) if len(hist) >= 2 else 0.0
        warmup_remaining = max(0.0, self.tape_symbol_warmup_sec - (now - ready_ts)) if ready_ts > 0 else 0.0
        if warmup_remaining > 0 and history_span < min(self.tape_symbol_warmup_sec, max(1.0, self.tape_symbol_warmup_sec * 0.75)):
            return finish({
                "available": False, "reason": "aggtrade_tape_internal_warmup", "symbol": symbol,
                "watchlist_size": len(watchlist), "technical_transition": True,
                "warmup_remaining_sec": round(warmup_remaining, 4),
                "history_points": len(hist), "history_span_sec": round(history_span, 4),
                "age_sec": round(age, 4),
            })
        if age < 0:
            return finish({"available": False, "reason": "aggtrade_tape_from_future", "symbol": symbol, "age_sec": round(age, 4)})
        if age > max_age:
            return finish({"available": False, "reason": "aggtrade_tape_stale", "symbol": symbol, "age_sec": round(age, 4)})
        out: Dict[str, Any] = {
            "available": True,
            "symbol": symbol,
            "age_sec": round(age, 4),
            "history_points": len(hist),
            "history_span_sec": round(float(hist[-1]["ts"]) - float(hist[0]["ts"]), 4) if len(hist) >= 2 else 0.0,
            "last_price": str(hist[-1]["price"]),
            "last_taker_buy": bool(hist[-1]["taker_buy"]),
            "watchlist_size": len(watchlist),
        }
        for window in windows_sec:
            target = now - float(window)
            subset = [x for x in hist if float(x["ts"]) >= target]
            if not subset:
                out[f"tape_trades_{int(window)}s"] = 0
                out[f"tape_quote_{int(window)}s"] = 0.0
                out[f"taker_buy_ratio_{int(window)}s"] = None
                out[f"taker_buy_quote_{int(window)}s"] = 0.0
                out[f"taker_sell_quote_{int(window)}s"] = 0.0
                out[f"tape_ret_{int(window)}s"] = None
                continue
            quote = sum((x["quote_qty"] for x in subset), Decimal("0"))
            buy_quote = sum((x["quote_qty"] for x in subset if x["taker_buy"]), Decimal("0"))
            sell_quote = quote - buy_quote
            first_price = subset[0]["price"]
            last_price = subset[-1]["price"]
            buy_ratio = float(buy_quote / quote) if quote > 0 else None
            out[f"tape_trades_{int(window)}s"] = len(subset)
            out[f"tape_quote_{int(window)}s"] = float(quote)
            out[f"taker_buy_ratio_{int(window)}s"] = buy_ratio
            out[f"taker_buy_quote_{int(window)}s"] = float(buy_quote)
            out[f"taker_sell_quote_{int(window)}s"] = float(sell_quote)
            out[f"tape_ret_{int(window)}s"] = self._pct_float(first_price, last_price)
        q10 = float(out.get("tape_quote_10s") or 0.0)
        q30 = float(out.get("tape_quote_30s") or 0.0)
        q60 = float(out.get("tape_quote_60s") or 0.0)
        out["quote_acceleration_10v60"] = (q10 * 6.0 / q60) if q60 > 0 else None
        out["quote_acceleration_10v30"] = (q10 * 3.0 / q30) if q30 > 0 else None
        return finish(out)


    @staticmethod
    def _pct_change_decimal(old: Decimal, new: Decimal) -> Optional[float]:
        try:
            if old <= 0:
                return None
            return float((new / old) - Decimal("1"))
        except Exception:
            return None

    def depth_profile(self, symbol: str, *, windows_sec: Iterable[int] = (3, 10, 30), max_age_sec: Optional[float] = None) -> Dict[str, Any]:
        symbol = (symbol or "").upper()
        now = time.time()
        windows_sec = tuple(dict.fromkeys(int(window) for window in windows_sec if int(window) > 0))
        hist: List[Dict[str, Any]] = []
        ready_ts = 0.0
        dropped_through_ts = 0.0

        def finish(profile: Dict[str, Any]) -> Dict[str, Any]:
            profile["temporal_contract_version"] = 2
            profile["evaluated_ts"] = now
            profile["window_coverage"] = self._event_window_coverage(
                hist, windows_sec, now=now, ready_ts=ready_ts,
                dropped_through_ts=dropped_through_ts,
                available=bool(profile.get("available")), reason=str(profile.get("reason") or "subscription_window_warmup"))
            return profile

        if not symbol:
            return finish({"available": False, "reason": "empty_symbol"})
        max_age = self.stale_sec if max_age_sec is None else float(max_age_sec)
        with self._lock:
            watchlist = set(self._depth_watchlist)
            connected = bool(self._depth_connected)
            subscribed = set(self._depth_subscribed_streams)
            added_ts = float(self._depth_symbol_added_ts.get(symbol, 0.0) or 0.0)
            ack_ts = float(self._depth_subscription_ready_ts.get(symbol, 0.0) or 0.0)
            connection_open_ts = float(self._depth_connection_open_ts or 0.0)
            ready_ts = max(added_ts, ack_ts, connection_open_ts)
            dropped_through_ts = float(self._depth_dropped_through_ts.get(symbol, 0.0))
            hist = [row for row in self._depth_history.get(symbol, deque()) if float(row.get("ts", 0.0)) >= ready_ts]
        if symbol not in watchlist:
            return finish({"available": False, "reason": "symbol_not_in_live_depth_watchlist", "symbol": symbol, "watchlist_size": len(watchlist)})
        if not connected:
            warmup_remaining = max(0.0, self.depth_symbol_warmup_sec - (now - added_ts)) if added_ts > 0 else 0.0
            if warmup_remaining > 0:
                return finish({"available": False, "reason": "partial_depth_internal_warmup", "symbol": symbol, "watchlist_size": len(watchlist), "technical_transition": True, "warmup_remaining_sec": round(warmup_remaining, 4)})
            return finish({"available": False, "reason": "live_depth_disconnected", "symbol": symbol, "watchlist_size": len(watchlist), "technical_transition": True})
        expected_stream = self._depth_stream_names([symbol])[0]
        if expected_stream not in subscribed or ack_ts <= 0:
            return finish({"available": False, "reason": "partial_depth_subscription_pending", "symbol": symbol, "watchlist_size": len(watchlist), "technical_transition": True})
        if not hist:
            warmup_remaining = max(0.0, self.depth_symbol_warmup_sec - (now - ready_ts)) if ready_ts > 0 else 0.0
            reason = "partial_depth_internal_warmup" if warmup_remaining > 0 else "no_current_subscription_partial_depth_history"
            return finish({
                "available": False, "reason": reason, "symbol": symbol,
                "watchlist_size": len(watchlist), "technical_transition": reason.endswith("internal_warmup"),
                "warmup_remaining_sec": round(warmup_remaining, 4),
            })
        latest = hist[-1]
        age = now - float(latest["ts"])
        history_span = float(hist[-1]["ts"]) - float(hist[0]["ts"]) if len(hist) >= 2 else 0.0
        warmup_remaining = max(0.0, self.depth_symbol_warmup_sec - (now - ready_ts)) if ready_ts > 0 else 0.0
        if warmup_remaining > 0 and history_span < min(self.depth_symbol_warmup_sec, max(0.5, self.depth_symbol_warmup_sec * 0.75)):
            return finish({
                "available": False, "reason": "partial_depth_internal_warmup", "symbol": symbol,
                "watchlist_size": len(watchlist), "technical_transition": True,
                "warmup_remaining_sec": round(warmup_remaining, 4),
                "history_points": len(hist), "history_span_sec": round(history_span, 4),
                "age_sec": round(age, 4),
            })
        if age < 0:
            return finish({"available": False, "reason": "partial_depth_from_future", "symbol": symbol, "age_sec": round(age, 4)})
        if age > max_age:
            return finish({"available": False, "reason": "partial_depth_stale", "symbol": symbol, "age_sec": round(age, 4)})
        bid_notional = latest["bid_notional"]
        ask_notional = latest["ask_notional"]
        best_bid = latest["best_bid"]
        best_ask = latest["best_ask"]
        total = bid_notional + ask_notional
        imbalance = float((bid_notional - ask_notional) / total) if total > 0 else None
        top_bid_ratio = float(latest["top_bid_notional"] / bid_notional) if bid_notional > 0 else None
        top_ask_ratio = float(latest["top_ask_notional"] / ask_notional) if ask_notional > 0 else None
        out: Dict[str, Any] = {
            "available": True,
            "symbol": symbol,
            "age_sec": round(age, 4),
            "history_points": len(hist),
            "history_span_sec": round(float(hist[-1]["ts"]) - float(hist[0]["ts"]), 4) if len(hist) >= 2 else 0.0,
            "levels": self.live_depth_levels,
            "best_bid": str(best_bid),
            "best_ask": str(best_ask),
            "bid_notional": float(bid_notional),
            "ask_notional": float(ask_notional),
            "depth_imbalance": imbalance,
            "top_bid_ratio": top_bid_ratio,
            "top_ask_ratio": top_ask_ratio,
            "update_id": latest.get("update_id"),
            "watchlist_size": len(watchlist),
        }
        for window in windows_sec:
            target = now - float(window)
            subset = [x for x in hist if float(x["ts"]) >= target]
            out[f"depth_updates_{int(window)}s"] = len(subset)
            if not subset:
                out[f"bid_notional_change_{int(window)}s"] = None
                out[f"ask_notional_change_{int(window)}s"] = None
                out[f"imbalance_min_{int(window)}s"] = None
                out[f"imbalance_max_{int(window)}s"] = None
                continue
            first = subset[0]
            out[f"bid_notional_change_{int(window)}s"] = self._pct_change_decimal(first["bid_notional"], bid_notional)
            out[f"ask_notional_change_{int(window)}s"] = self._pct_change_decimal(first["ask_notional"], ask_notional)
            imbs: List[float] = [float(x["imbalance"]) for x in subset if x.get("imbalance") is not None]
            out[f"imbalance_min_{int(window)}s"] = min(imbs) if imbs else None
            out[f"imbalance_max_{int(window)}s"] = max(imbs) if imbs else None
        return finish(out)

    def get(self, symbol: str, max_age_sec: Optional[float] = None) -> Optional[PriceSnapshot]:
        symbol = (symbol or "").upper()
        if not symbol:
            return None
        max_age = self.stale_sec if max_age_sec is None else float(max_age_sec)
        with self._lock:
            snap = self._prices.get(symbol)
            if not self._market_connected or not snap:
                return None
            if float(snap.update_ts) < float(self._market_connection_open_ts or 0.0):
                return None
            if time.time() - snap.update_ts > max_age:
                return None
            return PriceSnapshot(symbol=snap.symbol, last_price=snap.last_price, bid=snap.bid, ask=snap.ask, update_ts=snap.update_ts, source=snap.source)

    def _transport_status_locked(self, stream_type: str, monotonic_now: float) -> Dict[str, Any]:
        progressed = self._transport_progress_monotonic.get(stream_type)
        closer = self._socket_close_workers.get(stream_type)
        return {
            "last_frame_age_sec": round(max(0.0, monotonic_now - progressed), 4) if progressed is not None else None,
            "idle_timeout_sec": self._transport_idle_timeout_sec,
            "data_idle_timeout_sec": self._market_data_idle_timeout_sec if stream_type == "market" else None,
            "stalled_reconnect_count": self._stalled_reconnect_count[stream_type],
            "reconnect_attempts": self._stalled_reconnect_attempts.get(stream_type, 0),
            "reconnect_generation": self._stalled_reconnect_generation.get(stream_type),
            "close_worker_alive": bool(closer is not None and closer.is_alive()),
        }

    def status(self) -> Dict[str, Any]:
        with self._lock:
            now = time.time()
            monotonic_now = time.monotonic()
            return {
                "enabled": self.enabled,
                "started": self._started,
                "market_worker_alive": bool(self._thread is not None and self._thread.is_alive()),
                "base_url": self.base_url,
                "ssl_verify": self.ssl_verify,
                "ca_bundle": self._resolved_ca_bundle_label(),
                "cached_symbols": len(self._prices),
                "history_symbols": len(self._history),
                "history_sec": self.history_sec,
                "momentum_temporal_contract_version": 2,
                "history_bucket_limit": self._history_bucket_limit,
                "history_bucket_resolution_sec": self._history_bucket_sec,
                "transport_liveness": self._transport_status_locked("market", monotonic_now),
                "connected": self._market_connected,
                "client_ping_interval_sec": 0.0,
                "server_heartbeat_mode": True,
                "connection_open_ts": self._market_connection_open_ts,
                "last_message_age_sec": round(now - self._last_market_data_message_ts, 3) if self._last_market_data_message_ts else None,
                "last_price_update_age_sec": round(now - self._last_message_ts, 3) if self._last_message_ts else None,
                "healthy": bool(self._market_connected and self._last_market_data_message_ts >= self._market_connection_open_ts and not self._last_error and (now - self._last_market_data_message_ts) <= self.stale_sec),
                "last_error": self._last_error,
                "connect_count": self._connect_count,
                "message_count": self._message_count,
                "book_update_count": self._book_update_count,
                "broad_book_ticker_expected": False,
                "broad_book_ticker_note": "all-market !bookTicker is not subscribed; focused partial-depth is authoritative",
                "mini_update_count": self._mini_update_count,
                "live_tape": {
                    "enabled": self.live_tape_enabled,
                    "started": self._tape_started,
                    "worker_alive": bool(self._tape_thread is not None and self._tape_thread.is_alive()),
                    "connected": self._tape_connected,
                    "client_ping_interval_sec": 0.0,
                    "server_heartbeat_mode": True,
                    "watchlist_size": len(self._tape_watchlist),
                    "watchlist": sorted(self._tape_watchlist)[:20],
                    "history_symbols": len(self._tape_history),
                    "history_sec": self.live_tape_history_sec,
                    "transport_liveness": self._transport_status_locked("tape", monotonic_now),
                    "last_message_age_sec": round(now - self._last_tape_message_ts, 3) if self._last_tape_message_ts else None,
                    "healthy": bool((not self.live_tape_enabled) or (self._tape_connected and self._tape_watchlist and self._last_tape_message_ts >= self._tape_connection_open_ts and not self._last_tape_error and (now - self._last_tape_message_ts) <= self.stale_sec)),
                    "connection_open_ts": self._tape_connection_open_ts,
                    "last_error": self._last_tape_error,
                    "connect_count": self._tape_connect_count,
                    "agg_trade_count": self._agg_trade_count,
                    "max_symbols": self.live_tape_max_symbols,
                    "subscribed_stream_count": len(self._tape_subscribed_streams),
                    "symbol_warmup_sec": self.tape_symbol_warmup_sec,
                    "symbols_in_warmup": sum(1 for ts in self._tape_symbol_added_ts.values() if now - ts < self.tape_symbol_warmup_sec),
                    "subscription_update_count": self._subscription_update_count,
                    "subscription_update_failures": self._subscription_update_failures,
                    "subscription_ack_count": self._subscription_ack_count,
                    "subscription_rejection_count": self._subscription_rejection_count,
                    "subscription_ack_timeout_count": self._subscription_ack_timeout_count,
                    "subscription_reconciliation_requested_count": self._subscription_reconciliation_requested_count,
                    "subscription_reconciliation_success_count": self._subscription_reconciliation_success_count,
                    "subscription_reconciliation_failure_count": self._subscription_reconciliation_failure_count,
                    "pending_subscription_requests": sum(1 for row in self._pending_subscription_requests.values() if row.get("stream_type") == "tape"),
                    "stream_control_max_per_sec": self.stream_control_max_per_sec,
                    "stream_control_ack_timeout_sec": self.stream_control_ack_timeout_sec,
                    "update_mode": "dynamic_subscription",
                    "watchlist_debounce_log_sec": self.watchlist_debounce_log_sec,
                    "watchlist_debounce_suppressed": self._watchlist_debounce_suppressed,
                },
                "stream_control_watchdog_alive": bool(self._control_thread is not None and self._control_thread.is_alive()),
                "live_depth": {
                    "enabled": self.live_depth_enabled,
                    "started": self._depth_started,
                    "worker_alive": bool(self._depth_thread is not None and self._depth_thread.is_alive()),
                    "processor_alive": bool(self._depth_processor_thread is not None and self._depth_processor_thread.is_alive()),
                    "connected": self._depth_connected,
                    "watchlist_size": len(self._depth_watchlist),
                    "watchlist": sorted(self._depth_watchlist)[:20],
                    "history_symbols": len(self._depth_history),
                    "history_sec": self.live_depth_history_sec,
                    "transport_liveness": self._transport_status_locked("depth", monotonic_now),
                    "levels": self.live_depth_levels,
                    "update_ms": self.live_depth_update_ms,
                    "last_message_age_sec": round(now - self._last_depth_message_ts, 3) if self._last_depth_message_ts else None,
                    "healthy": bool((not self.live_depth_enabled) or (self._depth_connected and self._depth_processor_thread is not None and self._depth_processor_thread.is_alive() and self._depth_watchlist and self._last_depth_message_ts >= self._depth_connection_open_ts and not self._last_depth_error and (now - self._last_depth_message_ts) <= self.stale_sec)),
                    "connection_open_ts": self._depth_connection_open_ts,
                    "last_error": self._last_depth_error,
                    "connect_count": self._depth_connect_count,
                    "depth_update_count": self._depth_update_count,
                    "received_count": self._depth_received_count,
                    "coalesced_drop_count": self._depth_coalesced_drop_count,
                    "pending_symbol_count": len(self._depth_pending_latest),
                    "processor_batch_count": self._depth_processor_batch_count,
                    "processor_error_count": self._depth_processor_error_count,
                    "processor_lag_warn_count": self._depth_processor_lag_warn_count,
                    "processor_last_lag_sec": round(self._depth_processor_last_lag_sec, 6),
                    "processor_max_lag_sec": round(self._depth_processor_max_lag_sec, 6),
                    "processor_idle_sec": self.depth_processor_idle_sec,
                    "processor_lag_warn_sec": self.depth_processor_lag_warn_sec,
                    "max_symbols": self.live_depth_max_symbols,
                    "client_ping_interval_sec": self.depth_client_ping_interval_sec,
                    "client_ping_timeout_sec": self.depth_client_ping_timeout_sec,
                    "server_heartbeat_mode": self.depth_client_ping_interval_sec <= 0,
                    "disconnect_count": self._depth_disconnect_count,
                    "last_session_uptime_sec": round(self._depth_last_session_uptime_sec, 3),
                    "max_session_uptime_sec": round(self._depth_max_session_uptime_sec, 3),
                    "last_disconnect_ts": self._depth_last_disconnect_ts,
                    "subscribed_stream_count": len(self._depth_subscribed_streams),
                    "symbol_warmup_sec": self.depth_symbol_warmup_sec,
                    "symbols_in_warmup": sum(1 for ts in self._depth_symbol_added_ts.values() if now - ts < self.depth_symbol_warmup_sec),
                    "subscription_update_count": self._subscription_update_count,
                    "subscription_update_failures": self._subscription_update_failures,
                    "subscription_ack_count": self._subscription_ack_count,
                    "subscription_rejection_count": self._subscription_rejection_count,
                    "subscription_ack_timeout_count": self._subscription_ack_timeout_count,
                    "subscription_reconciliation_requested_count": self._subscription_reconciliation_requested_count,
                    "subscription_reconciliation_success_count": self._subscription_reconciliation_success_count,
                    "subscription_reconciliation_failure_count": self._subscription_reconciliation_failure_count,
                    "pending_subscription_requests": sum(1 for row in self._pending_subscription_requests.values() if row.get("stream_type") == "depth"),
                    "stream_control_max_per_sec": self.stream_control_max_per_sec,
                    "stream_control_ack_timeout_sec": self.stream_control_ack_timeout_sec,
                    "update_mode": "dynamic_subscription",
                },
            }
