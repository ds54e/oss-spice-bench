"""Unit tests for v0.1.2 host_runner.py and container adapters."""
# SPDX-License-Identifier: Apache-2.0
import errno
import os
from pathlib import Path
import tempfile
import unittest

import host_runner as hr

ROOT = Path(__file__).resolve().parent.parent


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

    def test_container_cmd_isolation_deferred_rm_and_thread_env_caps(self):
        spec = hr.load_adapter(ROOT / "simulators" / "zams")
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp)
            deck = p / "d.sp"
            deck.write_text("* d\n")
            cmd = hr.build_container_cmd(
                "podman", spec, deck_path=deck, out_dir=p, home_dir=p, pdk_dir=p,
                threads=8, setting="cx", memory_limit="12g", container_name="osb-test",
            )
            self.assertNotIn("--rm", cmd)
            self.assertIn("--network=none", cmd)
            self.assertIn("--cpuset-cpus=0-7", cmd)
            self.assertIn("--memory=12g", cmd)
            self.assertIn("--memory-swap=12g", cmd)
            self.assertIn("OMP_NUM_THREADS=8", cmd)
            self.assertIn("RAYON_NUM_THREADS=8", cmd)
            self.assertIn("OPENBLAS_NUM_THREADS=8", cmd)
            self.assertIn("MKL_NUM_THREADS=8", cmd)
            self.assertIn("--setting", cmd)
            self.assertIn("cx", cmd)
            self.assertTrue(any(arg.endswith(":/work/deck.sp:ro") for arg in cmd))
            self.assertTrue(any(arg.endswith(":/pdk:ro") for arg in cmd))
        with self.assertRaisesRegex(ValueError, "does not support"):
            hr.build_container_cmd("podman", spec, deck_path="a", out_dir=".", home_dir=".", threads=16)

    def test_adapters_use_execvp_and_accept_setting(self):
        for name in ("ngspice-47", "zams", "xyce", "sansho", "ohmic", "sumac"):
            txt = (ROOT / "simulators" / name / "run").read_text()
            self.assertIn("os.execvp(", txt, f"{name}/run must use os.execvp()")
            self.assertIn("--setting", txt, f"{name}/run must accept --setting")

    def test_exec_wrapper_cmd_and_xyce_double_scaling_guard(self):
        import importlib.util
        import importlib.machinery
        loader = importlib.machinery.SourceFileLoader("xyce_run", str(ROOT / "simulators" / "xyce" / "run"))
        spec_mod = importlib.util.spec_from_loader("xyce_run", loader)
        xyce_run = importlib.util.module_from_spec(spec_mod)
        loader.exec_module(xyce_run)
        self.assertEqual(xyce_run.parse_xyce_setting("reltol-1e-4-np8"), ("1e-4", None, 8))
        adapted = xyce_run.adapt_deck_for_xyce("t\n.temp 27\n.save v(out)\n.end\n", reltol="1e-4", scale_m="1e-6")
        self.assertIn(".options parser scale=1e-6", adapted)
        self.assertIn(".options timeint reltol=1e-4", adapted)
        self.assertIn(".print tran format=raw v(out)", adapted)
        with self.assertRaises(SystemExit):
            xyce_run.adapt_deck_for_xyce("t\n.option scale=1u\n.end\n", scale_m="1e-6")

        spec = hr.load_adapter(ROOT / "simulators" / "zams")
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp)
            deck = p / "d.sp"
            deck.write_text("* d\n")
            wrapper = p / "osb-exec"
            wrapper.write_bytes(b"ELF")
            cmd = hr.build_container_cmd(
                "podman", spec, deck_path=deck, out_dir=p, home_dir=p, threads=8,
                exec_wrapper_path=wrapper,
            )
            self.assertIn("--entrypoint", cmd)
            self.assertIn("/usr/local/bin/osb-exec", cmd)
            self.assertIn("/work/out/.osb_exec.json", cmd)

    def test_open_raw_safely_blocks_symlink_and_oversize(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp)
            secret = p / "secret.txt"
            secret.write_bytes(b"SECRET")
            link = p / "out.raw"
            os.symlink(secret, link)
            with self.assertRaisesRegex(ValueError, "symlink"):
                hr.open_raw_safely(link)

            big = p / "big.raw"
            big.write_bytes(b"x" * 100)
            with self.assertRaisesRegex(ValueError, "exceeds max_bytes"):
                hr.open_raw_safely(big, max_bytes=50)
            with hr.open_raw_safely(big, max_bytes=200) as fh:
                self.assertEqual(len(fh.read()), 100)

    def test_parse_cgroup_cpu_stat(self):
        sample = "usage_usec 12500000\nuser_usec 12000000\nsystem_usec 500000\n"
        self.assertAlmostEqual(hr.parse_cgroup_cpu_stat(sample), 12.5)
        self.assertIsNone(hr.parse_cgroup_cpu_stat("nr_periods 0\n"))

    def test_resume_key_multi_engine_includes_pair_id(self):
        r1 = {"deck_id": "d1", "engine_id": "ngspice-47", "setting": "klu-1e-3", "threads": 8,
              "stage": 2, "pair_id": "pairA", "repeat": 1}
        r2 = {**r1, "pair_id": "pairB"}
        self.assertNotEqual(hr.resume_key_multi_engine(r1), hr.resume_key_multi_engine(r2))

    def test_steal_delta_pct(self):
        self.assertAlmostEqual(hr.steal_delta_pct((1000, 10), (2000, 35)), 2.5)
        self.assertEqual(hr.steal_delta_pct((1000, 10), (1000, 10)), 0.0)

    def test_status_taxonomy_oom_enospc_timeout_crash(self):
        self.assertEqual(hr.classify_container_outcome(137, False)[0], "RESOURCE_LIMIT")
        self.assertEqual(hr.classify_container_outcome(0, False, oom_killed=True)[0], "RESOURCE_LIMIT")
        self.assertEqual(hr.classify_container_outcome(-9, True)[0], "TIMEOUT")
        self.assertEqual(hr.classify_container_outcome(1, False, stderr="No space left on device")[0], "INFRA_INVALID")
        self.assertEqual(hr.classify_container_outcome(-1, False, io_exc=OSError(errno.ENOSPC, "full"))[0], "INFRA_INVALID")
        self.assertEqual(hr.classify_container_outcome(2, False)[0], "CRASH")
        self.assertEqual(hr.classify_container_outcome(0, False)[0], None)

    def test_stale_engine_isolation_does_not_block_healthy_engines(self):
        sims = ROOT / "simulators"
        specs = [hr.load_adapter(sims / n) for n in ("ngspice-47", "zams")]
        healthy, stale = hr.probe_engines_with_stale_isolation(
            specs, lambda s: (False, "upstream build failed") if s.engine_id == "zams" else (True, "ok")
        )
        self.assertEqual([s.engine_id for s in healthy], ["ngspice-47"])
        self.assertEqual(stale, {"zams": "upstream build failed"})
        with self.assertRaisesRegex(RuntimeError, "frozen anchor"):
            hr.probe_engines_with_stale_isolation(specs, lambda s: (s.engine_id != "ngspice-47", "broken"))

    def test_exact_abba_schedule_and_no_transitive_ranking(self):
        # seed = 0 -> warmup AB, measured 1..4 = AB, BA, BA, AB
        plans = hr.pairwise_anchor_schedule(
            "d1", "00" * 32, ["zams"], 4, run_id="r1", boot_id="b1", threads=8
        )
        self.assertEqual(len(plans), 1)
        orders = [b["order"] for b in plans[0]["blocks"]]
        ab = ["ngspice-47", "zams"]
        ba = ["zams", "ngspice-47"]
        self.assertEqual(orders, [ab, ab, ba, ba, ab])

        # seed = 1 -> mirrored: warmup BA, measured 1..4 = BA, AB, AB, BA
        plans_odd = hr.pairwise_anchor_schedule(
            "d2", "01" * 32, ["zams"], 4, run_id="r1", boot_id="b1", threads=8
        )
        self.assertEqual([b["order"] for b in plans_odd[0]["blocks"]], [ba, ba, ab, ab, ba])

        rows = []
        for cont, w_cont, pid in (("zams", 10.0, "p1"), ("xyce", 5.0, "p2")):
            for rep in (1, 2, 3, 4):
                rows.append({"stage": 2, "deck_id": "d1", "threads": 8, "pair_id": pid, "repeat": rep,
                             "engine_id": "ngspice-47", "status": "PASS", "wall_s": 20.0,
                             "instance": {"id": "i1", "boot_id": "b1"}})
                rows.append({"stage": 2, "deck_id": "d1", "threads": 8, "pair_id": pid, "repeat": rep,
                             "engine_id": cont, "status": "PASS", "wall_s": w_cont,
                             "instance": {"id": "i1", "boot_id": "b1"}})
        md = hr.render_multi_engine_markdown(rows, stale_engines={"ohmic": "compile failed"})
        self.assertIn("|d1|8T|zams|PASS|PASS|2.000×|", md)
        self.assertIn("|d1|8T|xyce|PASS|PASS|4.000×|", md)
        self.assertIn("`ohmic`: STALE", md)
        self.assertIn("Transitive contestant-vs-contestant comparisons", md)


if __name__ == "__main__":
    unittest.main()
