"""Unit tests for osb_exec.c host-owned exec timing and POSIX signal preservation."""
# SPDX-License-Identifier: Apache-2.0
import json
from pathlib import Path
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parent.parent


class OsbExecTests(unittest.TestCase):
    def test_compile_timing_and_signal_preservation(self):
        with tempfile.TemporaryDirectory() as tmp:
            exe = Path(tmp) / "osb-exec"
            meta = Path(tmp) / "meta.json"
            subprocess.run(
                ["gcc", "-O2", "-Wall", "-Wextra", "-Werror", "-o", str(exe), str(ROOT / "osb_exec.c")],
                check=True,
            )
            # Normal exit 0 with CPU work
            p = subprocess.run(
                [str(exe), "--meta", str(meta), "python3", "-c", "sum(i*i for i in range(200000))"],
                capture_output=True, text=True, check=False,
            )
            self.assertEqual(p.returncode, 0)
            data = json.loads(meta.read_text())
            self.assertGreater(data["exec_wall_s"], 0.0)
            self.assertGreater(data["cpu_s"], 0.0)
            self.assertGreater(data["peak_rss_bytes"], 0)
            self.assertEqual(data["exit_code"], 0)

            # Signal preservation: SIGKILL (9) -> 137
            meta2 = Path(tmp) / "meta_sig.json"
            p2 = subprocess.run(
                [str(exe), "--meta", str(meta2), "python3", "-c", "import os, signal; os.kill(os.getpid(), signal.SIGKILL)"],
                capture_output=True, text=True, check=False,
            )
            self.assertEqual(p2.returncode, 137)
            self.assertEqual(json.loads(meta2.read_text())["exit_code"], 137)

            # Pre-planted file MUST be rejected (O_CREAT|O_EXCL|O_NOFOLLOW) with exit 126
            planted = Path(tmp) / "planted.json"
            planted.write_text('{"exec_wall_s": 0.0001}\n')
            p3 = subprocess.run(
                [str(exe), "--meta", str(planted), "true"],
                capture_output=True, text=True, check=False,
            )
            self.assertEqual(p3.returncode, 126)


if __name__ == "__main__":
    unittest.main()
