# SPDX-License-Identifier: Apache-2.0
"""Comprehensive unit tests for osb/4 End-to-End VM Execution Driver (osb/v04_vm_driver.py)."""
from __future__ import annotations

import hashlib
import itertools
import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from osb.static_audit import audit_spice_deck
from osb.v04_replay import replay_osb4_from_files
from osb.v04_vm_driver import (
    _validate_osb_exec_meta,
    make_container_exec_fn,
    make_raw_waveform_compare_fn,
    parse_calib_probe_output,
    run_osb4_vm_job,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
LINEAGE_PATH = REPO_ROOT / "LINEAGE.toml"


class TestOsb4VmDriver(unittest.TestCase):
    def _write_clean_and_quarantined_decks(self, tdir: Path) -> tuple[Path, Path]:
        clean = tdir / "clean_inv.sp"
        clean.write_text(
            "* clean SKY130 inverter\n"
            "Vdd vdd 0 1.8\n"
            "Vin in 0 0.9\n"
            "X1 out in vdd vdd sky130_fd_pr__pfet_01v8 w=1.0 l=0.15\n"
            "X2 out in 0 0 sky130_fd_pr__nfet_01v8 w=0.5 l=0.15\n"
            "C1 out 0 10f\n"
            ".tran 1n 10n\n"
            ".end\n",
            encoding="utf-8",
        )
        dead_cap = tdir / "dead_cap_island.sp"
        dead_cap.write_text(
            "* deck with disconnected dead parasitic cap island\n"
            "Vdd vdd 0 1.8\n"
            "Vin in 0 0.9\n"
            "X1 out in vdd vdd sky130_fd_pr__pfet_01v8 w=1.0 l=0.15\n"
            "X2 out in 0 0 sky130_fd_pr__nfet_01v8 w=0.5 l=0.15\n"
            "Cdead orphan_a orphan_b 2f\n"
            ".tran 1n 10n\n"
            ".end\n",
            encoding="utf-8",
        )
        return clean, dead_cap

    def test_full_vm_e2e_quarantine_canary_dedup_and_live_vs_replay(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tdir = Path(td)
            clean_p, dead_p = self._write_clean_and_quarantined_decks(tdir)
            out_dir = tdir / "vm_out"

            executed_decks: set[str] = set()
            executed_engines: set[str] = set()

            def canary_fn(eid: str) -> dict:
                if eid == "zams":
                    return {"passed": False, "droop_v": 0.42}
                return {"passed": True, "droop_v": 0.0}

            base_t = [0.0, 1e-9, 2e-9, 3e-9, 4e-9]
            base_v = [0.0, 0.5, 1.2, 1.8, 1.8]
            walls = {"ngspice-47": 12.0, "xyce": 18.0, "ohmic": 8.0, "sumac": 6.0}

            def exec_fn_factory(dspec: dict):
                executed_decks.add(dspec["deck_id"])

                def _exec(eid: str, phase: str, _ridx: int) -> dict:
                    executed_engines.add(eid)
                    offset = 0.001 if eid == "ohmic" else (0.002 if eid == "xyce" else 0.0)
                    return {
                        "status": "OK",
                        "wall_s": walls[eid] + (0.5 if phase == "DEFAULT" else 0.0),
                        "waveform": {"time": base_t, "v(out)": [v + offset for v in base_v]},
                    }

                return _exec

            cmp_fn = make_raw_waveform_compare_fn(["out"], v_gate_abs=0.05, expected_stop_s=4e-9)

            res = run_osb4_vm_job(
                campaign_id="v04-sky130-test",
                suite_id="sky130-core-v0.4-test",
                vm_id="v04-sky130-core-01",
                track="core",
                roster=["ngspice-47", "xyce", "ohmic", "sumac", "zams"],
                decks=[
                    {"deck_id": "clean-inv", "pdk": "sky130", "deck_path": clean_p},
                    {"deck_id": "dead-cap", "pdk": "sky130", "deck_path": dead_p},
                ],
                lineage_path=LINEAGE_PATH,
                out_dir=out_dir,
                canary_fn=canary_fn,
                exec_fn_factory=exec_fn_factory,
                compare_fn_factory=lambda _d: cmp_fn,
                calib_fn=lambda: 68.5,
                default_same_as_recommended={"ohmic": True},
            )

            self.assertEqual(executed_decks, {"clean-inv"})
            self.assertNotIn("zams", executed_engines)
            self.assertEqual(res["manifest"]["canary_gate_statuses"]["zams"], "CANARY_DISQUALIFIED")
            self.assertTrue(res["manifest"]["self_replay_verified"])
            self.assertTrue(res["manifest"]["live_vs_replay_verified"])

            manifest = json.loads((out_dir / "vm_manifest.json").read_text(encoding="utf-8"))
            for fname, expected_sha in manifest["artifacts_sha256"].items():
                got_sha = hashlib.sha256((out_dir / fname).read_bytes()).hexdigest()
                self.assertEqual(got_sha, expected_sha, f"SHA mismatch on {fname}")

            rep = replay_osb4_from_files(out_dir / "replay_inputs.json", lineage_path=LINEAGE_PATH, published_dir=out_dir)
            drow = json.loads(rep["report_json"])["decks"][0]
            self.assertEqual(drow["consensus"]["quorum_tier"], "STRONG_CONSENSUS")
            self.assertEqual(drow["phase_c_scored"]["rows"]["zams"]["verdict"], "CANARY_DISQUALIFIED")
            self.assertTrue(drow["default_rows"]["ohmic"]["deduplicated"])
            self.assertFalse(drow["default_rows"]["sumac"]["deduplicated"])

    def test_all_disqualified_all_unsupported_and_all_quarantined_edge_cases(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tdir = Path(td)
            clean_p, dead_p = self._write_clean_and_quarantined_decks(tdir)

            # 1) All Canary-disqualified still records non-empty calib_blocks and passes live-vs-replay!
            res_all_can = run_osb4_vm_job(
                campaign_id="v04-all-can",
                suite_id="sky130-core-v0.4-test",
                vm_id="v1",
                track="core",
                roster=["ngspice-47", "ohmic"],
                decks=[{"deck_id": "clean-inv", "pdk": "sky130", "deck_path": clean_p}],
                lineage_path=LINEAGE_PATH,
                out_dir=tdir / "all_can",
                canary_fn=lambda _e: {"passed": False, "droop_v": 0.9},
                exec_fn_factory=lambda _d: (lambda _e, _p, _r: self.fail("should never execute")),
                compare_fn_factory=lambda _d: (lambda _a, _b: 0.0),
                calib_fn=lambda: 68.0,
            )
            self.assertTrue(res_all_can["manifest"]["live_vs_replay_verified"])
            self.assertEqual(len(res_all_can["deck_results"][0]["calib_blocks"]), 1)

            # 2) All UNSUPPORTED_PDK (sumac + neospice on ihp-sg13g2) passes live-vs-replay cleanly!
            res_all_unsup = run_osb4_vm_job(
                campaign_id="v04-all-unsup",
                suite_id="ihp-sg13g2-core-v0.4",
                vm_id="v2",
                track="core",
                roster=["sumac", "neospice"],
                decks=[{"deck_id": "clean-inv", "pdk": "ihp-sg13g2", "deck_path": clean_p}],
                lineage_path=LINEAGE_PATH,
                out_dir=tdir / "all_unsup",
                canary_fn=lambda _e: {"passed": True, "droop_v": 0.0},
                exec_fn_factory=lambda _d: (lambda _e, _p, _r: self.fail("should never execute")),
                compare_fn_factory=lambda _d: (lambda _a, _b: 0.0),
                calib_fn=lambda: 68.0,
            )
            self.assertTrue(res_all_unsup["manifest"]["live_vs_replay_verified"])

            # 3) All decks quarantined preserves STATIC_AUDIT.md before raising ValueError!
            all_q_dir = tdir / "all_quarantined"
            with self.assertRaisesRegex(ValueError, "STATIC_AUDIT.md saved"):
                run_osb4_vm_job(
                    campaign_id="v04-all-q",
                    suite_id="sky130-core-v0.4-test",
                    vm_id="v3",
                    track="core",
                    roster=["ngspice-47"],
                    decks=[{"deck_id": "dead-cap", "pdk": "sky130", "deck_path": dead_p}],
                    lineage_path=LINEAGE_PATH,
                    out_dir=all_q_dir,
                    canary_fn=lambda _e: {"passed": True},
                    exec_fn_factory=lambda _d: (lambda _e, _p, _r: self.fail("should never execute")),
                    compare_fn_factory=lambda _d: (lambda _a, _b: 0.0),
                    calib_fn=lambda: 68.0,
                )
            self.assertTrue((all_q_dir / "STATIC_AUDIT.md").is_file())
            self.assertIn("QUARANTINE_DEAD_CAP_ISLAND", (all_q_dir / "STATIC_AUDIT.md").read_text(encoding="utf-8"))

    def test_stale_static_audit_one_sided_calib_and_guards(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tdir = Path(td)
            clean_p, _ = self._write_clean_and_quarantined_decks(tdir)
            srec = audit_spice_deck(clean_p, pdk="sky130", deck_id="clean-inv")
            # Tamper deck on disk after audit -> stale static_audit MUST FAIL!
            clean_p.write_text(clean_p.read_text(encoding="utf-8") + "* modified\n", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "stale static_audit"):
                run_osb4_vm_job(
                    campaign_id="v04-stale",
                    suite_id="sky130-core-v0.4-test",
                    vm_id="v1",
                    track="core",
                    roster=["ngspice-47"],
                    decks=[{"deck_id": "clean-inv", "pdk": "sky130", "deck_path": clean_p, "static_audit": srec}],
                    lineage_path=LINEAGE_PATH,
                    out_dir=tdir / "o_stale",
                    canary_fn=lambda _e: {"passed": True},
                    exec_fn_factory=lambda _d: (lambda _e, _p, _r: {"status": "OK"}),
                    compare_fn_factory=lambda _d: (lambda _a, _b: 0.0),
                    calib_fn=lambda: 68.0,
                )

            # One-sided missing calib (before=68.0, after=None) matches replay symmetrically!
            wf = {"time": [0.0, 1e-9, 2e-9], "v(out)": [0.0, 0.9, 1.8]}
            calib_seq = itertools.chain([68.0, None, 68.0, 85.0], itertools.repeat(68.0))
            res = run_osb4_vm_job(
                campaign_id="v04-onesided",
                suite_id="sky130-core-v0.4-test",
                vm_id="v1",
                track="core",
                roster=["ngspice-47", "xyce", "ohmic"],
                decks=[{"deck_id": "clean-inv", "pdk": "sky130", "deck_path": clean_p}],
                lineage_path=LINEAGE_PATH,
                out_dir=tdir / "o_onesided",
                canary_fn=lambda _e: {"passed": True, "droop_v": 0.0},
                exec_fn_factory=lambda _d: (lambda _e, _p, _r: {"status": "OK", "wall_s": 5.0, "waveform": wf}),
                compare_fn_factory=lambda _d: make_raw_waveform_compare_fn(["out"]),
                calib_fn=lambda: next(calib_seq),
                max_calib_retries=1,
            )
            self.assertTrue(res["deck_results"][0]["host_unstable"])
            self.assertTrue(res["manifest"]["live_vs_replay_verified"])

            # Refuses frozen v0.3, track='large', and missing calib_fn (isolated with valid suite_id)
            with self.assertRaisesRegex(ValueError, "forbidden"):
                run_osb4_vm_job(
                    campaign_id="bad", suite_id="sky130-core-v0.3", vm_id="v1", track="core",
                    roster=["ngspice-47"], decks=[{"deck_id": "clean-inv", "pdk": "sky130", "deck_path": clean_p}],
                    lineage_path=LINEAGE_PATH, out_dir=tdir / "o1",
                    canary_fn=lambda _e: {"passed": True}, exec_fn_factory=lambda _d: (lambda _e, _p, _r: {}),
                    compare_fn_factory=lambda _d: (lambda _a, _b: 0.0), calib_fn=lambda: 1.0,
                )
            with self.assertRaisesRegex(ValueError, "track='core' only"):
                run_osb4_vm_job(
                    campaign_id="bad", suite_id="sky130-large-v0.4", vm_id="v1", track="large",
                    roster=["ngspice-47"], decks=[{"deck_id": "clean-inv", "pdk": "sky130", "deck_path": clean_p}],
                    lineage_path=LINEAGE_PATH, out_dir=tdir / "o2",
                    canary_fn=lambda _e: {"passed": True}, exec_fn_factory=lambda _d: (lambda _e, _p, _r: {}),
                    compare_fn_factory=lambda _d: (lambda _a, _b: 0.0), calib_fn=lambda: 1.0,
                )
            with self.assertRaisesRegex(ValueError, "calib_fn is mandatory"):
                run_osb4_vm_job(
                    campaign_id="bad", suite_id="sky130-core-v0.4-test", vm_id="v1", track="core",
                    roster=["ngspice-47"], decks=[{"deck_id": "clean-inv", "pdk": "sky130", "deck_path": clean_p}],
                    lineage_path=LINEAGE_PATH, out_dir=tdir / "o3",
                    canary_fn=lambda _e: {"passed": True}, exec_fn_factory=lambda _d: (lambda _e, _p, _r: {}),
                    compare_fn_factory=lambda _d: (lambda _a, _b: 0.0), calib_fn=None,  # type: ignore[arg-type]
                )

    def test_container_exec_argv_osb_exec_timeout_cleanup_exit_codes_and_self_conv(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tdir = Path(td)
            deck = tdir / "d.sp"
            deck.write_text("* base\n.tran 1n 10n\n.end\n", encoding="utf-8")
            sc_same = tdir / "d_same.sp"
            sc_same.write_text("* base\n.tran 1n 10n\n.end\n", encoding="utf-8")
            sc_half = tdir / "d_half.sp"
            sc_half.write_text("* half tmax\n.tran 1n 10n 0 0.5n\n.end\n", encoding="utf-8")
            wrapper = tdir / "osb-exec"
            wrapper.write_bytes(b"#!/bin/sh\n")

            # Identical self_conv_deck_path MUST FAIL CLOSED!
            with self.assertRaisesRegex(ValueError, "must differ from deck_path"):
                make_container_exec_fn(
                    runtime="docker", run_id="r1", engine_images={"ohmic": "img"},
                    engine_settings={"ohmic": {"REFERENCE": "gear-1e-4", "SELF_CONV_TMAX2": "gear-1e-4"}},
                    deck_path=deck, self_conv_deck_path=sc_same, raw_parser_fn=lambda _p: None,
                )

            # Real osb-exec invocation + nonce verification + --osdi pass-through + distinct SELF_CONV_TMAX2 deck
            seen_argvs: list[list[str]] = []

            def fake_run(argv, **kw):
                seen_argvs.append(list(argv))
                if argv[1] == "ps":
                    # First ps returns a leftover container ID; second ps confirms cleaned up
                    if len([a for a in seen_argvs if a[1] == "ps"]) == 1:
                        return subprocess.CompletedProcess(argv, 0, stdout="deadbeef1234\n", stderr="")
                    return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")
                if argv[1] == "rm":
                    return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")
                # Extract nonce & meta/work dirs from mounts
                nonce = next(a.split("=", 1)[1] for a in argv if a.startswith("OSB_EXEC_NONCE="))
                meta_mnt = next(a.split(":", 1)[0] for a in argv if ":/work/meta" in a)
                run_mnt = next(a.split(":", 1)[0] for a in argv if ":/work/run" in a)
                Path(meta_mnt, "exec.json").write_text(
                    json.dumps({"nonce": nonce, "exec_wall_s": 0.001, "exit_code": 0, "cgroup_oom_kill": 0}),
                    encoding="utf-8",
                )
                Path(run_mnt, "out.raw").write_bytes(b"RAWDATA")
                return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")

            ex = make_container_exec_fn(
                runtime="docker",
                run_id="r_live",
                engine_images={"zams": "img-zams"},
                engine_settings={"zams": {"REFERENCE": "default", "SELF_CONV_TMAX2": "default"}},
                deck_path=deck,
                self_conv_deck_path=sc_half,
                engine_extra_args={"zams": ["--osdi", "/osdi/psp103.osdi"]},
                raw_parser_fn=lambda _p: {"time": [0.0, 1.0], "out": [0.0, 1.0]},
                exec_wrapper=wrapper,
            )
            with mock.patch("subprocess.run", side_effect=fake_run):
                rr = ex("zams", "SELF_CONV_TMAX2", 0)
            self.assertEqual(rr["status"], "OK")
            self.assertAlmostEqual(rr["wall_s"], 0.001)
            cmd = seen_argvs[0]
            self.assertIn("--entrypoint", cmd)
            self.assertIn("/usr/local/bin/osb-exec", cmd)
            self.assertIn("/work/deck/d_half.sp", cmd)
            self.assertIn("--osdi", cmd)

            # Bad osb-exec metadata (wrong nonce, bool cgroup_oom_kill=True, str cgroup_oom_kill, exit_code mismatch) -> INFRA_INVALID!
            for bad_meta_fn in (
                lambda n: {"nonce": "wrong", "exec_wall_s": 0.001, "exit_code": 0, "cgroup_oom_kill": 0},
                lambda n: {"nonce": n, "exec_wall_s": 0.001, "exit_code": 0, "cgroup_oom_kill": True},
                lambda n: {"nonce": n, "exec_wall_s": 0.001, "exit_code": 0, "cgroup_oom_kill": "1"},
                lambda n: {"nonce": n, "exec_wall_s": 0.001, "exit_code": 1, "cgroup_oom_kill": 0},
            ):
                def fake_bad_meta(argv, _fn=bad_meta_fn, **kw):
                    nonce = next(a.split("=", 1)[1] for a in argv if a.startswith("OSB_EXEC_NONCE="))
                    meta_mnt = next(a.split(":", 1)[0] for a in argv if ":/work/meta" in a)
                    Path(meta_mnt, "exec.json").write_text(json.dumps(_fn(nonce)), encoding="utf-8")
                    return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")
                with mock.patch("subprocess.run", side_effect=fake_bad_meta):
                    bm = ex("zams", "REFERENCE", 0)
                self.assertEqual(bm["status"], "INFRA_INVALID")

            # Boundary check on max_overhead_s default=2.0s (matches host_runner.py:516)
            mpath = tdir / "meta_boundary.json"
            mpath.write_text(json.dumps({"nonce": "abc", "exec_wall_s": 1.0, "exit_code": 0, "cgroup_oom_kill": 0}), encoding="utf-8")
            ok_m, ok_err = _validate_osb_exec_meta(mpath, expected_nonce="abc", outer_wall_s=2.5, rc=0)
            self.assertIsNotNone(ok_m)
            self.assertIsNone(ok_err)
            bad_m, bad_err = _validate_osb_exec_meta(mpath, expected_nonce="abc", outer_wall_s=4.0, rc=0)
            self.assertIsNone(bad_m)
            self.assertIn("excessive outer-vs-exec gap", str(bad_err))

            # Timeout triggers portable docker ps -aq --filter + docker rm -f <cid> (NEVER docker rm --filter!)
            seen_argvs.clear()
            def fake_timeout(argv, **kw):
                seen_argvs.append(list(argv))
                if argv[1] == "run":
                    raise subprocess.TimeoutExpired(argv, 10)
                if argv[1] == "ps":
                    cnt = len([a for a in seen_argvs if a[1] == "ps"])
                    return subprocess.CompletedProcess(argv, 0, stdout="cid999\n" if cnt == 1 else "", stderr="")
                return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")

            with mock.patch("subprocess.run", side_effect=fake_timeout):
                tr = ex("zams", "REFERENCE", 0)
            self.assertEqual(tr["status"], "TIMEOUT")
            rm_cmds = [a for a in seen_argvs if a[1] == "rm"]
            self.assertEqual(len(rm_cmds), 1)
            self.assertEqual(rm_cmds[0], ["docker", "rm", "-f", "cid999"])

            # Failed cleanup `ps` OR lingering container after `rm -f` MUST FAIL CLOSED (raise ValueError)!
            def fake_ps_fail(argv, **kw):
                if argv[1] == "run":
                    raise subprocess.TimeoutExpired(argv, 10)
                return subprocess.CompletedProcess(argv, 1, stdout="", stderr="daemon error")
            with mock.patch("subprocess.run", side_effect=fake_ps_fail):
                with self.assertRaisesRegex(ValueError, "ps failed during cleanup"):
                    ex("zams", "REFERENCE", 0)

            def fake_leftover(argv, **kw):
                if argv[1] == "run":
                    raise subprocess.TimeoutExpired(argv, 10)
                if argv[1] == "ps":
                    return subprocess.CompletedProcess(argv, 0, stdout="still_alive\n", stderr="")
                return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")
            with mock.patch("subprocess.run", side_effect=fake_leftover):
                with self.assertRaisesRegex(ValueError, "failed cleaning up timed-out containers"):
                    ex("zams", "REFERENCE", 0)

            # Exit code classification: 137 -> OOM, 125/-9 -> INFRA_INVALID, 139 -> CRASH, corrupt raw -> CORRUPT_WAVEFORM
            ex_nowrap = make_container_exec_fn(
                runtime="podman",
                run_id="r_codes",
                engine_images={"ohmic": "img-ohmic"},
                engine_settings={"ohmic": {"REFERENCE": "gear-1e-4"}},
                deck_path=deck,
                raw_parser_fn=lambda _p: (_ for _ in ()).throw(RuntimeError("bad raw")),
            )
            for code, expected in [(137, "OOM"), (125, "INFRA_INVALID"), (-9, "INFRA_INVALID"), (139, "CRASH")]:
                with mock.patch("subprocess.run", return_value=subprocess.CompletedProcess(["podman"], code, "", "err")):
                    r = ex_nowrap("ohmic", "REFERENCE", 0)
                    self.assertEqual(r["status"], expected, f"rc={code}")

            def fake_corrupt_raw(argv, **kw):
                run_mnt = next(a.split(":", 1)[0] for a in argv if ":/work/run" in a)
                Path(run_mnt, "out.raw").write_bytes(b"GARBAGE")
                return subprocess.CompletedProcess(argv, 0, "", "")

            with mock.patch("subprocess.run", side_effect=fake_corrupt_raw):
                rc_res = ex_nowrap("ohmic", "REFERENCE", 0)
            self.assertEqual(rc_res["status"], "CORRUPT_WAVEFORM")

            # Missing explicit phase setting MUST FAIL CLOSED (no silent default fallback!)
            with self.assertRaisesRegex(ValueError, "missing explicit setting"):
                ex_nowrap("ohmic", "RECOMMENDED", 0)

    def test_waveform_comparator_symmetry_monotonic_and_horizon_guards(self) -> None:
        cmp_fn = make_raw_waveform_compare_fn(["out"], v_gate_abs=0.10, expected_stop_s=2.0)
        wf_a = {"time": [0.0, 1.0, 2.0], "v(out)": [0.0, 0.5, 1.0]}
        wf_b = {"time": [0.0, 0.5, 2.0], "out": [0.0, 0.3, 1.02]}
        self.assertEqual(cmp_fn(wf_a, wf_a), 0.0)
        self.assertAlmostEqual(cmp_fn(wf_a, wf_b), cmp_fn(wf_b, wf_a), places=12)

        # Truncated early-stop AND late-start tail-only ([1.99, 2.0]) waveforms MUST FAIL!
        wf_trunc = {"time": [0.0, 1.0], "out": [0.0, 0.5]}
        with self.assertRaisesRegex(ValueError, "truncated simulation horizon"):
            cmp_fn(wf_a, wf_trunc)
        cmp_auto = make_raw_waveform_compare_fn(["out"], v_gate_abs=0.10)
        with self.assertRaisesRegex(ValueError, "truncated simulation horizon"):
            cmp_auto(wf_a, wf_trunc)
        wf_tail_only = {"time": [1.99, 2.0], "out": [0.995, 1.0]}
        with self.assertRaisesRegex(ValueError, "insufficient time-span coverage"):
            cmp_auto(wf_a, wf_tail_only)
        with self.assertRaisesRegex(ValueError, "insufficient time-span coverage"):
            cmp_fn(wf_a, wf_tail_only)

        # Backward / duplicate timestamps MUST FAIL!
        with self.assertRaisesRegex(ValueError, "strictly monotonic"):
            cmp_auto(wf_a, {"time": [0.0, 2.0, 1.0, 2.0], "out": [0.0, 0.5, 0.5, 1.0]})
        with self.assertRaisesRegex(ValueError, "strictly monotonic"):
            cmp_auto(wf_a, {"time": [0.0, 1.0, 1.0, 2.0], "out": [0.0, 0.5, 0.5, 1.0]})

        # NaN or missing node MUST FAIL!
        with self.assertRaises(ValueError):
            cmp_auto(wf_a, {"time": [0.0, 2.0], "out": [0.0, float("nan")]})
        with self.assertRaises(ValueError):
            cmp_auto(wf_a, {"time": [0.0, 2.0], "v(other)": [0.0, 1.0]})

    def test_calib_v2_json_parser_strict_and_fail_closed(self) -> None:
        sample = (
            '{"calib_version":2,"pointer_chase_ns":14.2,"l3_chase_ns":14.2,'
            '"dram_chase_ns":68.5,"stream_triad_gbs":31.4,"thp":"madvise","quick":false}\n'
        )
        self.assertAlmostEqual(parse_calib_probe_output(sample), 68.5)
        self.assertAlmostEqual(parse_calib_probe_output(sample, metric="stream_triad_gbs"), 31.4)
        self.assertAlmostEqual(parse_calib_probe_output("12.34\n"), 12.34)
        # Never mix units across metrics, never accept broken JSON / error text / negative numbers!
        self.assertIsNone(parse_calib_probe_output('{"calib_version":2,"l3_chase_ns":14.2}', metric="dram_chase_ns"))
        self.assertIsNone(parse_calib_probe_output('{"calib_version":2,"dram_chase_ns":'))
        self.assertIsNone(parse_calib_probe_output("ERROR: probe failed rc=127"))
        self.assertIsNone(parse_calib_probe_output("-5.0"))
        self.assertIsNone(parse_calib_probe_output("-5.0 ns"))
        self.assertIsNone(parse_calib_probe_output('{"dram_chase_ns": 0.0}'))
        self.assertIsNone(parse_calib_probe_output('{"dram_chase_ns": true}'))
        self.assertIsNone(parse_calib_probe_output(""))


if __name__ == "__main__":
    unittest.main()
