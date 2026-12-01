#!/usr/bin/env python3
"""Bounded scan execution and network-degradation containment for TEKEL.

The strategy scan must never wait indefinitely for every HTTP worker.  This
module owns a persistent, bounded worker pool, enforces a per-cycle deadline,
tracks late workers without accepting stale results, and exposes a conservative
network circuit breaker.  It does not alter candidate logic or bypass any gate.
"""
from __future__ import annotations

import threading
import time
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from dataclasses import asdict, dataclass
from typing import Any, Callable, Dict, Generic, Hashable, Iterable, List, Optional, Tuple, TypeVar


T = TypeVar("T")
R = TypeVar("R")


@dataclass(frozen=True)
class ScanTaskRecord(Generic[T]):
    key: Hashable
    payload: T
    cycle_id: int
    submitted_ts: float
    deadline_ts: float


@dataclass
class ScanBatchResult(Generic[T, R]):
    cycle_id: int
    submitted: int
    skipped_inflight: List[T]
    skipped_capacity: List[T]
    completed: List[Tuple[T, R]]
    failed: List[Tuple[T, str]]
    timed_out: List[T]
    cancelled_before_start: List[T]
    late_reaped: int
    inflight_after_cycle: int
    elapsed_sec: float

    def snapshot(self) -> Dict[str, Any]:
        payload = asdict(self)
        payload["completed"] = len(self.completed)
        payload["failed"] = len(self.failed)
        payload["skipped_inflight"] = len(self.skipped_inflight)
        payload["skipped_capacity"] = len(self.skipped_capacity)
        payload["timed_out"] = len(self.timed_out)
        payload["cancelled_before_start"] = len(self.cancelled_before_start)
        return payload


class BoundedScanExecutor(Generic[T, R]):
    """Persistent bounded executor with stale-result rejection.

    A timed-out running task is allowed to finish in the background, but its
    result is never admitted into a later scan cycle.  The task key remains
    reserved until completion, preventing duplicate calls for the same symbol
    and limiting damage from DNS/OS stalls.
    """

    def __init__(
        self,
        *,
        max_workers: int,
        max_inflight: Optional[int] = None,
        thread_name_prefix: str = "tekel-scan",
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.max_workers = max(1, int(max_workers))
        default_inflight = self.max_workers * 2
        self.max_inflight = max(self.max_workers, int(max_inflight if max_inflight is not None else default_inflight))
        self._clock = clock
        self._executor = ThreadPoolExecutor(max_workers=self.max_workers, thread_name_prefix=thread_name_prefix)
        self._lock = threading.RLock()
        self._records: Dict[Future[R], ScanTaskRecord[T]] = {}
        self._future_by_key: Dict[Hashable, Future[R]] = {}
        self._closed = False
        self._late_completed_total = 0
        self._late_failed_total = 0

    def _reap_locked(self) -> Tuple[int, int]:
        reaped = 0
        failed = 0
        for future, record in list(self._records.items()):
            if not future.done():
                continue
            # Results from a previous/deadline-expired cycle are intentionally
            # discarded.  Calling result() still observes the exception so it
            # cannot remain hidden in the Future object.
            try:
                future.result()
            except Exception:
                failed += 1
            self._records.pop(future, None)
            if self._future_by_key.get(record.key) is future:
                self._future_by_key.pop(record.key, None)
            reaped += 1
        self._late_completed_total += reaped
        self._late_failed_total += failed
        return reaped, failed

    def reap_late(self) -> Dict[str, int]:
        with self._lock:
            reaped, failed = self._reap_locked()
            return {
                "reaped": reaped,
                "failed": failed,
                "inflight": len(self._records),
                "late_completed_total": self._late_completed_total,
                "late_failed_total": self._late_failed_total,
            }

    def run_cycle(
        self,
        items: Iterable[T],
        *,
        key_fn: Callable[[T], Hashable],
        worker: Callable[[T], R],
        cycle_id: int,
        deadline_sec: float,
    ) -> ScanBatchResult[T, R]:
        """Run one bounded cycle in waves until the hard cycle deadline.

        ``max_inflight`` is a safety bound, not a truncation budget. Items that do
        not fit in the first wave remain outside the executor queue and are
        submitted as earlier tasks finish. This preserves full selected-universe
        coverage under healthy latency without allowing an unbounded Python queue
        during DNS/OS stalls.
        """
        started = self._clock()
        deadline_sec = max(0.05, float(deadline_sec))
        deadline_ts = started + deadline_sec
        pending = list(items)
        skipped_inflight: List[T] = []
        skipped_capacity: List[T] = []
        submitted_records: List[Tuple[Future[R], ScanTaskRecord[T]]] = []
        active: Dict[Future[R], ScanTaskRecord[T]] = {}
        completed: List[Tuple[T, R]] = []
        failed: List[Tuple[T, str]] = []
        timed_out: List[T] = []
        cancelled: List[T] = []

        with self._lock:
            if self._closed:
                raise RuntimeError("scan_executor_closed")
            late_reaped, _late_failed = self._reap_locked()
            filtered: List[T] = []
            for item in pending:
                key = key_fn(item)
                previous = self._future_by_key.get(key)
                if previous is not None and not previous.done():
                    skipped_inflight.append(item)
                else:
                    filtered.append(item)
            pending = filtered

        def submit_available() -> None:
            nonlocal pending
            with self._lock:
                if self._closed:
                    return
                while pending and len(self._records) < self.max_inflight and self._clock() < deadline_ts:
                    item = pending.pop(0)
                    key = key_fn(item)
                    previous = self._future_by_key.get(key)
                    if previous is not None and not previous.done():
                        skipped_inflight.append(item)
                        continue
                    future = self._executor.submit(worker, item)
                    record = ScanTaskRecord(
                        key=key,
                        payload=item,
                        cycle_id=int(cycle_id),
                        submitted_ts=self._clock(),
                        deadline_ts=deadline_ts,
                    )
                    self._records[future] = record
                    self._future_by_key[key] = future
                    submitted_records.append((future, record))
                    active[future] = record

        def collect_done(done_futures: Iterable[Future[R]]) -> None:
            with self._lock:
                for future in list(done_futures):
                    record = active.pop(future, None)
                    if record is None:
                        continue
                    try:
                        completed.append((record.payload, future.result()))
                    except Exception as exc:
                        failed.append((record.payload, f"{type(exc).__name__}:{exc}"))
                    self._records.pop(future, None)
                    if self._future_by_key.get(record.key) is future:
                        self._future_by_key.pop(record.key, None)

        while (pending or active) and self._clock() < deadline_ts:
            submit_available()
            if not active:
                # Capacity may be occupied by timed-out workers from earlier
                # cycles. Keep the unsent items outside the executor queue.
                break
            remaining = max(0.0, deadline_ts - self._clock())
            done, _not_done = wait(list(active), timeout=remaining, return_when=FIRST_COMPLETED)
            if not done:
                break
            collect_done(done)

        # Capture tasks that completed exactly at the deadline before classifying
        # the remaining active tasks as stale/timed out.
        final_done = [future for future in active if future.done()]
        if final_done:
            collect_done(final_done)

        with self._lock:
            for future, record in list(active.items()):
                timed_out.append(record.payload)
                if future.cancel():
                    cancelled.append(record.payload)
                    self._records.pop(future, None)
                    if self._future_by_key.get(record.key) is future:
                        self._future_by_key.pop(record.key, None)
                # Running tasks remain registered and are reaped later. Their
                # eventual results can never be admitted into another cycle.
            inflight = len(self._records)

        # These are not silently lost: the cycle deadline expired before they
        # could safely enter the bounded executor. The caller records them as
        # deferred and the network circuit breaker treats persistent occurrences
        # as degradation.
        skipped_capacity.extend(pending)

        return ScanBatchResult(
            cycle_id=int(cycle_id),
            submitted=len(submitted_records),
            skipped_inflight=skipped_inflight,
            skipped_capacity=skipped_capacity,
            completed=completed,
            failed=failed,
            timed_out=timed_out,
            cancelled_before_start=cancelled,
            late_reaped=late_reaped,
            inflight_after_cycle=inflight,
            elapsed_sec=max(0.0, self._clock() - started),
        )

    def snapshot(self) -> Dict[str, Any]:
        with self._lock:
            self._reap_locked()
            return {
                "max_workers": self.max_workers,
                "max_inflight": self.max_inflight,
                "inflight": len(self._records),
                "inflight_keys": [str(record.key) for record in self._records.values()][:100],
                "late_completed_total": self._late_completed_total,
                "late_failed_total": self._late_failed_total,
                "closed": self._closed,
            }

    def shutdown(self, *, wait_for_workers: bool = False) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
            futures = list(self._records)
            for future in futures:
                future.cancel()
        self._executor.shutdown(wait=bool(wait_for_workers), cancel_futures=True)


@dataclass
class NetworkCircuitSnapshot:
    state: str
    open_until_ts: float
    remaining_sec: float
    consecutive_degraded_cycles: int
    consecutive_healthy_cycles: int
    open_count: int
    last_reason: str
    last_cycle: Dict[str, Any]


class NetworkCircuitBreaker:
    """Conservative cycle-level network breaker.

    It opens only after repeated materially degraded scan cycles (or a critical
    market-context failure) and closes after the cooldown plus a successful
    probe.  The breaker pauses new scans; it never changes candidate admission.
    """

    def __init__(
        self,
        *,
        enabled: bool = True,
        degraded_cycles_to_open: int = 2,
        healthy_cycles_to_reset: int = 2,
        minimum_failures: int = 3,
        failure_ratio: float = 0.25,
        timeout_count: int = 2,
        base_cooldown_sec: float = 30.0,
        max_cooldown_sec: float = 300.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.enabled = bool(enabled)
        self.degraded_cycles_to_open = max(1, int(degraded_cycles_to_open))
        self.healthy_cycles_to_reset = max(1, int(healthy_cycles_to_reset))
        self.minimum_failures = max(1, int(minimum_failures))
        self.failure_ratio = min(1.0, max(0.0, float(failure_ratio)))
        self.timeout_count = max(1, int(timeout_count))
        self.base_cooldown_sec = max(1.0, float(base_cooldown_sec))
        self.max_cooldown_sec = max(self.base_cooldown_sec, float(max_cooldown_sec))
        self._clock = clock
        self._lock = threading.RLock()
        self._open_until_ts = 0.0
        self._consecutive_degraded = 0
        self._consecutive_healthy = 0
        self._open_count = 0
        self._last_reason = ""
        self._last_cycle: Dict[str, Any] = {}

    def remaining_sec(self, now: Optional[float] = None) -> float:
        current = self._clock() if now is None else float(now)
        with self._lock:
            return max(0.0, self._open_until_ts - current)

    def allow_cycle(self, now: Optional[float] = None) -> bool:
        if not self.enabled:
            return True
        return self.remaining_sec(now) <= 0.0

    def record_cycle(
        self,
        *,
        submitted: int,
        completed: int,
        failed: int,
        timed_out: int,
        critical_context_failure: bool = False,
        reason: str = "",
        now: Optional[float] = None,
    ) -> Dict[str, Any]:
        current = self._clock() if now is None else float(now)
        submitted = max(0, int(submitted))
        completed = max(0, int(completed))
        failed = max(0, int(failed))
        timed_out = max(0, int(timed_out))
        denominator = max(1, submitted)
        failure_fraction = (failed + timed_out) / denominator
        degraded = bool(
            critical_context_failure
            or timed_out >= self.timeout_count
            or ((failed + timed_out) >= self.minimum_failures and failure_fraction >= self.failure_ratio)
        )
        with self._lock:
            self._last_cycle = {
                "submitted": submitted,
                "completed": completed,
                "failed": failed,
                "timed_out": timed_out,
                "failure_ratio": round(failure_fraction, 6),
                "critical_context_failure": bool(critical_context_failure),
                "degraded": degraded,
            }
            if not self.enabled:
                return self.snapshot(now=current)
            if degraded:
                self._consecutive_degraded += 1
                self._consecutive_healthy = 0
                self._last_reason = str(reason or "network_scan_cycle_degraded")
                if self._consecutive_degraded >= self.degraded_cycles_to_open:
                    multiplier = min(8.0, 2.0 ** max(0, self._open_count))
                    cooldown = min(self.max_cooldown_sec, self.base_cooldown_sec * multiplier)
                    self._open_until_ts = max(self._open_until_ts, current + cooldown)
                    self._open_count += 1
            else:
                self._consecutive_healthy += 1
                if self._consecutive_healthy >= self.healthy_cycles_to_reset:
                    self._consecutive_degraded = 0
                    if current >= self._open_until_ts:
                        self._open_count = 0
                        self._last_reason = ""
            return self.snapshot(now=current)

    def snapshot(self, now: Optional[float] = None) -> Dict[str, Any]:
        current = self._clock() if now is None else float(now)
        with self._lock:
            remaining = max(0.0, self._open_until_ts - current)
            state = "DISABLED" if not self.enabled else "OPEN" if remaining > 0 else "CLOSED"
            return asdict(NetworkCircuitSnapshot(
                state=state,
                open_until_ts=self._open_until_ts,
                remaining_sec=remaining,
                consecutive_degraded_cycles=self._consecutive_degraded,
                consecutive_healthy_cycles=self._consecutive_healthy,
                open_count=self._open_count,
                last_reason=self._last_reason,
                last_cycle=dict(self._last_cycle),
            ))
