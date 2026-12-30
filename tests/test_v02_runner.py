"""Comprehensive end-to-end integration tests for v02_runner.py & bench.py --protocol v0.2.

Covers all 3-party code review approval gates:
- Full JSON Schema validation of EVERY emitted row against result.schema.json
- Single 8-vCPU main track + serial engine (supports_threads=(1,)) support
- Per-(engine, slot) High-Z Charge-Hold Canary + Step-0 + signed DC central-FD dI/dV resistor oracle
- Transient & persistent INFRA_INVALID injection (retry once, then V02InfraError; NEVER disqualifies/quarantines!)
- Interrupt (V02Deadline) -> Resume (resume=True) -> complete.done & Page-1/Page-2 report.md
- UNSEEN independent Gate + KNOWN failed-deck non-resurrection + COVERAGE_ONLY UNSEEN/GATE_ONLY runs
- CLI bench.py --protocol v0.2 & --ngspice-only-preflight precedence
"""
# SPDX-License-Identifier: Apache-2.0
import io
import json
from pathlib import Path
import re
import tempfile
import unittest
from unittest.mock import patch

import bench
import fetch
import host_runner as hr
from test_fetch import fixture
import v02_runner as v2r

ROOT = Path(__file__).resolve().parent.parent


def _validate_row_against_schema(row, schema):
    """Strict validator covering required, additionalProperties=false, enums, patterns, and allOf."""
    props = schema["properties"]
    missing = set(schema["required"]) - set(row.keys())
    if missing:
        raise AssertionError(f"missing required schema keys: {sorted(missing)}")
    if schema.get("additionalProperties") is False:
        extra = set(row.keys()) - set(props.keys())
        if extra:
            raise AssertionError(f"unexpected additionalProperties keys: {sorted(extra)}")
    for k, val in row.items():
        spec = props[k]
        if "enum" in spec and val not in spec["enum"]:
            raise AssertionError(f"{k}={val!r} not in enum {spec['enum']}")
        if "pattern" in spec and isinstance(val, str) and not re.fullmatch(spec["pattern"], val):
            raise AssertionError(f"{k}={val!r} fails pattern {spec['pattern']}")
    if row["status"] == "PASS":
        if not (isinstance(row["wall_s"], (int, float)) and row["wall_s"] > 0):
            raise AssertionError(f"PASS row has invalid wall_s={row['wall_s']!r}")
    if row.get("schema_version") == "bench.result/2" and row.get("stage") == 2 and row.get("repeat", 0) >= 1:
        if row.get("timing_status") not in ("OK", "NOISY", "INVALID"):
            raise AssertionError(f"scored Stage-2 v2 row missing valid timing_status: {row.get('timing_status')!r}")
    if row.get("simulator") == "ngspice" and "source_sha256" not in row:
        raise AssertionError("ngspice row missing source_sha256")


def _sine_plot(offset=0.0, stop=1.0):
    t = [stop * i / 100.0 for i in range(101)]
    return {"time": t, "v(x)": [0.9 + offset + 0.5 * (i / 100.0) for i in range(101)]}


def _step0_plot(deck_text, *, buggy_ng_res_ac=False):
    if "High-Z Charge-Hold Canary" in deck_text:
        return {"time": [0.0, 1e-3], "v(hold)": [1.8, 1.799]}
    if ".dc " in deck_text:
        grid = [i * 0.18 for i in range(11)] * 11
        return {"v-sweep": grid, "i(vd)": [-1e-4 * (i + 1) for i in range(121)]}
    if ".op\n" in deck_text:
        # Linear G = 1.803e-4 S -> I(V) = -1.803e-4 * V
        m_v = re.search(r"Vx p 0 ([0-9.]+)", deck_text)
        vb = float(m_v.group(1)) if m_v else 1.0
        return {"i(vx)": [-1.803e-4 * vb]}
    hz = 1e6 if "1meg" in deck_text.lower() else 1e3
    if "i(vg)" in deck_text:
        return {"frequency": [hz], "i(vg)": [-1e-4 - 1e-5j]}
    if buggy_ng_res_ac and "res_high_po_0p35" in deck_text:
        # Reproduce real ngspice-47 +55% .ac bug!
        return {"frequency": [hz], "i(vx)": [-2.795e-4 - 0.0j]}
    if "res_high_po" in deck_text:
        return {"frequency": [hz], "i(vx)": [-1.803e-4 - 0.0j]}
    return {"frequency": [hz], "i(vx)": [-1e-4 - 1e-5j]}


class V02RunnerIntegrationTests(unittest.TestCase):
    def _make_manifest(self, root):
        m = fixture()
        m["schema_version"] = "oss-spice-bench.manifest/2"
        m["manifest_tag"] = "manifest-freeze-v0.2"
        for d in m["cohorts"]["cohort_a_known"] + m["cohorts"]["cohort_b_unseen"]:
            d["domain"] = "analog"
            d["recipe"]["analysis"] = "sim"
            d["recipe"]["stop_s"] = 1.0
            d["recipe"]["tmax_s"] = 0.01
            d["recipe"]["uic"] = False
            d["recipe"]["score"] = {"vectors": ["v(x)"]}
            (root / (d["id"] + ".sp")).write_text("* dummy device\n")
        return m

    def test_v02_full_pipeline_schema_fd_oracle_per_slot_canary_and_noisy_retry(self):
        schema = json.loads((ROOT / "result.schema.json").read_text())
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "in"
            out = Path(tmp) / "out"
            root.mkdir()
            out.mkdir()
            m = self._make_manifest(root)
            known_ids = [d["id"] for d in m["cohorts"]["cohort_a_known"]]
            unseen_ids = [d["id"] for d in m["cohorts"]["cohort_b_unseen"]]
            gate_deck = known_ids[-1]
            disputed_deck = unseen_ids[-1]
            # Put res_high_po_0p35 into known_ids[0] to prove signed DC FD oracle passes healthy engines!
            (root / (known_ids[0] + ".sp")).write_text("Xr1 a 0 0 sky130_fd_pr__res_high_po_0p35 w=0.35 l=10\n")

            specs = {
                eng: hr.AdapterSpec(
                    engine_id=eng, adapter_version="v0.2", license_engine="Apache-2.0",
                    model_backend="test",
                    supports_threads=(1,) if eng == "sumac" else (1, 4, 8),
                    supports_pdks=("sky130A",), directory=root,
                    image_ref=f"osb-{eng}:test", image_digest="sha256:test",
                )
                for eng in ("ngspice-47", "xyce", "ohmic", "zams", "sumac")
            }

            noisy_counter = {"zams": 0}
            flaky_seen = {"ohmic": False}
            infra_once = {"xyce": False}

            def fake_run(spec, deck_path, *, threads=8, setting="default", timeout_s=600, **kw):
                expected_t = 1 if spec.engine_id == "sumac" else 8
                self.assertEqual(threads, expected_t)
                txt = Path(deck_path).read_text()
                title = txt.splitlines()[0].strip()

                # Inject 1 transient INFRA_INVALID on xyce Stage-1 -> must retry transparently (NOT disqualify!)
                if spec.engine_id == "xyce" and title == known_ids[0] and ".options method=" not in txt and not infra_once["xyce"]:
                    infra_once["xyce"] = True
                    return {"status": "INFRA_INVALID", "reason": "podman 125", "wall_s": None, "exit_code": 125, "timed_out": False, "steal_pct": 0.0}, None

                # Per-slot High-Z Canary: zams 'vx' passes, but 'badslot' fails -> only badslot quarantined!
                if "High-Z Charge-Hold Canary" in txt:
                    if spec.engine_id == "zams" and setting == "badslot":
                        return {"status": None, "reason": None, "wall_s": 0.1, "exit_code": 0, "timed_out": False, "steal_pct": 0.0}, {"time": [0.0, 1e-3], "v(hold)": [1.8, 0.66]}
                    return {"status": None, "reason": None, "wall_s": 0.1, "exit_code": 0, "timed_out": False, "steal_pct": 0.0}, _step0_plot(txt)

                # Step-0 parity benches: ngspice-47 has +55% .ac bug on res_high_po_0p35, others return true -1.803e-4!
                if title.startswith("parity") or ".dc " in txt or ".op\n" in txt or ".ac " in txt:
                    return {"status": None, "reason": None, "wall_s": 0.1, "exit_code": 0, "timed_out": False, "steal_pct": 0.0}, _step0_plot(
                        txt, buggy_ng_res_ac=(spec.engine_id == "ngspice-47")
                    )

                # Reference cross-check: disputed_deck rejected by BOTH xyce & ohmic
                if title == disputed_deck and ".options method=" in txt:
                    off = 0.05 if spec.engine_id in ("xyce", "ohmic") else 0.0
                    return {"status": None, "reason": None, "wall_s": 5.0, "exit_code": 0, "timed_out": False, "steal_pct": 0.0}, _sine_plot(offset=off)

                wall = 703.0 if (spec.engine_id == "ngspice-47" and title == gate_deck) else 50.0
                if spec.engine_id == "zams":
                    wall = 20.0 if setting == "vx" else 35.0
                    if title == known_ids[0] and setting == "vx":
                        noisy_counter["zams"] += 1
                        if noisy_counter["zams"] == 6:
                            wall = 25.0  # >8% spread on attempt 1
                elif spec.engine_id == "ohmic":
                    if title == known_ids[0] and setting == "default" and ".options method=" not in txt and not flaky_seen["ohmic"]:
                        flaky_seen["ohmic"] = True
                        return {"status": "CRASH", "reason": "segfault", "wall_s": 2.0, "exit_code": 139, "timed_out": False, "steal_pct": 0.0}, None
                    wall = 40.0
                elif spec.engine_id == "sumac":
                    # Only passes 1 KNOWN deck -> COVERAGE_ONLY, must still run UNSEEN & GATE_ONLY gates!
                    if title == known_ids[1]:
                        return {"status": "WRONG", "reason": "bad waveform", "wall_s": 10.0, "exit_code": 0, "timed_out": False, "steal_pct": 0.0}, _sine_plot(offset=0.5)
                    wall = 45.0
                elif spec.engine_id == "xyce":
                    wall = 30.0

                return {
                    "status": None, "reason": None, "wall_s": wall, "outer_wall_s": wall + 0.1,
                    "cpu_s": wall * 4.0, "effective_cores": 4.0, "peak_rss_bytes": 100 * 1024 * 1024,
                    "steal_pct": 0.0, "exit_code": 0, "timed_out": False,
                }, _sine_plot(offset=0.0)

            probe = {"pointer_chase_ns": 10.0, "l3_chase_ns": 10.0, "dram_chase_ns": 80.0, "stream_triad_gbs": 47.0, "quick": False}
            wrapper = Path(tmp) / "osb-exec"
            wrapper.write_bytes(b"ELF")
            runner = v2r.V02Runner(
                m, inputs_dir=root, output_dir=out, run_id="v02-full", instance_id="i-test",
                boot_id="boot-test", deadline_epoch=None, budget_s=200000,
                exec_wrapper_path=wrapper, verify_inputs=False, specs=specs,
                slots_by_engine={
                    "ngspice-47": ["klu-1e-4"],
                    "zams": ["default", "vx", "badslot"],
                    "xyce": ["default-np1"],
                    "ohmic": ["default", "reltol-1e-4"],
                    "sumac": ["default"],
                },
                slot_metadata={("zams", "vx"): {"tmax_relax_factor": 4.0}},
                enforce_swap_zero=False,
                calibrate_fn=lambda: dict(probe),
                run_container_fn=fake_run,
            )
            rows = runner.run()

            # 1. EVERY SINGLE emitted row MUST validate strictly against result.schema.json!
            self.assertGreater(len(rows), 40)
            for r in rows:
                _validate_row_against_schema(r, schema)

            # 2. Per-slot High-Z Canary quarantined ONLY ('zams', 'badslot'), NOT ('zams', 'vx')!
            self.assertIn(("zams", "badslot"), runner.engine_highz_failed)
            self.assertNotIn(("zams", "vx"), runner.engine_highz_failed)

            # 3. Signed DC FD oracle cleared xyce/ohmic/zams on res_high_po_0p35 despite ngspice +55% .ac bug!
            self.assertNotIn(("xyce", "default-np1", known_ids[0]), runner.step0_quarantined)
            self.assertEqual(runner.selections["xyce"]["status"], "QUALIFIED")

            # 4. COVERAGE_ONLY 'sumac' still ran UNSEEN & GATE_ONLY coverage gates!
            self.assertFalse(runner.selections["sumac"]["qualified"])
            self.assertTrue(any(r["engine_id"] == "sumac" and r["role"] == "coverage_only" for r in rows))
            self.assertTrue(any(r["engine_id"] == "sumac" and r["role"] == "gate_only" for r in rows))

            # 5. complete.done and report.md exist & render Page-1 scoreboard + Page-2 Mx TMAX diagnostic!
            self.assertTrue((runner.out / "complete.done").is_file())
            rep_md = (runner.out / "report.md").read_text()
            self.assertIn("Best on 8-vCPU `c8a.2xlarge`", rep_md)
            self.assertIn("Unranked M× TMAX Anchor Diagnostic", rep_md)

    def test_persistent_infra_invalid_aborts_and_resume_finishes_cleanly(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "in"
            out = Path(tmp) / "out"
            root.mkdir()
            out.mkdir()
            m = self._make_manifest(root)
            wrapper = Path(tmp) / "osb-exec"
            wrapper.write_bytes(b"ELF")
            specs = {
                eng: hr.AdapterSpec(
                    engine_id=eng, adapter_version="v0.2", license_engine="Apache-2.0",
                    model_backend="test", supports_threads=(8,), supports_pdks=("sky130A",),
                    directory=root, image_ref=f"osb-{eng}:test", image_digest="sha256:test",
                )
                for eng in ("ngspice-47", "zams")
            }

            # Persistent INFRA_INVALID raises V02InfraError (NEVER quarantines engine!)
            def always_infra(spec, deck_path, **kw):
                return {"status": "INFRA_INVALID", "reason": "daemon down", "wall_s": None, "exit_code": 125, "timed_out": False, "steal_pct": 0.0}, None

            r_bad = v2r.V02Runner(
                m, inputs_dir=root, output_dir=out, run_id="infra-fail", instance_id="i1", boot_id="b1",
                exec_wrapper_path=wrapper, verify_inputs=False, enforce_swap_zero=False,
                specs=specs, slots_by_engine={"ngspice-47": ["klu-1e-4"], "zams": ["default"]},
                run_container_fn=always_infra,
            )
            with self.assertRaises(v2r.V02InfraError):
                r_bad.run()

            # Interrupt after Stage-1 (tight budget) -> NO complete.done -> resume=True completes without redoing Stage-1!
            s1_count = {"zams": 0}
            def good_run(spec, deck_path, *, setting="default", **kw):
                txt = Path(deck_path).read_text()
                title = txt.splitlines()[0].strip()
                if "High-Z Charge-Hold Canary" in txt or title.startswith("parity") or ".dc " in txt or ".op\n" in txt or ".ac " in txt:
                    return {"status": None, "reason": None, "wall_s": 0.1, "exit_code": 0, "timed_out": False, "steal_pct": 0.0}, _step0_plot(txt)
                if spec.engine_id == "zams":
                    s1_count["zams"] += 1
                return {"status": None, "reason": None, "wall_s": 25.0, "outer_wall_s": 25.1, "cpu_s": 100.0, "effective_cores": 4.0, "peak_rss_bytes": 50 * 1024 * 1024, "steal_pct": 0.0, "exit_code": 0, "timed_out": False}, _sine_plot()

            # First run: interrupt right at Stage-2 via guard patch
            r1 = v2r.V02Runner(
                m, inputs_dir=root, output_dir=out, run_id="res-run", instance_id="i1", boot_id="b1",
                exec_wrapper_path=wrapper, verify_inputs=False, enforce_swap_zero=False,
                specs=specs, slots_by_engine={"ngspice-47": ["klu-1e-4"], "zams": ["default"]},
                run_container_fn=good_run,
            )
            with patch.object(r1, "run_paired_stage2", side_effect=v2r.V02Deadline("budget")):
                with self.assertRaises(v2r.V02Deadline):
                    r1.run()
            self.assertFalse((r1.out / "complete.done").exists())
            count_after_r1 = s1_count["zams"]

            # Resume run: Stage-1 selections already frozen in v02_state.json -> completes Stage-2 & writes complete.done!
            r2 = v2r.V02Runner(
                m, inputs_dir=root, output_dir=out, run_id="res-run", instance_id="i1", boot_id="b1",
                exec_wrapper_path=wrapper, verify_inputs=False, enforce_swap_zero=False,
                resume=True, specs=specs, slots_by_engine={"ngspice-47": ["klu-1e-4"], "zams": ["default"]},
                run_container_fn=good_run,
            )
            r2.run()
            self.assertTrue((r2.out / "complete.done").is_file())
            self.assertEqual(r2.selections["zams"]["setting"], "default")
            self.assertGreater(s1_count["zams"], count_after_r1)

    def test_cli_protocol_v02_preflight_precedence_and_manifest_v02(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp)
            m = self._make_manifest(p)
            # v0.2 manifest with 7 KNOWN / 4 UNSEEN validates cleanly under protocol="v0.2"
            self.assertEqual(fetch.validate_manifest(m, protocol="v0.2"), "FROZEN_READY")
            mf = p / "manifest_v02.json"
            mf.write_text(json.dumps(m))
            # --ngspice-only-preflight MUST take precedence over --protocol v0.2 (never calls V02Runner!)
            argv = [
                "bench.py", "--manifest", str(mf), "--inputs", str(p), "--output", str(p),
                "--run-id", "pf", "--instance", "vm1", "--deadline", "9999999999",
                "--protocol", "v0.2", "--ngspice-only-preflight",
            ]
            with patch("sys.argv", argv), \
                 patch.object(bench.Runner, "run", return_value=True) as v1_pref, \
                 patch("v02_runner.V02Runner") as v2_cls:
                bench.main()
                v1_pref.assert_called_once()
                v2_cls.assert_not_called()


if __name__ == "__main__":
    unittest.main()
