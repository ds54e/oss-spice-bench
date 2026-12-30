"""Unit tests for v02_protocol.py (audited P0/P1 fixes: KNOWN filter, non-PASS disqualify, strict INVALID, $40 hard cap)."""
# SPDX-License-Identifier: Apache-2.0
import math
from pathlib import Path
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

        self.assertEqual(p.timeouts_v02(50.0)["timeout_s"], 600)
        self.assertEqual(p.timeouts_v02(100.0)["timeout_s"], 800)
        self.assertEqual(p.timeouts_v02(600.0)["timeout_s"], 3600)
        self.assertEqual(p.timeouts_v02(100.0)["block_guard_s"], 5 * (100 + 800) + 120)

        og = p.timeouts_v02(703.0, gate_only=True)
        self.assertEqual(og["timeout_s"], 2812)
        self.assertEqual(og["block_guard_s"], 3635)

    def test_selection_strictly_known_disqualifies_flaky_and_case_b_a(self):
        anchor = {"d1": 20.0, "d2": 50.0, "d3": 100.0, "d4": 200.0, "unseen1": 80.0}
        known = ["d1", "d2", "d3", "d4"]
        slots = ["default", "cx", "ax", "vx"]

        # Unseen rows in stage1_rows MUST BE IGNORED; CRASH then PASS on same deck disqualifies!
        rows_b = [
            {"deck_id": "unseen1", "setting": "ax", "status": "PASS", "wall_s": 1.0},
            {"deck_id": "d4", "setting": "ax", "status": "CRASH", "wall_s": 1.0},
            {"deck_id": "d4", "setting": "ax", "status": "PASS", "wall_s": 1.0},  # disqualified by prior CRASH!
            {"deck_id": "d1", "setting": "ax", "status": "PASS", "wall_s": 5.0},
            {"deck_id": "d2", "setting": "ax", "status": "PASS", "wall_s": 10.0},
            {"deck_id": "d3", "setting": "ax", "status": "PASS", "wall_s": 15.0},
            {"deck_id": "d1", "setting": "cx", "status": "PASS", "wall_s": 20.0},
            {"deck_id": "d2", "setting": "cx", "status": "PASS", "wall_s": 50.0},
            {"deck_id": "d4", "setting": "cx", "status": "PASS", "wall_s": 200.0},
        ]
        sel_b = p.select_global_config_v02(rows_b, known, anchor, slots)
        self.assertEqual(sel_b["setting"], "cx")  # passes harder d4; ax's d4 disqualified & unseen1 ignored!

        # Case A: identical PASS set -> fastest wins (>2% gap); 2% deadband picks lower slot
        rows_a = [
            {"deck_id": "d1", "setting": "default", "status": "PASS", "wall_s": 100.0},
            {"deck_id": "d2", "setting": "default", "status": "PASS", "wall_s": 100.0},
            {"deck_id": "d1", "setting": "ax", "status": "PASS", "wall_s": 60.0},
            {"deck_id": "d2", "setting": "ax", "status": "PASS", "wall_s": 60.0},
            {"deck_id": "d1", "setting": "vx", "status": "PASS", "wall_s": 59.5},
            {"deck_id": "d2", "setting": "vx", "status": "PASS", "wall_s": 59.5},
        ]
        self.assertEqual(p.select_global_config_v02(rows_a, known, anchor, slots)["setting"], "ax")

        sel_low = p.select_global_config_v02([{"deck_id": "d1", "setting": "default", "status": "PASS", "wall_s": 10.0}],
                                             known, anchor, slots)
        self.assertFalse(sel_low["qualified"])
        self.assertEqual(sel_low["status"], "COVERAGE_ONLY")

    def test_noisy_split_strict_ids_steal_and_calib_diag_only(self):
        # Clean n=4 walls (<2% spread), valid 4 IDs & finite steals, 18% calib drift -> OK + WARN
        res = p.evaluate_block_timing_v02(
            [68.4, 68.9, 68.5, 69.2],
            [34.2, 34.5, 34.3, 34.6],
            steal_pcts=[0.0, 0.0, 0.0, 0.0],
            calib_probes=[{"stream_triad_gbs": 47.1, "thp": "madvise"}, {"stream_triad_gbs": 40.0, "thp": "madvise"}],
            baseline_calib={"stream_triad_gbs": 47.0, "thp": "madvise"},
            boot_ids=["b1"] * 4,
            instance_ids=["i1"] * 4,
        )
        self.assertEqual(res["timing_status"], "OK")
        self.assertEqual(res["hard_flags"], [])
        self.assertIn("CALIB_DRIFT:stream_triad_gbs", res["diagnostic_warns"])

        # Empty/null/None boot_ids or NaN/None steal MUST BE INVALID (never raise TypeError)!
        inv_boot = p.evaluate_block_timing_v02(
            [60.0] * 4, [30.0] * 4, steal_pcts=[0.0] * 4, boot_ids=[""] * 4, instance_ids=["i1"] * 4
        )
        self.assertEqual(inv_boot["timing_status"], "INVALID")
        self.assertEqual(
            p.evaluate_block_timing_v02([60.0] * 4, [30.0] * 4, steal_pcts=None, boot_ids=None, instance_ids=["i1"] * 4)["timing_status"],
            "INVALID",
        )
        inv_steal = p.evaluate_block_timing_v02(
            [60.0] * 4, [30.0] * 4, steal_pcts=[0.0, math.nan, 0.0, 0.0], boot_ids=["b1"] * 4, instance_ids=["i1"] * 4
        )
        self.assertEqual(inv_steal["timing_status"], "INVALID")
        # Drift on probe 1 followed by NaN on probe 2 MUST STILL RETURN INVALID (no early break)!
        inv_nan_after_drift = p.evaluate_block_timing_v02(
            [60.0] * 4, [30.0] * 4, steal_pcts=[0.0] * 4, boot_ids=["b1"] * 4, instance_ids=["i1"] * 4,
            calib_probes=[{"stream_triad_gbs": 35.0}, {"stream_triad_gbs": math.nan}],
            baseline_calib={"stream_triad_gbs": 47.0},
        )
        self.assertEqual(inv_nan_after_drift["timing_status"], "INVALID")

        # High wall spread (>8%) -> HARD NOISY
        noisy = p.evaluate_block_timing_v02(
            [60.0, 60.0, 60.0, 70.0], [30.0] * 4, steal_pcts=[0.0] * 4, boot_ids=["b1"] * 4, instance_ids=["i1"] * 4
        )
        self.assertEqual(noisy["timing_status"], "NOISY")
        self.assertIn("ANCHOR_RANGE_GT_8PCT", noisy["hard_flags"])

    def test_early_stop_confirmations_and_strict_40_atomic_ledger(self):
        self.assertFalse(p.should_confirm_failure("WRONG", 1.0, 0.0))
        self.assertFalse(p.should_confirm_failure("TIMEOUT", 600.0, 0.0))
        self.assertTrue(p.should_confirm_failure("TIMEOUT", 600.0, 1.5))
        self.assertTrue(p.should_confirm_failure("CRASH", 12.0, 0.0))
        self.assertFalse(p.should_confirm_failure("CRASH", 180.0, 0.0))

        with tempfile.TemporaryDirectory() as tmp:
            ledger = Path(tmp) / "budget.json"
            # $100 cap rejected — strictly clamped <= $40!
            with self.assertRaisesRegex(ValueError, "40.0"):
                p.reserve_campaign_vm(ledger, campaign_id="v02", vm_run_id="x", hours=4, campaign_cap_usd=100.0)

            p.reserve_campaign_vm(ledger, campaign_id="v02", vm_run_id="refs", hours=4)
            # Duplicate (vm_run_id, attempt) rejected
            with self.assertRaisesRegex(ValueError, "duplicate"):
                p.reserve_campaign_vm(ledger, campaign_id="v02", vm_run_id="refs", hours=4, attempt="vm-1")
            for i in range(5):
                r = p.reserve_campaign_vm(ledger, campaign_id="v02", vm_run_id=f"pair-{i}", hours=8)
            self.assertEqual(r["campaign_total_cents"], 2768)
            p.reserve_campaign_vm(ledger, campaign_id="v02", vm_run_id="retry-1", hours=8)
            p.reserve_campaign_vm(ledger, campaign_id="v02", vm_run_id="retry-2", hours=8)
            with self.assertRaisesRegex(ValueError, "exceeds cap"):
                p.reserve_campaign_vm(ledger, campaign_id="v02", vm_run_id="retry-3", hours=8)
            with self.assertRaisesRegex(ValueError, "per-VM cap"):
                p.reserve_campaign_vm(Path(tmp) / "b2.json", campaign_id="v02", vm_run_id="big", hours=24)

    def test_v02_page1_scoreboard_coverage_sort_disclosure_and_insufficient_geomean(self):
        rows = [
            {
                "engine_id": "fast-partial", "version": "1.0", "adopted_slot": "vx", "cli": "sim --preset vx",
                "approx_badges": "TMAX_RELAXED ×6", "max_dt_ratio": 5.9, "parallelism": "8T",
                "effective_cores": 6.4, "peak_rss_mib": 512, "default_pass": 1, "default_total": 6,
                "unseen_pass": 1, "unseen_total": 4, "unseen_paired": 1, "unseen_timed": 4, "unseen_geomean": 3.5,
                "known_pass": 2, "known_total": 7, "known_paired": 2, "known_timed": 6, "known_geomean": 2.9,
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
        self.assertLess(md.index("`steady-full`"), md.index("`fast-partial`"))
        self.assertIn("N/A (<2; see matrix)", md)
        self.assertIn("N/A (<3; see matrix)", md)
        self.assertEqual(p.geomean_threshold_met(2, 4), (True, 2))
        self.assertEqual(p.geomean_threshold_met(1, 4), (False, 2))
        self.assertEqual(p.geomean_threshold_met(2, 6), (False, 3))
        self.assertEqual(p.geomean_threshold_met(3, 6), (True, 3))
        self.assertIn("0.850×", md)
        self.assertIn("LOW_UTIL", md)
        self.assertIn("TIMEOUT (>4× anchor)", md)


if __name__ == "__main__":
    unittest.main()
