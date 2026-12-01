# TEKEL V8.23.43 — Long-run V8.23.42 audit and structural entry-authority calibration

## Baseline and evidence

Source runtime: `TEKEL_V8_23_42_EXECUTION_ORDER_AUTHORITY_SEMANTIC_HARDENING`.
The uploaded corpus is genuine V8.23.42 (`runtime_provenance.app_version` and runtime path both match). It contains 12 closed live trades from 2026-10-02 through 2026-10-05 plus the extended pre-candidate funnel, gate-matrix/counterfactual research journals, market-context snapshots, post-sell tracking and rotated runtime logs.

No conclusion below treats shadow/counterfactual data as executable backtest truth. Those records are used only for diagnosis because the project marks them `SHADOW_PROXY` / `live_calibration_eligible=false`.

## Live outcome summary

| Cohort | n | Wins | Win rate | Sum net PnL | Avg win | Avg loss |
|---|---:|---:|---:|---:|---:|---:|
| All | 12 | 9 | 75.0% | +3.747% | +1.234% | -2.454% |
| DIRECT_CONTINUATION | 7 | 4 | 57.1% | -3.084% | +1.069% | -2.454% |
| CONTROLLED_RETEST | 5 | 5 | 100.0% | +6.831% | +1.366% | n/a |

The retest/direct split is directionally important but not statistically sufficient for a blanket policy. Direct continuation remains enabled; V8.23.43 only rejects the specific toxic geometries observed in the losing direct cohort.

### All 12 trades

| Symbol | Path | Net PnL | MFE sampled | MAE sampled | Hold | Exit |
|---|---|---:|---:|---:|---:|---|
| AAVE | DIRECT | +1.055% | +1.197% | -1.486% | 144m | protective target |
| NIGHT | RETEST | +1.547% | +0.191%* | -0.357% | 5m | protective target |
| SKY | RETEST | +2.106% | +2.085% | -0.397% | 48m | OCO target |
| SUI | DIRECT | +1.058% | +1.189% | -0.117% | 38m | protective target |
| NEAR | DIRECT | -4.180% | +0.382% | -3.903% | 247m | emergency -4% |
| PUMP | RETEST | +1.061% | +1.029%* | -0.271% | 5m | protective target |
| WLD | RETEST | +1.058% | +1.206% | -0.408% | 16m | protective target |
| PUMP | DIRECT | +1.069% | +1.181% | -0.194% | 4m | protective target |
| NEAR | RETEST | +1.060% | +1.077% | -0.401% | 51m | protective target |
| BNB | DIRECT | -0.553% | +0.352% | -0.766% | 623m | adaptive timeout |
| ADA | DIRECT | +1.096% | +1.085%* | -0.039% | 5m | protective target |
| APT | DIRECT | -2.629% | -0.036% | -2.526% | 274m | adaptive recovery exit |

`*` Terminal exchange fill exceeded the heartbeat-sampled MFE. This exposed a learning-telemetry defect fixed in V8.23.43.

## What V8.23.42 fixed successfully

The V8.23.41 market-authority defect is fixed. Every V8.23.42 BUY in this corpus has authoritative market context (`authority_valid=true`, `live_authority_valid`). No BUY was admitted from `UNKNOWN_STALE` market context.

The historical-retest/live-retest separation also works in the final path semantics; however, the instant engine and unified path still disagreed on signed pullback magnitude in one important way, described below.

## Why the three bad entries happened

### 1. NEAR — peak reclaim with dormant underlying volume

The losing NEAR entry was DIRECT_CONTINUATION, at the alert peak, with no structural retest. The system still saw very strong short-horizon buyer flow, but the slower quality layer said `volume_quality=dormant_liquid` and seller control was `fragile`.

The entry-timing function only added one risk point for fragile seller control and did not penalize the contradiction `constructive live burst + dormant underlying liquidity`. As a result the entry remained `low` risk.

The later NEAR trade is the key counterexample: the same symbol later entered as CONTROLLED_RETEST and closed +1.060%. The correct response is therefore not to blacklist NEAR or reclaim continuation; it is to require reset when the underlying structure is dormant at the peak.

V8.23.43 correction: `dormant_liquid + reclaim + alert peak + no retest` is now a high/severe entry-timing condition and becomes a real entry-drawdown veto.

### 2. BNB — component said WATCH, aggregate said LOW

BNB's own entry-timing profile was `moderate / watch` because the reclaim had been BUY_READY for ~422 seconds while drift remained almost flat (~+0.13%, max ~+0.15%). That is explicitly the existing reason `flat_buy_ready_reclaim_without_current_impulse`.

The aggregate drawdown classifier contributed only two points for a moderate timing sub-risk; its aggregate `moderate` threshold started at three. Thus a component-level `moderate/watch` condition was silently downgraded to final `low`. BNB then occupied the single capital slot for ~10.4 hours and exited -0.553%. The post-loss tracker itself classified this as a capital-occupancy bad entry before a later new cycle.

V8.23.43 corrections:
- component timing severity is now a floor; aggregate risk cannot downgrade `moderate` to `low`;
- more importantly, a reclaim that has remained flat in BUY_READY for the configured flat-ready window cannot be converted into DIRECT_CONTINUATION merely by a short microstructure burst. Without a qualified reset/retest it becomes `SHAKEOUT_FIRST / watch`.

### 3. APT — buying a vertical burst / exhaustion false positive

APT is the clearest model error. Before BUY:
- drift from the first signal: ~+1.153%;
- max drift: ~+1.263%;
- alert-level pullback/reset: only ~0.110%;
- return over 10s / 30s / 60s: about +0.756% / +0.781% / +0.707%;
- tape buyer ratios ~77%;
- depth imbalance ~+0.739;
- bid notional 10s change ~+4.84x;
- quote acceleration ~4.38x.

The model interpreted these values as extraordinarily strong directness and produced one of the highest predicted net expectancies in the entire live sample (+0.365%). In reality the bot bought the nearly vertical leg itself. APT never achieved positive MFE after entry, crossed -0.5% within ~20 seconds, -1% in ~3.1 minutes and eventually exited -2.629%.

This is not random bad luck: the current model rewarded acceleration without first requiring enough structural reset. Microstructure was allowed to create the setup rather than merely time an already-valid setup.

V8.23.43 adds a narrow non-compensatory structural guard: an already extended reclaim with large current drift, >~0.5% 30s and 60s acceleration, and insufficient alert-level reset cannot be rescued by tape/depth. It becomes `SHAKEOUT_FIRST / watch` until reset/new-cycle geometry exists.

## Signed pullback contract defect

The instant engine records stream pullback as a signed delta (negative while price is below the local stream peak). `assess_trade_path()` in V8.23.42 used `max(0, pullback_from_peak_pct)`, turning genuine negative pullbacks into zero.

APT had `micro_retest_confirmed=true` and raw stream pullback about -0.278%, but the unified path stored `stream_pullback_pct=0`. At the same time it still granted the full +19 directness credit for `micro_retest_confirmed` even though `live_controlled_retest=false`.

V8.23.43:
- normalizes signed pullback to positive magnitude while retaining the raw value for audit;
- only grants full retest directness credit to a qualified reset candidate;
- a micro dip/rebound that is not a structural reset receives only weak execution evidence;
- late vertical extension cannot earn CONTROLLED_RETEST privilege from a tiny intra-burst pullback.

## Risk/expectancy layer is not yet statistically discriminative

All 12 live BUYs had:
- `entry_drawdown_risk=low` in V8.23.42;
- effective `probability_tp_before_invalidation=0.615`;
- positive net expectancy;
- expected adverse move fixed at ~1.5%.

Among DIRECT_CONTINUATION trades, the three losers had slightly *higher* average predicted net expectancy (~+0.316%) than the four winners (~+0.297%). Therefore the present expectancy layer is not a reliable discriminator for the failure geometry observed here.

The blocked-counterfactual research also shows the raw heuristic probability is not calibrated as a literal probability. For resolved DIRECT_CONTINUATION shadow outcomes, raw probability vs target-hit correlation is approximately zero/slightly negative. This dataset is research-only, so V8.23.43 does not fit new probability thresholds to it.

Decision: keep expectancy as a conservative heuristic/economic veto, keep live calibration fail-closed, and do not pretend that raw 0.80-0.85 means an 80-85% executable win probability. More exact live samples are required before changing the probability transform or failure payout model.

## Full-funnel / counterfactual research findings

Current long-run gate-value analysis (research-only):
- ~1,974 deduplicated opportunities;
- ~10,973 gate events;
- ~5,751 finalized gate decisions;
- advanced-detection first blockers target-hit proxy ~63%;
- canonical-admission first blockers ~62%;
- entry-drawdown first blockers ~65% at decision level, but high stop incidence in its evaluated cohort;
- market-regime has genuine unique veto contribution;
- playbook-performance sample is tiny but its few unique vetoes were protective;
- post-sell-reentry shadow outcomes are promising but too small and non-executable to authorize live calibration.

Blocked-counterfactual path cohorts also point in the same direction as live trading: DIRECT_CONTINUATION has weaker target-before-stop behavior than CONTROLLED_RETEST in this corpus. This supports stricter structural authority for direct entries, not removal of the path.

## Post-buy hold interpretation

APT and BNB were also expensive in capital time, but the observed behavior is not a hidden bug. The Adaptive Hold policy explicitly suppresses non-emergency strategic exits before its configured ~4h base floor. APT exited shortly after that floor once thesis failure was eligible; BNB remained until the normal ~10h horizon.

V8.23.43 does not change hold policy. Entry prevention is the clean causal intervention. A later hold recalibration should be based on a larger cohort of `zero/near-zero MFE + thesis failed` trades after entry quality has been corrected.

## Learning-telemetry correction

Several profitable LIMIT/OCO fills occurred between heartbeat samples. Therefore sampled `max_unrealized_pct` could be below the gross realized fill return, which is impossible as a complete price path and corrupts MFE calibration.

V8.23.43 completes MFE/MAE at finalization using the authoritative terminal fill as an additional path observation:
- `max_unrealized_pct = max(sampled MFE, terminal fill return)`;
- `min_unrealized_pct = min(sampled MAE, terminal fill return)`;
- raw terminal return and observation basis are journaled.

This changes research truth only, not order execution.

## Replay of the 12 actual BUY snapshots through V8.23.43 entry semantics

The targeted path replay keeps all 9 historical winners executable. It changes:
- APT: DIRECT_CONTINUATION -> `SHAKEOUT_FIRST / watch`;
- BNB: DIRECT_CONTINUATION -> `SHAKEOUT_FIRST / watch`.

NEAR is blocked by the revised entry-timing/drawdown authority (`dormant_liquid + peak + no reset + fragile seller`).

This replay is a regression check, not proof of future profitability. It demonstrates that the changes target the observed failure combinations without blanket-removing the profitable direct/retest setups in this live sample.

## Code changes in V8.23.43

Production logic changes are intentionally narrow:
1. signed stream-pullback semantic correction in `tekel_unified_decision.assess_trade_path`;
2. qualified-retest credit instead of unconditional +19 for any micro-retest flag;
3. non-compensatory late-vertical-extension/reset authority;
4. non-compensatory flat BUY_READY reclaim/reset authority;
5. dormant-liquidity peak reclaim penalty in entry timing;
6. component timing severity floor in aggregate entry-drawdown risk;
7. terminal-fill completion of historical MFE/MAE for learning integrity.

No production function was deleted. No OCO strategy function was modified. No sizing policy was modified. Adaptive Hold thresholds and the 4h/10h policy were not modified.

## Validation

- static audit: 0 issues;
- Python compile: 79 files PASS;
- targeted V8.23.43 regression tests: 8 PASS;
- complete project suite: 635 PASS / 1 environment-only FAIL;
- sole failure: clean subprocess cannot import Flask in the sandbox; same environment blocker as prior releases.

AST comparison of `app.py` versus V8.23.42:
- top-level functions V8.23.42: 436;
- V8.23.43: 437;
- removed production functions: 0;
- changed existing functions: `_classify_entry_timing_geometry`, `_classify_entry_drawdown_risk`, `_lifecycle_gate_config`, `finalize_active_trade_external`, `finalize_active_trade_from_order`;
- added helper: `_complete_closed_trade_path_extrema_with_terminal_fill`.

The unified trade-path function is intentionally changed in `tekel_unified_decision.py`. OCO/runner/SELL construction logic remains untouched.

## What to measure in the next run

The next V8.23.43 live sample should specifically measure:
- how often `late_vertical_extension_without_structural_reset` triggers and subsequent +2%/-4% path;
- how often `flat_buy_ready_reclaim_requires_reset` triggers and whether a later qualified retest appears;
- dormant-liquidity peak veto outcomes;
- DIRECT_CONTINUATION vs CONTROLLED_RETEST live outcome distribution;
- exact terminal-fill-completed MFE/MAE;
- whether prevented candidates later form a genuinely new cycle, so re-entry captures recovery instead of holding the original bad entry.

No probability/expectancy thresholds should be re-fit until enough exact-fill live outcomes exist after these structural fixes.
