#!/usr/bin/env python3
"""Binance Spot order identity and mutation-error safety helpers.

This module is intentionally independent from app.py so every BUY/SELL/OCO path can
share one clientOrderId contract and one mutation-result classifier.
"""
from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from typing import Any, Mapping, Optional

try:
    import requests
except Exception:  # pragma: no cover - dependency guard belongs to app.py
    requests = None  # type: ignore

CLIENT_ORDER_ID_MAX_LEN = 36
CLIENT_ORDER_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,36}$")

DETERMINISTIC_REJECT = "DETERMINISTIC_REJECT"
EXECUTION_UNCERTAIN = "EXECUTION_UNCERTAIN"
LOCAL_FAILURE = "LOCAL_FAILURE"


@dataclass(frozen=True)
class MutationErrorClassification:
    classification: str
    status_code: Optional[int]
    code: Optional[int]
    message: str
    reason: str

    @property
    def execution_uncertain(self) -> bool:
        return self.classification == EXECUTION_UNCERTAIN

    @property
    def deterministic_reject(self) -> bool:
        return self.classification == DETERMINISTIC_REJECT


def _clean_component(value: Any, *, fallback: str, max_len: int) -> str:
    raw = re.sub(r"[^A-Za-z0-9_-]+", "", str(value or "").strip())
    if not raw:
        raw = fallback
    if len(raw) <= max_len:
        return raw
    digest = hashlib.sha1(raw.encode("utf-8", errors="ignore"), usedforsecurity=False).hexdigest()[:6]
    keep = max(1, max_len - 7)
    return f"{raw[:keep]}_{digest}"[:max_len]


def validate_client_order_id(client_order_id: Any, *, context: str = "clientOrderId") -> str:
    value = str(client_order_id or "").strip()
    if not CLIENT_ORDER_ID_RE.fullmatch(value):
        raise ValueError(
            f"{context} must match [A-Za-z0-9_-] and be 1..{CLIENT_ORDER_ID_MAX_LEN} chars: "
            f"value={value!r}, length={len(value)}"
        )
    return value


def build_client_order_id(
    prefix: Any,
    asset_token: Any,
    epoch_token: Any,
    *,
    sequence: Optional[int] = None,
) -> str:
    """Build a legal <=36-char Binance clientOrderId.

    The timestamp stays visible because recovery uses it. Components are shortened
    deterministically before the final defensive hash fallback.
    """
    epoch = re.sub(r"\D+", "", str(epoch_token or ""))[-13:] or "0"
    prefix_clean = _clean_component(prefix, fallback="ord", max_len=13).strip("_") or "ord"
    asset_clean = _clean_component(asset_token, fallback="ASSET", max_len=10).strip("_") or "ASSET"
    suffix = f"{asset_clean}_{epoch}"
    if sequence is not None:
        suffix = f"{suffix}x{abs(int(sequence)) % 1000}"
    candidate = f"{prefix_clean}_{suffix}"
    if len(candidate) <= CLIENT_ORDER_ID_MAX_LEN and CLIENT_ORDER_ID_RE.fullmatch(candidate):
        return candidate

    # Preserve the epoch and a readable prefix. Hash the asset component when space is tight.
    seq_text = f"x{abs(int(sequence)) % 1000}" if sequence is not None else ""
    budget = CLIENT_ORDER_ID_MAX_LEN - len(prefix_clean) - len(epoch) - len(seq_text) - 2
    if budget < 3:
        prefix_clean = _clean_component(prefix_clean, fallback="ord", max_len=max(3, len(prefix_clean) + budget - 3))
        budget = CLIENT_ORDER_ID_MAX_LEN - len(prefix_clean) - len(epoch) - len(seq_text) - 2
    digest = hashlib.sha1(
        str(asset_token or "ASSET").encode("utf-8", errors="ignore"), usedforsecurity=False
    ).hexdigest()[:6].upper()
    if budget <= 6:
        asset_compact = digest[: max(1, budget)]
    else:
        readable = asset_clean[: max(1, budget - 7)]
        asset_compact = f"{readable}_{digest}"[:budget]
    candidate = f"{prefix_clean}_{asset_compact}_{epoch}{seq_text}"[:CLIENT_ORDER_ID_MAX_LEN]
    return validate_client_order_id(candidate)


def _extract_payload(exc: BaseException) -> Mapping[str, Any]:
    payload = getattr(exc, "payload", None)
    return payload if isinstance(payload, Mapping) else {}


def classify_mutation_exception(exc: BaseException) -> MutationErrorClassification:
    """Classify whether an order mutation could have reached Binance matching engine.

    Conservative policy:
    - Explicit 4xx client/request rejects are deterministic except 418/429, which the
      existing runtime deliberately treats as potentially ambiguous for mutations.
    - HTTP 5xx and transport timeout/connection failures are execution-uncertain.
    - Binance -1006/-1007 are explicitly execution-unknown semantics.
    - Local validation/programming failures are deterministic local failures and must
      never trigger clientOrderId lookup loops.
    """
    payload = _extract_payload(exc)
    status_raw = getattr(exc, "status_code", None)
    try:
        status = int(status_raw) if status_raw is not None else None
    except Exception:
        status = None
    code_raw = payload.get("code") if payload else getattr(exc, "code", None)
    try:
        code = int(code_raw) if code_raw is not None else None
    except Exception:
        code = None
    msg = str(payload.get("msg") if payload else str(exc) or "")

    if code in {-1006, -1007}:
        return MutationErrorClassification(EXECUTION_UNCERTAIN, status, code, msg, "binance_execution_status_unknown_code")
    # Binance reports a reused clientOrderId as HTTP 400 / -2010.  The *second*
    # mutation is deterministically rejected, but that response proves an order
    # with the same durable identity may already exist.  Treating it as an
    # ordinary request rejection lets callers erase the pending identity and can
    # falsely mark a live, exchange-protected position as unprotected.  Every
    # order path must therefore reconcile the exact clientOrderId before it is
    # allowed to decide that no mutation reached the matching engine.
    if code == -2010 and "duplicate order" in msg.lower():
        return MutationErrorClassification(
            EXECUTION_UNCERTAIN,
            status,
            code,
            msg,
            "duplicate_client_order_id_requires_identity_reconciliation",
        )
    if status is not None:
        if status in {418, 429} or status >= 500:
            return MutationErrorClassification(EXECUTION_UNCERTAIN, status, code, msg, "http_mutation_result_potentially_unknown")
        if 400 <= status < 500:
            return MutationErrorClassification(DETERMINISTIC_REJECT, status, code, msg, "http_client_request_rejected")

    if requests is not None and isinstance(exc, requests.RequestException):
        return MutationErrorClassification(EXECUTION_UNCERTAIN, status, code, msg, "transport_failure_after_mutation_attempt")
    if isinstance(exc, (TimeoutError, ConnectionError)):
        return MutationErrorClassification(EXECUTION_UNCERTAIN, status, code, msg, "transport_failure_after_mutation_attempt")

    return MutationErrorClassification(LOCAL_FAILURE, status, code, msg, "local_or_unclassified_failure")
