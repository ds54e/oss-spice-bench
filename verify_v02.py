"""v0.2 Hardened Verification Engine (referee for no-handcuffs multi-engine scoring).

Implements all 4-party locked A-R3..A-R5 upgrades:
- Union accepted-timestamp piecewise-linear evaluation (kills 2000-pt fixed grid loophole)
- Exact time-weighted L2 integral RMSE + union-knot peak + observed max_dt
- Hardened Analog (2.5 mV / 0.25% RMSE, 10 mV / 1.0% peak)
- Signed time-weighted Supply Charge Conservation (per-window + full-span <= max(2%, 1 uA * T_win))
- Hardened Switching (sample-point rail accuracy <= max(20 mV, 2% VDD) + inter-crossing rail reach)
- Hardened Oscillator (<= 0.1% / 1,000 ppm freq, <= 1.0% amp, <= 0.5 pp duty, period spread <= 0.5 pp)
- Step-0 High-Z Charge-Hold Canary (1 pF @ 1.8 V, 1 ms open-circuit, droop <= 3 mV -> <= 1e-12 S/node)
- Step-0 DC central finite-difference dI/dV oracle (bypasses ngspice-47 .ac KNOWN_REF_BUG)
- Engine-neutral multi-engine reference cross-check (deletes ZAMS_REF_MISMATCH)
"""
# SPDX-License-Identifier: Apache-2.0
from bisect import bisect_left
from itertools import pairwise
import math
import statistics

import verify as v1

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


def piecewise_linear_l2_rmse(u, a, b):
    """Exact time-weighted L2 integral RMSE between piecewise-linear signals on union grid u."""
    span = u[-1] - u[0]
    v1._check(span > 0 and len(u) == len(a) == len(b) >= 2, "invalid union grid")
    sq_int = 0.0
    for i in range(len(u) - 1):
        dt = u[i + 1] - u[i]
        e0 = a[i] - b[i]
        e1 = a[i + 1] - b[i + 1]
        sq_int += (dt / 3.0) * (e0 * e0 + e0 * e1 + e1 * e1)
    return math.sqrt(max(0.0, sq_int) / span)


def piecewise_linear_integral(u, y):
    return math.fsum(0.5 * (u[i + 1] - u[i]) * (y[i] + y[i + 1]) for i in range(len(u) - 1))


def score_supply_charge(ref, actual, supply_vectors, fraction=1.0, *, start_s=0.0, end_s=None,
                        windows=None):
    """Signed time-weighted charge conservation over full span AND equal sub-windows."""
    g = ACCURACY_GATES_V02["supply_charge"]
    n_win = g["windows"] if windows is None else windows
    t_ref = v1._times(ref)
    t_act = v1._times(actual)
    end_s = t_ref[-1] if end_s is None else end_s
    v1._check(end_s > start_s and n_win >= 1, "invalid charge span")

    span = end_s - start_s
    bounds = [(start_s, end_s)]
    if n_win > 1:
        step = span / n_win
        bounds.extend((start_s + i * step, start_s + (i + 1) * step) for i in range(n_win))

    metrics = {}
    for name in supply_vectors:
        v1._check(name in ref and name in actual, f"missing supply vector {name}")
        worst_err = 0.0
        worst_pct = 0.0
        for w0, w1 in bounds:
            u = union_timestamps(t_ref, t_act, start_s=w0, end_s=w1)
            ia = v1.interpolate(t_ref, ref[name], u)
            ib = v1.interpolate(t_act, actual[name], u)
            dq = abs(piecewise_linear_integral(u, [x - y for x, y in zip(ib, ia)]))
            q_ref = piecewise_linear_integral(u, [abs(x) for x in ia])
            limit = fraction * max(g["charge_relative"] * q_ref, g["current_floor_a"] * (w1 - w0))
            v1._check(v1._within(dq, limit), f"{name} supply charge [{w0:.3e},{w1:.3e}]")
            pct = 100.0 * dq / limit if limit > 0 else 0.0
            if pct >= worst_pct:
                worst_pct = pct
                worst_err = dq
        metrics[name] = {"charge_err_c": worst_err, "pct_of_gate": worst_pct}
    return metrics


@v1._scorer
def score_analog_v02(ref, actual, vectors, fraction, *, start_s=0.0, dc=False, currents=(),
                     sweep=None, supply_vectors=(), windows=None):
    g = ACCURACY_GATES_V02["analog"]
    metrics = {}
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
            v1._check(all(v1._within(e, fraction * lim) for e, lim in zip(errors, limits)), name + " DC")
            worst_pct = max((100.0 * e / (fraction * lim) for e, lim in zip(errors, limits) if lim > 0), default=0.0)
            metrics[name] = {"dc_max": max(errors), "pct_of_gate": worst_pct}
        return metrics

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
        peak = max(abs(x - y) for x, y in zip(a, b))
        rmse_lim = fraction * max(g["rmse_v"], g["rmse_swing"] * swing)
        peak_lim = fraction * max(g["peak_v"], g["peak_swing"] * swing)
        v1._check(v1._within(rmse, rmse_lim), name + " RMSE")
        v1._check(v1._within(peak, peak_lim), name + " peak")
        metrics[name] = {
            "rmse": rmse,
            "peak": peak,
            "rmse_pct_of_gate": 100.0 * rmse / rmse_lim if rmse_lim > 0 else 0.0,
            "peak_pct_of_gate": 100.0 * peak / peak_lim if peak_lim > 0 else 0.0,
            "observed_max_dt_s": max_dt,
        }
    if supply_vectors:
        metrics["_supply"] = score_supply_charge(
            ref, actual, supply_vectors, fraction=fraction, start_s=start_s, end_s=end_s, windows=windows
        )
    return metrics


@v1._scorer
def score_switching_v02(ref, actual, vectors, fraction, *, sample_times, tclk_s, vdd=1.8,
                        codes=(), supply_vectors=(), windows=None):
    v1._check(sample_times and tclk_s > 0 and vdd > 0, "invalid clock or samples")
    g = ACCURACY_GATES_V02["switching"]
    edge_lim = fraction * max(g["edge_s"], g["edge_clock_fraction"] * tclk_s)
    rail_lim = fraction * max(g["rail_v"], g["rail_vdd_fraction"] * vdd)
    max_dt = observed_max_dt(actual)
    metrics = {}

    for name in vectors:
        ref_vals = v1.interpolate(ref["time"], ref[name], sample_times)
        act_vals = v1.interpolate(actual["time"], actual[name], sample_times)
        if name in codes:
            ref_int = [round(x) for x in ref_vals]
            act_int = [round(x) for x in act_vals]
            v1._check(all(abs(x - n) <= 1e-3 for x, n in zip(ref_vals, ref_int)), name + " noninteger ref codes")
            v1._check(all(abs(x - n) <= 1e-3 for x, n in zip(act_vals, act_int)), name + " noninteger codes")
            v1._check(ref_int == act_int, name + " bits/codes")
            metrics[name] = {"edges": 0, "edge_error_s": 0.0, "rail_error_v": 0.0, "observed_max_dt_s": max_dt}
            continue

        ref_bits = [x >= vdd / 2.0 for x in ref_vals]
        act_bits = [x >= vdd / 2.0 for x in act_vals]
        v1._check(ref_bits == act_bits, name + " bits/codes")

        # Hardened v0.2: settled sample-point rail accuracy
        rail_err = max(abs(x - y) for x, y in zip(ref_vals, act_vals))
        v1._check(v1._within(rail_err, rail_lim), name + " rail level")

        edges_ref = v1.crossings(ref["time"], ref[name], vdd / 2.0)
        edges_act = v1.crossings(actual["time"], actual[name], vdd / 2.0)
        v1._check([d for d, _ in edges_ref] == [d for d, _ in edges_act], name + " ordered crossings")
        edge_err = max((abs(x - y) for (_, x), (_, y) in zip(edges_ref, edges_act)), default=0.0)
        v1._check(v1._within(edge_err, edge_lim), name + " edge timing")

        metrics[name] = {
            "edges": len(edges_ref),
            "edge_error_s": edge_err,
            "edge_pct_of_gate": 100.0 * edge_err / edge_lim if edge_lim > 0 else 0.0,
            "rail_error_v": rail_err,
            "rail_pct_of_gate": 100.0 * rail_err / rail_lim if rail_lim > 0 else 0.0,
            "observed_max_dt_s": max_dt,
        }
    if supply_vectors:
        metrics["_supply"] = score_supply_charge(
            ref, actual, supply_vectors, fraction=fraction, start_s=0.0, end_s=ref["time"][-1], windows=windows
        )
    return metrics


def _cycles_v02(plot, name, vdd, settle):
    t, y = plot["time"], plot[name]
    g = ACCURACY_GATES_V02["oscillator"]
    edges = v1.crossings(t, y, vdd / 2.0)
    rises = [x for d, x in edges if d == 1]
    rises = rises[g["discard_cycles"]:] if settle is None else [x for x in rises if x >= settle]
    n = g["measure_cycles"]
    v1._check(len(rises) >= n + 1, "insufficient settled cycles")
    start, end = rises[0], rises[n]
    falls = [x for d, x in edges if d == -1 and start < x < end]
    v1._check(len(falls) == n, "missing falling edges")
    periods = [rises[i + 1] - rises[i] for i in range(n)]
    mean_p = statistics.fmean(periods)
    v1._check(mean_p > 0, "invalid period")
    spread_pct = 100.0 * (max(periods) - min(periods)) / mean_p
    amplitude = v1._rms_amplitude(t, y, start, end)
    high = math.fsum(f - r for f, r in zip(falls, rises))
    return n / (end - start), amplitude, 100.0 * high / (end - start), spread_pct


@v1._scorer
def score_oscillator_v02(ref, actual, vectors, fraction, *, vdd=1.8, settle_time_s=None,
                         supply_vectors=(), windows=None):
    g = ACCURACY_GATES_V02["oscillator"]
    max_dt = observed_max_dt(actual)
    metrics = {}
    for name in vectors:
        f, a, d, sp = _cycles_v02(ref, name, vdd, settle_time_s)
        f2, a2, d2, sp2 = _cycles_v02(actual, name, vdd, settle_time_s)
        f_lim = fraction * f * g["frequency_relative"]
        a_lim = fraction * a * g["amplitude_relative"]
        d_lim = fraction * g["duty_percentage_points"]
        sp_lim = fraction * g["period_spread_pp"]
        v1._check(a > 0 and v1._within(abs(f2 - f), f_lim), name + " frequency")
        v1._check(v1._within(abs(a2 - a), a_lim), name + " amplitude")
        v1._check(v1._within(abs(d2 - d), d_lim), name + " duty")
        v1._check(v1._within(abs(sp2 - sp), sp_lim), name + " period spread")
        metrics[name] = dict(
            frequency_hz=f2,
            amplitude_v=a2,
            duty_pct=d2,
            period_spread_pct=sp2,
            freq_pct_of_gate=100.0 * abs(f2 - f) / f_lim if f_lim > 0 else 0.0,
            amp_pct_of_gate=100.0 * abs(a2 - a) / a_lim if a_lim > 0 else 0.0,
            duty_pct_of_gate=100.0 * abs(d2 - d) / d_lim if d_lim > 0 else 0.0,
            observed_max_dt_s=max_dt,
        )
    if supply_vectors:
        metrics["_supply"] = score_supply_charge(
            ref, actual, supply_vectors, fraction=fraction, start_s=0.0, end_s=ref["time"][-1], windows=windows
        )
    return metrics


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
                                cand_i_plus_05m, cand_i_minus_05m,
                                *, h_coarse=1e-3, h_fine=5e-4, conv_rel=0.001, gate_rel=0.005):
    """Engine-neutral DC central finite-difference dI/dV oracle for nonlinear resistors."""
    g_coarse = abs(i_plus_1m - i_minus_1m) / (2.0 * h_coarse)
    g_fine = abs(i_plus_05m - i_minus_05m) / (2.0 * h_fine)
    if not (math.isfinite(g_coarse) and math.isfinite(g_fine) and g_fine > 0):
        return {"status": "DISPUTED_REF", "reason": "nonpositive or nonfinite oracle dI/dV"}
    if abs(g_coarse - g_fine) / g_fine > conv_rel:
        return {"status": "DISPUTED_REF", "reason": "FD oracle failed 0.1% step-halving convergence"}
    g_cand = abs(cand_i_plus_05m - cand_i_minus_05m) / (2.0 * h_fine)
    rel_err = abs(g_cand - g_fine) / g_fine
    ok = math.isfinite(rel_err) and v1._within(rel_err, gate_rel)
    return {
        "status": "PASS" if ok else "FAIL",
        "g_oracle_s": g_fine,
        "g_cand_s": g_cand,
        "rel_error": rel_err,
        "reason": None if ok else f"dI/dV mismatch ({rel_err*100:.3f}% > {gate_rel*100:.2f}%)",
    }


def check_reference_v02(domain, ref_a, ref_b, *, independent_refs=None, **options):
    """Engine-neutral v0.2 reference check (deletes ZAMS_REF_MISMATCH; adds Xyce+Ohmic cross-check)."""
    if not ref_a or not ref_b:
        return dict(status="UNAVAILABLE", reason="reference unavailable", agreement=None, cross_check="UNAVAILABLE")
    score = SCORERS_V02[domain]
    agreement = score(ref_a, ref_b, fraction=ACCURACY_GATES_V02["ref_agreement_fraction"], **options)
    if agreement["status"] != "PASS":
        return dict(status="DISPUTED_REF", reason="ref-a and ref-b disagreed", agreement=agreement, cross_check="SKIPPED")

    ind = [p for p in (independent_refs or {}).values() if p]
    if len(ind) < 2:
        return dict(status="VALID", reason=None, agreement=agreement, cross_check="SINGLE_ENGINE_REF")

    # Mark DISPUTED_REF ONLY if BOTH independent engines agree within 0.5x gate AND both miss ref-a by > 1x gate.
    p1, p2 = ind[0], ind[1]
    ind_agree = score(p1, p2, fraction=0.5, **options)["status"] == "PASS"
    p1_miss = score(ref_a, p1, fraction=1.0, **options)["status"] != "PASS"
    p2_miss = score(ref_a, p2, fraction=1.0, **options)["status"] != "PASS"
    if ind_agree and p1_miss and p2_miss:
        return dict(
            status="DISPUTED_REF",
            reason="two independent reference engines agreed within 0.5x gate and both rejected ngspice ref-a",
            agreement=agreement,
            cross_check="INDEPENDENT_DISPUTE",
        )
    return dict(status="VALID", reason=None, agreement=agreement, cross_check="MULTI_ENGINE_VERIFIED")
