"""End-to-end mocked integration tests for v02_runner.py (8-vCPU single track, per-engine Step-0, ABBA, NOISY retry)."""
# SPDX-License-Identifier: Apache-2.0
from pathlib import Path
import tempfile
import unittest

import host_runner as hr
from test_fetch import fixture
import v02_runner as v2r
import verify


def _sine_plot(offset=0.0, stop=1.0):
    t = [stop * i / 100.0 for i in range(101)]
    return {"time": t, "v(x)": [0.9 + offset + 0.5 * (i / 100.0) for i in range(101)]}


def _step0_plot(deck_text):
    if "High-Z Charge-Hold Canary" in deck_text:
        return {"time": [0.0, 1e-3], "v(hold)": [1.8, 1.799]}
    if ".dc " in deck_text:
        grid = [i * 0.18 for i in range(11)] * 11
        return {"v-sweep": grid, "i(vd)": [-1e-4 * (i + 1) for i in range(121)]}
    if ".op\n" in deck_text:
        return {"i(vx)": [-1e-4]}
    hz = 1e6 if "1meg" in deck_text.lower() else 1e3
    if "i(vg)" in deck_text:
        return {"frequency": [hz], "i(vg)": [-1e-4 - 1e-5j]}
    return {"frequency": [hz], "i(vx)": [-1e-4 - 1e-5j]}


class V02RunnerIntegrationTests(unittest.TestCase):
    def _make_manifest(self, root):
        m = fixture()
        # Simplify to 2 KNOWN Timed + 1 KNOWN Gate-only + 1 UNSEEN Timed, all analog v(x)
        known = m["cohorts"]["cohort_a_known"]
        unseen = m["cohorts"]["cohort_b_unseen"]
        for d in known + unseen:
            d["domain"] = "analog"
            d["recipe"]["analysis"] = "sim"
            d["recipe"]["stop_s"] = 1.0
            d["recipe"]["tmax_s"] = 0.01
            d["recipe"]["uic"] = False
            d["recipe"]["score"] = {"vectors": ["v(x)"]}
            (root / (d["id"] + ".sp")).write_text("* dummy device\n")
        return m

    def test_v02_single_8vcpu_per_engine_step0_abba_noisy_retry_and_gate_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "in"
            out = Path(tmp) / "out"
            root.mkdir()
            out.mkdir()
            m = self._make_manifest(root)
            known_ids = [d["id"] for d in m["cohorts"]["cohort_a_known"]]
            unseen_ids = [d["id"] for d in m["cohorts"]["cohort_b_unseen"]]
            # Mark last known deck as Gate-only (703s anchor) and last unseen as DISPUTED_REF
            gate_deck = known_ids[-1]
            disputed_deck = unseen_ids[-1]

            specs = {
                eng: hr.AdapterSpec(
                    engine_id=eng, adapter_version="v0.2", license_engine="Apache-2.0",
                    model_backend="test", supports_threads=(1, 4, 8), supports_pdks=("sky130A",),
                    directory=root, image_ref=f"osb-{eng}:test", image_digest="sha256:test",
                )
                for eng in ("ngspice-47", "xyce", "ohmic", "zams", "leaky")
            }

            calls = []
            noisy_counter = {"zams": 0}
            flaky_seen = {"ohmic": False}

            def fake_run(spec, deck_path, *, threads=8, setting="default", timeout_s=600, **kw):
                self.assertEqual(threads, 8)  # Single 8-vCPU main track ONLY (no 4T/1T!)
                txt = Path(deck_path).read_text()
                title = txt.splitlines()[0].strip()
                calls.append((spec.engine_id, title, setting, timeout_s))

                # Step-0 High-Z Canary: 'leaky' fails with 1.14 V droop -> quarantined on ALL decks!
                if "High-Z Charge-Hold Canary" in txt:
                    if spec.engine_id == "leaky":
                        return {"status": None, "reason": None, "wall_s": 0.1, "exit_code": 0, "timed_out": False, "steal_pct": 0.0}, {"time": [0.0, 1e-3], "v(hold)": [1.8, 0.66]}
                    return {"status": None, "reason": None, "wall_s": 0.1, "exit_code": 0, "timed_out": False, "steal_pct": 0.0}, _step0_plot(txt)

                # Step-0 parity benches (title starts with 'parity' or contains sky130_fd_pr__ with .dc/.op/.ac)
                if title.startswith("parity") or ".dc " in txt or ".op\n" in txt or ".ac " in txt:
                    return {"status": None, "reason": None, "wall_s": 0.1, "exit_code": 0, "timed_out": False, "steal_pct": 0.0}, _step0_plot(txt)

                # Reference cross-check: on disputed_deck, BOTH xyce & ohmic agree (+0.05V) vs ngspice ref-a (0V)
                if title == disputed_deck and ".options method=" in txt:
                    off = 0.05 if spec.engine_id in ("xyce", "ohmic") else 0.0
                    return {"status": None, "reason": None, "wall_s": 5.0, "exit_code": 0, "timed_out": False, "steal_pct": 0.0}, _sine_plot(offset=off)

                # Anchor admission times: gate_deck = 703s (GATE_ONLY), others = 50s (TIMED_CORE)
                wall = 703.0 if (spec.engine_id == "ngspice-47" and title == gate_deck) else 50.0
                if spec.engine_id == "zams":
                    wall = 20.0 if setting == "vx" else 35.0
                    # Trigger HARD NOISY on first Stage-2 attempt for zams on known_ids[0]
                    if title == known_ids[0] and setting == "vx":
                        noisy_counter["zams"] += 1
                        # Repeat 1..4 of attempt 1 (calls 2..5 after Stage-1 + warmup): spike 4th wall > 8%
                        if noisy_counter["zams"] == 6:
                            wall = 25.0
                elif spec.engine_id == "ohmic":
                    # Flaky Stage-1 confirmation (not Stage-0 ref!): CRASH then PASS -> FLAKY (disqualified!)
                    if title == known_ids[0] and setting == "default" and ".options method=" not in txt and not flaky_seen["ohmic"]:
                        flaky_seen["ohmic"] = True
                        return {"status": "CRASH", "reason": "segfault", "wall_s": 2.0, "exit_code": 139, "timed_out": False, "steal_pct": 0.0}, None
                    wall = 40.0
                elif spec.engine_id == "xyce":
                    wall = 30.0

                return {
                    "status": None, "reason": None, "wall_s": wall, "outer_wall_s": wall + 0.1,
                    "cpu_s": wall * 4.0, "effective_cores": 4.0, "peak_rss_bytes": 100 * 1024 * 1024,
                    "steal_pct": 0.0, "exit_code": 0, "timed_out": False,
                }, _sine_plot(offset=0.0)

            probe = {"stream_triad_gbs": 47.0, "l3_chase_ns": 10.0, "dram_chase_ns": 80.0, "pointer_chase_ns": 10.0}
            runner = v2r.V02Runner(
                m, inputs_dir=root, output_dir=out, run_id="v02-test", instance_id="i-test",
                boot_id="boot-test", deadline_epoch=None, budget_s=200000,
                specs=specs,
                slots_by_engine={
                    "ngspice-47": ["klu-1e-4"],
                    "zams": ["default", "vx"],
                    "xyce": ["default-np1"],
                    "ohmic": ["default", "reltol-1e-4"],
                    "leaky": ["default"],
                },
                slot_metadata={("zams", "vx"): {"tmax_relax_factor": 4.0}},
                enforce_swap_zero=False,
                calibrate_fn=lambda: dict(probe),
                run_container_fn=fake_run,
            )
            rows = runner.run()

            # 1. 'leaky' quarantined across all decks via High-Z Canary
            self.assertIn("leaky", runner.engine_highz_failed)
            self.assertFalse(runner.selections["leaky"]["qualified"])

            # 2. disputed_deck marked DISPUTED_REF via xyce+ohmic consensus; Zams NEVER ran as ref voter!
            self.assertIn(disputed_deck, runner.disputed_decks)
            zams_ref_calls = [c for c in calls if c[0] == "zams" and c[3] == v2r.REFERENCE_TIMEOUT_S]
            self.assertEqual(zams_ref_calls, [])
            self.assertFalse(any(r["status"] == "ZAMS_REF_MISMATCH" for r in rows))

            # 3. gate_deck classified GATE_ONLY (703s) -> timeout 2812s, run ONCE (repeat=0, role=gate_only)
            self.assertEqual(runner.admissions[gate_deck], "GATE_ONLY")
            gate_rows = [r for r in rows if r["deck_id"] == gate_deck and r["role"] == "gate_only"]
            self.assertTrue(gate_rows)
            self.assertTrue(all(r["repeat"] == 0 for r in gate_rows))

            # 4. Zams selected 'vx' (faster on Timed KNOWN), triggered 1x NOISY retry (attempt 1=NOISY, attempt 2=OK),
            #    accuracy status NEVER overwritten by NOISY, and Page-2 4x TMAX diagnostic ran!
            self.assertEqual(runner.selections["zams"]["setting"], "vx")
            z_k0 = [r for r in rows if r["deck_id"] == known_ids[0] and r["engine_id"] == "zams" and r["stage"] == 2 and r["repeat"] > 0]
            self.assertEqual({r["attempt"] for r in z_k0}, {1, 2})
            self.assertTrue(all(r["status"] == "PASS" for r in z_k0))  # accuracy PASS preserved!
            self.assertEqual({r["timing_status"] for r in z_k0 if r["attempt"] == 1}, {"NOISY"})
            self.assertEqual({r["timing_status"] for r in z_k0 if r["attempt"] == 2}, {"OK"})
            self.assertTrue(any(d["triggered_by"] == "zams:vx" and d["tmax_multiplier"] == 4.0 for d in runner.page2_tmax_diag))

            # 5. Ohmic CRASH->PASS on default became FLAKY (disqualified default on known_ids[0]), so reltol-1e-4 won!
            self.assertEqual(runner.selections["ohmic"]["setting"], "reltol-1e-4")
            self.assertTrue(any(r["engine_id"] == "ohmic" and r["status"] == "FLAKY" for r in rows))

    def test_per_engine_passive_quarantine_isolates_only_affected_engine_and_deck(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "in"
            out = Path(tmp) / "out"
            root.mkdir()
            out.mkdir()
            m = self._make_manifest(root)
            d0 = m["cohorts"]["cohort_a_known"][0]
            d1 = m["cohorts"]["cohort_a_known"][1]
            # Only d0 instantiates cap_mim_m3_1; d1 does NOT
            (root / (d0["id"] + ".sp")).write_text("Xcap a 0 sky130_fd_pr__cap_mim_m3_1 w=10 l=10\n")
            (root / (d1["id"] + ".sp")).write_text("* no mim cap\n")

            specs = {
                eng: hr.AdapterSpec(
                    engine_id=eng, adapter_version="v0.2", license_engine="Apache-2.0",
                    model_backend="test", supports_threads=(8,), supports_pdks=("sky130A",),
                    directory=root, image_ref=f"osb-{eng}:test",
                )
                for eng in ("ngspice-47", "badcap", "goodeng")
            }

            def fake_run(spec, deck_path, **kw):
                txt = Path(deck_path).read_text()
                if "High-Z Charge-Hold Canary" in txt:
                    return {"status": None, "reason": None, "wall_s": 0.1, "exit_code": 0, "timed_out": False, "steal_pct": 0.0}, _step0_plot(txt)
                if "sky130_fd_pr__cap_mim_m3_1" in txt and ".ac " in txt and spec.engine_id == "badcap":
                    # badcap fails cap_mim_m3_1 Step-0 parity ONLY!
                    hz = 1e6 if "1meg" in txt.lower() else 1e3
                    return {"status": None, "reason": None, "wall_s": 0.1, "exit_code": 0, "timed_out": False, "steal_pct": 0.0}, {"frequency": [hz], "i(vx)": [-1e-4 - 9e-5j]}
                if ".dc " in txt or ".op\n" in txt or ".ac " in txt:
                    return {"status": None, "reason": None, "wall_s": 0.1, "exit_code": 0, "timed_out": False, "steal_pct": 0.0}, _step0_plot(txt)
                return {"status": None, "reason": None, "wall_s": 30.0, "exit_code": 0, "timed_out": False, "steal_pct": 0.0}, _sine_plot()

            runner = v2r.V02Runner(
                m, inputs_dir=root, output_dir=out, run_id="pq-test", instance_id="i-1",
                boot_id="b-1", specs=specs,
                slots_by_engine={"ngspice-47": ["klu-1e-4"], "badcap": ["default"], "goodeng": ["default"]},
                enforce_swap_zero=False, run_container_fn=fake_run,
            )
            decks = [dict(d, cohort="KNOWN", text=v2r.build_deck_text_v02(d, root), hash="0" * 64) for d in (d0, d1)]
            runner.run_step0_per_engine(decks)
            self.assertIn(("badcap", d0["id"]), runner.step0_quarantined)
            self.assertNotIn(("badcap", d1["id"]), runner.step0_quarantined)
            self.assertNotIn(("goodeng", d0["id"]), runner.step0_quarantined)


if __name__ == "__main__":
    unittest.main()
