#!/usr/bin/env python3
"""Base command-center regressions retained by V8.23.24."""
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


class DashboardParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.ids: set[str] = set()
        self.nav_views: list[str] = []
        self.view_panels: list[str] = []
        self.inline_event_attributes: list[str] = []
        self.external_sources: list[str] = []
        self.form_count = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attributes = {key: value or "" for key, value in attrs}
        element_id = attributes.get("id")
        if element_id:
            self.ids.add(element_id)
        if "data-view" in attributes:
            self.nav_views.append(attributes["data-view"])
        if "data-view-panel" in attributes:
            self.view_panels.append(attributes["data-view-panel"])
        self.inline_event_attributes.extend(key for key in attributes if key.startswith("on"))
        if tag in {"script", "link", "img"}:
            source = attributes.get("src") or attributes.get("href") or ""
            if source.startswith(("http://", "https://", "//")):
                self.external_sources.append(source)
        if tag == "form":
            self.form_count += 1


PARSER = DashboardParser()
PARSER.feed(HTML)


def _section(section_id: str) -> str:
    match = re.search(
        rf'<section\b[^>]*\bid="{re.escape(section_id)}"[^>]*>(.*?)</section>',
        HTML,
        flags=re.DOTALL,
    )
    assert match is not None, section_id
    return match.group(1)


def test_release_version_is_current() -> None:
    assert f'APP_VERSION = "{EXPECTED_VERSION}"' in APP_SOURCE


def test_flask_home_uses_real_template() -> None:
    home_source = re.search(r'@app\.route\("/"\).*?def home\(\).*?return ([^\n]+)', APP_SOURCE, re.DOTALL)
    assert home_source is not None
    assert 'render_template("index.html", ui_contract=_ui_contract_snapshot())' in home_source.group(0)
    assert "HTML = \"\"\"" not in APP_SOURCE
    assert "render_template_string" not in APP_SOURCE


def test_dashboard_is_romanian_and_named_command_center() -> None:
    assert '<html lang="ro">' in HTML
    assert "<title>TEKEL · Operational Command Center</title>" in HTML
    assert "Command Center" in HTML


def test_dashboard_has_no_external_runtime_assets() -> None:
    assert PARSER.external_sources == []
    assert not re.search(r'https?://', HTML)


def test_desktop_document_is_locked_to_viewport() -> None:
    assert "html, body {" in HTML
    assert "overflow: hidden;" in HTML
    assert "height: 100dvh;" in HTML
    assert ".app-shell" in HTML


def test_overview_explicitly_disables_page_scroll() -> None:
    overview_css = re.search(r"\.overview\s*\{(.*?)\}", HTML, re.DOTALL)
    assert overview_css is not None
    assert "overflow: hidden" in overview_css.group(1)
    assert ".overview.active" in HTML
    assert "grid-template-rows:" in HTML


def test_primary_desktop_breakpoint_covers_1366x768() -> None:
    assert "@media (max-width: 930px), (max-height: 750px)" in HTML
    assert "min-height: 640px" in HTML
    assert "@media (max-width: 1180px)" in HTML


def test_overview_has_exactly_five_decision_kpis() -> None:
    overview = _section("view-overview")
    assert len(re.findall(r'<article class="kpi\b', overview)) == 5
    for element_id in ("kpiEngine", "kpiTrade", "kpiMarket", "kpiScan", "kpiRisk"):
        assert element_id in PARSER.ids


def test_navigation_and_views_are_one_to_one() -> None:
    expected = ["overview", "market", "candidates", "trades", "system"]
    assert PARSER.nav_views == expected
    assert PARSER.view_panels == expected
    assert len(set(PARSER.nav_views)) == len(PARSER.nav_views)


def test_overview_prioritizes_required_information() -> None:
    overview = _section("view-overview")
    for required in (
        "Poziția administrată acum",
        "Siguranță și conexiuni",
        "Pulsul pieței",
        "Ultimele tranzacții",
    ):
        assert required in overview


def test_research_details_are_removed_from_overview() -> None:
    overview = _section("view-overview")
    assert "Movement scoreboard" not in overview
    assert "Opportunity radar" not in overview
    assert "Filtered Coins" not in overview
    assert "Scan Monitor - Last Cycle" not in overview


def test_secondary_information_has_dedicated_views() -> None:
    assert "Context și mișcare de piață" in _section("view-market")
    assert "Pipeline de oportunități" in _section("view-candidates")
    assert "Istoric și calitatea execuției" in _section("view-trades")
    assert "Sistem, siguranță și recovery" in _section("view-system")


def test_overview_history_is_compact() -> None:
    overview = _section("view-overview")
    header = re.search(r'<table aria-label="Ultimele tranzacții">.*?<thead>(.*?)</thead>', overview, re.DOTALL)
    assert header is not None
    assert len(re.findall(r"<th\b", header.group(1))) == 8
    assert "history.slice(0, 5)" in HTML


def test_candidate_table_uses_decisional_columns_only() -> None:
    candidate_view = _section("view-candidates")
    header = re.search(r"<thead>(.*?)</thead>", candidate_view, re.DOTALL)
    assert header is not None
    assert len(re.findall(r"<th\b", header.group(1))) == 11
    assert "S3" not in header.group(1)
    assert "Upper Wick" not in header.group(1)


def test_strategy_contracts_remain_visible() -> None:
    for contract in (
        "98% din USDC liber",
        "Analiză USDT → execuție USDC",
        "Un singur trade activ",
        "LIMIT integral +1,50%",
        "OCO dezactivat",
        "Stop software",
    ):
        assert contract in HTML


def test_ui_is_read_only() -> None:
    assert PARSER.form_count == 0
    assert "Interfață read-only" in HTML
    assert not re.search(r'fetch\([^)]*,\s*\{[^}]*method\s*:\s*["\'](?:POST|PUT|PATCH|DELETE)', HTML, re.DOTALL | re.IGNORECASE)
    assert "/api/state" in HTML and "/api/health" in HTML


def test_dynamic_payloads_are_escaped() -> None:
    assert "function escapeHtml(value)" in HTML
    assert '.replace(/&/g, "&amp;")' in HTML
    assert "escapeHtml(JSON.stringify(row, null, 2))" in HTML
    assert "innerHTML = data." not in HTML


def test_no_inline_event_handlers() -> None:
    assert PARSER.inline_event_attributes == []
    assert "addEventListener" in HTML


def test_refresh_is_non_overlapping_and_no_store() -> None:
    assert "if (UI.refreshInFlight) return;" in HTML
    assert 'cache: "no-store"' in HTML
    assert "Promise.allSettled" in HTML
    assert 'fetchJson("/api/ui/overview")' in HTML
    assert 'UI.currentView === "overview" ? 2000 : 3000' in HTML


def test_stale_and_recovery_states_are_escalated() -> None:
    assert "criticalBanner" in PARSER.ids
    assert "state_recovery_required" in HTML
    assert "POSITION_UNPROTECTED" in HTML
    assert "AWAITING_MANUAL_RECONCILE" in HTML
    assert "SELL_STATUS_UNKNOWN" in HTML


def test_active_trade_exposes_oco_and_hold_decisions() -> None:
    for field in (
        "runner_protection_mode",
        "staged_runner_stage",
        "staged_runner_score",
        "staged_runner_cost_basis_eligible",
        "staged_runner_cost_basis_reason",
        "oco_floor_stop_price",
        "target_sell_price",
        "adaptive_hold_action",
        "post_buy_thesis_health",
    ):
        assert field in HTML
    assert "Bază cost OCO" in HTML
    assert "Regim la intrare" in HTML


def test_menu_state_and_detail_drawers_are_keyboard_safe() -> None:
    assert 'history.replaceState(null, "", "#" + view)' in HTML
    assert "drawerBackdrop" in PARSER.ids
    assert 'event.key === "Escape"' in HTML
    assert "closeDrawer();" in HTML
    assert 'aria-modal="true"' in HTML


def test_accessibility_landmarks_are_present() -> None:
    for marker in (
        'aria-label="Navigație principală"',
        'role="alert"',
        'aria-label="Ultimele tranzacții"',
        'aria-label="Candidați"',
        'aria-label="Istoric complet tranzacții"',
    ):
        assert marker in HTML


def test_flask_routes_and_security_headers() -> None:
    module = importlib.import_module("app")
    client = module.app.test_client()
    page = client.get("/")
    assert page.status_code == 200
    assert b"Operational Command Center" in page.data
    assert page.headers["Cache-Control"].startswith("no-store")
    assert page.headers["X-Frame-Options"] == "DENY"
    assert "frame-ancestors 'none'" in page.headers["Content-Security-Policy"]
    health = client.get("/api/health")
    state = client.get("/api/state")
    overview = client.get("/api/ui/overview")
    assert health.status_code == 200 and state.status_code == 200 and overview.status_code == 200
    assert health.get_json()["version"] == EXPECTED_VERSION
    assert "active_trade" in state.get_json()
    overview_payload = overview.get_json()
    assert overview_payload["dashboard_payload_version"] == 2
    assert overview_payload["ui_contract"]["allocation_pct"] == 0.98
    assert len(overview_payload["rows"]) <= 3
    assert len(overview_payload["trade_history"]) <= 5
    assert "audit_payload" not in overview_payload["active_trade"]


TESTS: list[Callable[[], None]] = [
    test_release_version_is_current,
    test_flask_home_uses_real_template,
    test_dashboard_is_romanian_and_named_command_center,
    test_dashboard_has_no_external_runtime_assets,
    test_desktop_document_is_locked_to_viewport,
    test_overview_explicitly_disables_page_scroll,
    test_primary_desktop_breakpoint_covers_1366x768,
    test_overview_has_exactly_five_decision_kpis,
    test_navigation_and_views_are_one_to_one,
    test_overview_prioritizes_required_information,
    test_research_details_are_removed_from_overview,
    test_secondary_information_has_dedicated_views,
    test_overview_history_is_compact,
    test_candidate_table_uses_decisional_columns_only,
    test_strategy_contracts_remain_visible,
    test_ui_is_read_only,
    test_dynamic_payloads_are_escaped,
    test_no_inline_event_handlers,
    test_refresh_is_non_overlapping_and_no_store,
    test_stale_and_recovery_states_are_escalated,
    test_active_trade_exposes_oco_and_hold_decisions,
    test_menu_state_and_detail_drawers_are_keyboard_safe,
    test_accessibility_landmarks_are_present,
    test_flask_routes_and_security_headers,
]


def main() -> int:
    for test in TESTS:
        test()
        print(f"PASS {test.__name__}")
    print({"tekel_v82323_command_center_ui_tests": "ok", "tests": len(TESTS)})
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
