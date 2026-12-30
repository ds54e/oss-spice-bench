"""Comprehensive Positive & Negative Control Suite for verify_v02.py (A-R3..A-R5 locked)."""
# SPDX-License-Identifier: Apache-2.0
import math
from pathlib import Path
import sys
import unittest


import verify_v02 as v2


class VerifyV02ControlsTests(unittest.TestCase):
    def _sine_analog(self, n=401, stop=1e-6, amp=0.5, dc=0.9, vdd_i=-1e-3):
        t = [stop * i / (n - 1) for i in range(n)]
        y = [dc + amp * math.sin(math.tau * 5e6 * s) for s in t]
        iv = [vdd_i * (1.0 + 0.1 * math.cos(math.tau * 5e6 * s)) for s in t]
        return {"time": t, "v(out)": y, "i(vdd)": iv}

    def test_analog_union_grid_catches_subgrid_50mv_spike_add_and_drop(self):
        # Reference has 101 coarse points; candidate injects a 50 mV spike strictly between two ref points!
        ref = self._sine_analog(n=101, stop=1e-6)
        dt = 1e-6 / 100
        t_mid = 50.5 * dt
        y_mid = 0.9 + 0.5 * math.sin(math.tau * 5e6 * t_mid)
        i_mid = -1e-3 * (1.0 + 0.1 * math.cos(math.tau * 5e6 * t_mid))
        # Candidate adds a narrow 50 mV sub-grid glitch (width 2 ns << 10 ns grid step, so RMSE << 2.5 mV but peak = 50 mV)
        t_lo, t_hi = t_mid - 1e-9, t_mid + 1e-9
        y_lo = 0.9 + 0.5 * math.sin(math.tau * 5e6 * t_lo)
        y_hi = 0.9 + 0.5 * math.sin(math.tau * 5e6 * t_hi)
        i_lo = -1e-3 * (1.0 + 0.1 * math.cos(math.tau * 5e6 * t_lo))
        i_hi = -1e-3 * (1.0 + 0.1 * math.cos(math.tau * 5e6 * t_hi))
        cand_add = {
            "time": ref["time"][:51] + [t_lo, t_mid, t_hi] + ref["time"][51:],
            "v(out)": ref["v(out)"][:51] + [y_lo, y_mid + 0.050, y_hi] + ref["v(out)"][51:],
            "i(vdd)": ref["i(vdd)"][:51] + [i_lo, i_mid, i_hi] + ref["i(vdd)"][51:],
        }
        res_add = v2.score_analog_v02(ref, cand_add, vectors=["v(out)"], supply_vectors=["i(vdd)"])
        self.assertEqual(res_add["status"], "WRONG")
        self.assertIn("peak", res_add["reason"])

        # Reverse: reference has a 50 mV narrow pulse and coarse candidate skips it
        res_drop = v2.score_analog_v02(cand_add, ref, vectors=["v(out)"], supply_vectors=["i(vdd)"])
        self.assertEqual(res_drop["status"], "WRONG")
        self.assertIn("peak", res_drop["reason"])

    def test_analog_tightened_thresholds_and_time_resampled_positive_control(self):
        ref = self._sine_analog(n=401)
        # Positive control: time-resampled clean waveform (different dense grid) passes
        resamp = self._sine_analog(n=777)
        res_ok = v2.score_analog_v02(ref, resamp, vectors=["v(out)"], supply_vectors=["i(vdd)"])
        self.assertEqual(res_ok["status"], "PASS", res_ok)

        # Negative control: 3.0 mV offset fails tightened 2.5 mV RMSE gate (would have passed v0.1 5 mV!)
        bad_rmse = dict(ref, **{"v(out)": [x + 0.003 for x in ref["v(out)"]]})
        self.assertEqual(v2.score_analog_v02(ref, bad_rmse, vectors=["v(out)"])["status"], "WRONG")

        # Negative control: +5% supply charge shift fails supply-charge conservation even if v(out) is identical!
        bad_q = dict(ref, **{"i(vdd)": [x * 1.05 for x in ref["i(vdd)"]]})
        res_q = v2.score_analog_v02(ref, bad_q, vectors=["v(out)"], supply_vectors=["i(vdd)"])
        self.assertEqual(res_q["status"], "WRONG")
        self.assertIn("supply charge", res_q["reason"])

        # Negative control: per-window canceling charge error (+5% first half, -5% second half) still caught!
        mid = len(ref["i(vdd)"]) // 2
        cancel_i = [x * 1.05 for x in ref["i(vdd)"][:mid]] + [x * 0.95 for x in ref["i(vdd)"][mid:]]
        bad_cancel = dict(ref, **{"i(vdd)": cancel_i})
        res_c = v2.score_analog_v02(ref, bad_cancel, vectors=["v(out)"], supply_vectors=["i(vdd)"])
        self.assertEqual(res_c["status"], "WRONG")
        self.assertIn("supply charge", res_c["reason"])

    def test_switching_catches_100mv_rail_clipping_and_extra_crossing(self):
        ref = {"time": [0.0, 1e-9, 1.2e-9, 3e-9], "v(q)": [0.0, 0.0, 1.8, 1.8]}
        opts = dict(vectors=["v(q)"], sample_times=[0.5e-9, 2.5e-9], tclk_s=1e-9)
        self.assertEqual(v2.score_switching_v02(ref, ref, **opts)["status"], "PASS")

        # 100 mV clipped high rail (1.70 V instead of 1.80 V) has identical bits & crossing, MUST FAIL v0.2!
        clipped = dict(ref, **{"v(q)": [0.0, 0.0, 1.70, 1.70]})
        res_clip = v2.score_switching_v02(ref, clipped, **opts)
        self.assertEqual(res_clip["status"], "WRONG")
        self.assertIn("rail level", res_clip["reason"])

        # Extra runt crossing fails ordered crossings
        extra = {"time": [0.0, 0.4e-9, 0.6e-9, 1e-9, 1.2e-9, 3e-9], "v(q)": [0.0, 1.1, 0.0, 0.0, 1.8, 1.8]}
        self.assertEqual(v2.score_switching_v02(ref, extra, **opts)["status"], "WRONG")

    def test_oscillator_tightened_1000ppm_and_phase_shift_positive_control(self):
        def osc(phase=0.0, period=1.0, amp=1.8, duty=0.5, n=35):
            t, y = [0.0], [0.0]
            for i in range(n):
                r = 0.1 + phase + i * period
                f = r + period * duty
                t.extend([r - 0.01, r + 0.01, f - 0.01, f + 0.01])
                y.extend([0.0, amp, amp, 0.0])
            return {"time": t + [45.0], "v(clk)": y + [0.0]}

        ref = osc()
        # Positive control: phase-shifted oscillator passes
        self.assertEqual(v2.score_oscillator_v02(ref, osc(phase=0.37), vectors=["v(clk)"])["status"], "PASS")
        # Negative control: +0.3% (3000 ppm) freq shift fails 1000 ppm gate (would have passed v0.1 0.5%!)
        self.assertEqual(v2.score_oscillator_v02(ref, osc(period=1.003), vectors=["v(clk)"])["status"], "WRONG")
        # Negative control: +0.75 pp duty shift fails 0.5 pp gate (would have passed v0.1 1.0 pp!)
        self.assertEqual(v2.score_oscillator_v02(ref, osc(duty=0.5075), vectors=["v(clk)"])["status"], "WRONG")

    def test_highz_charge_hold_canary_enforces_1e12_s_cap(self):
        # Exact RC decay: V(t) = 1.8 * exp(-t * G / 1pF) at t = 1 ms
        for g_s, expected in ((0.0, "PASS"), (1e-12, "PASS"), (1e-11, "FAIL"), (1e-9, "FAIL")):
            v_end = 1.8 * math.exp(-1e-3 * g_s / 1e-12)
            res = v2.evaluate_highz_canary({"time": [0.0, 1e-3], "v(hold)": [1.8, v_end]})
            self.assertEqual(res["status"], expected, (g_s, res))

    def test_resistor_fd_oracle_and_multi_engine_reference_crosscheck(self):
        # Nonlinear I(V) = 1e-4 * V + 1e-6 * V^3 -> dI/dV at V=1 is 1.03e-4 S
        def iv(v):
            return 1e-4 * v + 1e-6 * (v ** 3)
        ok = v2.evaluate_resistor_fd_oracle(
            iv(1.001), iv(0.999), iv(1.0005), iv(0.9995), iv(1.0005), iv(0.9995)
        )
        self.assertEqual(ok["status"], "PASS")
        bad = v2.evaluate_resistor_fd_oracle(
            iv(1.001), iv(0.999), iv(1.0005), iv(0.9995), iv(1.0005) * 1.02, iv(0.9995) * 1.02
        )
        self.assertEqual(bad["status"], "FAIL")

        # Multi-engine reference cross-check:
        ref_a = self._sine_analog(n=101)
        ref_b = self._sine_analog(n=101)
        # Single dissenter cannot veto ngspice ref-a
        bad_eng = dict(ref_a, **{"v(out)": [x + 0.05 for x in ref_a["v(out)"]]})
        r1 = v2.check_reference_v02("analog", ref_a, ref_b, independent_refs={"xyce": bad_eng, "ohmic": ref_a}, vectors=["v(out)"])
        self.assertEqual(r1["status"], "VALID")
        # Two independent engines agreeing within 0.5x gate and both rejecting ref-a -> DISPUTED_REF
        bad_eng2 = dict(ref_a, **{"v(out)": [x + 0.0505 for x in ref_a["v(out)"]]})
        r2 = v2.check_reference_v02("analog", ref_a, ref_b, independent_refs={"xyce": bad_eng, "ohmic": bad_eng2}, vectors=["v(out)"])
        self.assertEqual(r2["status"], "DISPUTED_REF")
        # <2 independent refs -> VALID with SINGLE_ENGINE_REF label
        r3 = v2.check_reference_v02("analog", ref_a, ref_b, independent_refs={"xyce": ref_a}, vectors=["v(out)"])
        self.assertEqual(r3["status"], "VALID")
        self.assertEqual(r3["cross_check"], "SINGLE_ENGINE_REF")


if __name__ == "__main__":
    unittest.main()
