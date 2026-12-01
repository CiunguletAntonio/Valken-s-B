#!/usr/bin/env python3
"""Versioned runtime-state migration for TEKEL.

V12 keeps all V11 execution guarantees and persists the requested, exchange-safe
and actually submitted trailing-delta audit fields for every staged OCO.
A trade close, risk counters and the obligation to write audit/calibration journals
are persisted atomically so a crash cannot duplicate PnL or lose the explanation.
Any active legacy trade is migrated into a reconciliation-required state until
Binance balances/orders are checked by the startup recovery layer.
"""
from __future__ import annotations

from copy import deepcopy
from decimal import Decimal, InvalidOperation
from typing import Any, Dict, Mapping, Tuple

CURRENT_SCHEMA_VERSION = 12

_ACTIVE_LEGACY_STATUSES = {
    "BUYING", "BUY_SUBMIT_UNCERTAIN", "BUY_PARTIAL_UNCERTAIN",
    "HOLDING", "SELLING", "SELL_PARTIAL", "SELL_STATUS_UNKNOWN",
    "POSITION_UNPROTECTED", "AWAITING_MANUAL_RECONCILE", "EXITING",
    "STATE_RECOVERY_REQUIRED",
}

_RUNTIME_NUMERIC_FIELDS = {
    "last_realized_trade_ts", "last_realized_pnl_pct", "post_loss_cooldown_until_ts",
    "daily_risk_realized_pnl_pct", "daily_risk_stop_until_ts", "daily_risk_reference_free_usdc",
    "global_risk_stop_until_ts", "binance_rate_limit_cooldown_until_ts",
    "equity_high_watermark_usdc", "last_equity_usdc", "last_equity_check_ts",
    "equity_drawdown_pct", "equity_drawdown_stop_until_ts",
    "equity_drawdown_breach_ts", "equity_drawdown_breach_equity_usdc",
    "equity_drawdown_rearm_anchor_usdc", "equity_drawdown_episode_floor_usdc",
    "equity_drawdown_last_rearm_ts", "equity_drawdown_recovery_mode_entered_ts",
}
_RUNTIME_NONNEGATIVE_INTEGER_FIELDS = {
    "consecutive_losses", "daily_risk_closed_trades", "daily_risk_losing_trades",
    "equity_drawdown_rearm_count",
}
_RUNTIME_BOOLEAN_FIELDS = {"equity_drawdown_episode_active"}
_ACTIVE_NUMERIC_FIELDS = {
    "detect_ts", "detect_price", "first_detection_ts", "first_detection_price",
    "current_signal_ts", "current_signal_price", "last_strategy_signal_ts",
    "last_strategy_signal_price", "last_buy_ready_transition_ts", "last_buy_ready_ts",
    "last_live_trigger_ts", "selection_ts", "selection_price", "buy_ts",
    "buy_submitted_ts", "buy_transact_time", "buy_price", "buy_qty", "buy_quote_qty",
    "gross_buy_qty", "net_buy_qty", "available_base_qty", "protected_qty",
    "buy_base_commission", "buy_fee_usdc", "sell_fee_usdc", "residual_base_qty",
    "cumulative_sell_qty", "cumulative_sell_quote_qty", "cumulative_sell_fee_usdc",
    "cumulative_sell_base_commission_qty", "pending_exchange_started_ts",
    "target_sell_price", "sell_transact_time", "sell_price", "sell_qty",
    "exit_reason_ts", "uncertain_exit_first_ts", "uncertain_exit_last_attempt_ts",
    "uncertain_exit_next_retry_ts", "oco_floor_stop_price", "oco_floor_limit_price",
    "adaptive_recovery_capture_started_ts", "adaptive_recovery_capture_peak_pct",
    "adaptive_recovery_capture_floor_pct", "staged_runner_last_eval_ts",
    "staged_runner_last_transition_ts", "staged_runner_floor_high_water_pct",
    "runner_core_qty", "runner_core_target_price", "runner_leg_qty",
}
_ACTIVE_OPTIONAL_INTEGER_FIELDS = {
    "buy_order_id", "sell_order_id", "pending_replace_old_order_id", "oco_order_list_id",
    "oco_target_order_id", "oco_floor_order_id", "uncertain_exit_attempt_count",
    "stale_rebase_count", "runner_reprice_count", "profit_extension_count",
    "staged_runner_stage", "staged_runner_confirmation_count",
    "staged_runner_transition_sequence", "staged_runner_trailing_delta_bips",
    "staged_runner_trailing_requested_bips", "staged_runner_trailing_max_safe_bips",
    "runner_core_order_id",
}
_ACTIVE_BOOLEAN_FIELDS = {
    "quantity_reconciliation_required", "runner_active", "profit_extension_active",
    "adaptive_recovery_capture_active",
}
_ACTIVE_STRING_FIELDS = {
    "status", "symbol", "base_asset", "scan_symbol", "buy_client_order_id",
    "sell_client_order_id", "exit_client_order_id", "pending_sell_client_order_id",
    "pending_oco_list_client_order_id", "pending_oco_target_client_order_id",
    "pending_oco_floor_client_order_id", "oco_list_client_order_id",
    "oco_target_client_order_id", "oco_floor_client_order_id",
    "pending_runner_core_client_order_id", "pending_runner_transition_json",
    "staged_runner_state", "staged_runner_strength",
    "staged_runner_candidate_fingerprint", "staged_runner_decision_json",
    "staged_runner_trailing_reason",
    "runner_core_client_order_id", "runner_core_status",
}


def _finite_decimal(value: Any, field: str) -> Decimal:
    if isinstance(value, bool) or value is None or value == "":
        raise ValueError(f"runtime_state_invalid_number:{field}")
    try:
        number = Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError) as exc:
        raise ValueError(f"runtime_state_invalid_number:{field}") from exc
    if not number.is_finite():
        raise ValueError(f"runtime_state_non_finite_number:{field}")
    return number


def _validate_mapping_rows(payload: Mapping[str, Any], field: str) -> None:
    if field not in payload:
        return
    value = payload.get(field)
    if not isinstance(value, dict):
        raise ValueError(f"runtime_state_invalid_mapping:{field}")
    for key, row in value.items():
        if not str(key) or not isinstance(row, dict):
            raise ValueError(f"runtime_state_invalid_mapping_row:{field}:{key}")


def _validate_list_rows(payload: Mapping[str, Any], field: str) -> None:
    if field not in payload:
        return
    value = payload.get(field)
    if not isinstance(value, list):
        raise ValueError(f"runtime_state_invalid_list:{field}")
    if any(not isinstance(row, dict) for row in value):
        raise ValueError(f"runtime_state_invalid_list_row:{field}")


def validate_runtime_state_payload(payload: Mapping[str, Any]) -> None:
    """Reject corrupt money-sensitive state before any global is mutated.

    Missing legacy fields remain migratable, but present risk counters, order
    identities and bounded ledgers must have the shape written by TEKEL.  A
    syntactically valid JSON file must never reset a circuit breaker to zero or
    discard an undelivered close effect merely because one nested value changed
    type.
    """
    if not isinstance(payload, Mapping):
        raise ValueError("runtime_state_not_mapping")
    active = payload.get("active_trade")
    if not isinstance(active, dict):
        raise ValueError("runtime_state_invalid_mapping:active_trade")

    for field in _RUNTIME_NUMERIC_FIELDS:
        if field in payload:
            _finite_decimal(payload.get(field), field)
    if "daily_risk_reference_free_usdc" in payload:
        reference = _finite_decimal(payload.get("daily_risk_reference_free_usdc"), "daily_risk_reference_free_usdc")
        if reference < 0:
            raise ValueError("runtime_state_invalid_daily_risk_reference_free_usdc")
    for field in _RUNTIME_NONNEGATIVE_INTEGER_FIELDS:
        if field in payload:
            value = _finite_decimal(payload.get(field), field)
            if value < 0 or value != value.to_integral_value():
                raise ValueError(f"runtime_state_invalid_nonnegative_integer:{field}")
    for field in _RUNTIME_BOOLEAN_FIELDS:
        if field in payload and not isinstance(payload.get(field), bool):
            raise ValueError(f"runtime_state_invalid_boolean:{field}")

    for field in _ACTIVE_NUMERIC_FIELDS:
        if field in active:
            _finite_decimal(active.get(field), f"active_trade.{field}")
    for field in _ACTIVE_OPTIONAL_INTEGER_FIELDS:
        if field in active and active.get(field) not in (None, ""):
            value = _finite_decimal(active.get(field), f"active_trade.{field}")
            if value < 0 or value != value.to_integral_value():
                raise ValueError(f"runtime_state_invalid_nonnegative_integer:active_trade.{field}")
    if "staged_runner_score" in active and type(active["staged_runner_score"]) is not int:
        raise ValueError("runtime_state_invalid_signed_integer:active_trade.staged_runner_score")
    for field in _ACTIVE_BOOLEAN_FIELDS:
        if field in active and not isinstance(active.get(field), bool):
            raise ValueError(f"runtime_state_invalid_boolean:active_trade.{field}")
    for field in _ACTIVE_STRING_FIELDS:
        if field in active and not isinstance(active.get(field), str):
            raise ValueError(f"runtime_state_invalid_string:active_trade.{field}")

    for field in ("trade_history", "global_risk_recent_results"):
        _validate_list_rows(payload, field)
    for field in (
        "close_effects_outbox", "post_sell_continuation", "post_loss_recovery",
    ):
        _validate_mapping_rows(payload, field)

    if "playbook_performance_ledger" in payload:
        ledger = payload.get("playbook_performance_ledger")
        if not isinstance(ledger, dict):
            raise ValueError("runtime_state_invalid_mapping:playbook_performance_ledger")
        for signature, row in ledger.items():
            if not str(signature) or not isinstance(row, dict):
                raise ValueError(f"runtime_state_invalid_playbook_row:{signature}")
            if "samples" in row:
                samples = row.get("samples")
                if not isinstance(samples, list) or any(not isinstance(sample, dict) for sample in samples):
                    raise ValueError(f"runtime_state_invalid_playbook_samples:{signature}")


def migrate_state_payload(payload: Mapping[str, Any]) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    if not isinstance(payload, Mapping):
        raise ValueError("runtime_state_not_mapping")
    out = deepcopy(dict(payload or {}))
    source_schema = int(out.get("schema_version") or 1)
    if source_schema > CURRENT_SCHEMA_VERSION:
        raise ValueError(
            "runtime state schema is newer than this application: "
            f"source={source_schema}, supported={CURRENT_SCHEMA_VERSION}"
        )
    source = source_schema
    applied: list[str] = []

    trade = out.get("active_trade")
    if not isinstance(trade, dict):
        if source == CURRENT_SCHEMA_VERSION:
            raise ValueError("runtime_state_invalid_mapping:active_trade")
        trade = {}
        out["active_trade"] = trade

    if source < 2:
        legacy_qty = trade.get("buy_qty", 0.0)
        # Gross legacy quantity is useful evidence, but net/available/protected
        # cannot be asserted without fee/order/balance reconciliation.
        trade.setdefault("gross_buy_qty", legacy_qty)
        trade.setdefault("net_buy_qty", 0.0)
        trade.setdefault("available_base_qty", 0.0)
        trade.setdefault("protected_qty", 0.0)
        trade.setdefault("buy_base_commission", 0.0)
        trade.setdefault("buy_fee_usdc", 0.0)
        trade.setdefault("buy_fee_quality", "MIGRATED_RECONCILIATION_REQUIRED")
        trade.setdefault("buy_commission_json", "")
        trade.setdefault("sell_fee_usdc", 0.0)
        trade.setdefault("sell_fee_quality", "MIGRATED_RECONCILIATION_REQUIRED")
        trade.setdefault("sell_commission_json", "")
        trade.setdefault("accounting_data_quality", "MIGRATED_RECONCILIATION_REQUIRED")
        trade.setdefault("residual_base_qty", 0.0)
        applied.append("v1_to_v2_execution_accounting_fields_conservative")
        source = 2

    if source < 3:
        active_status = str(trade.get("status", "IDLE") or "IDLE")
        legacy_active = active_status in _ACTIVE_LEGACY_STATUSES or bool(trade.get("symbol")) or float(trade.get("buy_qty") or 0.0) > 0
        trade.setdefault("buy_order_status", "")
        trade.setdefault("execution_uncertainty_reason", "")
        trade.setdefault("quantity_reconciliation_required", False)
        trade.setdefault("cumulative_sell_qty", 0.0)
        trade.setdefault("cumulative_sell_quote_qty", 0.0)
        trade.setdefault("cumulative_sell_fee_usdc", 0.0)
        trade.setdefault("sell_execution_ledger_json", "")
        if legacy_active:
            trade["quantity_reconciliation_required"] = True
            trade["execution_uncertainty_reason"] = "legacy_state_requires_binance_reconciliation"
            trade["status"] = "STATE_RECOVERY_REQUIRED"
            trade["protection_state"] = "STATE_RECONCILIATION_REQUIRED"
            trade["protection_reason"] = "legacy_state_requires_binance_reconciliation"
            trade["net_buy_qty"] = 0.0
            trade["available_base_qty"] = 0.0
            trade["protected_qty"] = 0.0
        applied.append("v2_to_v3_execution_uncertainty_and_sell_ledger")
        source = 3

    if source < 4:
        trade.setdefault("cumulative_sell_base_commission_qty", 0.0)
        applied.append("v3_to_v4_cumulative_sell_base_commission_inventory")
        source = 4

    if source < 5:
        trade.setdefault("pending_sell_client_order_id", "")
        trade.setdefault("pending_replace_old_order_id", None)
        trade.setdefault("pending_oco_list_client_order_id", "")
        trade.setdefault("pending_oco_target_client_order_id", "")
        trade.setdefault("pending_oco_floor_client_order_id", "")
        trade.setdefault("pending_exchange_started_ts", 0.0)
        applied.append("v4_to_v5_pending_exchange_identity_fields")
        source = 5

    if source < 6:
        out.setdefault("close_effects_outbox", {})
        applied.append("v5_to_v6_durable_close_effects_outbox")
        source = 6

    if source < 7:
        trade.setdefault("exit_reason_code", "")
        trade.setdefault("exit_reason_detail", "")
        trade.setdefault("exit_reason_profile_json", "")
        trade.setdefault("exit_reason_ts", 0.0)
        trade.setdefault("uncertain_exit_first_ts", 0.0)
        trade.setdefault("uncertain_exit_last_attempt_ts", 0.0)
        trade.setdefault("uncertain_exit_next_retry_ts", 0.0)
        trade.setdefault("uncertain_exit_attempt_count", 0)
        trade.setdefault("uncertain_exit_last_classification", "")
        applied.append("v6_to_v7_authoritative_exit_and_bounded_uncertain_recovery")
        source = 7

    if source < 8:
        trade.setdefault("adaptive_recovery_samples_json", "")
        trade.setdefault("adaptive_recovery_capture_active", False)
        trade.setdefault("adaptive_recovery_capture_started_ts", 0.0)
        trade.setdefault("adaptive_recovery_capture_peak_pct", 0.0)
        trade.setdefault("adaptive_recovery_capture_floor_pct", 0.0)
        applied.append("v7_to_v8_adaptive_recovery_capture_state")
        source = 8

    if source < 9:
        trade.setdefault("pending_runner_core_client_order_id", "")
        trade.setdefault("pending_runner_transition_json", "")
        trade.setdefault("staged_runner_state", "STANDARD_LIMIT_ACTIVE")
        trade.setdefault("staged_runner_stage", 0)
        trade.setdefault("staged_runner_strength", "")
        trade.setdefault("staged_runner_score", 0)
        trade.setdefault("staged_runner_last_eval_ts", 0.0)
        trade.setdefault("staged_runner_last_transition_ts", 0.0)
        trade.setdefault("staged_runner_confirmation_count", 0)
        trade.setdefault("staged_runner_transition_sequence", 0)
        trade.setdefault("staged_runner_candidate_fingerprint", "")
        trade.setdefault("staged_runner_decision_json", "")
        trade.setdefault("staged_runner_floor_high_water_pct", 0.0)
        trade.setdefault("staged_runner_trailing_delta_bips", 0)
        trade.setdefault("runner_core_order_id", None)
        trade.setdefault("runner_core_client_order_id", "")
        trade.setdefault("runner_core_qty", 0.0)
        trade.setdefault("runner_core_target_price", 0.0)
        trade.setdefault("runner_core_status", "")
        trade.setdefault("runner_leg_qty", 0.0)
        applied.append("v8_to_v9_staged_oco_core_runner_state")
        source = 9

    if source < 10:
        legacy_stop = float(out.get("equity_drawdown_stop_until_ts") or 0.0)
        legacy_drawdown = float(out.get("equity_drawdown_pct") or 0.0)
        last_equity = float(out.get("last_equity_usdc") or 0.0)
        out.setdefault("equity_drawdown_episode_active", bool(legacy_stop > 0 and legacy_drawdown < 0))
        out.setdefault("equity_drawdown_breach_ts", 0.0)
        out.setdefault("equity_drawdown_breach_equity_usdc", last_equity)
        out.setdefault("equity_drawdown_rearm_anchor_usdc", last_equity)
        out.setdefault("equity_drawdown_episode_floor_usdc", last_equity)
        out.setdefault("equity_drawdown_last_rearm_ts", 0.0)
        out.setdefault("equity_drawdown_rearm_count", 0)
        out.setdefault("equity_drawdown_recovery_mode_entered_ts", 0.0)
        applied.append("v9_to_v10_bounded_equity_drawdown_episode_state")
        source = 10

    if source < 11:
        # V8.23.25/26 persisted fixed stop timestamps whose meaning changed in
        # V8.23.27. Preserve all loss/equity evidence, but never inherit those
        # timers as trading bans. Runtime recomputes CAUTION/DEFENSIVE/HARD_HALT
        # from the actual last-loss age, loss streak, equity and fresh market.
        legacy_stops = {
            "post_loss_cooldown_until_ts": float(out.get("post_loss_cooldown_until_ts") or 0.0),
            "daily_risk_stop_until_ts": float(out.get("daily_risk_stop_until_ts") or 0.0),
            "global_risk_stop_until_ts": float(out.get("global_risk_stop_until_ts") or 0.0),
            "equity_drawdown_stop_until_ts": float(out.get("equity_drawdown_stop_until_ts") or 0.0),
        }
        out["legacy_v10_risk_stop_snapshot"] = legacy_stops
        out["post_loss_cooldown_until_ts"] = 0.0
        out["daily_risk_stop_until_ts"] = 0.0
        out["daily_risk_stop_reason"] = ""
        out["global_risk_stop_until_ts"] = 0.0
        out["global_risk_stop_reason"] = ""
        out["equity_drawdown_stop_until_ts"] = 0.0
        if bool(out.get("equity_drawdown_episode_active", False)):
            out["equity_drawdown_recovery_mode_entered_ts"] = max(
                float(out.get("equity_drawdown_recovery_mode_entered_ts") or 0.0),
                float(out.get("last_realized_trade_ts") or 0.0),
            )
        applied.append("v10_to_v11_adaptive_post_loss_risk_recovery_semantics")
        source = 11

    if source < 12:
        trade.setdefault("staged_runner_trailing_requested_bips", int(trade.get("staged_runner_trailing_delta_bips") or 0))
        trade.setdefault("staged_runner_trailing_max_safe_bips", int(trade.get("staged_runner_trailing_delta_bips") or 0))
        trade.setdefault("staged_runner_trailing_reason", "migrated_v11_actual_delta_only")
        applied.append("v11_to_v12_staged_oco_trailing_audit_fields")
        source = 12

    out["schema_version"] = CURRENT_SCHEMA_VERSION
    return out, {
        "source_schema_version": source_schema,
        "target_schema_version": CURRENT_SCHEMA_VERSION,
        "migrations_applied": applied,
        "reconciliation_required": bool(trade.get("quantity_reconciliation_required", False)),
    }
