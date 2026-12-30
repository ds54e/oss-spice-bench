import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest


class Calibration(unittest.TestCase):
    def test_native(self):
        with tempfile.TemporaryDirectory(dir=".") as work:
            exe = str(Path(work).resolve()/"calib")
            subprocess.run(["gcc", "-std=c11", "-O2", "-Wall", "-Wextra", "-Werror",
                            "calib.c", "-o", exe, "-lm"], check=True,
                           env={**os.environ, "TMPDIR": str(Path(work).resolve())})
            for flags in (["--quick"], ["--iters", "1", "--quick"]):
                output = subprocess.check_output([exe, *flags], text=True)
                self.assertEqual(len(output.splitlines()), 1)
                data = json.loads(output)
                self.assertIs(data["quick"], True)
                for k in ("pointer_chase_ns", "stream_triad_gbs"):
                    self.assertGreater(data[k], 0)
            for flags in (["--iters"], ["--iters", "0"], ["--iters", "-1"],
                          ["--iters", "3.5"], ["--bogus"]):
                result = subprocess.run([exe, *flags], capture_output=True)
                self.assertNotEqual(result.returncode, 0)
                self.assertFalse(result.stdout)
