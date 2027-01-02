# SPDX-License-Identifier: Apache-2.0
"""Unit and integration tests for unified osb/4 guest runner (osb/v04_guest.py) and CLI."""

from __future__ import annotations

import hashlib
import io
import json
import struct
import subprocess
import tarfile
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from osb.__main__ import main as cli_main
from osb.guest import (
    build_engine_extra_args,
    evaluate_highz_canary_waveform,
    load_adapter_settings,
    parse_raw_to_waveform,
    render_deck_spice,
    resolve_pdk_layout,
    run_highz_canary,
    stage_sky130_pdk,
)

REPO_ROOT = Path(__file__).resolve().parent.parent


def _write_spice3_raw(path: Path, times: list[float], vals: list[float], *, flags: str = "real") -> None:
    hdr = (
        "Title: canary\nDate: 2027-01-01\nPlotname: Transient Analysis\n"
        f"Flags: {flags}\nNo. Variables: 2\nNo. Points: {len(times)}\nVariables:\n"
        "\t0\ttime\ttime\n\t1\tv(n1)\tvoltage\nBinary:\n"
    ).encode("ascii")
    body = b"".join(struct.pack("=dd", t, v) for t, v in zip(times, vals))
    path.write_bytes(hdr + body)


class TestOsb4Guest(unittest.TestCase):
    def test_load_adapter_settings_core_and_large(self) -> None:
        core_set = load_adapter_settings(REPO_ROOT, ["ngspice-47", "ohmic", "electronsim", "zams"], "core")
        self.assertEqual(core_set["ngspice-47"]["REFERENCE"], "reltol-3e-5")
        self.assertEqual(core_set["ngspice-47"]["RECOMMENDED"], "klu-1e-4")
        self.assertEqual(core_set["electronsim"]["RECOMMENDED"], "gear-1e-4")
        self.assertEqual(core_set["zams"]["RECOMMENDED"], "vx")

        large_set = load_adapter_settings(REPO_ROOT, ["xyce", "sumac", "zams"], "large")
        self.assertEqual(large_set["xyce"]["REFERENCE"], "reltol-3e-5")
        self.assertEqual(large_set["xyce"]["RECOMMENDED"], "reltol-1e-4-np8")
        self.assertEqual(large_set["sumac"]["RECOMMENDED"], "gear-1e-4")

    def test_render_deck_spice_sky130_and_ihp_and_tmax2(self) -> None:
        ihp_m = json.loads((REPO_ROOT / "suites/ihp-core-v0.4/manifest.json").read_text(encoding="utf-8"))
        d0 = ihp_m["decks"][0]
        layout = {"models_root": "/pdk/models", "va_root": "/pdk/verilog-a"}
        s1 = render_deck_spice(d0, pdk_id="ihp-sg13g2", pdk_layout=layout, tmax_scale=1.0)
        s2 = render_deck_spice(d0, pdk_id="ihp-sg13g2", pdk_layout=layout, tmax_scale=0.5)
        self.assertNotEqual(s1, s2)
        self.assertIn('.lib "/pdk/models/cornerMOSlv.lib" mos_tt', s1)
        self.assertIn('.include "asset.spice"', s1)
        self.assertIn(".save v(rfout)", s1)
        self.assertIn(".tran 2e-11 2e-08 0 2e-11", s1)
        self.assertIn(".tran 1e-11 2e-08 0 1e-11", s2)

        sky_m = json.loads((REPO_ROOT / "suites/sky130-large-v0.4/manifest.json").read_text(encoding="utf-8"))
        sd0 = sky_m["decks"][0]
        sl = {"sky130_lib": "/pdk/sky130A/libs.tech/ngspice/sky130.lib.spice"}
        ss1 = render_deck_spice(sd0, pdk_id="sky130", pdk_layout=sl, tmax_scale=1.0)
        self.assertIn('.lib "/pdk/sky130A/libs.tech/ngspice/sky130.lib.spice" tt', ss1)
        self.assertIn(".save v(v_out)", ss1)

    def test_resolve_pdk_layout_and_extra_args_fail_closed(self) -> None:
        ihp_m = json.loads((REPO_ROOT / "suites/ihp-core-v0.4/manifest.json").read_text(encoding="utf-8"))
        with tempfile.TemporaryDirectory() as tmp:
            tdir = Path(tmp)
            (tdir / "models").mkdir()
            (tdir / "models/cornerMOSlv.lib").write_text("* stub\n")
            for rel in ihp_m["pdk"]["verilog_a_sources"]:
                suffix = str(rel).split("verilog-a/", 1)[-1]
                vp = tdir / "verilog-a" / suffix
                vp.parent.mkdir(parents=True, exist_ok=True)
                vp.write_text("// stub\n")
            osdi_dir = tdir / "osdi"
            osdi_dir.mkdir()
            # Missing 1 of 5 required OSDI modules MUST fail closed!
            for mod in ("psp103.osdi", "r3_cmc.osdi", "vbic_1p3.osdi", "mosvar.osdi"):
                (osdi_dir / mod).write_bytes(b"fake")
            layout = resolve_pdk_layout("ihp-sg13g2", tdir)
            with self.assertRaisesRegex(ValueError, "missing required IHP .osdi"):
                build_engine_extra_args(
                    pdk_id="ihp-sg13g2",
                    roster=["ngspice-47", "ohmic", "electronsim", "zams"],
                    manifest=ihp_m,
                    pdk_layout=layout,
                    osdi_dir=osdi_dir,
                )
            # osdi_dir=None with OSDI engine MUST fail closed!
            with self.assertRaisesRegex(ValueError, "require non-null osdi_dir"):
                build_engine_extra_args(
                    pdk_id="ihp-sg13g2",
                    roster=["ngspice-47"],
                    manifest=ihp_m,
                    pdk_layout=layout,
                    osdi_dir=None,
                )
            # Complete 5/5 OSDI modules succeeds
            (osdi_dir / "psp103_nqs.osdi").write_bytes(b"fake")
            extra = build_engine_extra_args(
                pdk_id="ihp-sg13g2",
                roster=["ngspice-47", "ngspice-aug", "ohmic", "electronsim", "zams"],
                manifest=ihp_m,
                pdk_layout=layout,
                osdi_dir=osdi_dir,
            )
            self.assertEqual(len(extra["ngspice-47"]), 10)
            self.assertEqual(len(extra["ngspice-aug"]), 10)
            self.assertIn("/osdi/psp103.osdi", extra["ngspice-aug"])
            self.assertIn("/osdi/psp103_nqs.osdi", extra["zams"])
            self.assertIn("/pdk/verilog-a/psp103/psp103.va", extra["ohmic"])
            self.assertNotIn("/pdk/verilog-a/psp103/psp103_nqs.va", extra["ohmic"])

            # Bracket-free stimulus probe mapping to subckt ports for Zero-All asset static_audit
            from osb.guest import _resolve_subckt_audit_probe_nodes
            mapped = _resolve_subckt_audit_probe_nodes({
                "ports": ["A[0]", "Q[1]", "Q[0]", "VDD", "VSS"],
                "probe_nodes": ["q0", "q1"],
                "stimulus": "Xdut 0 q1 q0 vdd 0 macro",
            })
            self.assertEqual(mapped, ["Q[0]", "Q[1]"])

    def test_parse_raw_to_waveform_and_canary_gates(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            rp = Path(tmp) / "ok.raw"
            _write_spice3_raw(rp, [0.0, 5e-8, 1e-7], [1.0, 0.9999, 0.9998])
            wf = parse_raw_to_waveform(rp)
            self.assertIsNotNone(wf)
            assert wf is not None
            self.assertEqual(wf["time"], [0.0, 5e-8, 1e-7])
            self.assertAlmostEqual(wf["n1"][-1], 0.9998)

            # Non-monotonic time MUST raise
            bad_t = Path(tmp) / "bad_t.raw"
            _write_spice3_raw(bad_t, [0.0, 6e-8, 5e-8], [1.0, 1.0, 1.0])
            with self.assertRaisesRegex(ValueError, "non-monotonic time"):
                parse_raw_to_waveform(bad_t)

            # Canary regression suite covering real SPICE3, Xyce, boundary, and failure modes:
            # 1. SPICE3 (ngspice/neospice/ohmic): first sample at 10ps = 1.0V -> PASS
            r_spice3 = evaluate_highz_canary_waveform({"time": [1e-11, 5e-8, 1e-7], "v(n1)": [1.0, 1.0, 1.0]})
            self.assertTrue(r_spice3["passed"])
            self.assertEqual(r_spice3["init_index"], 0)
            # 2. Xyce: t=0 placeholder at 0.0V, first positive sample at 0.5ns = 1.0V -> PASS
            r_xyce = evaluate_highz_canary_waveform({"time": [0.0, 5e-10, 5e-8, 1e-7], "v(n1)": [0.0, 1.0, 1.0, 0.9999]})
            self.assertTrue(r_xyce["passed"])
            self.assertEqual(r_xyce["init_index"], 1)
            # 3. Inclusive 0.997V boundary (immune to float 1.0 - 0.997 = 0.0030000000000000027!) -> PASS
            r_edge = evaluate_highz_canary_waveform({"time": [0.0, 1e-9, 1e-7], "v(n1)": [1.0, 1.0, 0.997]})
            self.assertTrue(r_edge["passed"])
            # 4. Droop exceeding 3mV (0.996V) -> FAIL_DROOP
            r_droop = evaluate_highz_canary_waveform({"time": [0.0, 1e-9, 1e-7], "v(n1)": [1.0, 1.0, 0.996]})
            self.assertEqual(r_droop["status"], "FAIL_DROOP")
            # 5. First positive sample at 0.0V (IC ignored) -> FAIL_INIT_IC
            r_ic = evaluate_highz_canary_waveform({"time": [0.0, 5e-10, 1e-7], "v(n1)": [0.0, 0.0, 1.0]})
            self.assertEqual(r_ic["status"], "FAIL_INIT_IC")
            # 6. First positive sample delayed > 1ns -> FAIL_HORIZON
            r_late = evaluate_highz_canary_waveform({"time": [0.0, 5e-8, 1e-7], "v(n1)": [1.0, 1.0, 1.0]})
            self.assertEqual(r_late["status"], "FAIL_HORIZON")
            # 7. Only 1 positive sample (t=[0, 100ns]) -> FAIL_INSUFFICIENT_SAMPLES
            r_insuff = evaluate_highz_canary_waveform({"time": [0.0, 1e-7], "v(n1)": [1.0, 1.0]})
            self.assertEqual(r_insuff["status"], "FAIL_INSUFFICIENT_SAMPLES")
            # 8. Truncated horizon (t_end = 10ns < 99ns) -> FAIL_HORIZON via run_highz_canary
            cdeck = Path(tmp) / "canary.sp"
            cdeck.write_text("* stub\n.end\n")
            with mock.patch("osb.guest.make_container_exec_fn") as m_exec:
                m_exec.return_value = lambda *a: {
                    "status": "OK",
                    "wall_s": 0.1,
                    "waveform": {"time": [0.0, 1e-9, 1e-8], "v(n1)": [1.0, 1.0, 1.0]},
                }
                res = run_highz_canary(
                    engine_id="zams", runtime="docker", run_id="r1", image="img",
                    canary_deck_path=cdeck, threads=1, cpus=1, memory_gb=1,
                    exec_wrapper=None, tmp_parent=None,
                )
                self.assertFalse(res["passed"])
                self.assertEqual(res["status"], "FAIL_HORIZON")

                m_exec.return_value = lambda *a: {
                    "status": "OK",
                    "wall_s": 0.1,
                    "waveform": {"time": [0.0, 5e-10, 5e-8, 1e-7], "v(n1)": [1.0, 1.0, 0.9999, 0.9998]},
                }
                res2 = run_highz_canary(
                    engine_id="zams", runtime="docker", run_id="r1", image="img",
                    canary_deck_path=cdeck, threads=1, cpus=1, memory_gb=1,
                    exec_wrapper=None, tmp_parent=None,
                )
                self.assertTrue(res2["passed"])
                self.assertEqual(res2["status"], "PASS")

    def test_stage_sky130_pdk_zstd_extraction_cleanup_and_marker(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tdir = Path(tmp)
            tar_buf = io.BytesIO()
            with tarfile.open(fileobj=tar_buf, mode="w") as tf:
                data = b"* sky130 lib stub\n"
                info = tarfile.TarInfo("sky130A/libs.tech/ngspice/sky130.lib.spice")
                info.size = len(data)
                tf.addfile(info, io.BytesIO(data))
            zst_path = tdir / "common.tar.zst"
            subprocess.run(["zstd", "-q", "-o", str(zst_path)], input=tar_buf.getvalue(), check=True)
            sha = hashlib.sha256(zst_path.read_bytes()).hexdigest()

            manifest = {
                "pdk": {
                    "archives": [{"name": "common.tar.zst", "url": zst_path.as_uri(), "sha256": sha}]
                }
            }
            stage_root = tdir / "stage"
            pdk_dir = stage_sky130_pdk(manifest, stage_root)
            self.assertTrue((pdk_dir / "sky130A/libs.tech/ngspice/sky130.lib.spice").is_file())
            self.assertTrue((stage_root / ".osb4_sky130_staged.json").is_file())
            # Compressed archive temp dir MUST be cleaned up after extraction!
            self.assertFalse((stage_root / "sky130-archives").exists())

            # Second call hits marker cache without re-fetching
            pdk_dir2 = stage_sky130_pdk(manifest, stage_root)
            self.assertEqual(pdk_dir2, pdk_dir)

    def test_large_split_phase_cli_handoff_a_a2_b_c_and_merge_large(self) -> None:
        """End-to-end CLI regression test: PHASE_A -> prior_ref_waveforms.json -> A2/B/C -> v04-merge-large."""
        with tempfile.TemporaryDirectory() as tmp:
            tdir = Path(tmp)
            # Minimal valid SKY130 PDK stub + synthetic Clean-DC deck
            pdk_dir = tdir / "pdk"
            (pdk_dir / "sky130A/libs.tech/ngspice").mkdir(parents=True)
            (pdk_dir / "sky130A/libs.tech/ngspice/sky130.lib.spice").write_text("* stub\n")

            deck_cache = tdir / "decks_cache"
            deck_cache.mkdir()
            asset_bytes = b"* synth large deck\nV1 v_out 0 1.8\nR1 v_out 0 1k\n.end\n"
            (deck_cache / "sky-synth-rc-pex.spice").write_bytes(asset_bytes)
            asset_sha = hashlib.sha256(asset_bytes).hexdigest()

            manifest = {
                "schema_version": "osb/4",
                "suite_id": "sky130-large-v0.4",
                "track": "large",
                "pdk_id": "sky130",
                "roster": ["ngspice-47", "ohmic", "zams"],
                "decks": [{
                    "deck_id": "sky-synth-rc-pex",
                    "deck_sha256": asset_sha,
                    "raw_url": "https://example.invalid/unused.spice",
                    "top_subckt": None,
                    "probe_nodes": ["v_out"],
                    "stop_s": 1e-7,
                    "tmax_s": 1e-9,
                    "v_gate_abs": 0.05,
                    "stimulus": "* stim",
                    "static_audit": {"disposition": "CORE"},
                }],
            }
            manifest_p = tdir / "manifest.json"
            manifest_p.write_text(json.dumps(manifest), encoding="utf-8")
            img_map = tdir / "images.json"
            img_map.write_text(json.dumps({"ngspice-47": "img1", "ohmic": "img2", "zams": "img3"}), encoding="utf-8")
            calib_stub = tdir / "calib"
            calib_stub.write_text("#!/bin/sh\nexit 0\n")

            def _fake_exec_factory(*, engine_images, **kwargs):
                def _exec(eid: str, phase: str, ridx: int):
                    if phase == "CANARY":
                        return {"status": "OK", "wall_s": 0.05, "waveform": {"time": [0.0, 1e-9, 1e-7], "v(n1)": [1.0, 1.0, 0.9999]}}
                    w = {"ngspice-47": 12.0, "ohmic": 9.0, "zams": 8.0}[eid]
                    return {
                        "status": "OK",
                        "wall_s": w,
                        "waveform": {"time": [0.0, 5e-8, 1e-7], "v(v_out)": [1.8, 1.8, 1.8], "v_out": [1.8, 1.8, 1.8]},
                    }
                return _exec

            fake_calib_v3 = {
                "calib_version": 3,
                "pinned_cpu": 0,
                "anon_hugepages_kb": 0,
                "iters": 5,
                "cpu_compute_ns": 10.0,
                "pointer_chase_ns": 12.0,
                "l3_chase_ns": 12.0,
                "dram_chase_ns": 120.0,
                "stream_triad_gbs": 42.0,
                "thp": "madvise",
                "quick": False,
                "cpu_samples_ns": [10.0, 10.02, 9.98, 10.01, 9.99],
                "l3_samples_ns": [12.0] * 5,
                "dram_samples_ns": [120.0] * 5,
                "triad_samples_gbs": [42.0, 41.8, 42.1, 41.9, 42.2],
            }
            with (
                mock.patch("osb.guest.make_container_exec_fn", side_effect=_fake_exec_factory),
                mock.patch("osb.guest.run_host_calib_probe_v3", return_value=fake_calib_v3),
            ):
                # 1. PHASE_A_REFERENCE via CLI -> must write prior_ref_waveforms.json + complete.done!
                out_a = tdir / "out_a"
                rc_a = cli_main([
                    "run-vm",
                    "--manifest", str(manifest_p),
                    "--campaign-id", "camp-large-cli",
                    "--vm-id", "vm-a",
                    "--phase-role", "PHASE_A_REFERENCE",
                    "--out-dir", str(out_a),
                    "--work-dir", str(tdir / "work_a"),
                    "--pdk-stage-dir", str(tdir / "stage_a"),
                    "--image-map", str(img_map),
                    "--pdk-dir", str(pdk_dir),
                    "--deck-cache-dir", str(deck_cache),
                    "--calib-bin", str(calib_stub),
                    "--repo-root", str(REPO_ROOT),
                ])
                self.assertEqual(rc_a, 0)
                done_a = json.loads((out_a / "complete.done").read_text(encoding="utf-8"))
                wf_path = out_a / done_a["ref_waveforms_file"]
                self.assertTrue(wf_path.is_file())
                bundle_a = out_a / done_a["phase_bundle_file"]
                self.assertTrue(bundle_a.is_file())

                # 2. PHASE_A2_SELFCONV, PHASE_B_DEFAULT, PHASE_C_TIMED_EXCLUSIVE via CLI
                bundles = {"PHASE_A_REFERENCE": bundle_a}
                for role, vid in [
                    ("PHASE_A2_SELFCONV", "vm-a2"),
                    ("PHASE_B_DEFAULT", "vm-b"),
                    ("PHASE_C_TIMED_EXCLUSIVE", "vm-c"),
                ]:
                    od = tdir / f"out_{vid}"
                    rc = cli_main([
                        "run-vm",
                        "--manifest", str(manifest_p),
                        "--campaign-id", "camp-large-cli",
                        "--vm-id", vid,
                        "--phase-role", role,
                        "--prior-ref-waveforms", str(wf_path),
                        "--out-dir", str(od),
                        "--work-dir", str(tdir / f"work_{vid}"),
                        "--image-map", str(img_map),
                        "--pdk-dir", str(pdk_dir),
                        "--deck-cache-dir", str(deck_cache),
                        "--calib-bin", str(calib_stub),
                        "--repo-root", str(REPO_ROOT),
                    ])
                    self.assertEqual(rc, 0)
                    done_r = json.loads((od / "complete.done").read_text(encoding="utf-8"))
                    bundles[role] = od / done_r["phase_bundle_file"]

                # 3. merge-large via CLI -> byte-identical replay verified!
                merged_dir = tdir / "merged_large"
                rc_m = cli_main([
                    "merge-large",
                    "--campaign-id", "camp-large-cli",
                    "--suite-id", "sky130-large-v0.4",
                    "--phase-a", str(bundles["PHASE_A_REFERENCE"]),
                    "--phase-a2", str(bundles["PHASE_A2_SELFCONV"]),
                    "--phase-b", str(bundles["PHASE_B_DEFAULT"]),
                    "--phase-c", str(bundles["PHASE_C_TIMED_EXCLUSIVE"]),
                    "--out-dir", str(merged_dir),
                    "--lineage", str(REPO_ROOT / "LINEAGE.toml"),
                ])
                self.assertEqual(rc_m, 0)
                self.assertTrue((merged_dir / "SUMMARY.md").is_file())
                self.assertTrue((merged_dir / "STATIC_AUDIT.md").is_file())
                self.assertTrue((merged_dir / "consensus_report.json").is_file())

    def test_run_highz_canary_retries_only_infra_invalid(self) -> None:
        from unittest import mock
        from osb.guest import run_highz_canary

        good_wf = {"time": [0.0, 1e-10, 50e-9, 100e-9], "v(n1)": [0.0, 1.0, 1.0, 1.0]}
        droop_wf = {"time": [1e-11, 50e-9, 100e-9], "v(n1)": [1.0, 0.995, 0.990]}

        calls_infra: list[int] = []
        def fake_exec_infra(_eng: str, _phase: str, rep: int) -> dict:
            calls_infra.append(rep)
            if rep == 0:
                return {"status": "INFRA_INVALID", "error": "cold mount gap"}
            return {"status": "OK", "wall_s": 0.02, "waveform": good_wf}

        with mock.patch("osb.guest.make_container_exec_fn", return_value=fake_exec_infra) as m_mk:
            res = run_highz_canary(
                engine_id="electronsim",
                runtime="docker",
                run_id="r1",
                image="img",
                canary_deck_path=Path("/tmp/c.sp"),
                threads=4,
                cpus=4,
                memory_gb=4,
                exec_wrapper=None,
                tmp_parent=None,
            )
            self.assertTrue(res["passed"])
            self.assertEqual(calls_infra, [0, 1])
            self.assertEqual(m_mk.call_args.kwargs.get("startup_overhead_s"), 5.0)

        calls_droop: list[int] = []
        def fake_exec_droop(_eng: str, _phase: str, rep: int) -> dict:
            calls_droop.append(rep)
            return {"status": "OK", "wall_s": 0.02, "waveform": droop_wf}

        with mock.patch("osb.guest.make_container_exec_fn", return_value=fake_exec_droop):
            res2 = run_highz_canary(
                engine_id="cheater",
                runtime="docker",
                run_id="r2",
                image="img",
                canary_deck_path=Path("/tmp/c.sp"),
                threads=4,
                cpus=4,
                memory_gb=4,
                exec_wrapper=None,
                tmp_parent=None,
            )
            self.assertFalse(res2["passed"])
            self.assertEqual(res2["status"], "FAIL_DROOP")
            self.assertEqual(calls_droop, [0])


if __name__ == "__main__":
    unittest.main()
