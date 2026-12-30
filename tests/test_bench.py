import json
from pathlib import Path
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import bench as b
from test_fetch import fixture


def row(deck="d", sim="ngspice", status="PASS", wall=1., setting="default", cohort="KNOWN", **kw):
    base = dict(schema_version="bench.result/2", deck_id=deck, simulator=sim, status=status,
                wall_s=wall, setting=setting, cohort=cohort,
                instance={"id": "vm-test", "boot_id": "boot-test"}, pair_id="pair-test")
    base.update(kw)
    return base


class Adapters(unittest.TestCase):
    def test_sparse_uses_default(self):
        with tempfile.TemporaryDirectory(dir=".") as home:
            self.assertTrue(b.write_spiceinit(home, 8).read_text().endswith("option klu\n"))
            init = b.write_spiceinit(home, 8, "sparse").read_text()
            self.assertEqual(init, "set ngbehavior=hsa\nset ng_nomodcheck\nset num_threads=8\n")

    def test_cgroup_cleanup_bounded_retry(self):
        group = Mock()
        busy = OSError(16, "Device or resource busy")
        with patch("bench.time.sleep") as sleep:
            group.rmdir.side_effect = [busy, busy, None]
            b.remove_group(group)
            self.assertEqual(group.rmdir.call_count, 3)
            self.assertEqual(sleep.call_count, 2)
            sleep.assert_called_with(.025)
            group.reset_mock()
            sleep.reset_mock()
            group.rmdir.side_effect = busy
            with self.assertRaises(OSError):
                b.remove_group(group)
            self.assertEqual(group.rmdir.call_count, 21)
            self.assertEqual(sleep.call_count, 20)

    def test_cgroup_memory_limit_in_bytes(self):
        with tempfile.TemporaryDirectory(dir=".") as tmp:
            root = Path(tmp)
            home = root/"home"
            home.mkdir()
            group = root/("osb-"+root.name)
            for gib, kwargs in [(24, {}), (12, {"memory_max": b.memory_bytes("12G")})]:
                with patch("bench.cpu_ticks", return_value=(0, 0)), \
                        patch("bench.subprocess.Popen", side_effect=OSError("spawn")), \
                        patch("bench.remove_group") as cleanup, self.assertRaisesRegex(OSError, "spawn"):
                    b.timed_process(["ngspice"], home, 8, 1200, root, **kwargs)
                cleanup.assert_called_once_with(group)
                self.assertEqual((group/"memory.max").read_text(), str(gib*1024**3))
                (group/"memory.max").unlink()
                group.rmdir()

    def test_ngspice(self):
        with tempfile.TemporaryDirectory(dir=".") as home:
            cmd = b.build_ngspice_command("a.sp", "out.raw", 4, home=home)
            init = (Path(home)/".spiceinit").read_text()
            for line in ["set ngbehavior=hsa", "set ng_nomodcheck", "set num_threads=4", "option klu"]:
                self.assertIn(line, init)
            self.assertIn("-b", cmd)
            self.assertNotIn("-n", cmd)
            self.assertNotIn("echo OSB_THREADS", init)
        b.assert_ngspice_klu_log("Using KLU as Direct Linear Solver")
        with self.assertRaises(RuntimeError):
            b.assert_ngspice_klu_log("Using Sparse as Direct Linear Solver")

    def test_openmp_link_and_real_thread_peak(self):
        for libraries in ("OSB_THREADS=8", "libgomp.so.1 => not found", "libgomp.so.1 => /lib/libgomp.so.1"):
            with patch("bench.shutil.which", return_value="/bin/ngspice"), \
                    patch("bench.subprocess.check_output", return_value=libraries):
                if "/lib/" in libraries:
                    b.check_openmp()
                else:
                    with self.assertRaisesRegex(RuntimeError, "libgomp"):
                        b.check_openmp()
        samples = ["Threads:\t1\n", "Threads:\t8\n", "Threads:\t2\n"]
        with patch.object(Path, "read_text", autospec=True, side_effect=samples) as read, \
                patch("bench.select.select", side_effect=[([], [], []), ([], [], []), ([1], [], [])]):
            self.assertEqual(b.wait_for_exit(1, 123, time.monotonic_ns(), 10, True), (False, 8))
            self.assertEqual(read.call_args.args[0], Path("/proc/123/status"))

    def test_klu_in_actual_wrapper_and_reference_limits(self):
        for sim, setting, limit, klu in [("ngspice", "ref-a", 3600, True), ("ngspice", "ref-b", 3600, True),
                                         ("ngspice", "default", 1200, True), ("ngspice", "klu-1e-3", 1200, True),
                                         ("ngspice", "sparse-1e-3", 1200, False), ("zams", "default", 1200, False)]:
            def process(argv, home, threads, timeout, cgroup, **kw):
                text = (home.parent/"deck.sp").read_text()
                self.assertEqual(".options klu\n" in text, klu)
                if klu:
                    self.assertTrue(text.startswith("title\n.options klu\n"))
                    self.assertIn("option klu", (home/".spiceinit").read_text())
                self.assertEqual(timeout, limit)
                return dict(exit_code=-9, timed_out=True), ""

            with patch("bench.timed_process", side_effect=process):
                r, _ = b.run_analysis("title\n.end\n", sim, "sim", 8, setting, "reference", ".",
                                      lambda n: self.assertEqual(n, limit), ".")
                self.assertEqual(r["reference"]["timeout_s"], limit)

    def test_zams(self):
        for sub in ("sim", "dc", "op", "ac"):
            for n in (1, 4, 8):
                cmd = b.build_zams_command("a", "r", n, subcommand=sub)
                self.assertEqual(cmd[:2], ["zams", sub])
                self.assertEqual(cmd[cmd.index("--threads")+1], str(n))
                self.assertIn("--raw-out", cmd)
                self.assertNotIn("--reltol", cmd)
                if sub == "sim":
                    self.assertEqual(cmd[cmd.index("--wave-grid")+1], "accepted")
                else:
                    self.assertNotIn("--wave-grid", cmd)
        for role in b.ROLES:
            with self.assertRaises(ValueError):
                b.build_zams_command("a", "r", 8, preset="mx", role=role)
        with self.assertRaises(ValueError):
            b.build_zams_command("a", "r", 20)
        with tempfile.TemporaryDirectory(dir=".") as home:
            (Path(home)/"cache").touch()
            with self.assertRaises(ValueError):
                b.build_zams_command("a", "r", 8, home=home)
        cmd = b.build_zams_command("a", "r", 8, diagnostic=True)
        self.assertEqual(cmd[cmd.index("--wave-grid")+1], "accepted")
        self.assertNotIn("--preset", cmd)
        self.assertEqual(cmd[cmd.index("--reltol")+1], "3e-5")

    def test_reference_inputs(self):
        d = fixture()["cohorts"]["cohort_a_known"][0]
        with tempfile.TemporaryDirectory(dir=".") as root:
            (Path(root)/(d["id"]+".sp")).write_text("* device")
            tolerances = "reltol=3e-5 vntol=1e-6 abstol=1e-12 chgtol=1e-14"
            for setting, method in (("ref-a", "trap"), ("ref-b", "gear maxord=2")):
                text = b.deck_input(d, setting, Path(root))
                self.assertIn(f".options method={method} {tolerances}\n", text)
                self.assertIn(".tran 0.01 1 0 0.005\n", text)
            for setting, reltol in (("diagnostic", "3e-5"), ("klu-1e-4", "1e-4"),
                                    ("sparse-1e-3", "1e-3"), ("default", None), ("klu-1e-3", None)):
                text = b.deck_input(d, setting, Path(root))
                self.assertIn(".tran 0.01 1 0 0.01\n", text)
                if reltol:
                    self.assertIn(f".options reltol={reltol}\n", text)
                else:
                    self.assertNotIn("reltol=", text)

    def test_transient_uic(self):
        d = fixture()["cohorts"]["cohort_a_known"][0]
        with tempfile.TemporaryDirectory(dir=".") as root:
            (Path(root)/(d["id"]+".sp")).write_text("* device")
            for uic, suffix in ((True, " uic"), (False, "")):
                d["recipe"]["uic"] = uic
                for setting, limit in (("default", "0.01"), ("ref-a", "0.005"), ("ref-b", "0.005")):
                    text = b.deck_input(d, setting, Path(root))
                    self.assertIn(f".tran 0.01 1 0 {limit}{suffix}\n", text)

    def test_status(self):
        for bad in ("", "1e", "nan", "1e999", "-1"):
            self.assertIsNone(b.solve_time("Total analysis time (seconds) = "+bad))
        self.assertEqual(b.solve_time("Total analysis time (seconds) = 3.2e1 s"), 32.)
        self.assertEqual(b.classify_exit(5, False, "zams")[0], "INCONCLUSIVE")
        self.assertEqual(b.classify_exit(-9, True, "zams")[0], "TIMEOUT")
        status, reason = b.classify_exit(-9, False, "zams")
        self.assertEqual(status, "CRASH")
        self.assertTrue(reason)
        self.assertIsNone(b.classify_exit(0, False, "ngspice")[0])


class Protocol(unittest.TestCase):
    def test_selection(self):
        rows = [row("d", setting="a", wall=4), row("e", setting="a", wall=4),
                row("d", setting="b", wall=1), row("e", setting="b", status="WRONG"),
                row("x", status="DISPUTED"), row("z", setting="b", cohort="UNSEEN")]
        self.assertEqual(b.select_global_config(rows, "dexz"), "a")
        rows.append(row("f", setting="b", wall=100))
        self.assertEqual(b.select_global_config(rows, "defx"), "b")
        rows.extend([row("d", setting="c", wall=2), row("e", setting="c", wall=2)])
        self.assertEqual(b.select_global_config(rows, "dex"), "c")
        with self.assertRaises(ValueError):
            b.select_global_config(rows+[row("e", "zams")], "de")

    def test_sparse(self):
        deck = dict(recipe={"nodes": 5001, "analysis": "sim", "pex": True})
        self.assertEqual(len(b.qualification_settings("ngspice", deck)), 3)
        self.assertEqual(len(b.qualification_settings("ngspice", deck, True)), 6)
        deck["recipe"]["nodes"] = 4999
        self.assertEqual(len(b.qualification_settings("ngspice", deck)), 6)
        self.assertEqual(b.qualification_settings("zams", deck), ["default", "cx", "ax"])

    def test_plan(self):
        for seconds, threads, expected in [(9, 8, 0), (10, 8, 5), (59, 1, 3),
                                           (60, 8, 3), (600, 8, 3), (601, 8, 0)]:
            self.assertEqual(b.measured_repeats(seconds, threads), expected)
        plan = list(b.stage2_plan("00", b.DEFAULTS, b.DEFAULTS, 5))
        self.assertEqual(len(plan), 6)
        self.assertEqual(plan[0][0], 0)
        self.assertEqual(plan[0][1], plan[1][1][::-1])
        self.assertEqual(plan[1][1], next(b.stage2_plan("01", b.DEFAULTS, b.DEFAULTS, 5))[1])
        chosen = dict(b.DEFAULTS, zams="cx")
        for ng in ("klu-1e-3", "klu-1e-4"):
            chosen["ngspice"] = ng
            plan = list(b.stage2_plan("00", b.DEFAULTS, chosen, 3))
            self.assertEqual(len(plan), 4)
            self.assertEqual(len(plan[0][1]), 3 if ng == "klu-1e-3" else 4)
            self.assertEqual(plan[1][1], plan[0][1][::-1])
            self.assertEqual(plan[1][1][0], ("zams", "cx", "global_qualified"))

    def test_noise(self):
        self.assertEqual(b.noise_flags([1, 1, 1, 1.05, 100]), [])
        self.assertEqual(b.noise_flags([100, 1, 1, 1.051, 1]), ["IQR"])
        self.assertEqual(b.noise_flags([1, 1, 1.08], 1), [])
        self.assertEqual(b.noise_flags([1, 1, 1.081], 1.01), ["RANGE", "STEAL"])
        calib = dict.fromkeys(b.METRICS, 100)
        self.assertFalse(b.noise_flags([], 0, calib, dict.fromkeys(b.METRICS, 110)))
        self.assertEqual(len(b.noise_flags([], 0, calib, calib, dict.fromkeys(b.METRICS, 80))), 2)

    def test_watchdog_and_steal(self):
        self.assertTrue(b.can_start_run(1920, 1800))
        self.assertFalse(b.can_start_run(1919.99, 1800))
        self.assertFalse(b.can_start_run(-1, 1))
        with tempfile.TemporaryDirectory(dir=".") as directory:
            p = Path(directory)/"stat"
            p.write_text("cpu0 5 2 1 2 0 0 0 1 2 0\ncpu1 2 2 2 2 2 2 2 2 0 0\n")
            self.assertEqual(b.cpu_ticks(1, p), (11, 1))
        self.assertEqual(b.steal_delta((11, 1), (111, 3)), 2)

    def test_report(self):
        rows = [row("a", wall=4), row("a", "zams"), row("b", wall=9), row("b", "zams"),
                row("c", status="TIMEOUT", wall=100), row("c", "zams", wall=2),
                row("d"), row("d", "zams", "ZAMS_REF_MISMATCH"),
                row("e", status="DISPUTED", stage=0, role="reference"),
                row("u", wall=3, cohort="UNSEEN"), row("u", "zams", cohort="UNSEEN"),
                row("v", cohort="UNSEEN"), row("v", "zams", "TIMEOUT", 90, cohort="UNSEEN"),
                row("best", wall=.01, role="oracle")]
        text = b.render_report_markdown(rows)
        self.assertIn("6.000× · N_pass/N_total 2/5", text)
        self.assertIn("3.000× · N_pass/N_total 1/2", text)
        self.assertIn("gap 2.000×", text)
        self.assertLess(text.index(">= 50.00×"), text.index("Geomean"))
        self.assertIn("Zams slower by >= 90.00×", text)
        self.assertLess(text.index("ZAMS_REF_MISMATCH"), text.index("Geomean"))
        self.assertIn("DISPUTED 1", text)
        self.assertNotIn("best", text.split("ORACLE — EXCLUDES SEARCH COST")[0])

    def test_timeout_median_bounds(self):
        for samples, planned, status, bound in [
                ([100, 101, "TIMEOUT"], 3, "TIMEOUT", None),
                ([100, "TIMEOUT"], None, "TIMEOUT", None),
                (["TIMEOUT"], 5, "TIMEOUT", 1200),
                ([100, "TIMEOUT", "TIMEOUT"], 3, "TIMEOUT", 1200),
                ([100, "TIMEOUT", "TIMEOUT"], 5, "TIMEOUT", None),
                (["TIMEOUT", "CRASH"], 3, "CRASH", None),
                (["CRASH", "TIMEOUT"], 3, "CRASH", None)]:
            for sim, other in (("zams", "ngspice"), ("ngspice", "zams")):
                with self.subTest(samples=samples, planned=planned, sim=sim):
                    ref = {"timeout_s": 1200}
                    if planned:
                        ref["measured_repeats"] = planned
                    rows = [row(sim=sim, status=s if isinstance(s, str) else "PASS",
                                wall=1201 if isinstance(s, str) else s, reference=ref, repeat=i)
                            for i, s in enumerate(samples, 1)]
                    self.assertEqual(b._summary(rows), (status, bound))
                    report = b.render_report_markdown(rows+[row(sim=other, wall=100)])
                    ratio = "—"
                    if bound is not None:
                        ratio = ("Zams slower by " if sim == "zams" else "")+">= 12.00×"
                    states = f"PASS|{status}" if sim == "zams" else f"{status}|PASS"
                    self.assertIn(f"|KNOWN|d|{states}|{ratio}|", report)
                    self.assertIn("N_pass/N_total 0/1", report)

    def test_timeout_uses_minimum_limit(self):
        rows = [row(status="TIMEOUT", reference={"timeout_s": 1800}),
                row(status="TIMEOUT", wall=1200)]
        self.assertEqual(b._summary(rows), ("TIMEOUT", 1200))

    def test_unpaired_and_partial(self):
        rows = [row(instance={"id": "a", "boot_id": "b1"}), row(sim="zams", instance={"id": "b", "boot_id": "b1"})]
        with self.assertRaises(ValueError):
            b.render_report_markdown(rows)
        rows[0].update(instance={"id": "b", "boot_id": "b1"}, reference={"measured_repeats": 3}, repeat=1)
        self.assertIn("INCOMPLETE", b.render_report_markdown(rows))


class Integration(unittest.TestCase):
    def test_cli_budget_and_absolute_deadline(self):
        with tempfile.TemporaryDirectory(dir=".") as directory, \
                patch("bench.time.time", return_value=1000), patch("bench.time.monotonic", return_value=20):
            argv = ["bench.py", "--output", directory, "--run-id", "budget", "--instance", "vm",
                    "--ngspice-only-preflight"]
            for flags, remaining, expected in [([], 50000, 21600), (["--budget-s", "43200"], 50000, 43200),
                                                (["--budget-s", "43200"], 25000, 25000)]:
                with patch("sys.argv", argv+["--deadline", str(1000+remaining)]+flags), \
                        patch.object(b.Runner, "run", autospec=True, return_value=True) as run:
                    b.main()
                    self.assertEqual(run.call_args.args[0].end, 20+expected)

    def test_stage2_resume_timeout_and_publication(self):
        m = fixture()
        d = dict(m["cohorts"]["cohort_a_known"][0], cohort="KNOWN", hash="0"*64)
        with tempfile.TemporaryDirectory(dir=".") as directory:
            root = Path(directory)
            (root/(d["id"]+".sp")).write_text("* model")
            args = SimpleNamespace(inputs=root, output=root, run_id="x", instance="vm",
                                   manifest=Path("manifest.json"), deadline=time.time()+21000,
                                   s3_prefix="s3://b/runs/x", resume=False, cgroup=root)
            plot = {"time": [0., 1.], "v(x)": [0., 1.]}
            probe = dict(pointer_chase_ns=1, stream_triad_gbs=1, quick=False)

            def process(text, sim, *unused):
                expired = sim == "zams"
                return (dict(steal_pct=0, timed_out=expired, reference={"timeout_s": 1200},
                             status="TIMEOUT" if expired else None, reason="timeout" if expired else None,
                             exit_code=-9 if expired else 0, wall_s=1200 if expired else 10,
                             solve_s=10, argv=[sim], started_at="2026-01-01T00:00:00Z",
                             solver="klu", memory_peak_bytes=2, maxrss_bytes=1), plot)

            with patch("bench.calibrate", return_value=probe), patch("bench.upload") as upload, \
                    patch("bench.run_analysis", side_effect=process) as run:
                for resume in (False, True):
                    args.resume = resume
                    runner = b.Runner(args, m)
                    runner.baseline = probe
                    runner.meta = {s: dict(version="v", binary_sha256="a"*64,
                                           dockerfile_sha256=b.fetch.sha256("Dockerfile"),
                                           osdi_sha256="b"*64 if s == "zams" else None) for s in b.SIMS}
                    runner.meta["ngspice"].update(source_sha256=b.fetch.NG_SHA)
                    runner.refs[d["id"]] = plot, {"diagnostic": "MATCH"}
                    runner.solves[d["id"]] = 10
                    runner.timed(d, 8, b.DEFAULTS)
                    self.assertEqual(run.call_count, 7)
                    self.assertEqual(len(runner.rows), 7)
                    self.assertGreaterEqual(upload.call_count, 7)
                    schema = json.loads(Path("result.schema.json").read_text())
                    for r in runner.rows:
                        required = set(schema["required"])
                        if r["simulator"] == "ngspice":
                            required.add("source_sha256")
                        self.assertTrue(required.issubset(set(r)))
                        self.assertLessEqual(set(r), schema["properties"].keys())
                        self.assertIn(r["status"], schema["properties"]["status"]["enum"])
                        self.assertTrue(r["instance"].get("boot_id"))
                        self.assertTrue(r.get("pair_id"))

    def test_campaign(self):
        m = fixture()
        with tempfile.TemporaryDirectory(dir=".") as directory:
            root = Path(directory)
            for group in m["cohorts"].values():
                for d in group:
                    d.update(domain="analog")
                    d["recipe"]["score"] = {"vectors": ["v(x)"]}
                    (root/(d["id"]+".sp")).write_text("* device")
            args = SimpleNamespace(inputs=root, output=root, run_id="x", instance="vm",
                                   manifest=Path("manifest.json"), deadline=time.time()+21000,
                                   s3_prefix=None, resume=False, cgroup=root, selections=[], completed=[])
            probe = dict(pointer_chase_ns=1, stream_triad_gbs=1, quick=False)
            meta = dict(version="v", binary_sha256="a"*64, osdi_sha256="b"*64)

            def process(text, sim, analysis, threads, setting, *unused):
                mismatch = setting == "diagnostic" and text.startswith("tt09-tdc-rc-pex")
                disputed = setting == "ref-b" and text.startswith("caravel-ring-osc")
                shift = .02 if mismatch or disputed else 0
                plot = {"time": [0., 1.], "v(x)": [shift, 1.+shift]}
                return (dict(steal_pct=0, timed_out=False, reference={"timeout_s": 1200},
                             status=None, reason=None, exit_code=0, wall_s=3 if setting=="cx" else 10,
                             solve_s=10, argv=[sim], started_at="2026-01-01T00:00:00Z",
                             solver="klu", memory_peak_bytes=2, maxrss_bytes=1), plot)

            with patch("bench.assert_swap_zero"), patch("bench.calibrate", return_value=probe), \
                    patch("bench.version_info", return_value=meta), \
                    patch("bench.fetch.verify_staged"), patch("bench.run_parity") as parity, \
                    patch("bench.run_analysis", side_effect=process):
                runner = b.Runner(args, m)
                runner.run()
                parity.assert_called_once()
                report = b.render_report_markdown(runner.rows)
                self.assertIn("DISPUTED 1 caravel-ring-osc", report)
                self.assertIn("ZAMS_REF_MISMATCH 1 tt09-tdc-rc-pex", report)
                self.assertIn("3.333× · N_pass/N_total 3/3", report)
                self.assertIn("3.333× · N_pass/N_total 1/3", report)
                self.assertTrue((runner.out/"complete.done").exists())
                for r in runner.rows:
                    if r["role"] == "global_qualified" and r["simulator"] == "zams":
                        self.assertEqual(r["setting"], "cx")
                    if r["cohort"] == "UNSEEN":
                        self.assertNotEqual(r["stage"] == 1 and r["simulator"] == "zams", True)
                    if r["threads"] == 4:
                        self.assertEqual(r["stage"], 1)

    def test_noisy_publication(self):
        with tempfile.TemporaryDirectory(dir=".") as directory:
            root = Path(directory)
            args = SimpleNamespace(inputs=root, output=root, run_id="x", instance="vm",
                                   manifest=Path("manifest.json"), deadline=time.time()+21000,
                                   s3_prefix=None, resume=False, cgroup=root)
            runner = b.Runner(args, fixture())
            runner.solves["d"] = 100
            runner.baseline = probe = dict.fromkeys(b.METRICS, 1)
            for i, wall in enumerate((100, 100, 109), start=1):
                runner.finish(row(wall=wall, threads=8, repeat=i, stage=2, timed_out=False,
                                  steal_pct=0), probe, probe)
            self.assertEqual([r["wall_s"] for r in runner.rows], [100, 100, 109])
            self.assertEqual(runner.rows[-1]["status"], "NOISY")
            self.assertIn("RANGE", runner.rows[-1]["noise_flags"])
            self.assertTrue((runner.out/"noisy.done").exists())
            self.assertFalse((runner.out/"complete.done").exists())
            self.assertEqual(len(list(runner.out.glob("*.json"))), 3)

    def test_guard_precedes_process(self):
        with tempfile.TemporaryDirectory(dir=".") as directory:
            with patch("bench.timed_process") as timed:
                def deny(timeout):
                    self.assertEqual(timeout, 1800)
                    raise b.Deadline
                with self.assertRaises(b.Deadline):
                    b.run_analysis("test", "zams", "sim", 1, "default", "default", directory, deny, ".")
                timed.assert_not_called()

    def test_fresh_resume_never_splices_timings(self):
        with tempfile.TemporaryDirectory(dir=".") as directory:
            root = Path(directory)
            for index in (1, 2):
                attempt = root/f"vm-{index}"
                attempt.mkdir()
                for sim in b.SIMS:
                    r = row(sim=sim, stage=2, threads=8, manifest_sha256="a"*64,
                            instance={"id": str(index), "boot_id": f"b-{index}"})
                    (attempt/(sim+".json")).write_text(json.dumps(r))
            (root/"vm-2"/"d-8.done").write_text("a"*64)
            rows = b.report_rows(root)
            self.assertEqual([r["instance"]["id"] for r in rows], ["2", "2"])
            (root/"vm-1"/"d-8.done").write_text("a"*64)
            with self.assertRaises(ValueError):
                b.report_rows(root)

    def test_report_separates_split_rerun_tracks_and_keeps_exclusions(self):
        with tempfile.TemporaryDirectory(dir=".") as directory:
            root = Path(directory)
            first = root/"vm-1"
            first.mkdir()
            (first/"resume-index.json").write_text("{}")
            (first/"quarantine.json").write_text(json.dumps([
                row("q", stage=0, status="INCONCLUSIVE", parity_status="QUARANTINED",
                    manifest_sha256="a"*64, reason="passive parity failed")]))
            (first/"result.json").write_text(json.dumps(row("d", stage=2, threads=1, manifest_sha256="a"*64)))
            (first/"d-1.done").write_text("a"*64)
            for index, role in enumerate(b.ROLES, start=2):
                attempt = root/f"rerun-{index}"
                attempt.mkdir()
                (attempt/f"d-1-{role}.done").write_text("a"*64)
                for sim in b.SIMS:
                    r = row("d", sim, stage=2, role=role, threads=1, manifest_sha256="a"*64,
                            instance={"id": str(index), "boot_id": f"b-{index}"},
                            reference={"split_track": True})
                    (attempt/(sim+".json")).write_text(json.dumps(r))
            self.assertEqual(len(b.report_rows(root)), 2)
            rerun = b.report_rows(root, rerun=True)
            self.assertEqual(len(rerun), 5)
            self.assertEqual(b.render_report_markdown(rerun).count("N_pass/N_total 1/2"), 2)
