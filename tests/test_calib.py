import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

from osb.exec import CALIB_V3_POLICY_ID, evaluate_calib_block
from osb.replay import _recompute_calib_and_host_unstable
from osb.vm_driver import parse_calib_v3_probe


class Calibration(unittest.TestCase):
    def test_native(self):
        with tempfile.TemporaryDirectory(dir=".") as work:
            exe = str(Path(work).resolve() / "calib")
            subprocess.run(
                ["gcc", "-std=c11", "-O2", "-Wall", "-Wextra", "-Werror", "calib.c", "-o", exe, "-lm"],
                check=True,
                env={**os.environ, "TMPDIR": str(Path(work).resolve())},
            )
            for flags in (["--quick"], ["--iters", "3", "--quick"]):
                output = subprocess.check_output([exe, *flags], text=True)
                self.assertEqual(len(output.splitlines()), 1)
                data = json.loads(output)
                self.assertEqual(data["calib_version"], 3)
                self.assertIs(data["quick"], True)
                self.assertIsInstance(data["pinned_cpu"], int)
                self.assertGreaterEqual(data["pinned_cpu"], 0)
                self.assertEqual(data["anon_hugepages_kb"], 0)
                for k in ("cpu_compute_ns", "pointer_chase_ns", "l3_chase_ns", "dram_chase_ns", "stream_triad_gbs"):
                    self.assertGreater(data[k], 0)
                parsed = parse_calib_v3_probe(output)
                self.assertIsNotNone(parsed)
                self.assertEqual(parsed["calib_version"], 3)
            for flags in (["--iters"], ["--iters", "0"], ["--iters", "-1"], ["--iters", "3.5"], ["--bogus"]):
                result = subprocess.run([exe, *flags], capture_output=True)
                self.assertNotEqual(result.returncode, 0)
                self.assertFalse(result.stdout)

    def test_calib_v3_dual_gate_and_replay_invariants(self):
        def mk_probe(*, cpu=10.0, bw=40.0, pinned_cpu=0, quick=False, n=5):
            return {
                "calib_version": 3,
                "pinned_cpu": pinned_cpu,
                "quick": quick,
                "cpu_compute_ns": cpu,
                "stream_triad_gbs": bw,
                "cpu_samples_ns": [cpu] * n,
                "triad_samples_gbs": [bw] * n,
            }

        # Stable within <=5% CPU and <=10% BW
        ok_blk = evaluate_calib_block(mk_probe(cpu=10.0, bw=40.0), mk_probe(cpu=10.4, bw=43.5), attempt=1)
        self.assertTrue(ok_blk["accepted"])
        self.assertEqual(ok_blk["policy_id"], CALIB_V3_POLICY_ID)
        self.assertEqual(ok_blk["failed_metrics"], [])

        # CPU drift > 5% (direction-independent symmetric drift) MUST fail even if BW is identical
        cpu_fail = evaluate_calib_block(mk_probe(cpu=10.6, bw=40.0), mk_probe(cpu=10.0, bw=40.0), attempt=1)
        self.assertFalse(cpu_fail["accepted"])
        self.assertEqual(cpu_fail["failed_metrics"], ["cpu_compute_ns"])

        # BW drift > 10% MUST fail even if CPU is identical
        bw_fail = evaluate_calib_block(mk_probe(cpu=10.0, bw=40.0), mk_probe(cpu=10.0, bw=35.0), attempt=1)
        self.assertFalse(bw_fail["accepted"])
        self.assertEqual(bw_fail["failed_metrics"], ["stream_triad_gbs"])

        # quick=True rejected in production/replay
        q_fail = evaluate_calib_block(mk_probe(quick=True), mk_probe(quick=True), attempt=1)
        self.assertFalse(q_fail["accepted"])
        self.assertEqual(q_fail["failed_metrics"], ["invalid_probe"])

        # pinned_cpu mismatch rejected
        pin_fail = evaluate_calib_block(mk_probe(pinned_cpu=0), mk_probe(pinned_cpu=1), attempt=1)
        self.assertFalse(pin_fail["accepted"])
        self.assertEqual(pin_fail["failed_metrics"], ["pinned_cpu_mismatch"])

        # Replay recomputes from raw samples (ignores tampered accepted=True) and rejects v2/v3 mixing
        tampered_blk = dict(cpu_fail)
        tampered_blk["accepted"] = True
        recomp, host_unstable = _recompute_calib_and_host_unstable([tampered_blk])
        self.assertTrue(host_unstable)
        self.assertFalse(recomp[0]["accepted"])
        with self.assertRaisesRegex(ValueError, "cannot mix"):
            _recompute_calib_and_host_unstable([
                ok_blk,
                {"attempt": 2, "before": 100.0, "after": 101.0, "accepted": True},
            ])
