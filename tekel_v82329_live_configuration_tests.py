#!/usr/bin/env python3
"""End-to-end contracts for the credential-free, live-ready V8.23.29 release."""
from __future__ import annotations

import ast
import json
import os
import re
import stat
import subprocess
import sys
from pathlib import Path
from typing import Dict, List, Tuple


ROOT = Path(__file__).resolve().parent
SNAPSHOT_NAME = "tekel_release_live_env.snapshot"
LIVE_CONFIRMATION = "I_UNDERSTAND_REAL_BINANCE_ORDERS"
SECRET_NAMES = {
    "API_KEY", "API_SECRET", "SECRET_KEY", "BINANCE_KEY", "BINANCE_SECRET",
    "BINANCE_API_KEY", "BINANCE_API_SECRET", "BINANCE_API_SECRET_KEY",
    "BINANCE_SECRET_KEY",
}
LIVE_VALUES = {
    "BINANCE_TRADING_ENABLED": "1",
    "BOTAFIN_LIVE_CONFIRMATION": LIVE_CONFIRMATION,
    "BOTAFIN_PAPER_TRADING_ENABLED": "0",
    "BOTAFIN_BINANCE_ACCOUNT_LOCK_ID": "main_spot_account",
    "BOTAFIN_LIVE_CANARY_MAX_CLOSED_TRADES": "0",
    "BOTAFIN_DYNAMIC_POSITION_SIZING_ENABLED": "0",
    "BOTAFIN_LIVE_CANARY_MAX_NOTIONAL_USDC": "0",
}


def parse_env(path: Path) -> Tuple[Dict[str, str], Dict[str, List[int]]]:
    values: Dict[str, str] = {}
    locations: Dict[str, List[int]] = {}
    for line_number, raw_line in enumerate(path.read_text(encoding="utf-8-sig").splitlines(), 1):
        match = re.match(r"^([A-Za-z_][A-Za-z0-9_]*)=(.*)$", raw_line.strip())
        if not match:
            continue
        key = match.group(1)
        values[key] = match.group(2).strip().strip('"').strip("'")
        locations.setdefault(key, []).append(line_number)
    duplicates = {key: lines for key, lines in locations.items() if len(lines) > 1}
    return values, duplicates


def release_env_path() -> Path:
    snapshot = ROOT / SNAPSHOT_NAME
    path = snapshot if snapshot.exists() else ROOT / ".env"
    assert path.exists(), "release-ul live-ready trebuie sa contina .env"
    return path


def clean_process_env(*, credentials: bool) -> Dict[str, str]:
    env = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith(("BOTAFIN_", "BINANCE_")) and key not in SECRET_NAMES | {"TEKEL_VALIDATION_IN_SANDBOX"}
    }
    env.update({
        "BOTAFIN_ENV_FILE": str(release_env_path()),
        "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHONPATH": str(ROOT),
    })
    if credentials:
        # Deliberately synthetic values. No network function is called by these tests.
        env["BINANCE_API_KEY"] = "k" * 64
        env["BINANCE_API_SECRET"] = "s" * 64
    return env


def run_command(command: List[str], env: Dict[str, str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        command,
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )


def test_release_env_matches_the_safe_template_except_explicit_live_activation() -> None:
    live, live_duplicates = parse_env(release_env_path())
    safe, safe_duplicates = parse_env(ROOT / ".env.example")
    assert not live_duplicates, live_duplicates
    assert not safe_duplicates, safe_duplicates
    assert set(live) == set(safe), (sorted(set(live) - set(safe)), sorted(set(safe) - set(live)))
    actual_differences = {key for key in live if live[key] != safe[key]}
    expected_differences = {
        "BINANCE_TRADING_ENABLED", "BOTAFIN_LIVE_CONFIRMATION", "BOTAFIN_BINANCE_ACCOUNT_LOCK_ID"
    }
    assert actual_differences == expected_differences, actual_differences
    for key, expected in LIVE_VALUES.items():
        assert live.get(key) == expected, (key, live.get(key), expected)


def test_release_env_is_secret_free_and_owner_only() -> None:
    values, _ = parse_env(release_env_path())
    leaked = {key: value for key, value in values.items() if key in SECRET_NAMES and value}
    assert leaked == {}, sorted(leaked)
    if os.name != "nt":
        permissions = stat.S_IMODE(release_env_path().stat().st_mode)
        assert permissions & 0o077 == 0, oct(permissions)


def test_all_runtime_environment_names_are_documented_without_active_duplicates() -> None:
    _, active_duplicates = parse_env(ROOT / ".env.example")
    assert not active_duplicates, active_duplicates
    documented = set()
    assignment_pattern = re.compile(r"^\s*#?\s*((?:BOTAFIN|BINANCE)_[A-Z0-9_]+|API_KEY|API_SECRET|SECRET_KEY)=")
    for raw_line in (ROOT / ".env.example").read_text(encoding="utf-8-sig").splitlines():
        match = assignment_pattern.match(raw_line)
        if match:
            documented.add(match.group(1))

    excluded = {
        "botafin_env_check.py", "tekel_compile_check.py", "tekel_dependency_check.py",
        "tekel_static_audit.py", "tekel_test_support.py", "tekel_validation_sandbox.py",
        Path(__file__).name,
    }
    runtime_names = set()
    for path in ROOT.glob("*.py"):
        if path.name in excluded or "_tests" in path.name:
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Constant)
                and isinstance(node.value, str)
                and re.fullmatch(r"(?:BOTAFIN|BINANCE)_[A-Z0-9_]+", node.value)
            ):
                runtime_names.add(node.value)
    for path in ROOT.glob("*.sh"):
        runtime_names.update(re.findall(r"(?<![A-Z0-9_])(?:BOTAFIN|BINANCE)_[A-Z0-9_]+", path.read_text(encoding="utf-8")))
    missing = sorted(runtime_names - documented)
    assert len(runtime_names) >= 700, len(runtime_names)
    assert missing == [], missing


def test_live_configuration_fails_closed_without_credentials() -> None:
    result = run_command([sys.executable, "botafin_env_check.py"], clean_process_env(credentials=False))
    output = result.stdout + result.stderr
    assert result.returncode != 0, output
    assert "cheia sau secretul nu exista" in output, output


def test_live_configuration_passes_complete_offline_preflight_with_synthetic_credentials() -> None:
    result = run_command([sys.executable, "botafin_env_check.py"], clean_process_env(credentials=True))
    output = result.stdout + result.stderr
    assert result.returncode == 0, output
    assert "OK: configuratia efectiva" in output, output
    assert "critical_guardrails_missing: []" in output, output
    assert "critical_guardrails_template_mismatch: {}" in output, output


def test_effective_process_override_cannot_enable_legacy_oco() -> None:
    env = clean_process_env(credentials=True)
    env["BOTAFIN_STAGED_OCO_RUNNER_ENABLED"] = "1"
    result = run_command([sys.executable, "botafin_env_check.py"], env)
    output = result.stdout + result.stderr
    assert result.returncode != 0, output
    assert "critical strategy/execution guardrails" in output, output
    assert "BOTAFIN_STAGED_OCO_RUNNER_ENABLED" in output, output


def test_normal_live_launcher_check_only_uses_the_complete_guardrail_gate() -> None:
    env = clean_process_env(credentials=True)
    env.update(LIVE_VALUES)
    result = run_command(["bash", "start_live_mac.sh", "--check-only"], env)
    output = result.stdout + result.stderr
    assert result.returncode == 0, output
    assert "LIVE PREFLIGHT: CONFIG OK" in output, output
    assert "LIVE CHECK-ONLY: PASS" in output, output
    assert "OK: configuratia efectiva" in output, output


def test_one_trade_canary_launcher_remains_a_separate_validated_mode() -> None:
    env = clean_process_env(credentials=True)
    env.update(LIVE_VALUES)
    env["BOTAFIN_LIVE_CANARY_MAX_CLOSED_TRADES"] = "1"
    result = run_command(["bash", "start_live_canary_mac.sh", "--check-only"], env)
    output = result.stdout + result.stderr
    assert result.returncode == 0, output
    assert "LIVE CANARY PREFLIGHT: CONFIG OK" in output, output
    assert "LIVE CANARY CHECK-ONLY: PASS" in output, output
    assert "critical_guardrails_template_mismatch: {}" in output, output


def test_runtime_import_resolves_the_live_env_to_the_expected_execution_contract() -> None:
    code = r'''
import json
import app
app.assert_live_credentials_ready()
payload = {
    "version": app.APP_VERSION,
    "auto": app.AUTO_TRADING_ENABLED,
    "confirmed": app.LIVE_TRADING_CONFIRMED,
    "paper": app.PAPER_TRADING_ENABLED,
    "allocation": str(app.TRADE_BALANCE_PCT),
    "scan_quote": app.SCAN_QUOTE_ASSET,
    "trade_quote": app.TRADE_QUOTE_ASSET,
    "take_profit": str(app.TAKE_PROFIT_PCT),
    "oco": app.STAGED_OCO_RUNNER_ENABLED,
    "fixed_limit_policy": app.FIXED_LIMIT_EXIT_POLICY,
    "emergency_stop_threshold": str(app.EMERGENCY_POSITION_STOP_PCT),
    "pre_eval": str(app.STAGED_OCO_PREEVALUATION_TRIGGER_PCT),
    "confirmations": app.STAGED_OCO_CONFIRMATION_CYCLES,
    "medium_runner": str(app.STAGED_OCO_MEDIUM_RUNNER_FRACTION),
    "fee_buffer": str(app.STAGED_OCO_THIRD_ASSET_FEE_BUFFER_MULTIPLIER),
    "market_regime_guard": app.MARKET_REGIME_ENTRY_GUARD_ENABLED,
    "user_stream_enabled": app.USER_DATA_STREAM_ENABLED,
    "user_stream_required": app.USER_DATA_STREAM_REQUIRE,
    "persistence_fail_closed": app.PERSISTENCE_FAIL_CLOSED_ENABLED,
    "equity_guard": app.EQUITY_DRAWDOWN_GUARD_ENABLED,
    "emergency_stop": app.EMERGENCY_POSITION_STOP_ENABLED,
    "hold_strategic_min": app.ADAPTIVE_HOLD_STRATEGIC_MIN_SEC,
    "hold_base": app.ADAPTIVE_HOLD_BASE_SEC,
    "hold_normal": app.ADAPTIVE_HOLD_NORMAL_HORIZON_SEC,
    "hold_recovery_exit_min": app.ADAPTIVE_HOLD_RECOVERY_EXIT_MIN_AGE_SEC,
    "moderate_risk_edge_premium": str(app.MARKET_REGIME_MODERATE_RISK_EDGE_PREMIUM_PCT),
    "high_risk_edge_premium": str(app.MARKET_REGIME_HIGH_RISK_EDGE_PREMIUM_PCT),
    "severe_risk_edge_premium": str(app.MARKET_REGIME_SEVERE_RISK_EDGE_PREMIUM_PCT),
    "direct_durable_trades_30s": app.DIRECT_DURABILITY_MIN_TAPE_TRADES_30S,
    "log_queue_max": app.LOG_QUEUE_MAX_RECORDS,
    "log_shed_ratio": app.LOG_QUEUE_SHED_THRESHOLD_RATIO,
    "log_buy_block_ratio": app.LOG_QUEUE_BUY_BLOCK_THRESHOLD_RATIO,
    "log_max_lag": app.LOG_QUEUE_MAX_LAG_SEC,
    "console_log_level": app.CONSOLE_LOG_LEVEL,
    "dynamic_sizing": app.DYNAMIC_POSITION_SIZING_ENABLED,
    "canary_trades": app.LIVE_CANARY_MAX_CLOSED_TRADES,
}
print("LIVE_RUNTIME_CONTRACT=" + json.dumps(payload, sort_keys=True))
'''
    result = run_command([sys.executable, "-c", code], clean_process_env(credentials=True))
    output = result.stdout + result.stderr
    assert result.returncode == 0, output
    marker = next((line for line in result.stdout.splitlines() if line.startswith("LIVE_RUNTIME_CONTRACT=")), "")
    assert marker, output
    payload = json.loads(marker.split("=", 1)[1])
    expected = {
        "version": "TEKEL_V8_23_43_8_STREAM_TIME_ADMISSION_CONTRACTS",
        "auto": True,
        "confirmed": True,
        "paper": False,
        "allocation": "0.98",
        "scan_quote": "USDT",
        "trade_quote": "USDC",
        "take_profit": "0.015",
        "oco": False,
        "fixed_limit_policy": True,
        "emergency_stop_threshold": "-0.0200",
        "pre_eval": "0.0100",
        "confirmations": 2,
        "medium_runner": "0.30",
        "fee_buffer": "1.25",
        "market_regime_guard": True,
        "user_stream_enabled": True,
        "user_stream_required": True,
        "persistence_fail_closed": True,
        "equity_guard": True,
        "emergency_stop": True,
        "hold_strategic_min": 14400,
        "hold_base": 14400,
        "hold_normal": 36000,
        "hold_recovery_exit_min": 36000,
        "moderate_risk_edge_premium": "0.0004",
        "high_risk_edge_premium": "0.0008",
        "severe_risk_edge_premium": "0.0012",
        "direct_durable_trades_30s": 12,
        "log_queue_max": 5000,
        "log_shed_ratio": 0.6,
        "log_buy_block_ratio": 0.8,
        "log_max_lag": 30.0,
        "console_log_level": "WARNING",
        "dynamic_sizing": False,
        "canary_trades": 0,
    }
    assert payload == expected, payload


def main() -> None:
    tests = [(name, value) for name, value in sorted(globals().items()) if name.startswith("test_") and callable(value)]
    for name, test in tests:
        try:
            test()
        except Exception as exc:
            raise AssertionError(f"{name} failed: {exc}") from exc
    print({"tekel_v82329_live_configuration_tests": "ok", "tests": len(tests)})


if __name__ == "__main__":
    main()
