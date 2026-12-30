import math
from pathlib import Path
import struct
import tempfile
import unittest

import bench
import verify as v


class Raw(unittest.TestCase):
    def test_ngspice_aliases_and_scales(self):
        with tempfile.TemporaryDirectory(dir=".") as tmp:
            path = Path(tmp)/"ng.raw"
            for axis in ("time", "frequency", "v-sweep", "vd", "vg"):
                header = (f"Flags: real\nNo. Variables: 6\nNo. Points: 1\nVariables:\n"
                          f"0 {axis} voltage\n1 VD#BRANCH current\n2 vg#branch current\n"
                          "3 Vx#Branch current\n4 OUT Voltage\n5 V(in) voltage\n").encode()
                for data in (b"Binary:\n"+struct.pack("=6d", *range(6)), b"Values:\n0 0 1 2 3 4 5\n"):
                    path.write_bytes(header+data)
                    self.assertEqual(v.read_raw(path), {axis: [0], "i(vd)": [1], "i(vg)": [2],
                                                       "i(vx)": [3], "v(out)": [4], "v(in)": [5]})
                    for alias in (b"i(vd) current", b"v(out) voltage"):
                        path.write_bytes(header.replace(b"V(in) voltage", alias)+data)
                        with self.assertRaisesRegex(ValueError, "duplicate"):
                            v.read_raw(path)
            path.write_bytes(b"Plotname: Operating Point\nFlags: real\nNo. Variables: 1\n"
                             b"No. Points: 1\nVariables:\n0 out voltage\nValues:\n0 1\n")
            self.assertEqual(v.read_raw(path), {"v(out)": [1]})

    def test_formats(self):
        with tempfile.TemporaryDirectory(dir=".") as directory:
            path = Path(directory)/"a.raw"
            for complex_plot in (False, True):
                flag = "complex" if complex_plot else "real"
                header = (f"Title: example\nFlags: {flag}\nNo. Variables: 2\nNo. Points: 2\n"
                          "Variables:\n0 time time\n1 V(X) voltage\n").encode()
                data = [0, 0, 2, 3, 1, 0, -4, 1] if complex_plot else [0, 2, 1, -4]
                binary = header+b"Binary:\n"+struct.pack(f"={len(data)}d", *data)
                ascii_data = b"0 0,0\n2, 3\n\n1 1,0 -4,1\n" if complex_plot else b"0 0\n2\n1 1 -4\n"
                ascii_plot = header+b"Values:\n"+ascii_data
                for plot in (binary, ascii_plot):
                    path.write_bytes(plot)
                    read = v.read_raw(path)
                    self.assertEqual(read["time"], [0, 1])
                    self.assertEqual(read["v(x)"], [2+3j, -4+1j] if complex_plot else [2, -4])
                    path.write_bytes(plot[:-5])
                    with self.assertRaises(ValueError):
                        v.read_raw(path)
                path.write_bytes(binary+ascii_plot)
                self.assertEqual(len(list(v.read_plots(path))), 2)
                with self.assertRaises(ValueError):
                    v.read_raw(path)


class Verification(unittest.TestCase):
    def setUp(self):
        self.r = {"time": [0., .5, 1.], "x": [0., .5, 1.]}

    def test_analog(self):
        def analog(y):
            return v.score_analog(self.r, {"time": [0., 1.], "x": y})["status"]
        self.assertEqual(analog([.005, 1.005]), "PASS")
        self.assertEqual(analog([.0051, 1.0051]), "WRONG")
        for x in (math.inf, math.nan, -math.inf):
            self.assertEqual(analog([0., x]), "WRONG")
        for bad in ({}, {"time": [0, 1]}, dict(self.r, time=[0, .5, .9]),
                    dict(self.r, time=[0, 0, 1]), dict(self.r, x=[0, 1])):
            self.assertEqual(v.score_analog(self.r, bad)["status"], "WRONG")
        flat = dict(time=list(range(101)), x=[0]*101)
        self.assertIn("peak", v.score_analog(flat, dict(flat, x=[.021]+[0]*100))["reason"])

    def test_uic_grid_after_first_accepted_time(self):
        recipe = dict(analysis="sim", uic=True, tmax_s=5e-10, stop_s=2e-9, intervals=3,
                      score={"vectors": ["x"]})
        deck = dict(domain="analog", recipe=recipe)
        a = dict(time=[1e-11, 5e-10, 2e-9], x=[0, .25, 1])
        b = dict(a, time=[5e-12, 5e-10, 2e-9])
        options = bench.score_options(deck)
        self.assertEqual(len(options["grid"]), 4)
        self.assertEqual(options["grid"][0], recipe["tmax_s"])
        self.assertEqual(v.score_analog(a, a, **options)["status"], "PASS")
        self.assertEqual(v.check_reference("analog", a, b, **options)["status"], "VALID")
        recipe["uic"] = False
        self.assertEqual(bench.score_options(deck)["grid"][0], 0.)

    def test_analog_grid_requires_coverage_and_positive_span(self):
        for grid in ([-.1, 1.], [.5, .99], [.5, 1.01], [1., 1.], [1.1, 1.]):
            with self.subTest(grid=grid):
                result = v.score_analog(self.r, self.r, grid=grid)
                self.assertEqual(result["status"], "WRONG")
                self.assertIn("incomplete grid", result["reason"])

    def test_dc(self):
        r = {"v(d)": [1], "i(vd)": [1e-6]}
        for volts, amps, expected in [(1.001, 1.006e-6, "PASS"), (1.002, 1e-6, "WRONG"),
                                      (1., 1.007e-6, "WRONG")]:
            self.assertEqual(v.score_analog(r, {"v(d)": [volts], "i(vd)": [amps]},
                                            dc=True)["status"], expected)

    def test_end_time_roundoff(self):
        short = dict(self.r, time=[0., .5, math.nextafter(1., 0.)])
        options = dict(grid=[0., .5, 1.], final_time_s=1.)
        self.assertEqual(v.check_reference("analog", short, self.r, **options)["status"], "VALID")
        self.assertEqual(v.score_analog(self.r, short, **options)["status"], "PASS")
        with self.assertRaisesRegex(ValueError, "outside trajectory"):
            v.interpolate([0., .99999], [1., 2.], [1.])

    def test_dc_sweep_roundoff(self):
        ref = dict(axis=[0., .1, .2, .3], x=[1]*4)
        for axis, status in [([1e-13, .1, .2, .1+.2], "PASS"),
                             ([0., .1, .2, .30001], "WRONG"), ([0., .1, .2], "WRONG")]:
            actual = dict(axis=axis, x=[1]*len(axis))
            result = v.score_analog(ref, actual, vectors=["x"], dc=True, sweep="axis")
            self.assertEqual(result["status"], status)

    def test_reference_veto(self):
        for a, other in ((self.r, None), ({}, self.r)):
            self.assertEqual(v.check_reference("analog", a, other)["status"], "UNAVAILABLE")
        def shifted(amount):
            return dict(self.r, x=[x+amount for x in self.r["x"]])
        valid = v.check_reference("analog", self.r, shifted(.001), shifted(.1))
        self.assertEqual(valid["status"], "VALID")
        self.assertEqual(valid["diagnostic"], "ZAMS_REF_MISMATCH")
        bad = v.check_reference("analog", self.r, shifted(.0011), self.r)
        self.assertEqual(bad["status"], "DISPUTED")
        self.assertEqual(bad["diagnostic"], "MATCH")

    def test_switching(self):
        def wave(dt):
            return dict(time=[0, 1e-9+dt, 2e-9+dt, 3e-9], x=[0, 0, 1.8, 1.8])
        def score(w, **kw):
            return v.score_switching(wave(0), w, sample_times=[0, 3e-9], tclk_s=1e-9, **kw)
        self.assertEqual(score(wave(1e-11))["status"], "PASS")
        self.assertIn("timing", score(wave(1.1e-11))["reason"])
        self.assertIn("bits", score(dict(wave(0), x=[0]*4))["reason"])
        self.assertIn("ordered", score(dict(wave(0), x=[0, 1.8, 0, 1.8]))["reason"])
        self.assertIn("codes", score(dict(wave(0), x=[0, 0, 1.8, 2]), codes=["x"])["reason"])
        self.assertEqual(score(wave(3e-12), fraction=.2)["status"], "WRONG")

    def test_codes_round_both_sides_without_voltage_edges(self):
        options = dict(sample_times=[0., 1.], tclk_s=.1, codes=["x"])
        ref = dict(self.r, x=[0., 0., 511.9999])
        for value, expected in [(512.0001, "PASS"), (513, "WRONG"), (512.05, "WRONG")]:
            actual = dict(self.r, x=[0., 100., value])
            self.assertEqual(v.score_switching(ref, actual, **options)["status"], expected)
        invalid = dict(ref, x=[0., 0., 511.5])
        self.assertEqual(v.score_switching(invalid, invalid, **options)["status"], "WRONG")

    def test_oscillator(self):
        def wave(phase=0., period=1., amp=1.8, duty=.5, n=35):
            t, y = [0], [0]
            for i in range(n):
                rise = .1+phase+i*period
                fall = rise+period*duty
                t.extend([rise-.01, rise+.01, fall-.01, fall+.01])
                y.extend([0, amp, amp, 0])
            return dict(time=t+[40], x=y+[0])
        for change, outcome in [({"phase": .35}, "PASS"), ({"period": 1.01}, "WRONG"),
                                ({"amp": 1.9}, "WRONG"), ({"duty": .515}, "WRONG"),
                                ({"n": 30}, "WRONG")]:
            self.assertEqual(v.score_oscillator(wave(), wave(**change))["status"], outcome)
        self.assertEqual(v.score_oscillator(wave(), wave(n=23), settle_time_s=1)["status"], "PASS")

    def test_oscillator_sine_amplitude(self):
        t = [i/64 for i in range(32*64+1)]
        wave = dict(time=t, x=[.9 + .7*math.sin(math.tau*s) for s in t])
        result = v.score_oscillator(wave, wave)
        self.assertAlmostEqual(result["metrics"]["x"]["amplitude_v"], 1.4)

    def test_oscillator_miller_spike(self):
        # A single 5 ps overshoot on the high plateau of a 1 ns ring waveform.
        t = [i*50e-12 for i in range(32*20+1)]
        y = [1.8 if 5 <= i % 20 < 15 else 0. for i in range(len(t))]
        ref = dict(time=t, x=y)
        i = 15*20+10
        spike = dict(time=t[:i]+[t[i]-2.5e-12, t[i], t[i]+2.5e-12]+t[i+1:],
                     x=y[:i]+[1.8, 1.86, 1.8]+y[i+1:])
        self.assertEqual(v.check_reference("oscillator", ref, spike)["status"], "VALID")
        # A sustained change of the same magnitude must still fail.
        raised = dict(time=t, x=[1.86 if val else 0. for val in y])
        self.assertIn("amplitude", v.score_oscillator(ref, raised)["reason"])

    def test_rms_amplitude_interpolates_and_weights_by_time(self):
        # Clipping gives (1, 2), (2, 4), (3, 4), (6, -2), mean 2 and variance 36/5.
        amplitude = v._rms_amplitude([0, 2, 3, 7], [0, 4, 4, -4], 1, 6)
        self.assertAlmostEqual(amplitude, 2*math.sqrt(2)*math.sqrt(36/5))

    def test_rms_amplitude_rejects_degenerate_windows(self):
        for end in (0, 1):
            with self.assertRaisesRegex(ValueError, "duration"):
                v._rms_amplitude([0, 1], [0, 1], 1, end)
        with self.assertRaisesRegex(ValueError, "variance"):
            v._rms_amplitude([0, 1], [1, 1], 0, 1)

    def test_parity(self):
        benches = v.parity_benches()
        self.assertEqual(len(benches), 14)
        self.assertIn("R1 p 0 sky130_fd_pr__res_generic_po w=0.35 l=10", benches["res_generic_po", "dc"])
        self.assertIn("X1 p 0 0 sky130_fd_pr__cap_var_lvt w=1 l=1", benches["cap_var_lvt", "1k"])
        self.assertIn(".dc Vg 0 1.8 0.18", benches["pfet_01v8", "iv"])
        ref = {k: ([1e-8]*121 if k[1] == "iv" else [1.]) for k in benches}
        self.assertEqual(v.evaluate_parity(ref, ref), [])
        for key in ref:
            self.assertEqual(v.evaluate_parity(ref, {**ref, key: [1.02*x for x in ref[key]]}), [key[0]])
        self.assertEqual(len(v.evaluate_parity(ref, {})), 7)
        k = ("nfet_01v8", "iv")
        ref[k] = [0.]*121
        self.assertEqual(v.evaluate_parity(ref, {**ref, k: [1e-12]*121}), [])
        self.assertEqual(v.evaluate_parity(ref, {**ref, k: [1.01e-12]*121}), [k[0]])
        self.assertEqual(v.parity_values("dc", {"i(vx)": [-.25]}), [4])
        self.assertAlmostEqual(v.parity_values("1k", {"i(vx)": [math.tau*1000j],
                                                       "frequency": [1e3]})[0], 1)

    def test_parity_axes(self):
        axis = [.18*i for i in range(11)]*11
        currents = [1e-6]*121
        self.assertEqual(v.parity_values("iv", {"v-sweep": axis, "i(vd)": currents}), currents)
        with self.assertRaises(ValueError):
            v.parity_values("iv", {"v-sweep": list(reversed(axis)), "i(vd)": currents})
        with self.assertRaises(ValueError):
            v.parity_values("ac", {"frequency": [1e6], "i(vx)": [1+1j]})

    def test_reference_fraction_applies_to_other_domains(self):
        ref = dict(time=[0., 1., 2., 3.], x=[0, 0, 1.8, 1.8])
        delayed = dict(ref, time=[0., 1.0005, 2.0005, 3.])
        options = dict(tclk_s=1, sample_times=[.5, 2.5])
        self.assertEqual(v.score_switching(ref, delayed, **options)["status"], "PASS")
        self.assertEqual(v.check_reference("switching", ref, delayed, **options)["status"], "DISPUTED")
        t = list(range(321))
        wave = [0 if x % 10 < 5 else 1.8 for x in t]
        a = dict(time=t, x=wave)
        b = dict(time=t, x=[x*1.005 for x in wave])
        self.assertEqual(v.score_oscillator(a, b)["status"], "PASS")
        self.assertEqual(v.check_reference("oscillator", a, b)["status"], "DISPUTED")
