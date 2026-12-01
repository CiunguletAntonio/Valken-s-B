#!/usr/bin/env python3
"""V8.23.20 regressions for live endpoint, TLS and preflight parity."""
from __future__ import annotations

from contextlib import contextmanager
import os
from pathlib import Path
import subprocess
from typing import Any, Iterator

import app
from market_stream import MarketStreamCache
from tekel_endpoint_security import validate_live_endpoint_security
from user_data_stream import UserDataStreamManager


OFFICIAL = {
    "rest_base_url": "https://api.binance.com",
    "market_ws_base_url": "wss://stream.binance.com:9443",
    "user_data_ws_url": "wss://ws-api.binance.com/ws-api/v3",
    "websocket_ssl_verify": True,
}


@contextmanager
def patched_app(**values: Any) -> Iterator[None]:
    previous = {name: getattr(app, name) for name in values}
    try:
        for name, value in values.items():
            setattr(app, name, value)
        yield
    finally:
        for name, value in previous.items():
            setattr(app, name, value)


def test_official_live_endpoints_are_accepted() -> None:
    result = validate_live_endpoint_security(**OFFICIAL)
    assert result["ok"] is True, result
    assert result["rest_host"] == "api.binance.com"
    assert result["market_ws_host"] == "stream.binance.com"
    assert result["user_data_ws_host"] == "ws-api.binance.com"


def test_all_documented_live_rest_hosts_and_ws_api_port_are_accepted() -> None:
    for host in (
        "api.binance.com",
        "api-gcp.binance.com",
        "api1.binance.com",
        "api2.binance.com",
        "api3.binance.com",
        "api4.binance.com",
    ):
        result = validate_live_endpoint_security(
            **{
                **OFFICIAL,
                "rest_base_url": f"https://{host}",
                "user_data_ws_url": "wss://ws-api.binance.com:9443/ws-api/v3",
            }
        )
        assert result["ok"] is True, result


def test_tls_disable_and_non_tls_schemes_are_rejected() -> None:
    result = validate_live_endpoint_security(
        **{
            **OFFICIAL,
            "rest_base_url": "http://api.binance.com",
            "market_ws_base_url": "ws://stream.binance.com:9443",
            "websocket_ssl_verify": False,
        }
    )
    errors = set(result["errors"])
    assert result["ok"] is False
    assert "websocket_tls_verification_required" in errors
    assert "rest_https_required" in errors
    assert "market_ws_wss_required" in errors


def test_hostile_or_lookalike_hosts_are_rejected() -> None:
    result = validate_live_endpoint_security(
        **{
            **OFFICIAL,
            "rest_base_url": "https://api.binance.com.attacker.invalid",
            "user_data_ws_url": "wss://ws-api.binance.com.attacker.invalid/ws-api/v3",
        }
    )
    errors = set(result["errors"])
    assert result["ok"] is False
    assert any(item.startswith("rest_host_not_official:") for item in errors)
    assert any(item.startswith("user_data_ws_host_not_official:") for item in errors)


def test_credential_destination_paths_and_userinfo_are_rejected() -> None:
    result = validate_live_endpoint_security(
        **{
            **OFFICIAL,
            "rest_base_url": "https://user:pass@api.binance.com/proxy?x=1",
            "user_data_ws_url": "wss://ws-api.binance.com/not-the-api?redirect=1",
        }
    )
    errors = set(result["errors"])
    assert "rest_userinfo_forbidden" in errors
    assert "rest_base_path_not_allowed" in errors
    assert "rest_query_forbidden" in errors
    assert "user_data_ws_path_not_allowed" in errors
    assert "user_data_ws_query_forbidden" in errors


def test_endpoint_control_characters_are_rejected_before_url_normalization() -> None:
    result = validate_live_endpoint_security(
        **{
            **OFFICIAL,
            "rest_base_url": "https://api.binance.com\n",
            "market_ws_base_url": "wss://stream.binance.com:9443\t",
        }
    )
    errors = set(result["errors"])
    assert result["ok"] is False
    assert "rest_control_character_forbidden" in errors
    assert "market_ws_control_character_forbidden" in errors


def test_accepted_websocket_base_paths_are_canonicalized_once() -> None:
    expected_market = "wss://stream.binance.com:9443/stream"
    for base_url in (
        "wss://stream.binance.com:9443",
        "wss://stream.binance.com:9443/ws",
        "wss://stream.binance.com:9443/stream/",
    ):
        stream = MarketStreamCache(
            enabled=False,
            base_url=base_url,
            stale_sec=5,
            reconnect_sec=1,
        )
        assert stream._dynamic_stream_url() == expected_market
        assert stream._stream_url() == f"{expected_market}?streams=!miniTicker@arr"

    user_stream = UserDataStreamManager(
        enabled=False,
        ws_api_url="wss://ws-api.binance.com/ws-api/v3/",
        api_key="",
        api_secret="",
    )
    assert user_stream.ws_api_url == "wss://ws-api.binance.com/ws-api/v3"


def test_app_live_guard_rejects_insecure_destination_before_runtime() -> None:
    secure_globals = {
        "AUTO_TRADING_ENABLED": True,
        "LIVE_TRADING_REQUESTED": True,
        "LIVE_TRADING_CONFIRMED": True,
        "CREDENTIALS_READY": True,
        "BINANCE": "https://api.binance.com",
        "WEBSOCKET_BASE_URL": "wss://stream.binance.com:9443",
        "USER_DATA_STREAM_WS_API_URL": "wss://ws-api.binance.com/ws-api/v3",
        "WEBSOCKET_SSL_VERIFY": False,
        "PERSISTENCE_FAIL_CLOSED_ENABLED": True,
        "EQUITY_DRAWDOWN_GUARD_ENABLED": True,
        "EQUITY_FAIL_ON_UNRESOLVED_ASSETS": True,
        "USER_DATA_STREAM_ENABLED": True,
        "USER_DATA_STREAM_REQUIRE": True,
        "EMERGENCY_POSITION_STOP_ENABLED": True,
        "BINANCE_ACCOUNT_LOCK_ID": "test-account",
        # This test validates endpoint-policy logic, not pytest runtime isolation.
        "TEST_RUNTIME": False,
        "VALIDATION_SANDBOX": False,
    }
    with patched_app(**secure_globals):
        try:
            app.assert_live_credentials_ready()
        except RuntimeError as exc:
            assert "endpoint/TLS security" in str(exc)
            assert "websocket_tls_verification_required" in str(exc)
        else:
            raise AssertionError("live guard accepted disabled TLS verification")


def test_app_live_guard_accepts_official_secure_destinations() -> None:
    secure_globals = {
        "AUTO_TRADING_ENABLED": True,
        "LIVE_TRADING_REQUESTED": True,
        "LIVE_TRADING_CONFIRMED": True,
        "CREDENTIALS_READY": True,
        "BINANCE": "https://api.binance.com",
        "WEBSOCKET_BASE_URL": "wss://stream.binance.com:9443",
        "USER_DATA_STREAM_WS_API_URL": "wss://ws-api.binance.com/ws-api/v3",
        "WEBSOCKET_SSL_VERIFY": True,
        "PERSISTENCE_FAIL_CLOSED_ENABLED": True,
        "EQUITY_DRAWDOWN_GUARD_ENABLED": True,
        "EQUITY_FAIL_ON_UNRESOLVED_ASSETS": True,
        "USER_DATA_STREAM_ENABLED": True,
        "USER_DATA_STREAM_REQUIRE": True,
        "EMERGENCY_POSITION_STOP_ENABLED": True,
        "BINANCE_ACCOUNT_LOCK_ID": "test-account",
        # This test validates endpoint-policy logic, not pytest runtime isolation.
        "TEST_RUNTIME": False,
        "VALIDATION_SANDBOX": False,
    }
    with patched_app(**secure_globals):
        app.assert_live_credentials_ready()


def test_check_only_preflight_covers_runtime_hard_invariants() -> None:
    source = Path("start_live_mac.sh").read_text(encoding="utf-8")
    for contract in (
        "BOTAFIN_WS_SSL_VERIFY",
        "BOTAFIN_PERSISTENCE_FAIL_CLOSED_ENABLED",
        "BOTAFIN_EQUITY_DRAWDOWN_GUARD_ENABLED",
        "BOTAFIN_EQUITY_FAIL_ON_UNRESOLVED_ASSETS",
        "BOTAFIN_EMERGENCY_POSITION_STOP_ENABLED",
        "validate_live_endpoint_security",
    ):
        assert contract in source


def test_check_only_honors_unsafe_process_override() -> None:
    # Release archives intentionally do not ship a real .env.  Make this test
    # self-contained instead of depending on a developer/runtime secret file.
    env_path = Path(".env")
    previous = env_path.read_bytes() if env_path.exists() else None
    env_path.write_text(
        "\n".join([
            "BINANCE_TRADING_ENABLED=1",
            "BOTAFIN_LIVE_CONFIRMATION=I_UNDERSTAND_REAL_BINANCE_ORDERS",
            "BOTAFIN_PAPER_TRADING_ENABLED=0",
            "BOTAFIN_USER_DATA_STREAM_ENABLED=1",
            "BOTAFIN_USER_DATA_STREAM_REQUIRE=1",
            "BOTAFIN_WS_SSL_VERIFY=1",
            "BOTAFIN_PERSISTENCE_FAIL_CLOSED_ENABLED=1",
            "BOTAFIN_EQUITY_DRAWDOWN_GUARD_ENABLED=1",
            "BOTAFIN_EQUITY_FAIL_ON_UNRESOLVED_ASSETS=1",
            "BOTAFIN_EMERGENCY_POSITION_STOP_ENABLED=1",
            "BOTAFIN_LIVE_CANARY_MAX_CLOSED_TRADES=0",
            "BOTAFIN_DYNAMIC_POSITION_SIZING_ENABLED=0",
            "BOTAFIN_LIVE_CANARY_MAX_NOTIONAL_USDC=0",
            "BOTAFIN_BINANCE_ACCOUNT_LOCK_ID=test-account",
            "BINANCE_API_KEY=test-key",
            "BINANCE_API_SECRET=test-secret",
        ]) + "\n",
        encoding="utf-8",
    )
    try:
        env = {k: v for k, v in os.environ.items() if not (k.startswith("BOTAFIN_") or k.startswith("BINANCE_"))}
        env["BOTAFIN_WS_SSL_VERIFY"] = "0"
        env["BOTAFIN_BINANCE_BASE_URL"] = "https://attacker.invalid"
        result = subprocess.run(
            ["bash", "start_live_mac.sh", "--check-only"],
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        output = result.stdout + result.stderr
        assert result.returncode != 0
        assert "BOTAFIN_WS_SSL_VERIFY" in output
        assert "rest_host_not_official:attacker.invalid" in output
    finally:
        if previous is None:
            env_path.unlink(missing_ok=True)
        else:
            env_path.write_bytes(previous)


def test_dependency_recovery_instructions_use_exact_lock() -> None:
    message = app._dependency_install_message("requests", "requests")
    assert "requirements.lock" in message
    assert "pip install -r requirements.txt" not in message


def main() -> None:
    tests = [(name, value) for name, value in sorted(globals().items()) if name.startswith("test_") and callable(value)]
    for _name, test in tests:
        test()
    print({"tekel_v82320_live_endpoint_preflight_tests": "ok", "tests": len(tests)})


if __name__ == "__main__":
    main()
