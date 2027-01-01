# SPDX-License-Identifier: Apache-2.0
"""Unit tests for osb/4 Per-Deck Multi-Engine Interleaved VM scheduler (osb/aws_run_v04.py)."""
from __future__ import annotations

import unittest

from osb.cache import VALID_CACHE_MODES
from osb.aws_run_v04 import (
    HARD_VM_WATCHDOG_HOURS,
    MAX_VM_COMPUTE_HOURS,
    apply_phase_c_timeout_early_stop,
    assert_osb4_suite_allowed,
    build_osb4_ec2_launch_args,
    can_copack_large_default_on_vm_a,
    generate_balanced_rotations,
    plan_osb4_vm_jobs,
    select_phase_c_schedule,
    select_self_conv_audit_decks,
)


class TestOsb4Runner(unittest.TestCase):
    ENGINES_7 = ["ngspice-47", "neospice", "xyce", "ohmic", "sumac", "sansho", "zams"]
    ENGINES_8 = ENGINES_7 + ["electronsim"]

    def test_refuses_frozen_v03_suite(self) -> None:
        with self.assertRaises(ValueError):
            assert_osb4_suite_allowed("sky130-core-v0.3")
        with self.assertRaises(ValueError):
            plan_osb4_vm_jobs(
                campaign_id="bad",
                suite_id="sky130-core-v0.3",
                track="core",
                deck_ids=["d1"],
                engines=self.ENGINES_7,
            )

    def test_e1_phase_c_schedule_and_early_stop(self) -> None:
        self.assertEqual(select_phase_c_schedule(15.0, track="core")["tier_label"], "CORE_FAST_1W4M")
        self.assertEqual(select_phase_c_schedule(75.0, track="core")["tier_label"], "CORE_MED_1W2M")
        self.assertEqual(select_phase_c_schedule(180.0, track="core")["tier_label"], "CORE_SLOW_SINGLE_SHOT")
        self.assertEqual(select_phase_c_schedule(None, track="core")["tier_label"], "SINGLE_SHOT_NO_CONVERGENCE")
        # Large ALWAYS returns SINGLE_SHOT even if t_tier <= 30s (Codex E3 theorem!)
        self.assertEqual(select_phase_c_schedule(10.0, track="large")["tier_label"], "LARGE_SINGLE_SHOT")

        # Per-engine early stop on TIMEOUT does NOT downgrade other engines
        rots = generate_balanced_rotations(["a", "b", "c"], n_rounds=5, campaign_id="c1", deck_id="d1")
        calls = {"a": 0, "b": 0, "c": 0}

        def fake_run(eid: str, ridx: int) -> dict:
            calls[eid] += 1
            if eid == "b" and ridx == 0:
                return {"status": "TIMEOUT", "wall_s": 300.0}
            return {"status": "OK", "wall_s": 5.0}

        hist = apply_phase_c_timeout_early_stop(rots, run_fn=fake_run)
        self.assertEqual(calls["a"], 5)
        self.assertEqual(calls["c"], 5)
        self.assertEqual(calls["b"], 1)
        self.assertEqual(hist["b"][1]["status"], "SKIPPED_AFTER_TIMEOUT")

    def test_balanced_rotations_deterministic_and_balanced(self) -> None:
        r1 = generate_balanced_rotations(self.ENGINES_7, n_rounds=5, campaign_id="c1", deck_id="d1")
        r2 = generate_balanced_rotations(self.ENGINES_7, n_rounds=5, campaign_id="c1", deck_id="d1")
        self.assertEqual(r1, r2)
        for rnd in r1:
            self.assertEqual(sorted(rnd), sorted(self.ENGINES_7))
        # Consecutive rounds do not keep the exact same first engine
        self.assertNotEqual(r1[0][0], r1[1][0])

    def test_e3_large_plan_strictly_bounded_under_8h_per_vm(self) -> None:
        plan = plan_osb4_vm_jobs(
            campaign_id="v04-sky130-large",
            suite_id="sky130-large-v0.4",
            track="large",
            deck_ids=["openram-1k-sram", "sky130-ook-23k-rc", "vga-core-38k-rc"],
            engines=self.ENGINES_8,
        )
        self.assertTrue(plan["within_hard_budget"])
        self.assertEqual(len(plan["mandatory_self_conv_decks"]), 1)  # ceil(0.10 * 3) = 1
        for job in plan["jobs"]:
            self.assertLessEqual(job["worst_case_compute_h"], MAX_VM_COMPUTE_HOURS)
            self.assertLessEqual(job["watchdog_hours"], HARD_VM_WATCHDOG_HOURS)
            self.assertEqual(job["cache_mode"], "s3-rw")
            self.assertIn(job["cache_mode"], VALID_CACHE_MODES)
        self.assertGreater(plan["conditional_self_conv_reserve_cents"], 0)
        self.assertEqual(
            plan["worst_case_total_cents"],
            plan["total_estimated_cents"] + plan["conditional_self_conv_reserve_cents"],
        )
        # Every Large deck has an exclusive single-VM Phase C timed job across ALL 8 engines
        timed_jobs = [j for j in plan["jobs"] if j["phase_role"] == "PHASE_C_TIMED_EXCLUSIVE"]
        self.assertEqual(len(timed_jobs), 3)
        for tj in timed_jobs:
            self.assertEqual(tj["worst_case_compute_h"], 4.0)
            self.assertEqual(len(tj["engines"]), 8)

        # Codex + Carbon E3 co-pack theorem: respects BOTH <= 6.5h compute AND <= vm_a_watchdog_hours - 1.0h!
        self.assertFalse(can_copack_large_default_on_vm_a(2.5, n_engines=8, vm_a_watchdog_hours=5))
        self.assertTrue(can_copack_large_default_on_vm_a(2.5, n_engines=8, vm_a_watchdog_hours=8))
        self.assertFalse(can_copack_large_default_on_vm_a(2.6, n_engines=8, vm_a_watchdog_hours=8))

    def test_core_plan_6_decks_within_budget_and_iam_compliant_launch_args(self) -> None:
        decks = [f"ihp-deck-{i}" for i in range(1, 7)]
        plan = plan_osb4_vm_jobs(
            campaign_id="v04-ihp-core",
            suite_id="ihp-core-v0.4",
            track="core",
            deck_ids=decks,
            engines=self.ENGINES_7,
        )
        self.assertTrue(plan["within_planned_budget"])
        self.assertEqual(len(plan["mandatory_self_conv_decks"]), 1)
        for job in plan["jobs"]:
            self.assertLessEqual(job["worst_case_compute_h"], MAX_VM_COMPUTE_HOURS)
            self.assertLessEqual(job["watchdog_hours"], HARD_VM_WATCHDOG_HOURS)

        args = build_osb4_ec2_launch_args(
            ami="ami-123",
            instance_type="m8a.2xlarge",
            key_name="k",
            subnet="subnet-1",
            security_group="sg-1",
            campaign_id="v04-ihp-core",
            vm_id="v04-ihp-core-01",
            client_token="tok-1",
            suite_id="ihp-core-v0.4",
            watchdog_hours=6,
        )
        joined = " ".join(args)
        self.assertIn('"HttpTokens": "required"', joined)
        self.assertIn('"Encrypted": true', joined)
        self.assertIn('"VolumeSize": 60', joined)

    def test_seeded_10pct_audit_is_deterministic(self) -> None:
        decks = [f"d{i}" for i in range(12)]
        a1 = select_self_conv_audit_decks(decks, campaign_id="camp-x")
        a2 = select_self_conv_audit_decks(list(reversed(decks)), campaign_id="camp-x")
        self.assertEqual(a1, a2)
        self.assertEqual(len(a1), 2)  # ceil(12 * 0.10) = 2


if __name__ == "__main__":
    unittest.main()
