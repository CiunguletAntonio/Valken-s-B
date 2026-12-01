#!/usr/bin/env python3
"""Deterministic UI/backend integration regressions for TEKEL V8.23.24."""
from __future__ import annotations

import importlib
import re
from html.parser import HTMLParser
from pathlib import Path
from typing import Callable


ROOT = Path(__file__).resolve().parent
APP_SOURCE = (ROOT / "app.py").read_text(encoding="utf-8")
HTML = (ROOT / "templates" / "index.html").read_text(encoding="utf-8")
EXPECTED_VERSION = "TEKEL_V8_23_43_8_STREAM_TIME_ADMISSION_CONTRACTS"


class IdParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.ids: list[str] = []
        self.forms = 0
        self.external_assets: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        values = {key: value or "" for key, value in attrs}
        if values.get("id"):
            self.ids.append(values["id"])
        if tag == "form":
            self.forms += 1
        if tag in {"script", "link", "img"}:
            source = values.get("src") or values.get("href") or ""
            if source.startswith(("http://", "https://", "//")):
                self.external_assets.append(source)


PARSER = IdParser()
PARSER.feed(HTML)


def test_current_release_identity_is_consistent() -> None:
    assert f'APP_VERSION = "{EXPECTED_VERSION}"' in APP_SOURCE
    assert f'const EXPECTED_APP_VERSION = "{EXPECTED_VERSION}"' in HTML


def test_current_strategy_contract_constants() -> None:
    for source_line in (
        'TRADE_BALANCE_PCT = Decimal("0.98")',
        'TAKE_PROFIT_PCT = Decimal("0.015")',
        'SCAN_QUOTE_ASSET = "USDT"',
        'TRADE_QUOTE_ASSET = "USDC"',
    ):
        assert source_line in APP_SOURCE


def test_overview_contract_is_runtime_backed() -> None:
    module = importlib.import_module("app")
    payload = module.app.test_client().get("/api/ui/overview").get_json()
    assert payload["dashboard_payload_version"] == 2
    contract = payload["ui_contract"]
    assert contract == {
        "contract_version": 2,
        "app_version": EXPECTED_VERSION,
        "read_only": True,
        "analysis_quote": "USDT",
        "execution_quote": "USDC",
        "allocation_pct": 0.98,
        "allocation_mode": "LIVE_CASH_RISK_CAPPED",
        "per_trade_risk_budget_pct": 0.0125,
        "daily_loss_budget_pct": 0.025,
        "equity_drawdown_limit_pct": -0.08,
        "single_active_trade": True,
        "initial_take_profit_pct": 0.015,
        "new_oco_orders_enabled": False,
        "software_stop_pct": -0.02,
        "initial_take_profit_basis": "gross_price_return",
        "decision_trigger_pct": 0.012,
        "oco_target_min_pct": 0.020,
        "oco_target_max_pct": 0.025,
        "oco_stop_trigger_pct": 0.010,
        "oco_stop_order_type": "STOP_LOSS",
        "fallback_target_min_pct": 0.012,
        "fallback_target_max_pct": 0.015,
        "position_fraction": 1.0,
        "legacy_core_runner_split_enabled": False,
        "active_trade_stale_after_sec": contract["active_trade_stale_after_sec"],
        "scan_stale_after_sec": contract["scan_stale_after_sec"],
    }
    assert contract["active_trade_stale_after_sec"] >= 20
    assert contract["scan_stale_after_sec"] >= 60


def test_overview_active_projection_covers_live_dependencies() -> None:
    module = importlib.import_module("app")
    active = module.app.test_client().get("/api/ui/overview").get_json()["active_trade"]
    required = {
        "buy_order_id", "buy_client_order_id", "buy_order_status",
        "buy_price", "buy_qty", "buy_quote_qty", "net_buy_qty",
        "available_base_qty", "protected_qty", "residual_base_qty",
        "sell_order_id", "sell_client_order_id", "sell_order_status",
        "oco_order_list_id", "oco_target_order_id", "oco_floor_order_id",
        "oco_target_client_order_id", "oco_floor_client_order_id",
        "runner_protection_mode", "staged_runner_state", "staged_runner_stage",
        "staged_runner_score", "staged_runner_confirmation_count",
        "staged_runner_cost_basis_eligible", "staged_runner_cost_basis_reason",
        "staged_runner_cost_basis_last_ts", "staged_runner_cost_basis_profile_json",
        "staged_runner_trailing_delta_bips", "runner_core_order_id",
        "runner_core_qty", "runner_core_target_price", "runner_leg_qty",
        "adaptive_hold_action", "adaptive_hold_state", "adaptive_hold_reason",
        "adaptive_hold_target_probability", "adaptive_hold_recovery_probability",
        "protection_state", "protection_reason",
        "quantity_reconciliation_required", "last_heartbeat_ts", "last_reconcile_ts",
        "market_regime_admission_profile_json",
    }
    assert required <= set(active)


def test_every_overview_js_dependency_is_projected_by_backend() -> None:
    def tuple_fields(name: str) -> set[str]:
        match = re.search(rf"{name} = \((.*?)\n    \)", APP_SOURCE, re.DOTALL)
        assert match is not None, name
        return set(re.findall(r'"([A-Za-z0-9_]+)"', match.group(1)))

    active_references = set(re.findall(r"\bactive\.([A-Za-z_][A-Za-z0-9_]*)", HTML))
    meta_references = set(re.findall(r"\bmeta\.([A-Za-z_][A-Za-z0-9_]*)", HTML))
    context_references = set(re.findall(r"\bcontext\.([A-Za-z_][A-Za-z0-9_]*)", HTML))
    assert active_references <= tuple_fields("active_fields")
    assert meta_references <= tuple_fields("meta_fields")
    assert context_references <= tuple_fields("market_context_fields")


def test_effective_buy_timestamp_is_projected() -> None:
    module = importlib.import_module("app")
    fields = ("buy_ts", "buy_transact_time", "buy_submitted_ts")
    before = {name: getattr(module.ACTIVE_TRADE, name) for name in fields}
    try:
        module.ACTIVE_TRADE.buy_ts = 0.0
        module.ACTIVE_TRADE.buy_transact_time = 1_700_000_123.0
        module.ACTIVE_TRADE.buy_submitted_ts = 1_700_000_100.0
        payload = module.app.test_client().get("/api/ui/overview").get_json()
        assert payload["active_trade"]["buy_ts"] == 1_700_000_123.0
    finally:
        for name, value in before.items():
            setattr(module.ACTIVE_TRADE, name, value)


def test_health_operational_fails_closed_for_reconciliation_and_uncertainty() -> None:
    module = importlib.import_module("app")
    global_before = (module.STATE_RECOVERY_REQUIRED, module.STATE_PERSISTENCE_HEALTHY)
    active_before = {
        "status": module.ACTIVE_TRADE.status,
        "protection_state": module.ACTIVE_TRADE.protection_state,
        "quantity_reconciliation_required": module.ACTIVE_TRADE.quantity_reconciliation_required,
    }
    client = module.app.test_client()
    try:
        setattr(module, "STATE_RECOVERY_REQUIRED", False)
        setattr(module, "STATE_PERSISTENCE_HEALTHY", True)
        module.ACTIVE_TRADE.status = "IDLE"
        module.ACTIVE_TRADE.protection_state = "NOT_REQUIRED"
        module.ACTIVE_TRADE.quantity_reconciliation_required = False
        assert client.get("/api/health").get_json()["operational"] is True
        module.ACTIVE_TRADE.quantity_reconciliation_required = True
        assert client.get("/api/health").get_json()["operational"] is False
        module.ACTIVE_TRADE.quantity_reconciliation_required = False
        module.ACTIVE_TRADE.protection_state = "PROTECTION_SUBMIT_UNCERTAIN"
        assert client.get("/api/health").get_json()["operational"] is False
    finally:
        setattr(module, "STATE_RECOVERY_REQUIRED", global_before[0])
        setattr(module, "STATE_PERSISTENCE_HEALTHY", global_before[1])
        for name, value in active_before.items():
            setattr(module.ACTIVE_TRADE, name, value)


def test_contract_mismatch_is_escalated_in_ui() -> None:
    assert "function validateContracts()" in HTML
    for marker in (
        "Payload UI incompatibil", "Backend/UI au versiuni diferite",
        "Alocarea ", "Pipeline-ul USDT → USDC",
        "LIMIT-ul inițial ", "Contractul read-only",
    ):
        assert marker in HTML
    assert "UI.contractIssues = validateContracts();" in HTML


def test_critical_protection_and_reconciliation_are_escalated() -> None:
    assert "active.quantity_reconciliation_required || health.active_trade_reconciliation_required" in HTML
    assert "FAILED|UNCERTAIN|RECONCILIATION_REQUIRED|RECONCILE_REQUIRED|UNPROTECTED" in HTML
    assert "Protecția poziției este în starea" in HTML
    assert "Cantitatea poziției active necesită reconciliere" in HTML
    assert "Backend-ul raportează stare operațională nesigură" in HTML
    assert "BUY_PARTIAL_UNCERTAIN" in HTML and "BUY_SUBMIT_UNCERTAIN" in HTML
    assert "identitatea listei OCO lipsește" in HTML
    assert "identitatea ordinului SELL lipsește" in HTML


def test_active_heartbeat_and_payload_freshness_are_monitored() -> None:
    assert "active_trade_stale_after_sec" in APP_SOURCE
    assert "Heartbeat-ul poziției active lipsește" in HTML
    assert "Heartbeat-ul poziției este vechi" in HTML
    assert "Payload-ul operațional este blocat" in HTML
    assert "scan_stale_after_sec" in HTML


def test_nested_market_streams_affect_operational_tone() -> None:
    assert "function marketStreamsHealthy(websocket)" in HTML
    assert "streamHealthy(tape, false)" in HTML
    assert "streamHealthy(depth, false)" in HTML
    assert "marketStreamsHealthy(health.websocket)" in HTML


def test_scan_and_risk_failures_are_visible() -> None:
    for field in (
        "worker_failed_count", "trade_start_block_reason", "errors",
        "daily_risk_stop_reason", "global_risk_stop_reason", "consecutive_losses",
    ):
        assert field in APP_SOURCE
        assert field in HTML
    assert "globalRiskActive" in HTML and "dailyRiskActive" in HTML


def test_active_trade_has_a_full_audit_drawer() -> None:
    assert 'id="activeDetailsButton"' in HTML
    assert "function openActiveTradeDrawer()" in HTML
    for label in (
        "Execuție BUY", "Protecție curentă", "OCO și ordine",
        "Staged OCO / runner", "Split core / runner", "Adaptive Hold",
        "Freshness & recovery", "Proiecția live completă",
    ):
        assert label in HTML


def test_transitional_trade_does_not_fake_zero_pnl_or_target() -> None:
    assert 'validPricing ? fmtPct(currentPct, 2, false) : "ÎN AȘTEPTARE"' in HTML
    assert 'targetPct !== null ?' in HTML
    assert '"neconfirmat"' in HTML
    assert 'buyTs > 0 ? fmtDuration' in HTML


def test_only_api_tracked_exit_quantity_is_rendered_in_overview() -> None:
    assert "fmtQty(coverage.trackedQty)" in HTML
    assert "trackedQty: coverage.tracked_sell_qty" in HTML
    assert "Cantitate în ieșirea urmărită" in HTML
    assert "Cantitate reziduală" in HTML


def test_renderer_guards_malformed_arrays_and_objects() -> None:
    assert "function arrayValue(value)" in HTML
    assert "function objectValue(value)" in HTML
    assert "arrayValue(row.hit_thresholds).join" in HTML
    assert "arrayValue(data.scan_rows).map" in HTML
    assert "arrayValue(objectValue(UI.snapshot).trade_history)" in HTML


def test_polling_cannot_stop_after_fetch_or_render_exception() -> None:
    refresh = re.search(r"async function refreshData\(\) \{(.*?)\n    \}\n\n    function scheduleRefresh", HTML, re.DOTALL)
    assert refresh is not None
    body = refresh.group(1)
    assert "try {" in body and "finally {" in body
    finally_body = body.split("finally {", 1)[1]
    assert "UI.refreshInFlight = false" in finally_body
    assert "safelyRenderActiveView();" in finally_body
    assert "scheduleRefresh();" in finally_body


def test_render_exceptions_become_visible_alerts() -> None:
    assert "function safelyRenderActiveView()" in HTML
    assert 'UI.renderError = error && error.message' in HTML
    assert "Interfața nu poate reda toate datele" in HTML


def test_clickable_rows_are_keyboard_accessible() -> None:
    assert 'tabindex="0" aria-label="Deschide auditul' in HTML
    assert 'event.key === "Enter" || event.key === " "' in HTML
    assert "openDetailRow(detailRow);" in HTML
    assert "tbody tr.clickable:focus-visible" in HTML


def test_drawer_focus_is_trapped_and_restored() -> None:
    for marker in (
        'appShell.setAttribute("inert", "")',
        'appShell.removeAttribute("inert")',
        "UI.drawerReturnFocus = document.activeElement",
        "returnFocus.focus()",
        'event.key === "Tab"',
        "button:not([disabled]), summary",
        'aria-modal="true"',
    ):
        assert marker in HTML


def test_compact_desktop_keeps_confirmation_and_reconciliation_visible() -> None:
    compact = re.search(r"@media \(max-width: 1180px\) \{(.*?)\n    \}", HTML, re.DOTALL)
    assert compact is not None
    assert ".metric:nth-child(-n+2) { display: none; }" in compact.group(1)
    assert ".metric:nth-child(n+7)" not in compact.group(1)


def test_mobile_restores_every_metric() -> None:
    responsive = re.search(r"@media \(max-width: 930px\), \(max-height: 750px\) \{(.*?)\n    \}", HTML, re.DOTALL)
    assert responsive is not None
    assert ".metric { display: block !important; }" in responsive.group(1)


def test_overview_remains_no_scroll_at_recommended_desktop() -> None:
    assert ".overview.active" in HTML
    assert "grid-template-rows: 68px minmax(272px, 1.25fr) minmax(205px, .9fr)" in HTML
    overview = re.search(r"\.overview \{(.*?)\}", HTML, re.DOTALL)
    assert overview is not None and "overflow: hidden" in overview.group(1)
    assert "@media (max-width: 930px), (max-height: 750px)" in HTML


def test_primary_operational_text_is_readable() -> None:
    table_rules = re.search(r"th, td \{(.*?)\n    \}", HTML, re.DOTALL)
    assert table_rules is not None and "font-size: 11px" in table_rules.group(1)
    assert ".status-name" in HTML and "font-size: 11px" in HTML
    assert ".drawer-field strong" in HTML and "font-size: 11px" in HTML
    assert "color: var(--muted);" in table_rules.group(0) or "color: var(--text-soft);" in table_rules.group(0)


def test_ui_remains_read_only_and_self_contained() -> None:
    assert PARSER.forms == 0
    assert PARSER.external_assets == []
    assert not re.search(r"fetch\([^)]*,\s*\{[^}]*method\s*:\s*[\"'](?:POST|PUT|PATCH|DELETE)", HTML, re.DOTALL | re.IGNORECASE)
    assert "Interfață read-only" in HTML


def test_dom_ids_are_unique_and_all_byid_references_exist() -> None:
    assert len(PARSER.ids) == len(set(PARSER.ids))
    references = set(re.findall(r'byId\("([A-Za-z0-9_-]+)"\)', HTML))
    assert references <= set(PARSER.ids), sorted(references - set(PARSER.ids))


def test_system_raw_diagnostics_include_active_trade_and_contract() -> None:
    assert "ui_contract: objectValue(UI.overview).ui_contract" in HTML
    assert "contract_issues: arrayValue(UI.contractIssues)" in HTML
    assert "active_trade: active" in HTML


def test_health_and_overview_have_no_store_security_headers() -> None:
    module = importlib.import_module("app")
    client = module.app.test_client()
    for path in ("/", "/api/ui/overview", "/api/health", "/api/state"):
        response = client.get(path)
        assert response.status_code == 200
        assert response.headers["Cache-Control"].startswith("no-store")
        assert response.headers["X-Frame-Options"] == "DENY"


def test_overview_payload_remains_bounded() -> None:
    module = importlib.import_module("app")
    payload = module.app.test_client().get("/api/ui/overview").get_json()
    assert len(payload["rows"]) <= 3
    assert len(payload["trade_history"]) <= 5
    assert "audit_payload" not in payload["active_trade"]


TESTS: list[Callable[[], None]] = [
    test_current_release_identity_is_consistent,
    test_current_strategy_contract_constants,
    test_overview_contract_is_runtime_backed,
    test_overview_active_projection_covers_live_dependencies,
    test_every_overview_js_dependency_is_projected_by_backend,
    test_effective_buy_timestamp_is_projected,
    test_health_operational_fails_closed_for_reconciliation_and_uncertainty,
    test_contract_mismatch_is_escalated_in_ui,
    test_critical_protection_and_reconciliation_are_escalated,
    test_active_heartbeat_and_payload_freshness_are_monitored,
    test_nested_market_streams_affect_operational_tone,
    test_scan_and_risk_failures_are_visible,
    test_active_trade_has_a_full_audit_drawer,
    test_transitional_trade_does_not_fake_zero_pnl_or_target,
        test_only_api_tracked_exit_quantity_is_rendered_in_overview,
    test_renderer_guards_malformed_arrays_and_objects,
    test_polling_cannot_stop_after_fetch_or_render_exception,
    test_render_exceptions_become_visible_alerts,
    test_clickable_rows_are_keyboard_accessible,
    test_drawer_focus_is_trapped_and_restored,
    test_compact_desktop_keeps_confirmation_and_reconciliation_visible,
    test_mobile_restores_every_metric,
    test_overview_remains_no_scroll_at_recommended_desktop,
    test_primary_operational_text_is_readable,
    test_ui_remains_read_only_and_self_contained,
    test_dom_ids_are_unique_and_all_byid_references_exist,
    test_system_raw_diagnostics_include_active_trade_and_contract,
    test_health_and_overview_have_no_store_security_headers,
    test_overview_payload_remains_bounded,
]


def main() -> int:
    for test in TESTS:
        test()
        print(f"PASS {test.__name__}")
    print({"tekel_v82324_ui_integration_tests": "ok", "tests": len(TESTS)})
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
