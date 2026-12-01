#!/usr/bin/env python3
"""Durable, idempotent shadow outcome tracking for TEKEL decisions.

The tracker is deliberately isolated from live and paper wallets. Every unique
executable research decision is persisted before it is exposed to callers. Open
and close journal events use a persistent outbox plus idempotency keys, so a disk
failure or process crash cannot silently remove a decision from the learning
set or duplicate it after restart.
"""
from __future__ import annotations

import json
import os
import threading
import time
from copy import deepcopy
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional

from tekel_adaptive_hold_engine import evaluate_adaptive_hold
from tekel_type_contracts import dict_list_or_empty, dict_or_empty


SCHEMA_VERSION = 3


def D(value: Any, default: str = "0") -> Decimal:
    try:
        return Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError):
        return Decimal(default)


def _fsync_directory(path: Path) -> None:
    try:
        directory_fd = os.open(str(path), os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(directory_fd)
    except OSError:
        pass
    finally:
        os.close(directory_fd)


def _atomic_json_write(path: Path, payload: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    data = json.dumps(payload, ensure_ascii=False, indent=2, default=str)
    with tmp.open("w", encoding="utf-8") as handle:
        handle.write(data)
        handle.flush()
        os.fsync(handle.fileno())
    try:
        os.chmod(tmp, 0o600)
    except OSError:
        pass
    os.replace(tmp, path)
    _fsync_directory(path.parent)


def _journal_files(path: Path, backup_count: int) -> List[Path]:
    return [path] + [path.with_name(f"{path.name}.{idx}") for idx in range(1, max(1, backup_count) + 1)]


def _journal_contains_event_id(path: Path, event_id: str, backup_count: int) -> bool:
    """Check recent journal tails for an idempotent outbox replay.

    Outbox duplicates are recent because state is persisted immediately before
    journal flush. Reading every rotated journal in full for every event made
    high-volume blocked-counterfactual research unnecessarily expensive.
    """
    if not event_id:
        return False
    needle = f'"event_id": {json.dumps(event_id, ensure_ascii=False)}'.encode("utf-8")
    tail_bytes = 2 * 1024 * 1024
    for candidate in _journal_files(path, backup_count):
        try:
            if not candidate.exists():
                continue
            size = candidate.stat().st_size
            with candidate.open("rb") as handle:
                if size > tail_bytes:
                    handle.seek(max(0, size - tail_bytes))
                data = handle.read()
            if needle in data:
                return True
        except OSError:
            continue
    return False


def _append_jsonl_idempotent(
    path: Path,
    row: Mapping[str, Any],
    *,
    event_id: str,
    max_bytes: int,
    backup_count: int,
) -> bool:
    """Append one event exactly once across current and rotated journals."""
    path.parent.mkdir(parents=True, exist_ok=True)
    if _journal_contains_event_id(path, event_id, backup_count):
        return False
    payload = dict(row)
    payload["event_id"] = event_id
    line = json.dumps(payload, ensure_ascii=False, default=str) + "\n"
    size = len(line.encode("utf-8"))
    if path.exists() and path.stat().st_size + size > max_bytes:
        oldest = path.with_name(f"{path.name}.{max(1, backup_count)}")
        if oldest.exists():
            oldest.unlink()
        for idx in range(max(1, backup_count) - 1, 0, -1):
            src = path.with_name(f"{path.name}.{idx}")
            dst = path.with_name(f"{path.name}.{idx + 1}")
            if src.exists():
                os.replace(src, dst)
        os.replace(path, path.with_name(f"{path.name}.1"))
    with path.open("a", encoding="utf-8") as handle:
        handle.write(line)
        handle.flush()
        os.fsync(handle.fileno())
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
    _fsync_directory(path.parent)
    return True


class ResearchOutcomeTracker:
    """Durable dual research tracker.

    ``active`` keeps every executable opportunity for unbiased opportunity
    research. ``single_slot_active`` independently simulates the production
    constraint of one capital slot and a price-path subset of the live exits.
    Neither stream is eligible to calibrate live until exact fills and all live
    inputs are replayed.
    """

    def __init__(
        self,
        state_file: Path,
        journal_file: Path,
        *,
        fee_rate: Decimal,
        slippage_pct: Decimal,
        max_hold_sec: float,
        max_active: int = 256,
        journal_max_bytes: int = 50 * 1024 * 1024,
        journal_backup_count: int = 10,
        recent_completed_limit: int = 1000,
        single_slot_enabled: bool = True,
        single_slot_exit_policy: Optional[Mapping[str, Any]] = None,
        mark_persist_interval_sec: float = 0.0,
    ) -> None:
        self.state_file = Path(state_file)
        self.journal_file = Path(journal_file)
        self.fee_rate = max(Decimal("0"), D(fee_rate))
        self.slippage_pct = max(Decimal("0"), D(slippage_pct))
        self.max_hold_sec = max(60.0, float(max_hold_sec))
        self.max_active = max(1, int(max_active))
        self.journal_max_bytes = max(1024 * 1024, int(journal_max_bytes))
        self.journal_backup_count = max(1, int(journal_backup_count))
        self.recent_completed_limit = max(20, int(recent_completed_limit))
        self.single_slot_enabled = bool(single_slot_enabled)
        self.single_slot_exit_policy = deepcopy(dict(single_slot_exit_policy or {}))
        self.mark_persist_interval_sec = max(0.0, float(mark_persist_interval_sec))
        self._last_mark_persist_ts = 0.0
        self._lock = threading.RLock()
        self.active: Dict[str, Dict[str, Any]] = {}
        self.completed_count = 0
        self.recent_completed: List[Dict[str, Any]] = []
        self.single_slot_active: Optional[Dict[str, Any]] = None
        self.single_slot_completed_count = 0
        self.single_slot_skipped_count = 0
        self.single_slot_recent_completed: List[Dict[str, Any]] = []
        self.seen_decisions: Dict[str, float] = {}
        self.journal_outbox: Dict[str, Dict[str, Any]] = {}
        self.state_healthy = True
        self.state_error = ""
        self.journal_healthy = True
        self.journal_error = ""
        self.last_error = ""
        self._load()
        with self._lock:
            if self.state_healthy and self.journal_outbox:
                self._flush_journal_outbox_locked()

    def _refresh_last_error_locked(self) -> None:
        self.last_error = self.state_error or self.journal_error

    def _payload_locked(self) -> Dict[str, Any]:
        return {
            "schema_version": SCHEMA_VERSION,
            "updated_ts": time.time(),
            "active": deepcopy(self.active),
            "completed_count": int(self.completed_count),
            "recent_completed": deepcopy(self.recent_completed[-self.recent_completed_limit:]),
            "single_slot_active": deepcopy(self.single_slot_active),
            "single_slot_completed_count": int(self.single_slot_completed_count),
            "single_slot_skipped_count": int(self.single_slot_skipped_count),
            "single_slot_recent_completed": deepcopy(self.single_slot_recent_completed[-self.recent_completed_limit:]),
            "seen_decisions": dict(self.seen_decisions),
            "journal_outbox": deepcopy(self.journal_outbox),
            "state_healthy": bool(self.state_healthy),
            "state_error": str(self.state_error),
            "journal_healthy": bool(self.journal_healthy),
            "journal_error": str(self.journal_error),
            "last_error": str(self.last_error),
            "policy": {
                "data_quality": "SHADOW_PROXY",
                "live_calibration_eligible": False,
                "all_opportunities_max_hold_sec": self.max_hold_sec,
                "single_slot_enabled": self.single_slot_enabled,
                "single_slot_exit_policy": deepcopy(self.single_slot_exit_policy),
                "single_slot_limitations": [
                    "no_exact_fills",
                    "no_user_data_execution_reports",
                    "no_tape_or_depth_exit_replay",
                    "no_oco_or_profit_runner_fill_simulation",
                    "no_capital_switch_replay",
                ],
                "journal_delivery": "persistent_idempotent_outbox",
                "mark_persist_interval_sec": self.mark_persist_interval_sec,
            },
        }

    def _load(self) -> None:
        with self._lock:
            if not self.state_file.exists():
                return
            try:
                payload = json.loads(self.state_file.read_text(encoding="utf-8"))
                if not isinstance(payload, dict):
                    raise ValueError("research_state_not_object")
                # Schema v2 migrates naturally: the single-slot stream starts empty
                # rather than pretending an arbitrary concurrent row owned capital.
                self.active = {
                    str(key): dict_or_empty(value)
                    for key, value in dict_or_empty(payload.get("active")).items()
                    if isinstance(value, dict)
                }
                self.completed_count = int(payload.get("completed_count", 0) or 0)
                recent = payload.get("recent_completed")
                self.recent_completed = dict_list_or_empty(recent)[-self.recent_completed_limit:]
                single = payload.get("single_slot_active")
                self.single_slot_active = dict(single) if isinstance(single, dict) else None
                self.single_slot_completed_count = int(payload.get("single_slot_completed_count", 0) or 0)
                self.single_slot_skipped_count = int(payload.get("single_slot_skipped_count", 0) or 0)
                single_recent = payload.get("single_slot_recent_completed")
                self.single_slot_recent_completed = dict_list_or_empty(single_recent)[-self.recent_completed_limit:]
                seen = payload.get("seen_decisions")
                self.seen_decisions = {str(k): float(v) for k, v in seen.items()} if isinstance(seen, dict) else {}
                outbox = payload.get("journal_outbox")
                self.journal_outbox = {str(k): dict(v) for k, v in outbox.items() if isinstance(v, dict)} if isinstance(outbox, dict) else {}
                self.state_healthy = True
                self.state_error = ""
                self.journal_healthy = bool(payload.get("journal_healthy", True))
                self.journal_error = str(payload.get("journal_error", "") or "")
                self._refresh_last_error_locked()
            except Exception as exc:
                self.state_healthy = False
                self.state_error = f"research_state_load_failed:{type(exc).__name__}:{exc}"
                self._refresh_last_error_locked()

    def _save_locked(self) -> bool:
        try:
            cutoff = time.time() - max(24 * 3600.0, self.max_hold_sec * 2.0)
            self.seen_decisions = {key: ts for key, ts in self.seen_decisions.items() if ts >= cutoff}
            self.state_healthy = True
            self.state_error = ""
            self._refresh_last_error_locked()
            _atomic_json_write(self.state_file, self._payload_locked())
            return True
        except Exception as exc:
            self.state_healthy = False
            self.state_error = f"research_state_save_failed:{type(exc).__name__}:{exc}"
            self._refresh_last_error_locked()
            return False

    def _data_snapshot_locked(self) -> Dict[str, Any]:
        return {
            "active": deepcopy(self.active),
            "completed_count": self.completed_count,
            "recent_completed": deepcopy(self.recent_completed),
            "single_slot_active": deepcopy(self.single_slot_active),
            "single_slot_completed_count": self.single_slot_completed_count,
            "single_slot_skipped_count": self.single_slot_skipped_count,
            "single_slot_recent_completed": deepcopy(self.single_slot_recent_completed),
            "seen_decisions": dict(self.seen_decisions),
            "journal_outbox": deepcopy(self.journal_outbox),
        }

    def _restore_data_locked(self, snapshot: Mapping[str, Any]) -> None:
        self.active = deepcopy(snapshot.get("active", {}))
        self.completed_count = int(snapshot.get("completed_count", 0) or 0)
        self.recent_completed = deepcopy(snapshot.get("recent_completed", []))
        single = snapshot.get("single_slot_active")
        self.single_slot_active = deepcopy(single) if isinstance(single, dict) else None
        self.single_slot_completed_count = int(snapshot.get("single_slot_completed_count", 0) or 0)
        self.single_slot_skipped_count = int(snapshot.get("single_slot_skipped_count", 0) or 0)
        self.single_slot_recent_completed = deepcopy(snapshot.get("single_slot_recent_completed", []))
        self.seen_decisions = dict(snapshot.get("seen_decisions", {}))
        self.journal_outbox = deepcopy(snapshot.get("journal_outbox", {}))

    def _queue_journal_event_locked(self, event_id: str, event: str, fields: Mapping[str, Any]) -> None:
        self.journal_outbox[event_id] = {"event_id": event_id, "event": event, "ts": time.time(), **deepcopy(dict(fields))}

    def _flush_journal_outbox_locked(self) -> bool:
        if not self.journal_outbox:
            self.journal_healthy = True
            self.journal_error = ""
            self._refresh_last_error_locked()
            return True
        delivered: List[str] = []
        try:
            for event_id, row in list(self.journal_outbox.items()):
                _append_jsonl_idempotent(
                    self.journal_file,
                    row,
                    event_id=event_id,
                    max_bytes=self.journal_max_bytes,
                    backup_count=self.journal_backup_count,
                )
                delivered.append(event_id)
        except Exception as exc:
            self.journal_healthy = False
            self.journal_error = f"research_journal_flush_failed:{type(exc).__name__}:{exc}"
            self._refresh_last_error_locked()
            return False
        for event_id in delivered:
            self.journal_outbox.pop(event_id, None)
        self.journal_healthy = True
        self.journal_error = ""
        self._refresh_last_error_locked()
        return self._save_locked()

    def _build_row(
        self,
        *,
        key: str,
        candidate: Mapping[str, Any],
        instant_profile: Mapping[str, Any],
        bid: Decimal,
        ask: Decimal,
        last: Decimal,
        target_pct: Decimal,
        invalidation_pct: Decimal,
        when: float,
    ) -> Optional[Dict[str, Any]]:
        reference = ask if ask > 0 else last if last > 0 else bid
        if reference <= 0:
            return None
        executable_entry = reference * (Decimal("1") + self.slippage_pct)
        target = executable_entry * (Decimal("1") + D(target_pct))
        stop = executable_entry * (Decimal("1") + D(invalidation_pct))
        path = dict_or_empty(candidate.get("trade_path_profile"))
        expectancy = dict_or_empty(candidate.get("net_expectancy_profile"))
        return {
            "decision_key": key,
            "decision_trace_id": candidate.get("decision_trace_id"),
            "opportunity_cycle_id": candidate.get("opportunity_cycle_id"),
            "execution_window_id": candidate.get("execution_window_id"),
            "symbol": candidate.get("symbol"),
            "scan_symbol": candidate.get("scan_symbol"),
            "trade_symbol": candidate.get("trade_symbol"),
            "movement_type": candidate.get("movement_type"),
            "movement_family": candidate.get("movement_family"),
            "alert_state": candidate.get("alert_state"),
            "entry_readiness": candidate.get("entry_readiness"),
            "path_classification": path.get("classification"),
            "entry_ts": when,
            "entry_reference_price": str(reference),
            "entry_executable_price": str(executable_entry),
            "entry_bid": str(bid),
            "entry_ask": str(ask),
            "target_pct": str(D(target_pct)),
            "invalidation_pct": str(D(invalidation_pct)),
            "target_price": str(target),
            "stop_price": str(stop),
            "last_price": str(reference),
            "max_price": str(reference),
            "min_price": str(reference),
            "current_unrealized_pct": 0.0,
            "max_unrealized_pct": 0.0,
            "min_unrealized_pct": 0.0,
            "target_hit_ts": 0.0,
            "stop_hit_ts": 0.0,
            "first_terminal": "",
            "predicted_probability_tp_before_invalidation": expectancy.get("probability_tp_before_invalidation"),
            "predicted_raw_probability_tp_before_invalidation": expectancy.get("raw_probability_tp_before_invalidation"),
            "predicted_net_expectancy_pct": expectancy.get("net_expectancy_pct"),
            "expected_mfe_p50_pct": path.get("expected_mfe_p50_pct"),
            "expected_mae_p50_pct": path.get("expected_mae_p50_pct"),
            "expected_time_to_mfe_sec": path.get("expected_time_to_mfe_sec"),
            "blocked_reason": candidate.get("blocked_reason"),
            "blocked_reasons": deepcopy(candidate.get("advanced_block_reasons")) if isinstance(candidate.get("advanced_block_reasons"), list) else [],
            "blocked_stage": candidate.get("blocked_stage"),
            "blocked_authority": deepcopy(candidate.get("blocked_authority")) if isinstance(candidate.get("blocked_authority"), dict) else {},
            "blocked_gate_profile": deepcopy(candidate.get("blocked_gate_profile")) if isinstance(candidate.get("blocked_gate_profile"), dict) else {},
            "shadow_gate_matrix": deepcopy(candidate.get("shadow_gate_matrix")) if isinstance(candidate.get("shadow_gate_matrix"), dict) else {},
            "all_blocking_gate_stages": deepcopy(candidate.get("all_blocking_gate_stages")) if isinstance(candidate.get("all_blocking_gate_stages"), list) else [],
            "unique_veto_at_decision": bool(candidate.get("unique_veto_at_decision", False)),
            "redundant_veto_at_decision": bool(candidate.get("redundant_veto_at_decision", False)),
            "live_matches_shadow_first": bool(candidate.get("live_matches_shadow_first", False)),
            "counterfactual_entry_price_quality": candidate.get("counterfactual_entry_price_quality"),
            "volume_vitality_profile": deepcopy(candidate.get("volume_vitality_profile")) if isinstance(candidate.get("volume_vitality_profile"), dict) else {},
            "entry_drawdown_profile": deepcopy(candidate.get("entry_drawdown_profile")) if isinstance(candidate.get("entry_drawdown_profile"), dict) else {},
            "normalized_entry_profile": deepcopy(candidate.get("normalized_entry_profile")) if isinstance(candidate.get("normalized_entry_profile"), dict) else {},
            "instant_execution_profile": dict(instant_profile),
            "data_quality": "SHADOW_PROXY",
            "live_calibration_eligible": False,
            "status": "OBSERVING",
        }

    def record_decision(
        self,
        *,
        decision_key: str,
        candidate: Mapping[str, Any],
        instant_profile: Mapping[str, Any],
        entry_bid: Decimal,
        entry_ask: Decimal,
        entry_last: Decimal,
        target_pct: Decimal,
        invalidation_pct: Decimal,
        ts: Optional[float] = None,
    ) -> Dict[str, Any]:
        when = float(ts or time.time())
        key = str(decision_key or "").strip()
        if not key:
            raise ValueError("research_decision_key_missing")
        with self._lock:
            if not self.state_healthy:
                return {"created": False, "persisted": False, "decision_key": key, "reason": "research_state_unhealthy", "error": self.last_error}
            if key in self.seen_decisions or key in self.active:
                return {"created": False, "decision_key": key, "reason": "duplicate_decision_identity"}
            if len(self.active) >= self.max_active:
                return {"created": False, "decision_key": key, "reason": "research_active_capacity_reached"}
            row = self._build_row(
                key=key,
                candidate=candidate,
                instant_profile=instant_profile,
                bid=D(entry_bid),
                ask=D(entry_ask),
                last=D(entry_last),
                target_pct=D(target_pct),
                invalidation_pct=D(invalidation_pct),
                when=when,
            )
            if row is None:
                return {"created": False, "decision_key": key, "reason": "research_entry_price_unavailable"}
            transaction = self._data_snapshot_locked()
            self.active[key] = row
            self.seen_decisions[key] = when
            self._queue_journal_event_locked(f"research_open:{key}", "research_decision_opened", row)
            single_status = "DISABLED"
            if self.single_slot_enabled:
                if self.single_slot_active is None:
                    self.single_slot_active = deepcopy(row)
                    self.single_slot_active["research_stream"] = "SINGLE_SLOT_PRICE_PATH_PROXY"
                    self.single_slot_active["status"] = "SINGLE_SLOT_ACTIVE"
                    single_status = "ACTIVE"
                    self._queue_journal_event_locked(f"research_single_slot_open:{key}", "research_single_slot_opened", self.single_slot_active)
                else:
                    single_status = "SKIPPED_CAPITAL_OCCUPIED"
                    self.single_slot_skipped_count += 1
                    self._queue_journal_event_locked(
                        f"research_single_slot_skip:{key}",
                        "research_single_slot_candidate_skipped",
                        {
                            **deepcopy(row),
                            "single_slot_status": single_status,
                            "occupied_by_decision_key": self.single_slot_active.get("decision_key"),
                            "occupied_by_trade_symbol": self.single_slot_active.get("trade_symbol"),
                        },
                    )
            if not self._save_locked():
                error = self.last_error
                self._restore_data_locked(transaction)
                return {"created": False, "persisted": False, "decision_key": key, "reason": "research_state_persist_failed", "error": error}
            journal_flushed = self._flush_journal_outbox_locked()
            return {
                "created": True,
                "persisted": True,
                "journal_flushed": journal_flushed,
                "journal_pending": bool(self.journal_outbox),
                "single_slot_status": single_status,
                "single_slot_active_decision_key": self.single_slot_active.get("decision_key") if self.single_slot_active else "",
                **deepcopy(row),
            }

    def active_trade_symbols(self) -> List[str]:
        with self._lock:
            symbols = {str(row.get("trade_symbol") or "") for row in self.active.values() if row.get("trade_symbol")}
            if self.single_slot_active and self.single_slot_active.get("trade_symbol"):
                symbols.add(str(self.single_slot_active.get("trade_symbol")))
            return sorted(symbols)

    @staticmethod
    def _update_mark(row: Dict[str, Any], mark: Decimal, when: float) -> Dict[str, float]:
        entry = D(row.get("entry_executable_price"))
        row["last_price"] = str(mark)
        row["max_price"] = str(max(D(row.get("max_price")), mark))
        prior_min = D(row.get("min_price"), str(mark))
        row["min_price"] = str(min(prior_min, mark))
        current = float((mark / entry) - Decimal("1"))
        mfe = float((D(row["max_price"]) / entry) - Decimal("1"))
        mae = float((D(row["min_price"]) / entry) - Decimal("1"))
        row["current_unrealized_pct"] = current
        row["max_unrealized_pct"] = mfe
        row["min_unrealized_pct"] = mae
        target = D(row.get("target_price"))
        stop = D(row.get("stop_price"))
        if not row.get("target_hit_ts") and mark >= target > 0:
            row["target_hit_ts"] = when
            if not row.get("first_terminal"):
                row["first_terminal"] = "TARGET"
        if not row.get("stop_hit_ts") and 0 < mark <= stop:
            row["stop_hit_ts"] = when
            if not row.get("first_terminal"):
                row["first_terminal"] = "STOP"
        return {"current": current, "mfe": mfe, "mae": mae}

    def _single_slot_proxy_reason(self, row: Dict[str, Any], *, age: float) -> str:
        terminal = str(row.get("first_terminal") or "")
        if terminal == "TARGET":
            return "research_single_slot_target_hit"
        if terminal == "STOP":
            return "research_single_slot_stop_hit"

        p = self.single_slot_exit_policy
        adaptive_cfg = p.get("adaptive_hold_config") if isinstance(p.get("adaptive_hold_config"), Mapping) else {}
        if adaptive_cfg:
            current = float(row.get("current_unrealized_pct", 0.0) or 0.0)
            mfe = float(row.get("max_unrealized_pct", 0.0) or 0.0)
            mae = float(row.get("min_unrealized_pct", 0.0) or 0.0)
            if mae <= -0.030 and mfe < 0.004:
                health = "failed"
                thesis = "FAILED"
            elif current <= -0.015 and mfe < 0.0035:
                health = "degraded"
                thesis = "DEGRADING"
            elif mfe >= 0.0075:
                health = "delayed_but_valid"
                thesis = "PROGRESSING"
            else:
                health = "watch"
                thesis = "STALLED"
            now_ts = float(row.get("entry_ts", 0.0) or 0.0) + float(age)
            samples = [
                sample
                for sample in dict_list_or_empty(row.get("adaptive_recovery_samples"))[-80:]
                if float(sample.get("ts", 0.0) or 0.0) >= now_ts - 480.0
            ]
            if not samples or now_ts - float(samples[-1].get("ts", 0.0) or 0.0) >= 5.0:
                samples.append({"ts": now_ts, "pct": current})
            else:
                samples[-1] = {"ts": now_ts, "pct": current}
            samples = samples[-40:]
            row["adaptive_recovery_samples"] = samples
            def _delta(h: float) -> float | None:
                eligible = [s for s in samples[:-1] if float(s.get("ts", 0.0) or 0.0) <= now_ts - h * 0.80]
                if not eligible:
                    return None
                ref = min(eligible, key=lambda s: abs(float(s.get("ts", 0.0) or 0.0) - (now_ts - h)))
                return current - float(ref.get("pct", 0.0) or 0.0)
            d1, d3, d5 = _delta(60.0), _delta(180.0), _delta(300.0)
            adaptive = evaluate_adaptive_hold(
                {
                    "age_sec": age,
                    "now_ts": now_ts,
                    "unrealized_pct": current,
                    "max_unrealized_pct": mfe,
                    "min_unrealized_pct": mae,
                    "thesis_health": health,
                    "thesis_progress_state": thesis,
                    "entry_drawdown_risk": str(
                        dict_or_empty(row.get("entry_drawdown_profile")).get("risk")
                        or "unknown"
                    ),
                    "recovery_velocity_1m_pct": d1 or 0.0,
                    "recovery_velocity_3m_pct": d3 or 0.0,
                    "recovery_velocity_5m_pct": d5 or 0.0,
                    "recovery_velocity_sample_count": sum(x is not None for x in (d1, d3, d5)),
                    "adaptive_recovery_capture_active": bool(row.get("adaptive_recovery_capture_active", False)),
                    "adaptive_recovery_capture_started_ts": float(row.get("adaptive_recovery_capture_started_ts", 0.0) or 0.0),
                    "adaptive_recovery_capture_peak_pct": float(row.get("adaptive_recovery_capture_peak_pct", current) or current),
                    "adaptive_recovery_capture_floor_pct": float(row.get("adaptive_recovery_capture_floor_pct", current) or current),
                },
                {},  # price-path proxy deliberately has no current tape/depth
                {},  # and no synchronized market context
                {},
                adaptive_cfg,
            )
            row["adaptive_hold_proxy_profile"] = adaptive
            row["adaptive_recovery_capture_active"] = bool(adaptive.get("recovery_capture_active", False))
            row["adaptive_recovery_capture_started_ts"] = float(adaptive.get("recovery_capture_started_age_sec", row.get("adaptive_recovery_capture_started_ts", 0.0)) or 0.0)
            row["adaptive_recovery_capture_peak_pct"] = float(adaptive.get("recovery_capture_peak_pct", row.get("adaptive_recovery_capture_peak_pct", current)) or current)
            row["adaptive_recovery_capture_floor_pct"] = float(adaptive.get("recovery_capture_floor_pct", row.get("adaptive_recovery_capture_floor_pct", current)) or current)
            if str(adaptive.get("action", "hold")) == "exit":
                reasons = adaptive.get("exit_reason_codes") if isinstance(adaptive.get("exit_reason_codes"), list) else []
                token = str(reasons[0] if reasons else "adaptive_exit").replace(" ", "_")
                return f"research_single_slot_adaptive_hold_proxy:{token}"
            return ""

        # Backward-compatible fallback for old persisted research states/configs.
        # Keep the legacy proxy semantics when no adaptive-hold configuration is present;
        # this preserves replay/test comparability for historical V8.23.x datasets.
        current = float(row.get("current_unrealized_pct", 0.0) or 0.0)
        mfe = float(row.get("max_unrealized_pct", 0.0) or 0.0)
        mae = float(row.get("min_unrealized_pct", 0.0) or 0.0)
        giveback = mfe - current

        def enabled(prefix: str) -> bool:
            return bool(p.get(f"{prefix}_enabled", False))

        def f(name: str, default: float) -> float:
            try:
                return float(p.get(name, default))
            except (TypeError, ValueError):
                return default

        fast_condition = bool(
            enabled("fast_no_followthrough")
            and age >= f("fast_no_followthrough_min_age_sec", 300.0)
            and mfe <= f("fast_no_followthrough_max_mfe_pct", 0.0025)
            and current <= f("fast_no_followthrough_min_current_loss_pct", -0.0035)
            and mae <= f("fast_no_followthrough_min_drawdown_pct", -0.0045)
        )
        required_confirmations = max(1, int(f("fast_no_followthrough_required_confirmations", 2.0)))
        confirmation_spacing = max(0.0, f("fast_no_followthrough_confirmation_spacing_sec", 30.0))
        if fast_condition:
            now_ts = float(row.get("entry_ts", 0.0) or 0.0) + float(age)
            last_confirmation_ts = float(row.get("fast_no_followthrough_last_confirmation_ts", 0.0) or 0.0)
            confirmations = int(row.get("fast_no_followthrough_confirmations", 0) or 0)
            if confirmations == 0 or now_ts - last_confirmation_ts >= confirmation_spacing:
                confirmations += 1
                row["fast_no_followthrough_confirmations"] = confirmations
                row["fast_no_followthrough_last_confirmation_ts"] = now_ts
            if confirmations >= required_confirmations:
                return "research_single_slot_fast_no_followthrough_proxy_confirmed"
        else:
            row["fast_no_followthrough_confirmations"] = 0
            row["fast_no_followthrough_last_confirmation_ts"] = 0.0
        if enabled("zero_mfe") and age >= f("zero_mfe_min_age_sec", 1800.0) and mfe <= f("zero_mfe_max_mfe_pct", 0.006) and current <= f("zero_mfe_min_current_loss_pct", -0.012) and mae <= f("zero_mfe_min_drawdown_pct", -0.015):
            return "research_single_slot_zero_mfe_proxy"
        if enabled("near_target_decay") and age >= f("near_target_decay_min_age_sec", 2700.0) and f("near_target_decay_min_mfe_pct", 0.0085) <= mfe <= f("near_target_decay_max_mfe_pct", 0.0119) and current <= f("near_target_decay_max_current_pct", 0.0035) and giveback >= f("near_target_decay_min_giveback_pct", 0.006):
            return "research_single_slot_near_target_decay_proxy"
        if enabled("mfe_giveback") and age >= f("mfe_giveback_min_age_sec", 900.0) and f("mfe_giveback_min_mfe_pct", 0.004) <= mfe <= f("mfe_giveback_max_mfe_pct", 0.0118) and giveback >= f("mfe_giveback_min_giveback_pct", 0.006) and current <= f("mfe_giveback_min_current_loss_pct", -0.004) and mae <= f("mfe_giveback_min_drawdown_pct", -0.008):
            return "research_single_slot_mfe_giveback_proxy"
        if enabled("capital_occupancy") and age >= f("capital_occupancy_min_age_sec", 14400.0) and mfe < f("capital_occupancy_max_mfe_pct", 0.006) and current <= f("capital_occupancy_min_current_loss_pct", -0.006) and mae <= f("capital_occupancy_min_drawdown_pct", -0.012):
            return "research_single_slot_capital_occupancy_proxy"
        if age >= self.max_hold_sec:
            return "research_single_slot_horizon_complete"
        return ""

    def _closed_result(self, row: Mapping[str, Any], *, when: float, reason: str, stream: str) -> Dict[str, Any]:
        entry = D(row.get("entry_executable_price"))
        mark = D(row.get("last_price"))
        target = D(row.get("target_price"))
        stop = D(row.get("stop_price"))
        if reason.endswith("target_hit"):
            reference = target
        elif reason.endswith("stop_hit"):
            reference = stop
        else:
            reference = mark
        executable_exit = reference * (Decimal("1") - self.slippage_pct)
        gross_return = (executable_exit / entry) - Decimal("1")
        net_return = gross_return - (self.fee_rate * Decimal("2"))
        age = max(0.0, when - float(row.get("entry_ts", when) or when))
        return {
            **deepcopy(dict(row)),
            "research_stream": stream,
            "status": "CLOSED",
            "close_ts": when,
            "hold_sec": age,
            "close_reason": reason,
            "exit_reference_price": str(reference),
            "exit_executable_price": str(executable_exit),
            "realized_net_pnl_pct": float(net_return),
            "pnl_data_quality": "SHADOW_PRICE_PATH_PROXY" if stream == "SINGLE_SLOT_PRICE_PATH_PROXY" else "SHADOW_PROXY",
            "live_calibration_eligible": False,
            "time_to_target_sec": max(0.0, float(row.get("target_hit_ts", 0.0)) - float(row.get("entry_ts", 0.0))) if row.get("target_hit_ts") else 0.0,
            "time_to_stop_sec": max(0.0, float(row.get("stop_hit_ts", 0.0)) - float(row.get("entry_ts", 0.0))) if row.get("stop_hit_ts") else 0.0,
        }

    def mark_prices(self, prices: Mapping[str, Mapping[str, Any]], *, ts: Optional[float] = None) -> List[Dict[str, Any]]:
        when = float(ts or time.time())
        completed: List[Dict[str, Any]] = []
        with self._lock:
            if not self.state_healthy:
                return []
            transaction = self._data_snapshot_locked()
            changed = False
            for key, row in list(self.active.items()):
                symbol = str(row.get("trade_symbol") or "")
                quote = prices.get(symbol, {})
                bid = D(quote.get("bid")); last = D(quote.get("last")); mark = bid if bid > 0 else last
                if mark <= 0 or D(row.get("entry_executable_price")) <= 0:
                    continue
                changed = True
                self._update_mark(row, mark, when)
                age = max(0.0, when - float(row.get("entry_ts", when) or when))
                terminal = str(row.get("first_terminal") or "")
                if terminal or age >= self.max_hold_sec:
                    reason = "research_target_hit" if terminal == "TARGET" else "research_stop_hit" if terminal == "STOP" else "research_horizon_complete"
                    result = self._closed_result(row, when=when, reason=reason, stream="ALL_OPPORTUNITIES")
                    completed.append(deepcopy(result))
                    self.recent_completed.append(deepcopy(result)); self.recent_completed = self.recent_completed[-self.recent_completed_limit:]
                    del self.active[key]
                    self.completed_count += 1
                    self._queue_journal_event_locked(f"research_close:{key}", "research_decision_closed", result)

            if self.single_slot_active is not None:
                row = self.single_slot_active
                symbol = str(row.get("trade_symbol") or "")
                quote = prices.get(symbol, {})
                bid = D(quote.get("bid")); last = D(quote.get("last")); mark = bid if bid > 0 else last
                if mark > 0 and D(row.get("entry_executable_price")) > 0:
                    changed = True
                    self._update_mark(row, mark, when)
                    age = max(0.0, when - float(row.get("entry_ts", when) or when))
                    reason = self._single_slot_proxy_reason(row, age=age)
                    if reason:
                        single_result = self._closed_result(row, when=when, reason=reason, stream="SINGLE_SLOT_PRICE_PATH_PROXY")
                        completed.append(deepcopy(single_result))
                        self.single_slot_recent_completed.append(deepcopy(single_result)); self.single_slot_recent_completed = self.single_slot_recent_completed[-self.recent_completed_limit:]
                        self.single_slot_completed_count += 1
                        key = str(row.get("decision_key") or "")
                        self.single_slot_active = None
                        self._queue_journal_event_locked(f"research_single_slot_close:{key}", "research_single_slot_closed", single_result)

            if not changed:
                if self.journal_outbox:
                    self._flush_journal_outbox_locked()
                return []
            persist_due = bool(
                completed
                or self.mark_persist_interval_sec <= 0
                or (when - self._last_mark_persist_ts) >= self.mark_persist_interval_sec
            )
            if persist_due:
                if not self._save_locked():
                    self._restore_data_locked(transaction)
                    return []
                self._last_mark_persist_ts = when
                journal_flushed = self._flush_journal_outbox_locked()
            else:
                journal_flushed = not bool(self.journal_outbox)
            for result in completed:
                result["persisted"] = persist_due
                result["journal_flushed"] = journal_flushed
                result["journal_pending"] = bool(self.journal_outbox)
        return completed

    @staticmethod
    def _aggregate(rows: List[Dict[str, Any]], min_samples: int) -> Dict[str, Any]:
        def median(values: List[float]) -> float:
            cleaned = sorted(values)
            if not cleaned:
                return 0.0
            mid = len(cleaned) // 2
            return cleaned[mid] if len(cleaned) % 2 else (cleaned[mid - 1] + cleaned[mid]) / 2.0

        def numeric(field: str, source: Optional[List[Dict[str, Any]]] = None) -> List[float]:
            out: List[float] = []
            for row in source if source is not None else rows:
                value = row.get(field)
                if value in (None, ""):
                    continue
                try:
                    out.append(float(value))
                except (TypeError, ValueError):
                    pass
            return out

        pnls = numeric("realized_net_pnl_pct")
        target_hits = [row for row in rows if row.get("target_hit_ts")]
        stop_hits = [row for row in rows if row.get("stop_hit_ts")]
        expectancy_errors: List[float] = []
        mfe_errors: List[float] = []
        mae_errors: List[float] = []
        time_errors: List[float] = []

        def append_delta(row: Mapping[str, Any], target: List[float], actual_key: str, expected_key: str) -> None:
            actual = row.get(actual_key)
            expected = row.get(expected_key)
            if actual in (None, "") or expected in (None, ""):
                return
            try:
                target.append(float(actual) - float(expected))
            except (TypeError, ValueError):
                pass

        for row in rows:
            append_delta(row, expectancy_errors, "realized_net_pnl_pct", "predicted_net_expectancy_pct")
            append_delta(row, mfe_errors, "max_unrealized_pct", "expected_mfe_p50_pct")
            append_delta(row, mae_errors, "min_unrealized_pct", "expected_mae_p50_pct")
            if row.get("target_hit_ts"):
                append_delta(row, time_errors, "time_to_target_sec", "expected_time_to_mfe_sec")
        return {
            "status": "READY_FOR_DIAGNOSTIC_REVIEW" if len(rows) >= max(1, int(min_samples)) else "INSUFFICIENT_DATA",
            "sample_count": len(rows),
            "target_hit_rate": len(target_hits) / len(rows) if rows else 0.0,
            "stop_hit_rate": len(stop_hits) / len(rows) if rows else 0.0,
            "win_rate": len([value for value in pnls if value > 0]) / len(pnls) if pnls else 0.0,
            "sum_net_pnl_pct": sum(pnls),
            "mean_net_pnl_pct": sum(pnls) / len(pnls) if pnls else 0.0,
            "median_net_pnl_pct": median(pnls),
            "median_mfe_pct": median(numeric("max_unrealized_pct")),
            "median_mae_pct": median(numeric("min_unrealized_pct")),
            "median_time_to_target_sec": median(numeric("time_to_target_sec", target_hits)),
            "median_predicted_net_expectancy_pct": median(numeric("predicted_net_expectancy_pct")),
            "median_expected_mfe_p50_pct": median(numeric("expected_mfe_p50_pct")),
            "median_expected_mae_p50_pct": median(numeric("expected_mae_p50_pct")),
            "median_expected_time_to_mfe_sec": median(numeric("expected_time_to_mfe_sec")),
            "median_net_expectancy_error_pct": median(expectancy_errors),
            "median_mfe_prediction_error_pct": median(mfe_errors),
            "median_mae_prediction_error_pct": median(mae_errors),
            "median_time_to_target_error_sec": median(time_errors),
            "live_calibration_eligible": False,
        }

    def diagnostics(self, *, min_samples: int = 20) -> Dict[str, Any]:
        with self._lock:
            all_rows = deepcopy(self.recent_completed)
            single_rows = deepcopy(self.single_slot_recent_completed)
        grouped: Dict[str, List[Dict[str, Any]]] = {}
        for row in all_rows:
            grouped.setdefault(str(row.get("path_classification") or "unknown"), []).append(row)
        paths = {path: self._aggregate(items, min_samples) for path, items in grouped.items()}
        return {
            "status": "READY_FOR_DIAGNOSTIC_REVIEW" if len(all_rows) >= max(1, int(min_samples)) else "INSUFFICIENT_DATA",
            "sample_count": len(all_rows),
            "minimum_samples": max(1, int(min_samples)),
            "all_opportunities": self._aggregate(all_rows, min_samples),
            "single_slot": self._aggregate(single_rows, min_samples),
            "single_slot_skipped_count": self.single_slot_skipped_count,
            "paths": paths,
            "data_quality": "SHADOW_PRICE_PATH_PROXY",
            "live_calibration_eligible": False,
            "auto_live_mutation": False,
            "state_healthy": self.state_healthy,
            "journal_healthy": self.journal_healthy,
            "journal_outbox_count": len(self.journal_outbox),
        }

    def snapshot(self) -> Dict[str, Any]:
        with self._lock:
            return {
                "schema_version": SCHEMA_VERSION,
                "active_count": len(self.active),
                "completed_count": self.completed_count,
                "single_slot_enabled": self.single_slot_enabled,
                "single_slot_active": deepcopy(self.single_slot_active),
                "single_slot_completed_count": self.single_slot_completed_count,
                "single_slot_skipped_count": self.single_slot_skipped_count,
                "seen_decision_count": len(self.seen_decisions),
                "journal_outbox_count": len(self.journal_outbox),
                "state_healthy": self.state_healthy,
                "state_error": self.state_error,
                "journal_healthy": self.journal_healthy,
                "journal_error": self.journal_error,
                "last_error": self.last_error,
                "state_file": str(self.state_file),
                "journal_file": str(self.journal_file),
                "active": deepcopy(self.active),
                "recent_completed": deepcopy(self.recent_completed[-50:]),
                "single_slot_recent_completed": deepcopy(self.single_slot_recent_completed[-50:]),
                "single_slot_exit_policy": deepcopy(self.single_slot_exit_policy),
                "live_calibration_eligible": False,
            }
