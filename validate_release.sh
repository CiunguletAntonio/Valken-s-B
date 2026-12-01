#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"

PYTHON_BIN="${PYTHON_BIN:-python}"

# Never execute tests against the distributable source/state tree. The outer
# invocation creates a disposable copy with credentials removed and then reruns
# this script with TEKEL_VALIDATION_IN_SANDBOX=1.
if [[ "${TEKEL_VALIDATION_IN_SANDBOX:-0}" != "1" ]]; then
  exec env PYTHONDONTWRITEBYTECODE=1 "$PYTHON_BIN" tekel_validation_sandbox.py
fi

for script in *.sh; do
  bash -n "$script"
done

# A release PASS is meaningful only in the same dependency mode used by the
# application. Missing Flask/requests/websocket-client is a hard validation
# failure; tests must not silently fall back to dependency stubs.
"$PYTHON_BIN" tekel_dependency_check.py --quiet
echo "TEKEL runtime dependencies: PASS"

"$PYTHON_BIN" tekel_compile_check.py
"$PYTHON_BIN" tekel_test_runner.py
if command -v node >/dev/null 2>&1; then
  "$PYTHON_BIN" tekel_ui_fixture.py
  node tekel_v82324_ui_runtime_check.js audit/ui_runtime_fixture.json
else
  echo "TEKEL UI runtime DOM harness: SKIP (Node.js optional; Python/static contracts remain mandatory)"
fi
PYTHON_BIN="$PYTHON_BIN" bash validate_types.sh
"$PYTHON_BIN" tekel_static_audit.py . --json-out audit/TEKEL_V8_23_43_8_STATIC_AUDIT.json
RELEASE_CHECK_DIR="$(mktemp -d -t tekel_v82343_8_release_check)"
RELEASE_CHECK_ZIP="$RELEASE_CHECK_DIR/release.zip"
trap 'rm -f "$RELEASE_CHECK_ZIP"; rmdir "$RELEASE_CHECK_DIR"' EXIT
"$PYTHON_BIN" tekel_release_packager.py "$RELEASE_CHECK_ZIP" >/dev/null
echo "TEKEL clean release packaging: PASS"
"$PYTHON_BIN" botafin_env_check.py

echo "TEKEL V8.23.43.8 validation: PASS (all discovered tests + rendered UI/API harness when Node available + original release gates)"
