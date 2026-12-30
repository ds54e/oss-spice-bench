"""Unit tests for v0.1.2/v0.2 host_runner.py and container adapters (audited P0/P1 fixes)."""
# SPDX-License-Identifier: Apache-2.0
import errno
import importlib.machinery
import importlib.util
import os
from pathlib import Path
import tempfile
import unittest

import host_runner as hr

ROOT = Path(__file__).resolve().parent.parent


def _load_adapter_module(name):
    loader = importlib.machinery.SourceFileLoader(f"{name}_run", str(ROOT / "simulators" / name / "run"))
    spec_mod = importlib.util.spec_from_loader(f"{name}_run", loader)
    mod = importlib.util.module_from_spec(spec_mod)
    loader.exec_module(mod)
    return mod


class HostRunnerTests(unittest.TestCase):
    def test_load_all_v02_adapters_and_reject_disallowed_license(self):
        sims = ROOT / "simulators"
        for name in ("_canary", "ngspice-47", "zams", "xyce", "sansho", "ohmic", "sumac"):
            spec = hr.load_adapter(sims / name)
            self.assertEqual(spec.engine_id, name)
            self.assertTrue((sims / name / "Dockerfile").is_file())
            self.assertTrue((sims / name / "run").is_file())

        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            (d / "adapter.toml").write_text(
                'engine_id = "bad"\nadapter_version = "v0"\nlicense_engine = "MIT"\n'
                'model_backend = "x"\nsupports_threads = [1]\nsupports_pdks = ["sky130A"]\n'
            )
            (d / "MODEL_LICENSES.toml").write_text(
                '[[models]]\nname = "nc"\nspdx = "CC-BY-NC-4.0"\nmay_run = true\nmay_publish = false\n'
            )
            with self.assertRaisesRegex(ValueError, "disallowed"):
                hr.load_adapter(d)

    def test_parse_cpuset_and_container_cmd_isolation(self):
        self.assertEqual(hr.parse_cpuset("0"), {"cpu0"})
        self.assertEqual(hr.parse_cpuset("4-7"), {"cpu4", "cpu5", "cpu6", "cpu7"})
        self.assertEqual(hr.parse_cpuset("0,2,4-5"), {"cpu0", "cpu2", "cpu4", "cpu5"})
        with self.assertRaises(ValueError):
            hr.parse_cpuset("5-3")

        spec = hr.load_adapter(ROOT / "simulators" / "zams")
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp)
            deck = p / "d.sp"
            deck.write_text("* d\n")
            wrapper = p / "osb-exec"
            wrapper.write_bytes(b"ELF")
            cmd = hr.build_container_cmd(
                "podman", spec, deck_path=deck, out_dir=p, home_dir=p, pdk_dir=p,
                threads=8, setting="cx", memory_limit="12g", container_name="osb-test",
                exec_wrapper_path=wrapper, meta_dir=p, subcommand="dc",
            )
            self.assertNotIn("--rm", cmd)
            self.assertIn("--network=none", cmd)
            self.assertIn("--cpuset-cpus=0-7", cmd)
            self.assertIn("OMP_NUM_THREADS=8", cmd)
            self.assertIn("/work/meta/exec.json", cmd)
            self.assertIn("--subcommand", cmd)
            self.assertIn("dc", cmd)

    def test_adapters_use_execvp_and_fail_closed_on_unknown_setting(self):
        for name in ("ngspice-47", "zams", "xyce", "sansho", "ohmic", "sumac"):
            txt = (ROOT / "simulators" / name / "run").read_text()
            self.assertIn("os.execvp(", txt, f"{name}/run must use os.execvp()")
            self.assertIn("--setting", txt, f"{name}/run must accept --setting")

        ng = _load_adapter_module("ngspice-47")
        with self.assertRaises(SystemExit):
            ng.parse_setting("bogus-typo")
        zm = _load_adapter_module("zams")
        for bad in ("cx-bogus", "reltol-1e-99", "bogus-typo"):
            with self.assertRaises(SystemExit):
                zm.parse_zams_setting(bad)
        self.assertEqual(zm.parse_zams_setting("cx"), ["--preset", "cx"])
        xy = _load_adapter_module("xyce")
        with self.assertRaises(SystemExit):
            xy.parse_xyce_setting("-np 8")
        for rust_eng in ("ohmic", "sansho", "sumac"):
            mod = _load_adapter_module(rust_eng)
            with self.assertRaises(SystemExit):
                mod.inject_spice_options("t\n.end\n", "bogus-typo")

    def test_xyce_adapter_continuations_analyses_no_r_and_multi_opt_scale_guard(self):
        xy = _load_adapter_module("xyce")
        self.assertEqual(xy.parse_xyce_setting("reltol-1e-4-np8"), ("1e-4", None, 8))
        # Joins '+' continuation lines across comments/inline comments; .options before .tran is NOT .op!
        deck = (
            "title line\n"
            ".options gmin=1e-12\n"
            ".temp 27\n"
            "M1 d g 0 0 nfet\n"
            "* intervening comment\n"
            "+ w=1 l=2\n"
            ".tran 1n 10n\n"
            ".save v(a) $ inline comment\n"
            "+ v(b)\n"
            ".end\n"
        )
        adapted = xy.adapt_deck_for_xyce(deck, raw_path="/work/out/out.raw", reltol="1e-4", scale_m="1e-6")
        self.assertIn("M1 d g 0 0 nfet w=1 l=2", adapted)
        self.assertIn(".options parser scale=1e-6", adapted)
        self.assertIn(".options timeint reltol=1e-4", adapted)
        self.assertIn(".print tran format=raw file=/work/out/out.raw v(a) v(b)", adapted)
        self.assertNotIn(".dc ", adapted)
        # .op with optional 'dc=' keyword & .subckt V-source skipped; .op without top V-source keeps .op
        op_ad = xy.adapt_deck_for_xyce(
            "t\n.subckt foo a b\nVinner a b 0.5\n.ends\nV1 a 0 dc=1.8\nR1 a 0 1k\n.save i(V1)\n.op\n.end\n"
        )
        self.assertIn(".dc V1 1.8 1.8 1", op_ad)
        self.assertNotIn("Vinner 0.5", op_ad)
        self.assertIn(".print dc format=raw file=/work/out/out.raw i(V1)", op_ad)
        op_nosrc = xy.adapt_deck_for_xyce("t\nI1 0 a 1m\nR1 a 0 1k\n.op\n.end\n")
        self.assertIn(".op", op_nosrc)
        # Non-exact .print (.raw.bak, format=std, vectorless, or wrong-case .RAW) MUST NOT suppress our target RAW .print!
        p_bak = xy.adapt_deck_for_xyce(
            "t\n.tran 1n 10n\n.print tran format=raw file=/work/out/out.raw.bak v(a)\n.save v(a)\n.end\n",
            raw_path="/work/out/out.raw",
        )
        self.assertIn(".print tran format=raw file=/work/out/out.raw v(a)", p_bak)
        p_std = xy.adapt_deck_for_xyce(
            "t\n.tran 1n 10n\n.print tran format=std file=/work/out/out.raw v(a)\n.save v(a)\n.end\n",
            raw_path="/work/out/out.raw",
        )
        self.assertIn(".print tran format=raw file=/work/out/out.raw v(a)", p_std)
        self.assertNotIn("format=std", p_std)
        p_case = xy.adapt_deck_for_xyce(
            "t\n.tran 1n 10n\n.print tran format=raw file=/work/out/out.RAW v(a)\n.save v(a)\n.end\n",
            raw_path="/work/out/out.raw",
        )
        self.assertIn(".print tran format=raw file=/work/out/out.raw v(a)", p_case)
        # Bare SPICE3 ref-a .options translated to Xyce .options timeint
        ref_ad = xy.adapt_deck_for_xyce(
            "t\n.options method=trap reltol=3e-5 vntol=1e-6 abstol=1e-12 chgtol=1e-14\n.tran 1n 10n\n.save v(a)\n.end\n",
            raw_path="/work/out/out.raw",
        )
        self.assertIn(".options timeint method=trap reltol=3e-5 abstol=1e-12", ref_ad)
        # Detects .ac and .dc analyses properly (Step-0 parity!)
        ac_ad = xy.adapt_deck_for_xyce("ac\n.ac lin 1 1k 1k\n.save i(vx)\n", raw_path="/work/out/out.raw")
        self.assertIn(".print ac format=raw file=/work/out/out.raw i(vx)", ac_ad)
        self.assertIn(".end", ac_ad)
        # Multi-option .options card with scale=1u or 'scale = 1e-6' triggers double-scaling error!
        for bad_scale in (".options gmin=1e-12 scale=1u", ".option scale = 1e-6"):
            with self.assertRaises(SystemExit):
                xy.adapt_deck_for_xyce(f"t\n{bad_scale}\n.end\n", scale_m="1e-6")
        # Ensure '-r' is NOT passed to Xyce argv (would dump all nodes!)
        self.assertNotIn('"-r"', (ROOT / "simulators" / "xyce" / "run").read_text())

    def test_open_raw_safely_blocks_symlink_fifo_and_oversize(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp)
            secret = p / "secret.txt"
            secret.write_bytes(b"SECRET")
            link = p / "out.raw"
            os.symlink(secret, link)
            with self.assertRaisesRegex(ValueError, "symlink"):
                hr.open_raw_safely(link)

            fifo = p / "pipe.raw"
            os.mkfifo(fifo)
            with self.assertRaisesRegex(ValueError, "not a regular file|FIFO"):
                hr.open_raw_safely(fifo)

            big = p / "big.raw"
            big.write_bytes(b"x" * 100)
            with self.assertRaisesRegex(ValueError, "exceeds max_bytes"):
                hr.open_raw_safely(big, max_bytes=50)
            with hr.open_raw_safely(big, max_bytes=200) as fh:
                self.assertEqual(len(fh.read()), 100)

    def test_validate_exec_meta_rejects_tampering_and_mismatch(self):
        self.assertEqual(hr.validate_exec_meta({"exec_wall_s": 1.0, "exit_code": 0, "nonce": "abc"}, outer_wall_s=1.2, rc=0, expected_nonce="abc"), (True, None))
        self.assertFalse(hr.validate_exec_meta({"exec_wall_s": 1.0, "exit_code": 0, "nonce": "wrong"}, outer_wall_s=1.2, rc=0, expected_nonce="abc")[0])
        self.assertFalse(hr.validate_exec_meta({"exec_wall_s": 1.0, "exit_code": 0, "nonce": "日本語"}, outer_wall_s=1.2, rc=0, expected_nonce="abc")[0])
        self.assertFalse(hr.validate_exec_meta({"exec_wall_s": 1.0, "exit_code": 0, "nonce": "\ud800"}, outer_wall_s=1.2, rc=0, expected_nonce="abc")[0])
        self.assertFalse(hr.validate_exec_meta({"exec_wall_s": 1.0, "exit_code": 0, "cpu_s": -1.0}, outer_wall_s=1.2, rc=0)[0])
        self.assertFalse(hr.validate_exec_meta({"exec_wall_s": 1.0, "exit_code": 0, "peak_rss_bytes": True}, outer_wall_s=1.2, rc=0)[0])
        self.assertFalse(hr.validate_exec_meta({"exec_wall_s": 1.0, "exit_code": 0}, outer_wall_s=1.2, rc=0, expected_nonce="abc")[0])
        self.assertFalse(hr.validate_exec_meta({"exec_wall_s": 5.0, "exit_code": 0}, outer_wall_s=1.2, rc=0)[0])
        self.assertFalse(hr.validate_exec_meta({"exec_wall_s": 0.001, "exit_code": 0}, outer_wall_s=5.0, rc=0, max_overhead_s=2.0)[0])
        self.assertFalse(hr.validate_exec_meta({"exec_wall_s": 1.0, "exit_code": 0}, outer_wall_s=1.2, rc=1)[0])
        self.assertFalse(hr.validate_exec_meta([1], outer_wall_s=1.2, rc=0)[0])
        self.assertFalse(hr.validate_exec_meta(None, outer_wall_s=1.2, rc=0)[0])

    def test_status_taxonomy_host_os_errors_only_not_stderr_spoof(self):
        # Exit 137 without cgroup OOM evidence is CRASH (only oom_killed=True is RESOURCE_LIMIT)
        self.assertEqual(hr.classify_container_outcome(137, False)[0], "CRASH")
        self.assertEqual(hr.classify_container_outcome(137, False, oom_killed=True)[0], "RESOURCE_LIMIT")
        self.assertEqual(hr.classify_container_outcome(0, False, oom_killed=True)[0], "RESOURCE_LIMIT")
        self.assertEqual(hr.classify_container_outcome(-9, True)[0], "TIMEOUT")
        self.assertEqual(hr.classify_container_outcome(-1, False, io_exc=OSError(errno.ENOSPC, "full"))[0], "INFRA_INVALID")
        self.assertEqual(hr.classify_container_outcome(-1, False, io_exc=OSError(errno.ENOENT, "no podman"))[0], "INFRA_INVALID")
        self.assertEqual(hr.classify_container_outcome(125, False)[0], "INFRA_INVALID")
        self.assertEqual(hr.classify_container_outcome(2, False)[0], "CRASH")
        self.assertEqual(hr.classify_container_outcome(0, False)[0], None)

    def test_cgroup_steal_resume_key_stale_isolation_and_flipped_abba(self):
        self.assertAlmostEqual(hr.parse_cgroup_cpu_stat("usage_usec 2500000\nuser_usec 2000000\n"), 2.5)
        self.assertIsNone(hr.parse_cgroup_cpu_stat("user_usec 100\n"))
        self.assertAlmostEqual(hr.steal_delta_pct((100, 1), (200, 3)), 2.0)
        k1 = hr.resume_key_multi_engine({"deck_id": "d", "engine_id": "zams", "setting": "cx", "threads": 8, "stage": 2, "pair_id": "p1", "repeat": 1})
        k2 = hr.resume_key_multi_engine({"deck_id": "d", "engine_id": "zams", "setting": "cx", "threads": 8, "stage": 2, "pair_id": "p2", "repeat": 1})
        self.assertNotEqual(k1, k2)

        s_ng = hr.load_adapter(ROOT / "simulators" / "ngspice-47")
        s_z = hr.load_adapter(ROOT / "simulators" / "zams")
        s_x = hr.load_adapter(ROOT / "simulators" / "xyce")
        healthy, stale = hr.probe_engines_with_stale_isolation(
            [s_ng, s_z, s_x], lambda s: (False, "broken") if s.engine_id == "xyce" else (True, "ok")
        )
        self.assertEqual([s.engine_id for s in healthy], ["ngspice-47", "zams"])
        self.assertIn("xyce", stale)

        # Seed=1 flips AB/BA/BA/AB -> BA/AB/AB/BA
        plans1 = hr.pairwise_anchor_schedule("d1", "01" * 32, ["zams"], 4, run_id="r1", boot_id="b1", threads=8)
        ab = ["ngspice-47", "zams"]
        ba = ["zams", "ngspice-47"]
        self.assertEqual([b["order"] for b in plans1[0]["blocks"]], [ba, ba, ab, ab, ba])

    def test_wrapper_missing_meta_on_nonzero_rc_is_infra_invalid_not_crash(self):
        from unittest.mock import patch, Mock
        spec = hr.load_adapter(ROOT / "simulators" / "zams")
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp)
            deck = p / "d.sp"
            deck.write_text("* d\n")
            wrapper = p / "osb-exec"
            wrapper.write_bytes(b"ELF")
            # Wrapper exit 126 with no exec.json MUST be INFRA_INVALID and wall_s=None (NOT CRASH!)
            fake_proc = Mock(returncode=126)
            with patch("host_runner.subprocess.run", return_value=fake_proc), \
                 patch("host_runner.inspect_container_resources", return_value={"oom_killed": False, "peak_rss_bytes": None, "cpu_s": None, "exit_code": 126}), \
                 patch("host_runner.remove_container_best_effort"):
                res, _ = hr.run_container_once(
                    spec, deck, threads=8, enforce_swap_zero=False, exec_wrapper_path=wrapper,
                )
            self.assertEqual(res["status"], "INFRA_INVALID")
            self.assertIsNone(res["wall_s"])

            # Exit 0 without producing out.raw MUST be WRONG (NOT INFRA_INVALID!)
            fake_ok = Mock(returncode=0)
            with patch("host_runner.subprocess.run", return_value=fake_ok), \
                 patch("host_runner.inspect_container_resources", return_value={"oom_killed": False, "peak_rss_bytes": None, "cpu_s": None, "exit_code": 0}), \
                 patch("host_runner.remove_container_best_effort"):
                res_missing, _ = hr.run_container_once(
                    spec, deck, threads=8, enforce_swap_zero=False, exec_wrapper_path=None,
                )
            self.assertEqual(res_missing["status"], "WRONG")

            # Podman exit 125 (INFRA_INVALID) MUST set wall_s=None even without wrapper!
            fake_125 = Mock(returncode=125)
            with patch("host_runner.subprocess.run", return_value=fake_125), \
                 patch("host_runner.inspect_container_resources", return_value={"oom_killed": False, "peak_rss_bytes": None, "cpu_s": None, "exit_code": 125}), \
                 patch("host_runner.remove_container_best_effort"):
                res_125, _ = hr.run_container_once(
                    spec, deck, threads=8, enforce_swap_zero=False, exec_wrapper_path=None,
                )
            self.assertEqual(res_125["status"], "INFRA_INVALID")
            self.assertIsNone(res_125["wall_s"])

    def test_exact_abba_schedule_and_strict_complete_ok_ratio_rendering(self):
        plans = hr.pairwise_anchor_schedule("d1", "00" * 32, ["zams"], 4, run_id="r1", boot_id="b1", threads=8)
        ab = ["ngspice-47", "zams"]
        ba = ["zams", "ngspice-47"]
        self.assertEqual([b["order"] for b in plans[0]["blocks"]], [ab, ab, ba, ba, ab])

        rows = []
        for rep in (1, 2, 3, 4):
            rows.append({"stage": 2, "deck_id": "d1", "threads": 8, "pair_id": "p1", "repeat": rep,
                         "engine_id": "ngspice-47", "status": "PASS", "timing_status": "OK", "wall_s": 20.0,
                         "instance": {"id": "i1", "boot_id": "b1"}})
            rows.append({"stage": 2, "deck_id": "d1", "threads": 8, "pair_id": "p1", "repeat": rep,
                         "engine_id": "zams", "status": "PASS", "timing_status": "OK", "wall_s": 10.0,
                         "instance": {"id": "i1", "boot_id": "b1"}})
        # Incomplete pair (only 3 repeats) MUST show INCOMPLETE, not ratio!
        for rep in (1, 2, 3):
            rows.append({"stage": 2, "deck_id": "d2", "threads": 8, "pair_id": "p2", "repeat": rep,
                         "engine_id": "ngspice-47", "status": "PASS", "timing_status": "OK", "wall_s": 20.0,
                         "instance": {"id": "i1", "boot_id": "b1"}})
            rows.append({"stage": 2, "deck_id": "d2", "threads": 8, "pair_id": "p2", "repeat": rep,
                         "engine_id": "xyce", "status": "PASS", "timing_status": "OK", "wall_s": 5.0,
                         "instance": {"id": "i1", "boot_id": "b1"}})
        # NOISY pair MUST show NOISY, not ratio!
        for rep in (1, 2, 3, 4):
            rows.append({"stage": 2, "deck_id": "d3", "threads": 8, "pair_id": "p3", "repeat": rep,
                         "engine_id": "ngspice-47", "status": "PASS", "timing_status": "NOISY", "wall_s": 20.0,
                         "instance": {"id": "i1", "boot_id": "b1"}})
            rows.append({"stage": 2, "deck_id": "d3", "threads": 8, "pair_id": "p3", "repeat": rep,
                         "engine_id": "ohmic", "status": "PASS", "timing_status": "OK", "wall_s": 5.0,
                         "instance": {"id": "i1", "boot_id": "b1"}})
        # Missing timing_status MUST NOT default to OK -> INVALID, not ratio!
        for rep in (1, 2, 3, 4):
            rows.append({"stage": 2, "deck_id": "d4", "threads": 8, "pair_id": "p4", "repeat": rep,
                         "engine_id": "ngspice-47", "status": "PASS", "wall_s": 20.0,
                         "instance": {"id": "i1", "boot_id": "b1"}})
            rows.append({"stage": 2, "deck_id": "d4", "threads": 8, "pair_id": "p4", "repeat": rep,
                         "engine_id": "sansho", "status": "PASS", "wall_s": 5.0,
                         "instance": {"id": "i1", "boot_id": "b1"}})
        md = hr.render_multi_engine_markdown(rows)
        self.assertIn("|d1|8T|zams|PASS|PASS|2.000×|", md)
        self.assertIn("|d2|8T|xyce|PASS|PASS|INCOMPLETE|", md)
        self.assertIn("|d3|8T|ohmic|PASS|PASS|NOISY|", md)
        self.assertIn("|d4|8T|sansho|PASS|PASS|INVALID|", md)

    def test_pdk_submount_isolation_and_immutable_image_digest(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp)
            pdk_parent = p / "inputs"
            (pdk_parent / "sky130A").mkdir(parents=True)
            (pdk_parent / "unseen-secret.sp").write_text("* secret holdout\n")
            deck = p / "d.sp"
            deck.write_text("* d\n")
            spec = hr.AdapterSpec(
                engine_id="zams", adapter_version="v0.2", license_engine="Apache-2.0",
                model_backend="osdi", supports_threads=(8,), supports_pdks=("sky130A",),
                directory=p, image_ref="osb-zams:mutable",
                image_digest="sha256:" + "a" * 64,
            )
            cmd = hr.build_container_cmd(
                "docker", spec, deck_path=deck, out_dir=p / "out", home_dir=p / "home",
                threads=8, pdk_dir=pdk_parent,
            )
            # Only sky130A subdir is mounted, NEVER parent inputs/ containing unseen-secret.sp!
            self.assertIn(f"{(pdk_parent / 'sky130A').resolve()}:/pdk/sky130A:ro", cmd)
            self.assertNotIn(f"{pdk_parent.resolve()}:/pdk:ro", cmd)
            # Immutable digest executed instead of mutable tag!
            self.assertIn("sha256:" + "a" * 64, cmd)
            self.assertNotIn("osb-zams:mutable", cmd)


if __name__ == "__main__":
    unittest.main()
