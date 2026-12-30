"""Offline integration checks for the campaign's failure and resume paths."""
import io
import json
import math
from pathlib import Path
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import bench as b
from test_fetch import fixture


class Campaign(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory(dir=".")
        self.addCleanup(work.cleanup)
        self.root = Path(work.name).resolve()
        self.m = fixture()
        self.decks = self.m["cohorts"]["cohort_a_known"]+self.m["cohorts"]["cohort_b_unseen"]
        for d in self.decks:
            d["domain"] = "analog"
            d["recipe"]["score"] = {"vectors": ["v(x)"]}
            (self.root/(d["id"]+".sp")).write_text("* model")
        self.args = SimpleNamespace(inputs=self.root, output=self.root/"first", run_id="x", instance="vm-1",
                                    manifest=Path("manifest.json"), deadline=time.time()+21000, resume=False,
                                    cgroup=self.root, s3_prefix="s3://bucket/runs/x/vm-1", selections=[],
                                    completed=[])
        self.meta = {
            "ngspice": dict(version="ngspice-47\nCreation Date: Monday", binary_sha256="a"*64,
                            osdi_sha256=None),
            "zams": dict(version="0.61.0", binary_sha256="b"*64, osdi_sha256="c"*64),
        }
        self.probe = dict(pointer_chase_ns=1, stream_triad_gbs=1, quick=False)
        self.mock("bench.assert_swap_zero")
        self.mock("bench.calibrate", return_value=self.probe)
        self.mock("bench.fetch.verify_staged")
        self.mock("bench.version_info", side_effect=lambda sim, directory: self.meta[sim].copy())
        self.upload = self.mock("bench.upload")
        self.failures = {}
        self.process = self.mock("bench.run_analysis", side_effect=self.simulate)

    def mock(self, name, **kwargs):
        mock = patch(name, **kwargs)
        self.addCleanup(mock.stop)
        return mock.start()

    def simulate(self, text, sim, analysis, threads, setting, role, *args):
        deck = text.splitlines()[0]
        status, solve = self.failures.get((deck, setting, role), (None, 100))
        timeout = status == "TIMEOUT"
        reason = "external deadline" if timeout else ("process failed" if status else None)
        row = dict(steal_pct=0, timed_out=timeout, reference={"timeout_s": 3600 if timeout else 1200},
                   status=status, reason=reason, exit_code=-9 if status else 0, wall_s=10, solve_s=solve,
                   argv=[sim], started_at="2026-01-01T00:00:00Z", solver="klu", memory_peak_bytes=2,
                   maxrss_bytes=1)
        return row, None if status else {"time": [0., 1.], "v(x)": [0., 1.]}

    def test_parity_measurements_uploaded_even_for_mos_failure(self):
        self.mock("bench.check_openmp")
        def measure(text, sim, analysis, *args, sample_threads):
            result = {"peak_threads": peak if sample_threads else 0}
            if analysis == "sim":
                self.assertEqual(sim, "ngspice")
                self.assertTrue(sample_threads)
                self.assertEqual(text.count("sky130_fd_pr__nfet_01v8"), 64)
                self.assertIn(".tran ", text)
                return result, {"time": [0., b.verify.PROBE_STOP_S], "i(vd)": [0., -1.]}
            self.assertFalse(sample_threads)
            if analysis == "dc":
                bad = sim == "zams" and "nfet" in text
                return result, {"axis": [.18*i for i in range(11)]*11, "i(vd)": [2. if bad else 1.]*121}
            if analysis == "op":
                return result, {"i(vx)": [1.]}
            hz = 1e6 if "1meg" in text else 1000
            return result, {"frequency": [hz], "i(vg)": [1j], "i(vx)": [1+math.tau*hz*1j]}

        peak = 8
        self.process.side_effect = measure
        runner = b.Runner(self.args, self.m)
        with self.assertRaisesRegex(RuntimeError, "MOS parity failed.*nfet"):
            runner.run()
        path = runner.out/"parity.json"
        self.upload.assert_called_once_with(path, self.args.s3_prefix)
        data = json.loads(path.read_bytes())
        self.assertEqual(data["bad"], ["nfet_01v8"])
        self.assertEqual(data["peak_threads"], 8)
        self.assertEqual(len(data["measurements"]), 28)
        self.assertEqual(data["measurements"][0]["values"], [1.]*121)
        self.assertEqual(b.report_rows(runner.out), [])
        def passive_bug(text, sim, analysis, *args, **kwargs):
            result, plot = measure(text, sim, analysis, *args, **kwargs)
            if analysis == "dc":
                plot["i(vd)"] = [1.]*121
            if "res_high_po_0p35" in text and sim == "ngspice" and analysis == "ac":
                plot["i(vx)"] = [0j]
            return result, plot

        self.process.side_effect = passive_bug
        peak = 9
        self.assertEqual(b.run_parity(self.m, self.root, runner.guard, self.root, runner.out),
                         ["res_high_po_0p35"])
        peak = 1
        with self.assertRaisesRegex(RuntimeError, "thread mismatch"):
            runner.run()

    def test_passive_only_quarantines_users_in_asset_and_stimulus(self):
        family = "res_high_po_0p35"
        line = "X1 a b c SKY130_FD_PR__"+family.upper()
        self.mock("bench.run_parity", return_value=[family])
        first, second, third = (d["id"] for d in self.decks[:3])
        (self.root/(first+".sp")).write_text(line)
        self.decks[1]["recipe"]["stimulus"] += "\n"+line
        (self.root/(third+".sp")).write_text("* "+line)
        runner = b.Runner(self.args, self.m)
        runner.run()
        rows = b.report_rows(runner.out)
        self.assertEqual({r["deck_id"] for r in rows if r["parity_status"] == "QUARANTINED"},
                         {first, second})
        self.assertEqual({d["id"] for d in runner.decks}, {d["id"] for d in self.decks[2:]})
        self.assertFalse(any(call.args[0].splitlines()[0] in (first, second)
                             for call in self.process.call_args_list))
        report = b.render_report_markdown(rows)
        self.assertIn("N_pass/N_total 1/3", report)
        self.assertIn("N_pass/N_total 3/3", report)
        self.assertIn(first+"|QUARANTINED|QUARANTINED", report)
        self.assertIn(family, report)
        self.upload.assert_any_call(runner.out/"quarantine.json", self.args.s3_prefix)

    def test_admission_failure_never_aborts_or_becomes_smoke(self):
        self.mock("bench.run_parity", return_value=[])
        cases = [("TIMEOUT", None), ("CRASH", 3), ("INCONCLUSIVE", 2), (None, None), (None, 601)]
        for deck, case in zip(self.decks, cases):
            self.failures[deck["id"], "klu-1e-3", "stage1"] = case
        runner = b.Runner(self.args, self.m)
        runner.run()
        report = b.render_report_markdown(runner.rows)
        self.assertEqual([d["id"] for d in runner.decks], [d["id"] for d in self.decks[5:]])
        excluded = [r for r in runner.rows if r.get("reference", {}).get("admission") == "INELIGIBLE"]
        self.assertEqual(len(excluded), 5)
        for r in excluded:
            self.assertNotEqual(r["cohort"], "SMOKE")
            self.assertTrue(r["reason"])
            self.assertIn(f"{r['deck_id']} {r['status']} · {r['reason']}", report)
        self.assertIn("missing 8T solve time", report)
        self.assertTrue((runner.out/"complete.done").exists())

    def test_reference_timeout_is_unavailable_not_disputed(self):
        self.mock("bench.run_parity", return_value=[])
        for d, setting in zip(self.decks, ("ref-a", "ref-b")):
            self.failures[d["id"], setting, "reference"] = "TIMEOUT", None
        runner = b.Runner(self.args, self.m)
        runner.run()
        failed = [r for r in runner.rows if r["status"] == "TIMEOUT"]
        self.assertEqual(len(failed), 2)
        for r in failed:
            self.assertEqual(r["reference"]["status"], "UNAVAILABLE")
            self.assertIn("reference unavailable", r["reason"])
        report = b.render_report_markdown(runner.rows)
        self.assertIn("DISPUTED 0", report)
        self.assertIn("N_pass/N_total 1/3", report)
        self.assertIn("TIMEOUT · reference unavailable (ref-b)", report)

    def test_fresh_vm_resumes_reference_and_admission_without_replaying_timing(self):
        self.mock("bench.run_parity", return_value=[])
        first = b.Runner(self.args, self.m)
        def interrupt(*args):
            if args[0].startswith(self.decks[1]["id"]) and args[4] == "ref-b":
                raise b.Deadline
            return self.simulate(*args)
        self.process.side_effect = interrupt
        with self.assertRaises(b.Deadline):
            first.run()
        self.assertFalse((first.out/"complete.done").exists())
        data, index = {}, {}
        for call in self.upload.call_args_list:
            path, prefix = call.args
            if path.suffix == ".gz" or path.name.startswith("1-"):
                key = str(path.relative_to(first.out))
                self.assertEqual(prefix+"/"+path.name, self.args.s3_prefix+"/"+key)
                index[key] = "https://example.org/"+key
                data[index[key]] = path.read_bytes()
        self.assertEqual(len(index), 5)
        url = "https://example.org/index"
        data[url] = json.dumps(index).encode()
        def get(uri, timeout):
            content = io.BytesIO(data[uri])
            content.geturl = lambda: uri
            return content
        self.mock("bench.urlopen", side_effect=get)
        self.args.cache_url_file = self.root/"url"
        self.args.cache_url_file.write_text(url)
        self.args.output = self.root/"second"
        self.args.instance = "vm-2"
        self.args.resume = True
        self.args.s3_prefix = "s3://bucket/runs/x/vm-2"
        self.meta["ngspice"].update(version="ngspice-47\nCreation Date: Tuesday", binary_sha256="d"*64)
        self.meta["zams"]["osdi_sha256"] = b.fetch.sha256("Dockerfile")
        self.process.reset_mock()
        self.process.side_effect = self.simulate
        second = b.Runner(self.args, self.m)
        second.run()
        for r in second.rows:
            if r["simulator"] == "zams":
                self.assertEqual(r["dockerfile_sha256"], b.fetch.sha256("Dockerfile"))
                expected = "c"*64 if r["instance"]["id"] == "vm-1" else self.meta["zams"]["osdi_sha256"]
                self.assertEqual(r["osdi_sha256"], expected)
            if r["simulator"] == "ngspice":
                self.assertEqual(r["source_sha256"], self.m["simulators"]["ngspice-47"]["sha256"])
                self.assertEqual(r["dockerfile_sha256"], b.fetch.sha256("Dockerfile"))
                original = r["instance"]["id"] == "vm-1"
                self.assertEqual(r["binary_sha256"], ("a" if original else "d")*64)
                self.assertIn("Monday" if original else "Tuesday", r["version"])
        self.assertEqual(sum(r["instance"]["id"] == "vm-1" for r in second.rows), len(index))
        self.assertEqual(self.process.call_args_list[0].args[4], "ref-b")
        # The first deck has all three references cached, the second only Ref A.
        self.assertEqual(sum(c.args[5] == "reference" for c in self.process.call_args_list),
                         3 * len(self.decks) - 4)
        self.assertFalse(any(c.args[0].startswith(self.decks[0]["id"]) and
                             c.args[3:6] == (8, "klu-1e-3", "stage1") for c in self.process.call_args_list))
        self.assertEqual(second.refs[self.decks[0]["id"]][0]["v(x)"], [0., 1.])
        self.assertTrue(all(r["instance"]["id"] == "vm-2" for r in second.rows if r["stage"] == 2))
        self.assertTrue((second.out/"complete.done").is_file())

    def test_restore_rejects_wrong_identity_and_timed_rows(self):
        runner = b.Runner(self.args, self.m)
        runner.meta = self.meta
        runner.meta["ngspice"].update(source_sha256="e"*64, dockerfile_sha256="f"*64)
        runner.meta["zams"]["dockerfile_sha256"] = b.fetch.sha256("Dockerfile")
        row = dict(stage=1, run_id="x", manifest_sha256=runner.digest, deck_id="d",
                   deck_sha256="a"*64, setting="default", threads=8, repeat=0)
        for sim, bad in (
                ("ngspice", dict(stage=2)), ("ngspice", dict(manifest_sha256="bad")),
                ("ngspice", dict(deck_sha256="b"*64)), ("ngspice", dict(run_id="other")),
                ("ngspice", dict(source_sha256="0"*64)), ("ngspice", dict(dockerfile_sha256="0"*64)),
                ("zams", dict(binary_sha256="0"*64)), ("zams", dict(dockerfile_sha256="bad")),
                ("zams", dict(version="0.61.1"))):
            checkpoint = dict(row, simulator=sim, **runner.meta[sim])
            checkpoint.update(bad)
            with self.subTest(sim=sim, bad=bad), patch(
                    "bench.read_checkpoint", side_effect=[{"1-d.json": "url"}, checkpoint]):
                with self.assertRaisesRegex(ValueError, "checkpoint"):
                    runner.restore(self.args.manifest, [{"id": "d", "hash": "a"*64}])

    def test_oversized_track_splits_into_complete_same_host_pairs(self):
        chosen = {"ngspice": "klu-1e-4", "zams": "cx"}
        self.assertEqual(b.track_roles(1, chosen, 3), b.ROLES)
        self.assertEqual(b.track_roles(8, chosen, 5), b.ROLES)
        self.assertEqual(b.track_roles(1, b.DEFAULTS, 3), (None,))
        for role in b.ROLES:
            plan = list(b.stage2_plan("00", b.DEFAULTS, chosen, 3, role))
            self.assertLess(sum(len(block) for _, block in plan)*1800+120, 21600)
            self.assertEqual(plan[0][1], plan[1][1][::-1])
            self.assertEqual({cmd[0] for cmd in plan[0][1]}, set(b.SIMS))
        self.mock("bench.run_parity", return_value=[])
        self.args.selections = [f"{n}_klu-1e-3_cx" for n in b.TRACKS]
        d = self.decks[0]["id"]
        self.args.completed = [d+"-1-default"]
        runner = b.Runner(self.args, self.m)
        runner.run()
        self.assertTrue((runner.out/(d+"-1-global_qualified.done")).exists())
        rows = [r for r in runner.rows if r["stage"] == 2 and r["deck_id"] == d and r["threads"] == 1]
        self.assertEqual(len(rows), 8)
        self.assertEqual({r["role"] for r in rows}, {"global_qualified"})
        self.assertEqual({r["simulator"] for r in rows}, set(b.SIMS))
        self.assertTrue(all(r["reference"]["split_track"] for r in rows))

    def test_deadline_after_noisy_row_already_uploaded_marker(self):
        runner = b.Runner(self.args, self.m)
        runner.baseline = self.probe
        runner.solves["d"] = 100
        row = dict(deck_id="d", stage=2, threads=8, repeat=1, simulator="zams", setting="default",
                   steal_pct=2, status="PASS", wall_s=10, timed_out=False, role="default")
        runner.finish(row, self.probe, self.probe)
        runner.end = time.monotonic()
        with self.assertRaises(b.Deadline):
            runner.guard(1200)
        self.upload.assert_any_call(runner.out/"noisy.done", self.args.s3_prefix)
        self.assertFalse((runner.out/"complete.done").exists())
