#!/usr/bin/env python3
"""Fail-closed runtime configuration helpers for TEKEL."""
from __future__ import annotations

import os
from pathlib import Path
from typing import Dict, List, Mapping, MutableMapping, Optional, TypedDict

LIVE_CONFIRMATION_TOKEN = "I_UNDERSTAND_REAL_BINANCE_ORDERS"


class LiveTradingDecision(TypedDict):
    requested: bool
    confirmed: bool
    enabled: bool
    requested_raw: str
    confirmation_present: bool
    confirmation_token: str
    reasons: List[str]


def clean(value: Optional[str]) -> str:
    if value is None:
        return ""
    return str(value).replace("\ufeff", "").replace("\u200b", "").strip().strip('"').strip("'").strip()


def truthy(value: Optional[str]) -> bool:
    return clean(value).lower() in {"1", "true", "yes", "y", "on"}


def stdlib_dotenv_values(path: Path) -> Dict[str, str]:
    values: Dict[str, str] = {}
    if not Path(path).exists():
        return values
    for raw in Path(path).read_text(encoding="utf-8-sig", errors="replace").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        if key:
            values[key] = clean(value)
    return values


def load_env_without_override(path: Path, environ: Optional[MutableMapping[str, str]] = None) -> bool:
    """Load missing keys only. Process/supervisor values always win."""
    target = os.environ if environ is None else environ
    values = stdlib_dotenv_values(Path(path))
    for key, value in values.items():
        target.setdefault(key, value)
    return bool(values)


def live_trading_decision(environ: Optional[Mapping[str, str]] = None) -> LiveTradingDecision:
    source = os.environ if environ is None else environ
    requested_raw = clean(source.get("BINANCE_TRADING_ENABLED", "0"))
    confirmation_raw = clean(source.get("BOTAFIN_LIVE_CONFIRMATION", ""))
    requested = truthy(requested_raw)
    confirmed = confirmation_raw == LIVE_CONFIRMATION_TOKEN
    enabled = requested and confirmed
    reasons: List[str] = []
    if not requested:
        reasons.append("live_trading_not_requested")
    if requested and not confirmed:
        reasons.append("live_confirmation_missing_or_invalid")
    if enabled:
        reasons.append("live_trading_explicitly_requested_and_confirmed")
    return {
        "requested": requested,
        "confirmed": confirmed,
        "enabled": enabled,
        "requested_raw": requested_raw,
        "confirmation_present": bool(confirmation_raw),
        "confirmation_token": LIVE_CONFIRMATION_TOKEN,
        "reasons": reasons,
    }
