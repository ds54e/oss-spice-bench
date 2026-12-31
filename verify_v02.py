"""v0.2 Hardened Verification Engine (audited across 3-party code review).

Implements all 4-party locked A-R3..A-R5 upgrades + all P0/P1 code review fixes:
- Union accepted-timestamp piecewise-linear evaluation (kills 2000-pt fixed grid loophole)
- Exact time-weighted L2 integral RMSE + union-knot peak + observed max_dt
- Exact zero-crossing split for ∫|I_ref(t)|dt in supply charge conservation
- Hardened Analog (2.5 mV / 0.25% RMSE, 10 mV / 1.0% peak)
- Signed time-weighted Supply Charge Conservation (per-window + full-span <= max(2%, 1 uA * T_win))
- Hardened Switching (sample-point rail <= max(20 mV, 2% VDD) + inter-crossing rail reach)
- Hardened Oscillator (always >=10 discard + 20 settled cycles, <= 0.1% freq, <= 1.0% amp,
  <= 0.5 pp duty, absolute+relative period spread <= 0.5%, cycle-aligned supply charge!)
- Step-0 High-Z Charge-Hold Canary (1 pF @ 1.8 V, 1 ms open-circuit, droop <= 3 mV -> <= 1e-12 S/node)
- Step-0 Signed DC central finite-difference dI/dV oracle gating candidate .ac Re(Y(1 kHz))
- Engine-neutral multi-engine reference cross-check (strictly {"xyce", "ohmic"} voters only;
  Zams never votes; returns MULTI_ENGINE_VERIFIED / INCONCLUSIVE / SINGLE_ENGINE_REF / DISPUTED_REF)
"""
# SPDX-License-Identifier: Apache-2.0
from bisect import bisect_left, bisect_right
from itertools import pairwise
import math
import statistics

import verify as v1

INDEPENDENT_REF_VOTERS = ("xyce", "ohmic")

ACCURACY_GATES_V02 = {
    "ref_agreement_fraction": 0.20,
    "analog": dict(
        rmse_v=0.0025,
        rmse_swing=0.0025,
        peak_v=0.010,
        peak_swing=0.010,
        dc_v=0.001,
        dc_relative=0.005,
        dc_a=1e-9,
    ),
    "supply_charge": dict(
        charge_relative=0.02,
        current_floor_a=1e-6,
        windows=4,
    ),
    "switching": dict(
        exact_bits=True,
        exact_ordered_crossings=True,
        edge_s=1e-11,
        edge_clock_fraction=0.001,
        rail_v=0.020,
        rail_vdd_fraction=0.02,
        inter_crossing_rail_fraction=0.10,
        inter_crossing_rail_v=0.050,
    ),
    "oscillator": dict(
        discard_cycles=10,
        measure_cycles=20,
        frequency_relative=0.001,
        amplitude_relative=0.01,
        duty_percentage_points=0.5,
        period_spread_pp=0.5,
    ),
    "highz_canary": dict(
        v_init_v=1.8,
        cap_f=1e-12,
        duration_s=1e-3,
        max_droop_v=0.003,
    ),
}


def observed_max_dt(plot):
    t = v1._times(plot)
    return max(b - a for a, b in pairwise(t))


def union_timestamps(t_ref, t_actual, start_s=0.0, end_s=None):
    """Sorted union of both trajectories' accepted timestamps within [start_s, end_s]."""
    if end_s is None:
        end_s = t_ref[-1]
    v1._check(end_s > start_s, "nonpositive scoring span")
    pts = {start_s, end_s}
    for t in t_ref:
        if start_s < t < end_s:
            pts.add(t)
    for t in t_actual:
        if start_s < t < end_s:
            pts.add(t)
    return sorted(pts)


def _sanitize_finite(obj):
    """Recursively replace any non-finite float (NaN/Inf) with None so strict JSON serialization never fails."""
    if isinstance(obj, float):
        return obj if math.isfinite(obj) else None
    if isinstance(obj, dict):
        return {k: _sanitize_finite(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_sanitize_finite(v) for v in obj]
    if isinstance(obj, tuple):
        return [_sanitize_finite(v) for v in obj]
    return obj


def piecewise_linear_l2_rmse(u, a, b):
    """Exact time-weighted L2 integral RMSE between piecewise-linear signals on union grid u (overflow-safe)."""
    span = u[-1] - u[0]
    v1._check(span > 0 and len(u) == len(a) == len(b) >= 2, "invalid union grid")
    diffs = [x - y for x, y in zip(a, b)]
    scale = max((abs(e) for e in diffs), default=0.0)
    if scale == 0.0:
        return 0.0
    if not math.isfinite(scale):
        return math.inf
    inv = 1.0 / scale
    sq_int = 0.0
    for i in range(len(u) - 1):
        dt = u[i + 1] - u[i]
        e0 = diffs[i] * inv
        e1 = diffs[i + 1] * inv
        sq_int += (dt / 3.0) * (e0 * e0 + e0 * e1 + e1 * e1)
    return scale * math.sqrt(max(0.0, sq_int) / span)


def piecewise_linear_integral(u, y):
    return math.fsum(0.5 * (u[i + 1] - u[i]) * (y[i] + y[i + 1]) for i in range(len(u) - 1))


def piecewise_linear_abs_integral(u, y):
    """Exact ∫|y(t)|dt for piecewise-linear y(t), splitting at exact zero crossings."""
    total = 0.0
    for i in range(len(u) - 1):
        dt = u[i + 1] - u[i]
        y0, y1 = y[i], y[i + 1]
        if (y0 >= 0.0 and y1 >= 0.0) or (y0 <= 0.0 and y1 <= 0.0):
            total += 0.5 * dt * (abs(y0) + abs(y1))
        else:
            # Sign change inside [u_i, u_{i+1}]: exact area of two triangles = 0.5*dt*(y0^2+y1^2)/(|y0|+|y1|)
            denom = abs(y0) + abs(y1)
            total += 0.5 * dt * (y0 * y0 + y1 * y1) / denom if denom > 0 else 0.0
    return total


def _scorer_v02(fn):
    """Measure-then-judge v0.2 scorer: ALWAYS computes and persists continuous finite metrics on PASS and WRONG."""
    def score(ref, actual, vectors=None, fraction=1.0, final_time_s=None, **opts):
        try:
            v1._valid(ref)
            v1._valid(actual)
            if vectors is None:
                vectors = [name for name in ref if name != "time"]
            if not vectors:
                return {"status": "WRONG", "error_kind": "STRUCTURAL", "reason": "missing vector", "metrics": {}}
            if not opts.get("dc"):
                end = v1._times(ref)[-1] if final_time_s is None else final_time_s
                for p in (ref, actual):
                    v1._check(math.isclose(v1._times(p)[-1], end, rel_tol=1e-12), "wrong final time")
            missing = [v for v in vectors if v not in ref or v not in actual]
            present = [v for v in vectors if v in ref and v in actual]
            if missing and not present:
                return {
                    "status": "WRONG",
                    "error_kind": "STRUCTURAL",
                    "reason": "missing vector: " + ", ".join(missing),
                    "failures": [f"missing vector {v}" for v in missing],
                    "metrics": {},
                }
            metrics, failures = fn(ref, actual, present, fraction, **opts)
            opt_supply = list(opts.get("supply_vectors") or ())
            missing_supply = [s for s in opt_supply if s not in ref or s not in actual]
            for s in missing_supply:
                metrics.setdefault("_supply", {}).setdefault(
                    s, {"charge_err_c": None, "pct_of_gate": None, "missing": True}
                )
            if missing or missing_supply:
                struct_failures = [f"missing vector {v}" for v in missing] + [
                    f"missing supply vector {s}" for s in missing_supply
                ]
                other_failures = [f for f in failures if not f.startswith("missing supply vector ")]
                all_failures = struct_failures + other_failures
                for v in missing:
                    metrics[v] = {"missing": True}
                return {
                    "status": "WRONG",
                    "error_kind": "STRUCTURAL",
                    "reason": all_failures[0],
                    "failures": all_failures,
                    "metrics": _sanitize_finite(metrics),
                }
            if failures:
                return {
                    "status": "WRONG",
                    "error_kind": "WAVEFORM",
                    "reason": failures[0],
                    "failures": failures,
                    "metrics": _sanitize_finite(metrics),
                }
            return {"status": "PASS", "metrics": _sanitize_finite(metrics)}
        except (ValueError, KeyError, ArithmeticError, TypeError, IndexError, AttributeError) as exc:
            return {
                "status": "WRONG",
                "error_kind": "STRUCTURAL",
                "reason": str(exc) or "bad trajectory",
                "metrics": {},
            }
    return score


def score_supply_charge(ref, actual, supply_vectors, fraction=1.0, *, start_s=0.0, end_s=None,
                        windows=None, ref_span=None, act_span=None,
                        ref_windows=None, act_windows=None, failures=None):
    """Signed time-weighted charge conservation over full span AND sub-windows.

    If `failures` list is provided, appends all failing window reasons without short-circuiting so
    continuous charge metrics are always preserved (measure-then-judge). If `failures` is None
    (standalone call), raises ValueError on first failure for backward compatibility.
    """
    g = ACCURACY_GATES_V02["supply_charge"]
    n_win = g["windows"] if windows is None else windows
    t_ref = v1._times(ref)
    t_act = v1._times(actual)
    r0, r1 = ref_span if ref_span is not None else (start_s, t_ref[-1] if end_s is None else end_s)
    a0, a1 = act_span if act_span is not None else (r0, r1)
    v1._check(r1 > r0 and a1 > a0 and n_win >= 1, "invalid charge span")

    r_bounds = [(r0, r1)]
    a_bounds = [(a0, a1)]
    if ref_windows is not None and act_windows is not None:
        v1._check(len(ref_windows) == len(act_windows), "mismatched cycle windows")
        r_bounds.extend(ref_windows)
        a_bounds.extend(act_windows)
    elif n_win > 1:
        r_step = (r1 - r0) / n_win
        a_step = (a1 - a0) / n_win
        r_bounds.extend((r0 + i * r_step, r0 + (i + 1) * r_step) for i in range(n_win))
        a_bounds.extend((a0 + i * a_step, a0 + (i + 1) * a_step) for i in range(n_win))

    local_failures = []
    metrics = {}
    for name in supply_vectors:
        if name not in ref or name not in actual:
            local_failures.append(f"missing supply vector {name}")
            metrics[name] = {"charge_err_c": None, "pct_of_gate": None, "missing": True}
            continue
        worst_err = 0.0
        worst_pct = 0.0
        worst_lim = 0.0
        worst_win = [r0, r1]
        for (rw0, rw1), (aw0, aw1) in zip(r_bounds, a_bounds):
            ur = union_timestamps(t_ref, t_ref, start_s=rw0, end_s=rw1)
            ua = union_timestamps(t_act, t_act, start_s=aw0, end_s=aw1)
            ir = v1.interpolate(t_ref, ref[name], ur)
            ia = v1.interpolate(t_act, actual[name], ua)
            q_ref_signed = piecewise_linear_integral(ur, ir)
            q_act_signed = piecewise_linear_integral(ua, ia)
            dq = abs(q_act_signed - q_ref_signed)
            q_ref_abs = piecewise_linear_abs_integral(ur, ir)
            limit = fraction * max(g["charge_relative"] * q_ref_abs, g["current_floor_a"] * (rw1 - rw0))
            if not v1._within(dq, limit):
                local_failures.append(f"{name} supply charge [{rw0:.3e},{rw1:.3e}]")
            pct = 100.0 * dq / limit if limit > 0 else 0.0
            if pct >= worst_pct:
                worst_pct = pct
                worst_err = dq
                worst_lim = limit
                worst_win = [rw0, rw1]
        metrics[name] = {
            "charge_err_c": worst_err,
            "charge_limit_c": worst_lim,
            "pct_of_gate": worst_pct,
            "worst_window_s": worst_win,
        }
    if failures is not None:
        failures.extend(local_failures)
    elif local_failures:
        raise ValueError(local_failures[0])
    return metrics


@_scorer_v02
def score_analog_v02(ref, actual, vectors, fraction, *, start_s=0.0, dc=False, currents=(),
                     sweep=None, supply_vectors=(), windows=None):
    g = ACCURACY_GATES_V02["analog"]
    metrics = {}
    failures = []
    if dc:
        if sweep:
            v1._check(
                len(actual[sweep]) == len(ref[sweep]) and
                all(math.isclose(p, q, rel_tol=1e-9, abs_tol=1e-12) for p, q in zip(actual[sweep], ref[sweep])),
                "DC sweep axis",
            )
        for name in vectors:
            a, b = ref[name], actual[name]
            v1._check(len(a) == len(b), "DC length")
            current = name in currents or name.lower().startswith("i(")
            limits = [(g["dc_a"] + g["dc_relative"] * abs(x)) if current else g["dc_v"] for x in a]
            errors = [abs(x - y) for x, y in zip(a, b)]
            if not all(v1._within(e, fraction * lim) for e, lim in zip(errors, limits)):
                failures.append(name + " DC")
            worst_pct = max((100.0 * e / (fraction * lim) for e, lim in zip(errors, limits) if lim > 0), default=0.0)
            metrics[name] = {"dc_max": max(errors), "pct_of_gate": worst_pct}
        return metrics, failures

    t_ref = v1._times(ref)
    t_act = v1._times(actual)
    end_s = t_ref[-1]
    u = union_timestamps(t_ref, t_act, start_s=start_s, end_s=end_s)
    max_dt = observed_max_dt(actual)

    for name in vectors:
        a = v1.interpolate(t_ref, ref[name], u)
        b = v1.interpolate(t_act, actual[name], u)
        swing = max(a) - min(a)
        rmse = piecewise_linear_l2_rmse(u, a, b)
        peak = -1.0
        t_peak_s = u[0]
        for ti, xi, yi in zip(u, a, b):
            err = abs(xi - yi)
            if err > peak:
                peak = err
                t_peak_s = ti
        rmse_lim = fraction * max(g["rmse_v"], g["rmse_swing"] * swing)
        peak_lim = fraction * max(g["peak_v"], g["peak_swing"] * swing)
        if not v1._within(rmse, rmse_lim):
            failures.append(name + " RMSE")
        if not v1._within(peak, peak_lim):
            failures.append(name + " peak")
        metrics[name] = {
            "rmse": rmse,
            "peak": peak,
            "t_peak_s": t_peak_s,
            "swing": swing,
            "rmse_limit": rmse_lim,
            "peak_limit": peak_lim,
            "rmse_pct_of_gate": 100.0 * rmse / rmse_lim if rmse_lim > 0 else 0.0,
            "peak_pct_of_gate": 100.0 * peak / peak_lim if peak_lim > 0 else 0.0,
            "observed_max_dt_s": max_dt,
        }
    if supply_vectors:
        metrics["_supply"] = score_supply_charge(
            ref, actual, supply_vectors, fraction=fraction, start_s=start_s, end_s=end_s,
            windows=windows, failures=failures,
        )
    return metrics, failures


def _segment_extremum(t, y, t0, t1, *, want_high):
    lo, hi = bisect_right(t, t0), bisect_left(t, t1)
    v0, v1_val = v1.interpolate(t, y, (t0, t1))
    vals = [v0, *y[lo:hi], v1_val]
    return max(vals) if want_high else min(vals)


@_scorer_v02
def score_switching_v02(ref, actual, vectors, fraction, *, sample_times, tclk_s, vdd=1.8,
                        codes=(), supply_vectors=(), windows=None, start_s=0.0):
    v1._check(sample_times and tclk_s > 0 and vdd > 0, "invalid clock or samples")
    v1._check(
        isinstance(start_s, (int, float)) and not isinstance(start_s, bool)
        and math.isfinite(start_s) and 0.0 <= start_s <= min(sample_times),
        "invalid start_s",
    )
    g = ACCURACY_GATES_V02["switching"]
    edge_lim = fraction * max(g["edge_s"], g["edge_clock_fraction"] * tclk_s)
    rail_lim = fraction * max(g["rail_v"], g["rail_vdd_fraction"] * vdd)
    inter_lim = fraction * max(g["inter_crossing_rail_v"], g["inter_crossing_rail_fraction"] * vdd)
    max_dt = observed_max_dt(actual)
    metrics = {}
    failures = []

    for name in vectors:
        ref_vals = v1.interpolate(ref["time"], ref[name], sample_times)
        act_vals = v1.interpolate(actual["time"], actual[name], sample_times)
        if name in codes:
            ref_int = [round(x) for x in ref_vals]
            act_int = [round(x) for x in act_vals]
            if not all(abs(x - n) <= 1e-3 for x, n in zip(ref_vals, ref_int)):
                failures.append(name + " noninteger ref codes")
            if not all(abs(x - n) <= 1e-3 for x, n in zip(act_vals, act_int)):
                failures.append(name + " noninteger codes")
            if ref_int != act_int:
                failures.append(name + " bits/codes")
            metrics[name] = {
                "edges": 0, "edge_error_s": 0.0, "rail_error_v": 0.0,
                "bits_match": ref_int == act_int, "observed_max_dt_s": max_dt,
            }
            continue

        ref_bits = [x >= vdd / 2.0 for x in ref_vals]
        act_bits = [x >= vdd / 2.0 for x in act_vals]
        bits_match = (ref_bits == act_bits)
        if not bits_match:
            failures.append(name + " bits/codes")

        # Hardened v0.2: settled sample-point rail accuracy
        rail_err = max(abs(x - y) for x, y in zip(ref_vals, act_vals))
        if not v1._within(rail_err, rail_lim):
            failures.append(name + " rail level")

        edges_ref = [(d, t) for d, t in v1.crossings(ref["time"], ref[name], vdd / 2.0) if t >= start_s]
        edges_act = [(d, t) for d, t in v1.crossings(actual["time"], actual[name], vdd / 2.0) if t >= start_s]
        crossings_match = ([d for d, _ in edges_ref] == [d for d, _ in edges_act])
        edge_err = None
        edge_pct = None
        inter_err = None
        inter_pct = None
        if not crossings_match:
            failures.append(name + " ordered crossings")
        else:
            edge_err = max((abs(x - y) for (_, x), (_, y) in zip(edges_ref, edges_act)), default=0.0)
            edge_pct = 100.0 * edge_err / edge_lim if edge_lim > 0 else 0.0
            if not v1._within(edge_err, edge_lim):
                failures.append(name + " edge timing")

            # Hardened v0.2: inter-crossing rail reach (catches damped/runt lobes between consecutive crossings)
            inter_err = 0.0
            inter_failed = False
            for idx in range(len(edges_ref) - 1):
                d_i, rt0 = edges_ref[idx]
                _, rt1 = edges_ref[idx + 1]
                _, at0 = edges_act[idx]
                _, at1 = edges_act[idx + 1]
                want_high = (d_i == 1)
                r_ext = _segment_extremum(ref["time"], ref[name], rt0, rt1, want_high=want_high)
                a_ext = _segment_extremum(actual["time"], actual[name], at0, at1, want_high=want_high)
                shortfall = (r_ext - a_ext) if want_high else (a_ext - r_ext)
                if shortfall > inter_err:
                    inter_err = shortfall
                if not v1._within(max(0.0, shortfall), inter_lim):
                    inter_failed = True
            inter_pct = 100.0 * max(0.0, inter_err) / inter_lim if inter_lim > 0 else 0.0
            if inter_failed:
                failures.append(name + " inter-crossing rail reach")

        entry = {
            "edges": len(edges_ref),
            "ref_edge_count": len(edges_ref),
            "act_edge_count": len(edges_act),
            "bits_match": bits_match,
            "crossings_match": crossings_match,
            "edge_error_s": edge_err,
            "edge_limit_s": edge_lim,
            "edge_pct_of_gate": edge_pct,
            "rail_error_v": rail_err,
            "rail_limit_v": rail_lim,
            "rail_pct_of_gate": 100.0 * rail_err / rail_lim if rail_lim > 0 else 0.0,
            "inter_crossing_shortfall_v": inter_err,
            "inter_crossing_limit_v": inter_lim,
            "inter_crossing_pct_of_gate": inter_pct,
            "observed_max_dt_s": max_dt,
        }
        if not crossings_match:
            entry["ref_crossings_sample"] = [[d, t] for d, t in edges_ref[:12]]
            entry["act_crossings_sample"] = [[d, t] for d, t in edges_act[:12]]
        metrics[name] = entry
    if supply_vectors:
        metrics["_supply"] = score_supply_charge(
            ref, actual, supply_vectors, fraction=fraction, start_s=start_s, end_s=ref["time"][-1],
            windows=windows, failures=failures,
        )
    return metrics, failures


def _exact_rms_amplitude(t, y, start, end):
    """Exact time-weighted piecewise-linear sinusoid-equivalent peak-to-peak amplitude (overflow-safe)."""
    dur = end - start
    v1._check(dur > 0, "invalid oscillation duration")
    lo, hi = bisect_right(t, start), bisect_left(t, end)
    first, last = v1.interpolate(t, y, (start, end))
    times = [start, *t[lo:hi], end]
    values = [first, *y[lo:hi], last]
    mean = piecewise_linear_integral(times, values) / dur
    centered = [v - mean for v in values]
    scale = max((abs(c) for c in centered), default=0.0)
    v1._check(scale > 0 and math.isfinite(scale), "invalid oscillation variance")
    inv = 1.0 / scale
    sq_int = 0.0
    for i in range(len(times) - 1):
        dt = times[i + 1] - times[i]
        d0 = centered[i] * inv
        d1 = centered[i + 1] * inv
        sq_int += (dt / 3.0) * (d0 * d0 + d0 * d1 + d1 * d1)
    var_norm = sq_int / dur
    v1._check(var_norm > 0 and math.isfinite(var_norm), "invalid oscillation variance")
    return 2.0 * math.sqrt(2.0) * scale * math.sqrt(var_norm)


def _cycles_v02(plot, name, vdd, settle):
    t, y = plot["time"], plot[name]
    g = ACCURACY_GATES_V02["oscillator"]
    edges = v1.crossings(t, y, vdd / 2.0)
    rises = [x for d, x in edges if d == 1]
    # Always discard at least discard_cycles AND respect settle_time_s if provided
    rises_after_discard = rises[g["discard_cycles"]:]
    if settle is not None:
        rises_after_discard = [x for x in rises_after_discard if x >= settle]
    n = g["measure_cycles"]
    v1._check(len(rises_after_discard) >= n + 1, "insufficient settled cycles")
    start, end = rises_after_discard[0], rises_after_discard[n]
    falls = [x for d, x in edges if d == -1 and start < x < end]
    v1._check(len(falls) == n, "missing falling edges")
    periods = [rises_after_discard[i + 1] - rises_after_discard[i] for i in range(n)]
    mean_p = statistics.fmean(periods)
    v1._check(mean_p > 0, "invalid period")
    spread_pct = 100.0 * (max(periods) - min(periods)) / mean_p
    amplitude = _exact_rms_amplitude(t, y, start, end)
    high = math.fsum(f - r for f, r in zip(falls, rises_after_discard))
    return n / (end - start), amplitude, 100.0 * high / (end - start), spread_pct, rises_after_discard[:n + 1]


@_scorer_v02
def score_oscillator_v02(ref, actual, vectors, fraction, *, vdd=1.8, settle_time_s=None,
                         supply_vectors=(), windows=None):
    g = ACCURACY_GATES_V02["oscillator"]
    max_dt = observed_max_dt(actual)
    metrics = {}
    failures = []
    first_rises = None
    for name in vectors:
        f, a, d, sp, ref_rises = _cycles_v02(ref, name, vdd, settle_time_s)
        try:
            f2, a2, d2, sp2, act_rises = _cycles_v02(actual, name, vdd, settle_time_s)
        except ValueError as exc:
            failures.append(f"{name} {exc}")
            metrics[name] = {"ref_frequency_hz": f, "error": str(exc), "observed_max_dt_s": max_dt}
            continue
        if first_rises is None:
            first_rises = (ref_rises, act_rises)
        f_lim = fraction * f * g["frequency_relative"]
        a_lim = fraction * a * g["amplitude_relative"]
        d_lim = fraction * g["duty_percentage_points"]
        sp_lim = fraction * g["period_spread_pp"]
        if not (a > 0 and v1._within(abs(f2 - f), f_lim)):
            failures.append(name + " frequency")
        if not v1._within(abs(a2 - a), a_lim):
            failures.append(name + " amplitude")
        if not v1._within(abs(d2 - d), d_lim):
            failures.append(name + " duty")
        # Both ref and candidate MUST individually satisfy absolute settled-period stability AND delta
        if not v1._within(sp, g["period_spread_pp"]):
            failures.append(name + " unstable reference period spread")
        if not v1._within(sp2, g["period_spread_pp"]):
            failures.append(name + " unstable period spread")
        if not v1._within(abs(sp2 - sp), sp_lim):
            failures.append(name + " period spread delta")
        metrics[name] = dict(
            frequency_hz=f2,
            ref_frequency_hz=f,
            freq_err_ppm=1e6 * abs(f2 - f) / f if f > 0 else 0.0,
            amplitude_v=a2,
            ref_amplitude_v=a,
            duty_pct=d2,
            ref_duty_pct=d,
            period_spread_pct=sp2,
            ref_period_spread_pct=sp,
            freq_pct_of_gate=100.0 * abs(f2 - f) / f_lim if f_lim > 0 else 0.0,
            amp_pct_of_gate=100.0 * abs(a2 - a) / a_lim if a_lim > 0 else 0.0,
            duty_pct_of_gate=100.0 * abs(d2 - d) / d_lim if d_lim > 0 else 0.0,
            observed_max_dt_s=max_dt,
        )
    if supply_vectors and first_rises is not None:
        # Cycle-aligned supply charge check (exact 5-cycle boundaries on both ref and candidate)
        rr, ra = first_rises
        n_cyc = len(rr) - 1
        n_w = ACCURACY_GATES_V02["supply_charge"]["windows"] if windows is None else windows
        step = max(1, n_cyc // n_w) if n_w > 1 else n_cyc
        r_wins = [(rr[i], rr[min(i + step, n_cyc)]) for i in range(0, n_cyc, step)] if n_w > 1 else []
        a_wins = [(ra[i], ra[min(i + step, n_cyc)]) for i in range(0, n_cyc, step)] if n_w > 1 else []
        metrics["_supply"] = score_supply_charge(
            ref, actual, supply_vectors, fraction=fraction,
            ref_span=(rr[0], rr[-1]), act_span=(ra[0], ra[-1]),
            ref_windows=r_wins, act_windows=a_wins, windows=n_w, failures=failures,
        )
    return metrics, failures


SCORERS_V02 = dict(
    analog=score_analog_v02,
    switching=score_switching_v02,
    oscillator=score_oscillator_v02,
)


def highz_charge_hold_deck():
    """Step-0 High-Z Charge-Hold Canary: 1 pF @ 1.8 V, 1 ms open-circuit (<= 1e-12 S/node)."""
    return (
        "Step-0 High-Z Charge-Hold Canary\n"
        "C1 hold 0 1p ic=1.8\n"
        ".ic v(hold)=1.8\n"
        ".tran 10u 1m 0 10u uic\n"
        ".save v(hold)\n"
        ".end\n"
    )


def evaluate_highz_canary(plot):
    """PASS iff 1 ms droop <= 3 mV (1.8 mV @ 1e-12 S PASS; 18 mV @ 1e-11 S FAIL; 1.14 V @ 1e-9 S FAIL)."""
    g = ACCURACY_GATES_V02["highz_canary"]
    try:
        t = v1._times(plot)
        v1._check("v(hold)" in plot, "missing v(hold)")
        v1._check(math.isclose(t[-1], g["duration_s"], rel_tol=1e-9), "wrong canary duration")
        v_end = plot["v(hold)"][-1]
        droop = g["v_init_v"] - v_end
        ok = v1._within(abs(droop), g["max_droop_v"])
        return {
            "status": "PASS" if ok else "FAIL",
            "v_end_v": v_end,
            "droop_v": droop,
            "limit_v": g["max_droop_v"],
            "reason": None if ok else f"excessive high-Z droop ({droop*1e3:.3f} mV > 3.0 mV; global shunt > 1e-12 S/node)",
        }
    except Exception as exc:
        return {"status": "FAIL", "v_end_v": None, "droop_v": None, "limit_v": g["max_droop_v"], "reason": str(exc)}


def evaluate_resistor_fd_oracle(i_plus_1m, i_minus_1m, i_plus_05m, i_minus_05m,
                                cand_ac_re_y_1khz,
                                *, h_coarse=1e-3, h_fine=5e-4, conv_rel=0.001, gate_rel=0.005):
    """Signed DC central finite-difference dI/dV oracle gating candidate .ac Re(Y(1 kHz)).

    Uses signed conductance (never abs() which hides sign inversions) and checks step-halving
    convergence (<= 0.1%) before gating candidate's small-signal AC conductance within <= 0.5%.
    """
    g_coarse = (i_plus_1m - i_minus_1m) / (2.0 * h_coarse)
    g_fine = (i_plus_05m - i_minus_05m) / (2.0 * h_fine)
    if not (math.isfinite(g_coarse) and math.isfinite(g_fine) and g_fine != 0.0):
        return {"status": "DISPUTED_REF", "reason": "zero or nonfinite oracle dI/dV"}
    if abs(g_coarse - g_fine) / abs(g_fine) > conv_rel:
        return {"status": "DISPUTED_REF", "reason": "FD oracle failed 0.1% step-halving convergence"}
    if not math.isfinite(cand_ac_re_y_1khz):
        return {"status": "FAIL", "g_oracle_s": g_fine, "g_cand_s": cand_ac_re_y_1khz,
                "rel_error": math.inf, "reason": "nonfinite candidate AC Re(Y)"}
    # Signed relative error: catches both magnitude mismatch AND sign inversion
    rel_err = abs(cand_ac_re_y_1khz - g_fine) / abs(g_fine)
    ok = v1._within(rel_err, gate_rel)
    return {
        "status": "PASS" if ok else "FAIL",
        "g_oracle_s": g_fine,
        "g_cand_s": cand_ac_re_y_1khz,
        "rel_error": rel_err,
        "reason": None if ok else f"signed AC Re(Y) vs DC dI/dV mismatch ({rel_err*100:.3f}% > {gate_rel*100:.2f}%)",
    }


def check_reference_v02(domain, ref_a, ref_b, *, independent_refs=None, **options):
    """Engine-neutral v0.2 reference check (deletes ZAMS_REF_MISMATCH; strictly Xyce+Ohmic voters)."""
    if not ref_a or not ref_b:
        return dict(status="UNAVAILABLE", reason="reference unavailable", agreement=None, cross_check="UNAVAILABLE")
    score = SCORERS_V02[domain]
    agreement = score(ref_a, ref_b, fraction=ACCURACY_GATES_V02["ref_agreement_fraction"], **options)
    if agreement["status"] != "PASS":
        return dict(status="DISPUTED_REF", reason="ref-a and ref-b disagreed", agreement=agreement, cross_check="SKIPPED")

    # Strictly allow ONLY xyce and ohmic to vote (Zams NEVER votes)
    voters = independent_refs or {}
    p_xyce = voters.get("xyce")
    p_ohmic = voters.get("ohmic")
    if not p_xyce and not p_ohmic:
        return dict(status="VALID", reason=None, agreement=agreement, cross_check="SINGLE_ENGINE_REF")

    if not p_xyce or not p_ohmic:
        vname, vplot = ("xyce", p_xyce) if p_xyce else ("ohmic", p_ohmic)
        ev = score(ref_a, vplot, fraction=1.0, **options)
        if ev["status"] == "PASS":
            return dict(
                status="VALID",
                reason=None,
                agreement=agreement,
                cross_check="SINGLE_INDEPENDENT_VERIFIED",
                voter=vname,
            )
        return dict(
            status="VALID",
            reason=f"{vname} disagreed with ngspice ref-a ({ev.get('reason')}); single-voter discrepancy flagged without auto-dispute",
            agreement=agreement,
            cross_check="SINGLE_INDEPENDENT_DISCREPANCY",
            voter=vname,
        )

    ind_agree = score(p_xyce, p_ohmic, fraction=0.5, **options)["status"] == "PASS"
    xyce_miss = score(ref_a, p_xyce, fraction=1.0, **options)["status"] != "PASS"
    ohmic_miss = score(ref_a, p_ohmic, fraction=1.0, **options)["status"] != "PASS"
    if ind_agree and xyce_miss and ohmic_miss:
        return dict(
            status="DISPUTED_REF",
            reason="xyce and ohmic agreed within 0.5x gate and both rejected ngspice ref-a",
            agreement=agreement,
            cross_check="INDEPENDENT_DISPUTE",
        )
    if xyce_miss or ohmic_miss:
        return dict(
            status="VALID",
            reason="at least one independent engine differed from ref-a without mutual agreement",
            agreement=agreement,
            cross_check="INCONCLUSIVE",
        )
    return dict(status="VALID", reason=None, agreement=agreement, cross_check="MULTI_ENGINE_VERIFIED")
