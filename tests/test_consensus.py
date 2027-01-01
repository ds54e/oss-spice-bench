# SPDX-License-Identifier: Apache-2.0
"""Destructive & stress unit tests for osb/4 Equal-Simulator Peer Consensus Engine."""
from __future__ import annotations

from itertools import combinations
from pathlib import Path
import unittest

from osb.consensus import (
    evaluate_osb4_consensus,
    load_lineage_registry,
    score_phase_c_against_consensus,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
LINEAGE_PATH = REPO_ROOT / "LINEAGE.toml"


class TestOsb4Consensus(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.reg, cls.reg_sha = load_lineage_registry(LINEAGE_PATH)

    def test_lineage_registry_factual_accuracy(self) -> None:
        self.assertEqual(self.reg["schema_version"], "osb/4")
        self.assertEqual(len(self.reg_sha), 64)
        self.assertEqual(
            self.reg["engines"]["ngspice-47"]["solver_lineage"],
            self.reg["engines"]["neospice"]["solver_lineage"],
        )
        self.assertNotEqual(
            self.reg["engines"]["ohmic"]["solver_lineage"],
            self.reg["engines"]["zams"]["solver_lineage"],
        )
        # Factual model_backends check: Zams SKY130 discloses shared UCB BSIM4 4.8.3 C ancestry
        self.assertEqual(
            self.reg["engines"]["zams"]["model_backends"]["sky130"],
            self.reg["engines"]["ngspice-47"]["model_backends"]["sky130"],
        )
        # sumac / sansho must NOT falsely claim unverified IHP SG13G2 support
        self.assertNotIn("ihp-sg13g2", self.reg["engines"]["sumac"]["model_backends"])
        self.assertNotIn("ihp-sg13g2", self.reg["engines"]["sansho"]["model_backends"])

    def test_phase_c_pass_threshold_is_1_0_and_q_recomputed_from_per_lineage(self) -> None:
        # Contestant with q=0.55 (> 0.20 oracle threshold, <= 1.0 accuracy gate) MUST get PASS!
        cons = evaluate_osb4_consensus(
            deck_id="gate_1_0",
            pdk="sky130",
            lineage_registry=self.reg,
            engine_runs={
                "ngspice-47": {"ref_status": "OK", "ref_wall_s": 20.0},
                "xyce": {"ref_status": "OK", "ref_wall_s": 30.0},
                "ohmic": {"ref_status": "OK", "ref_wall_s": 10.0},
                "sumac": {"ref_status": "OK", "ref_wall_s": 8.0},
            },
            pairwise_q={
                ("ngspice-47", "xyce"): 0.04,
                ("ngspice-47", "ohmic"): 0.03,
                ("ngspice-47", "sumac"): 0.05,
                ("xyce", "ohmic"): 0.05,
                ("xyce", "sumac"): 0.06,
                ("ohmic", "sumac"): 0.03,
            },
        )
        scored = score_phase_c_against_consensus(
            cons,
            self.reg,
            {
                "ngspice-47": {"status": "OK", "wall_s": 20.0, "max_q_vs_consensus": 0.10},
                "xyce": {"status": "OK", "wall_s": 30.0, "max_q_vs_consensus": 0.55},
                "ohmic": {
                    "status": "OK",
                    "wall_s": 10.0,
                    "q_vs_consensus_lineages": {
                        "ohmic": 0.0,
                        "sandia-xyce": 0.80,
                        "sumac": 1.25,  # > 1.0 -> recomputed worst-case = 1.25 -> WRONG_ANSWER!
                        "ucb-spice3-c": 0.10,
                    },
                },
                "sumac": {"status": "OK", "wall_s": 8.0, "max_q_vs_consensus": 0.45},
            },
            roster=["ngspice-47", "xyce", "ohmic", "sumac", "zams"],
        )
        self.assertEqual(scored["rows"]["xyce"]["verdict"], "PASS")
        self.assertEqual(scored["rows"]["sumac"]["verdict"], "PASS")
        self.assertEqual(scored["rows"]["ohmic"]["verdict"], "WRONG_ANSWER")
        self.assertAlmostEqual(scored["rows"]["ohmic"]["max_q_vs_consensus"], 1.25)
        # Omitted roster engine stays in Coverage denominator as NOT_RUN!
        self.assertEqual(scored["rows"]["zams"]["verdict"], "NOT_RUN")

    def test_self_conv_missing_fails_closed_when_required(self) -> None:
        # Pairwise disagreement (> 0.20) triggers self_conv_required=True; missing self_conv_q MUST NOT vote!
        cons = evaluate_osb4_consensus(
            deck_id="missing_selfconv",
            pdk="sky130",
            lineage_registry=self.reg,
            engine_runs={
                "ngspice-47": {"ref_status": "OK", "ref_wall_s": 10.0},
                "xyce": {"ref_status": "OK", "ref_wall_s": 12.0},
                "ohmic": {"ref_status": "OK", "ref_wall_s": 8.0},
                "zams": {"ref_status": "OK", "ref_wall_s": 7.0},
            },
            pairwise_q={
                ("ngspice-47", "xyce"): 0.02,
                ("ngspice-47", "ohmic"): 0.03,
                ("xyce", "ohmic"): 0.02,
                ("ngspice-47", "zams"): 0.40,
                ("xyce", "zams"): 0.41,
                ("ohmic", "zams"): 0.42,
            },
        )
        self.assertTrue(cons["self_conv_required"])
        self.assertEqual(cons["quorum_tier"], "NO_CONVERGENCE")
        for eid in ("ngspice-47", "xyce", "ohmic", "zams"):
            self.assertEqual(cons["engine_dispositions"][eid]["voting_status"], "SELF_CONV_MISSING")

    def test_irreversible_disqualification_and_missing_pdk_fail_closed(self) -> None:
        # Attempting to pass gate_status="ELIGIBLE" in Phase C MUST NOT override CANARY_DISQUALIFIED!
        # Also electronsim on sky130 (missing PDK in LINEAGE.toml) MUST become UNSUPPORTED_PDK!
        cons = evaluate_osb4_consensus(
            deck_id="irrev_disq",
            pdk="sky130",
            lineage_registry=self.reg,
            engine_runs={
                "ngspice-47": {"gate_status": "CANARY_DISQUALIFIED", "ref_status": "OK", "ref_wall_s": 10.0},
                "electronsim": {"ref_status": "OK", "ref_wall_s": 9.0},
                "xyce": {"ref_status": "OK", "ref_wall_s": 15.0},
                "ohmic": {"ref_status": "OK", "ref_wall_s": 6.0},
                "sumac": {"ref_status": "OK", "ref_wall_s": 5.0},
            },
            pairwise_q={
                ("xyce", "ohmic"): 0.02,
                ("xyce", "sumac"): 0.03,
                ("ohmic", "sumac"): 0.02,
            },
        )
        self.assertEqual(cons["engine_dispositions"]["electronsim"]["voting_status"], "UNSUPPORTED_PDK")
        self.assertEqual(cons["quorum_tier"], "STRONG_CONSENSUS")
        scored = score_phase_c_against_consensus(
            cons,
            self.reg,
            {
                "ngspice-47": {"gate_status": "ELIGIBLE", "status": "OK", "wall_s": 10.0, "max_q_vs_consensus": 0.01},
                "electronsim": {"status": "OK", "wall_s": 9.0, "max_q_vs_consensus": 0.01},
                "xyce": {"status": "OK", "wall_s": 15.0, "max_q_vs_consensus": 0.02},
                "ohmic": {"status": "OK", "wall_s": 6.0, "max_q_vs_consensus": 0.02},
                "sumac": {"status": "OK", "wall_s": 5.0, "max_q_vs_consensus": 0.02},
                # Engine absent from consensus round cannot sneak in as PASS!
                "zams": {"status": "OK", "wall_s": 4.0, "max_q_vs_consensus": 0.01},
            },
        )
        self.assertEqual(scored["rows"]["ngspice-47"]["verdict"], "CANARY_DISQUALIFIED")
        self.assertEqual(scored["rows"]["electronsim"]["verdict"], "UNSUPPORTED_PDK")
        self.assertEqual(scored["rows"]["zams"]["verdict"], "UNVERIFIED_CONSENSUS_ABSENT")

        # Forged status="PASS_PROVISIONAL" in Phase C input MUST raise ValueError!
        with self.assertRaises(ValueError):
            score_phase_c_against_consensus(
                cons,
                self.reg,
                {"xyce": {"status": "PASS_PROVISIONAL", "wall_s": 15.0, "max_q_vs_consensus": 0.01}},
            )

    def test_nan_bool_asymmetric_and_missing_pairwise_q_rejected(self) -> None:
        base = {
            "xyce": {"ref_status": "OK", "ref_wall_s": 10.0},
            "ohmic": {"ref_status": "OK", "ref_wall_s": 8.0},
        }
        for bad_q in (float("nan"), float("inf"), -0.1, True):
            with self.assertRaises(ValueError):
                evaluate_osb4_consensus(
                    deck_id="bad_q", pdk="sky130", lineage_registry=self.reg,
                    engine_runs=base, pairwise_q={("xyce", "ohmic"): bad_q},  # type: ignore[dict-item]
                )
        # Missing pairwise_q for converged pair must fail closed
        with self.assertRaises(ValueError):
            evaluate_osb4_consensus(
                deck_id="miss_q", pdk="sky130", lineage_registry=self.reg, engine_runs=base, pairwise_q={}
            )
        # Asymmetric pairwise_q must fail closed
        with self.assertRaises(ValueError):
            evaluate_osb4_consensus(
                deck_id="asym_q",
                pdk="sky130",
                lineage_registry=self.reg,
                engine_runs=base,
                pairwise_q={("xyce", "ohmic"): 0.01, ("ohmic", "xyce"): 0.10},
            )

    def test_openram_arcadia_and_sibling_tiebreak_with_sha_collapse(self) -> None:
        # 1) openram provisional + Xyce np8 external lolo_support=2
        cons = evaluate_osb4_consensus(
            deck_id="openram-1k-sram",
            pdk="sky130",
            lineage_registry=self.reg,
            engine_runs={
                "ngspice-47": {"ref_status": "TIMEOUT", "ref_wall_s": 1800.0},
                "xyce": {"ref_status": "TIMEOUT", "ref_wall_s": 1800.0},
                "ohmic": {"ref_status": "OK", "ref_wall_s": 1463.0},
                "sumac": {"ref_status": "OK", "ref_wall_s": 900.0},
            },
            pairwise_q={("ohmic", "sumac"): 0.04},
        )
        self.assertEqual(cons["quorum_tier"], "PROVISIONAL_CONSENSUS")
        scored = score_phase_c_against_consensus(
            cons,
            self.reg,
            {
                "ngspice-47": {"status": "TIMEOUT", "wall_s": 1800.0},
                "xyce": {"status": "OK", "wall_s": 400.0, "max_q_vs_consensus": 0.05},
                "ohmic": {"status": "OK", "wall_s": 1400.0, "max_q_vs_consensus": 0.02},
                "sumac": {"status": "OK", "wall_s": 880.0, "max_q_vs_consensus": 0.03},
            },
        )
        self.assertEqual(scored["rows"]["xyce"]["verdict"], "PASS_PROVISIONAL")
        self.assertEqual(scored["rows"]["xyce"]["lolo_support"], 2)
        self.assertEqual(scored["rows"]["ohmic"]["lolo_support"], 1)

        # 2) Identical model_binary_sha256 across differently named backends collapses to shared_model=True!
        same_sha = "f" * 64
        cons_sha = evaluate_osb4_consensus(
            deck_id="same_sha_collapse",
            pdk="ihp-sg13g2",
            lineage_registry=self.reg,
            engine_runs={
                "ngspice-47": {"ref_status": "OK", "ref_wall_s": 20.0, "model_binary_sha256": same_sha},
                "ohmic": {"ref_status": "OK", "ref_wall_s": 5.0, "model_binary_sha256": same_sha},
                "zams": {"ref_status": "OK", "ref_wall_s": 8.0, "model_binary_sha256": same_sha},
            },
            pairwise_q={
                ("ngspice-47", "ohmic"): 0.02,
                ("ngspice-47", "zams"): 0.02,
                ("ohmic", "zams"): 0.02,
            },
        )
        self.assertTrue(cons_sha["shared_model"])
        self.assertEqual(cons_sha["consensus_model_backend_count"], 1)

        # 3) Sibling tiebreak (ngspice 0.15 <= 0.20 vs neospice 0.35 > 0.20)
        cons_tb = evaluate_osb4_consensus(
            deck_id="sibling_tiebreak",
            pdk="sky130",
            lineage_registry=self.reg,
            engine_runs={
                "ngspice-47": {"ref_status": "OK", "ref_wall_s": 20.0, "self_conv_q": 0.15},
                "neospice": {"ref_status": "OK", "ref_wall_s": 22.0, "self_conv_q": 0.35},
                "xyce": {"ref_status": "OK", "ref_wall_s": 30.0, "self_conv_q": 0.10},
                "ohmic": {"ref_status": "OK", "ref_wall_s": 10.0, "self_conv_q": 0.08},
            },
            pairwise_q={
                ("ngspice-47", "neospice"): 0.40,
                ("ngspice-47", "xyce"): 0.04,
                ("ngspice-47", "ohmic"): 0.03,
                ("xyce", "ohmic"): 0.05,
                ("neospice", "xyce"): 0.42,
                ("neospice", "ohmic"): 0.41,
            },
        )
        self.assertEqual(cons_tb["quorum_tier"], "STRONG_CONSENSUS")
        self.assertEqual(cons_tb["lineage_audit"]["ucb-spice3-c"]["status"], "VOTED_AFTER_SIBLING_TIEBREAK")
        self.assertEqual(cons_tb["lolo_audit"]["sandia-xyce"]["quorum_without_lineage"], "PROVISIONAL_CONSENSUS")
        self.assertEqual(cons_tb["lolo_audit"]["sandia-xyce"]["consensus_lineages_without"], ["ohmic", "ucb-spice3-c"])

        # 4) Exact q == 0.0 sibling agreement MUST NOT trigger falsy-zero LINEAGE_SPLIT!
        cons_zero = evaluate_osb4_consensus(
            deck_id="sibling_exact_zero",
            pdk="sky130",
            lineage_registry=self.reg,
            engine_runs={
                "ngspice-47": {"ref_status": "OK", "ref_wall_s": 20.0},
                "neospice": {"ref_status": "OK", "ref_wall_s": 21.0},
                "xyce": {"ref_status": "OK", "ref_wall_s": 30.0},
                "ohmic": {"ref_status": "OK", "ref_wall_s": 10.0},
            },
            pairwise_q={
                ("ngspice-47", "neospice"): 0.0,
                ("ngspice-47", "xyce"): 0.02,
                ("ngspice-47", "ohmic"): 0.01,
                ("neospice", "xyce"): 0.02,
                ("neospice", "ohmic"): 0.01,
                ("xyce", "ohmic"): 0.02,
            },
        )
        self.assertEqual(cons_zero["lineage_audit"]["ucb-spice3-c"]["status"], "VOTED")
        self.assertEqual(cons_zero["quorum_tier"], "STRONG_CONSENSUS")

        # 5) Spoofed run.model_backend MUST NOT bypass LINEAGE.toml UNSUPPORTED_PDK!
        cons_spoof = evaluate_osb4_consensus(
            deck_id="spoof_pdk",
            pdk="ihp-sg13g2",
            lineage_registry=self.reg,
            engine_runs={
                "neospice": {"ref_status": "OK", "ref_wall_s": 10.0, "model_backend": "fake-osdi"},
                "ngspice-47": {"ref_status": "OK", "ref_wall_s": 12.0},
                "ohmic": {"ref_status": "OK", "ref_wall_s": 5.0},
            },
            pairwise_q={("ngspice-47", "ohmic"): 0.02},
        )
        self.assertEqual(cons_spoof["engine_dispositions"]["neospice"]["voting_status"], "UNSUPPORTED_PDK")

    def test_bruteforce_clique_oracle_and_input_order_invariance(self) -> None:
        # 3v3 split (6 lineages) -> CONTESTED_ORACLE (neither clique has strict majority > 50%!)
        eids = ["ngspice-47", "xyce", "ohmic", "sumac", "sansho", "zams"]
        runs = {e: {"ref_status": "OK", "ref_wall_s": 10.0, "self_conv_q": 0.05} for e in eids}
        g1 = {"ngspice-47", "xyce", "ohmic"}
        pq = {}
        for a, b in combinations(eids, 2):
            same = (a in g1) == (b in g1)
            pq[(a, b)] = 0.02 if same else 0.60
        cons1 = evaluate_osb4_consensus(
            deck_id="split_3v3", pdk="sky130", lineage_registry=self.reg, engine_runs=runs, pairwise_q=pq
        )
        # Reversed insertion order must yield identical result
        runs_rev = {e: runs[e] for e in reversed(eids)}
        pq_rev = {(b, a): v for (a, b), v in reversed(list(pq.items()))}
        cons2 = evaluate_osb4_consensus(
            deck_id="split_3v3", pdk="sky130", lineage_registry=self.reg, engine_runs=runs_rev, pairwise_q=pq_rev
        )
        self.assertEqual(cons1["quorum_tier"], "CONTESTED_ORACLE")
        self.assertEqual(cons1, cons2)


if __name__ == "__main__":
    unittest.main()
