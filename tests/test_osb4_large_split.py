# SPDX-License-Identifier: Apache-2.0
"""Comprehensive unit tests for osb/4 Large Split-Phase VM Driver & Merger (osb/v04_large_split.py)."""
from __future__ import annotations

import copy
import json
import tempfile
import unittest
from pathlib import Path

from osb.aws_run_v04 import generate_balanced_rotations
from osb.static_audit import audit_spice_deck
from osb.v04_large_split import merge_osb4_large_phase_bundles, run_osb4_large_phase_vm
from osb.v04_replay import replay_osb4_from_files
from osb.v04_vm_driver import make_raw_waveform_compare_fn

REPO_ROOT = Path(__file__).resolve().parents[1]
LINEAGE_PATH = REPO_ROOT / "LINEAGE.toml"


class TestOsb4LargeSplit(unittest.TestCase):
    def _write_deck(self, tdir: Path, name: str = "large_sram.sp") -> Path:
        p = tdir / name
        p.write_text(
            "* synthetic Large SKY130 deck\n"
            "Vdd vdd 0 1.8\n"
            "Vin in 0 0.9\n"
            "X1 out in vdd vdd sky130_fd_pr__pfet_01v8 w=1.0 l=0.15\n"
            "X2 out in 0 0 sky130_fd_pr__nfet_01v8 w=0.5 l=0.15\n"
            "C1 out 0 10f\n"
            ".tran 1n 10n\n"
            ".end\n",
            encoding="utf-8",
        )
        return p

    def test_split_4vm_roundtrip_seeded_order_and_byte_identical_replay(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tdir = Path(td)
            deck_p = self._write_deck(tdir)
            roster = ["ngspice-47", "xyce", "ohmic", "sumac"]
            cmp_fn = make_raw_waveform_compare_fn(["out"], v_gate_abs=0.05, expected_stop_s=4e-9)
            base_t = [0.0, 1e-9, 2e-9, 3e-9, 4e-9]
            base_v = [0.0, 0.5, 1.2, 1.8, 1.8]
            walls = {"ngspice-47": 300.0, "xyce": 420.0, "ohmic": 210.0, "sumac": 180.0}
            seen_pc_order: list[str] = []

            def exec_fn(eid: str, phase: str, _ridx: int) -> dict:
                if phase == "RECOMMENDED":
                    seen_pc_order.append(eid)
                off = 0.015 if (eid == "xyce" and phase == "REFERENCE") else 0.001
                return {
                    "status": "OK",
                    "wall_s": walls[eid] + (10.0 if phase == "DEFAULT" else 0.0),
                    "waveform": {"time": base_t, "v(out)": [v + off for v in base_v]},
                }

            dspec = {"deck_id": "sky130-sram-1k", "pdk": "sky130", "deck_path": deck_p}

            ra = run_osb4_large_phase_vm(
                campaign_id="v04-lg", suite_id="sky130-large-v0.4", vm_id="lg01-ref",
                phase_role="PHASE_A_REFERENCE", deck_spec=dspec, roster=roster,
                lineage_path=LINEAGE_PATH, out_path=tdir / "vm_a.json",
                canary_fn=lambda _e: {"passed": True, "droop_v": 0.0},
                exec_fn=exec_fn, compare_fn=cmp_fn, calib_fn=lambda: 68.5,
            )
            self.assertTrue(ra["bundle"]["payload"]["needs_self_conv"])

            ra2 = run_osb4_large_phase_vm(
                campaign_id="v04-lg", suite_id="sky130-large-v0.4", vm_id="lg01-sc",
                phase_role="PHASE_A2_SELFCONV", deck_spec=dspec, roster=roster,
                lineage_path=LINEAGE_PATH, out_path=tdir / "vm_a2.json",
                canary_fn=lambda _e: {"passed": True, "droop_v": 0.0},
                exec_fn=exec_fn, compare_fn=cmp_fn, calib_fn=lambda: 68.5,
                prior_ref_waveforms=ra["waveforms"],
            )
            rb = run_osb4_large_phase_vm(
                campaign_id="v04-lg", suite_id="sky130-large-v0.4", vm_id="lg01-def",
                phase_role="PHASE_B_DEFAULT", deck_spec=dspec, roster=roster,
                lineage_path=LINEAGE_PATH, out_path=tdir / "vm_b.json",
                canary_fn=lambda _e: {"passed": True, "droop_v": 0.0},
                exec_fn=exec_fn, compare_fn=cmp_fn, calib_fn=lambda: 68.5,
                prior_ref_waveforms=ra["waveforms"],
                default_same_as_recommended={"ohmic": True},
            )
            rc = run_osb4_large_phase_vm(
                campaign_id="v04-lg", suite_id="sky130-large-v0.4", vm_id="lg01-timed",
                phase_role="PHASE_C_TIMED_EXCLUSIVE", deck_spec=dspec, roster=roster,
                lineage_path=LINEAGE_PATH, out_path=tdir / "vm_c.json",
                canary_fn=lambda _e: {"passed": True, "droop_v": 0.0},
                exec_fn=exec_fn, compare_fn=cmp_fn, calib_fn=lambda: 68.5,
                prior_ref_waveforms=ra["waveforms"],
            )

            # Verify PHASE_C executed in deterministic seeded randomized order!
            expected_order = generate_balanced_rotations(
                sorted(roster), n_rounds=1, campaign_id="v04-lg", deck_id="sky130-sram-1k"
            )[0]
            self.assertEqual(seen_pc_order, expected_order)
            self.assertEqual(rc["bundle"]["payload"]["execution_order"], expected_order)

            # Missing VM-A2 when triggered MUST FAIL CLOSED
            with self.assertRaisesRegex(ValueError, "PHASE_A2_SELFCONV bundle is missing"):
                merge_osb4_large_phase_bundles(
                    campaign_id="v04-lg", suite_id="sky130-large-v0.4",
                    lineage_path=LINEAGE_PATH, out_dir=tdir / "bad_merge",
                    deck_phase_bundles=[{
                        "PHASE_A_REFERENCE": tdir / "vm_a.json",
                        "PHASE_B_DEFAULT": tdir / "vm_b.json",
                        "PHASE_C_TIMED_EXCLUSIVE": tdir / "vm_c.json",
                    }],
                )

            # Full 4-VM merge passes byte-identical self-replay!
            out_dir = tdir / "merged"
            m = merge_osb4_large_phase_bundles(
                campaign_id="v04-lg", suite_id="sky130-large-v0.4",
                lineage_path=LINEAGE_PATH, out_dir=out_dir,
                deck_phase_bundles=[{
                    "PHASE_A_REFERENCE": tdir / "vm_a.json",
                    "PHASE_A2_SELFCONV": tdir / "vm_a2.json",
                    "PHASE_B_DEFAULT": tdir / "vm_b.json",
                    "PHASE_C_TIMED_EXCLUSIVE": tdir / "vm_c.json",
                }],
            )
            self.assertTrue(m["self_replay_verified"])
            rep = replay_osb4_from_files(out_dir / "replay_inputs.json", lineage_path=LINEAGE_PATH, published_dir=out_dir)
            drow = json.loads(rep["report_json"])["decks"][0]
            self.assertEqual(drow["consensus"]["quorum_tier"], "STRONG_CONSENSUS")
            self.assertTrue(drow["default_rows"]["ohmic"]["deduplicated"])

    def test_sibling_canary_disqualification_clique_pivot_and_all_dedup_skip(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tdir = Path(td)
            deck_p = self._write_deck(tdir)
            # ngspice-47 & neospice share ucb-spice3-c lineage; xyce, ohmic, electronsim(UNSUPPORTED on sky130)
            roster = ["ngspice-47", "neospice", "xyce", "ohmic", "electronsim"]
            cmp_fn = make_raw_waveform_compare_fn(["out"], v_gate_abs=0.05)
            wf_ok = {"time": [0.0, 1.0], "v(out)": [0.0, 1.0]}
            exec_fn = lambda _e, _p, _r: {"status": "OK", "wall_s": 100.0, "waveform": wf_ok}
            dspec = {"deck_id": "d1", "pdk": "sky130", "deck_path": deck_p}

            ra = run_osb4_large_phase_vm(
                campaign_id="c1", suite_id="sky130-large-v0.4", vm_id="vA",
                phase_role="PHASE_A_REFERENCE", deck_spec=dspec, roster=roster,
                lineage_path=LINEAGE_PATH, out_path=tdir / "a.json",
                canary_fn=lambda _e: {"passed": True}, exec_fn=exec_fn, compare_fn=cmp_fn, calib_fn=lambda: 68.0,
            )
            # On VM-C, ngspice-47 (one sibling of ucb-spice3-c) fails Canary -> neospice still survives in ucb-spice3-c!
            # electronsim stays UNSUPPORTED_PDK (NOT overwritten by CANARY_DISQUALIFIED)!
            rc = run_osb4_large_phase_vm(
                campaign_id="c1", suite_id="sky130-large-v0.4", vm_id="vC",
                phase_role="PHASE_C_TIMED_EXCLUSIVE", deck_spec=dspec, roster=roster,
                lineage_path=LINEAGE_PATH, out_path=tdir / "c.json",
                canary_fn=lambda e: {"passed": e not in ("ngspice-47", "electronsim")},
                exec_fn=exec_fn, compare_fn=cmp_fn, calib_fn=lambda: 68.0,
                prior_ref_waveforms=ra["waveforms"],
            )

            # All eligible engines deduplicated -> bb=None PASSES!
            all_dedup = {e: True for e in roster}
            m_dedup = merge_osb4_large_phase_bundles(
                campaign_id="c1", suite_id="sky130-large-v0.4",
                lineage_path=LINEAGE_PATH, out_dir=tdir / "m_all_dedup",
                default_same_as_recommended=all_dedup,
                deck_phase_bundles=[{
                    "PHASE_A_REFERENCE": ra["bundle"],
                    "PHASE_C_TIMED_EXCLUSIVE": rc["bundle"],
                }],
            )
            drow = json.loads(m_dedup["verified_replay"]["report_json"])["decks"][0]
            self.assertEqual(drow["consensus"]["quorum_tier"], "STRONG_CONSENSUS")
            self.assertEqual(drow["phase_c_scored"]["rows"]["ngspice-47"]["verdict"], "CANARY_DISQUALIFIED")
            self.assertEqual(drow["phase_c_scored"]["rows"]["neospice"]["verdict"], "PASS")
            self.assertEqual(drow["phase_c_scored"]["rows"]["electronsim"]["verdict"], "UNSUPPORTED_PDK")

            # Partial dedup with bb=None MUST FAIL CLOSED!
            with self.assertRaisesRegex(ValueError, "omitted PHASE_B_DEFAULT"):
                merge_osb4_large_phase_bundles(
                    campaign_id="c1", suite_id="sky130-large-v0.4",
                    lineage_path=LINEAGE_PATH, out_dir=tdir / "m_part_dedup",
                    default_same_as_recommended={"ohmic": True},
                    deck_phase_bundles=[{
                        "PHASE_A_REFERENCE": ra["bundle"],
                        "PHASE_C_TIMED_EXCLUSIVE": rc["bundle"],
                    }],
                )

    def test_cross_vm_tamper_and_frozen_v03_guards(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tdir = Path(td)
            deck_p = self._write_deck(tdir)
            roster = ["ngspice-47", "xyce", "ohmic"]
            cmp_fn = make_raw_waveform_compare_fn(["out"], v_gate_abs=0.05)
            wf = {"time": [0.0, 1.0], "v(out)": [0.0, 1.0]}
            exec_fn = lambda _e, _p, _r: {"status": "OK", "wall_s": 50.0, "waveform": wf}
            dspec = {"deck_id": "d1", "pdk": "sky130", "deck_path": deck_p}

            # Frozen v0.3 strictly refused on driver & merger!
            with self.assertRaisesRegex(ValueError, "forbidden"):
                run_osb4_large_phase_vm(
                    campaign_id="c1", suite_id="sky130-core-v0.3", vm_id="vA",
                    phase_role="PHASE_A_REFERENCE", deck_spec=dspec, roster=roster,
                    lineage_path=LINEAGE_PATH, out_path=tdir / "bad_v03.json",
                    canary_fn=lambda _e: {"passed": True}, exec_fn=exec_fn, compare_fn=cmp_fn, calib_fn=lambda: 68.0,
                )

            ra = run_osb4_large_phase_vm(
                campaign_id="c1", suite_id="sky130-large-v0.4", vm_id="vA",
                phase_role="PHASE_A_REFERENCE", deck_spec=dspec, roster=roster,
                lineage_path=LINEAGE_PATH, out_path=tdir / "a.json",
                canary_fn=lambda _e: {"passed": True}, exec_fn=exec_fn, compare_fn=cmp_fn, calib_fn=lambda: 68.0,
            )
            rb = run_osb4_large_phase_vm(
                campaign_id="c1", suite_id="sky130-large-v0.4", vm_id="vB",
                phase_role="PHASE_B_DEFAULT", deck_spec=dspec, roster=roster,
                lineage_path=LINEAGE_PATH, out_path=tdir / "b.json",
                canary_fn=lambda _e: {"passed": True}, exec_fn=exec_fn, compare_fn=cmp_fn, calib_fn=lambda: 68.0,
                prior_ref_waveforms=ra["waveforms"],
            )
            rc = run_osb4_large_phase_vm(
                campaign_id="c1", suite_id="sky130-large-v0.4", vm_id="vC",
                phase_role="PHASE_C_TIMED_EXCLUSIVE", deck_spec=dspec, roster=roster,
                lineage_path=LINEAGE_PATH, out_path=tdir / "c.json",
                canary_fn=lambda _e: {"passed": True}, exec_fn=exec_fn, compare_fn=cmp_fn, calib_fn=lambda: 68.0,
                prior_ref_waveforms=ra["waveforms"],
            )

            # 1) Slot-swapped phase_role MUST FAIL!
            with self.assertRaisesRegex(ValueError, "phase_role slot mismatch"):
                merge_osb4_large_phase_bundles(
                    campaign_id="c1", suite_id="sky130-large-v0.4",
                    lineage_path=LINEAGE_PATH, out_dir=tdir / "m1",
                    deck_phase_bundles=[{
                        "PHASE_A_REFERENCE": ra["bundle"],
                        "PHASE_B_DEFAULT": rc["bundle"],  # swapped!
                        "PHASE_C_TIMED_EXCLUSIVE": rb["bundle"],
                    }],
                )

            # 2) campaign_id mismatch MUST FAIL!
            bad_camp = copy.deepcopy(rc["bundle"])
            bad_camp["campaign_id"] = "other-campaign"
            with self.assertRaisesRegex(ValueError, "campaign_id mismatch"):
                merge_osb4_large_phase_bundles(
                    campaign_id="c1", suite_id="sky130-large-v0.4",
                    lineage_path=LINEAGE_PATH, out_dir=tdir / "m2",
                    deck_phase_bundles=[{
                        "PHASE_A_REFERENCE": ra["bundle"],
                        "PHASE_B_DEFAULT": rb["bundle"],
                        "PHASE_C_TIMED_EXCLUSIVE": bad_camp,
                    }],
                )

            # 3) Forged prior_ref_waveforms_sha256 MUST FAIL!
            bad_wf = copy.deepcopy(rc["bundle"])
            bad_wf["payload"]["prior_ref_waveforms_sha256"]["aggregate"] = "f" * 64
            with self.assertRaisesRegex(ValueError, "prior_ref_waveforms_sha256 mismatch"):
                merge_osb4_large_phase_bundles(
                    campaign_id="c1", suite_id="sky130-large-v0.4",
                    lineage_path=LINEAGE_PATH, out_dir=tdir / "m3",
                    deck_phase_bundles=[{
                        "PHASE_A_REFERENCE": ra["bundle"],
                        "PHASE_B_DEFAULT": rb["bundle"],
                        "PHASE_C_TIMED_EXCLUSIVE": bad_wf,
                    }],
                )

            # 4) Smuggling a CORE deck into quarantined_static_audits MUST FAIL!
            core_rec = audit_spice_deck(deck_p, pdk="sky130", deck_id="smuggled-core")
            with self.assertRaisesRegex(ValueError, "non-quarantined disposition"):
                merge_osb4_large_phase_bundles(
                    campaign_id="c1", suite_id="sky130-large-v0.4",
                    lineage_path=LINEAGE_PATH, out_dir=tdir / "m4",
                    quarantined_static_audits=[core_rec],
                    deck_phase_bundles=[{
                        "PHASE_A_REFERENCE": ra["bundle"],
                        "PHASE_B_DEFAULT": rb["bundle"],
                        "PHASE_C_TIMED_EXCLUSIVE": rc["bundle"],
                    }],
                )

            # 5) Canary audit vs gate mismatch MUST FAIL!
            bad_can = copy.deepcopy(rc["bundle"])
            bad_can["canary_audit"]["xyce"]["passed"] = False
            with self.assertRaisesRegex(ValueError, "canary_audit vs canary_gate_statuses mismatch"):
                merge_osb4_large_phase_bundles(
                    campaign_id="c1", suite_id="sky130-large-v0.4",
                    lineage_path=LINEAGE_PATH, out_dir=tdir / "m5",
                    deck_phase_bundles=[{
                        "PHASE_A_REFERENCE": ra["bundle"],
                        "PHASE_B_DEFAULT": rb["bundle"],
                        "PHASE_C_TIMED_EXCLUSIVE": bad_can,
                    }],
                )

            # 6) Forged max_q_vs_consensus with missing q_vs_ref_engines MUST FAIL CLOSED!
            bad_q = copy.deepcopy(rc["bundle"])
            bad_q["payload"]["phase_c_runs"]["ohmic"]["q_vs_ref_engines"] = None
            bad_q["payload"]["phase_c_runs"]["ohmic"]["max_q_vs_consensus"] = 0.0
            with self.assertRaisesRegex(ValueError, "missing q_vs_ref_engines"):
                merge_osb4_large_phase_bundles(
                    campaign_id="c1", suite_id="sky130-large-v0.4",
                    lineage_path=LINEAGE_PATH, out_dir=tdir / "m6",
                    deck_phase_bundles=[{
                        "PHASE_A_REFERENCE": ra["bundle"],
                        "PHASE_B_DEFAULT": rb["bundle"],
                        "PHASE_C_TIMED_EXCLUSIVE": bad_q,
                    }],
                )

            # 7) Tampered empty converged_engines CANNOT bypass mandatory PHASE_A2_SELFCONV!
            bad_a_empty = copy.deepcopy(ra["bundle"])
            bad_a_empty["payload"]["mandatory_self_conv"] = True
            bad_a_empty["payload"]["converged_engines"] = []
            with self.assertRaisesRegex(ValueError, "PHASE_A2_SELFCONV bundle is missing"):
                merge_osb4_large_phase_bundles(
                    campaign_id="c1", suite_id="sky130-large-v0.4",
                    lineage_path=LINEAGE_PATH, out_dir=tdir / "m7",
                    deck_phase_bundles=[{
                        "PHASE_A_REFERENCE": bad_a_empty,
                        "PHASE_B_DEFAULT": rb["bundle"],
                        "PHASE_C_TIMED_EXCLUSIVE": rc["bundle"],
                    }],
                )

            # 8) audit_version mismatch, duplicate vm_id, execution_order tamper, in-VM Large retry, & merger frozen v0.3 ALL FAIL!
            bad_av = copy.deepcopy(rc["bundle"])
            bad_av["static_audit"]["audit_version"] = "legacy/0"
            with self.assertRaisesRegex(ValueError, "audit_version mismatch"):
                merge_osb4_large_phase_bundles(
                    campaign_id="c1", suite_id="sky130-large-v0.4",
                    lineage_path=LINEAGE_PATH, out_dir=tdir / "m8",
                    deck_phase_bundles=[{
                        "PHASE_A_REFERENCE": ra["bundle"],
                        "PHASE_B_DEFAULT": rb["bundle"],
                        "PHASE_C_TIMED_EXCLUSIVE": bad_av,
                    }],
                )

            bad_vid = copy.deepcopy(rc["bundle"])
            bad_vid["vm_id"] = ra["bundle"]["vm_id"]
            with self.assertRaisesRegex(ValueError, "duplicate vm_id"):
                merge_osb4_large_phase_bundles(
                    campaign_id="c1", suite_id="sky130-large-v0.4",
                    lineage_path=LINEAGE_PATH, out_dir=tdir / "m9",
                    deck_phase_bundles=[{
                        "PHASE_A_REFERENCE": ra["bundle"],
                        "PHASE_B_DEFAULT": rb["bundle"],
                        "PHASE_C_TIMED_EXCLUSIVE": bad_vid,
                    }],
                )

            bad_ord = copy.deepcopy(rc["bundle"])
            bad_ord["payload"]["execution_order"] = list(reversed(bad_ord["payload"]["execution_order"]))
            with self.assertRaisesRegex(ValueError, "execution_order mismatch"):
                merge_osb4_large_phase_bundles(
                    campaign_id="c1", suite_id="sky130-large-v0.4",
                    lineage_path=LINEAGE_PATH, out_dir=tdir / "m10",
                    deck_phase_bundles=[{
                        "PHASE_A_REFERENCE": ra["bundle"],
                        "PHASE_B_DEFAULT": rb["bundle"],
                        "PHASE_C_TIMED_EXCLUSIVE": bad_ord,
                    }],
                )

            with self.assertRaisesRegex(ValueError, "forbids in-VM retry"):
                run_osb4_large_phase_vm(
                    campaign_id="c1", suite_id="sky130-large-v0.4", vm_id="vC2",
                    phase_role="PHASE_C_TIMED_EXCLUSIVE", deck_spec=dspec, roster=roster,
                    lineage_path=LINEAGE_PATH, out_path=tdir / "c2.json",
                    canary_fn=lambda _e: {"passed": True}, exec_fn=exec_fn, compare_fn=cmp_fn, calib_fn=lambda: 68.0,
                    prior_ref_waveforms=ra["waveforms"], max_calib_retries=1,
                )

            # 9) Multi-retry calib_blocks (>1) in Large PHASE_C MUST FAIL CLOSED during merge!
            bad_cb = copy.deepcopy(rc["bundle"])
            bad_cb["payload"]["calib_blocks"] = [
                {"attempt": 1, "before": 68.0, "after": 85.0, "drift_frac": 0.25, "accepted": False},
                {"attempt": 2, "before": 68.0, "after": 68.1, "drift_frac": 0.00147, "accepted": True},
            ]
            with self.assertRaisesRegex(ValueError, "exactly 1 calib_blocks"):
                merge_osb4_large_phase_bundles(
                    campaign_id="c1", suite_id="sky130-large-v0.4",
                    lineage_path=LINEAGE_PATH, out_dir=tdir / "m_cb",
                    deck_phase_bundles=[{
                        "PHASE_A_REFERENCE": ra["bundle"],
                        "PHASE_B_DEFAULT": rb["bundle"],
                        "PHASE_C_TIMED_EXCLUSIVE": bad_cb,
                    }],
                )

            # 10) String "false" in default_same_as_recommended MUST FAIL strict bool check!
            bad_bool = copy.deepcopy(rb["bundle"])
            bad_bool["payload"]["default_same_as_recommended"] = {"ohmic": "false"}
            with self.assertRaisesRegex(ValueError, "strict bool"):
                merge_osb4_large_phase_bundles(
                    campaign_id="c1", suite_id="sky130-large-v0.4",
                    lineage_path=LINEAGE_PATH, out_dir=tdir / "m_bool",
                    deck_phase_bundles=[{
                        "PHASE_A_REFERENCE": ra["bundle"],
                        "PHASE_B_DEFAULT": bad_bool,
                        "PHASE_C_TIMED_EXCLUSIVE": rc["bundle"],
                    }],
                )

            with self.assertRaisesRegex(ValueError, "forbidden"):
                merge_osb4_large_phase_bundles(
                    campaign_id="c1", suite_id="sky130-core-v0.3",
                    lineage_path=LINEAGE_PATH, out_dir=tdir / "m_v03",
                    deck_phase_bundles=[{
                        "PHASE_A_REFERENCE": ra["bundle"],
                        "PHASE_B_DEFAULT": rb["bundle"],
                        "PHASE_C_TIMED_EXCLUSIVE": rc["bundle"],
                    }],
                )

    def test_true_winning_clique_pivot_on_cross_vm_canary_disqualification(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tdir = Path(td)
            deck_p = self._write_deck(tdir)
            # 6 distinct lineages: clique1 = {ngspice-47, xyce, ohmic, neospice(ucb)} -> {ngspice, xyce, ohmic} (v=1.0),
            # clique2 = {sumac, sansho, zams} (v=1.04).
            # Initially both cliques have 3 lineages; on VM-C ngspice-47 & xyce fail Canary ->
            # surviving clique2 {sumac, sansho, zams} (3 lineages > 1 dissenter ohmic) pivots to STRONG_CONSENSUS!
            roster = ["ngspice-47", "xyce", "ohmic", "sumac", "sansho", "zams"]
            cmp_fn = make_raw_waveform_compare_fn(["out"], v_gate_abs=0.05)
            wf_c1 = {"time": [0.0, 1.0], "v(out)": [0.0, 1.00]}
            wf_c2 = {"time": [0.0, 1.0], "v(out)": [0.0, 1.04]}

            def exec_fn(eid: str, _phase: str, _ridx: int) -> dict:
                wf = wf_c2 if eid in ("sumac", "sansho", "zams") else wf_c1
                return {"status": "OK", "wall_s": 50.0, "waveform": wf}

            dspec = {"deck_id": "d_pivot", "pdk": "sky130", "deck_path": deck_p}
            ra = run_osb4_large_phase_vm(
                campaign_id="c_piv", suite_id="sky130-large-v0.4", vm_id="vA",
                phase_role="PHASE_A_REFERENCE", deck_spec=dspec, roster=roster,
                lineage_path=LINEAGE_PATH, out_path=tdir / "a.json",
                canary_fn=lambda _e: {"passed": True}, exec_fn=exec_fn, compare_fn=cmp_fn, calib_fn=lambda: 68.0,
            )
            ra2 = run_osb4_large_phase_vm(
                campaign_id="c_piv", suite_id="sky130-large-v0.4", vm_id="vA2",
                phase_role="PHASE_A2_SELFCONV", deck_spec=dspec, roster=roster,
                lineage_path=LINEAGE_PATH, out_path=tdir / "a2.json",
                canary_fn=lambda _e: {"passed": True}, exec_fn=exec_fn, compare_fn=cmp_fn, calib_fn=lambda: 68.0,
                prior_ref_waveforms=ra["waveforms"],
            )
            rb = run_osb4_large_phase_vm(
                campaign_id="c_piv", suite_id="sky130-large-v0.4", vm_id="vB",
                phase_role="PHASE_B_DEFAULT", deck_spec=dspec, roster=roster,
                lineage_path=LINEAGE_PATH, out_path=tdir / "b.json",
                canary_fn=lambda _e: {"passed": True}, exec_fn=exec_fn, compare_fn=cmp_fn, calib_fn=lambda: 68.0,
                prior_ref_waveforms=ra["waveforms"],
            )
            # Disqualify ngspice-47 & xyce on VM-C -> clique1 loses majority, clique2 {sumac, sansho} becomes consensus!
            rc = run_osb4_large_phase_vm(
                campaign_id="c_piv", suite_id="sky130-large-v0.4", vm_id="vC",
                phase_role="PHASE_C_TIMED_EXCLUSIVE", deck_spec=dspec, roster=roster,
                lineage_path=LINEAGE_PATH, out_path=tdir / "c.json",
                canary_fn=lambda e: {"passed": e not in ("ngspice-47", "xyce")},
                exec_fn=exec_fn, compare_fn=cmp_fn, calib_fn=lambda: 68.0,
                prior_ref_waveforms=ra["waveforms"],
            )
            m = merge_osb4_large_phase_bundles(
                campaign_id="c_piv", suite_id="sky130-large-v0.4",
                lineage_path=LINEAGE_PATH, out_dir=tdir / "m_piv",
                deck_phase_bundles=[{
                    "PHASE_A_REFERENCE": ra["bundle"],
                    "PHASE_A2_SELFCONV": ra2["bundle"],
                    "PHASE_B_DEFAULT": rb["bundle"],
                    "PHASE_C_TIMED_EXCLUSIVE": rc["bundle"],
                }],
            )
            drow = json.loads(m["verified_replay"]["report_json"])["decks"][0]
            self.assertEqual(drow["consensus"]["quorum_tier"], "STRONG_CONSENSUS")
            self.assertEqual(sorted(drow["consensus"]["consensus_lineages"]), ["sansho", "sumac", "zams"])
            self.assertEqual(drow["phase_c_scored"]["rows"]["sumac"]["verdict"], "PASS")
            self.assertEqual(drow["phase_c_scored"]["rows"]["sansho"]["verdict"], "PASS")
            self.assertEqual(drow["phase_c_scored"]["rows"]["zams"]["verdict"], "PASS")
            self.assertEqual(drow["phase_c_scored"]["rows"]["ngspice-47"]["verdict"], "CANARY_DISQUALIFIED")


if __name__ == "__main__":
    unittest.main()
