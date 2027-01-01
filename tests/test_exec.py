# SPDX-License-Identifier: Apache-2.0
"""Unit tests for osb/4 interleaved guest runner, anti-survivor-bias reporter, and ElectronSim adapter."""
from __future__ import annotations

import importlib.machinery
import importlib.util
from pathlib import Path
import tempfile
import tomllib
import unittest

from osb.build import compute_engine_build_id
from osb.consensus import load_lineage_registry
from osb.exec import (
    compute_identical_pass_pairwise_matrix,
    render_osb4_summary_md,
    run_osb4_deck_pipeline,
)
from osb.raw import read_plots

REPO_ROOT = Path(__file__).resolve().parents[1]


class TestOsb4ExecAndElectronSim(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.reg, _ = load_lineage_registry(REPO_ROOT / "LINEAGE.toml")

    def test_electronsim_adapter_ci_and_csv_to_raw(self) -> None:
        edir = REPO_ROOT / "simulators" / "electronsim"
        cfg = tomllib.loads((edir / "adapter.toml").read_text(encoding="utf-8"))
        self.assertEqual(cfg["engine_id"], "electronsim")
        self.assertEqual(cfg["spdx_license"], "MIT")
        prov = compute_engine_build_id(edir, cfg)
        self.assertEqual(len(prov["engine_build_id"]), 64)
        self.assertIsNotNone(prov["model_licenses_sha256"])

        spec = importlib.util.spec_from_loader("esrun_test", importlib.machinery.SourceFileLoader("esrun_test", str(edir / "run")))
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        with tempfile.TemporaryDirectory() as td:
            c = Path(td) / "tran.csv"
            r = Path(td) / "out.raw"
            c.write_text("time,out,i(vdd)\n0,0.0,-1e-6\n1e-9,1.2,-2e-6\n", encoding="utf-8")
            mod.csv_to_spice3_raw(c, r, title="esim_unit")
            plots = list(read_plots(r))
            self.assertEqual(len(plots), 1)
            self.assertEqual(plots[0]["v(out)"], [0.0, 1.2])

            # Fail-closed checks: NaN, truncated row, non-time col 0 MUST raise ValueError!
            c_nan = Path(td) / "nan.csv"
            c_nan.write_text("time,out\n0,nan\n", encoding="utf-8")
            with self.assertRaises(ValueError):
                mod.csv_to_spice3_raw(c_nan, r)

            c_trunc = Path(td) / "trunc.csv"
            c_trunc.write_text("time,out,v2\n0,1.0\n", encoding="utf-8")
            with self.assertRaises(ValueError):
                mod.csv_to_spice3_raw(c_trunc, r)

            c_notime = Path(td) / "notime.csv"
            c_notime.write_text("freq,out\n1e3,1.0\n", encoding="utf-8")
            with self.assertRaises(ValueError):
                mod.csv_to_spice3_raw(c_notime, r)

            # Relative .include resolution preserves quoted spaces & leaves 1-arg `.lib TT` untouched!
            adapted = mod.inject_spice_options(
                '.include "my dir/sub.sp"\n.lib TT $ inline comment\n.lib "models/c.lib" tt\n.end\n',
                "gear-1e-4",
                base_dir=Path(td),
            )
            self.assertIn(str((Path(td) / "my dir/sub.sp").resolve()), adapted)
            self.assertIn("\n.lib TT $ inline comment\n", adapted)
            self.assertIn(str((Path(td) / "models/c.lib").resolve()), adapted)

    def test_host_unstable_and_bad_calib_and_missing_phase_a_waveform_fail_closed(self) -> None:
        engines = ["ngspice-47", "xyce", "ohmic", "sumac"]
        # calib_fn returns NaN / persistent >5% drift -> host_unstable=True & excluded from Pairwise Matrix!
        bad_cals = iter([float("nan"), 1.0, 1.0, 1.20])

        def fake_exec(eid: str, phase: str, ridx: int) -> dict:
            if eid == "sumac" and phase == "REFERENCE":
                return {"status": "OK", "wall_s": 5.0, "waveform": None}  # OK + None waveform -> MISSING_WAVEFORM!
            return {"status": "OK", "wall_s": 10.0, "waveform": {"val": 1.0}}

        res = run_osb4_deck_pipeline(
            campaign_id="v04-badcal",
            suite_id="sky130-core-v0.4",
            deck_id="drifty-deck",
            pdk="sky130",
            track="core",
            engines=engines,
            lineage_registry=self.reg,
            gate_statuses={},
            exec_fn=fake_exec,
            compare_fn=lambda a, b: abs(a["val"] - b["val"]),
            calib_fn=lambda: next(bad_cals),
        )
        self.assertEqual(res["consensus"]["engine_dispositions"]["sumac"]["voting_status"], "MISSING_WAVEFORM")
        self.assertEqual(res["consensus"]["quorum_tier"], "STRONG_CONSENSUS")
        self.assertTrue(res["host_unstable"])
        self.assertFalse(res["calib_blocks"][0]["accepted"])  # NaN failed closed!
        self.assertFalse(res["calib_blocks"][1]["accepted"])  # 20% drift failed closed!
        self.assertIsNone(res["phase_c_scored"]["neutral_baseline_s"])
        pw = compute_identical_pass_pairwise_matrix([res], engines=engines)
        self.assertEqual(pw["ohmic"]["ngspice-47"]["n_strong"], 0)  # Excluded from Primary speedup!
        md = render_osb4_summary_md([res], suite_id="sky130-v0.4", engines=engines)
        self.assertIn("HOST_UNSTABLE", md)

    def test_full_interleaved_pipeline_with_calib_retry_and_report(self) -> None:
        engines = ["ngspice-47", "xyce", "ohmic", "sumac", "zams"]
        walls = {"ngspice-47": 20.0, "xyce": 35.0, "ohmic": 10.0, "sumac": 8.0, "zams": 6.0}
        # Simulate calib probe drifting >5% on first Phase C block, then clean on retry
        calib_vals = iter([1.00, 1.09, 1.00, 1.01])

        def fake_exec(eid: str, phase: str, ridx: int) -> dict:
            if eid == "zams" and phase in ("REFERENCE", "RECOMMENDED", "DEFAULT"):
                return {"status": "DC_FAIL", "wall_s": 1.1, "waveform": None}
            return {"status": "OK", "wall_s": walls[eid], "waveform": {"val": 1.0 + (0.01 if eid == "xyce" else 0.0)}}

        def fake_cmp(a: dict, b: dict) -> float:
            return abs(a["val"] - b["val"])

        r_strong = run_osb4_deck_pipeline(
            campaign_id="v04-test",
            suite_id="sky130-core-v0.4",
            deck_id="og-ldo-c-pex",
            pdk="sky130",
            track="core",
            engines=engines,
            lineage_registry=self.reg,
            gate_statuses={},
            exec_fn=fake_exec,
            compare_fn=fake_cmp,
            default_same_as_recommended={"ohmic": True},
            calib_fn=lambda: next(calib_vals),
        )
        self.assertEqual(r_strong["consensus"]["quorum_tier"], "STRONG_CONSENSUS")
        self.assertEqual(len(r_strong["calib_blocks"]), 2)
        self.assertFalse(r_strong["calib_blocks"][0]["accepted"])
        self.assertTrue(r_strong["calib_blocks"][1]["accepted"])
        self.assertFalse(r_strong["host_unstable"])
        self.assertEqual(r_strong["phase_c_scored"]["rows"]["zams"]["verdict"], "DC_FAIL")
        self.assertEqual(r_strong["phase_c_scored"]["rows"]["ohmic"]["verdict"], "PASS")
        self.assertTrue(r_strong["default_rows"]["ohmic"]["deduplicated"])

        # Add a PROVISIONAL deck (only ohmic + sumac converge in Phase A)
        def fake_exec_prov(eid: str, phase: str, ridx: int) -> dict:
            if phase == "REFERENCE" and eid not in ("ohmic", "sumac"):
                return {"status": "TIMEOUT", "wall_s": 1800.0, "waveform": None}
            if eid == "ngspice-47":
                return {"status": "TIMEOUT", "wall_s": 1800.0, "waveform": None}
            return {"status": "OK", "wall_s": 400.0 if eid == "xyce" else 900.0, "waveform": {"val": 1.0}}

        r_prov = run_osb4_deck_pipeline(
            campaign_id="v04-test",
            suite_id="sky130-large-v0.4",
            deck_id="openram-1k-sram",
            pdk="sky130",
            track="large",
            engines=engines,
            lineage_registry=self.reg,
            gate_statuses={},
            exec_fn=fake_exec_prov,
            compare_fn=fake_cmp,
        )
        self.assertEqual(r_prov["consensus"]["quorum_tier"], "PROVISIONAL_CONSENSUS")
        self.assertEqual(r_prov["phase_c_scored"]["rows"]["xyce"]["verdict"], "PASS_PROVISIONAL")
        self.assertEqual(r_prov["phase_c_scored"]["rows"]["xyce"]["lolo_support"], 2)

        # Pairwise matrix MUST use STRONG_CONSENSUS only (ignoring PROVISIONAL openram!)
        pw = compute_identical_pass_pairwise_matrix([r_strong, r_prov], engines=engines)
        self.assertEqual(pw["ohmic"]["ngspice-47"]["n_strong"], 1)
        self.assertAlmostEqual(pw["ohmic"]["ngspice-47"]["ratio"], 2.0)
        self.assertIsNone(pw["zams"]["ohmic"]["ratio"])  # zams had 0 STRONG passes

        md = render_osb4_summary_md([r_strong, r_prov], suite_id="sky130-v0.4", engines=engines)
        self.assertIn("Dedicated Provisional Table", md)
        self.assertIn("Identical-PASS-Set Pairwise Speedup Matrix", md)
        self.assertIn("openram-1k-sram", md)


if __name__ == "__main__":
    unittest.main()
