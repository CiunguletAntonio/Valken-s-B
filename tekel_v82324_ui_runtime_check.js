#!/usr/bin/env node
"use strict";

// Dependency-free DOM contract harness. It does not replace a browser visual
// test; it executes the production JavaScript against representative payloads
// and verifies that polling/render failures remain recoverable.
const fs = require("fs");
const vm = require("vm");

const fixtures = JSON.parse(fs.readFileSync(process.argv[2] || "audit/ui_runtime_fixture.json", "utf8"));
const html = fixtures.html;
const scriptMatch = html.match(/<script>([\s\S]*?)<\/script>/);
if (!scriptMatch) throw new Error("inline dashboard script missing");

class FakeClassList {
  constructor(values) { this.values = new Set(values || []); }
  add(...values) { values.forEach((value) => this.values.add(value)); }
  remove(...values) { values.forEach((value) => this.values.delete(value)); }
  contains(value) { return this.values.has(value); }
  toggle(value, force) {
    const active = force === undefined ? !this.values.has(value) : Boolean(force);
    if (active) this.values.add(value); else this.values.delete(value);
    return active;
  }
}

let documentRef = null;
class FakeElement {
  constructor(attributes) {
    this.attributes = Object.assign({}, attributes || {});
    this.classList = new FakeClassList(String(this.attributes.class || "").split(/\s+/).filter(Boolean));
    this.className = this.attributes.class || "";
    this.textContent = "";
    this.innerHTML = "";
    this.isConnected = true;
    this.listeners = {};
  }
  setAttribute(name, value) { this.attributes[name] = String(value); }
  getAttribute(name) { return this.attributes[name] === undefined ? null : this.attributes[name]; }
  removeAttribute(name) { delete this.attributes[name]; }
  addEventListener(name, handler) { this.listeners[name] = handler; }
  focus() { if (documentRef) documentRef.activeElement = this; }
  closest() { return null; }
  querySelectorAll(selector) {
    if (selector.indexOf("button:not([disabled])") >= 0) {
      return [elements.get("drawerClose")].filter(Boolean);
    }
    return [];
  }
}

function parseAttributes(tag) {
  const attributes = {};
  const pattern = /([:\w-]+)(?:="([^"]*)")?/g;
  let match;
  while ((match = pattern.exec(tag))) attributes[match[1]] = match[2] || "";
  return attributes;
}

const elements = new Map();
const allElements = [];
const tagPattern = /<([a-zA-Z][^<>]*?)>/g;
let tagMatch;
while ((tagMatch = tagPattern.exec(html))) {
  const attributes = parseAttributes(tagMatch[1]);
  const element = new FakeElement(attributes);
  allElements.push(element);
  if (attributes.id) elements.set(attributes.id, element);
}

const listeners = {};
const documentObject = {
  hidden: false,
  activeElement: null,
  getElementById(id) { return elements.get(id) || null; },
  querySelector(selector) {
    if (selector === ".app-shell") return allElements.find((element) => element.classList.contains("app-shell")) || null;
    return null;
  },
  querySelectorAll(selector) {
    if (selector === "[data-view-panel]") return allElements.filter((element) => element.getAttribute("data-view-panel") !== null);
    if (selector === ".nav-button[data-view]") return allElements.filter((element) => element.classList.contains("nav-button") && element.getAttribute("data-view") !== null);
    if (selector === "[data-open-view]") return allElements.filter((element) => element.getAttribute("data-open-view") !== null);
    if (selector === "[data-candidate-filter]") return allElements.filter((element) => element.getAttribute("data-candidate-filter") !== null);
    return [];
  },
  addEventListener(name, handler) { listeners[name] = handler; },
};
documentRef = documentObject;

const now = Date.now() / 1000;
function baseOverview() {
  const data = JSON.parse(JSON.stringify(fixtures.overview));
  data.server_ts = Date.now() / 1000;
  data.active_trade = { status: "IDLE" };
  data.meta = { ts: Date.now() / 1000, count_pairs: 120, errors: 0, worker_failed_count: 0 };
  data.rows = []; data.trade_history = [];
  data.operational_incident = { active: false };
  return data;
}

function baseHealth() {
  return Object.assign({}, fixtures.health, {
    ok: true, operational: true, trading_enabled: false, trading_runtime_ready: false,
    startup_reconciled: false, state_persistence_healthy: true, state_recovery_required: false,
    state_recovery_reason: "", active_trade_reconciliation_required: false,
    operational_incident: { active: false }, websocket: { enabled: false },
    user_data_stream: { enabled: false }, async_logging: {},
  });
}

let scheduledCount = 0;
let fetchCount = 0;
const snapshot = { meta: {}, scan_stats: {}, rows: [], scan_rows: [], filtered: [], trade_history: [] };
const windowObject = {
  location: { hash: "" },
  setTimeout() { scheduledCount += 1; return scheduledCount; },
  clearTimeout() {},
  setInterval() { return 1; },
  addEventListener() {},
};
const historyObject = { replaceState(_a, _b, hash) { windowObject.location.hash = hash; } };
async function fetchStub(url) {
  fetchCount += 1;
  const payload = url === "/api/ui/overview" ? baseOverview() : (url === "/api/health" ? baseHealth() : snapshot);
  return { ok: true, status: 200, async json() { return payload; } };
}

const context = {
  console,
  document: documentObject,
  window: windowObject,
  history: historyObject,
  fetch: fetchStub,
  AbortController,
  Intl,
  Date,
  Math,
  Number,
  String,
  Boolean,
  Object,
  Array,
  Set,
  JSON,
  Error,
};
context.globalThis = context;
vm.createContext(context);
const exposedScript = scriptMatch[1] + "\n;globalThis.__tekel={UI,safelyRenderActiveView,systemState,setView,openActiveTradeDrawer,refreshData,validateContracts};";
vm.runInContext(exposedScript, context, { filename: "templates/index.html" });

function assert(condition, message) {
  if (!condition) throw new Error(message);
}

async function settle() {
  await Promise.resolve();
  await new Promise((resolve) => setImmediate(resolve));
  await Promise.resolve();
}

(async () => {
  await settle();
  const api = context.__tekel;
  assert(fetchCount >= 2, "initial overview/health polling did not execute");
  assert(api.UI.renderError === "", "initial render failed: " + api.UI.renderError);

  api.UI.overview = baseOverview(); api.UI.health = baseHealth();
  api.UI.contractIssues = api.validateContracts();
  assert(api.UI.contractIssues.length === 0, "rendered policy and actual API disagree: " + api.UI.contractIssues.join("; "));
  for (const value of [null, undefined, "0.015", NaN]) {
    api.UI.overview = baseOverview();
    api.UI.overview.ui_contract.initial_take_profit_pct = value;
    api.UI.contractIssues = api.validateContracts();
    assert(api.UI.contractIssues.some(issue => issue.includes("LIMIT-ul inițial")), "invalid decision value was silently accepted: " + String(value));
  }
  api.UI.overview = baseOverview();
  api.UI.overview.ui_contract.initial_take_profit_pct += .001;
  api.UI.contractIssues = api.validateContracts();
  assert(api.systemState().label === "UI incompatibilă", "UI contract mismatch falsely presented as exchange Recovery");
  api.UI.health.state_recovery_required = true;
  assert(api.systemState().label === "Recovery", "real account recovery was hidden by UI mismatch");
  api.UI.health = baseHealth(); api.UI.overview = baseOverview();
  api.UI.overview.ui_contract.app_version = "OTHER_RELEASE";
  assert(api.validateContracts().some(issue => issue.includes("versiuni diferite")), "stale UI/backend version was not detected");

  const activeOverview = baseOverview();
  activeOverview.active_trade = {
    status: "HOLDING",
    symbol: "TESTUSDC",
    scan_symbol: "TESTUSDT",
    base_asset: "TEST",
    buy_ts: now - 120,
    buy_price: 10,
    buy_qty: 9.8,
    net_buy_qty: 9.79,
    protected_qty: 9.79,
    buy_quote_qty: 98,
    last_seen_price: 10.15,
    target_sell_price: 10.20,
    original_target_sell_price: 10.12,
    oco_floor_stop_price: 10.05,
    oco_floor_limit_price: 10.04,
    oco_order_list_id: 123,
    oco_target_order_id: 124,
    oco_floor_order_id: 125,
    runner_protection_mode: "OCO",
    protection_state: "PROTECTION_ACTIVE",
    staged_runner_state: "PROMOTED",
    staged_runner_stage: 1,
    staged_runner_score: 7.5,
    staged_runner_confirmation_count: 2,
    staged_runner_trailing_delta_bips: 45,
    staged_runner_decision_json: JSON.stringify({
      decision: {
        action: "FULL_POSITION_RUNNER_OCO",
        reasons: ["exact_oco_minimum_incremental_edge_met"],
        continuation_probability: 0.76,
        continuation_probability_source: "heuristic_runner_evidence",
      },
      minimum_incremental_edge_pct: 0.0002,
    }),
    adaptive_hold_action: "hold",
    adaptive_hold_state: "healthy",
    last_heartbeat_ts: Date.now() / 1000,
    last_reconcile_ts: Date.now() / 1000,
    quantity_reconciliation_required: false,
  };
  api.UI.overview = activeOverview;
  activeOverview.active_exit_coverage = {
    exchange_exit: "OCO_WITH_STOP",
    software_loss_monitor: "MONITOR_RECENT",
    tracked_sell_qty: 9.79,
  };
  api.UI.health = baseHealth();
  api.UI.contractIssues = [];
  api.UI.currentView = "overview";
  api.safelyRenderActiveView();
  assert(api.UI.renderError === "", "active trade render failed: " + api.UI.renderError);
  assert(elements.get("activeTradeContent").innerHTML.includes("OCO cu stop pe exchange"), "active protection was not rendered");
  assert(!elements.get("activeDetailsButton").classList.contains("hidden"), "active audit button stayed hidden");

  api.openActiveTradeDrawer();
  assert(elements.get("drawerBody").innerHTML.includes("OCO și ordine"), "active OCO drawer section missing");
  assert(elements.get("drawerBody").innerHTML.includes("Adaptive Hold"), "Adaptive Hold drawer section missing");
  assert(elements.get("drawerBody").innerHTML.includes("FULL_POSITION_RUNNER_OCO"), "runner action was not rendered");
  assert(elements.get("drawerBody").innerHTML.includes("76,0% · euristică"), "runner probability provenance missing");
  assert(elements.get("drawerBody").innerHTML.includes("0,020%"), "runner edge threshold missing");

  api.UI.overview.active_trade.quantity_reconciliation_required = true;
  assert(api.systemState().issues.some((issue) => issue.includes("reconciliere")), "quantity reconciliation did not escalate");
  api.UI.overview.active_trade.quantity_reconciliation_required = false;

  api.UI.overview.active_exit_coverage = {
    exchange_exit: "TP_LIMIT_ONLY",
    software_loss_monitor: "MONITOR_RECENT",
    tracked_sell_qty: 9.79,
  };
  api.safelyRenderActiveView();
  const limit = elements.get("activeTradeContent").innerHTML;
  assert(limit.includes("LIMIT de profit · fără stop pe exchange"), "LIMIT was not separated from exchange stop");
  assert(limit.includes("Stop software · monitor cu heartbeat recent"), "software stop was not labeled separately");
  api.UI.overview.active_trade.status = "STATE_RECOVERY_REQUIRED";
  api.UI.overview.active_exit_coverage = {
    exchange_exit: "UNCONFIRMED",
    software_loss_monitor: "UNAVAILABLE",
    tracked_sell_qty: null,
  };
  api.safelyRenderActiveView();
  const recovery = elements.get("activeTradeContent").innerHTML;
  assert(recovery.includes("Ordine de ieșire neconfirmate"), "recovery inherited exchange stop claim");
  assert(recovery.includes("Management software neconfirmat"), "recovery inherited software stop claim");

  api.UI.overview = baseOverview(); api.UI.health = baseHealth();
  api.UI.health.entry_payoff_feasibility = {
    observation_only: true, entry_authority: false, status: "PARTIALLY_FEASIBLE",
    feasible_branch_count: 3, infeasible_branch_count: 21,
    net_edge_upper_bound_at_current_cost_pct: .0007, canonical_minimum_net_edge_pct: .0006,
  };
  api.UI.currentView = "overview";
  api.safelyRenderActiveView();
  assert(elements.get("safetySummary").innerHTML.includes("unele regimuri nu ating pragul"), "partial feasibility is hidden");
  assert(api.UI.renderError === "", "feasibility broke overview rendering");
  api.UI.health.entry_payoff_feasibility.status = "ALL_BRANCHES_INFEASIBLE";
  api.safelyRenderActiveView();
  assert(elements.get("safetySummary").innerHTML.includes("Praguri inaccesibile"), "impossible payoff is shown as ready");

  api.UI.snapshot = {
    meta: {},
    rows: "invalid",
    scan_rows: null,
    filtered: {},
    trade_history: [null],
    scan_stats: {
      top_movements: {},
      top_movement_focus: null,
      opportunity_radar: { top_ran: [null] },
      movement_research_scoreboard: { rows: [null] },
      active_opportunity_cost: { top_opportunity_cost: [null] },
    },
  };
  api.setView("market", false);
  assert(api.UI.renderError === "", "malformed research payload stopped rendering: " + api.UI.renderError);

  const scheduledBeforeFailure = scheduledCount;
  elements.delete("candidateRows");
  api.UI.currentView = "candidates";
  await api.refreshData();
  assert(api.UI.refreshInFlight === false, "refresh lock was not released after render failure");
  assert(api.UI.renderError !== "", "forced render failure was not surfaced");
  assert(scheduledCount > scheduledBeforeFailure, "next refresh was not scheduled after render failure");

  console.log(JSON.stringify({
    tekel_v82324_ui_runtime_check: "ok",
    fetches: fetchCount,
    schedules: scheduledCount,
    scenarios: 15,
    real_backend_fixture: true,
  }));
})().catch((error) => {
  console.error(error && error.stack ? error.stack : error);
  process.exitCode = 1;
});
