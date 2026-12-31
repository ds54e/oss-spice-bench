"""Comprehensive Positive & Negative Control Suite for verify_v02.py (audited P0/P1 fixes)."""
# SPDX-License-Identifier: Apache-2.0
import math
import unittest

import verify_v02 as v2


class VerifyV02ControlsTests(unittest.TestCase):
    def _sine_analog(self, n=401, stop=1e-6, amp=0.5, dc=0.9, vdd_i=-1e-3):
        t = [stop * i / (n - 1) for i in range(n)]
        y = [dc + amp * math.sin(math.tau * 5e6 * s) for s in t]
        iv = [vdd_i * (1.0 + 0.1 * math.cos(math.tau * 5e6 * s)) for s in t]
        return {"time": t, "v(out)": y, "i(vdd)": iv}

    def test_exact_zero_crossing_abs_integral(self):
        # Linear ramp from -1 to +1 over [0, 2]: exact ∫|y|dt = 1.0 (naive trapezoid gives 2.0!)
        self.assertAlmostEqual(v2.piecewise_linear_abs_integral([0.0, 2.0], [-1.0, 1.0]), 1.0)
        # Asymmetric: -1 at t=0 to +3 at t=4 -> zero at t=1; area = 0.5*1*1 + 0.5*3*3 = 5.0
        self.assertAlmostEqual(v2.piecewise_linear_abs_integral([0.0, 4.0], [-1.0, 3.0]), 5.0)

    def test_analog_union_grid_catches_subgrid_50mv_spike_add_and_drop(self):
        ref = self._sine_analog(n=101, stop=1e-6)
        dt = 1e-6 / 100
        t_mid = 50.5 * dt
        y_mid = 0.9 + 0.5 * math.sin(math.tau * 5e6 * t_mid)
        i_mid = -1e-3 * (1.0 + 0.1 * math.cos(math.tau * 5e6 * t_mid))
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

        res_drop = v2.score_analog_v02(cand_add, ref, vectors=["v(out)"], supply_vectors=["i(vdd)"])
        self.assertEqual(res_drop["status"], "WRONG")
        self.assertIn("peak", res_drop["reason"])

    def test_analog_tightened_thresholds_and_time_resampled_positive_control(self):
        ref = self._sine_analog(n=401)
        resamp = self._sine_analog(n=777)
        res_ok = v2.score_analog_v02(ref, resamp, vectors=["v(out)"], supply_vectors=["i(vdd)"])
        self.assertEqual(res_ok["status"], "PASS", res_ok)

        bad_rmse = dict(ref, **{"v(out)": [x + 0.003 for x in ref["v(out)"]]})
        self.assertEqual(v2.score_analog_v02(ref, bad_rmse, vectors=["v(out)"])["status"], "WRONG")

        bad_q = dict(ref, **{"i(vdd)": [x * 1.05 for x in ref["i(vdd)"]]})
        res_q = v2.score_analog_v02(ref, bad_q, vectors=["v(out)"], supply_vectors=["i(vdd)"])
        self.assertEqual(res_q["status"], "WRONG")
        self.assertIn("supply charge", res_q["reason"])

        mid = len(ref["i(vdd)"]) // 2
        cancel_i = [x * 1.05 for x in ref["i(vdd)"][:mid]] + [x * 0.95 for x in ref["i(vdd)"][mid:]]
        bad_cancel = dict(ref, **{"i(vdd)": cancel_i})
        res_c = v2.score_analog_v02(ref, bad_cancel, vectors=["v(out)"], supply_vectors=["i(vdd)"])
        self.assertEqual(res_c["status"], "WRONG")
        self.assertIn("supply charge", res_c["reason"])

    def test_switching_catches_100mv_rail_clipping_inter_crossing_runt_and_extra_crossing(self):
        # Full rail pulse: low -> high -> low
        ref = {"time": [0.0, 1e-9, 1.1e-9, 1.5e-9, 1.9e-9, 2.0e-9, 3e-9],
               "v(q)": [0.0, 0.0, 1.8, 1.8, 1.8, 0.0, 0.0]}
        opts = dict(vectors=["v(q)"], sample_times=[0.5e-9, 2.5e-9], tclk_s=1e-9)
        self.assertEqual(v2.score_switching_v02(ref, ref, **opts)["status"], "PASS")

        # 100 mV clipped sample-point rail fails rail level
        clipped = dict(ref, **{"v(q)": [0.1, 0.1, 1.8, 1.8, 1.8, 0.1, 0.1]})
        res_clip = v2.score_switching_v02(ref, clipped, **opts)
        self.assertEqual(res_clip["status"], "WRONG")
        self.assertIn("rail level", res_clip["reason"])

        # Damped inter-crossing runt lobe (crosses 0.9V VDD/2 at exact same times, peaks only at 1.2V instead of 1.8V!)
        # Sample times 0.5ns and 2.5ns are both 0V so sample-point rail passes, MUST be caught by inter-crossing rail reach!
        runt = {"time": [0.0, 1e-9, 1.05e-9, 1.5e-9, 1.95e-9, 2.0e-9, 3e-9],
                "v(q)": [0.0, 0.0, 0.9, 1.2, 0.9, 0.0, 0.0]}
        res_runt = v2.score_switching_v02(ref, runt, **opts)
        self.assertEqual(res_runt["status"], "WRONG")
        self.assertIn("inter-crossing rail reach", res_runt["reason"])

        # Extra glitch crossing between sample points MUST FAIL ordered crossings!
        extra = {"time": [0.0, 1e-9, 1.1e-9, 1.3e-9, 1.4e-9, 1.5e-9, 1.9e-9, 2.0e-9, 3e-9],
                 "v(q)": [0.0, 0.0, 1.8, 1.8, 0.2, 1.8, 1.8, 0.0, 0.0]}
        res_ex = v2.score_switching_v02(ref, extra, **opts)
        self.assertEqual(res_ex["status"], "WRONG")
        self.assertIn("ordered crossings", res_ex["reason"])

    def test_oscillator_tightened_1000ppm_cycle_aligned_supply_and_absolute_spread(self):
        def osc(phase=0.0, period=1.0, amp=1.8, duty=0.5, n=35, jitter=0.0):
            t, y, iv = [0.0], [0.0], [-1e-3]
            cur = 0.1 + phase
            for i in range(n):
                p = period * (1.0 + (jitter if i % 2 else -jitter))
                r = cur
                f = r + p * duty
                t.extend([r - 0.01, r + 0.01, f - 0.01, f + 0.01])
                y.extend([0.0, amp, amp, 0.0])
                iv.extend([-0.5e-3, -2.5e-3, -1.5e-3, -0.5e-3])
                cur += p
            return {"time": t + [45.0], "v(clk)": y + [0.0], "i(vdd)": iv + [-1e-3]}

        ref = osc()
        # Positive control: phase-shifted oscillator WITH supply_vectors passes via cycle-aligned integration!
        self.assertEqual(
            v2.score_oscillator_v02(ref, osc(phase=0.37), vectors=["v(clk)"], supply_vectors=["i(vdd)"])["status"],
            "PASS",
        )
        # Positive control: 5-cycle-aligned windows handle mild in-gate period drift (+0.05%) with pulsed current!
        self.assertEqual(
            v2.score_oscillator_v02(ref, osc(phase=0.25, period=1.0005), vectors=["v(clk)"], supply_vectors=["i(vdd)"])["status"],
            "PASS",
        )
        # Negative control: +0.3% freq shift fails 1000 ppm gate
        self.assertEqual(v2.score_oscillator_v02(ref, osc(period=1.003), vectors=["v(clk)"])["status"], "WRONG")
        # Negative control: +0.75 pp duty shift fails 0.5 pp gate
        self.assertEqual(v2.score_oscillator_v02(ref, osc(duty=0.5075), vectors=["v(clk)"])["status"], "WRONG")
        # Negative control: both ref and actual equally unstable (2% period spread > 0.5%) MUST FAIL absolute cap!
        bad_jitter = osc(jitter=0.01)
        res_j = v2.score_oscillator_v02(bad_jitter, bad_jitter, vectors=["v(clk)"])
        self.assertEqual(res_j["status"], "WRONG")
        self.assertIn("period spread", res_j["reason"])
        # Negative control: unstable reference (0.6% spread) vs stable candidate (0.4% spread) MUST ALSO FAIL!
        res_ref_j = v2.score_oscillator_v02(osc(jitter=0.003), osc(jitter=0.002), vectors=["v(clk)"])
        self.assertEqual(res_ref_j["status"], "WRONG")
        self.assertIn("reference period spread", res_ref_j["reason"])

    def test_highz_charge_hold_canary_enforces_1e12_s_cap(self):
        for g_s, expected in ((0.0, "PASS"), (1e-12, "PASS"), (1e-11, "FAIL"), (1e-9, "FAIL")):
            v_end = 1.8 * math.exp(-1e-3 * g_s / 1e-12)
            res = v2.evaluate_highz_canary({"time": [0.0, 1e-3], "v(hold)": [1.8, v_end]})
            self.assertEqual(res["status"], expected, (g_s, res))

    def test_signed_resistor_fd_oracle_gates_candidate_ac_and_rejects_sign_flip(self):
        # Nonlinear I(V) = 1e-4 * V + 1e-6 * V^3 -> exact signed dI/dV at V=1 is +1.03e-4 S
        def iv(v):
            return 1e-4 * v + 1e-6 * (v ** 3)
        ok = v2.evaluate_resistor_fd_oracle(iv(1.001), iv(0.999), iv(1.0005), iv(0.9995), 1.03e-4)
        self.assertEqual(ok["status"], "PASS")
        # Sign-inverted candidate (-1.03e-4) MUST FAIL!
        flipped = v2.evaluate_resistor_fd_oracle(iv(1.001), iv(0.999), iv(1.0005), iv(0.9995), -1.03e-4)
        self.assertEqual(flipped["status"], "FAIL")
        # +55% ngspice .ac bug MUST FAIL!
        ng_bug = v2.evaluate_resistor_fd_oracle(iv(1.001), iv(0.999), iv(1.0005), iv(0.9995), 1.03e-4 * 1.55)
        self.assertEqual(ng_bug["status"], "FAIL")

    def test_multi_engine_reference_crosscheck_blocks_zams_and_reports_inconclusive(self):
        ref_a = self._sine_analog(n=101)
        ref_b = self._sine_analog(n=101)
        bad1 = dict(ref_a, **{"v(out)": [x + 0.05 for x in ref_a["v(out)"]]})
        bad2 = dict(ref_a, **{"v(out)": [x + 0.0505 for x in ref_a["v(out)"]]})

        # Zams CANNOT vote even if passed alongside xyce -> stays VALID (NOT DISPUTED_REF),
        # while xyce's solo disagreement is now explicitly flagged (never hidden as SINGLE_ENGINE_REF)!
        r_zams = v2.check_reference_v02("analog", ref_a, ref_b, independent_refs={"xyce": bad1, "zams": bad2}, vectors=["v(out)"])
        self.assertEqual(r_zams["status"], "VALID")
        self.assertEqual(r_zams["cross_check"], "SINGLE_INDEPENDENT_DISCREPANCY")
        self.assertEqual(r_zams["voter"], "xyce")

        # Zams alone (no allowed voter) -> SINGLE_ENGINE_REF
        r_zams_only = v2.check_reference_v02("analog", ref_a, ref_b, independent_refs={"zams": bad2}, vectors=["v(out)"])
        self.assertEqual(r_zams_only["status"], "VALID")
        self.assertEqual(r_zams_only["cross_check"], "SINGLE_ENGINE_REF")

        # Single independent voter agreeing with ref-a (even when ohmic is missing) -> SINGLE_INDEPENDENT_VERIFIED
        r_xyce_ok = v2.check_reference_v02("analog", ref_a, ref_b, independent_refs={"xyce": ref_a}, vectors=["v(out)"])
        self.assertEqual(r_xyce_ok["status"], "VALID")
        self.assertEqual(r_xyce_ok["cross_check"], "SINGLE_INDEPENDENT_VERIFIED")
        self.assertEqual(r_xyce_ok["voter"], "xyce")

        # Single independent dissenter -> VALID with cross_check=INCONCLUSIVE (NOT MULTI_ENGINE_VERIFIED!)
        r_inc = v2.check_reference_v02("analog", ref_a, ref_b, independent_refs={"xyce": bad1, "ohmic": ref_a}, vectors=["v(out)"])
        self.assertEqual(r_inc["status"], "VALID")
        self.assertEqual(r_inc["cross_check"], "INCONCLUSIVE")

        # Both xyce & ohmic pass ref-a -> MULTI_ENGINE_VERIFIED
        r_ok = v2.check_reference_v02("analog", ref_a, ref_b, independent_refs={"xyce": ref_a, "ohmic": ref_a}, vectors=["v(out)"])
        self.assertEqual(r_ok["status"], "VALID")
        self.assertEqual(r_ok["cross_check"], "MULTI_ENGINE_VERIFIED")

        # Both xyce & ohmic agree within 0.5x gate and both reject ref-a -> DISPUTED_REF
        r_disp = v2.check_reference_v02("analog", ref_a, ref_b, independent_refs={"xyce": bad1, "ohmic": bad2}, vectors=["v(out)"])
        self.assertEqual(r_disp["status"], "DISPUTED_REF")

    def test_measure_then_judge_persists_full_metrics_on_wrong_across_all_domains(self):
        # 1. Analog WRONG (peak + supply charge): metrics + t_peak_s + failures[] MUST ALL be persisted!
        t = [0.0, 1e-7, 2e-7, 3e-7, 4e-7]
        ref_a = {"time": t, "v(out)": [0.0, 1.0, 0.5, 1.0, 0.0], "i(vdd)": [-1e-3] * 5}
        bad_a = {"time": t, "v(out)": [0.0, 1.05, 0.5, 1.0, 0.0], "i(vdd)": [-1.1e-3] * 5}
        ev_a = v2.score_analog_v02(ref_a, bad_a, vectors=["v(out)"], supply_vectors=["i(vdd)"])
        self.assertEqual(ev_a["status"], "WRONG")
        self.assertIn("v(out) peak", ev_a["failures"])
        self.assertTrue(any("i(vdd) supply charge" in f for f in ev_a["failures"]))
        self.assertAlmostEqual(ev_a["metrics"]["v(out)"]["peak"], 0.05, places=6)
        self.assertAlmostEqual(ev_a["metrics"]["v(out)"]["t_peak_s"], 1e-7, places=12)
        self.assertGreater(ev_a["metrics"]["v(out)"]["peak_pct_of_gate"], 100.0)
        self.assertGreater(ev_a["metrics"]["_supply"]["i(vdd)"]["pct_of_gate"], 100.0)

        # 2. Switching WRONG (ordered crossings + rail): metrics + crossing counts MUST be persisted!
        ts = [0.0, 1e-9, 2e-9, 3e-9, 4e-9, 5e-9, 10e-9]
        ref_s = {"time": ts, "v(q)": [0.0, 0.0, 1.8, 1.8, 0.0, 0.0, 0.0], "i(vdd)": [-1e-3] * len(ts)}
        bad_s = {"time": ts, "v(q)": [0.0, 0.0, 1.7, 0.1, 1.7, 0.0, 0.0], "i(vdd)": [-1e-3] * len(ts)}
        ev_s = v2.score_switching_v02(
            ref_s, bad_s, vectors=["v(q)"], sample_times=[2.5e-9, 8e-9], tclk_s=10e-9, supply_vectors=["i(vdd)"]
        )
        self.assertEqual(ev_s["status"], "WRONG")
        self.assertIn("v(q) ordered crossings", ev_s["failures"])
        self.assertEqual(ev_s["metrics"]["v(q)"]["ref_edge_count"], 2)
        self.assertEqual(ev_s["metrics"]["v(q)"]["act_edge_count"], 4)
        self.assertFalse(ev_s["metrics"]["v(q)"]["crossings_match"])
        self.assertIn("ref_crossings_sample", ev_s["metrics"]["v(q)"])
        self.assertIn("_supply", ev_s["metrics"])

        # 3. Oscillator WRONG (frequency): freq_err_ppm and supply charge MUST be persisted!
        t_osc = [i * 1e-10 for i in range(4000)]
        ref_o = {
            "time": t_osc,
            "v(osc)": [0.9 + 0.9 * math.sin(2.0 * math.pi * 1e8 * x) for x in t_osc],
            "i(vdd)": [-1e-3] * len(t_osc),
        }
        bad_o = {
            "time": t_osc,
            "v(osc)": [0.9 + 0.9 * math.sin(2.0 * math.pi * 1.005e8 * x) for x in t_osc],
            "i(vdd)": [-1e-3] * len(t_osc),
        }
        ev_o = v2.score_oscillator_v02(ref_o, bad_o, vectors=["v(osc)"], supply_vectors=["i(vdd)"])
        self.assertEqual(ev_o["status"], "WRONG")
        self.assertEqual(ev_o["error_kind"], "WAVEFORM")
        self.assertIn("v(osc) frequency", ev_o["failures"])
        self.assertGreater(ev_o["metrics"]["v(osc)"]["freq_err_ppm"], 4000.0)
        self.assertIn("_supply", ev_o["metrics"])

        # 4. Overflow-safe finite inputs (1e200) and structural missing-vector classification!
        huge_a = {"time": t, "v(out)": [0.0, 1e200, 0.5, 1.0, 0.0]}
        ev_huge = v2.score_analog_v02(ref_a, huge_a, vectors=["v(out)"])
        self.assertEqual(ev_huge["status"], "WRONG")
        self.assertEqual(ev_huge["error_kind"], "WAVEFORM")
        import json
        json.dumps(ev_huge, allow_nan=False)  # MUST serialize strictly without NaN/Inf!

        part_a = {"time": t, "v(out)": [0.0, 1.0, 0.5, 1.0, 0.0]}
        ev_miss = v2.score_analog_v02(
            {"time": t, "v(out)": [0.0, 1.0, 0.5, 1.0, 0.0], "v(other)": [0.0] * 5},
            part_a,
            vectors=["v(out)", "v(other)"],
        )
        self.assertEqual(ev_miss["status"], "WRONG")
        self.assertEqual(ev_miss["error_kind"], "STRUCTURAL")
        self.assertIn("v(out)", ev_miss["metrics"])
        self.assertTrue(ev_miss["metrics"]["v(other)"]["missing"])

        # 5. Missing supply vector MUST classify as STRUCTURAL (never WAVEFORM -> false ORACLE_DISPUTED)!
        ev_miss_sup = v2.score_analog_v02(
            {"time": t, "v(out)": [0.0, 1.0, 0.5, 1.0, 0.0], "i(vdd)": [-1e-3] * 5},
            part_a,
            vectors=["v(out)"],
            supply_vectors=["i(vdd)"],
        )
        self.assertEqual(ev_miss_sup["status"], "WRONG")
        self.assertEqual(ev_miss_sup["error_kind"], "STRUCTURAL")
        self.assertIn("missing supply vector i(vdd)", ev_miss_sup["reason"])
        self.assertTrue(ev_miss_sup["metrics"]["_supply"]["i(vdd)"]["missing"])
        # Even when oscillator has insufficient cycles (first_rises is None), missing supply vector is STRUCTURAL!
        ev_osc_sup = v2.score_oscillator_v02(
            ref_o, {"time": t_osc, "v(osc)": [0.9] * len(t_osc)},
            vectors=["v(osc)"], supply_vectors=["i(vdd)"],
        )
        self.assertEqual(ev_osc_sup["status"], "WRONG")
        self.assertEqual(ev_osc_sup["error_kind"], "STRUCTURAL")
        self.assertIn("missing supply vector i(vdd)", ev_osc_sup["reason"])

        # 6. score_switching_v02 start_s skips power-on reset crossing before first sample_time and rejects start_s > min(sample_times)!
        t_sw = [0.0, 1e-9, 2e-9, 5e-9, 10e-9, 20e-9, 21e-9, 30e-9]
        ref_sw = {"time": t_sw, "v(q)": [0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 1.8, 1.8], "i(vdd)": [-1e-3] * len(t_sw)}
        act_sw = {"time": t_sw, "v(q)": [1.8, 1.8, 0.0, 0.0, 0.0, 0.0, 1.8, 1.8], "i(vdd)": [-1e-3] * len(t_sw)}
        ev_sw0 = v2.score_switching_v02(ref_sw, act_sw, vectors=["v(q)"], sample_times=[9.5e-9, 25e-9], tclk_s=10e-9, supply_vectors=["i(vdd)"])
        self.assertEqual(ev_sw0["status"], "WRONG")
        ev_sw5 = v2.score_switching_v02(ref_sw, act_sw, vectors=["v(q)"], sample_times=[9.5e-9, 25e-9], tclk_s=10e-9, supply_vectors=["i(vdd)"], start_s=5e-9)
        self.assertEqual(ev_sw5["status"], "PASS")
        ev_sw_bad = v2.score_switching_v02(ref_sw, act_sw, vectors=["v(q)"], sample_times=[9.5e-9, 25e-9], tclk_s=10e-9, start_s=10e-9)
        self.assertEqual(ev_sw_bad["status"], "WRONG")
        self.assertEqual(ev_sw_bad["error_kind"], "STRUCTURAL")


if __name__ == "__main__":
    unittest.main()
