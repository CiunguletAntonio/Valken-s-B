#!/usr/bin/env python3
"""Fail-closed validation for network destinations used by live TEKEL.

Private REST and User Data Stream traffic carries API-key material.  A typo or
hostile environment override must therefore stop live startup before any
credential-bearing request is attempted.
"""
from __future__ import annotations

from typing import List, TypedDict
from urllib.parse import SplitResult, urlsplit


OFFICIAL_REST_HOSTS = frozenset(
    {
        "api.binance.com",
        "api-gcp.binance.com",
        "api1.binance.com",
        "api2.binance.com",
        "api3.binance.com",
        "api4.binance.com",
    }
)
OFFICIAL_MARKET_WS_HOSTS = frozenset({"stream.binance.com"})
OFFICIAL_USER_DATA_WS_HOSTS = frozenset({"ws-api.binance.com"})


class EndpointSecurityResult(TypedDict):
    ok: bool
    errors: List[str]
    rest_host: str
    market_ws_host: str
    user_data_ws_host: str
    websocket_ssl_verify: bool


def _parse_url(label: str, value: str, errors: List[str]) -> SplitResult | None:
    raw_value = str(value or "")
    if any(ord(character) < 32 or ord(character) == 127 for character in raw_value):
        # urllib.parse deliberately strips TAB/CR/LF before parsing.  For a
        # credential-bearing destination that normalization is too permissive:
        # reject the supplied value instead of validating a transformed URL.
        errors.append(f"{label}_control_character_forbidden")
    try:
        parsed = urlsplit(raw_value.strip())
        # Accessing .port performs validation and may raise ValueError.
        _ = parsed.port
    except (TypeError, ValueError) as exc:
        errors.append(f"{label}_invalid_url:{type(exc).__name__}")
        return None
    if not parsed.scheme or not parsed.hostname:
        errors.append(f"{label}_missing_scheme_or_host")
        return None
    if parsed.username is not None or parsed.password is not None:
        errors.append(f"{label}_userinfo_forbidden")
    if parsed.fragment:
        errors.append(f"{label}_fragment_forbidden")
    return parsed


def _validate_rest(value: str, errors: List[str]) -> str:
    parsed = _parse_url("rest", value, errors)
    if parsed is None:
        return ""
    host = str(parsed.hostname or "").lower()
    if parsed.scheme.lower() != "https":
        errors.append("rest_https_required")
    if host not in OFFICIAL_REST_HOSTS:
        errors.append(f"rest_host_not_official:{host or 'missing'}")
    if parsed.port not in {None, 443}:
        errors.append(f"rest_port_not_allowed:{parsed.port}")
    if parsed.path not in {"", "/"}:
        errors.append("rest_base_path_not_allowed")
    if parsed.query:
        errors.append("rest_query_forbidden")
    return host


def _validate_market_ws(value: str, errors: List[str]) -> str:
    parsed = _parse_url("market_ws", value, errors)
    if parsed is None:
        return ""
    host = str(parsed.hostname or "").lower()
    if parsed.scheme.lower() != "wss":
        errors.append("market_ws_wss_required")
    if host not in OFFICIAL_MARKET_WS_HOSTS:
        errors.append(f"market_ws_host_not_official:{host or 'missing'}")
    if parsed.port not in {None, 443, 9443}:
        errors.append(f"market_ws_port_not_allowed:{parsed.port}")
    if parsed.path.rstrip("/") not in {"", "/ws", "/stream"}:
        errors.append("market_ws_base_path_not_allowed")
    if parsed.query:
        errors.append("market_ws_query_forbidden")
    return host


def _validate_user_data_ws(value: str, errors: List[str]) -> str:
    parsed = _parse_url("user_data_ws", value, errors)
    if parsed is None:
        return ""
    host = str(parsed.hostname or "").lower()
    if parsed.scheme.lower() != "wss":
        errors.append("user_data_ws_wss_required")
    if host not in OFFICIAL_USER_DATA_WS_HOSTS:
        errors.append(f"user_data_ws_host_not_official:{host or 'missing'}")
    if parsed.port not in {None, 443, 9443}:
        errors.append(f"user_data_ws_port_not_allowed:{parsed.port}")
    if parsed.path.rstrip("/") != "/ws-api/v3":
        errors.append("user_data_ws_path_not_allowed")
    if parsed.query:
        errors.append("user_data_ws_query_forbidden")
    return host


def validate_live_endpoint_security(
    *,
    rest_base_url: str,
    market_ws_base_url: str,
    user_data_ws_url: str,
    websocket_ssl_verify: bool,
) -> EndpointSecurityResult:
    """Validate the exact live destinations without performing network I/O."""
    errors: List[str] = []
    if not bool(websocket_ssl_verify):
        errors.append("websocket_tls_verification_required")
    rest_host = _validate_rest(rest_base_url, errors)
    market_ws_host = _validate_market_ws(market_ws_base_url, errors)
    user_data_ws_host = _validate_user_data_ws(user_data_ws_url, errors)
    return {
        "ok": not errors,
        "errors": errors,
        "rest_host": rest_host,
        "market_ws_host": market_ws_host,
        "user_data_ws_host": user_data_ws_host,
        "websocket_ssl_verify": bool(websocket_ssl_verify),
    }
