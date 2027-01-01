# SPDX-License-Identifier: Apache-2.0
"""Unit tests for SPICE3 `.raw` parser and interpolation (`osb/raw.py`)."""
from __future__ import annotations

import struct
import tempfile
import unittest
from pathlib import Path

from osb.raw import interpolate, read_plots, read_raw


class TestRawParser(unittest.TestCase):
    def test_binary_and_ascii_raw_plots_and_interpolation(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tdir = Path(td)
            bin_p = tdir / "bin.raw"
            hdr = (
                "Title: t\nDate: 2027-01-01\nPlotname: Transient Analysis\n"
                "Flags: real\nNo. Variables: 2\nNo. Points: 3\nVariables:\n"
                "\t0\ttime\ttime\n\t1\tn1\tvoltage\nBinary:\n"
            ).encode("ascii")
            bin_p.write_bytes(hdr + struct.pack("=dddddd", 0.0, 0.0, 1e-9, 1.0, 2e-9, 2.0))
            plot = read_raw(bin_p)
            self.assertEqual(plot["time"], [0.0, 1e-9, 2e-9])
            self.assertEqual(plot["v(n1)"], [0.0, 1.0, 2.0])
            self.assertAlmostEqual(interpolate(plot["time"], plot["v(n1)"], [0.5e-9, 1.5e-9])[0], 0.5)

            asc_p = tdir / "asc.raw"
            asc_p.write_text(
                "Title: t\nPlotname: Transient Analysis\nFlags: real\n"
                "No. Variables: 2\nNo. Points: 2\nVariables:\n"
                "\t0\ttime\ttime\n\t1\tv(out)\tvoltage\nValues:\n"
                "0\t0.0\n\t1.0\n1\t1e-7\n\t0.999\n",
                encoding="utf-8",
            )
            plots = list(read_plots(asc_p))
            self.assertEqual(len(plots), 1)
            self.assertAlmostEqual(plots[0]["v(out)"][-1], 0.999)


if __name__ == "__main__":
    unittest.main()
