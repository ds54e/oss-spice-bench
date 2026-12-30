"""Unit tests for v02_protocol.py (K=4 selection, 8-vCPU timeouts, NOISY split, $40 atomic ledger)."""
# SPDX-License-Identifier: Apache-2.0
from pathlib import Path
import sys
import tempfile
import unittest

import v02_protocol as p


class V02ProtocolTests(unittest.TestCase):
    def test_admission_and_timeouts_8t_openram(self):
        self.assertEqual(p.admission_v02(9.9), "SMOKE")
        self.assertEqual(p.admission_v02(10.0), "TIMED_CORE")
        self.assertEqual(p.admission_v02(600.0), "TIMED_CORE")
        self.assertEqual(p.admission_v02(703.0), "GATE_ONLY")
        self.assertEqual(p.admission_v02(1801.0), "INELIGIBLE")

        # Timed Core: floor 600s for A<75, 8x for 75<=A<=450, capped 3600s at A=600 (6x)
        self.assertEqual(p.timeouts_v02(50.0)["timeout_s"], 600)
        self.assertEqual(p.timeouts_v02(100.0)["timeout_s"], 800)
        self.assertEqual(p.timeouts_v02(600.0)["timeout_s"], 3600)
        self.assertEqual(p.timeouts_v02(100.0)["block_guard_s"], 5 * (100 + 800) + 120)

        # Gate-only openram 703s -> T_gate = 2812s, guard = 703 + 2812 + 120 = 3635s (NOT 5x!)
        og = p.timeouts_v02(703.0, gate_only=True)
        self.assertEqual(og["timeout_s"], 2812)
        self.assertEqual(og["block_guard_s"], 3635)

    def test_selection_case_b_hardest_deck_priority_and_case_a_fastest_with_deadband(self):
        anchor = {"d1": 20.0, "d2": 50.0, "d3": 100.0, "d4": 200.0}
        slots = ["default", "cx", "ax", "vx"]

        # Case B: ax passes {d1,d2,d3} super fast; cx passes {d1,d2,d4} (harder deck d4!) -> cx MUST WIN!
        rows_b = [
            {"deck_id": "d1", "setting": "ax", "status": "PASS", "wall_s": 5.0},
            {"deck_id": "d2", "setting": "ax", "status": "PASS", "wall_s": 10.0},
            {"deck_id": "d3", "setting": "ax", "status": "PASS", "wall_s": 15.0},
            {"deck_id": "d1", "setting": "cx", "status": "PASS", "wall_s": 20.0},
            {"deck_id": "d2", "setting": "cx", "status": "PASS", "wall_s": 50.0},
            {"deck_id": "d4", "setting": "cx", "status": "PASS", "wall_s": 200.0},
        ]
        sel_b = p.select_global_config_v02(rows_b, list(anchor), anchor, slots)
        self.assertEqual(sel_b["setting"], "cx")

        # Case A: identical PASS set -> fastest wins (>2% gap)
        rows_a = [
            {"deck_id": "d1", "setting": "default", "status": "PASS", "wall_s": 100.0},
            {"deck_id": "d2", "setting": "default", "status": "PASS", "wall_s": 100.0},
            {"deck_id": "d1", "setting": "ax", "status": "PASS", "wall_s": 60.0},
            {"deck_id": "d2", "setting": "ax", "status": "PASS", "wall_s": 60.0},
            {"deck_id": "d1", "setting": "vx", "status": "PASS", "wall_s": 59.5},  # within 2% of ax!
            {"deck_id": "d2", "setting": "vx", "status": "PASS", "wall_s": 59.5},
        ]
        sel_a = p.select_global_config_v02(rows_a, list(anchor), anchor, slots)
        self.assertEqual(sel_a["setting"], "ax")  # 2% deadband picks lower slot ax over vx

        # < 2 passes -> COVERAGE_ONLY
        sel_low = p.select_global_config_v02([{"deck_id": "d1", "setting": "default", "status": "PASS", "wall_s": 10.0}],
                                             list(anchor), anchor, slots)
        self.assertFalse(sel_low["qualified"])
        self.assertEqual(sel_low["status"], "COVERAGE_ONLY")

    def test_noisy_split_demotes_calib_to_diagnostic_warn_only(self):
        # Clean n=4 walls (<2% spread), zero steal, but stream_triad_gbs drifted 18% -> MUST BE OK + WARN!
        res = p.evaluate_block_timing_v02(
            [68.4, 68.9, 68.5, 69.2],
            [34.2, 34.5, 34.3, 34.6],
            steal_pcts=[0.0, 0.0, 0.0, 0.0],
            calib_probes=[{"stream_triad_gbs": 47.1}, {"stream_triad_gbs": 40.0}],
            baseline_calib={"stream_triad_gbs": 47.0},
            boot_ids=["b1", "b1"],
            instance_ids=["i1", "i1"],
        )
        self.assertEqual(res["timing_status"], "OK")
        self.assertEqual(res["hard_flags"], [])
        self.assertIn("CALIB_DRIFT:stream_triad_gbs", res["diagnostic_warns"])

        # High wall spread (>8%) -> HARD NOISY
        noisy = p.evaluate_block_timing_v02([60.0, 60.0, 60.0, 70.0], [30.0, 30.0, 30.0, 30.0])
        self.assertEqual(noisy["timing_status"], "NOISY")
        self.assertIn("ANCHOR_RANGE_GT_8PCT", noisy["hard_flags"])

    def test_early_stop_confirmations_and_atomic_40_ledger(self):
        self.assertFalse(p.should_confirm_failure("WRONG", 1.0, 0.0))
        self.assertFalse(p.should_confirm_failure("TIMEOUT", 600.0, 0.0))
        self.assertTrue(p.should_confirm_failure("TIMEOUT", 600.0, 1.5))
        self.assertTrue(p.should_confirm_failure("CRASH", 12.0, 0.0))
        self.assertFalse(p.should_confirm_failure("CRASH", 180.0, 0.0))

        with tempfile.TemporaryDirectory() as tmp:
            ledger = Path(tmp) / "budget.json"
            # 1 Ref (4h = $3.08) + 5 Pair VMs (8h = $4.92 each -> $24.60) = $27.68 <= $40
            p.reserve_campaign_vm(ledger, campaign_id="v02", vm_run_id="refs", hours=4)
            for i in range(5):
                r = p.reserve_campaign_vm(ledger, campaign_id="v02", vm_run_id=f"pair-{i}", hours=8)
            self.assertEqual(r["campaign_total_cents"], 2768)
            # 2 extra 8h retries fit ($27.68 + $9.84 = $37.52 <= $40), 3rd must fail!
            p.reserve_campaign_vm(ledger, campaign_id="v02", vm_run_id="retry-1", hours=8)
            p.reserve_campaign_vm(ledger, campaign_id="v02", vm_run_id="retry-2", hours=8)
            with self.assertRaisesRegex(ValueError, "exceeds cap"):
                p.reserve_campaign_vm(ledger, campaign_id="v02", vm_run_id="retry-3", hours=8)
            # Single 24h VM ($12.28) exceeds $10/VM cap
            with self.assertRaisesRegex(ValueError, "per-VM cap"):
                p.reserve_campaign_vm(Path(tmp) / "b2.json", campaign_id="v02", vm_run_id="big", hours=24)

    def test_v02_page1_scoreboard_coverage_sort_disclosure_and_insufficient_geomean(self):
        rows = [
            {
                "engine_id": "fast-partial", "version": "1.0", "adopted_slot": "vx", "cli": "sim --preset vx",
                "approx_badges": "TMAX_RELAXED ×6", "max_dt_ratio": 5.9, "parallelism": "8T",
                "effective_cores": 6.4, "peak_rss_mib": 512, "default_pass": 1, "default_total": 6,
                "unseen_pass": 2, "unseen_total": 4, "unseen_paired": 2, "unseen_timed": 4, "unseen_geomean": 3.5,
                "known_pass": 3, "known_total": 7, "known_paired": 3, "known_timed": 6, "known_geomean": 2.9,
                "accuracy_pct_summary": "med 42% / worst 88% (d1)",
            },
            {
                "engine_id": "steady-full", "version": "2.0", "adopted_slot": "reltol-1e-4", "cli": "sim -r 1e-4",
                "approx_badges": "none", "max_dt_ratio": 1.0, "parallelism": "1T (serial)",
                "effective_cores": 1.0, "peak_rss_mib": 400, "default_pass": 5, "default_total": 6,
                "unseen_pass": 4, "unseen_total": 4, "unseen_paired": 4, "unseen_timed": 4, "unseen_geomean": 0.85,
                "known_pass": 6, "known_total": 7, "known_paired": 6, "known_timed": 6, "known_geomean": 0.90,
                "accuracy_pct_summary": "med 5% / worst 18% (d2)",
            },
        ]
        matrix = [
            {"deck_id": "d1", "cohort": "UNSEEN", "statuses": {"steady-full": "PASS", "fast-partial": "WRONG"}},
            {"deck_id": "openram", "cohort": "GATE_ONLY", "statuses": {"steady-full": "PASS", "fast-partial": "TIMEOUT (>4× anchor)"}},
        ]
        md = p.render_v02_scoreboard_markdown(rows, matrix)
        self.assertIn("The same author maintains Zams and oss-spice-bench.", md)
        self.assertIn("Best on 8-vCPU `c8a.2xlarge`", md)
        # Coverage-first sorting: steady-full (4/4 UNSEEN) MUST appear before fast-partial (2/4 UNSEEN) despite slower speed!
        self.assertLess(md.index("`steady-full`"), md.index("`fast-partial`"))
        self.assertIn("INSUFFICIENT (<3)", md)  # fast-partial has only 2/4 UNSEEN paired
        self.assertIn("0.850×", md)  # steady-full earned geomean
        self.assertIn("LOW_UTIL", md)  # effective_cores == 1.0
        self.assertIn("TIMEOUT (>4× anchor)", md)



if __name__ == "__main__":
    unittest.main()
