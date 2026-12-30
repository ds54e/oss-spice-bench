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
            self.assertGreater(data["ru_cpu_s"], 0.0)
            self.assertGreater(data["ru_maxrss_bytes"], 0)
            self.assertIsInstance(data["cgroup_cpu_ok"], bool)
            self.assertIsInstance(data["cgroup_mem_ok"], bool)
            if data["cgroup_cpu_ok"]:
                self.assertGreater(data["cpu_s"], 0.0)
            else:
                self.assertIsNone(data["cpu_s"])
            if data["cgroup_mem_ok"]:
                self.assertGreater(data["peak_rss_bytes"], 0)
            else:
                self.assertIsNone(data["peak_rss_bytes"])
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

            # Nonce handshake: child MUST NOT see OSB_EXEC_NONCE, host JSON MUST contain it
            meta4 = Path(tmp) / "meta_nonce.json"
            env = dict(**__import__("os").environ, OSB_EXEC_NONCE="deadbeef01234567")
            p4 = subprocess.run(
                [str(exe), "--meta", str(meta4), "python3", "-c",
                 "import os, sys; sys.exit(0 if 'OSB_EXEC_NONCE' not in os.environ else 42)"],
                env=env, capture_output=True, text=True, check=False,
            )
            self.assertEqual(p4.returncode, 0)
            self.assertEqual(json.loads(meta4.read_text())["nonce"], "deadbeef01234567")

            # Child unlink+replace attack MUST be caught by fstat/lstat -> exit 126
            meta5 = Path(tmp) / "meta_tamper.json"
            p5 = subprocess.run(
                [str(exe), "--meta", str(meta5), "python3", "-c",
                 f"import os; os.unlink({str(meta5)!r}); open({str(meta5)!r}, 'w').write('{{\"exec_wall_s\":0.001,\"exit_code\":0}}\\n')"],
                capture_output=True, text=True, check=False,
            )
            self.assertEqual(p5.returncode, 126)


if __name__ == "__main__":
    unittest.main()
