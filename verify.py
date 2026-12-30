"""SPICE3 plots, device parity and domain-specific numerical checks."""
# SPDX-License-Identifier: Apache-2.0
from bisect import bisect_left, bisect_right
from itertools import pairwise
from pathlib import Path
import math
import re
import statistics
import struct

ACCURACY_GATES = {
    "ref_agreement_fraction": .20,
    "analog": dict(rmse_v=.005, rmse_swing=.005, peak_v=.02, peak_swing=.02,
                   dc_v=.001, dc_relative=.005, dc_a=1e-9),
    "switching": dict(exact_bits=True, exact_ordered_crossings=True, edge_s=1e-11,
                      edge_clock_fraction=.001),
    "oscillator": dict(discard_cycles=10, measure_cycles=20, frequency_relative=.005,
                       amplitude_relative=.01, duty_percentage_points=1.),
}
STEP0_PARITY = dict(
    mos=["nfet_01v8", "pfet_01v8"], grid_points=11, grid_max_v=1.8,
    iv_relative=.005, iv_absolute_a=1e-12, iv_above_a=1e-9, iv_above_relative=.01,
    cgg_relative=.01, resistance_relative=.005, resistance_hz=[0, 1000],
    capacitance_relative=.005, capacitance_hz=[1000, 1000000],
)
PASSIVES = {
    "res_high_po_0p35": "w=0.35 l=10",
    "res_high_po": "w=0.35 l=10",
    "res_generic_po": "w=0.35 l=10",
    "cap_mim_m3_1": "w=10 l=10",
    "cap_var_lvt": "w=1 l=1",
}

REF_A = "method=trap reltol=3e-5 vntol=1e-6 abstol=1e-12 chgtol=1e-14"
REF_B = "method=gear maxord=2 reltol=3e-5 vntol=1e-6 abstol=1e-12 chgtol=1e-14"


def _vector_name(name, kind, axis):
    name = name.lower()
    if name.endswith("#branch"):
        return f"i({name[:-7]})"
    if not axis and kind.lower() == "voltage" and not re.fullmatch(r"v\(.+\)", name):
        return f"v({name})"
    return name


def read_plots(path):
    """Yield one dict of column lists per plot (native-endian SPICE3 doubles)."""
    with Path(path).open("rb") as stream:
        while True:
            header = {}
            for line in stream:
                if not line.strip():
                    continue
                key, colon, val = line.decode().partition(":")
                if not colon:
                    raise ValueError("malformed raw header")
                key = key.strip().lower()
                if key == "variables":
                    break
                header[key] = val.strip()
            else:
                if header:
                    raise ValueError("missing Variables")
                return
            n = int(header.get("no. variables", 0))
            points = int(header.get("no. points", 0))
            flags = set(header.get("flags", "").lower().split())
            if min(n, points) < 1 or len(flags & {"complex", "real"}) != 1 or "unpadded" in flags:
                raise ValueError("invalid dimensions or flags")
            columns = {}
            for i in range(n):
                fields = stream.readline().decode().split()
                if len(fields) < 3 or int(fields[0]) != i:
                    raise ValueError("invalid raw variable table")
                # SPICE3 puts the independent scale first, even for a voltage sweep.
                axis = i == 0 and header.get("plotname", "").lower() != "operating point"
                name = _vector_name(fields[1], fields[2], axis)
                if name in columns:
                    raise ValueError("duplicate raw variable: "+name)
                columns[name] = []
            form = stream.readline().strip().lower()
            is_complex = "complex" in flags
            if form == b"binary:":
                row = struct.Struct("=" + ("dd" if is_complex else "d") * n)
                for _ in range(points):
                    buf = stream.read(row.size)
                    if len(buf) != row.size:
                        raise ValueError("truncated binary plot")
                    values = iter(row.unpack(buf))
                    for col in columns.values():
                        x = next(values)
                        col.append(complex(x, next(values)) if is_complex else x)
            elif form == b"values:":
                for i in range(points):
                    tokens = []
                    while len(tokens) < n + 1:
                        line = stream.readline()
                        if not line:
                            raise ValueError("truncated ASCII plot")
                        tokens.extend(re.sub(rb"\s*,\s*", b",", line).split())
                    if len(tokens) != n + 1 or int(tokens[0]) != i:
                        raise ValueError("invalid ASCII point")
                    for col, tok in zip(columns.values(), tokens[1:]):
                        if is_complex:
                            real, imag = tok.strip(b"()").split(b",")
                            col.append(complex(float(real), float(imag)))
                        else:
                            col.append(float(tok))
            else:
                raise ValueError("missing raw data section")
            yield columns


def read_raw(path):
    plots = iter(read_plots(path))
    first = next(plots, None)
    if first is None or next(plots, None) is not None:
        raise ValueError("expected exactly one plot")
    return first


def _check(ok, message):
    if not ok:
        raise ValueError(message)


def _valid(plot):
    _check(plot and all(col and all(math.isfinite(x.real) and math.isfinite(x.imag)
                                   for x in col) for col in plot.values()), "empty or nonfinite plot")
    _check(len({len(v) for v in plot.values()}) == 1, "ragged plot")


def _times(plot):
    _valid(plot)
    t = plot["time"]
    _check(len(t) >= 2 and all(x < y for x, y in zip(t, t[1:])), "invalid time axis")
    return t


def interpolate(t, y, grid):
    out = []
    for x in grid:
        if x > t[-1] and math.isclose(x, t[-1], rel_tol=1e-12):
            x = t[-1]
        _check(t[0] <= x <= t[-1], "sample outside trajectory")
        j = bisect_left(t, x)
        if t[j] == x:
            out.append(y[j])
        else:
            w = (x - t[j-1]) / (t[j] - t[j-1])
            out.append(y[j-1] * (1-w) + y[j] * w)
    return out


def _scorer(fn):
    """Bad or incomplete simulator output always fails closed."""
    def score(ref, actual, vectors=None, *, final_time_s=None, fraction=1.0, **opts):
        try:
            _valid(ref)
            _valid(actual)
            if vectors is None:
                vectors = [name for name in ref if name != "time"]
            _check(vectors and all(v in ref and v in actual for v in vectors), "missing vector")
            if not opts.get("dc"):
                end = _times(ref)[-1] if final_time_s is None else final_time_s
                for p in (ref, actual):
                    _check(math.isclose(_times(p)[-1], end, rel_tol=1e-12), "wrong final time")
            metrics = fn(ref, actual, vectors, fraction, **opts)
            return {"status": "PASS", "metrics": metrics}
        except (ValueError, KeyError, ArithmeticError, TypeError, IndexError, AttributeError) as exc:
            return {"status": "WRONG", "reason": str(exc) or "bad trajectory"}
    return score


def _within(error, limit):
    return math.isfinite(error) and math.isfinite(limit) and (
        error <= limit or math.isclose(error, limit, rel_tol=1e-13))


@_scorer
def score_analog(ref, actual, vectors, fraction, *, grid=None, dc=False, currents=(),
                 sweep=None):
    g = ACCURACY_GATES["analog"]
    metrics = {}
    if dc:
        if sweep:
            _check(len(actual[sweep]) == len(ref[sweep]) and
                   all(math.isclose(p, q, rel_tol=1e-9, abs_tol=1e-12)
                       for p, q in zip(actual[sweep], ref[sweep])), "DC sweep axis")
    else:
        grid = ref["time"] if grid is None else grid
        _check(len(grid) > 1 and ref["time"][0] <= grid[0] < grid[-1] and
               math.isclose(grid[-1], ref["time"][-1], rel_tol=1e-12), "incomplete grid")
        step = (grid[-1]-grid[0])/(len(grid)-1)
        _check(all(math.isclose(x, grid[0]+i*step, abs_tol=step*1e-10, rel_tol=1e-13)
                   for i, x in enumerate(grid)), "nonuniform reference grid")
    for name in vectors:
        a, b = ref[name], actual[name]
        if dc:
            _check(len(a) == len(b), "DC length")
            current = name in currents or name.lower().startswith("i(")
            limits = [(g["dc_a"]+g["dc_relative"]*abs(x)) if current else g["dc_v"] for x in a]
            errors = [abs(x-y) for x, y in zip(a, b)]
            _check(all(_within(e, fraction*l) for e, l in zip(errors, limits)), name+" DC")
            metrics[name] = {"dc_max": max(errors)}
        else:
            a = interpolate(ref["time"], a, grid)
            b = interpolate(actual["time"], b, grid)
            swing = max(a) - min(a)
            errors = [abs(x-y) for x, y in zip(a, b)]
            rmse = math.sqrt(statistics.fmean(x*x for x in errors))
            peak = max(errors)
            _check(_within(rmse, fraction*max(g["rmse_v"], g["rmse_swing"]*swing)), name+" RMSE")
            _check(_within(peak, fraction*max(g["peak_v"], g["peak_swing"]*swing)), name+" peak")
            metrics[name] = {"rmse": rmse, "peak": peak}
    return metrics


def crossings(t, y, threshold):
    edges = []
    for i in range(1, len(t)):
        lo, hi = y[i-1], y[i]
        if (lo >= threshold) != (hi >= threshold):
            edges.append((1 if hi > lo else -1,
                          t[i-1]+(t[i]-t[i-1])*(threshold-lo)/(hi-lo)))
    return edges


@_scorer
def score_switching(ref, actual, vectors, fraction, *, sample_times, tclk_s, vdd=1.8,
                    codes=()):
    _check(sample_times and tclk_s > 0 and vdd > 0, "invalid clock or samples")
    g = ACCURACY_GATES["switching"]
    limit = fraction * max(g["edge_s"], g["edge_clock_fraction"]*tclk_s)
    metrics = {}
    for name in vectors:
        def extract(p):
            values = interpolate(p["time"], p[name], sample_times)
            if name in codes:
                integers = [round(x) for x in values]
                _check(all(abs(x-n) <= 1e-3 for x, n in zip(values, integers)),
                       name+" noninteger codes")
                return integers, []
            return [x >= vdd/2 for x in values], crossings(p["time"], p[name], vdd/2)
        bits, a = extract(ref)
        other, b = extract(actual)
        _check(bits == other, name+" bits/codes")
        _check([d for d, _ in a] == [d for d, _ in b], name+" ordered crossings")
        error = max((abs(x-y) for (_, x), (_, y) in zip(a, b)), default=0.)
        _check(_within(error, limit), name+" edge timing")
        metrics[name] = {"edges": len(a), "edge_error_s": error}
    return metrics


def _rms_amplitude(t, y, start, end):
    """Sinusoid-equivalent peak-to-peak voltage on the accepted time grid."""
    dur = end-start
    _check(dur > 0, "invalid oscillation duration")
    lo, hi = bisect_right(t, start), bisect_left(t, end)
    first, last = interpolate(t, y, (start, end))
    times = [start, *t[lo:hi], end]
    values = [first, *y[lo:hi], last]

    def time_average(samples):
        return math.fsum((b-a)*(u+v)/2 for (a, b), (u, v) in
                         zip(pairwise(times), pairwise(samples))) / dur

    mean = time_average(values)
    var = time_average((v-mean)**2 for v in values)
    _check(var > 0 and math.isfinite(var), "invalid oscillation variance")
    return 2 * math.sqrt(2) * math.sqrt(var)


def _cycles(plot, name, vdd, settle):
    t, y = plot["time"], plot[name]
    g = ACCURACY_GATES["oscillator"]
    edges = crossings(t, y, vdd/2)
    rises = [x for d, x in edges if d == 1]
    rises = rises[g["discard_cycles"]:] if settle is None else [x for x in rises if x >= settle]
    n = g["measure_cycles"]
    _check(len(rises) >= n+1, "insufficient settled cycles")
    start, end = rises[0], rises[n]
    falls = [x for d, x in edges if d == -1 and start < x < end]
    _check(len(falls) == n, "missing falling edges")
    amplitude = _rms_amplitude(t, y, start, end)
    high = math.fsum(f-r for f, r in zip(falls, rises))
    return n/(end-start), amplitude, 100*high/(end-start)


@_scorer
def score_oscillator(ref, actual, vectors, fraction, *, vdd=1.8, settle_time_s=None):
    g = ACCURACY_GATES["oscillator"]
    metrics = {}
    for name in vectors:
        f, a, d = _cycles(ref, name, vdd, settle_time_s)
        f2, a2, d2 = _cycles(actual, name, vdd, settle_time_s)
        _check(a > 0 and _within(abs(f2-f), fraction*f*g["frequency_relative"]), name+" frequency")
        _check(_within(abs(a2-a), fraction*a*g["amplitude_relative"]), name+" amplitude")
        _check(_within(abs(d2-d), fraction*g["duty_percentage_points"]), name+" duty")
        metrics[name] = dict(frequency_hz=f2, amplitude_v=a2, duty_pct=d2)
    return metrics


SCORERS = dict(analog=score_analog, switching=score_switching, oscillator=score_oscillator)


def check_activity(deck, plot):
    """Pre-freeze signal checks without a second simulator or reference."""
    recipe = deck["recipe"]
    score = recipe["score"]
    _valid(plot)
    missing = [v for v in score["vectors"] if v not in plot]
    _check(not missing, "missing vectors: "+", ".join(missing))
    if recipe["analysis"] != "sim":
        return {}
    t = _times(plot)
    _check(math.isclose(t[-1], recipe["stop_s"], rel_tol=1e-12), "wrong final time")
    activity = {}
    for name in score["vectors"]:
        y = plot[name]
        if deck["domain"] == "oscillator":
            hz, amplitude, duty = _cycles(plot, name, 1.8, score.get("settle_time_s"))
            _check(amplitude > 0 and math.isfinite(hz), name+" invalid oscillation")
            activity[name] = dict(frequency_hz=hz, amplitude_v=amplitude, duty_pct=duty)
        elif deck["domain"] == "switching" and name not in score.get("codes", []):
            edges = crossings(t, y, .9)
            _check(edges, name+" never crosses VDD/2")
            activity[name] = dict(edges=len(edges))
        else:
            swing = max(y)-min(y)
            _check(math.isfinite(swing) and swing > 0, name+" flat signal")
            activity[name] = dict(swing=swing)
    return activity


def check_reference(domain, ref_a, ref_b, zams=None, **options):
    if not ref_a or not ref_b:
        return dict(status="UNAVAILABLE", reason="reference unavailable", diagnostic=None, agreement=None)
    score = SCORERS[domain]
    agreement = score(ref_a, ref_b, fraction=ACCURACY_GATES["ref_agreement_fraction"], **options)
    status = "VALID" if agreement["status"] == "PASS" else "DISPUTED"
    diagnostic = None
    if zams is not None:
        diagnostic = "MATCH" if score(ref_a, zams, **options)["status"] == "PASS" else "ZAMS_REF_MISMATCH"
    return dict(status=status, diagnostic=diagnostic, agreement=agreement)


STEP0_MODEL = ('.lib "$PDK_ROOT/$PDK/libs.tech/ngspice/sky130.lib.spice" tt\n'
               '.temp 27\n.param mc_mm_switch=0 mc_pr_switch=0\n')
PROBE_STOP_S = 2e-6


def thread_probe_deck():
    """64 devices per load and at least 20,000 time steps for procfs sampling."""
    array = "".join(f"X{i} d g 0 0 sky130_fd_pr__nfet_01v8 w=1 l=0.15\n" for i in range(64))
    return ("SKY130 OpenMP probe\n"+STEP0_MODEL+
            "Vd d 0 1.8\nVg g 0 PULSE(0 1.8 1n 1n 1n 8n 20n)\n"+array+
            f".tran 0.1n {PROBE_STOP_S} 0 0.1n\n.save i(vd)\n.end\n")


def parity_benches(passives=None):
    """Each case has one analysis. PMOS sweeps use positive Vsg and Vsd."""
    prefix = "SKY130 parity\n"+STEP0_MODEL
    cases = {}
    for mos in STEP0_PARITY["mos"]:
        source = "1.8" if mos.startswith("p") else "0"
        a, b = ("s g", "s d") if source == "1.8" else ("g s", "d s")
        device = f"Vs s 0 {source}\nVg {a} 0.9 ac 1\nVd {b} 0.9\nX1 d g s s sky130_fd_pr__{mos} w=1 l=0.15\n"
        cases[mos, "iv"] = prefix+device+".dc Vg 0 1.8 0.18 Vd 0 1.8 0.18\n.save i(vd)\n.end\n"
        cases[mos, "cgg"] = prefix+device+".ac lin 1 1meg 1meg\n.save i(vg)\n.end\n"
    if passives is None:
        passives = PASSIVES
    for family, params in passives.items():
        resistor = family.startswith("res_")
        if family == "res_generic_po":
            instance = "R1 p 0"
        elif resistor or family == "cap_var_lvt":
            instance = "X1 p 0 0"
        else:
            instance = "X1 p 0"
        device = f"Vx p 0 1 ac 1\n{instance} sky130_fd_pr__{family} {params}\n"
        for test, analysis in ([("dc", ".op"), ("ac", ".ac lin 1 1k 1k")] if resistor else
                               [("1k", ".ac lin 1 1k 1k"), ("1meg", ".ac lin 1 1meg 1meg")]):
            cases[family, test] = prefix+device+analysis+"\n.save i(vx)\n.end\n"
    return cases


def parity_values(test, plot):
    _valid(plot)
    key = {"iv": "i(vd)", "cgg": "i(vg)"}.get(test, "i(vx)")
    v = plot[key]
    if test == "iv":
        grid = [i * .18 for i in range(11)] * 11
        axis = next(iter(plot.values()))
        _check(len(axis) == 121 and all(math.isclose(x, expected, abs_tol=1e-12)
                                        for x, expected in zip(axis, grid)), "incorrect I-V sweep")
        return v
    if test == "dc":
        return [1/abs(x) for x in v]
    hz = 1000 if test in ("ac", "1k") else 1e6
    _check(math.isclose(plot["frequency"][0].real, hz), "incorrect AC frequency")
    if test == "ac":
        return [abs(x.real) for x in v]
    return [abs(x.imag)/(math.tau*hz) for x in v]


def evaluate_parity(ref, actual, passives=None):
    """Inputs map (family, test) to SI measurements. Missing data quarantines."""
    bad = set()
    g = STEP0_PARITY
    for family, test in parity_benches(passives):
        key = family, test
        a, b = ref.get(key, []), actual.get(key, [])
        if len(a) != len(b) or len(a) != (121 if test == "iv" else 1):
            bad.add(family)
            continue
        for x, y in zip(a, b):
            error = abs(y-x)
            if test == "iv":
                ok = _within(error, g["iv_relative"]*abs(x)+g["iv_absolute_a"])
                if abs(x) > g["iv_above_a"]:
                    ok &= _within(error, g["iv_above_relative"]*abs(x))
            else:
                limit = "cgg" if test == "cgg" else ("resistance" if family.startswith("res_") else "capacitance")
                ok = x > 0 and _within(error, g[limit+"_relative"]*x)
            if not ok:
                bad.add(family)
    return sorted(bad)


def _float_ordered_u64(x):
    """Map finite IEEE-754 float64 to monotonic integer so abs(a - b) == ULP distance."""
    if not math.isfinite(x):
        raise ValueError("nonfinite float in ULP comparison")
    if x == 0.0:
        x = 0.0
    u = struct.unpack("=Q", struct.pack("=d", x))[0]
    mag = u & ((1 << 63) - 1)
    return (1 << 63) - mag if (u >> 63) else (1 << 63) + mag


def ulp_distance(a, b):
    return abs(_float_ordered_u64(a) - _float_ordered_u64(b))


def compare_0ulp(plot_a, plot_b, vectors=None):
    """Informational 0-ULP accepted-trajectory determinism check (e.g. 1T vs 4T vs 8T).

    Never gates Page-1 pass/fail. Canonicalizes IEEE-754 -0.0 == +0.0 (0 ULP).
    When vectors is None, requires identical key sets (never silently intersects)
    and at least one non-time signal vector.
    """
    _valid(plot_a)
    _valid(plot_b)
    if vectors is None:
        if set(plot_a) != set(plot_b):
            missing = sorted(set(plot_a) ^ set(plot_b))
            return {"status": "DIFF", "max_ulp_diff": None, "vector": missing[0],
                    "reason": f"vector set mismatch: {', '.join(missing)}"}
        signal_keys = sorted(k for k in plot_a if k != "time")
    else:
        signal_keys = [v for v in vectors if v != "time"]
    if not signal_keys:
        return {"status": "DIFF", "max_ulp_diff": None, "vector": None, "reason": "no signal vectors"}
    if "time" in plot_a or "time" in plot_b:
        if "time" not in plot_a or "time" not in plot_b:
            return {"status": "DIFF", "max_ulp_diff": None, "vector": "time", "reason": "missing time axis"}
        _times(plot_a)
        _times(plot_b)
        check_keys = ["time"] + signal_keys
    else:
        check_keys = signal_keys
    max_ulp = 0
    worst_vec = None
    for name in check_keys:
        if name not in plot_a or name not in plot_b:
            return {"status": "DIFF", "max_ulp_diff": None, "vector": name, "reason": "missing vector"}
        va, vb = plot_a[name], plot_b[name]
        if len(va) != len(vb):
            return {"status": "DIFF", "max_ulp_diff": None, "vector": name,
                    "reason": f"length mismatch ({len(va)} vs {len(vb)})"}
        for x, y in zip(va, vb):
            if isinstance(x, complex) or isinstance(y, complex):
                cx, cy = complex(x), complex(y)
                d = max(ulp_distance(cx.real, cy.real), ulp_distance(cx.imag, cy.imag))
            else:
                d = ulp_distance(x, y)
            if d > max_ulp:
                max_ulp = d
                worst_vec = name
    return {
        "status": "PASS" if max_ulp == 0 else "DIFF",
        "max_ulp_diff": max_ulp,
        "vector": worst_vec,
    }
