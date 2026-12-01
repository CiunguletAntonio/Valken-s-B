#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
TS="$(date +%Y%m%d_%H%M%S)"
OUT="botafin_audit_${TS}.zip"
mkdir -p logs
zip -r "$OUT" logs >/dev/null
printf 'Audit archive created: %s/%s\n' "$(pwd)" "$OUT"
