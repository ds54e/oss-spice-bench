"""Exercise the CLI, deck adapters, raw parsing and Step 0 without simulator binaries."""
import io
import json
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

import bench
import verify


class Preflight(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(dir=".")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.out = self.root/"test"
        m = json.loads(Path("manifest.json").read_bytes())
        self.decks = {d["id"]: d for group in m["cohorts"].values() for d in group}
        for name, deck in self.decks.items():
            (self.root/(name+".sp")).write_text("* fixture")
            for extra in deck.get("extra_includes", []):
                (self.root/extra["name"]).write_text("* fixture")
        self.fail = False
        self.ref_failure = None
        self.peak = 8
        self.log = "Using KLU as Direct Linear Solver"

    def process(self, argv, home, threads, timeout, cgroup, *, sample_threads, memory_max):
        self.assertEqual(argv[:3], ["ngspice", "-b", "-r"])
        self.assertEqual((threads, memory_max), (8, 12*1024**3))
        self.assertIn("set num_threads=8", (home/".spiceinit").read_text())
        text = Path(argv[-1]).read_text()
        name = text.splitlines()[0]
        ref_a = ".options "+verify.REF_A in text
        ref_b = ".options "+verify.REF_B in text
        self.assertEqual("reltol=" in text, ref_a or ref_b)
        self.assertEqual(timeout, 3600 if ref_a or ref_b else 1200)
        self.assertIn(".options klu\n", text)
        self.assertEqual(sample_threads, name == "SKY130 OpenMP probe")
        result = dict(solve_s=10, wall_s=12, maxrss_bytes=123, memory_peak_bytes=456,
                      timed_out=False, exit_code=0)
        flag = "real"
        if sample_threads:
            result["peak_threads"] = self.peak
            labels = ["time time", "vd#branch current"]
            rows = [[0, 0], [verify.PROBE_STOP_S, -1]]
        elif ".dc " in text:
            labels = ["vg voltage", "vd#branch current"]
            rows = [[i*.18, -1] for i in range(11)]*11
        elif ".op\n" in text:
            labels, rows = ["vx#branch current"], [[-1]]
        elif ".ac " in text:
            flag = "complex"
            labels = ["frequency frequency",
                      "vg#branch current" if "i(vg)" in text else "vx#branch current"]
            rows = [["1e6,0" if "1meg" in text else "1000,0", "1,1"]]
            if self.fail and "cap_var_lvt" in text:
                rows[0][1] = "0,0"
        else:
            recipe = self.decks[name]["recipe"]
            labels = ["time time"]+[v[2:-1]+" voltage" for v in recipe["score"]["vectors"]]
            rows = [[i/100*recipe["stop_s"]]+[1.8*(i % 2)]*(len(labels)-1) for i in range(101)]
            if recipe.get("uic"):
                rows[0][0] = 1e-11
            if ref_a or ref_b:
                result.update(wall_s=23 if ref_a else 34, solve_s=20 if ref_a else 30)
            if ref_b and name == "jku-cdac-12b-pex":
                if self.ref_failure == "dispute":
                    for row in rows:
                        row[1] += .1
                elif self.ref_failure == "timeout":
                    result.update(timed_out=True, exit_code=-9, solve_s=None)
            if self.fail:
                index = list(self.decks).index(name)
                if index == 0:
                    result["exit_code"] = 1
                elif index == 1:
                    labels[-1] = "other voltage"
                elif index == 2:
                    rows[5][1] = "nan"
                elif index == 3:
                    rows.pop()
                elif index == 4:
                    result["solve_s"] = None
                elif index == 5:
                    for row in rows[6:]:
                        row[1] = 0
        raw = (f"Flags: {flag}\nNo. Variables: {len(labels)}\nNo. Points: {len(rows)}\nVariables:\n"
               + "".join(f"{i} {label}\n" for i, label in enumerate(labels))+"Values:\n"
               + "".join(f"{i} "+" ".join(map(str, row))+"\n" for i, row in enumerate(rows)))
        Path(argv[3]).write_text(raw)
        return result, self.log

    def run_cli(self, success, refs=False, expected_runs=None):
        argv = ["bench.py", "--ngspice-only-preflight", "--inputs", str(self.root),
                "--output", str(self.root), "--run-id", "test", "--instance", "i-test",
                "--deadline", str(time.time()+7000), "--memory-max", "12G",
                "--instance-type", "c8a.2xlarge"]
        if refs:
            argv.append("--preflight-refs")
        with patch("sys.argv", argv), patch("sys.stdout", new_callable=io.StringIO) as output, \
                patch("bench.fetch.verify_staged") as staged, patch("bench.check_openmp") as omp, \
                patch("bench.version_info", return_value={}) as version, \
                patch("bench.build_zams_command", side_effect=AssertionError), \
                patch("bench.timed_process", side_effect=self.process) as process:
            if success:
                bench.main()
            else:
                with self.assertRaises(SystemExit):
                    bench.main()
            staged.assert_called_once()
            version.assert_called_once_with("ngspice", self.out)
            omp.assert_called_once()
            self.table = output.getvalue()
            self.assertIn("|Deck|Parse|", self.table)
            if expected_runs is None:
                expected_runs = len(self.decks)*(3 if refs else 1)
                for name in self.decks:
                    self.assertIn("|"+name+"|", self.table)
            self.assertEqual(process.call_count, 1+14+expected_runs)
        self.assertEqual(bench.report_rows(self.out), [])
        self.assertFalse((self.out/"report.md").exists())
        return json.loads((self.out/"preflight_ngspice.json").read_text())

    def test_all_decks_and_step_zero(self):
        report = self.run_cli(True)
        self.assertEqual(report["status"], "PASS")
        self.assertEqual(report["instance"]["type"], "c8a.2xlarge")
        self.assertEqual(report["setting"], "klu-1e-3")
        parity = json.loads((self.out/"parity.json").read_text())
        self.assertEqual(parity["peak_threads"], 8)
        self.assertEqual(len(parity["measurements"]), 14)
        self.assertEqual({r["simulator"] for r in parity["measurements"]}, {"ngspice"})
        self.assertEqual([r["deck_id"] for r in report["decks"]], list(self.decks))
        for row in report["decks"]:
            self.assertNotIn("ref-a", row)
            self.assertTrue(row["in_window"] and row["vectors_ok"])
            self.assertNotIn("log_tail", row)
            self.assertEqual(set(row["vectors"]), set(row["activity"]))
            self.assertEqual((row["solve_s"], row["wall_s"], row["maxrss_bytes"],
                              row["memory_peak_bytes"]), (10, 12, 123, 456))

    def test_uic_self_score_rejects_broken_grid(self):
        deck = self.decks["jku-cdac-12b-pex"]
        recipe = deck["recipe"]
        self.assertTrue(recipe["uic"])
        plot = {"time": [1e-11, recipe["stop_s"]], "v(ctop)": [0., 1.]}
        result = dict(status=None, reason=None, solve_s=10, wall_s=12, maxrss_bytes=1,
                      memory_peak_bytes=2)
        self.assertTrue(bench.preflight_row(deck, result, plot)["vectors_ok"])
        options = bench.score_options(deck)
        options["grid"] = [0., recipe["stop_s"]]
        with patch("bench.score_options", return_value=options):
            row = bench.preflight_row(deck, result, plot)
        self.assertFalse(row["vectors_ok"])
        self.assertIn("incomplete grid", row["reason"])

    def test_preflight_refs_all_decks(self):
        with patch("bench.verify.check_reference", wraps=verify.check_reference) as check:
            report = self.run_cli(True, refs=True)
        self.assertEqual(report["status"], "PASS")
        self.assertEqual(check.call_count, len(self.decks))
        self.assertIn("|ref-a wall s|ref-a solve s|ref-b wall s|ref-b solve s|Agreement|", self.table)
        self.assertEqual(self.table.count("|23.000|20.000|34.000|30.000|PASS|"), len(self.decks))
        for row, call in zip(report["decks"], check.call_args_list, strict=True):
            deck = self.decks[row["deck_id"]]
            self.assertEqual(len(call.args), 3)
            self.assertEqual(call.kwargs, bench.score_options(deck))
            self.assertEqual(row["ref_status"], "PASS")
            self.assertEqual((row["ref-a"]["wall_s"], row["ref-a"]["solve_s"]), (23, 20))
            self.assertEqual((row["ref-b"]["wall_s"], row["ref-b"]["solve_s"]), (34, 30))

    def test_preflight_refs_disputed(self):
        self.ref_failure = "dispute"
        report = self.run_cli(False, refs=True)
        self.assertEqual(report["status"], "FAIL")
        self.assertEqual(report["decks"][0]["ref_status"], "DISPUTED")
        self.assertIn("|DISPUTED|", self.table)
        self.assertEqual(report["decks"][-1]["ref_status"], "PASS")

    def test_preflight_refs_timeout(self):
        self.ref_failure = "timeout"
        report = self.run_cli(False, refs=True)
        self.assertEqual(report["status"], "FAIL")
        row = report["decks"][0]
        self.assertEqual(row["ref-b"]["status"], "TIMEOUT")
        self.assertEqual(row["ref_status"], "UNAVAILABLE")
        self.assertIn("|34.000|—|UNAVAILABLE|", self.table)

    def test_watchdog_preserves_partial_reference_times(self):
        allowances = iter([True, False])
        def fits(remaining, timeout):
            return next(allowances) if timeout == bench.REFERENCE_TIMEOUT else True

        with patch("bench.can_start_run", side_effect=fits):
            report = self.run_cli(False, refs=True, expected_runs=2)
        self.assertEqual(report["status"], "INCOMPLETE")
        row, = report["decks"]
        self.assertEqual(row["ref_status"], "INCOMPLETE")
        self.assertEqual(row["ref-a"]["solve_s"], 20)
        self.assertNotIn("ref-b", row)
        self.assertIn("|23.000|20.000|—|—|INCOMPLETE|", self.table)

    def test_cli_rejects_refs_outside_preflight(self):
        with patch("sys.argv", ["bench.py", "--preflight-refs"]), \
                patch("sys.stderr", new_callable=io.StringIO) as error, self.assertRaises(SystemExit):
            bench.main()
        self.assertIn("--preflight-refs requires --ngspice-only-preflight", error.getvalue())

    def test_failures_preserve_all_rows(self):
        self.fail = True
        report = self.run_cli(False)
        self.assertEqual(report["status"], "FAIL")
        self.assertIn("cap_var_lvt", report["step0_error"])
        rows = report["decks"]
        self.assertEqual(rows[0]["parse_status"], "CRASH")
        for row, reason in zip(rows[1:], ("missing vectors", "nonfinite", "final time",
                                         "missing solve", "cycles"), strict=True):
            self.assertIn(reason, row["reason"])
        self.assertFalse(rows[4]["in_window"])

    def test_log_tail_only_for_parse_or_vector_failures(self):
        self.fail = True
        lines = [f"diagnostic {i}" for i in range(20)]
        self.log += "\n" + "\n \t\n".join(lines) + "\n\n"
        rows = self.run_cli(False)["decks"]
        self.assertEqual(rows[0]["parse_status"], "CRASH")
        self.assertEqual(rows[1]["parse_status"], "PASS")
        self.assertFalse(rows[1]["vectors_ok"])
        for i in (0, 1, 2, 3, 5):
            self.assertEqual(rows[i]["log_tail"], lines[-15:])
        self.assertNotIn("log_tail", rows[4])

    def test_thread_failure_blocks_preflight(self):
        self.peak = 7
        self.assertIn("thread mismatch", self.run_cli(False)["step0_error"])

    def test_admission_and_activity_are_independent(self):
        deck = self.decks["jku-adc-bridge"]
        recipe = deck["recipe"]
        plot = {"time": [0, recipe["stop_s"]], **{v: [0, 1.8] for v in recipe["score"]["vectors"]}}
        result = dict(status=None, reason=None, wall_s=5, memory_peak_bytes=2, maxrss_bytes=1)
        for solve, expected in ((9.99, False), (10, True), (600, True), (600.01, False)):
            row = bench.preflight_row(deck, dict(result, solve_s=solve), plot)
            self.assertEqual(row["in_window"], expected)
            self.assertTrue(row["vectors_ok"])
            if not expected:
                self.assertIn("outside", row["reason"])
                self.assertNotIn("log_tail", row)
        for extra in (0, 1):
            limit = 12*1024**3
            row = bench.preflight_row(deck, dict(result, solve_s=10, maxrss_bytes=limit+extra), plot, limit)
            self.assertEqual(row["rss_ok"], extra == 0)
        for last in (float("inf"), .89, 0):
            plot[recipe["score"]["vectors"][-1]] = [0, last]
            self.assertFalse(bench.preflight_row(deck, dict(result, solve_s=10), plot)["vectors_ok"])
