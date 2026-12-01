from pathlib import Path
import json
import os
import sys

from tekel_endpoint_security import validate_live_endpoint_security
from tekel_runtime_config import LIVE_CONFIRMATION_TOKEN, live_trading_decision

APP_VERSION = "TEKEL_V8_23_43_8_STREAM_TIME_ADMISSION_CONTRACTS"
BASE_DIR = Path(__file__).resolve().parent
ENV_FILE = Path(os.getenv("BOTAFIN_ENV_FILE", str(BASE_DIR / ".env"))).expanduser()
if not ENV_FILE.is_absolute():
    ENV_FILE = (BASE_DIR / ENV_FILE).resolve()


def clean(value):
    """Normalizează valoarea text citită din .env."""
    if value is None:
        return ""
    return str(value).replace("\ufeff", "").replace("\u200b", "").strip().strip('"').strip("'").strip()


def looks_like_placeholder(value: str) -> bool:
    """Detectează valorile demonstrative care nu sunt credentiale reale."""
    upper = clean(value).upper()
    return (
        not upper
        or upper in {"PASTE_API_KEY_HERE", "PASTE_API_SECRET_HERE", "YOUR_API_KEY", "YOUR_API_SECRET"}
        or upper.startswith("PASTE_")
        or upper.endswith("_HERE")
    )


def parse_dotenv(path: Path):
    """Parsează strict .env și păstrează liniile cheilor duplicate."""
    values = {}
    locations = {}
    if not path.exists():
        return values, {}
    for line_number, raw_line in enumerate(
        path.read_text(encoding="utf-8-sig", errors="replace").splitlines(), 1
    ):
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        if not key or key.startswith("#"):
            continue
        locations.setdefault(key, []).append(line_number)
        values[key] = clean(value)
    duplicates = {key: lines for key, lines in locations.items() if len(lines) > 1}
    return values, duplicates


parsed, duplicate_assignments = parse_dotenv(ENV_FILE)
for key, value in parsed.items():
    # Supervisor/process values are authoritative; .env only fills missing keys.
    os.environ.setdefault(key, value)

aliases_key = ["BINANCE_API_KEY", "API_KEY"]
aliases_secret = [
    "BINANCE_API_SECRET",
    "BINANCE_SECRET_KEY",
    "BINANCE_API_SECRET_KEY",
    "BINANCE_SECRET",
    "SECRET_KEY",
    "API_SECRET",
]



def critical_config_audit(values):
    """Returnează o verificare statică a cheilor live-safe critice din .env.

    Nu importă app.py ca să evite dependențele runtime; citește direct .env și
    semnalează dacă arhiva locală nu expune guardrail-urile importante.
    """
    critical_defaults = {
        "BOTAFIN_LIVE_CANARY_MAX_CLOSED_TRADES": "0",
        "BOTAFIN_WS_SSL_VERIFY": "1",
        "BOTAFIN_WS_ENABLED": "1",
        "BOTAFIN_WS_REQUIRE": "1",
        "BOTAFIN_INSTANT_ENGINE_ENABLED": "1",
        "BOTAFIN_INSTANT_ENGINE_REQUIRE_WS": "1",
        "BOTAFIN_INSTANT_BLOCK_ON_INSUFFICIENT_DATA": "1",
        "BOTAFIN_INSTANT_REQUIRE_FOR_BUY": "1",
        "BOTAFIN_LIVE_TAPE_ENABLED": "1",
        "BOTAFIN_LIVE_TAPE_REQUIRE_FOR_BUY": "1",
        "BOTAFIN_LIVE_DEPTH_ENABLED": "1",
        "BOTAFIN_LIVE_DEPTH_REQUIRE_FOR_BUY": "1",
        "BOTAFIN_USER_DATA_STREAM_ENABLED": "1",
        "BOTAFIN_USER_DATA_STREAM_REQUIRE": "1",
        "BOTAFIN_LIVE_POSITION_RECOVERY_ENABLED": "1",
        "BOTAFIN_TARGET_REPLACE_USE_CANCEL_REPLACE": "1",
        "BOTAFIN_LIVE_TAPE_TAKER_BUY_RATIO_STRONG": "0.62",
        "BOTAFIN_LIVE_TAPE_TAKER_BUY_RATIO_BLOCK": "0.42",
        "BOTAFIN_LIVE_TAPE_QUOTE_ACCELERATION_MIN": "1.20",
        "BOTAFIN_LIVE_DEPTH_MIN_BID_NOTIONAL": "60",
        "BOTAFIN_LIVE_DEPTH_MIN_ASK_NOTIONAL": "40",
        "BOTAFIN_INSTITUTIONAL_ENTRY_VERDICT_ENABLED": "1",
        "BOTAFIN_INSTITUTIONAL_STRONG_LIVE_CANNOT_REPLACE_BOOK": "1",
        "BOTAFIN_INSTITUTIONAL_QUIET_REQUIRE_BOOK_CONFIRMATION": "1",
        "BOTAFIN_INSTITUTIONAL_SINGLE_CANDIDATE_EDGE_GUARD": "1",
        "BOTAFIN_INSTITUTIONAL_RECLAIM_MAX_SIGNAL_AGE_SEC": "1500",
        "BOTAFIN_INSTITUTIONAL_RECLAIM_MAX_BUY_READY_AGE_SEC": "900",
        "BOTAFIN_INSTITUTIONAL_RECLAIM_MIN_TAPE_QUOTE_10S_FOR_QUIET": "300",
        "BOTAFIN_INSTITUTIONAL_RECLAIM_MIN_TAPE_QUOTE_10S_FOR_MIXED": "500",
        "BOTAFIN_INSTITUTIONAL_RECLAIM_REQUIRE_MICRO_RETEST_WHEN_AGED": "1",
        "BOTAFIN_PROFIT_RUNNER_REQUIRE_PROTECTION_BEFORE_EXTENSION": "1",
        "BOTAFIN_PROFIT_RUNNER_PREARM_ALLOW_UNPROTECTED_INITIAL_TARGET": "0",
        "BOTAFIN_PROFIT_RUNNER_ENABLED": "0",
        "BOTAFIN_PROFIT_EXTENSION_ENABLED": "0",
        "BOTAFIN_PROFIT_RUNNER_OCO_ENABLED": "0",
        "BOTAFIN_STAGED_OCO_RUNNER_ENABLED": "0",
        "BOTAFIN_STAGED_OCO_PREEVALUATION_TRIGGER_PCT": "0.0100",
        "BOTAFIN_STAGED_OCO_MIN_INCREMENTAL_EDGE_PCT": "0.00020",
        "BOTAFIN_STAGED_OCO_TRANSITION_COST_PCT": "0.00025",
        "BOTAFIN_STAGED_OCO_MEDIUM_SPLIT_ENABLED": "0",
        "BOTAFIN_STAGED_OCO_MEDIUM_RUNNER_FRACTION": "0.30",
        "BOTAFIN_STAGED_OCO_TRAILING_DELTA_ENABLED": "0",
        "BOTAFIN_STAGED_OCO_TRAILING_LIMIT_MARGIN_BIPS": "8",
        "BOTAFIN_STAGED_OCO_EVAL_INTERVAL_SEC": "1.0",
        "BOTAFIN_STAGED_OCO_TRANSITION_COOLDOWN_SEC": "20",
        "BOTAFIN_STAGED_OCO_CONFIRMATION_CYCLES": "2",
        "BOTAFIN_STAGED_OCO_DECISION_MAX_AGE_SEC": "4",
        "BOTAFIN_STAGED_OCO_MAX_PULLBACK_PCT": "0.0035",
        "BOTAFIN_STAGED_OCO_FALLBACK_MARKET_MIN_PCT": "0.012",
        "BOTAFIN_STAGED_OCO_THIRD_ASSET_FEE_BUFFER_MULTIPLIER": "1.25",
        "BOTAFIN_STAGED_OCO_MAX_TRUSTED_BUY_FEE_PCT": "0.0050",
        "BOTAFIN_POST_SELL_REENTRY_WATCH_ENABLED": "1",
        "BOTAFIN_POST_SELL_REENTRY_REQUIRE_BUY_READY": "1",
        "BOTAFIN_POST_SELL_REENTRY_MIN_PULLBACK_FROM_MAX_PCT": "0.0020",
        "BOTAFIN_POST_SELL_REENTRY_MAX_PULLBACK_FROM_MAX_PCT": "0.0180",
        "BOTAFIN_POST_LOSS_RECOVERY_TRACKER_ENABLED": "1",
        "BOTAFIN_POST_LOSS_RECOVERY_KEEP_SEC": "259200",
        "BOTAFIN_POST_LOSS_RECOVERY_REBOUND_PCT": "0.0040",
        "BOTAFIN_POST_LOSS_RECOVERY_MEANINGFUL_RUN_PCT": "0.0120",
        "BOTAFIN_POST_LOSS_RECOVERY_IMMEDIATE_REBOUND_SEC": "900",
        "BOTAFIN_POST_LOSS_REENTRY_WATCH_ENABLED": "1",
        "BOTAFIN_POST_LOSS_REENTRY_MIN_AGE_SEC": "180",
        "BOTAFIN_POST_LOSS_REENTRY_MAX_AGE_SEC": "259200",
        "BOTAFIN_POST_LOSS_REENTRY_MIN_MAX_AFTER_SELL_PCT": "0.0060",
        "BOTAFIN_POST_LOSS_REENTRY_MIN_LAST_AFTER_SELL_PCT": "0.0025",
        "BOTAFIN_POST_LOSS_REENTRY_MIN_ENTRY_RECOVERY_PCT": "-0.0010",
        "BOTAFIN_POST_LOSS_REENTRY_MAX_CHASE_AFTER_SELL_PCT": "0.0450",
        "BOTAFIN_POST_LOSS_REENTRY_MIN_PULLBACK_FROM_MAX_PCT": "0.0010",
        "BOTAFIN_POST_LOSS_REENTRY_MAX_PULLBACK_FROM_MAX_PCT": "0.0260",
        "BOTAFIN_POST_LOSS_REENTRY_REQUIRE_BUY_READY": "1",
        "BOTAFIN_POST_LOSS_REENTRY_ALLOW_IMMEDIATE_FLUSH_RECOVERY": "1",
        "BOTAFIN_LIFECYCLE_GATE_ENABLED": "1",
        "BOTAFIN_LIFECYCLE_REQUIRE_DURABILITY_FOR_BUY": "1",
        "BOTAFIN_TRADE_PATH_ENGINE_ENABLED": "1",
        "BOTAFIN_TRADE_PATH_REQUIRE_LIVE_EVIDENCE": "1",
        "BOTAFIN_NET_EXPECTANCY_ENABLED": "1",
        "BOTAFIN_DATA_QUALITY_GUARD_ENABLED": "1",
        "BOTAFIN_DATA_QUALITY_REQUIRE_MARKET": "1",
        "BOTAFIN_DATA_QUALITY_REQUIRE_TAPE": "1",
        "BOTAFIN_DATA_QUALITY_REQUIRE_DEPTH": "1",
        "BOTAFIN_DATA_QUALITY_REQUIRE_USER_DATA": "0",
        "BOTAFIN_DATA_QUALITY_ALLOW_DEGRADED": "1",
        "BOTAFIN_LIFECYCLE_MIN_EXPECTED_MFE_PCT": "0.0040",
        "BOTAFIN_LIFECYCLE_MAX_SIGNAL_AGE_SEC": "1500",
        "BOTAFIN_LIFECYCLE_MAX_BUY_READY_AGE_SEC": "900",
        "BOTAFIN_LIFECYCLE_AGED_BUY_READY_SEC": "600",
        "BOTAFIN_LIFECYCLE_DURABILITY_MIN_TAPE_QUOTE_30S": "250",
        "BOTAFIN_LIFECYCLE_DURABILITY_MIN_TAPE_QUOTE_60S": "450",
        "BOTAFIN_LIFECYCLE_DURABILITY_MIN_BUY_RATIO_30S": "0.56",
        "BOTAFIN_LIFECYCLE_DURABILITY_MIN_BUY_RATIO_60S": "0.52",
        "BOTAFIN_LIFECYCLE_DURABILITY_MIN_QUOTE_ACCEL": "0.90",
        "BOTAFIN_LIFECYCLE_DURABILITY_MIN_DEPTH_IMBALANCE": "0.03",
        "BOTAFIN_LIFECYCLE_DURABILITY_STRONG_DEPTH_IMBALANCE": "0.20",
        "BOTAFIN_LIFECYCLE_DURABILITY_MAX_ASK_BUILD_OVER_BID": "0.05",
        "BOTAFIN_LIFECYCLE_DURABILITY_MAX_TOP_ASK_RATIO": "0.62",
        "BOTAFIN_LIFECYCLE_DURABILITY_MAX_NEGATIVE_TAPE_RET_30S": "0.0003",
        "BOTAFIN_LIFECYCLE_DURABILITY_MAX_NEGATIVE_TAPE_RET_60S": "0.0005",
        "BOTAFIN_LIFECYCLE_DURABILITY_MIN_RET_30S": "0.0000",
        "BOTAFIN_LIFECYCLE_LATE_RECLAIM_MIN_MAX_DRIFT_PCT": "0.0075",
        "BOTAFIN_LIFECYCLE_OLD_RECLAIM_EXTENDED_MIN_MAX_DRIFT_PCT": "0.0120",
        "BOTAFIN_LIFECYCLE_PEAK_CHASE_MIN_MAX_DRIFT_PCT": "0.0180",
        "BOTAFIN_LIFECYCLE_CONTROLLED_RETEST_MIN_PULLBACK_PCT": "0.0020",
        "BOTAFIN_LIFECYCLE_PEAK_PRICE_POSITION_MIN": "0.88",
        "BOTAFIN_LIFECYCLE_PEAK_PULLBACK_ABS_MAX_PCT": "0.0018",
        "BOTAFIN_LIFECYCLE_EXHAUSTION_UPPER_WICK_PCT": "0.0120",
        "BOTAFIN_POST_BUY_FAST_NO_FOLLOWTHROUGH_EXIT_ENABLED": "1",
        "BOTAFIN_POST_BUY_MFE_GIVEBACK_EXIT_ENABLED": "1",
        "BOTAFIN_POST_BUY_MFE_GIVEBACK_MIN_AGE_SEC": "900",
        "BOTAFIN_POST_BUY_MFE_GIVEBACK_MIN_MFE_PCT": "0.0040",
        "BOTAFIN_POST_BUY_MFE_GIVEBACK_MAX_MFE_PCT": "0.0118",
        "BOTAFIN_POST_BUY_MFE_GIVEBACK_MIN_GIVEBACK_PCT": "0.0060",
        "BOTAFIN_POST_BUY_MFE_GIVEBACK_MIN_CURRENT_LOSS_PCT": "-0.0040",
        "BOTAFIN_POST_BUY_MFE_GIVEBACK_MIN_DRAWDOWN_PCT": "-0.0080",
        "BOTAFIN_DAILY_RISK_GUARD_ENABLED": "1",
        "BOTAFIN_DAILY_RISK_MAX_REALIZED_LOSS_PCT": "-0.0250",
        "BOTAFIN_DAILY_RISK_MAX_CLOSED_TRADES": "5",
        "BOTAFIN_DAILY_RISK_MAX_LOSING_TRADES": "3",
        "BOTAFIN_DAILY_RISK_STOP_AFTER_CONSECUTIVE_LOSSES": "3",
        "BOTAFIN_GLOBAL_RISK_GUARD_ENABLED": "1",
        "BOTAFIN_ADAPTIVE_RISK_RECOVERY_ENABLED": "1",
        "BOTAFIN_GLOBAL_RISK_STOP_AFTER_CONSECUTIVE_LOSSES": "3",
        "BOTAFIN_GLOBAL_RISK_MAX_ROLLING_NET_PCT": "-0.0300",
        "BOTAFIN_GLOBAL_RISK_ROLLING_WINDOW": "8",
        "BOTAFIN_GLOBAL_RISK_COOLDOWN_SEC": "7200",
        "BOTAFIN_FINAL_BUY_PRICE_DRIFT_GUARD_ENABLED": "1",
        "BOTAFIN_FINAL_BUY_MAX_SELECTION_DRIFT_PCT": "0.0045",
        "BOTAFIN_FINAL_BUY_MAX_SIGNAL_DRIFT_PCT": "0.0065",
        "BOTAFIN_FINAL_BUY_EXTRA_DRIFT_ALLOWANCE_PCT": "0.0020",
        "BOTAFIN_CAPITAL_SLOT_DOMINANCE_GATE_ENABLED": "1",
        "BOTAFIN_CAPITAL_SLOT_DOMINANCE_MIN_RADAR_SCORE": "130",
        "BOTAFIN_CAPITAL_SLOT_DOMINANCE_MIN_RADAR_DRIFT_PCT": "0.0085",
        "BOTAFIN_CAPITAL_SLOT_DOMINANCE_MIN_RADAR_VELOCITY_PCT_PER_MIN": "0.0040",
        "BOTAFIN_CAPITAL_SLOT_DOMINANCE_RADAR_MAX_AGE_SEC": "420",
        "BOTAFIN_CAPITAL_SLOT_DOMINANCE_MIN_ROUTER_SCORE_FOR_IMMUNITY": "145",
        "BOTAFIN_CAPITAL_SLOT_DOMINANCE_ALLOW_IF_LIFECYCLE_PREMIUM": "0",
        "BOTAFIN_CAPITAL_SLOT_DOMINANCE_BLOCK_MEDIOCRE_RECLAIM": "1",
        "BOTAFIN_PLAYBOOK_PERFORMANCE_GUARD_ENABLED": "1",
        "BOTAFIN_PLAYBOOK_PERFORMANCE_WINDOW": "8",
        "BOTAFIN_PLAYBOOK_PERFORMANCE_MIN_SAMPLES": "3",
        "BOTAFIN_PLAYBOOK_PERFORMANCE_MAX_RECENT_LOSSES": "2",
        "BOTAFIN_PLAYBOOK_PERFORMANCE_MAX_AVG_PNL_PCT": "-0.0025",
        "BOTAFIN_PLAYBOOK_PERFORMANCE_MAX_WIN_RATE": "0.34",
        "BOTAFIN_PLAYBOOK_PERFORMANCE_BLOCK_SEC": "21600",
        "BOTAFIN_PLAYBOOK_PERFORMANCE_ALLOW_PREMIUM_ESCAPE": "0",
        "BOTAFIN_PLAYBOOK_PERFORMANCE_PREMIUM_EXPECTED_MFE_MULT": "1.50",
        "BOTAFIN_EXPECTANCY_CALIBRATION_ENABLED": "1",
        "BOTAFIN_EXPECTANCY_CALIBRATION_FILE": "logs/tekel_expectancy_calibration.json",
        "BOTAFIN_EXPECTANCY_CALIBRATION_MIN_GROUP_SAMPLES": "20",
        "BOTAFIN_PAPER_STARTING_USDC": "1000",
        "BOTAFIN_PAPER_FEE_RATE": "0.001",
        "BOTAFIN_PAPER_SLIPPAGE_PCT": "0.0005",
        "BOTAFIN_PAPER_STOP_PCT": "-0.03",
        "BOTAFIN_DYNAMIC_POSITION_SIZING_ENABLED": "0",
        "BOTAFIN_LIVE_CANARY_MAX_NOTIONAL_USDC": "0",
        "BOTAFIN_EMERGENCY_POSITION_STOP_ENABLED": "1",
        "BOTAFIN_EMERGENCY_POSITION_STOP_PCT": "-0.0200",
        "BOTAFIN_EMERGENCY_POSITION_STOP_MIN_AGE_SEC": "30",
        "BOTAFIN_PERSISTENCE_FAIL_CLOSED_ENABLED": "1",
        "BOTAFIN_STATE_MIN_FREE_DISK_MB": "256",
        "BOTAFIN_BINANCE_RECV_WINDOW_MS": "5000",
        "BOTAFIN_USER_DATA_RECV_WINDOW_MS": "5000",
        "BOTAFIN_USER_DATA_CONNECT_TIMEOUT_SEC": "15",
        "BOTAFIN_USER_DATA_SUBSCRIPTION_ACK_TIMEOUT_SEC": "8",
        "BOTAFIN_USER_DATA_MAX_TRACKED_ORDERS": "2000",
        "BOTAFIN_USER_DATA_ORDER_RETENTION_SEC": "86400",
        "BOTAFIN_USER_DATA_MAX_TRACKED_LISTS": "500",
        "BOTAFIN_LOG_QUEUE_MAX_RECORDS": "5000",
        "BOTAFIN_LOG_QUEUE_SHED_THRESHOLD_RATIO": "0.60",
        "BOTAFIN_LOG_QUEUE_BUY_BLOCK_THRESHOLD_RATIO": "0.80",
        "BOTAFIN_LOG_QUEUE_MAX_LAG_SEC": "30",
        "BOTAFIN_CONSOLE_LOG_LEVEL": "WARNING",
        "BOTAFIN_LOG_MAX_BYTES": "52428800",
        "BOTAFIN_LOG_BACKUP_COUNT": "24",
        "BOTAFIN_LOG_COMPRESS_ROTATIONS": "1",
        "BOTAFIN_HTTP_CONNECT_TIMEOUT_SEC": "3",
        "BOTAFIN_HTTP_READ_TIMEOUT_SEC": "6",
        "BOTAFIN_SCAN_WORKER_DEADLINE_SEC": "12",
        "BOTAFIN_SCAN_WORKER_MAX_INFLIGHT": "48",
        "BOTAFIN_SCAN_NETWORK_CIRCUIT_ENABLED": "1",
        "BOTAFIN_SCAN_NETWORK_DEGRADED_CYCLES_TO_OPEN": "2",
        "BOTAFIN_SCAN_NETWORK_HEALTHY_CYCLES_TO_RESET": "2",
        "BOTAFIN_SCAN_NETWORK_MIN_FAILURES": "3",
        "BOTAFIN_SCAN_NETWORK_FAILURE_RATIO": "0.25",
        "BOTAFIN_SCAN_NETWORK_TIMEOUT_COUNT": "2",
        "BOTAFIN_SCAN_NETWORK_BASE_COOLDOWN_SEC": "30",
        "BOTAFIN_SCAN_NETWORK_MAX_COOLDOWN_SEC": "300",
        "BOTAFIN_EQUITY_DRAWDOWN_GUARD_ENABLED": "1",
        "BOTAFIN_EQUITY_MAX_DRAWDOWN_PCT": "-0.08",
        "BOTAFIN_EQUITY_DRAWDOWN_REFRESH_SEC": "60",
        "BOTAFIN_EQUITY_DRAWDOWN_COOLDOWN_SEC": "7200",
        "BOTAFIN_EQUITY_REQUIRE_FRESH_FOR_BUY": "1",
        "BOTAFIN_EQUITY_FAIL_ON_UNRESOLVED_ASSETS": "1",
        "BOTAFIN_RESEARCH_OUTCOME_TRACKING_ENABLED": "1",
        "BOTAFIN_RESEARCH_OUTCOME_MIN_DIAGNOSTIC_SAMPLES": "20",
        "BOTAFIN_RESEARCH_OUTCOME_MAX_HOLD_SEC": "90000",
        "BOTAFIN_RESEARCH_SINGLE_SLOT_ENABLED": "1",
        "BOTAFIN_NET_EXPECTANCY_HEURISTIC_PRIOR_PROBABILITY": "0.55",
        "BOTAFIN_NET_EXPECTANCY_HEURISTIC_PROBABILITY_WEIGHT": "0.50",
        "BOTAFIN_NET_EXPECTANCY_HEURISTIC_PROBABILITY_CAP": "0.68",
        "BOTAFIN_NET_EXPECTANCY_MIN_ADVERSE_TARGET_FRACTION": "0.75",
        "BOTAFIN_NET_EXPECTANCY_MIN_CALIBRATED_SAMPLES": "20",
        "BOTAFIN_LIVE_TAPE_SYMBOL_WARMUP_SEC": "8",
        "BOTAFIN_LIVE_DEPTH_SYMBOL_WARMUP_SEC": "2",
        "BOTAFIN_LIVE_DEPTH_PROCESSOR_IDLE_SEC": "0.02",
        "BOTAFIN_LIVE_DEPTH_PROCESSOR_LAG_WARN_SEC": "0.50",
        "BOTAFIN_LIVE_STREAM_CONTROL_MAX_PER_SEC": "3",
        "BOTAFIN_LIVE_STREAM_CONTROL_ACK_TIMEOUT_SEC": "10",
        "BOTAFIN_ALERT_BUY_READY_HYSTERESIS_ENABLED": "1",
        "BOTAFIN_ALERT_BUY_READY_SOFT_EXIT_CONFIRM_CYCLES": "2",
        "BOTAFIN_ADAPTIVE_HOLD_PARTIAL_MFE_FAILURE_EXIT_ENABLED": "1",
        "BOTAFIN_ADAPTIVE_HOLD_ENABLED": "1",
        "BOTAFIN_ADAPTIVE_HOLD_STRATEGIC_MIN_SEC": "14400",
        "BOTAFIN_ADAPTIVE_HOLD_BASE_SEC": "14400",
        "BOTAFIN_ADAPTIVE_HOLD_NORMAL_HORIZON_SEC": "36000",
        "BOTAFIN_ABSOLUTE_POSITION_HOLD_SEC": "43200",
        "BOTAFIN_ADAPTIVE_HOLD_RECOVERY_EXIT_MIN_AGE_SEC": "36000",
        "BOTAFIN_ADAPTIVE_HOLD_POST_BASE_FAILURE_LOSS_PCT": "-0.0250",
        "BOTAFIN_ADAPTIVE_HOLD_PARTIAL_MFE_FAILURE_MIN_AGE_SEC": "36000",
        "BOTAFIN_ADAPTIVE_HOLD_PARTIAL_MFE_FAILURE_MIN_MFE_PCT": "0.0045",
        "BOTAFIN_ADAPTIVE_HOLD_PARTIAL_MFE_FAILURE_MIN_GIVEBACK_PCT": "0.0100",
        "BOTAFIN_ADAPTIVE_HOLD_PARTIAL_MFE_FAILURE_MAX_CURRENT_PCT": "-0.0050",
        "BOTAFIN_ADAPTIVE_HOLD_NO_FOLLOWTHROUGH_EXIT_ENABLED": "1",
        "BOTAFIN_ADAPTIVE_HOLD_NO_FOLLOWTHROUGH_MIN_AGE_SEC": "14400",
        "BOTAFIN_ADAPTIVE_HOLD_NO_FOLLOWTHROUGH_MAX_MFE_PCT": "0.0025",
        "BOTAFIN_ADAPTIVE_HOLD_NO_FOLLOWTHROUGH_MAX_CURRENT_PCT": "-0.0150",
        "BOTAFIN_DIRECT_CONTINUATION_FRESHNESS_GUARD_ENABLED": "1",
        "BOTAFIN_DIRECT_CONTINUATION_PEAK_POSITION_MIN": "0.985",
        "BOTAFIN_DIRECT_CONTINUATION_MIN_TAPE_BUY_RATIO_3S": "0.58",
        "BOTAFIN_DIRECT_CONTINUATION_MIN_TAPE_BUY_RATIO_10S": "0.62",
        "BOTAFIN_DIRECT_CONTINUATION_MAX_BUY_RATIO_DECELERATION_3S_VS_10S": "0.10",
        "BOTAFIN_DIRECT_CONTINUATION_MAX_BID_DECAY_3S": "-0.30",
        "BOTAFIN_DIRECT_CONTINUATION_SEVERE_BID_DECAY_3S": "-0.50",
        "BOTAFIN_HEURISTIC_EXPECTANCY_LIVE_REVALIDATION_ENABLED": "1",
        "BOTAFIN_HEURISTIC_EXPECTANCY_REVALIDATION_MIN_EDGE_PCT": "0.0006",
        "BOTAFIN_HEURISTIC_EXPECTANCY_REVALIDATION_MIN_PROBABILITY": "0.54",
        "BOTAFIN_HEURISTIC_EXPECTANCY_REVALIDATION_MIN_TAPE_BUY_RATIO_10S": "0.62",
        "BOTAFIN_HEURISTIC_EXPECTANCY_REVALIDATION_MIN_TAPE_QUOTE_MULTIPLE_10S": "3.0",
        "BOTAFIN_MARKET_REGIME_ENTRY_GUARD_ENABLED": "1",
        "BOTAFIN_MARKET_REGIME_ENTRY_MAX_CONTEXT_AGE_SEC": "420",
        "BOTAFIN_MARKET_REGIME_COLD_DIRECT_MAX_SIGNAL_AGE_SEC": "600",
        "BOTAFIN_MARKET_REGIME_MODERATE_RISK_EDGE_PREMIUM_PCT": "0.0004",
        "BOTAFIN_MARKET_REGIME_HIGH_RISK_EDGE_PREMIUM_PCT": "0.0008",
        "BOTAFIN_MARKET_REGIME_SEVERE_RISK_EDGE_PREMIUM_PCT": "0.0012",
        "BOTAFIN_DIRECT_DURABILITY_MIN_TAPE_TRADES_30S": "12",
        "BOTAFIN_DIRECT_DURABILITY_MIN_TAPE_BUY_RATIO_30S": "0.60",
        "BOTAFIN_DIRECT_DURABILITY_MAX_QUOTE_CONCENTRATION_10S_30S": "0.85",
        "BOTAFIN_DIRECT_DURABILITY_MIN_BID_CHANGE_10S": "-0.08",
        "BOTAFIN_ENTRY_DRAWDOWN_LIVE_REVALIDATION_ENABLED": "1",
        "BOTAFIN_VOLUME_CONTEXTUAL_LIVE_CONFIRMATION_ENABLED": "1",
        "BOTAFIN_VOLUME_HARD_BLOCK_15M_TRADE_MULTIPLE": "3.0",
        "BOTAFIN_VOLUME_HARD_BLOCK_1H_TRADE_MULTIPLE": "10.0",
        "BOTAFIN_VOLUME_LIVE_CONFIRM_MIN_TAPE_MULTIPLE_10S": "3.0",
        "BOTAFIN_VOLUME_LIVE_CONFIRM_MIN_TAPE_MULTIPLE_30S": "6.0",
        "BOTAFIN_VOLUME_LIVE_CONFIRM_MIN_DEPTH_MULTIPLE": "4.0",
        "BOTAFIN_PENDING_PROTECTION_RETRY_SEC": "3",
        "BOTAFIN_LIVE_POSITION_RECOVERY_ALLOW_UNOWNED_BALANCE_ADOPTION": "0",
        "BOTAFIN_ADAPTIVE_HOLD_RECOVERY_CAPTURE_ENABLED": "1",
        "BOTAFIN_ADAPTIVE_HOLD_RECOVERY_CAPTURE_MIN_VELOCITY_3M_PCT": "0.0005",
        "BOTAFIN_ADAPTIVE_HOLD_RECOVERY_CAPTURE_MIN_VELOCITY_5M_PCT": "0.0008",
        "BOTAFIN_ADAPTIVE_HOLD_RECOVERY_CAPTURE_MAX_NEGATIVE_VELOCITY_1M_PCT": "-0.00035",
        "BOTAFIN_ADAPTIVE_HOLD_RECOVERY_CAPTURE_TRAILING_GAP_PCT": "0.0015",
        "BOTAFIN_ADAPTIVE_HOLD_RECOVERY_CAPTURE_MAX_SEC": "1800",
    }
    # Both audited launch modes are valid: normal live uses 0, while the
    # dedicated canary launcher requires exactly 1. Values above 1 remain
    # mismatches and are blocked.
    if values.get("BOTAFIN_LIVE_CANARY_MAX_CLOSED_TRADES") == "1":
        critical_defaults["BOTAFIN_LIVE_CANARY_MAX_CLOSED_TRADES"] = "1"
    present = {k: values.get(k, "") for k in critical_defaults if k in values}
    missing = [k for k in critical_defaults if k not in values]
    mismatched = {
        k: {"expected_template": expected, "actual": values.get(k, "")}
        for k, expected in critical_defaults.items()
        if k in values and values.get(k, "") != expected
    }
    return present, missing, mismatched

def first(names):
    """Returnează prima valoare negoală dintr-o listă de chei posibile."""
    for name in names:
        value = clean(os.getenv(name))
        if value:
            return name, value
    return "", ""


key_name, key_value = first(aliases_key)
sec_name, sec_value = first(aliases_secret)

print("BOTAFIN ENV CHECK")
print("app_version:", APP_VERSION)
print("python:", sys.executable)
print("cwd:", Path.cwd())
print("app_dir:", BASE_DIR)
print("env_file:", ENV_FILE)
print("env_exists:", ENV_FILE.exists())
print("env_size_bytes:", ENV_FILE.stat().st_size if ENV_FILE.exists() else 0)
if ENV_FILE.exists():
    env_mode = oct(ENV_FILE.stat().st_mode & 0o777)
    print("env_permissions:", env_mode)
    if os.name != "nt" and (ENV_FILE.stat().st_mode & 0o077):
        print("WARNING: .env should be chmod 600 before real credentials are added.")
print("keys_in_env_file:", list(parsed.keys()))
print("duplicate_assignments:", duplicate_assignments)
# app.py/load_dotenv(override=False) gives process/supervisor values priority.
# Audit the same effective configuration so an unsafe process override cannot
# pass merely because the text in .env is safe.
effective_values = dict(parsed)
for config_key, config_value in os.environ.items():
    if config_key.startswith(("BOTAFIN_", "BINANCE_")):
        effective_values[config_key] = clean(config_value)
present_guardrails, missing_guardrails, mismatched_guardrails = critical_config_audit(effective_values)
print("critical_guardrails_present:", present_guardrails)
print("critical_guardrails_missing:", missing_guardrails)
print("critical_guardrails_template_mismatch:", mismatched_guardrails)
decision = live_trading_decision(os.environ)
print("trading_requested:", decision["requested"])
print("live_confirmation_valid:", decision["confirmed"])
print("trading_enabled:", decision["enabled"])
print("paper_trading_enabled:", clean(os.getenv("BOTAFIN_PAPER_TRADING_ENABLED", "0")))
account_lock_id = clean(os.getenv("BOTAFIN_BINANCE_ACCOUNT_LOCK_ID", ""))
print("binance_account_lock_id_configured:", bool(account_lock_id))
if decision["enabled"] and not account_lock_id:
    raise SystemExit("ERROR: live mode requires BOTAFIN_BINANCE_ACCOUNT_LOCK_ID shared across all copies/keys for the same account.")
if duplicate_assignments:
    raise SystemExit(
        "ERROR: .env contine chei active duplicate; configuratia este ambigua: "
        + ", ".join(f"{key}@{lines}" for key, lines in sorted(duplicate_assignments.items()))
    )
if decision["enabled"] and (missing_guardrails or mismatched_guardrails):
    details = []
    if missing_guardrails:
        details.append("missing=" + ",".join(missing_guardrails))
    if mismatched_guardrails:
        details.append("mismatched=" + ",".join(sorted(mismatched_guardrails)))
    raise SystemExit(
        "ERROR: live blocked because the effective critical strategy/execution guardrails do not match the audited release: "
        + " | ".join(details)
    )
print("api_key_present:", bool(key_value), "name:", key_name, "length:", len(key_value))
print("api_secret_present:", bool(sec_value), "name:", sec_name, "length:", len(sec_value))
calibration_file_raw = clean(os.getenv("BOTAFIN_EXPECTANCY_CALIBRATION_FILE", "logs/tekel_expectancy_calibration.json"))
calibration_file = Path(calibration_file_raw).expanduser()
if not calibration_file.is_absolute():
    calibration_file = (BASE_DIR / calibration_file).resolve()
calibration_summary = {
    "path": str(calibration_file),
    "exists": calibration_file.exists(),
    "status": "MISSING",
    "sample_count": 0,
    "auto_live_mutation": False,
}
if calibration_file.exists():
    try:
        artifact = json.loads(calibration_file.read_text(encoding="utf-8"))
        calibration_summary.update({
            "status": clean(artifact.get("status", "UNKNOWN")) or "UNKNOWN",
            "sample_count": int(artifact.get("sample_count", 0) or 0),
            "auto_live_mutation": bool(artifact.get("auto_live_mutation", False)),
        })
    except Exception as exc:
        calibration_summary.update({"status": "INVALID", "error": f"{type(exc).__name__}: {exc}"})
print("expectancy_calibration:", calibration_summary)
if calibration_summary.get("auto_live_mutation"):
    raise SystemExit("ERROR: artefactul de calibrare nu poate activa mutatii automate ale parametrilor live.")

if not ENV_FILE.exists():
    raise SystemExit("ERROR: nu exista .env in folderul aplicatiei. Copiaza .env.example in .env si completeaza cheia.")

trading_requested = bool(decision["requested"])
trading_enabled = bool(decision["enabled"])
paper_enabled = clean(os.getenv("BOTAFIN_PAPER_TRADING_ENABLED", "0")).lower() in {"1", "true", "yes", "y", "on"}
if trading_requested and not bool(decision["confirmed"]):
    raise SystemExit(
        "ERROR: live trading a fost cerut, dar confirmarea separata lipseste/este invalida. "
        f"Seteaza local BOTAFIN_LIVE_CONFIRMATION={LIVE_CONFIRMATION_TOKEN} numai dupa verificarea riscului."
    )
if trading_enabled and paper_enabled:
    raise SystemExit("ERROR: live si paper nu pot fi active simultan.")
if not trading_enabled:
    mode = "paper" if paper_enabled else "safe/UI"
    print(f"OK: .env exista. Live trading este dezactivat; mod curent={mode}.")
    raise SystemExit(0)

if not key_value or not sec_value:
    raise SystemExit("ERROR: live este confirmat, dar cheia sau secretul nu exista in configuratia efectiva.")
if looks_like_placeholder(key_value) or looks_like_placeholder(sec_value):
    raise SystemExit(
        "ERROR: configuratia contine inca valori placeholder. "
        "Completeaza BINANCE_API_KEY si BINANCE_API_SECRET local. Nu trimite cheia in chat."
    )
endpoint_security = validate_live_endpoint_security(
    rest_base_url=clean(os.getenv("BOTAFIN_BINANCE_BASE_URL", "https://api.binance.com")),
    market_ws_base_url=clean(os.getenv("BOTAFIN_WS_BASE_URL", "wss://stream.binance.com:9443")),
    user_data_ws_url=clean(os.getenv("BOTAFIN_USER_DATA_WS_API_URL", "wss://ws-api.binance.com/ws-api/v3")),
    websocket_ssl_verify=clean(os.getenv("BOTAFIN_WS_SSL_VERIFY", "1")).lower() in {"1", "true", "yes", "y", "on"},
)
print("live_endpoint_security:", endpoint_security)
if not endpoint_security["ok"]:
    raise SystemExit("ERROR: live endpoint/TLS security failed: " + ", ".join(endpoint_security["errors"]))
print("OK: configuratia efectiva are credentialele si confirmarea necesare pentru live app.py.")
