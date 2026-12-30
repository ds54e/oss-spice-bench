"""Hardened regression & contract tests for v0.1.1 (incorporating Codex & Opus P0/P1 fixes)."""
# SPDX-License-Identifier: Apache-2.0
import json
import math
from pathlib import Path
import tempfile
import time
from types import SimpleNamespace
import unittest

import bench as b
import verify as v
from test_fetch import fixture


def _row(deck="d", sim="ngspice", engine_id=None, wall=10.0, status="PASS",
         cohort="KNOWN", inst="i-1", boot="b-1", pair="p-1", repeat=1,
         threads=8, setting="default", role="default", schema="bench.result/2", **kw):
    r = {
        "schema_version": schema, "stage": 2, "deck_id": deck, "simulator": sim,
        "engine_id": engine_id or ("ngspice-47" if sim == "ngspice" else sim),
        "wall_s": wall, "status": status, "setting": setting,
        "cohort": cohort, "threads": threads, "role": role, "repeat": repeat,
        "instance": {"id": inst, "boot_id": boot},
        "pair_id": pair,
    }
    r.update(kw)
    return r


class V011PairingAndDeterminism(unittest.TestCase):
    def test_null_or_missing_instance_id_never_compares_equal(self):
        for bad_inst in (None, {}, {"id": None}, {"id": ""}, {"id": "   "}):
            rows = [
                {"deck_id": "d", "simulator": "ngspice", "status": "PASS", "wall_s": 10.0,
                 "setting": "default", "cohort": "KNOWN", "instance": bad_inst},
                {"deck_id": "d", "simulator": "zams", "status": "PASS", "wall_s": 5.0,
                 "setting": "default", "cohort": "KNOWN", "instance": bad_inst},
            ]
            with self.subTest(bad_inst=bad_inst):
                with self.assertRaisesRegex(ValueError, "unpaired hosts"):
                    b.render_report_markdown(rows)

    def test_boot_id_and_pair_id_mismatch_or_null_rejected(self):
        rows = [_row(sim="ngspice", boot="b-1"), _row(sim="zams", boot="b-2")]
        with self.assertRaisesRegex(ValueError, "boot_id"):
            b.render_report_markdown(rows)

        rows = [_row(sim="ngspice", boot=None), _row(sim="zams", boot=None)]
        with self.assertRaisesRegex(ValueError, "boot_id"):
            b.render_report_markdown(rows)

        rows = [_row(sim="ngspice", pair="p-1"), _row(sim="zams", pair="p-2")]
        with self.assertRaisesRegex(ValueError, "pair_id"):
            b.render_report_markdown(rows)

        rows = [_row(sim="ngspice", pair=None), _row(sim="zams", pair=None)]
        with self.assertRaisesRegex(ValueError, "pair_id"):
            b.render_report_markdown(rows)

    def test_legacy_v01_rows_status_only_without_explicit_opt_in(self):
        rows = [
            {"schema_version": "bench.result/1", "deck_id": "d", "simulator": "ngspice",
             "status": "PASS", "wall_s": 10.0, "setting": "default", "cohort": "KNOWN",
             "instance": {"id": "i-legacy"}},
            {"schema_version": "bench.result/1", "deck_id": "d", "simulator": "zams",
             "status": "PASS", "wall_s": 5.0, "setting": "default", "cohort": "KNOWN",
             "instance": {"id": "i-legacy"}},
        ]
        md = b.render_report_markdown(rows)
        self.assertIn("|KNOWN|d|PASS|PASS|N/A (legacy v0.1)|", md)
        self.assertNotIn("2.00×", md)
        # Explicit opt-in still permits legacy rendering when requested
        md_opt = b.render_report_markdown(rows, allow_legacy_v01=True)
        self.assertIn("|KNOWN|d|PASS|PASS|2.00×|", md_opt)

    def test_resume_rejects_mismatched_or_missing_boot_id(self):
        m = fixture()
        for stored_inst in ({"id": "i-1", "boot_id": "old-boot"}, {"id": "i-1"}):
            with self.subTest(stored_inst=stored_inst), tempfile.TemporaryDirectory(dir=".") as tmp:
                root = Path(tmp)
                out = root / "run1"
                out.mkdir()
                digest = b.fetch.sha256("manifest.json")
                stored = _row(run_id="run1", manifest_sha256=digest)
                stored["instance"] = stored_inst
                (out / "2-d-ngspice-default-8-1-default.json").write_text(json.dumps(stored))
                args = SimpleNamespace(
                    inputs=root, output=root, run_id="run1", instance="i-1",
                    boot_id="new-boot", manifest=Path("manifest.json"),
                    deadline=time.time() + 3600, s3_prefix=None, resume=True, cgroup=root,
                )
                with self.assertRaisesRegex(ValueError, "boot_id"):
                    b.Runner(args, m)

    def test_two_zams_versions_have_distinct_resume_keys_and_files(self):
        r1 = _row(sim="zams", engine_id="zams-v0.61.0")
        r2 = _row(sim="zams", engine_id="zams-v0.63.0")
        self.assertNotEqual(b.resume_key(r1), b.resume_key(r2))
        with tempfile.TemporaryDirectory(dir=".") as tmp:
            b.publish(r1, tmp)
            b.publish(r2, tmp)
            self.assertEqual(len(list(Path(tmp).glob("*.json"))), 2)

    def test_assert_swap_zero(self):
        with tempfile.TemporaryDirectory(dir=".") as tmp:
            p = Path(tmp) / "meminfo"
            p.write_text("MemTotal: 16384000 kB\nSwapTotal: 0 kB\n")
            b.assert_swap_zero(p)
            p.write_text("MemTotal: 16384000 kB\nSwapTotal: 1024 kB\n")
            with self.assertRaisesRegex(RuntimeError, "SwapTotal must be 0"):
                b.assert_swap_zero(p)

    def test_compare_0ulp_strict_vector_set_and_subnormal_zero(self):
        self.assertEqual(v.ulp_distance(0.0, -0.0), 0)
        self.assertEqual(v.ulp_distance(0.0, math.nextafter(0.0, 1.0)), 1)
        self.assertEqual(v.ulp_distance(0.0, math.nextafter(0.0, -1.0)), 1)
        self.assertEqual(v.ulp_distance(math.nextafter(0.0, -1.0), math.nextafter(0.0, 1.0)), 2)

        p1 = {"time": [0.0, 1e-9], "v(out)": [-0.0, 1.25]}
        p2 = {"time": [0.0, 1e-9], "v(out)": [0.0, 1.25]}
        self.assertEqual(v.compare_0ulp(p1, p2)["status"], "PASS")

        # Missing vector in one plot MUST DIFF, never silently intersect!
        p_extra = {"time": [0.0, 1e-9], "v(out)": [0.0, 1.25], "v(x)": [0.0, 0.5]}
        self.assertEqual(v.compare_0ulp(p1, p_extra)["status"], "DIFF")

        # Time-only plot with no signal vectors MUST DIFF
        self.assertEqual(v.compare_0ulp({"time": [0.0, 1e-9]}, {"time": [0.0, 1e-9]})["status"], "DIFF")

        p3 = {"time": [0.0, 1e-9], "v(out)": [0.0, math.nextafter(1.25, 2.0)]}
        res = v.compare_0ulp(p1, p3, ["v(out)"])
        self.assertEqual(res["status"], "DIFF")
        self.assertEqual(res["max_ulp_diff"], 1)
        self.assertEqual(res["vector"], "v(out)")

    def test_minor_refresh_filters_8t_keeps_timeouts_and_aggregates_0ulp(self):
        k1 = b.ref_cache_key("a" * 64, "pdk1", "ng1", 1e-9, 1e-6, model_sha256="m1")
        k2 = b.ref_cache_key("a" * 64, "pdk1", "ng1", 1e-9, 1e-6, model_sha256="m2")
        self.assertNotEqual(k1, k2)

        rows = [
            _row(deck="d1", sim="zams", engine_id="zams-v0.61.0", wall=20.0, repeat=1),
            _row(deck="d1", sim="zams", engine_id="zams-v0.63.0", wall=10.0, repeat=1,
                 determinism_0ulp={"status": "PASS", "max_ulp_diff": 0}),
            # Second repeat reports DIFF -> DIFF must win over PASS!
            _row(deck="d1", sim="zams", engine_id="zams-v0.63.0", wall=10.0, repeat=2,
                 determinism_0ulp={"status": "DIFF", "max_ulp_diff": 3}),
            _row(deck="d1", sim="zams", engine_id="zams-v0.61.0", wall=20.0, repeat=2),
            # Warmup TIMEOUT on d2 must remain in N_total (1/2, not 1/1)!
            _row(deck="d2", sim="zams", engine_id="zams-v0.61.0", wall=10.0, repeat=1, pair="p-2"),
            _row(deck="d2", sim="zams", engine_id="zams-v0.63.0", wall=1200.0, status="TIMEOUT",
                 repeat=0, pair="p-2"),
            # Extra 1T row should be ignored without breaking 8T pairing
            _row(deck="d1", sim="zams", engine_id="zams-v0.63.0", wall=50.0, threads=1, pair="p-1t"),
        ]
        md = b.render_minor_refresh_markdown(
            rows, "zams-v0.61.0", "zams-v0.63.0", anchor_ref="results-v0.1"
        )
        self.assertIn("|KNOWN|d1|PASS|PASS|2.000×|DIFF|", md)
        self.assertIn("|KNOWN|d2|PASS|TIMEOUT|—|NOT_RUN|", md)
        self.assertIn("N_pass/N_total 1/2", md)

    def test_minor_refresh_runner_end_to_end_with_cache_hit_miss_and_0ulp(self):
        import gzip
        from unittest.mock import patch

        m = fixture()
        d = dict(m["cohorts"]["cohort_a_known"][0], cohort="KNOWN", domain="analog")
        d["recipe"]["score"] = {"vectors": ["v(x)"]}
        with tempfile.TemporaryDirectory(dir=".") as tmp:
            root = Path(tmp)
            (root / (d["id"] + ".sp")).write_text("* device\n")
            d["hash"] = b.hashlib.sha256(b.deck_input(d, "default", root).encode()).hexdigest()
            cache_dir = root / "refcache"
            cache_dir.mkdir()
            plot_ok = {"time": [0.0, 1.0], "v(x)": [0.0, 1.0]}
            probe = dict(pointer_chase_ns=1, stream_triad_gbs=1, quick=False)

            def fake_run(text, sim, analysis, threads, setting, role, *args, **kwargs):
                binary = kwargs.get("binary", "zams")
                wall = 20.0 if binary == "/bin/zams-061" else 10.0
                return (dict(
                    steal_pct=0, timed_out=False, reference={"timeout_s": 1200},
                    status=None, reason=None, exit_code=0, wall_s=wall, solve_s=100.0,
                    argv=[str(binary)], started_at="2026-01-01T00:00:00Z",
                    solver="zams", memory_peak_bytes=2, maxrss_bytes=1,
                ), plot_ok)

            # 1. Cache MISS -> promotes to FULL and sets promoted marker
            args = SimpleNamespace(
                inputs=root, output=root / "out_miss", run_id="mr1", instance="i-1",
                boot_id="b-1", campaign_mode="MINOR_REFRESH", ref_cache_dir=cache_dir,
                check_0ulp=True, manifest=Path("manifest.json"),
                deadline=time.time() + 21000, s3_prefix=None, resume=False, cgroup=root,
            )
            with patch("bench.calibrate", return_value=probe), \
                    patch("bench.run_analysis", side_effect=fake_run):
                runner = b.Runner(args, m)
                runner.baseline = probe
                base_meta = dict(version="0.61.0", binary_sha256="a" * 64,
                                 dockerfile_sha256="d" * 64, osdi_sha256="o" * 64)
                runner.meta = {
                    "ngspice": dict(base_meta, osdi_sha256=None, source_sha256="s" * 64),
                    "zams": dict(base_meta),
                    "zams-v0.61.0": dict(base_meta, version="0.61.0"),
                    "zams-v0.63.0": dict(base_meta, version="0.63.0", binary_sha256="c" * 64),
                }
                promoted = runner.run_minor_refresh(
                    [d], "zams-v0.61.0", "/bin/zams-061", "zams-v0.63.0", "/bin/zams-063"
                )
                self.assertTrue(promoted)
                self.assertTrue((runner.out / "promoted-full-ref-cache-miss.done").exists())
                md = b.render_minor_refresh_markdown(runner.rows, "zams-v0.61.0", "zams-v0.63.0")
                self.assertIn(f"|KNOWN|{d['id']}|PASS|PASS|2.000×|PASS|", md)

            # 2. Populate SHA-keyed ref cache -> Cache HIT skips Stage-0 regeneration!
            pdk_commit = str(m.get("pdk", {}).get("commit", b.fetch.sha256("manifest.json")))
            ng_sha = str(m["simulators"]["ngspice-47"]["sha256"])
            key = b.ref_cache_key(
                d["hash"], pdk_commit, ng_sha, d["recipe"]["tmax_s"], d["recipe"]["stop_s"],
                model_sha256="o" * 64,
            )
            with gzip.open(cache_dir / f"{key}.json.gz", "wt") as stream:
                json.dump({"cache_key": key, "deck_sha256": d["hash"], "plot_a": plot_ok,
                           "info": {"status": "VALID", "diagnostic": "MATCH"}, "solve_s": 100.0}, stream)

            args2 = SimpleNamespace(**{**vars(args), "output": root / "out_hit", "run_id": "mr2"})
            with patch("bench.calibrate", return_value=probe), \
                    patch("bench.run_analysis", side_effect=fake_run):
                runner2 = b.Runner(args2, m)
                runner2.baseline = probe
                runner2.meta = runner.meta
                promoted2 = runner2.run_minor_refresh(
                    [d], "zams-v0.61.0", "/bin/zams-061", "zams-v0.63.0", "/bin/zams-063"
                )
                self.assertFalse(promoted2)
                self.assertFalse((runner2.out / "promoted-full-ref-cache-miss.done").exists())
                md2 = b.render_minor_refresh_markdown(runner2.rows, "zams-v0.61.0", "zams-v0.63.0")
                self.assertIn(f"|KNOWN|{d['id']}|PASS|PASS|2.000×|PASS|", md2)


if __name__ == "__main__":
    unittest.main()
