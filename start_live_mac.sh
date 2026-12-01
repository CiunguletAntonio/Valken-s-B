#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"

if [ -f ".tekel_update_pending.json" ]; then
  echo "ERROR: actualizare TEKEL întreruptă; folosește rollback-ul instalatorului înainte de pornire." >&2
  exit 2
fi

if [ ! -f ".env" ]; then
  echo "ERROR: .env lipsește." >&2
  exit 1
fi

python3 - <<'PY'
import os
from pathlib import Path

from tekel_endpoint_security import validate_live_endpoint_security

def clean(v: str) -> str:
    return v.strip().strip('"').strip("'")

env={}
for raw in Path('.env').read_text(encoding='utf-8-sig').splitlines():
    line=raw.strip()
    if not line or line.startswith('#') or '=' not in line:
        continue
    k,v=line.split('=',1); env[k.strip()]=clean(v)
# Match app.py/load_dotenv(override=False): an existing process/supervisor
# variable is authoritative, including an explicitly empty value.
env.update({str(k): clean(v) for k,v in os.environ.items()})
required={
    'BINANCE_TRADING_ENABLED':'1',
    'BOTAFIN_LIVE_CONFIRMATION':'I_UNDERSTAND_REAL_BINANCE_ORDERS',
    'BOTAFIN_PAPER_TRADING_ENABLED':'0',
    'BOTAFIN_USER_DATA_STREAM_ENABLED':'1',
    'BOTAFIN_USER_DATA_STREAM_REQUIRE':'1',
    'BOTAFIN_WS_SSL_VERIFY':'1',
    'BOTAFIN_PERSISTENCE_FAIL_CLOSED_ENABLED':'1',
    'BOTAFIN_EQUITY_DRAWDOWN_GUARD_ENABLED':'1',
    'BOTAFIN_EQUITY_FAIL_ON_UNRESOLVED_ASSETS':'1',
    'BOTAFIN_EMERGENCY_POSITION_STOP_ENABLED':'1',
    'BOTAFIN_LIVE_CANARY_MAX_CLOSED_TRADES':'0',
    'BOTAFIN_DYNAMIC_POSITION_SIZING_ENABLED':'0',
    'BOTAFIN_LIVE_CANARY_MAX_NOTIONAL_USDC':'0',
}
errors=[]
for key, expected in required.items():
    if env.get(key) != expected:
        errors.append(f'{key} trebuie să fie {expected!r}, este {env.get(key)!r}')
if not env.get('BOTAFIN_BINANCE_ACCOUNT_LOCK_ID'):
    errors.append('BOTAFIN_BINANCE_ACCOUNT_LOCK_ID lipsește')
for key in ('BINANCE_API_KEY','BINANCE_API_SECRET'):
    value=env.get(key,'')
    if not value:
        errors.append(f'{key} lipsește; completează-l local, nu în chat')
    if any(token in value.upper() for token in ('YOUR_', 'CHANGE_ME', 'PLACEHOLDER', 'CHEIA_TA', 'SECRETUL_TAU')):
        errors.append(f'{key} pare placeholder')
endpoint_security=validate_live_endpoint_security(
    rest_base_url=env.get('BOTAFIN_BINANCE_BASE_URL','https://api.binance.com'),
    market_ws_base_url=env.get('BOTAFIN_WS_BASE_URL','wss://stream.binance.com:9443'),
    user_data_ws_url=env.get('BOTAFIN_USER_DATA_WS_API_URL','wss://ws-api.binance.com/ws-api/v3'),
    websocket_ssl_verify=env.get('BOTAFIN_WS_SSL_VERIFY','1').lower() in {'1','true','yes','y','on'},
)
if not endpoint_security['ok']:
    errors.extend(f"endpoint/TLS: {item}" for item in endpoint_security['errors'])
if errors:
    print('LIVE PREFLIGHT: BLOCKED')
    for item in errors:
        print(' -', item)
    raise SystemExit(2)
print('LIVE PREFLIGHT: CONFIG OK')
print(' - live enabled')
print(' - paper disabled')
print(' - User Data Stream required')
print(' - allocation: risk-capped, maximum 98% of real free USDC')
print(' - completed-trade canary cap disabled; daily/global risk guards remain active')
PY

chmod 600 .env
# Reuse the complete audited guardrail check before --check-only can succeed.
BOTAFIN_ENV_FILE="$PWD/.env" python3 botafin_env_check.py
if [ "${1:-}" = "--check-only" ]; then
  echo "LIVE CHECK-ONLY: PASS"
  exit 0
fi
exec bash run_mac.sh
