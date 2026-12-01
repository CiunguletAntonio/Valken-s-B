#!/usr/bin/env python3
"""Dependency-free streaming replay tests for TEKEL V8.23."""
from __future__ import annotations

import json
import tempfile
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from tekel_learning_replay import load_events, run_counterfactual_decision_replay


def main() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        trade = {
            "symbol": "AAA",
            "trade_symbol": "AAAUSDC",
            "sell_ts": 1000.0,
            "sell_price": 1.0,
        }
        (root / "botafin_trades.jsonl").write_text(json.dumps(trade) + "\n", encoding="utf-8")
        opportunity = {
            "enabled": True,
            "active": True,
            "ts": 1001.0,
            "active_trade_symbol": "AAAUSDC",
            "top_opportunity_cost": [],
        }
        (root / "active_opportunity_cost.jsonl").write_text(json.dumps(opportunity) + "\n", encoding="utf-8")
        runtime_payload = {"event": "buy_decision_explained", "trade_symbol": "BBBUSDC"}
        runtime_line = "2026-07-25 12:30:00,000 | INFO | " + json.dumps(runtime_payload) + "\n"
        (root / "botafin.log").write_text(runtime_line, encoding="utf-8")

        trades, structured_events = load_events(root)
        assert len(trades) == 1, trades
        assert len(structured_events) == 1, structured_events
        assert structured_events[0]["event"] == "active_opportunity_cost_snapshot", structured_events
        assert structured_events[0]["event_inferred_from_file"] is True, structured_events

        _, all_events = load_events(root, include_runtime_log=True)
        buy = next(row for row in all_events if row.get("event") == "buy_decision_explained")
        expected = datetime(2026, 7, 25, 12, 30, tzinfo=ZoneInfo("Europe/Bucharest")).timestamp()
        assert buy["log_ts"] == expected, buy

        counterfactual_events = [
            {
                "event": "buy_decision_explained",
                "decision_trace_id": "td_test",
                "trade_symbol": "AAAUSDC",
                "counterfactual_decision_input": {
                    "candidate": {
                        "symbol": "AAA",
                        "trade_symbol": "AAAUSDC",
                        "movement_type": "reclaim_continuation",
                        "status": "Reclaim Continuation",
                        "drift_from_first": 0.004,
                        "max_drift_from_first": 0.006,
                        "entry_readiness": "ready",
                        "alert_state": "BUY_READY",
                    },
                    "instant": {
                        "reawakening_now": True,
                        "current_price_expansion_now": True,
                        "price_position_0_1": 0.65,
                        "ret_3s": 0.0004,
                        "ret_10s": 0.0008,
                        "ret_30s": 0.0015,
                        "ret_60s": 0.002,
                        "tape_available": True,
                        "tape_buy_ratio_10s": 0.66,
                        "tape_buy_ratio_30s": 0.61,
                        "tape_buy_ratio_60s": 0.57,
                        "tape_quote_acceleration": 1.18,
                        "tape_quote_30s": 5000,
                        "tape_quote_60s": 9000,
                        "depth_available": True,
                        "depth_imbalance": 0.20,
                        "bid_refill_now": True,
                        "microbook_support": True,
                        "spread_pct": 0.0002,
                    },
                    "trade_path_config": {
                        "enabled": True,
                        "require_live_evidence": True,
                        "direct_allow_score": 58.0,
                        "shakeout_watch_score": 48.0,
                        "distribution_reject_score": 50.0,
                        "minimum_reset_pullback_pct": 0.0015,
                        "controlled_retest_min_pullback_pct": 0.0012,
                        "controlled_retest_max_pullback_pct": 0.018,
                    },
                    "net_expectancy_config": {
                        "enabled": True,
                        "target_pct": 0.012,
                        "fee_rate": 0.0005,
                        "minimum_net_edge_pct": 0.001,
                        "minimum_probability": 0.48,
                        "slippage_buffer_pct": 0.00015,
                        "uncertainty_buffer_pct": 0.0002,
                        "spread_cost_fraction": 0.5,
                    },
                    "recorded_lifecycle_action": "allow",
                    "recorded_data_action": "allow",
                    "recorded_blocked_reason": "",
                },
            },
            {
                "event": "calibration_outcome",
                "decision_trace_id": "td_test",
                "realized_net_pnl_pct": 0.005,
            },
        ]
        cf = run_counterfactual_decision_replay(counterfactual_events)
        assert cf["input_snapshots_available"] == 1, cf
        assert cf["outcomes_joined"] == 1, cf
        assert cf["winner_retained"] == 1, cf

        loser_buy = json.loads(json.dumps(counterfactual_events[0]))
        loser_buy["decision_trace_id"] = "td_loss"
        loser_buy["trade_symbol"] = "CCCUSDC"
        loser_outcome = {
            "event": "calibration_outcome",
            "decision_trace_id": "td_loss",
            "realized_net_pnl_pct": -0.006,
        }
        strict_cf = run_counterfactual_decision_replay(
            [loser_buy, loser_outcome],
            net_expectancy_override={"minimum_probability": 0.99},
        )
        assert strict_cf["outcomes_joined"] == 1, strict_cf
        assert strict_cf["loser_rejected"] == 1, strict_cf
        assert strict_cf["loser_retained"] == 0, strict_cf

    print({"tekel_replay_tests": "ok", "tests": 4})


if __name__ == "__main__":
    main()
