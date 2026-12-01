#!/usr/bin/env python3
"""Physically separated paper wallet/execution engine for TEKEL.

The engine never calls Binance private endpoints.  It preserves a deterministic
wallet, position and risk ledger on disk so paper results cannot leak into live
balances/state.  Execution remains a simulation; exchange-specific reject and
partial-fill scenarios are exercised by the dedicated execution test harness.
"""
from __future__ import annotations

import json
import os
import threading
import time
from copy import deepcopy
from dataclasses import asdict, dataclass
from decimal import Decimal, ROUND_DOWN
from pathlib import Path
from typing import Any, Dict, List, Optional


def D(value: Any) -> Decimal:
    return Decimal(str(value))


def _utc_day_key(ts: float) -> str:
    return time.strftime("%Y-%m-%d", time.gmtime(ts))


@dataclass
class PaperPosition:
    symbol: str
    base_asset: str
    qty: str
    buy_price: str
    buy_quote: str
    buy_fee: str
    buy_ts: float
    target_price: str
    stop_price: str
    max_price: str
    min_price: str
    last_price: str = "0"


class PaperEngine:
    STATE_SCHEMA_VERSION = 4

    def __init__(
        self,
        state_file: Path,
        journal_file: Path,
        *,
        starting_usdc: Decimal = Decimal("1000"),
        fee_rate: Decimal = Decimal("0.001"),
        slippage_pct: Decimal = Decimal("0.0005"),
        max_drawdown_pct: Decimal = Decimal("-0.15"),
        max_daily_realized_loss_pct: Decimal = Decimal("-0.08"),
        max_daily_closed_trades: int = 0,
        max_daily_losing_trades: int = 0,
        stop_after_consecutive_losses: int = 3,
        hard_halt_sec: int = 2 * 3600,
        recent_results_limit: int = 50,
        journal_max_bytes: int = 5_000_000,
        journal_backup_count: int = 3,
    ) -> None:
        self.state_file = Path(state_file)
        self.journal_file = Path(journal_file)
        self.starting_usdc = D(starting_usdc)
        self.fee_rate = max(Decimal("0"), D(fee_rate))
        self.slippage_pct = max(Decimal("0"), D(slippage_pct))
        self.max_drawdown_pct = min(Decimal("0"), D(max_drawdown_pct))
        self.max_daily_realized_loss_pct = min(Decimal("0"), D(max_daily_realized_loss_pct))
        # A zero daily-count limit means "disabled".  The live engine no longer
        # treats an ordinary loss count as a blanket daily trading ban, so paper
        # mode must not silently preserve that legacy behaviour either.
        self.max_daily_closed_trades = max(0, int(max_daily_closed_trades))
        self.max_daily_losing_trades = max(0, int(max_daily_losing_trades))
        self.stop_after_consecutive_losses = max(1, int(stop_after_consecutive_losses))
        self.hard_halt_sec = max(15 * 60, int(hard_halt_sec))
        self.recent_results_limit = max(3, int(recent_results_limit))
        self.journal_max_bytes = max(100_000, int(journal_max_bytes))
        self.journal_backup_count = max(1, int(journal_backup_count))

        self.free_usdc = self.starting_usdc
        self.position: Optional[PaperPosition] = None
        self.closed_trades = 0
        self.realized_net_pnl_usdc = Decimal("0")
        self.equity_high_watermark_usdc = self.starting_usdc
        self.last_equity_usdc = self.starting_usdc
        self.drawdown_pct = Decimal("0")
        self.daily_key = _utc_day_key(time.time())
        self.daily_start_equity_usdc = self.starting_usdc
        self.daily_realized_pnl_usdc = Decimal("0")
        self.daily_closed_trades = 0
        self.daily_losing_trades = 0
        self.consecutive_losses = 0
        self.last_realized_trade_ts = 0.0
        self.last_realized_pnl_pct = Decimal("0")
        self.recent_results: List[Dict[str, Any]] = []
        self.state_healthy = True
        self.recovery_required = False
        self.last_state_error = ""
        self.journal_healthy = True
        self.last_journal_error = ""
        self.journal_outbox: Dict[str, Dict[str, Any]] = {}
        self._lock = threading.RLock()
        self._load()
        with self._lock:
            if self.state_healthy and self.journal_outbox:
                self._flush_journal_outbox_locked()

    def _load(self) -> None:
        with self._lock:
            self._load_locked()

    def _load_locked(self) -> None:
        if not self.state_file.exists():
            return
        try:
            data = json.loads(self.state_file.read_text(encoding="utf-8"))
            schema_version = int(data.get("schema_version", 1) or 1)
            if schema_version > self.STATE_SCHEMA_VERSION:
                raise ValueError(
                    f"paper_state_schema_{schema_version}_newer_than_supported_{self.STATE_SCHEMA_VERSION}"
                )
            self.free_usdc = D(data.get("free_usdc", self.starting_usdc))
            self.closed_trades = int(data.get("closed_trades", 0))
            self.realized_net_pnl_usdc = D(data.get("realized_net_pnl_usdc", 0))
            self.equity_high_watermark_usdc = D(data.get("equity_high_watermark_usdc", self.starting_usdc))
            self.last_equity_usdc = D(data.get("last_equity_usdc", self.free_usdc))
            self.drawdown_pct = D(data.get("drawdown_pct", 0))
            self.daily_key = str(data.get("daily_key", _utc_day_key(time.time())))
            self.daily_start_equity_usdc = D(data.get("daily_start_equity_usdc", self.starting_usdc))
            self.daily_realized_pnl_usdc = D(data.get("daily_realized_pnl_usdc", 0))
            self.daily_closed_trades = int(data.get("daily_closed_trades", 0))
            self.daily_losing_trades = int(data.get("daily_losing_trades", 0))
            self.consecutive_losses = int(data.get("consecutive_losses", 0))
            self.last_realized_trade_ts = float(data.get("last_realized_trade_ts", 0.0) or 0.0)
            self.last_realized_pnl_pct = D(data.get("last_realized_pnl_pct", 0))
            recent_results = data.get("recent_results")
            self.recent_results = (
                [dict(row) for row in recent_results if isinstance(row, dict)][-self.recent_results_limit:]
                if isinstance(recent_results, list) else []
            )
            outbox = data.get("journal_outbox")
            self.journal_outbox = {str(k): dict(v) for k, v in outbox.items() if isinstance(v, dict)} if isinstance(outbox, dict) else {}
            self.journal_healthy = bool(data.get("journal_healthy", True))
            self.last_journal_error = str(data.get("last_journal_error", ""))
            row = data.get("position")
            if isinstance(row, dict):
                migrated = dict(row)
                migrated.setdefault("last_price", migrated.get("buy_price", "0"))
                self.position = PaperPosition(**migrated)
            else:
                self.position = None
            self.state_healthy = True
            self.recovery_required = bool(data.get("recovery_required", False))
            self.last_state_error = str(data.get("last_state_error", ""))
            self._roll_daily_locked(time.time())
            self._refresh_equity_locked()
        except Exception as exc:
            # Paper state is separate from live, but it must still fail closed so
            # a corrupt wallet cannot silently restart from the configured balance.
            self.state_healthy = False
            self.recovery_required = True
            self.last_state_error = f"paper_state_load_failed:{type(exc).__name__}:{exc}"
            self.position = None

    def _save(self) -> None:
        with self._lock:
            self._save_locked()

    def _save_locked(self) -> None:
        self.state_file.parent.mkdir(parents=True, exist_ok=True)
        transient_save_recovery = self.recovery_required and self.last_state_error.startswith("paper_state_save_failed:")
        persisted_recovery_required = False if transient_save_recovery else self.recovery_required
        persisted_last_state_error = "" if transient_save_recovery else self.last_state_error
        payload = {
            "schema_version": self.STATE_SCHEMA_VERSION,
            "saved_ts": time.time(),
            "free_usdc": str(self.free_usdc),
            "closed_trades": self.closed_trades,
            "realized_net_pnl_usdc": str(self.realized_net_pnl_usdc),
            "equity_high_watermark_usdc": str(self.equity_high_watermark_usdc),
            "last_equity_usdc": str(self.last_equity_usdc),
            "drawdown_pct": str(self.drawdown_pct),
            "daily_key": self.daily_key,
            "daily_start_equity_usdc": str(self.daily_start_equity_usdc),
            "daily_realized_pnl_usdc": str(self.daily_realized_pnl_usdc),
            "daily_closed_trades": self.daily_closed_trades,
            "daily_losing_trades": self.daily_losing_trades,
            "consecutive_losses": self.consecutive_losses,
            "last_realized_trade_ts": self.last_realized_trade_ts,
            "last_realized_pnl_pct": str(self.last_realized_pnl_pct),
            "recent_results": deepcopy(self.recent_results[-self.recent_results_limit:]),
            "journal_outbox": deepcopy(self.journal_outbox),
            "journal_healthy": self.journal_healthy,
            "last_journal_error": self.last_journal_error,
            # This payload describes the state *after* this atomic write succeeds.
            "state_healthy": True,
            "recovery_required": persisted_recovery_required,
            "last_state_error": persisted_last_state_error,
            "position": asdict(self.position) if self.position else None,
        }
        tmp = self.state_file.with_suffix(self.state_file.suffix + ".tmp")
        try:
            encoded = json.dumps(payload, indent=2)
            with tmp.open("w", encoding="utf-8") as handle:
                handle.write(encoded)
                handle.flush()
                os.fsync(handle.fileno())
            try:
                os.chmod(tmp, 0o600)
            except OSError:
                pass
            os.replace(tmp, self.state_file)
            try:
                directory_fd = os.open(str(self.state_file.parent), os.O_RDONLY)
                try:
                    os.fsync(directory_fd)
                finally:
                    os.close(directory_fd)
            except (AttributeError, OSError):
                pass
            self.state_healthy = True
            self.recovery_required = persisted_recovery_required
            self.last_state_error = persisted_last_state_error
        except Exception as exc:
            self.state_healthy = False
            self.recovery_required = True
            self.last_state_error = f"paper_state_save_failed:{type(exc).__name__}:{exc}"
            raise

    def _transaction_snapshot_locked(self) -> Dict[str, Any]:
        return {
            "free_usdc": self.free_usdc,
            "position": deepcopy(self.position),
            "closed_trades": self.closed_trades,
            "realized_net_pnl_usdc": self.realized_net_pnl_usdc,
            "equity_high_watermark_usdc": self.equity_high_watermark_usdc,
            "last_equity_usdc": self.last_equity_usdc,
            "drawdown_pct": self.drawdown_pct,
            "daily_key": self.daily_key,
            "daily_start_equity_usdc": self.daily_start_equity_usdc,
            "daily_realized_pnl_usdc": self.daily_realized_pnl_usdc,
            "daily_closed_trades": self.daily_closed_trades,
            "daily_losing_trades": self.daily_losing_trades,
            "consecutive_losses": self.consecutive_losses,
            "last_realized_trade_ts": self.last_realized_trade_ts,
            "last_realized_pnl_pct": self.last_realized_pnl_pct,
            "recent_results": deepcopy(self.recent_results),
            "journal_outbox": deepcopy(self.journal_outbox),
            "journal_healthy": self.journal_healthy,
            "last_journal_error": self.last_journal_error,
        }

    def _restore_transaction_locked(self, snapshot: Dict[str, Any]) -> None:
        self.free_usdc = D(snapshot["free_usdc"])
        self.position = deepcopy(snapshot["position"])
        self.closed_trades = int(snapshot["closed_trades"])
        self.realized_net_pnl_usdc = D(snapshot["realized_net_pnl_usdc"])
        self.equity_high_watermark_usdc = D(snapshot["equity_high_watermark_usdc"])
        self.last_equity_usdc = D(snapshot["last_equity_usdc"])
        self.drawdown_pct = D(snapshot["drawdown_pct"])
        self.daily_key = str(snapshot["daily_key"])
        self.daily_start_equity_usdc = D(snapshot["daily_start_equity_usdc"])
        self.daily_realized_pnl_usdc = D(snapshot["daily_realized_pnl_usdc"])
        self.daily_closed_trades = int(snapshot["daily_closed_trades"])
        self.daily_losing_trades = int(snapshot["daily_losing_trades"])
        self.consecutive_losses = int(snapshot["consecutive_losses"])
        self.last_realized_trade_ts = float(snapshot["last_realized_trade_ts"])
        self.last_realized_pnl_pct = D(snapshot["last_realized_pnl_pct"])
        self.recent_results = deepcopy(snapshot["recent_results"])
        self.journal_outbox = deepcopy(snapshot["journal_outbox"])
        self.journal_healthy = bool(snapshot["journal_healthy"])
        self.last_journal_error = str(snapshot["last_journal_error"])

    def _journal(self, event: str, **fields: Any) -> None:
        """Compatibility helper for non-transactional diagnostic events.

        Trade lifecycle events use the durable outbox.  This helper remains for
        bounded diagnostic logging and test tooling where no wallet mutation is
        coupled to the journal append.
        """
        with self._lock:
            row = {"event_id": f"paper_diag:{time.time_ns()}", "event": event, "ts": time.time(), **fields}
            self._append_journal_row_locked(row)

    def _journal_locked(self, event: str, **fields: Any) -> None:
        row = {"event_id": f"paper_diag:{time.time_ns()}", "event": event, "ts": time.time(), **fields}
        self._append_journal_row_locked(row)

    def _rotate_journal_locked(self, incoming_bytes: int) -> None:
        if not self.journal_file.exists():
            return
        if self.journal_file.stat().st_size + max(0, incoming_bytes) < self.journal_max_bytes:
            return
        oldest = self.journal_file.with_name(f"{self.journal_file.name}.{self.journal_backup_count}")
        if oldest.exists():
            oldest.unlink()
        for index in range(self.journal_backup_count - 1, 0, -1):
            src = self.journal_file.with_name(f"{self.journal_file.name}.{index}")
            if src.exists():
                src.replace(self.journal_file.with_name(f"{self.journal_file.name}.{index + 1}"))
        self.journal_file.replace(self.journal_file.with_name(f"{self.journal_file.name}.1"))

    def _journal_files_locked(self) -> List[Path]:
        rows = [self.journal_file]
        rows.extend(self.journal_file.with_name(f"{self.journal_file.name}.{index}") for index in range(1, self.journal_backup_count + 1))
        return rows

    def _journal_event_exists_locked(self, event_id: str) -> bool:
        target = str(event_id)
        for path in self._journal_files_locked():
            if not path.exists():
                continue
            try:
                with path.open("r", encoding="utf-8") as handle:
                    for line in handle:
                        if target not in line:
                            continue
                        try:
                            row = json.loads(line)
                        except json.JSONDecodeError:
                            continue
                        if str(row.get("event_id") or "") == target:
                            return True
            except OSError:
                continue
        return False

    def _queue_journal_locked(self, event_id: str, event: str, fields: Dict[str, Any]) -> None:
        self.journal_outbox[str(event_id)] = {
            "event_id": str(event_id),
            "event": str(event),
            "ts": time.time(),
            **deepcopy(fields),
        }

    def _append_journal_row_locked(self, row: Dict[str, Any]) -> None:
        self.journal_file.parent.mkdir(parents=True, exist_ok=True)
        line = json.dumps(row, default=str) + "\n"
        self._rotate_journal_locked(len(line.encode("utf-8")))
        with self.journal_file.open("a", encoding="utf-8") as handle:
            handle.write(line)
            handle.flush()
            os.fsync(handle.fileno())
        try:
            os.chmod(self.journal_file, 0o600)
        except OSError:
            pass

    def _flush_journal_outbox_locked(self) -> bool:
        if not self.journal_outbox:
            self.journal_healthy = True
            self.last_journal_error = ""
            return True
        delivered: Dict[str, Dict[str, Any]] = {}
        try:
            for event_id, row in list(self.journal_outbox.items()):
                if not self._journal_event_exists_locked(event_id):
                    self._append_journal_row_locked(row)
                delivered[event_id] = row
        except Exception as exc:
            self.journal_healthy = False
            self.last_journal_error = f"paper_journal_flush_failed:{type(exc).__name__}:{exc}"
            return False
        for event_id in delivered:
            self.journal_outbox.pop(event_id, None)
        self.journal_healthy = True
        self.last_journal_error = ""
        try:
            self._save_locked()
        except Exception:
            # Restore in-memory delivery obligations. The previously persisted
            # state already contains them; event IDs make replay idempotent.
            self.journal_outbox.update(delivered)
            return False
        return True

    def _roll_daily_locked(self, now: float) -> None:
        key = _utc_day_key(now)
        if key == self.daily_key:
            return
        self.daily_key = key
        self._refresh_equity_locked()
        self.daily_start_equity_usdc = self.last_equity_usdc
        self.daily_realized_pnl_usdc = Decimal("0")
        self.daily_closed_trades = 0
        self.daily_losing_trades = 0

    def _refresh_equity_locked(self, market_price: Optional[Decimal] = None) -> Decimal:
        equity = self.free_usdc
        if self.position is not None:
            p = self.position
            price = D(market_price) if market_price is not None and D(market_price) > 0 else D(p.last_price or p.buy_price)
            executable_price = price * (Decimal("1") - self.slippage_pct)
            gross = D(p.qty) * executable_price
            equity += gross - (gross * self.fee_rate)
        self.last_equity_usdc = equity
        if equity > self.equity_high_watermark_usdc:
            self.equity_high_watermark_usdc = equity
        self.drawdown_pct = (equity / self.equity_high_watermark_usdc) - Decimal("1") if self.equity_high_watermark_usdc > 0 else Decimal("0")
        return equity

    def risk_block_reason(self, *, now: Optional[float] = None) -> str:
        """Return only true paper operational/catastrophic hard stops.

        V8.23.28 aligns paper mode with the live adaptive-risk semantics:
        an ordinary loss, -8% recovery drawdown, or old -2.5% daily threshold
        does not become an indefinite/new-day blackout.  Repeated/catastrophic
        conditions can still arm a *bounded* hard window measured from the most
        recent realized loss.  Candidate-level CAUTION/DEFENSIVE tightening is
        applied by app.py using this paper ledger plus the same market context.
        """
        with self._lock:
            now_ts = time.time() if now is None else float(now)
            self._roll_daily_locked(now_ts)
            self._refresh_equity_locked()
            if self.recovery_required or not self.state_healthy:
                return "paper_state_recovery_required"
            if self.journal_outbox or not self.journal_healthy:
                return "paper_journal_delivery_pending"
            hard_window_active = bool(
                self.last_realized_trade_ts > 0
                and 0 <= now_ts - self.last_realized_trade_ts < self.hard_halt_sec
            )
            daily_ratio = self.daily_realized_pnl_usdc / self.daily_start_equity_usdc if self.daily_start_equity_usdc > 0 else Decimal("0")
            if hard_window_active and self.drawdown_pct <= self.max_drawdown_pct and self.consecutive_losses >= 2:
                return "paper_catastrophic_equity_hard_halt_active"
            if hard_window_active and daily_ratio <= self.max_daily_realized_loss_pct and self.daily_losing_trades >= 2:
                return "paper_severe_daily_loss_hard_halt_active"
            if self.max_daily_closed_trades > 0 and self.daily_closed_trades >= self.max_daily_closed_trades:
                return "paper_daily_trade_limit_active"
            if self.max_daily_losing_trades > 0 and self.daily_losing_trades >= self.max_daily_losing_trades:
                return "paper_daily_losing_trade_limit_active"
            if hard_window_active and self.consecutive_losses >= self.stop_after_consecutive_losses:
                return "paper_consecutive_loss_hard_halt_active"
            return ""

    def buy(
        self,
        *,
        symbol: str,
        base_asset: str,
        market_price: Decimal,
        spend_usdc: Decimal,
        target_pct: Decimal,
        stop_pct: Decimal,
        ts: Optional[float] = None,
    ) -> Dict[str, Any]:
        with self._lock:
            return self._buy_locked(
                symbol=symbol,
                base_asset=base_asset,
                market_price=market_price,
                spend_usdc=spend_usdc,
                target_pct=target_pct,
                stop_pct=stop_pct,
                ts=ts,
            )

    def _buy_locked(
        self,
        *,
        symbol: str,
        base_asset: str,
        market_price: Decimal,
        spend_usdc: Decimal,
        target_pct: Decimal,
        stop_pct: Decimal,
        ts: Optional[float] = None,
    ) -> Dict[str, Any]:
        block = self.risk_block_reason(now=ts)
        if block:
            raise RuntimeError(block)
        if self.position is not None:
            raise RuntimeError("paper_position_already_active")
        spend = min(max(Decimal("0"), D(spend_usdc)), self.free_usdc)
        if spend <= 0 or market_price <= 0:
            raise ValueError("invalid_paper_buy")
        fill_price = D(market_price) * (Decimal("1") + self.slippage_pct)
        fee = spend * self.fee_rate
        net_quote = spend - fee
        qty = (net_quote / fill_price).quantize(Decimal("0.00000001"), rounding=ROUND_DOWN)
        when = time.time() if ts is None else float(ts)
        transaction = self._transaction_snapshot_locked()
        self.free_usdc -= spend
        self.position = PaperPosition(
            symbol=symbol,
            base_asset=base_asset,
            qty=str(qty),
            buy_price=str(fill_price),
            buy_quote=str(spend),
            buy_fee=str(fee),
            buy_ts=when,
            target_price=str(fill_price * (Decimal("1") + D(target_pct))),
            stop_price=str(fill_price * (Decimal("1") + D(stop_pct))),
            max_price=str(fill_price),
            min_price=str(fill_price),
            last_price=str(fill_price),
        )
        self._refresh_equity_locked(fill_price)
        result = {
            "status": "FILLED", "side": "BUY", "symbol": symbol,
            "executedQty": str(qty), "cummulativeQuoteQty": str(spend),
            "price": str(fill_price), "fee_usdc": str(fee), "paper": True,
            "buy_ts": when,
        }
        event_id = f"paper_buy:{symbol}:{int(when * 1000)}"
        self._queue_journal_locked(event_id, "paper_buy_filled", result)
        try:
            self._save_locked()
        except Exception:
            state_error = self.last_state_error
            self._restore_transaction_locked(transaction)
            self.state_healthy = False
            self.recovery_required = True
            self.last_state_error = state_error
            raise
        journal_flushed = self._flush_journal_outbox_locked()
        result["persisted"] = True
        result["journal_flushed"] = journal_flushed
        result["journal_pending"] = bool(self.journal_outbox)
        return result

    def mark(self, market_price: Decimal, *, ts: Optional[float] = None, force_reason: str = "") -> Optional[Dict[str, Any]]:
        with self._lock:
            return self._mark_locked(D(market_price), ts=ts, force_reason=force_reason)

    def _mark_locked(self, market_price: Decimal, *, ts: Optional[float] = None, force_reason: str = "") -> Optional[Dict[str, Any]]:
        if self.position is None or market_price <= 0:
            return None
        transaction = self._transaction_snapshot_locked()
        p = self.position
        p.last_price = str(market_price)
        p.max_price = str(max(D(p.max_price), market_price))
        p.min_price = str(min(D(p.min_price), market_price))
        self._refresh_equity_locked(market_price)
        reason = force_reason
        if not reason and market_price >= D(p.target_price):
            reason = "paper_take_profit"
        if not reason and market_price <= D(p.stop_price):
            reason = "paper_stop_loss"
        if reason:
            return self._sell_locked(market_price=market_price, reason=reason, ts=ts, rollback_snapshot=transaction)
        try:
            self._save_locked()
        except Exception:
            state_error = self.last_state_error
            self._restore_transaction_locked(transaction)
            self.state_healthy = False
            self.recovery_required = True
            self.last_state_error = state_error
            raise
        if self.journal_outbox:
            self._flush_journal_outbox_locked()
        return None

    def sell(self, *, market_price: Decimal, reason: str, ts: Optional[float] = None) -> Dict[str, Any]:
        with self._lock:
            return self._sell_locked(market_price=D(market_price), reason=reason, ts=ts)

    def _sell_locked(
        self,
        *,
        market_price: Decimal,
        reason: str,
        ts: Optional[float] = None,
        rollback_snapshot: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        if self.position is None:
            raise RuntimeError("paper_position_missing")
        transaction = rollback_snapshot if rollback_snapshot is not None else self._transaction_snapshot_locked()
        p = self.position
        qty = D(p.qty)
        fill_price = market_price * (Decimal("1") - self.slippage_pct)
        gross_quote = qty * fill_price
        sell_fee = gross_quote * self.fee_rate
        net_quote = gross_quote - sell_fee
        buy_quote = D(p.buy_quote)
        net_pnl = net_quote - buy_quote
        when = time.time() if ts is None else float(ts)
        # Roll the risk day before applying this realization. At a UTC boundary
        # the opening equity must mark the still-open position once, not count
        # both the sale proceeds and the unsold position.
        p.last_price = str(market_price)
        self._refresh_equity_locked(market_price)
        self._roll_daily_locked(when)
        self.free_usdc += net_quote
        self.realized_net_pnl_usdc += net_pnl
        self.closed_trades += 1
        self.daily_realized_pnl_usdc += net_pnl
        self.daily_closed_trades += 1
        if net_pnl < 0:
            self.daily_losing_trades += 1
            self.consecutive_losses += 1
        else:
            self.consecutive_losses = 0
        realized_pct = net_pnl / buy_quote if buy_quote > 0 else Decimal("0")
        self.last_realized_trade_ts = when
        self.last_realized_pnl_pct = realized_pct
        self.recent_results.append({
            "ts": when,
            "symbol": p.base_asset,
            "trade_symbol": p.symbol,
            "pnl_pct": float(realized_pct),
            "hold_sec": max(0.0, when - float(p.buy_ts)),
            "reason": reason,
            "paper": True,
        })
        self.recent_results = self.recent_results[-self.recent_results_limit:]
        result = {
            "status": "FILLED", "side": "SELL", "symbol": p.symbol,
            "executedQty": str(qty), "cummulativeQuoteQty": str(gross_quote),
            "price": str(fill_price), "sell_fee_usdc": str(sell_fee),
            "realized_net_pnl_usdc": str(net_pnl),
            "realized_net_pnl_pct": float(realized_pct),
            "reason": reason, "buy_ts": p.buy_ts, "sell_ts": when,
            "max_price": p.max_price, "min_price": p.min_price, "paper": True,
        }
        self.position = None
        self._refresh_equity_locked()
        event_id = f"paper_close:{p.symbol}:{int(p.buy_ts * 1000)}:{int(when * 1000)}"
        self._queue_journal_locked(event_id, "paper_trade_closed", result)
        try:
            self._save_locked()
        except Exception:
            state_error = self.last_state_error
            self._restore_transaction_locked(transaction)
            self.state_healthy = False
            self.recovery_required = True
            self.last_state_error = state_error
            raise
        journal_flushed = self._flush_journal_outbox_locked()
        result["persisted"] = True
        result["journal_flushed"] = journal_flushed
        result["journal_pending"] = bool(self.journal_outbox)
        return result

    def snapshot(self) -> Dict[str, Any]:
        with self._lock:
            self._roll_daily_locked(time.time())
            self._refresh_equity_locked()
            daily_ratio = self.daily_realized_pnl_usdc / self.daily_start_equity_usdc if self.daily_start_equity_usdc > 0 else Decimal("0")
            return {
                "schema_version": self.STATE_SCHEMA_VERSION,
                "free_usdc": str(self.free_usdc),
                "closed_trades": self.closed_trades,
                "realized_net_pnl_usdc": str(self.realized_net_pnl_usdc),
                "equity_usdc": str(self.last_equity_usdc),
                "equity_high_watermark_usdc": str(self.equity_high_watermark_usdc),
                "drawdown_pct": str(self.drawdown_pct),
                "daily_key": self.daily_key,
                "daily_realized_pnl_usdc": str(self.daily_realized_pnl_usdc),
                "daily_realized_pnl_pct": str(daily_ratio),
                "daily_closed_trades": self.daily_closed_trades,
                "daily_losing_trades": self.daily_losing_trades,
                "consecutive_losses": self.consecutive_losses,
                "last_realized_trade_ts": self.last_realized_trade_ts,
                "last_realized_pnl_pct": str(self.last_realized_pnl_pct),
                "recent_results": deepcopy(self.recent_results[-self.recent_results_limit:]),
                "hard_halt_sec": self.hard_halt_sec,
                "risk_block_reason": self.risk_block_reason(),
                "state_healthy": self.state_healthy,
                "recovery_required": self.recovery_required,
                "last_state_error": self.last_state_error,
                "journal_healthy": self.journal_healthy,
                "last_journal_error": self.last_journal_error,
                "journal_outbox_count": len(self.journal_outbox),
                "position": asdict(self.position) if self.position else None,
                "state_file": str(self.state_file),
                "journal_file": str(self.journal_file),
            }
