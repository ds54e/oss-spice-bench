"""v0.2 Multi-Engine 8-vCPU Campaign Runner (hardened across Carbon/Opus/Codex 3-party code review).

Resolved all P0/P1 findings:
- Single 8-vCPU main track (caps per-engine threads to min(8, max(spec.supports_threads)) for serial engines)
- Per-(engine, slot) Step-0 parity + High-Z Charge-Hold Canary + Signed DC central-FD dI/dV oracle for res_high_po*
- INFRA_INVALID retries once then aborts via V02InfraError (NEVER quarantines, disqualifies, or disputes decks!)
- Shared Reference VM state export/import (--ref-state) + explicit Stage-0 rows for DISPUTED/UNAVAILABLE/INELIGIBLE
- Stage-1 K=4 Timed KNOWN selection (preserves initial failure row on confirmations, respects pass_decks in Stage-2)
- UNSEEN independent Gate (_gate_with_confirmation) before ABBA + COVERAGE_ONLY Gate runs on UNSEEN & GATE_ONLY
- Stage-2 Single-Row AB/BA/BA/AB (1 warmup + 4 measured), immediate per-run persistence, append-only probes[],
  steal_pct=None preserved (never masked to 0.0), 1x NOISY full-block retry
- Full resume via resume_key_multi_engine + persisted v02_state.json + complete.done marker + S3 upload
- 100% JSON Schema compliant rows (result.schema.json) + Page-1/Page-2 report rendering
- Staged input verification (fetch.verify_staged), exact file SHA-256 manifest digest, real image_digest resolution,
  mandatory exec_wrapper_path (unless explicit allow_unwrapped_dev=True)
"""
# SPDX-License-Identifier: Apache-2.0
from datetime import datetime, timezone
import gzip
import hashlib
import json
import math
from pathlib import Path
import re
import statistics
import subprocess
import tempfile
import time

import fetch
import host_runner as hr
import v02_protocol as proto
import verify
import verify_v02 as v2

ANCHOR_ENGINE = hr.ANCHOR_ENGINE
REFERENCE_TIMEOUT_S = 3600
DEFAULT_SLOTS_V02 = {
    "ngspice-47": ["klu-1e-3", "klu-1e-4", "klu-1e-5", "klu-gear-1e-4"],
    "zams": ["default", "cx", "ax", "vx"],
    "xyce": ["default-np1", "reltol-1e-4-np1", "reltol-1e-4-np4", "reltol-1e-5"],
    "ohmic": ["default", "reltol-1e-4", "reltol-1e-5", "gear-1e-4"],
    "sansho": ["default", "reltol-1e-4", "reltol-1e-5", "gear-1e-4"],
    "sumac": ["default", "reltol-1e-4", "reltol-1e-5", "gear-1e-4"],
}
ENGINE_DEFAULT_SLOT = {
    "ngspice-47": "klu-1e-3",
    "zams": "default",
    "xyce": "default-np1",
    "ohmic": "default",
    "sansho": "default",
    "sumac": "default",
}


def default_slot_for(eng):
    """Canonical out-of-the-box default slot per engine (decoupled from slots_by_engine[0])."""
    return ENGINE_DEFAULT_SLOT.get(eng, "default")


def compute_ref_basis_sha256(manifest):
    """Content-address ONLY the reference-defining subset of the manifest (PDK, anchor, cohorts, gates, passives).

    Decouples ngspice-47 ref_state.json.gz validity from contestant engine version bumps so event-driven
    engine refreshes cleanly reuse reference waveforms while failing closed on ANY deck/PDK/anchor/gate change.
    """
    basis = {
        "schema_version": manifest.get("schema_version"),
        "pdk": manifest.get("pdk"),
        "anchor": (manifest.get("simulators") or {}).get(ANCHOR_ENGINE),
        "cohorts": manifest.get("cohorts"),
        "accuracy_gates": manifest.get("accuracy_gates"),
        "step0_parity": manifest.get("step0_parity"),
        "passives": manifest.get("passives"),
    }
    return hashlib.sha256(json.dumps(basis, sort_keys=True).encode()).hexdigest()


NONLINEAR_RES_FD_PREFIXES = ("res_high_po", "res_xhigh_po")


def _is_nonlinear_res_fd_family(fam):
    return str(fam).startswith(NONLINEAR_RES_FD_PREFIXES)


class V02Deadline(Exception):
    """Watchdog margin reached before starting a block; spill whole block to fresh VM."""


class V02InfraError(RuntimeError):
    """Persistent host/container infrastructure error (never penalized against a contestant)."""


def _supply_vectors(deck):
    """Read supply vectors from top-level supply_sources OR recipe.supply_vectors (canonical i(...) form)."""
    top = deck.get("supply_sources") or ()
    rec = deck.get("recipe", {}).get("supply_vectors") or ()
    seen = []
    for v in (*top, *rec):
        s = str(v).strip().lower()
        if s.endswith("#branch"):
            s = f"i({s[:-7]})"
        if s and s not in seen:
            seen.append(s)
    return seen


def score_options_v02(deck):
    r = deck["recipe"]
    opts = dict(r["score"])
    if r["analysis"] != "sim":
        opts["dc"] = True
    else:
        opts["final_time_s"] = r["stop_s"]
        if deck["domain"] == "analog":
            opts.setdefault("start_s", r["tmax_s"] if r.get("uic") else 0.0)
        svs = _supply_vectors(deck)
        if svs:
            opts["supply_vectors"] = svs
    return opts


def build_deck_text_v02(deck, root, *, tmax_multiplier=1.0, ref_mode=None, pdk_mount="/pdk/sky130A",
                        include_scale_option=False):
    """Generate identical neutral SPICE netlist for all engines (never mutates topology or injects rshunt)."""
    r = deck["recipe"]
    asset = (root / (deck["id"] + ".sp")).read_text()
    stimulus = fetch.render_stimulus(deck, root, asset)
    vectors = list(r["score"]["vectors"])
    for sv in _supply_vectors(deck):
        if sv not in vectors:
            vectors.append(sv)
    lines = [
        deck["id"],
        f'.lib "{pdk_mount}/libs.tech/ngspice/sky130.lib.spice" tt',
        ".param mc_mm_switch=0 mc_pr_switch=0",
        f".temp {deck.get('temperature_c', 27)}",
        stimulus,
        ".save " + " ".join(vectors),
    ]
    if include_scale_option and r.get("scale_m") is not None:
        lines.append(f".option scale={r['scale_m']}")
    if ref_mode == "ref-a":
        lines.append(".options " + verify.REF_A)
    elif ref_mode == "ref-b":
        lines.append(".options " + verify.REF_B)
    if r["analysis"] == "sim":
        step = r["tmax_s"] * tmax_multiplier
        limit = (step / 2.0) if ref_mode in ("ref-a", "ref-b") else step
        uic = " uic" if r.get("uic") else ""
        lines.append(f".tran {step} {r['stop_s']} 0 {limit}{uic}")
    lines.append(".end")
    text = "\n".join(lines) + "\n"
    fetch.check_mc(text)
    return text.replace("$PDK_ROOT/$PDK", pdk_mount)


def _resistor_fd_dc_deck(family, params, v_bias, pdk_mount="/pdk/sky130A"):
    """Single-point DC bias deck for signed central FD dI/dV oracle."""
    inst = "R1 p 0" if family == "res_generic_po" else "X1 p 0 0"
    return (
        f"parity {family} fd_{v_bias:.6f}\n"
        f'.lib "{pdk_mount}/libs.tech/ngspice/sky130.lib.spice" tt\n'
        ".param mc_mm_switch=0 mc_pr_switch=0\n"
        ".temp 27\n"
        ".options reltol=1e-6\n"
        f"Vx p 0 {v_bias:.9f}\n"
        f"{inst} sky130_fd_pr__{family} {params}\n"
        ".op\n"
        ".save i(vx)\n"
        ".end\n"
    )


def _upload_s3(path, prefix):
    if not prefix:
        return
    subprocess.run(
        ["aws", "s3", "cp", str(path), prefix.rstrip("/") + "/" + Path(path).name, "--only-show-errors"],
        check=True, timeout=110,
    )


def _encode_plot(plot):
    out = {}
    for k, vals in plot.items():
        if any(isinstance(v, complex) for v in vals):
            out[k] = {"_complex": True, "re": [float(v.real) for v in vals], "im": [float(v.imag) for v in vals]}
        else:
            out[k] = [float(v) for v in vals]
    return out


def _decode_plot(blob):
    out = {}
    for k, vals in blob.items():
        if isinstance(vals, dict) and vals.get("_complex"):
            out[k] = [complex(r, i) for r, i in zip(vals["re"], vals["im"])]
        else:
            out[k] = [float(v) for v in vals]
    return out


def _extract_accuracy_stats(acc, tmax_s=None):
    """Extract (max_dt_ratio, worst_pct_of_gate) recursively from verify_v02 accuracy dict."""
    max_dt = None
    worst_pct = None

    def walk(obj):
        nonlocal max_dt, worst_pct
        if isinstance(obj, dict):
            for k, v in obj.items():
                if k == "observed_max_dt_s" and isinstance(v, (int, float)) and math.isfinite(v):
                    max_dt = v if max_dt is None else max(max_dt, float(v))
                elif (k == "pct_of_gate" or k.endswith("_pct_of_gate")) and isinstance(v, (int, float)) and math.isfinite(v):
                    worst_pct = v if worst_pct is None else max(worst_pct, float(v))
                elif isinstance(v, (dict, list)):
                    walk(v)
        elif isinstance(obj, list):
            for item in obj:
                walk(item)

    walk(acc or {})
    dt_ratio = (max_dt / tmax_s) if (max_dt is not None and tmax_s and tmax_s > 0) else None
    return dt_ratio, worst_pct


def _parallelism_label(eng, adopted_slot, threads_vals):
    if eng == "xyce":
        m = re.search(r"-np(\d+)$", str(adopted_slot or ""))
        if m:
            return f"{int(m.group(1))} MPI"
    if threads_vals:
        return f"{max(threads_vals)}T"
    return "8T"


def _strict_paired_ratio(meas_cont, all_rows, deck_id):
    """Verify strict 4x ABBA pair integrity before computing anchor/contestant speedup ratio."""
    if len(meas_cont) != 4:
        return None, "INVALID"
    if len({r.get("setting") for r in meas_cont}) != 1:
        return None, "INVALID"
    pair_ids = {r.get("pair_id") for r in meas_cont}
    if len(pair_ids) != 1 or not next(iter(pair_ids)):
        return None, "INVALID"
    pair_id = next(iter(pair_ids))
    if {r.get("repeat") for r in meas_cont} != {1, 2, 3, 4}:
        return None, "INVALID"
    t_st = {r.get("timing_status") for r in meas_cont}
    if t_st != {"OK"}:
        return None, ("NOISY" if "NOISY" in t_st else "INVALID")
    if not all(r.get("status") == "PASS" and isinstance(r.get("wall_s"), (int, float)) and r["wall_s"] > 0 for r in meas_cont):
        return None, "INVALID"

    a_meas = [
        r for r in all_rows
        if r.get("deck_id") == deck_id and r.get("engine_id") == ANCHOR_ENGINE
        and r.get("stage") == 2 and r.get("pair_id") == pair_id and r.get("repeat", 0) > 0
    ]
    if len(a_meas) != 4 or {r.get("repeat") for r in a_meas} != {1, 2, 3, 4}:
        return None, "INVALID"
    if not all(
        r.get("status") == "PASS" and r.get("timing_status") == "OK"
        and isinstance(r.get("wall_s"), (int, float)) and r["wall_s"] > 0
        for r in a_meas
    ):
        return None, "INVALID"

    # Same VM instance_id and boot_id across ALL 8 measured rows of the pair!
    inst_ids = {(r.get("instance") or {}).get("id") for r in (*meas_cont, *a_meas)}
    boot_ids = {(r.get("instance") or {}).get("boot_id") for r in (*meas_cont, *a_meas)}
    if len(inst_ids) != 1 or len(boot_ids) != 1 or None in inst_ids or None in boot_ids:
        return None, "INVALID"

    ratio = statistics.median(r["wall_s"] for r in a_meas) / statistics.median(r["wall_s"] for r in meas_cont)
    return ratio, "OK"


def render_v02_report_from_rows(rows, state=None, *, campaign_id="v0.2"):
    """Render Page-1 transparency scoreboard + Page-2 appendix from persisted v0.2 rows & state."""
    state = state or {}
    selections = state.get("selections") or {}
    admissions = state.get("admissions") or {}
    disputed = set(state.get("disputed_decks") or [])
    step0_q = set(state.get("step0_quarantined") or {})
    slot_meta = state.get("slot_metadata") or {}
    slots_by_engine = state.get("slots_by_engine") or {}
    deck_tmax_s = state.get("deck_tmax_s") or {}
    deck_tracks = state.get("deck_tracks") or {}
    deck_categories = state.get("deck_categories") or {}
    deck_oracle_status = state.get("deck_oracle_status") or {}
    page2_tmax = state.get("page2_tmax_diag") or []
    page2_xyce_tight = state.get("page2_xyce_tight_diag") or {}
    page2_known_diag = state.get("page2_known_per_deck_diag") or []
    comp_blocks = {}
    for k, v in (state.get("completed_blocks") or {}).items():
        if isinstance(k, str) and k.count("|") >= 2:
            dk, ek, ak = k.rsplit("|", 2)
            comp_blocks[(dk, ek, int(ak))] = v

    decks_meta = {}
    for r in rows:
        did = r["deck_id"]
        if did not in decks_meta and r.get("cohort") in ("KNOWN", "UNSEEN"):
            decks_meta[did] = r["cohort"]
    for did, coh in (state.get("deck_cohorts") or {}).items():
        decks_meta.setdefault(did, coh)

    engines = sorted({r["engine_id"] for r in rows if r.get("engine_id") != ANCHOR_ENGINE}
                     | {e for e in selections if e != ANCHOR_ENGINE})

    summary_rows = []
    deck_matrix = []
    stress_matrix = []

    core_deck_ids = [d for d in sorted(decks_meta) if deck_tracks.get(d, "core") == "core"]
    stress_deck_ids = [d for d in sorted(decks_meta) if deck_tracks.get(d, "core") == "stress_compat"]
    active_decks = [d for d in core_deck_ids if d not in disputed and admissions.get(d) in ("TIMED_CORE", "GATE_ONLY", None)]
    known_active = [d for d in active_decks if decks_meta[d] == "KNOWN"]
    unseen_active = [d for d in active_decks if decks_meta[d] == "UNSEEN"]
    known_timed = [d for d in known_active if admissions.get(d, "TIMED_CORE") == "TIMED_CORE"]
    unseen_timed = [d for d in unseen_active if admissions.get(d, "TIMED_CORE") == "TIMED_CORE"]

    per_deck_status = {d: {} for d in sorted(decks_meta)}
    per_stress_status = {d: {} for d in stress_deck_ids}
    for eng in engines:
        sel = selections.get(eng) or {}
        def_slot = (state.get("default_slots") or {}).get(eng) or default_slot_for(eng)
        adopted = sel.get("setting") if sel.get("qualified") else def_slot
        k_pass = u_pass = def_pass = 0
        k_ratios, u_ratios = [], []
        rss_vals, eff_vals, thr_vals, dt_ratios, acc_pcts = [], [], [], [], []

        for d in sorted(decks_meta):
            if d in disputed:
                per_deck_status[d][eng] = "DISPUTED_REF"
                continue
            if d in stress_deck_ids:
                # Stress/Compat table displays status + wall_s + RSS only (strictly decoupled from Core stats!)
                sr = [
                    r for r in rows
                    if r["deck_id"] == d and r["engine_id"] == eng and r.get("setting") == adopted
                ]
                if f"{eng}|{adopted}|{d}" in step0_q:
                    per_stress_status[d][eng] = "QUARANTINED_STEP0"
                elif sr:
                    last_sr = sr[-1]
                    sst = last_sr.get("status") or "N/A"
                    if sst == "PASS":
                        w_s = last_sr.get("wall_s")
                        rss_b = last_sr.get("peak_rss_bytes")
                        w_txt = f"{w_s:.1f}s" if isinstance(w_s, (int, float)) else "N/A"
                        r_txt = f", {rss_b / 1048576.0:.0f} MiB" if isinstance(rss_b, (int, float)) and rss_b > 0 else ""
                        per_stress_status[d][eng] = f"PASS ({w_txt}{r_txt})"
                    else:
                        per_stress_status[d][eng] = sst
                else:
                    per_stress_status[d][eng] = "N/A"
                continue
            tmax_d = deck_tmax_s.get(d)
            # Check Stage-2 rows strictly for the adopted slot (never mix settings like np1 + np8!)
            # Filter out orphaned partial rows superseded by completed_blocks BEFORE branching so
            # orphan presence NEVER changes report output (including anchor-first aborts)!
            s2_eng = [
                r for r in rows
                if r["deck_id"] == d and r["engine_id"] == eng and r["stage"] == 2 and r.get("setting") == adopted
                and not (
                    comp_blocks.get((d, eng, r.get("attempt", 1)))
                    and comp_blocks[(d, eng, r.get("attempt", 1))].get("pair_id")
                    and r.get("pair_id") != comp_blocks[(d, eng, r.get("attempt", 1))]["pair_id"]
                )
            ]
            comp_atts = [att for (dk, ek, att) in comp_blocks if dk == d and ek == eng]
            max_comp_att = max(comp_atts) if comp_atts else None
            all_s2_atts = [r.get("attempt", 1) for r in s2_eng] + ([max_comp_att] if max_comp_att is not None else [])
            latest_s2_att = max(all_s2_atts) if all_s2_atts else None
            latest_att_rows = [r for r in s2_eng if r.get("attempt", 1) == latest_s2_att] if latest_s2_att is not None else []
            latest_att_pair_ids = {r.get("pair_id") for r in latest_att_rows if r.get("pair_id")}
            anchor_failed_latest = [
                r for r in rows
                if r["deck_id"] == d and r["engine_id"] == ANCHOR_ENGINE and r["stage"] == 2
                and r.get("attempt", 1) == latest_s2_att and r.get("pair_id") in latest_att_pair_ids
                and r.get("status") != "PASS"
            ] if latest_att_pair_ids else []
            latest_aborted = (
                latest_s2_att is not None
                and (
                    comp_blocks.get((d, eng, latest_s2_att), {}).get("outcome") == "ABORTED"
                    or bool(anchor_failed_latest)
                )
            )
            if f"{eng}|{adopted}|{d}" in step0_q:
                st = "QUARANTINED_STEP0"
                per_deck_status[d][eng] = st
            elif latest_aborted:
                c_ab = [r for r in latest_att_rows if r.get("status") != "PASS"]
                comp_pid = (comp_blocks.get((d, eng, latest_s2_att)) or {}).get("pair_id")
                a_ab = anchor_failed_latest or [
                    r for r in rows
                    if r["deck_id"] == d and r["engine_id"] == ANCHOR_ENGINE and r["stage"] == 2
                    and comp_pid and r.get("pair_id") == comp_pid and r["status"] != "PASS"
                ]
                if c_ab:
                    st = c_ab[-1]["status"]
                elif a_ab:
                    st = a_ab[-1]["status"]
                else:
                    st = "INCOMPLETE"
                per_deck_status[d][eng] = st
            elif latest_att_rows:
                att_rows = latest_att_rows
                meas = [r for r in att_rows if r["repeat"] > 0]
                if meas:
                    if all(r["status"] == "PASS" for r in meas) and len(meas) == 4 and {r["repeat"] for r in meas} == {1, 2, 3, 4}:
                        st = "PASS"
                        ratio, t_lbl = _strict_paired_ratio(meas, rows, d)
                        if ratio is not None:
                            (k_ratios if decks_meta[d] == "KNOWN" else u_ratios).append(ratio)
                            per_deck_status[d][eng] = f"PASS ({ratio:.2f}×)"
                        else:
                            per_deck_status[d][eng] = f"PASS ({t_lbl})"
                        for r in meas:
                            if r.get("peak_rss_bytes"):
                                rss_vals.append(r["peak_rss_bytes"] / 1048576.0)
                            if r.get("effective_cores") is not None:
                                eff_vals.append(r["effective_cores"])
                            if r.get("threads"):
                                thr_vals.append(int(r["threads"]))
                            dtr, apct = _extract_accuracy_stats(r.get("accuracy"), tmax_d)
                            if dtr is not None:
                                dt_ratios.append(dtr)
                            if apct is not None:
                                acc_pcts.append(apct)
                    else:
                        bad = next((r["status"] for r in att_rows if r["status"] != "PASS"), "INCOMPLETE")
                        st = bad
                        per_deck_status[d][eng] = bad
                else:
                    if any(r["status"] == "FLAKY" for r in att_rows):
                        st = "FLAKY"
                    else:
                        st = att_rows[-1]["status"]
                    per_deck_status[d][eng] = st
                    if st == "PASS":
                        last_r = att_rows[-1]
                        if last_r.get("peak_rss_bytes"):
                            rss_vals.append(last_r["peak_rss_bytes"] / 1048576.0)
                        if last_r.get("effective_cores") is not None:
                            eff_vals.append(last_r["effective_cores"])
                        if last_r.get("threads"):
                            thr_vals.append(int(last_r["threads"]))
                        dtr, apct = _extract_accuracy_stats(last_r.get("accuracy"), tmax_d)
                        if dtr is not None:
                            dt_ratios.append(dtr)
                        if apct is not None:
                            acc_pcts.append(apct)
            else:
                s1 = [r for r in rows if r["deck_id"] == d and r["engine_id"] == eng and r["stage"] == 1 and r["setting"] == adopted]
                if not s1:
                    st = "N/A"
                elif any(r["status"] == "FLAKY" for r in s1):
                    st = "FLAKY"
                else:
                    st = s1[-1]["status"]
                per_deck_status[d][eng] = st
                if st == "PASS":
                    last_r = s1[-1]
                    if last_r.get("peak_rss_bytes"):
                        rss_vals.append(last_r["peak_rss_bytes"] / 1048576.0)
                    if last_r.get("effective_cores") is not None:
                        eff_vals.append(last_r["effective_cores"])
                    if last_r.get("threads"):
                        thr_vals.append(int(last_r["threads"]))
                    dtr, apct = _extract_accuracy_stats(last_r.get("accuracy"), tmax_d)
                    if dtr is not None:
                        dt_ratios.append(dtr)
                    if apct is not None:
                        acc_pcts.append(apct)

            if d in active_decks and st == "PASS":
                if decks_meta[d] == "KNOWN":
                    k_pass += 1
                elif decks_meta[d] == "UNSEEN":
                    u_pass += 1

            # Out-of-the-box default check using engine's real default slot (never counts FLAKY or quarantined as PASS!)
            if d in active_decks and f"{eng}|{def_slot}|{d}" not in step0_q:
                def_rows = [
                    r for r in rows
                    if r["deck_id"] == d and r["engine_id"] == eng and r["setting"] == def_slot
                    and not (
                        r["stage"] == 2
                        and comp_blocks.get((d, eng, r.get("attempt", 1)))
                        and comp_blocks[(d, eng, r.get("attempt", 1))].get("pair_id")
                        and r.get("pair_id") != comp_blocks[(d, eng, r.get("attempt", 1))]["pair_id"]
                    )
                ]
                if def_rows and not any(r["status"] in ("FLAKY", "QUARANTINED_STEP0") for r in def_rows):
                    if adopted == def_slot and latest_aborted:
                        pass
                    else:
                        def_s2 = [r for r in def_rows if r["stage"] == 2]
                        if def_s2:
                            max_da = max(r.get("attempt", 1) for r in def_s2)
                            da_rows = [r for r in def_s2 if r.get("attempt", 1) == max_da]
                            da_meas = [r for r in da_rows if r["repeat"] > 0]
                            if (da_meas and len(da_meas) == 4 and {r["repeat"] for r in da_meas} == {1, 2, 3, 4}
                                    and all(r["status"] == "PASS" for r in da_meas)) or (
                                not da_meas and da_rows and da_rows[-1]["status"] == "PASS"
                            ):
                                def_pass += 1
                        elif def_rows[-1]["status"] == "PASS":
                            def_pass += 1

        meta_k = slot_meta.get(f"{eng}:{adopted}") or {}
        if acc_pcts:
            acc_summary = f"med {statistics.median(acc_pcts):.1f}% / max {max(acc_pcts):.1f}%"
        else:
            acc_summary = "N/A"
        summary_rows.append({
            "engine_id": eng,
            "version": next((r.get("version") for r in rows if r["engine_id"] == eng and r.get("version")), "pinned"),
            "adopted_slot": adopted if sel.get("qualified") else f"{adopted} (DEFAULT_FALLBACK)",
            "cli": meta_k.get("cli", f"--setting {adopted}"),
            "approx_badges": meta_k.get("approx_badges", "none"),
            "max_dt_ratio": max(dt_ratios) if dt_ratios else None,
            "parallelism": _parallelism_label(eng, adopted, thr_vals),
            "effective_cores": statistics.median(eff_vals) if eff_vals else None,
            "peak_rss_mib": max(rss_vals) if rss_vals else None,
            "default_pass": def_pass,
            "default_total": len(active_decks),
            "unseen_pass": u_pass,
            "unseen_total": len(unseen_active),
            "unseen_paired": len(u_ratios),
            "unseen_timed": len(unseen_timed),
            "unseen_geomean": statistics.geometric_mean(u_ratios) if u_ratios else None,
            "known_pass": k_pass,
            "known_total": len(known_active),
            "known_paired": len(k_ratios),
            "known_timed": len(known_timed),
            "known_geomean": statistics.geometric_mean(k_ratios) if k_ratios else None,
            "accuracy_pct_summary": acc_summary,
        })

    xyce_rows_all = [r for r in rows if r.get("engine_id") == "xyce"]
    for d in core_deck_ids:
        coh = "GATE_ONLY" if admissions.get(d) == "GATE_ONLY" else decks_meta[d]
        td_entry = page2_xyce_tight.get(d) if isinstance(page2_xyce_tight, dict) else None
        oracle_badge = None
        if d in disputed:
            oracle_badge = "DISPUTED_REF"
        elif isinstance(td_entry, dict) and td_entry.get("verdict") in (
            "DUAL_ORACLE_VERIFIED", "ORACLE_DISPUTED", "SINGLE_ORACLE_NGSPICE"
        ):
            oracle_badge = td_entry["verdict"]
        elif isinstance(td_entry, dict) and td_entry.get("verdict") == "TIGHT_XYCE_DISAGREES":
            oracle_badge = "ORACLE_DISPUTED"
        elif isinstance(td_entry, dict) and td_entry.get("verdict") == "TIGHT_XYCE_AGREES":
            oracle_badge = "DUAL_ORACLE_VERIFIED"
        elif d in deck_oracle_status:
            oracle_badge = deck_oracle_status[d]
        elif xyce_rows_all or page2_xyce_tight:
            # Never grant DUAL_ORACLE_VERIFIED from adopted-slot PASS alone; require explicit tight-tol evidence!
            oracle_badge = "SINGLE_ORACLE_NGSPICE"
        deck_matrix.append({"deck_id": d, "cohort": coh, "oracle": oracle_badge, "statuses": per_deck_status[d]})

    for d in stress_deck_ids:
        cat = deck_categories.get(d) or ("STRESS" if admissions.get(d) == "GATE_ONLY" else "COMPAT")
        stress_matrix.append({"deck_id": d, "category": cat, "statuses": per_stress_status[d]})

    md = proto.render_v02_scoreboard_markdown(
        summary_rows, deck_matrix, stress_matrix=stress_matrix, campaign_id=campaign_id
    )
    sel_origin = state.get("selection_origin") or "author-selected (local KNOWN, no external RFC; open PR window)"
    slots_sha = state.get("slots_sha256")
    md += f"\n> **Selection provenance**: {sel_origin}"
    if slots_sha:
        md += f" (`slots_sha256={slots_sha[:16]}…`)"
    md += "\n"
    md += (
        "> **Anchor & Dual-Oracle disclosure**: `v0.2` Core uses `ngspice-47` (`klu-1e-4` / `ref-a` vs `ref-b`) "
        "as the speed denominator and pre-freeze `UNSEEN` gatekeeper, paired with `Xyce 7.10` tight-tolerance "
        "Dual-Oracle verification (pre-freeze on `KNOWN Core`; uniform post-freeze on all `UNSEEN Core` decks "
        "with zero post-hoc substitution). Excluded candidates (e.g. `caravel-ring-osc`, `embelon-opamp-pex`, "
        "`openfasoc-pmu-6stage`) are disclosed in `rejected_candidates`; a pre-frozen `ngspice`-failed track "
        "is scheduled for `v0.3`.\n"
    )
    # Page-2 Independent Xyce Cross-Check appendix (reuses Xyce Pair-VM rows at $0 extra AWS cost)
    if xyce_rows_all:
        xsel = selections.get("xyce") or {}
        x_def = (state.get("default_slots") or {}).get("xyce") or default_slot_for("xyce")
        x_adopted = xsel.get("setting") if xsel.get("qualified") else x_def
        md += "\n## Page 2 — Independent `Xyce` vs `ngspice-47` Reference Cross-Check\n\n"
        md += "| Deck | Cohort | Cross-Check Status | Slot & Detail |\n"
        md += "| :--- | :---: | :---: | :--- |\n"
        for d in sorted(decks_meta):
            coh = "GATE_ONLY" if admissions.get(d) == "GATE_ONLY" else decks_meta[d]
            if d in disputed:
                disp_rows = [
                    r for r in rows
                    if r["deck_id"] == d and r.get("stage") == 0 and r.get("role") == "reference"
                ]
                d_rsn = (disp_rows[-1].get("reason") if disp_rows else None) or "reference disputed"
                d_rsn = " ".join(str(d_rsn).splitlines()).replace("|", "/")
                md += f"| `{d}` | `{coh}` | `DISPUTED_REF` | {d_rsn} |\n"
                continue
            td = page2_xyce_tight.get(d) if isinstance(page2_xyce_tight, dict) else None
            tight_verdict = td.get("verdict") if isinstance(td, dict) else None
            tight_note = ""
            if tight_verdict:
                t_rsn = " ".join(str(td.get("reason") or "").splitlines()).replace("|", "/")
                tight_note = f"; tight-tol (`reltol=3e-5, tmax/2, np1`): `{tight_verdict}`" + (f" ({t_rsn})" if t_rsn else "")

            if f"xyce|{x_adopted}|{d}" in step0_q:
                q_status = "XYCE_NGSPICE_DISCREPANCY" if tight_verdict in ("ORACLE_DISPUTED", "TIGHT_XYCE_DISAGREES") else "UNAVAILABLE"
                md += f"| `{d}` | `{coh}` | `{q_status}` | `{x_adopted}`: `QUARANTINED_STEP0`{tight_note} |\n"
                continue
            # Strictly evaluate xyce's adopted setting and valid (non-orphaned) latest attempt rows
            xr_all = [
                r for r in xyce_rows_all
                if r["deck_id"] == d and r.get("setting") == x_adopted
                and not (
                    r.get("stage") == 2
                    and comp_blocks.get((d, "xyce", r.get("attempt", 1)))
                    and comp_blocks[(d, "xyce", r.get("attempt", 1))].get("pair_id")
                    and r.get("pair_id") != comp_blocks[(d, "xyce", r.get("attempt", 1))]["pair_id"]
                )
            ]
            xr_s2 = [r for r in xr_all if r.get("stage") == 2]
            x_comp_atts = [att for (dk, ek, att) in comp_blocks if dk == d and ek == "xyce"]
            x_all_atts = [r.get("attempt", 1) for r in xr_s2] + x_comp_atts
            if x_all_atts:
                max_xa = max(x_all_atts)
                xr_eval = [r for r in xr_s2 if r.get("attempt", 1) == max_xa]
                if comp_blocks.get((d, "xyce", max_xa), {}).get("outcome") == "ABORTED":
                    a_status = "XYCE_NGSPICE_DISCREPANCY" if tight_verdict in ("ORACLE_DISPUTED", "TIGHT_XYCE_DISAGREES") else "UNAVAILABLE"
                    md += f"| `{d}` | `{coh}` | `{a_status}` | `{x_adopted}`: latest attempt `{max_xa}` aborted{tight_note} |\n"
                    continue
                xr_meas = [r for r in xr_eval if r.get("repeat", 0) > 0]
                if xr_meas:
                    xr_eval = xr_meas
            else:
                xr_eval = [r for r in xr_all if r.get("stage") == 1]

            def _is_waveform_wrong(row):
                if row.get("status") != "WRONG":
                    return False
                acc = row.get("accuracy")
                return (
                    isinstance(acc, dict)
                    and acc.get("status") == "WRONG"
                    and acc.get("error_kind") != "STRUCTURAL"
                )

            if tight_verdict in ("ORACLE_DISPUTED", "TIGHT_XYCE_DISAGREES"):
                # Tight-tolerance disagreement MUST NEVER be masked as XYCE_AGREES!
                base_note = f"`{x_adopted}` observed" if xr_eval else f"no `{x_adopted}` observation"
                md += f"| `{d}` | `{coh}` | `XYCE_NGSPICE_DISCREPANCY` | {base_note}{tight_note} |\n"
            elif xr_eval and all(r.get("status") == "PASS" for r in xr_eval):
                md += f"| `{d}` | `{coh}` | `XYCE_AGREES` | `{x_adopted}` passed v0.2 accuracy gate vs `ngspice ref-a`{tight_note} |\n"
            elif any(_is_waveform_wrong(r) for r in xr_eval):
                w = [r for r in xr_eval if _is_waveform_wrong(r)][-1]
                rsn = " ".join(str(w.get("reason") or "accuracy mismatch").splitlines()).replace("|", "/")
                md += f"| `{d}` | `{coh}` | `XYCE_NGSPICE_DISCREPANCY` | `{x_adopted}` disagreed with `ngspice ref-a` (`{rsn}`{tight_note}; single-voter flag, not auto-dispute) |\n"
            elif xr_eval:
                last = xr_eval[-1]
                rsn = " ".join(str(last.get("reason") or last.get("status") or "unavailable").splitlines()).replace("|", "/")
                md += f"| `{d}` | `{coh}` | `UNAVAILABLE` | `{x_adopted}`: `{last.get('status')}` ({rsn}){tight_note} |\n"
            else:
                md += f"| `{d}` | `{coh}` | `UNAVAILABLE` | No `{x_adopted}` observation{tight_note} |\n"
    if page2_known_diag:
        md += "\n## Page 2 — Unranked KNOWN Per-Deck Best Setting Diagnostic\n\n"
        md += "| Engine | Deck | Best Passing Slot | Best Wall (s) | Default Status |\n"
        md += "| :--- | :--- | :---: | :---: | :---: |\n"
        for item in page2_known_diag:
            bw = f"{item['best_wall_s']:.2f}" if isinstance(item.get("best_wall_s"), (int, float)) else "N/A"
            md += f"| `{item['engine_id']}` | `{item['deck_id']}` | `{item.get('best_slot') or 'NONE'}` | {bw} | `{item.get('default_status') or 'N/A'}` |\n"
    if page2_tmax:
        md += "\n## Page 2 — Unranked M× TMAX Anchor Diagnostic\n\n"
        for item in page2_tmax:
            md += f"- `{item['deck_id']}` (triggered by `{item['triggered_by']}`, `{item['tmax_multiplier']}× TMAX`): `{item['status']}` (`wall_s={item['wall_s']}`)\n"
    return md


class V02Runner:
    """Host-side v0.2 multi-engine 8-vCPU orchestrator with full resume, schema compliance & Step-0 FD oracle."""

    def __init__(self, manifest, *, inputs_dir, output_dir, run_id, instance_id,
                 manifest_path=None, instance_type="c8a.2xlarge", boot_id=None,
                 deadline_epoch=None, budget_s=28800, runtime="podman",
                 exec_wrapper_path=None, allow_unwrapped_dev=False,
                 specs=None, slots_by_engine=None, slot_metadata=None,
                 anchor_setting="klu-1e-4", memory_limit="12g", cpuset="0-7",
                 enforce_swap_zero=True, verify_inputs=True, resume=False,
                 s3_prefix=None, ref_state_path=None, ref_only=False, preflight_mode=False,
                 calibrate_fn=None, run_container_fn=None, upload_fn=None):
        if exec_wrapper_path is None and not allow_unwrapped_dev:
            raise ValueError("--exec-wrapper is required for scored v0.2 runs (pass allow_unwrapped_dev=True for dev only)")
        self.m = manifest
        self.manifest_path = Path(manifest_path).resolve() if manifest_path else None
        self.root = Path(inputs_dir).resolve()
        self.out = Path(output_dir).resolve() / run_id
        self.out.mkdir(parents=True, exist_ok=True)
        self.run_id = run_id
        self.instance_id = instance_id
        self.instance_type = instance_type
        self.boot_id = boot_id or hr.read_boot_id()
        self.runtime = runtime
        self.exec_wrapper_path = Path(exec_wrapper_path).resolve() if exec_wrapper_path else None
        self.memory_limit = memory_limit
        self.cpuset = cpuset
        self.enforce_swap_zero = enforce_swap_zero
        self.verify_inputs = verify_inputs
        self.resume = resume
        self.s3_prefix = s3_prefix
        self.ref_state_path = Path(ref_state_path).resolve() if ref_state_path else None
        self.ref_only = bool(ref_only)
        self.preflight_mode = bool(preflight_mode)
        self.anchor_setting = anchor_setting
        self.manifest_sha256 = (
            fetch.sha256(self.manifest_path) if self.manifest_path and self.manifest_path.is_file()
            else hashlib.sha256(json.dumps(manifest, sort_keys=True).encode()).hexdigest()
        )
        self.ref_basis_sha256 = compute_ref_basis_sha256(manifest)
        now_wall = time.time()
        rem = budget_s if deadline_epoch is None else min(budget_s, deadline_epoch - now_wall)
        self.end = time.monotonic() + rem

        self.specs = {}
        self.dockerfile_sha256 = {}
        self.startup_overhead_s = {}
        for eng, spec in (specs or {}).items():
            img_digest = spec.image_digest
            if img_digest is None and (run_container_fn is None or run_container_fn is hr.run_container_once):
                img_digest = hr.resolve_image_digest(runtime, spec.image_ref)
                if not img_digest and not allow_unwrapped_dev:
                    raise RuntimeError(f"failed to resolve immutable image digest for {eng}: {spec.image_ref}")
            self.specs[eng] = hr.AdapterSpec(
                engine_id=spec.engine_id, adapter_version=spec.adapter_version,
                license_engine=spec.license_engine, model_backend=spec.model_backend,
                supports_threads=spec.supports_threads, supports_pdks=spec.supports_pdks,
                directory=spec.directory, image_ref=spec.image_ref, image_digest=img_digest,
            )
            dfp = Path(spec.directory) / "Dockerfile"
            self.dockerfile_sha256[eng] = fetch.sha256(dfp) if dfp.is_file() else None

        self.slots_by_engine = {
            eng: list((slots_by_engine or DEFAULT_SLOTS_V02).get(eng, [default_slot_for(eng)]))
            for eng in self.specs
        }
        self.default_slots = {eng: default_slot_for(eng) for eng in self.specs}
        for eng, sl in self.slots_by_engine.items():
            if not (1 <= len(sl) <= 4):
                raise ValueError(f"{eng}: K slot count must be in 1..4 (got {len(sl)})")
            if not all(isinstance(x, str) and x.strip() for x in sl) or len(set(sl)) != len(sl):
                raise ValueError(f"{eng}: slots must be unique non-empty strings")
        self.slot_metadata = dict(slot_metadata or {})
        norm_slot_meta = {
            (f"{k[0]}:{k[1]}" if isinstance(k, tuple) else str(k)): v
            for k, v in self.slot_metadata.items()
        }
        self.slots_sha256 = hashlib.sha256(
            json.dumps(
                {
                    "slots_by_engine": self.slots_by_engine,
                    "default_slots": self.default_slots,
                    "slot_metadata": norm_slot_meta,
                },
                sort_keys=True,
            ).encode()
        ).hexdigest()
        self.selection_origin = (
            "author-selected (local KNOWN, no external RFC; open PR window)"
            if slots_by_engine is not None
            else "aws-stage1-k4 (in-campaign allowlist)"
        )
        self.calibrate_fn = calibrate_fn
        self.run_container_fn = run_container_fn or hr.run_container_once
        self.upload_fn = upload_fn or _upload_s3

        self.baseline_calib = None
        self.step0_quarantined = {}      # (engine_id, slot, deck_id) -> reason
        self.engine_highz_failed = {}    # (engine_id, slot) -> reason
        self.fd_oracle_disputed = set()  # passive families whose anchor FD oracle failed
        self.refs = {}                   # deck_id -> (plot_a, ref_info)
        self.anchor_walls_8t = {}        # deck_id -> float
        self.admissions = {}             # deck_id -> SMOKE|TIMED_CORE|GATE_ONLY|INELIGIBLE
        self.disputed_decks = set()
        self.selections = {}             # engine_id -> selection dict
        self.stage1_status = {}          # (engine_id, slot, deck_id) -> status
        self.completed_blocks = {}       # (deck_id, engine_id, attempt) -> {"pair_id": ..., "outcome": ...}
        self.active_pair_ids = {}        # (deck_id, engine_id, attempt) -> pair_id (persisted BEFORE block starts!)
        self.done_keys = {}              # resume_key_multi_engine(row) + (attempt, role) -> row
        self.rows = []
        self.page2_tmax_diag = []
        self.page2_xyce_tight_diag = {}  # deck_id -> Page-2 untimed tight-tol Xyce tie-breaker / UNSEEN Dual-Oracle dict
        self._deck_cohorts = {}
        self._deck_tmax_s = {}
        self._deck_tracks = {}
        self._deck_categories = {}
        self._deck_oracle_status = {}

        if self.resume:
            self._load_resume_state()

    def _state_path(self):
        return self.out / "v02_state.json"

    def _ref_state_out_path(self):
        return self.out / "ref_state.json.gz"

    def _save_ref_state(self):
        """Export shared Reference VM state (plot_a, ref_info, admissions, anchor_walls_8t, disputed_decks)."""
        blob = {
            "schema_version": "oss-spice-bench.ref-state/2",
            "manifest_sha256": self.manifest_sha256,
            "ref_basis_sha256": self.ref_basis_sha256,
            "anchor_setting": self.anchor_setting,
            "anchor_dockerfile_sha256": self.dockerfile_sha256.get(ANCHOR_ENGINE),
            "admissions": self.admissions,
            "anchor_walls_8t": self.anchor_walls_8t,
            "disputed_decks": sorted(self.disputed_decks),
            "fd_oracle_disputed": sorted(self.fd_oracle_disputed),
            "refs": {
                did: {"plot_a": _encode_plot(plot_a), "info": info}
                for did, (plot_a, info) in self.refs.items()
            },
        }
        target = self._ref_state_out_path()
        tmp = target.with_suffix(".part")
        with gzip.open(tmp, "wt", encoding="utf-8") as gz:
            json.dump(blob, gz, allow_nan=False, sort_keys=True)
        tmp.replace(target)
        self.upload_fn(target, self.s3_prefix)

    def _load_ref_state(self, path, *, expected_deck_ids=None):
        p = Path(path)
        if not p.is_file():
            return False
        raw = p.read_bytes()
        if raw[:2] == b"\x1f\x8b":
            blob = json.loads(gzip.decompress(raw).decode("utf-8"))
        else:
            blob = json.loads(raw.decode("utf-8"))
        if blob.get("schema_version") != "oss-spice-bench.ref-state/2":
            raise ValueError("--ref-state invalid schema_version")
        blob_basis = blob.get("ref_basis_sha256")
        if not isinstance(blob_basis, str) or not blob_basis:
            raise ValueError("--ref-state missing ref_basis_sha256")
        if blob_basis != self.ref_basis_sha256:
            raise ValueError("--ref-state ref_basis_sha256 mismatch")
        if blob.get("anchor_setting") != self.anchor_setting:
            raise ValueError(
                f"--ref-state anchor_setting mismatch: {blob.get('anchor_setting')!r} != {self.anchor_setting!r}"
            )
        cur_anchor_df = self.dockerfile_sha256.get(ANCHOR_ENGINE)
        blob_anchor_df = blob.get("anchor_dockerfile_sha256")
        if not isinstance(blob_anchor_df, str) or not blob_anchor_df:
            raise ValueError("--ref-state missing anchor_dockerfile_sha256")
        if blob_anchor_df != cur_anchor_df:
            raise ValueError("--ref-state anchor_dockerfile_sha256 mismatch")
        adms = blob.get("admissions") or {}
        walls = blob.get("anchor_walls_8t") or {}
        refs_blob = blob.get("refs") or {}
        deck_by_id = {
            d["id"]: d
            for d in (
                (self.m.get("cohorts") or {}).get("cohort_a_known", [])
                + (self.m.get("cohorts") or {}).get("cohort_b_unseen", [])
            )
            if isinstance(d, dict) and "id" in d
        }
        decoded_refs = {}
        for did, ref_entry in refs_blob.items():
            if not isinstance(ref_entry, dict) or not isinstance(ref_entry.get("plot_a"), dict):
                raise ValueError(f"--ref-state invalid plot_a entry for deck {did!r}")
            if not isinstance(ref_entry.get("info"), dict):
                raise ValueError(f"--ref-state invalid info entry for deck {did!r}")
            plot_a = _decode_plot(ref_entry["plot_a"])
            d_meta = deck_by_id.get(did) or {}
            rec = d_meta.get("recipe") or {}
            is_dc = (rec.get("analysis") == "dc") or bool((rec.get("score") or {}).get("dc"))
            try:
                verify._valid(plot_a)
                if not is_dc:
                    if "time" not in plot_a:
                        raise ValueError("missing time axis")
                    verify._times(plot_a)
                if len(plot_a) < 2:
                    raise ValueError("missing signal vectors")
            except (ValueError, KeyError, TypeError) as exc:
                raise ValueError(f"--ref-state invalid or empty waveform in plot_a for deck {did!r}: {exc}") from exc
            decoded_refs[did] = (plot_a, ref_entry["info"])
        if expected_deck_ids is not None:
            for did in expected_deck_ids:
                if did not in adms:
                    raise ValueError(f"--ref-state missing admission for deck {did!r}")
                if adms[did] in ("TIMED_CORE", "GATE_ONLY"):
                    w = walls.get(did)
                    if not (isinstance(w, (int, float)) and math.isfinite(w) and w > 0):
                        raise ValueError(f"--ref-state missing valid anchor_walls_8t for deck {did!r}")
                    if did not in decoded_refs:
                        raise ValueError(f"--ref-state missing plot_a for active deck {did!r}")
        self.admissions.update(adms)
        self.anchor_walls_8t.update(walls)
        self.disputed_decks.update(blob.get("disputed_decks") or [])
        self.fd_oracle_disputed.update(blob.get("fd_oracle_disputed") or [])
        # Never allow imported admissions to resurrect a deck marked DISPUTED_REF on this VM!
        for did in self.disputed_decks:
            self.admissions[did] = "INELIGIBLE"
        self.refs.update(decoded_refs)
        return True

    def _save_state(self, decks=None):
        if decks:
            for d in decks:
                self._deck_cohorts.setdefault(d["id"], d["cohort"])
                self._deck_tracks.setdefault(d["id"], d.get("track", "core"))
                if d.get("category"):
                    self._deck_categories.setdefault(d["id"], d["category"])
                if d.get("oracle_status"):
                    self._deck_oracle_status.setdefault(d["id"], d["oracle_status"])
                if d.get("recipe", {}).get("tmax_s") is not None:
                    self._deck_tmax_s.setdefault(d["id"], d["recipe"]["tmax_s"])
        data = {
            "run_id": self.run_id,
            "manifest_sha256": self.manifest_sha256,
            "ref_basis_sha256": self.ref_basis_sha256,
            "instance_id": self.instance_id,
            "boot_id": self.boot_id,
            "admissions": self.admissions,
            "anchor_walls_8t": self.anchor_walls_8t,
            "disputed_decks": sorted(self.disputed_decks),
            "fd_oracle_disputed": sorted(self.fd_oracle_disputed),
            "selections": self.selections,
            "slots_by_engine": self.slots_by_engine,
            "default_slots": self.default_slots,
            "slots_sha256": self.slots_sha256,
            "selection_origin": self.selection_origin,
            "stage1_status": {f"{e}|{s}|{d}": v for (e, s, d), v in self.stage1_status.items()},
            "step0_quarantined": {f"{e}|{s}|{d}": v for (e, s, d), v in self.step0_quarantined.items()},
            "engine_highz_failed": {f"{e}|{s}": v for (e, s), v in self.engine_highz_failed.items()},
            "completed_blocks": {f"{d}|{e}|{a}": v for (d, e, a), v in self.completed_blocks.items()},
            "active_pair_ids": {f"{d}|{e}|{a}": v for (d, e, a), v in self.active_pair_ids.items()},
            "slot_metadata": {f"{k[0]}:{k[1]}" if isinstance(k, tuple) else str(k): v for k, v in self.slot_metadata.items()},
            "page2_tmax_diag": self.page2_tmax_diag,
            "page2_xyce_tight_diag": self.page2_xyce_tight_diag,
            "deck_cohorts": dict(self._deck_cohorts),
            "deck_tmax_s": dict(self._deck_tmax_s),
            "deck_tracks": dict(self._deck_tracks),
            "deck_categories": dict(self._deck_categories),
            "deck_oracle_status": dict(self._deck_oracle_status),
        }
        p = self._state_path()
        tmp = p.with_suffix(".part")
        tmp.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n")
        tmp.replace(p)
        self.upload_fn(p, self.s3_prefix)

    def _load_resume_state(self):
        st_path = self._state_path()
        existing_row_files = sorted(self.out.glob("s*.json"))
        if existing_row_files and not st_path.is_file():
            raise ValueError("v02 resume requires v02_state.json when existing row files are present")
        if st_path.is_file():
            data = json.loads(st_path.read_bytes())
            if data.get("run_id") != self.run_id or data.get("manifest_sha256") != self.manifest_sha256:
                raise ValueError("v02 resume state manifest/run_id mismatch")
            if data.get("slots_sha256") != self.slots_sha256:
                raise ValueError("v02 resume state slots_sha256 missing or mismatch")
            self.admissions.update(data.get("admissions") or {})
            self.anchor_walls_8t.update(data.get("anchor_walls_8t") or {})
            self.disputed_decks.update(data.get("disputed_decks") or [])
            self.fd_oracle_disputed.update(data.get("fd_oracle_disputed") or [])
            self.selections.update(data.get("selections") or {})
            for k, v in (data.get("stage1_status") or {}).items():
                e, s, d = k.split("|", 2)
                self.stage1_status[(e, s, d)] = v
            for k, v in (data.get("step0_quarantined") or {}).items():
                e, s, d = k.split("|", 2)
                self.step0_quarantined[(e, s, d)] = v
            for k, v in (data.get("engine_highz_failed") or {}).items():
                e, s = k.split("|", 1)
                self.engine_highz_failed[(e, s)] = v
            for k, v in (data.get("completed_blocks") or {}).items():
                d, e, a = k.rsplit("|", 2)
                self.completed_blocks[(d, e, int(a))] = v
            for k, v in (data.get("active_pair_ids") or {}).items():
                d, e, a = k.rsplit("|", 2)
                self.active_pair_ids[(d, e, int(a))] = v
            self.page2_tmax_diag.extend(data.get("page2_tmax_diag") or [])
            self.page2_xyce_tight_diag.update(data.get("page2_xyce_tight_diag") or {})
            self._deck_cohorts.update(data.get("deck_cohorts") or {})
            self._deck_tmax_s.update(data.get("deck_tmax_s") or {})
            self._deck_tracks.update(data.get("deck_tracks") or {})
            self._deck_categories.update(data.get("deck_categories") or {})
            self._deck_oracle_status.update(data.get("deck_oracle_status") or {})

        # Auto-load persisted ref_state.json.gz on resume so self.refs is always populated!
        if self._ref_state_out_path().is_file():
            self._load_ref_state(self._ref_state_out_path())

        for path in sorted(self.out.glob("s*.json")):
            r = json.loads(path.read_bytes())
            if r.get("run_id") != self.run_id or r.get("manifest_sha256") != self.manifest_sha256:
                raise ValueError(f"stale row in resume dir: {path.name}")
            # 3-VM S3 resume protection: drop orphaned partial Stage-2 rows superseded by a completed_blocks pair_id!
            if r.get("stage") == 2 and r.get("engine_id") != ANCHOR_ENGINE and r.get("role") == "global_qualified":
                comp = self.completed_blocks.get((r["deck_id"], r["engine_id"], r.get("attempt", 1)))
                if comp and comp.get("pair_id") and r.get("pair_id") != comp["pair_id"]:
                    continue
            self.rows.append(r)
            rk = hr.resume_key_multi_engine(r) + (r.get("attempt", 1), r.get("role"))
            self.done_keys[rk] = r

    def remaining_s(self):
        return self.end - time.monotonic()

    def guard(self, needed_s, upload_margin_s=120):
        if self.remaining_s() < needed_s + upload_margin_s:
            raise V02Deadline(f"insufficient budget: need {needed_s + upload_margin_s}s, left {self.remaining_s():.1f}s")

    def _calib(self):
        if self.calibrate_fn is None:
            return None
        return self.calibrate_fn()

    def _engine_threads(self, eng):
        return min(8, max(self.specs[eng].supports_threads))

    def _invoke(self, eng, deck_text, *, setting="default", timeout_s=600,
                subcommand="sim", scale_m=None):
        """Invoke container with 1 automatic retry on transient INFRA_INVALID; raises V02InfraError if persistent."""
        spec = self.specs[eng]
        thr = self._engine_threads(eng)
        ov = self.startup_overhead_s.get(eng)
        last_res, last_plot, started = None, None, None
        for try_idx in (1, 2):
            started = datetime.now(timezone.utc).isoformat()
            with tempfile.TemporaryDirectory(dir=self.out) as tmp:
                dp = Path(tmp) / "deck.sp"
                dp.write_text(deck_text)
                res, plot = self.run_container_fn(
                    spec, dp, threads=thr, setting=setting, timeout_s=timeout_s,
                    pdk_dir=self.root, runtime=self.runtime, memory_limit=self.memory_limit,
                    work_parent=self.out, read_raw_fn=verify.read_raw,
                    enforce_swap_zero=self.enforce_swap_zero, cpuset=self.cpuset,
                    exec_wrapper_path=self.exec_wrapper_path, startup_overhead_s=ov,
                    subcommand=subcommand, scale_m=scale_m,
                )
            last_res, last_plot = res, plot
            if res.get("status") != "INFRA_INVALID":
                return res, plot, started
            if try_idx == 1:
                self.guard(timeout_s)
        raise V02InfraError(f"persistent INFRA_INVALID for {eng}/{setting}: {last_res.get('reason')}")

    def _emit_row(self, deck, eng, *, stage, role, setting, repeat, block, order,
                  res, status, reason, started_at=None, accuracy=None, pair_id=None,
                  timing_status=None, calib_probes=None, attempt=1, ref_info=None,
                  hard_flags=None, diag_warns=None, persist=True):
        spec = self.specs[eng]
        sim_name = "ngspice" if eng == ANCHOR_ENGINE else eng
        peak_b = res.get("peak_rss_bytes") if res else None
        probes_list = list(calib_probes or [])
        c_before = probes_list[0] if probes_list else None
        c_after = probes_list[-1] if probes_list else None
        row = {
            "schema_version": "bench.result/2",
            "run_id": self.run_id,
            "manifest_sha256": self.manifest_sha256,
            "deck_id": deck["id"],
            "deck_sha256": deck["hash"],
            "license": deck["spdx_license"],
            "cohort": deck["cohort"],
            "simulator": sim_name,
            "engine_id": eng,
            "adapter_version": spec.adapter_version,
            "image_digest": spec.image_digest,
            "version": spec.adapter_version,
            "binary_sha256": None,
            "dockerfile_sha256": self.dockerfile_sha256.get(eng),
            "osdi_sha256": None,
            "argv": [eng, "--setting", setting, "--threads", str(self._engine_threads(eng))],
            "solver": setting if eng == ANCHOR_ENGINE else eng,
            "campaign_mode": "V02_8VCPU_PAIRED",
            "pair_id": pair_id,
            "determinism_0ulp": None,
            "threads": self._engine_threads(eng),
            "stage": stage,
            "role": role,
            "setting": setting,
            "repeat": repeat,
            "block": block,
            "order": order,
            "attempt": attempt,
            "solve_s": None,
            "wall_s": res.get("wall_s") if res else None,
            "outer_wall_s": res.get("outer_wall_s") if res else None,
            "cpu_s": res.get("cpu_s") if res else None,
            "effective_cores": res.get("effective_cores") if res else None,
            "peak_rss_bytes": peak_b,
            "memory_peak_bytes": peak_b,
            "maxrss_bytes": peak_b,
            "steal_pct": res.get("steal_pct") if res else None,
            "exit_code": res.get("exit_code") if res else None,
            "timed_out": bool(res.get("timed_out", False)) if res else False,
            "exec_wrapper_used": self.exec_wrapper_path is not None,
            "status": status,
            "timing_status": timing_status,
            "reason": reason,
            "accuracy": accuracy or {},
            "reference": dict(ref_info or {}),
            "parity_status": "QUARANTINED" if status == "QUARANTINED_STEP0" else "PASS",
            "noise_flags": list(hard_flags or []),
            "diagnostic_warns": list(diag_warns or []),
            "calib_before": c_before,
            "calib_after": c_after,
            "calib_probes": probes_list,
            "started_at": started_at or datetime.now(timezone.utc).isoformat(),
            "instance": {
                "id": self.instance_id,
                "type": self.instance_type,
                "boot_id": self.boot_id,
                "baseline": self.baseline_calib,
            },
        }
        if sim_name == "ngspice":
            row["source_sha256"] = self.m.get("simulators", {}).get("ngspice-47", {}).get("sha256")
        if sim_name == "zams":
            # Never store builder script hash as compiled OSDI binary hash; leave None unless binary hash resolved.
            row["osdi_sha256"] = None
        self.rows.append(row)
        rk = hr.resume_key_multi_engine(row) + (attempt, role)
        self.done_keys[rk] = row
        if persist:
            self._persist_row(row)
        return row

    def _row_filename(self, row):
        parts = [
            f"s{row['stage']}", row["deck_id"], row["engine_id"], row["setting"],
            row["role"], f"r{row['repeat']}", f"a{row['attempt']}", row.get("pair_id") or "nopair",
        ]
        return "-".join(str(p).replace("/", "_") for p in parts) + ".json"

    def _persist_row(self, row):
        target = self.out / self._row_filename(row)
        tmp = target.with_suffix(".part")
        tmp.write_text(json.dumps(row, allow_nan=False, sort_keys=True) + "\n")
        tmp.replace(target)
        self.upload_fn(target, self.s3_prefix)

    def _compute_anchor_resistor_fd_oracles(self, passives, pdk_mount="/pdk/sky130A"):
        """Compute signed DC central FD dI/dV (h=1 mV & 0.5 mV) on anchor; mark disputed on any failure."""
        oracles = {}
        for fam, params in passives.items():
            if not _is_nonlinear_res_fd_family(fam):
                continue
            pts = {}
            for tag, vb in (("p1", 1.001), ("m1", 0.999), ("p05", 1.0005), ("m05", 0.9995)):
                self.guard(60)
                res, plot, _ = self._invoke(
                    ANCHOR_ENGINE, _resistor_fd_dc_deck(fam, params, vb, pdk_mount),
                    setting="default", timeout_s=60, subcommand="op",
                )
                if res.get("status") is not None or not plot or "i(vx)" not in plot:
                    pts = None
                    break
                # Supply current i(vx) has opposite sign to resistor current -> negate for positive G
                pts[tag] = -float(plot["i(vx)"][0].real)
            if pts is None:
                self.fd_oracle_disputed.add(fam)
                oracles[fam] = None
                continue
            g_1 = (pts["p1"] - pts["m1"]) / 0.002
            g_05 = (pts["p05"] - pts["m05"]) / 0.001
            if not (math.isfinite(g_1) and math.isfinite(g_05) and g_05 > 0
                    and abs(g_1 - g_05) <= 0.001 * max(abs(g_05), 1e-18)):
                self.fd_oracle_disputed.add(fam)
                oracles[fam] = None
                continue
            oracles[fam] = pts
        return oracles

    def run_step0_per_engine(self, decks):
        """Per-(engine, slot) Step-0 parity + High-Z Charge-Hold Canary + signed DC central-FD dI/dV oracle."""
        pdk_mount = "/pdk/sky130A"
        passives = self.m.get("passives", {})
        benches = verify.parity_benches(passives)

        # 1. Anchor Step-0 measurements, High-Z Canary & signed DC central-FD resistor oracles
        self.guard(60)
        res_hz_a, plot_hz_a, _ = self._invoke(ANCHOR_ENGINE, v2.highz_charge_hold_deck(), setting="default", timeout_s=60)
        if res_hz_a.get("status") is not None or not plot_hz_a or v2.evaluate_highz_canary(plot_hz_a)["status"] != "PASS":
            raise RuntimeError("frozen anchor failed High-Z Charge-Hold Canary")

        anchor_meas = {}
        for key, txt in benches.items():
            self.guard(120)
            sub = "dc" if ".dc " in txt else ("op" if ".op\n" in txt else "ac")
            res, plot, _ = self._invoke(ANCHOR_ENGINE, txt.replace("$PDK_ROOT/$PDK", pdk_mount),
                                        setting="default", timeout_s=120, subcommand=sub)
            if res.get("status") is None and plot:
                anchor_meas[key] = verify.parity_values(key[1], plot)
        if len(anchor_meas) != len(benches):
            raise RuntimeError(f"anchor Step-0 incomplete: {len(anchor_meas)}/{len(benches)}")

        fd_oracles = self._compute_anchor_resistor_fd_oracles(passives, pdk_mount)

        # 2. Per-(engine, slot) High-Z Canary + Step-0 parity (EVERY candidate slot checked!)
        deck_families = {d["id"]: fetch.passive_families(d["text"]) for d in decks}
        # If anchor FD oracle failed/diverged for any nonlinear resistor family, mark affected decks DISPUTED_REF globally
        for d in decks:
            bad_fd = sorted(self.fd_oracle_disputed & deck_families[d["id"]])
            if bad_fd and d["id"] not in self.disputed_decks:
                self.disputed_decks.add(d["id"])
                self.admissions[d["id"]] = "INELIGIBLE"
                self._emit_row(
                    d, ANCHOR_ENGINE, stage=0, role="reference", setting="default",
                    repeat=0, block=0, order=0, res=None, status="DISPUTED",
                    reason="anchor nonlinear resistor FD oracle failed/diverged: " + ", ".join(bad_fd),
                    ref_info={"status": "DISPUTED_REF", "families": bad_fd},
                )
        mos_fams = set(verify.STEP0_PARITY["mos"])
        deck_mos = {
            d["id"]: {mf for mf in mos_fams if f"sky130_fd_pr__{mf}" in d["text"]}
            for d in decks
        }

        for eng in self.specs:
            if eng == ANCHOR_ENGINE:
                continue
            extra_slots = ["reltol-3e-5"] if eng == "xyce" else []
            step0_slots = list(dict.fromkeys([*self.slots_by_engine[eng], self.default_slots[eng], *extra_slots]))
            for slot in step0_slots:
                self.guard(60)
                res_hz, plot_hz, _ = self._invoke(eng, v2.highz_charge_hold_deck(), setting=slot, timeout_s=60)
                hz_ev = (
                    v2.evaluate_highz_canary(plot_hz)
                    if (res_hz.get("status") is None and plot_hz)
                    else {"status": "FAIL", "reason": res_hz.get("reason") or "no plot"}
                )
                if hz_ev["status"] != "PASS":
                    reason = f"High-Z Charge-Hold Canary failed ({slot}): {hz_ev.get('reason')}"
                    self.engine_highz_failed[(eng, slot)] = reason
                    for d in decks:
                        self.step0_quarantined[(eng, slot, d["id"])] = reason
                    continue

                cand_meas = {}
                cand_ac_signed_re = {}
                for key, txt in benches.items():
                    self.guard(120)
                    sub = "dc" if ".dc " in txt else ("op" if ".op\n" in txt else "ac")
                    # Non-transient Step-0 benches use 'default' for Zams (presets are transient-only),
                    # while Xyce MPI ranks (-np 1/4/8) run at the slot itself!
                    run_slot = "default" if (eng == "zams" and sub != "sim") else slot
                    res, plot, _ = self._invoke(eng, txt.replace("$PDK_ROOT/$PDK", pdk_mount),
                                                setting=run_slot, timeout_s=120, subcommand=sub)
                    if res.get("status") is None and plot:
                        try:
                            cand_meas[key] = verify.parity_values(key[1], plot)
                            if key[1] == "ac" and key[0] in fd_oracles and "i(vx)" in plot:
                                cand_ac_signed_re[key[0]] = -float(plot["i(vx)"][0].real)
                        except Exception:
                            pass

                # Standard parity for non-FD families + signed DC central-FD oracle for nonlinear resistors
                bad_fams = set(verify.evaluate_parity(anchor_meas, cand_meas, passives))
                for fam, pts in fd_oracles.items():
                    # Never fall back to buggy ngspice .ac if anchor FD oracle failed (already marked DISPUTED_REF globally!)
                    if pts is None:
                        bad_fams.discard(fam)
                        continue
                    dc_ok = (fam, "dc") in cand_meas and (fam, "dc") in anchor_meas and verify._within(
                        abs(cand_meas[(fam, "dc")][0] - anchor_meas[(fam, "dc")][0]),
                        verify.STEP0_PARITY["resistance_relative"] * anchor_meas[(fam, "dc")][0],
                    )
                    if fam in cand_ac_signed_re:
                        fd_ev = v2.evaluate_resistor_fd_oracle(
                            pts["p1"], pts["m1"], pts["p05"], pts["m05"], cand_ac_signed_re[fam],
                        )
                        if fd_ev["status"] == "DISPUTED_REF":
                            bad_fams.discard(fam)
                            self.fd_oracle_disputed.add(fam)
                            for d in decks:
                                if fam in deck_families[d["id"]]:
                                    self.disputed_decks.add(d["id"])
                                    self.admissions[d["id"]] = "INELIGIBLE"
                        elif dc_ok and fd_ev["status"] == "PASS":
                            bad_fams.discard(fam)
                        else:
                            bad_fams.add(fam)
                    else:
                        bad_fams.add(fam)

                for d in decks:
                    used_mos = deck_mos[d["id"]] or mos_fams
                    bad_m = sorted(bad_fams & used_mos)
                    bad_p = sorted(bad_fams & deck_families[d["id"]])
                    if bad_m:
                        self.step0_quarantined[(eng, slot, d["id"])] = f"MOS Step-0 failed ({slot}): " + ", ".join(bad_m)
                    elif bad_p:
                        self.step0_quarantined[(eng, slot, d["id"])] = f"passive Step-0 failed ({slot}): " + ", ".join(bad_p)

    def run_references_and_admission(self, decks):
        """Stage-0 ngspice ref-a/ref-b + independent xyce/ohmic cross-check + 8T admission (with --ref-state reuse)."""
        if self.ref_state_path is not None:
            if not self.ref_state_path.is_file():
                raise FileNotFoundError(f"missing --ref-state file: {self.ref_state_path}")
            self._load_ref_state(self.ref_state_path, expected_deck_ids=[d["id"] for d in decks])
            self._save_ref_state()
            return

        for d in decks:
            if d["id"] in self.refs or d["id"] in self.disputed_decks or self.admissions.get(d["id"]) == "INELIGIBLE":
                continue
            opts = score_options_v02(d)
            sub = d["recipe"]["analysis"]
            scale_m = d["recipe"].get("scale_m")
            plots = {}
            for rmode in ("ref-a", "ref-b"):
                self.guard(REFERENCE_TIMEOUT_S)
                txt = build_deck_text_v02(d, self.root, ref_mode=rmode, include_scale_option=(scale_m is not None))
                res, plot, st_at = self._invoke(ANCHOR_ENGINE, txt, setting=rmode,
                                                timeout_s=REFERENCE_TIMEOUT_S, subcommand=sub)
                plots[rmode] = plot if res.get("status") is None else None
                if not plots[rmode]:
                    self._emit_row(
                        d, ANCHOR_ENGINE, stage=0, role="reference", setting=rmode,
                        repeat=0, block=0, order=0, res=res,
                        status=res.get("status") or "INCONCLUSIVE",
                        reason=f"reference unavailable ({rmode}): {res.get('reason') or 'missing plot'}",
                        started_at=st_at, ref_info={"status": "UNAVAILABLE"},
                    )

            if not plots["ref-a"] or not plots["ref-b"]:
                self.admissions[d["id"]] = "INELIGIBLE"
                continue

            # Independent multi-engine cross-check (ONLY xyce & ohmic; zams NEVER votes!)
            ind_refs = {}
            for voter in sorted(v2.INDEPENDENT_REF_VOTERS):
                v_slot = self.default_slots.get(voter, default_slot_for(voter)) if voter in self.specs else None
                if voter in self.specs and (voter, v_slot, d["id"]) not in self.step0_quarantined:
                    self.guard(REFERENCE_TIMEOUT_S)
                    txt_v = build_deck_text_v02(d, self.root, ref_mode="ref-a",
                                                include_scale_option=(scale_m is not None and voter != "xyce"))
                    res_v, plot_v, _ = self._invoke(voter, txt_v, setting=v_slot,
                                                    timeout_s=REFERENCE_TIMEOUT_S, subcommand=sub,
                                                    scale_m=scale_m if voter == "xyce" else None)
                    if res_v.get("status") is None and plot_v:
                        ind_refs[voter] = plot_v

            ref_info = v2.check_reference_v02(
                d["domain"], plots["ref-a"], plots["ref-b"],
                independent_refs=ind_refs or None, **opts,
            )
            if ref_info["status"] != "VALID":
                self.disputed_decks.add(d["id"])
                self.admissions[d["id"]] = "INELIGIBLE"
                self._emit_row(
                    d, ANCHOR_ENGINE, stage=0, role="reference", setting="ref-a",
                    repeat=0, block=0, order=0, res=None, status="DISPUTED",
                    reason=ref_info.get("reason") or "DISPUTED_REF", ref_info=ref_info,
                )
                continue

            # Anchor 8T admission at frozen anchor setting (honor scale_m identically to ref-a/ref-b!)
            self.guard(1850)
            txt_adm = build_deck_text_v02(d, self.root, include_scale_option=(scale_m is not None))
            res_a, plot_a, st_a = self._invoke(ANCHOR_ENGINE, txt_adm, setting=self.anchor_setting,
                                               timeout_s=1850, subcommand=sub)
            score_a = (
                v2.SCORERS_V02[d["domain"]](plots["ref-a"], plot_a, **opts)
                if (res_a.get("status") is None and plot_a) else {"status": "WRONG", "reason": res_a.get("reason")}
            )
            w8 = res_a.get("wall_s")
            if res_a.get("status") is not None or score_a["status"] != "PASS" or not (isinstance(w8, (int, float)) and w8 > 0):
                self.admissions[d["id"]] = "INELIGIBLE"
                self._emit_row(
                    d, ANCHOR_ENGINE, stage=1, role="stage1", setting=self.anchor_setting,
                    repeat=0, block=0, order=0, res=res_a, status=res_a.get("status") or score_a["status"],
                    reason=res_a.get("reason") or score_a.get("reason") or "anchor 8T admission failed",
                    started_at=st_a, accuracy=score_a, ref_info={**ref_info, "admission": "INELIGIBLE"},
                )
                continue

            adm = proto.admission_v02(w8)
            self.admissions[d["id"]] = adm
            self.anchor_walls_8t[d["id"]] = w8
            self.refs[d["id"]] = (plots["ref-a"], ref_info)
            self._emit_row(
                d, ANCHOR_ENGINE, stage=1, role="stage1", setting=self.anchor_setting,
                repeat=0, block=0, order=0, res=res_a, status="PASS", reason=None,
                started_at=st_a, accuracy=score_a, ref_info={**ref_info, "admission": adm},
            )
        self._save_ref_state()

    def _run_and_score_once(self, deck, eng, setting, *, timeout_s, tmax_mult=1.0):
        scale_m = deck["recipe"].get("scale_m")
        txt = (
            build_deck_text_v02(deck, self.root, tmax_multiplier=tmax_mult,
                                include_scale_option=(scale_m is not None and eng != "xyce"))
            if (tmax_mult != 1.0 or (scale_m is not None and eng != "xyce")) else deck["text"]
        )
        res, plot, started_at = self._invoke(
            eng, txt, setting=setting, timeout_s=timeout_s,
            subcommand=deck["recipe"]["analysis"],
            scale_m=scale_m if eng == "xyce" else None,
        )
        status = res.get("status")
        reason = res.get("reason")
        acc = {}
        if status is None:
            ref_plot, _ = self.refs[deck["id"]]
            acc = v2.SCORERS_V02[deck["domain"]](ref_plot, plot, **score_options_v02(deck))
            status = acc["status"]
            reason = acc.get("reason")
        return res, status, reason, acc, started_at

    def _gate_with_confirmation(self, deck, eng, setting, *, stage, role, timeout_s, allow_confirm=True):
        """Run Gate with symmetric early-stop confirmation, persisting BOTH initial and confirmation rows."""
        self.guard(timeout_s)
        res, status, reason, acc, st_at = self._run_and_score_once(deck, eng, setting, timeout_s=timeout_s)
        row1 = self._emit_row(
            deck, eng, stage=stage, role=role, setting=setting, repeat=0, block=0, order=0,
            res=res, status=status, reason=reason, started_at=st_at, accuracy=acc, attempt=1,
            ref_info=self.refs[deck["id"]][1],
        )
        if allow_confirm and proto.should_confirm_failure(status, res.get("wall_s"), res.get("steal_pct") or 0.0):
            self.guard(timeout_s)
            res2, status2, reason2, acc2, st_at2 = self._run_and_score_once(deck, eng, setting, timeout_s=timeout_s)
            final_st = "FLAKY" if status2 == "PASS" else status2
            final_rsn = f"non-deterministic: {status} then PASS" if status2 == "PASS" else reason2
            row2 = self._emit_row(
                deck, eng, stage=stage, role=role, setting=setting, repeat=0, block=0, order=0,
                res=res2, status=final_st, reason=final_rsn, started_at=st_at2, accuracy=acc2, attempt=2,
                ref_info=self.refs[deck["id"]][1],
            )
            return row2
        return row1

    def qualify_stage1(self, decks):
        """Stage-1 K=4 selection strictly on Timed KNOWN Core 8-vCPU decks (excludes Stress/Compat!)."""
        known_timed = [
            d for d in decks
            if d["cohort"] == "KNOWN" and d.get("track", "core") == "core"
            and self.admissions.get(d["id"]) == "TIMED_CORE"
        ]
        known_ids = [d["id"] for d in known_timed]
        for eng in self.specs:
            if eng == ANCHOR_ENGINE:
                self.selections[eng] = {"qualified": True, "status": "ANCHOR", "setting": self.anchor_setting}
                continue
            if eng in self.selections:
                continue  # Already frozen before resume!
            slots = self.slots_by_engine[eng]
            stage1_rows = []
            for s in slots:
                for d in known_timed:
                    rk1 = (d["id"], eng, s, self._engine_threads(eng), 1, None, 0, 1, "stage1")
                    rk2 = (d["id"], eng, s, self._engine_threads(eng), 1, None, 0, 2, "stage1")
                    if rk2 in self.done_keys:
                        row = self.done_keys[rk2]
                        stage1_rows.extend([self.done_keys[rk1], row] if rk1 in self.done_keys else [row])
                        self.stage1_status[(eng, s, d["id"])] = row["status"]
                        continue
                    if rk1 in self.done_keys:
                        row1 = self.done_keys[rk1]
                        stage1_rows.append(row1)
                        if proto.should_confirm_failure(row1["status"], row1.get("wall_s"), row1.get("steal_pct") or 0.0):
                            t_s = proto.timeouts_v02(self.anchor_walls_8t[d["id"]])["timeout_s"]
                            self.guard(t_s)
                            res2, status2, reason2, acc2, st_at2 = self._run_and_score_once(d, eng, s, timeout_s=t_s)
                            final_st = "FLAKY" if status2 == "PASS" else status2
                            final_rsn = f"non-deterministic: {row1['status']} then PASS" if status2 == "PASS" else reason2
                            row2 = self._emit_row(
                                d, eng, stage=1, role="stage1", setting=s, repeat=0, block=0, order=0,
                                res=res2, status=final_st, reason=final_rsn, started_at=st_at2, accuracy=acc2,
                                attempt=2, ref_info=self.refs[d["id"]][1],
                            )
                            stage1_rows.append(row2)
                            self.stage1_status[(eng, s, d["id"])] = row2["status"]
                        else:
                            self.stage1_status[(eng, s, d["id"])] = row1["status"]
                        continue
                    if (eng, s, d["id"]) in self.step0_quarantined:
                        row = self._emit_row(
                            d, eng, stage=1, role="stage1", setting=s, repeat=0, block=0, order=0,
                            res=None, status="QUARANTINED_STEP0", reason=self.step0_quarantined[(eng, s, d["id"])],
                            ref_info=self.refs[d["id"]][1],
                        )
                        stage1_rows.append(row)
                        self.stage1_status[(eng, s, d["id"])] = "QUARANTINED_STEP0"
                        continue
                    t_s = proto.timeouts_v02(self.anchor_walls_8t[d["id"]])["timeout_s"]
                    row = self._gate_with_confirmation(d, eng, s, stage=1, role="stage1", timeout_s=t_s)
                    # Collect both attempt 1 and attempt 2 if confirmation ran
                    if rk1 in self.done_keys and self.done_keys[rk1] is not row:
                        stage1_rows.append(self.done_keys[rk1])
                    stage1_rows.append(row)
                    self.stage1_status[(eng, s, d["id"])] = row["status"]
            self.selections[eng] = proto.select_global_config_v02(
                stage1_rows, known_ids, self.anchor_walls_8t, slots
            )
            self._save_state(decks)

    def _run_independent_default_gates(self, active_decks):
        """Run 1-shot untimed Default Gate strictly across Core decks whenever default != adopted/already-run."""
        contestants = [e for e in self.specs if e != ANCHOR_ENGINE]
        for d in active_decks:
            if d.get("track", "core") != "core":
                continue
            a8 = self.anchor_walls_8t[d["id"]]
            is_gate = self.admissions.get(d["id"]) == "GATE_ONLY"
            t_lim = proto.timeouts_v02(a8, gate_only=is_gate)["timeout_s"]
            for eng in contestants:
                def_slot = self.default_slots[eng]
                sel = self.selections.get(eng, {})
                adopted = sel["setting"] if sel.get("qualified") else def_slot
                # Skip when default IS the adopted slot (already covered by Stage-1 / Stage-2 / gate_only / coverage_only)
                if adopted == def_slot:
                    continue
                # Check Step-0 quarantine BEFORE reusing any prior row so new resume quarantine is never masked!
                if (eng, def_slot, d["id"]) in self.step0_quarantined:
                    if not any(
                        r["deck_id"] == d["id"] and r["engine_id"] == eng
                        and r["setting"] == def_slot and r["status"] == "QUARANTINED_STEP0"
                        for r in self.rows
                    ):
                        self._emit_row(
                            d, eng, stage=1, role="default_gate", setting=def_slot,
                            repeat=0, block=0, order=0, res=None, status="QUARANTINED_STEP0",
                            reason=self.step0_quarantined[(eng, def_slot, d["id"])],
                            ref_info=self.refs[d["id"]][1],
                        )
                    continue
                # Reuse any existing Stage-1 or Stage-2 or prior default_gate row for (deck, eng, def_slot)
                if any(
                    r["deck_id"] == d["id"] and r["engine_id"] == eng and r["setting"] == def_slot
                    for r in self.rows
                ):
                    continue
                self._gate_with_confirmation(
                    d, eng, def_slot, stage=1, role="default_gate", timeout_s=t_lim, allow_confirm=False,
                )

    def run_paired_stage2(self, decks):
        """Stage-2 Single-Row AB/BA/BA/AB (n=4 + 1 warmup) on Core decks + untimed Gate-only on GATE_ONLY & Stress/Compat."""
        timed_decks = [
            d for d in decks
            if self.admissions.get(d["id"]) == "TIMED_CORE" and d.get("track", "core") == "core"
        ]
        gate_only_decks = [
            d for d in decks
            if self.admissions.get(d["id"]) in ("TIMED_CORE", "GATE_ONLY")
            and (self.admissions.get(d["id"]) == "GATE_ONLY" or d.get("track", "core") == "stress_compat")
        ]
        contestants = [e for e in self.specs if e != ANCHOR_ENGINE]

        for d in timed_decks:
            a8 = self.anchor_walls_8t[d["id"]]
            t_info = proto.timeouts_v02(a8, gate_only=False)
            t_s, guard_s = t_info["timeout_s"], t_info["block_guard_s"]

            for eng in contestants:
                sel = self.selections.get(eng, {})
                qualified = bool(sel.get("qualified"))
                chosen = sel["setting"] if qualified else self.default_slots[eng]

                if (eng, chosen, d["id"]) in self.step0_quarantined:
                    rk_q = (d["id"], eng, chosen, self._engine_threads(eng), 2, None, 0, 1, "global_qualified" if qualified else "coverage_only")
                    if rk_q not in self.done_keys:
                        self._emit_row(
                            d, eng, stage=2, role="global_qualified" if qualified else "coverage_only",
                            setting=chosen, repeat=0, block=0, order=0, res=None,
                            status="QUARANTINED_STEP0", reason=self.step0_quarantined[(eng, chosen, d["id"])],
                            ref_info=self.refs[d["id"]][1],
                        )
                    continue

                # 8B (4/4 unanimous): decouple p_max >= 2 setting adoption from Stage-2 ABBA timing!
                # If p_max < 2, engine falls back to ENGINE_DEFAULT_SLOT (`chosen`), runs Gate on any
                # unmeasured KNOWN deck or UNSEEN deck, and STILL runs full paired ABBA on EVERY passing Timed Core deck.
                if d["cohort"] == "KNOWN":
                    if (eng, chosen, d["id"]) not in self.stage1_status:
                        rk_k1 = (d["id"], eng, chosen, self._engine_threads(eng), 1, None, 0, 1, "stage1")
                        rk_k2 = (d["id"], eng, chosen, self._engine_threads(eng), 1, None, 0, 2, "stage1")
                        if rk_k2 in self.done_keys:
                            kg_row = self.done_keys[rk_k2]
                        elif rk_k1 in self.done_keys:
                            kg1 = self.done_keys[rk_k1]
                            if proto.should_confirm_failure(kg1["status"], kg1.get("wall_s"), kg1.get("steal_pct") or 0.0):
                                self.guard(t_s)
                                res2, st2, rsn2, acc2, st_at2 = self._run_and_score_once(d, eng, chosen, timeout_s=t_s)
                                final_st = "FLAKY" if st2 == "PASS" else st2
                                final_rsn = f"non-deterministic: {kg1['status']} then PASS" if st2 == "PASS" else rsn2
                                kg_row = self._emit_row(
                                    d, eng, stage=1, role="stage1", setting=chosen, repeat=0, block=0, order=0,
                                    res=res2, status=final_st, reason=final_rsn, started_at=st_at2, accuracy=acc2,
                                    attempt=2, ref_info=self.refs[d["id"]][1],
                                )
                            else:
                                kg_row = kg1
                        else:
                            kg_row = self._gate_with_confirmation(d, eng, chosen, stage=1, role="stage1", timeout_s=t_s)
                        self.stage1_status[(eng, chosen, d["id"])] = kg_row["status"]
                    # NEVER resurrect a KNOWN deck that failed Stage-1 Gate!
                    if self.stage1_status.get((eng, chosen, d["id"])) != "PASS":
                        continue

                # On UNSEEN: run 1-shot independent Gate BEFORE entering ABBA (preserves deterministic CRASH/WRONG!)
                if d["cohort"] == "UNSEEN":
                    rk_ug1 = (d["id"], eng, chosen, self._engine_threads(eng), 1, None, 0, 1, "stage1")
                    rk_ug2 = (d["id"], eng, chosen, self._engine_threads(eng), 1, None, 0, 2, "stage1")
                    if rk_ug2 in self.done_keys:
                        ug_row = self.done_keys[rk_ug2]
                    elif rk_ug1 in self.done_keys:
                        ug1 = self.done_keys[rk_ug1]
                        if proto.should_confirm_failure(ug1["status"], ug1.get("wall_s"), ug1.get("steal_pct") or 0.0):
                            self.guard(t_s)
                            res2, st2, rsn2, acc2, st_at2 = self._run_and_score_once(d, eng, chosen, timeout_s=t_s)
                            final_st = "FLAKY" if st2 == "PASS" else st2
                            final_rsn = f"non-deterministic: {ug1['status']} then PASS" if st2 == "PASS" else rsn2
                            ug_row = self._emit_row(
                                d, eng, stage=1, role="stage1", setting=chosen, repeat=0, block=0, order=0,
                                res=res2, status=final_st, reason=final_rsn, started_at=st_at2, accuracy=acc2,
                                attempt=2, ref_info=self.refs[d["id"]][1],
                            )
                        else:
                            ug_row = ug1
                    else:
                        ug_row = self._gate_with_confirmation(d, eng, chosen, stage=1, role="stage1", timeout_s=t_s)
                    if ug_row["status"] != "PASS":
                        continue

                # Up to 2 attempts (initial + at most 1 automatic full-block retry on HARD NOISY)
                for attempt in (1, 2):
                    # Check any persisted Stage-2 rows for this (deck, eng, attempt) across ANY pair_id (supports fresh-VM resume!)
                    att_cont_all = [
                        r for r in self.rows
                        if r["deck_id"] == d["id"] and r["engine_id"] == eng and r["stage"] == 2
                        and r.get("attempt", 1) == attempt and r.get("role") == "global_qualified"
                    ]
                    att_pair_ids = {r.get("pair_id") for r in att_cont_all if r.get("pair_id")}
                    active_pid = self.active_pair_ids.get((d["id"], eng, attempt))
                    if active_pid:
                        att_pair_ids.add(active_pid)
                    comp_existing = self.completed_blocks.get((d["id"], eng, attempt))
                    if comp_existing and comp_existing.get("pair_id"):
                        att_pair_ids.add(comp_existing["pair_id"])
                    att_pair_all = [
                        r for r in self.rows
                        if r["deck_id"] == d["id"] and r["stage"] == 2
                        and r.get("attempt", 1) == attempt and r.get("pair_id") in att_pair_ids
                    ] if att_pair_ids else []

                    # 1. Any persisted non-PASS row (FLAKY, TIMEOUT, RESOURCE_LIMIT, CRASH, WRONG) is FINAL — NEVER rerun/overwrite!
                    non_pass_rows = [r for r in (*att_cont_all, *att_pair_all) if r["status"] != "PASS"]
                    if non_pass_rows:
                        if (d["id"], eng, attempt) not in self.completed_blocks or (d["id"], eng, attempt) in self.active_pair_ids:
                            fail_pid = next((r.get("pair_id") for r in non_pass_rows if r.get("pair_id")), None)
                            self.completed_blocks[(d["id"], eng, attempt)] = {"pair_id": fail_pid, "outcome": "ABORTED"}
                            self.active_pair_ids.pop((d["id"], eng, attempt), None)
                            self._save_state(decks)
                        break

                    # 2. Check finalized completed block (4 measured contestant + 4 measured anchor on same pair/VM/boot with OK or NOISY)
                    comp = self.completed_blocks.get((d["id"], eng, attempt))
                    meas_cont = [r for r in att_cont_all if r["repeat"] > 0]
                    ratio_chk, t_chk = _strict_paired_ratio(meas_cont, self.rows, d["id"]) if len(meas_cont) == 4 else (None, None)
                    if comp is not None or t_chk in ("OK", "NOISY"):
                        outcome = (comp or {}).get("outcome") or t_chk
                        if outcome == "NOISY" and attempt == 1:
                            continue
                        break

                    # 3. Any partial / unfinalized provisional rows from an interrupted crash are purged before clean whole-block rerun!
                    if att_cont_all or att_pair_all:
                        stale_ids = {id(r) for r in (*att_cont_all, *att_pair_all)}
                        for r_stale in (*att_cont_all, *att_pair_all):
                            (self.out / self._row_filename(r_stale)).unlink(missing_ok=True)
                            rk_s = hr.resume_key_multi_engine(r_stale) + (r_stale.get("attempt", 1), r_stale.get("role"))
                            self.done_keys.pop(rk_s, None)
                        self.rows = [r for r in self.rows if id(r) not in stale_ids]

                    sched = hr.pairwise_anchor_schedule(
                        d["id"], d["hash"], [eng], repeats=4,
                        run_id=f"{self.run_id}-a{attempt}", boot_id=self.boot_id, threads=8,
                    )[0]
                    pair_id = sched["pair_id"]

                    # guard_s already includes upload_margin_s=120 from timeouts_v02() -> pass upload_margin_s=0!
                    self.guard(guard_s, upload_margin_s=0)
                    self.active_pair_ids[(d["id"], eng, attempt)] = pair_id
                    self._save_state(decks)
                    probes = []
                    p0 = self._calib()
                    if p0 is not None:
                        probes.append(p0)

                    measured_anchor_rows = []
                    measured_cont_rows = []
                    aborted = False

                    for blk in sched["blocks"]:
                        rep = blk["repeat"]
                        for order_idx, run_eng in enumerate(blk["order"]):
                            run_setting = self.anchor_setting if run_eng == ANCHOR_ENGINE else chosen
                            res, st, rsn, acc, st_at = self._run_and_score_once(d, run_eng, run_setting, timeout_s=t_s)
                            if st != "PASS":
                                # Gate already passed -> any non-PASS (except TIMEOUT/RESOURCE_LIMIT) is FLAKY!
                                final_st = st if st in ("TIMEOUT", "RESOURCE_LIMIT") else "FLAKY"
                                self._emit_row(
                                    d, run_eng, stage=2, role="global_qualified", setting=run_setting,
                                    repeat=rep, block=blk["block"], order=order_idx, res=res,
                                    status=final_st, reason=rsn, started_at=st_at, accuracy=acc,
                                    pair_id=pair_id, timing_status="INVALID" if rep > 0 else None,
                                    calib_probes=probes, attempt=attempt, ref_info=self.refs[d["id"]][1],
                                )
                                self.completed_blocks[(d["id"], eng, attempt)] = {"pair_id": pair_id, "outcome": "ABORTED"}
                                self.active_pair_ids.pop((d["id"], eng, attempt), None)
                                self._save_state(decks)
                                aborted = True
                                break
                            # Persist EVERY completed run immediately so crash never loses completed runs!
                            row = self._emit_row(
                                d, run_eng, stage=2, role="global_qualified", setting=run_setting,
                                repeat=rep, block=blk["block"], order=order_idx, res=res,
                                status="PASS", reason=None, started_at=st_at, accuracy=acc,
                                pair_id=pair_id, timing_status="INVALID" if rep > 0 else None,
                                calib_probes=probes, attempt=attempt, ref_info=self.refs[d["id"]][1],
                            )
                            if rep > 0:
                                (measured_anchor_rows if run_eng == ANCHOR_ENGINE else measured_cont_rows).append(row)
                        p_after = self._calib()
                        if p_after is not None:
                            probes.append(p_after)
                        if aborted:
                            break

                    if aborted:
                        for r_part in (*measured_anchor_rows, *measured_cont_rows):
                            r_part["timing_status"] = "INVALID"
                            r_part["calib_probes"] = list(probes)
                            r_part["calib_after"] = probes[-1] if probes else None
                            self._persist_row(r_part)
                        self.completed_blocks[(d["id"], eng, attempt)] = {"pair_id": pair_id, "outcome": "ABORTED"}
                        self.active_pair_ids.pop((d["id"], eng, attempt), None)
                        self._save_state(decks)
                        break

                    # Evaluate block timing ONCE at block close (NEVER overwrites accuracy status; preserves None steal!)
                    a_walls = [r["wall_s"] for r in measured_anchor_rows]
                    c_walls = [r["wall_s"] for r in measured_cont_rows]
                    steals = [
                        None if (ra.get("steal_pct") is None or rc.get("steal_pct") is None)
                        else max(ra["steal_pct"], rc["steal_pct"])
                        for ra, rc in zip(measured_anchor_rows, measured_cont_rows)
                    ]
                    boots = [r["instance"]["boot_id"] for r in measured_cont_rows]
                    insts = [r["instance"]["id"] for r in measured_cont_rows]
                    ev = proto.evaluate_block_timing_v02(
                        a_walls, c_walls, steal_pcts=steals, boot_ids=boots, instance_ids=insts,
                        calib_probes=probes if self.baseline_calib is not None else None,
                        baseline_calib=self.baseline_calib,
                    )
                    for r_fin in (*measured_anchor_rows, *measured_cont_rows):
                        r_fin["timing_status"] = ev["timing_status"]
                        r_fin["noise_flags"] = ev["hard_flags"]
                        r_fin["diagnostic_warns"] = ev["diagnostic_warns"]
                        r_fin["calib_probes"] = list(probes)
                        r_fin["calib_after"] = probes[-1] if probes else None
                        self._persist_row(r_fin)
                    self.completed_blocks[(d["id"], eng, attempt)] = {"pair_id": pair_id, "outcome": ev["timing_status"]}
                    self.active_pair_ids.pop((d["id"], eng, attempt), None)
                    self._save_state(decks)

                    if ev["timing_status"] != "NOISY" or attempt == 2:
                        break

                # Page-2 M*TMAX unranked anchor diagnostic if winning slot relaxes TMAX
                meta = self.slot_metadata.get((eng, chosen)) or self.slot_metadata.get(f"{eng}:{chosen}") or {}
                mult = meta.get("tmax_relax_factor")
                if mult and mult > 1.0 and not any(
                    x["deck_id"] == d["id"] and x["triggered_by"] == f"{eng}:{chosen}" for x in self.page2_tmax_diag
                ):
                    self.guard(t_s)
                    res_m, st_m, rsn_m, _, _ = self._run_and_score_once(
                        d, ANCHOR_ENGINE, self.anchor_setting, timeout_s=t_s, tmax_mult=mult
                    )
                    self.page2_tmax_diag.append({
                        "deck_id": d["id"], "triggered_by": f"{eng}:{chosen}",
                        "tmax_multiplier": mult, "status": st_m, "wall_s": res_m.get("wall_s"), "reason": rsn_m,
                    })
                    self._save_state(decks)

        # Gate-only & Stress/Compat decks: run ONCE at frozen setting (or default fallback), 0 repeats, run last
        for d in gate_only_decks:
            a8 = self.anchor_walls_8t[d["id"]]
            is_gate_adm = self.admissions.get(d["id"]) == "GATE_ONLY"
            g_info = proto.timeouts_v02(a8, gate_only=is_gate_adm)
            t_gate = g_info["timeout_s"]
            guard_gate = math.ceil(a8) + t_gate + 120
            for eng in contestants:
                sel = self.selections.get(eng, {})
                qualified = bool(sel.get("qualified"))
                chosen = sel["setting"] if qualified else self.default_slots[eng]
                rk_g = (d["id"], eng, chosen, self._engine_threads(eng), 2, None, 0, 1, "gate_only")
                if rk_g in self.done_keys:
                    continue
                if (eng, chosen, d["id"]) in self.step0_quarantined:
                    self._emit_row(
                        d, eng, stage=2, role="gate_only", setting=chosen, repeat=0, block=0, order=0,
                        res=None, status="QUARANTINED_STEP0", reason=self.step0_quarantined[(eng, chosen, d["id"])],
                        ref_info=self.refs[d["id"]][1],
                    )
                    continue
                self.guard(guard_gate, upload_margin_s=0)
                res, st, rsn, acc, st_at = self._run_and_score_once(d, eng, chosen, timeout_s=t_gate)
                if st == "TIMEOUT":
                    rsn = f"TIMEOUT (limit {t_gate}s, {t_gate / a8:.1f}× anchor)"
                self._emit_row(
                    d, eng, stage=2, role="gate_only", setting=chosen, repeat=0, block=0, order=0,
                    res=res, status=st, reason=rsn, started_at=st_at, accuracy=acc,
                    ref_info=self.refs[d["id"]][1],
                )

        # Page-2 untimed tight-tolerance Xyce tie-breaker ONLY for decks where Xyce's adopted slot
        # scored waveform WRONG (zero effect on Page-1 score, selection, or dispute status).
        self._run_xyce_tight_tiebreakers(timed_decks + gate_only_decks)

        # Run independent untimed Default Gate (KNOWN + UNSEEN + GATE_ONLY) AFTER primary ABBA + gate_only
        # so slow untimed default runs never consume Pair-VM budget before scored ABBA measurements finish.
        self._run_independent_default_gates(timed_decks + gate_only_decks)

    def _run_xyce_tight_tiebreakers(self, active_decks):
        """Run 1 untimed tight-tol Xyce check (reltol=3e-5, tmax/2, np1):
        - UNIFORMLY on ALL active UNSEEN Core decks (zero selection bias -> DUAL_ORACLE_VERIFIED /
          ORACLE_DISPUTED / SINGLE_ORACLE_NGSPICE), AND
        - On any active KNOWN deck where Xyce's adopted slot scored waveform WRONG (-> TIGHT_XYCE_AGREES /
          TIGHT_XYCE_DISAGREES / TIGHT_CHECK_INCONCLUSIVE).
        Never emits into scored self.rows or alters Page-1 score/selection/dispute.
        """
        if "xyce" not in self.specs:
            return
        xsel = self.selections.get("xyce") or {}
        x_adopted = xsel["setting"] if xsel.get("qualified") else self.default_slots["xyce"]
        for d in active_decks:
            did = d["id"]
            if did in self.disputed_decks:
                continue
            is_unseen_core = (d.get("cohort") == "UNSEEN" and d.get("track", "core") == "core")
            if ("xyce", "reltol-3e-5", did) in self.step0_quarantined:
                if is_unseen_core or did in self.page2_xyce_tight_diag:
                    self.page2_xyce_tight_diag[did] = {
                        "verdict": "SINGLE_ORACLE_NGSPICE" if is_unseen_core else "TIGHT_CHECK_INCONCLUSIVE",
                        "setting": "reltol-3e-5",
                        "tmax_multiplier": 0.5,
                        "status": "QUARANTINED_STEP0",
                        "wall_s": None,
                        "reason": self.step0_quarantined[("xyce", "reltol-3e-5", did)],
                        "accuracy": {},
                    }
                    self._save_state()
                continue
            existing_td = self.page2_xyce_tight_diag.get(did)
            if isinstance(existing_td, dict) and existing_td.get("status") != "SKIPPED":
                continue
            if not is_unseen_core:
                if ("xyce", x_adopted, did) in self.step0_quarantined:
                    continue
                xr = [
                    r for r in self.rows
                    if r["deck_id"] == did and r["engine_id"] == "xyce" and r.get("setting") == x_adopted
                ]
                wrong_rows = [
                    r for r in xr
                    if r.get("status") == "WRONG" and isinstance(r.get("accuracy"), dict)
                    and r["accuracy"].get("status") == "WRONG"
                    and r["accuracy"].get("error_kind") != "STRUCTURAL"
                ]
                if not wrong_rows:
                    continue
            a8 = self.anchor_walls_8t[did]
            is_gate = self.admissions.get(did) == "GATE_ONLY"
            t_lim = min(1800, proto.timeouts_v02(a8, gate_only=is_gate)["timeout_s"])
            try:
                self.guard(t_lim)
                res, st, rsn, acc, _ = self._run_and_score_once(
                    d, "xyce", "reltol-3e-5", timeout_s=t_lim, tmax_mult=0.5,
                )
            except (V02Deadline, V02InfraError) as exc:
                self.page2_xyce_tight_diag[did] = {
                    "verdict": "SINGLE_ORACLE_NGSPICE" if is_unseen_core else "TIGHT_CHECK_INCONCLUSIVE",
                    "setting": "reltol-3e-5",
                    "tmax_multiplier": 0.5,
                    "status": "SKIPPED",
                    "wall_s": None,
                    "reason": str(exc) or "tight-tol diagnostic skipped",
                    "accuracy": {},
                }
                self._save_state()
                continue
            if st == "PASS":
                verdict = "DUAL_ORACLE_VERIFIED" if is_unseen_core else "TIGHT_XYCE_AGREES"
            elif (
                st == "WRONG"
                and isinstance(acc, dict)
                and acc.get("status") == "WRONG"
                and acc.get("error_kind") != "STRUCTURAL"
            ):
                verdict = "ORACLE_DISPUTED" if is_unseen_core else "TIGHT_XYCE_DISAGREES"
            else:
                verdict = "SINGLE_ORACLE_NGSPICE" if is_unseen_core else "TIGHT_CHECK_INCONCLUSIVE"
            self.page2_xyce_tight_diag[did] = {
                "verdict": verdict,
                "setting": "reltol-3e-5",
                "tmax_multiplier": 0.5,
                "status": st,
                "wall_s": res.get("wall_s"),
                "reason": rsn,
                "accuracy": acc,
            }
            self._save_state()

    def run(self):
        if self.verify_inputs:
            fetch.verify_staged(self.m, self.root, require_osdi=False)
        if self.enforce_swap_zero:
            hr.assert_swap_zero()
        if self.calibrate_fn is not None:
            probes = [self.calibrate_fn() for _ in range(5)]
            self.baseline_calib = {
                k: statistics.median(p[k] for p in probes)
                for k in proto.CALIB_NUMERIC_METRICS if k in probes[0]
            }
        # Calibrate per-engine container startup overhead when running real containers
        if self.run_container_fn is hr.run_container_once:
            for eng, spec in self.specs.items():
                if eng not in self.startup_overhead_s:
                    self.startup_overhead_s[eng] = hr.measure_container_startup_overhead(
                        self.runtime, spec, repeats=3
                    )

        decks = []
        for group, label in fetch.GROUPS.items():
            for d in self.m["cohorts"].get(group, []):
                text = build_deck_text_v02(d, self.root)
                decks.append(dict(d, cohort=label, text=text, hash=hashlib.sha256(text.encode()).hexdigest()))

        self.run_step0_per_engine(decks)
        self._save_state(decks)
        self.run_references_and_admission(decks)
        self._save_state(decks)

        if self.preflight_mode:
            pf = {
                "schema_version": "oss-spice-bench.preflight/2",
                "run_id": self.run_id,
                "manifest_sha256": self.manifest_sha256,
                "admissions": self.admissions,
                "anchor_walls_8t": self.anchor_walls_8t,
                "disputed_decks": sorted(self.disputed_decks),
                "ok": all(self.admissions.get(d["id"]) in ("TIMED_CORE", "GATE_ONLY") for d in decks),
            }
            pf_path = self.out / "preflight_ngspice.json"
            pf_path.write_text(json.dumps(pf, indent=2, sort_keys=True) + "\n")
            if not pf["ok"]:
                raise RuntimeError("v0.2 ngspice preflight failed: " + json.dumps(self.admissions, sort_keys=True))
            return self.rows

        if self.ref_only:
            done_path = self.out / "complete.done"
            done_path.write_text(self.manifest_sha256 + "\n")
            self.upload_fn(done_path, self.s3_prefix)
            return self.rows

        active = [d for d in decks if self.admissions.get(d["id"]) in ("TIMED_CORE", "GATE_ONLY")]
        self.qualify_stage1(active)
        self._save_state(decks)
        self.run_paired_stage2(active)
        self._save_state(decks)

        # Render Page-1 & Page-2 report + write complete.done marker
        state_data = json.loads(self._state_path().read_bytes())
        report_md = render_v02_report_from_rows(self.rows, state_data)
        rep_path = self.out / "report.md"
        rep_path.write_text(report_md)
        self.upload_fn(rep_path, self.s3_prefix)

        done_path = self.out / "complete.done"
        done_path.write_text(self.manifest_sha256 + "\n")
        self.upload_fn(done_path, self.s3_prefix)
        return self.rows


def build_known_per_deck_diag(local_known_selection):
    """Build flat Page-2 unranked KNOWN per-deck best setting rows from local_known_selection.json."""
    if not isinstance(local_known_selection, dict):
        return []
    engines_data = local_known_selection.get("engines") or {}
    out = []
    for eng in sorted(engines_data):
        edata = engines_data[eng] or {}
        def_slot = edata.get("default_slot") or default_slot_for(eng)
        rows = edata.get("stage1_rows") or []
        by_deck = {}
        for r in rows:
            did = r.get("deck_id")
            if did:
                by_deck.setdefault(did, []).append(r)
        for did in sorted(by_deck):
            drows = by_deck[did]
            # Final status per setting (later confirmation overrides attempt 1)
            final_by_slot = {}
            for r in drows:
                final_by_slot[r.get("setting")] = r
            passing = [
                (s, r.get("wall_s"))
                for s, r in final_by_slot.items()
                if r.get("status") == "PASS" and isinstance(r.get("wall_s"), (int, float))
            ]
            best_slot, best_wall = (min(passing, key=lambda kv: (kv[1], kv[0])) if passing else (None, None))
            def_row = final_by_slot.get(def_slot)
            out.append({
                "engine_id": eng,
                "deck_id": did,
                "best_slot": best_slot,
                "best_wall_s": best_wall,
                "default_status": def_row.get("status") if def_row else "NOT_RUN",
            })
    return out


def merge_v02_run_dirs(run_dirs, *, campaign_id="v0.2", local_known_selection_path=None,
                       require_complete=True, allow_manifest_refresh=False):
    """Deterministically merge N Pair-VM v0.2 run directories sharing one frozen ref_basis/manifest.

    Returns (merged_rows, merged_state, report_markdown).
    Fails closed on missing complete.done, manifest/ref_basis mismatch, run_id mismatch,
    missing contestant selection, or duplicate contestant engine.
    When allow_manifest_refresh=True (used for MINOR_REFRESH campaigns reusing an immutable
    ref_state.json.gz), directories may carry distinct manifest_sha256 values (reflecting
    refreshed contestant pins) ONLY while sharing the exact same ref_basis_sha256 and
    passing per-directory complete.done / row manifest_sha256 consistency checks.
    """
    dirs = [Path(p) for p in run_dirs]
    if not dirs:
        raise ValueError("at least one run directory is required")
    merged_rows = []
    seen_ref_keys = set()
    seen_contestants = set()
    manifest_sha = None
    ref_basis_sha = None
    merged_state = {
        "campaign_id": campaign_id,
        "manifest_sha256": None,
        "manifest_sha256_by_run_id": {},
        "ref_basis_sha256": None,
        "run_ids": [],
        "admissions": {},
        "anchor_walls_8t": {},
        "disputed_decks": [],
        "fd_oracle_disputed": [],
        "selections": {},
        "slots_by_engine": {},
        "default_slots": {},
        "slots_sha256": None,
        "selection_origin": None,
        "stage1_status": {},
        "step0_quarantined": {},
        "engine_highz_failed": {},
        "completed_blocks": {},
        "slot_metadata": {},
        "page2_tmax_diag": [],
        "page2_xyce_tight_diag": {},
        "deck_cohorts": {},
        "deck_tmax_s": {},
        "deck_tracks": {},
        "deck_categories": {},
        "deck_oracle_status": {},
        "host_spread_by_deck": {},
    }
    disputed_set = set()
    fd_disp_set = set()
    slots_shas = set()
    origins = set()
    anchor_medians_by_deck = {}
    anchor_sel = None

    for d in dirs:
        st_path = d / "v02_state.json"
        if not st_path.is_file():
            raise ValueError(f"missing v02_state.json in {d}")
        st = json.loads(st_path.read_bytes())
        msha = st.get("manifest_sha256")
        if not msha:
            raise ValueError(f"missing manifest_sha256 in {st_path}")
        if require_complete:
            done_path = d / "complete.done"
            if not done_path.is_file():
                raise ValueError(f"incomplete VM dir (missing complete.done) in {d}")
            done_sha = done_path.read_text().strip()
            if done_sha != msha:
                raise ValueError(f"complete.done manifest_sha256 mismatch in {d}: {done_sha} != {msha}")
        rbsha = st.get("ref_basis_sha256")
        if not isinstance(rbsha, str) or not rbsha:
            raise ValueError(f"missing ref_basis_sha256 in {st_path}")
        if manifest_sha is None:
            manifest_sha = msha
            merged_state["manifest_sha256"] = msha
        elif msha != manifest_sha:
            if not allow_manifest_refresh:
                raise ValueError(f"manifest_sha256 mismatch in {d}: {msha} != {manifest_sha}")
            merged_state["manifest_sha256"] = "MIXED_MINOR_REFRESH"
        if ref_basis_sha is None:
            ref_basis_sha = rbsha
            merged_state["ref_basis_sha256"] = rbsha
        elif rbsha != ref_basis_sha:
            raise ValueError(f"ref_basis_sha256 mismatch in {d}: {rbsha} != {ref_basis_sha}")

        vm_run_id = st.get("run_id")
        if not vm_run_id:
            raise ValueError(f"missing run_id in {st_path}")
        merged_state["run_ids"].append(vm_run_id)
        merged_state["manifest_sha256_by_run_id"][vm_run_id] = msha
        if st.get("slots_sha256"):
            slots_shas.add(st["slots_sha256"])
        if st.get("selection_origin"):
            origins.add(st["selection_origin"])

        for did, adm in (st.get("admissions") or {}).items():
            prev = merged_state["admissions"].get(did)
            if prev is not None and prev != adm:
                raise ValueError(f"conflicting admission for {did}: {prev} vs {adm}")
            merged_state["admissions"][did] = adm
        merged_state["anchor_walls_8t"].update(st.get("anchor_walls_8t") or {})
        disputed_set.update(st.get("disputed_decks") or [])
        fd_disp_set.update(st.get("fd_oracle_disputed") or [])
        merged_state["deck_cohorts"].update(st.get("deck_cohorts") or {})
        merged_state["deck_tmax_s"].update(st.get("deck_tmax_s") or {})
        merged_state["deck_tracks"].update(st.get("deck_tracks") or {})
        merged_state["deck_categories"].update(st.get("deck_categories") or {})
        merged_state["deck_oracle_status"].update(st.get("deck_oracle_status") or {})
        merged_state["slot_metadata"].update(st.get("slot_metadata") or {})
        merged_state["step0_quarantined"].update(st.get("step0_quarantined") or {})
        merged_state["engine_highz_failed"].update(st.get("engine_highz_failed") or {})
        merged_state["stage1_status"].update(st.get("stage1_status") or {})
        merged_state["completed_blocks"].update(st.get("completed_blocks") or {})
        merged_state["page2_tmax_diag"].extend(st.get("page2_tmax_diag") or [])
        merged_state["page2_xyce_tight_diag"].update(st.get("page2_xyce_tight_diag") or {})
        dir_contestants = []
        sels = st.get("selections") or {}
        if ANCHOR_ENGINE not in sels or not isinstance(sels[ANCHOR_ENGINE], dict):
            raise ValueError(f"missing anchor selection in {d}")
        for eng, sel in sels.items():
            if eng == ANCHOR_ENGINE:
                if anchor_sel is None:
                    anchor_sel = sel
                    merged_state["selections"][eng] = sel
                elif sel != anchor_sel:
                    raise ValueError(f"conflicting anchor selection in {d}: {sel!r} != {anchor_sel!r}")
                continue
            if eng in seen_contestants:
                raise ValueError(f"duplicate contestant engine {eng!r} across merged run dirs")
            seen_contestants.add(eng)
            dir_contestants.append(eng)
            merged_state["selections"][eng] = sel
        if not dir_contestants:
            raise ValueError(f"no contestant engine selection found in {d}")
        merged_state["slots_by_engine"].update(st.get("slots_by_engine") or {})
        merged_state["default_slots"].update(st.get("default_slots") or {})

        vm_label = vm_run_id
        vm_anchor_walls = {}
        for row_path in sorted(d.glob("s*.json")):
            r = json.loads(row_path.read_bytes())
            expected_row_msha = msha if allow_manifest_refresh else manifest_sha
            if r.get("manifest_sha256") != expected_row_msha:
                raise ValueError(f"row manifest_sha256 mismatch in {row_path}")
            if r.get("run_id") != vm_run_id:
                raise ValueError(f"row run_id mismatch in {row_path}: {r.get('run_id')!r} != {vm_run_id!r}")
            if r.get("stage") == 0 and r.get("engine_id") == ANCHOR_ENGINE:
                ref_k = (r.get("deck_id"), r.get("setting"), r.get("role"), r.get("attempt", 1))
                if ref_k in seen_ref_keys:
                    continue
                seen_ref_keys.add(ref_k)
            if (
                r.get("stage") == 2 and r.get("engine_id") == ANCHOR_ENGINE
                and r.get("repeat", 0) > 0 and r.get("status") == "PASS"
                and r.get("timing_status") == "OK" and isinstance(r.get("wall_s"), (int, float))
            ):
                vm_anchor_walls.setdefault(r["deck_id"], []).append(float(r["wall_s"]))
            merged_rows.append(r)
        for did, ws in vm_anchor_walls.items():
            if len(ws) >= 4:
                anchor_medians_by_deck.setdefault(did, {})[vm_label] = statistics.median(ws)

    merged_state["disputed_decks"] = sorted(disputed_set)
    merged_state["fd_oracle_disputed"] = sorted(fd_disp_set)
    if len(slots_shas) == 1:
        merged_state["slots_sha256"] = next(iter(slots_shas))
    if origins:
        merged_state["selection_origin"] = sorted(origins)[0] if len(origins) == 1 else "; ".join(sorted(origins))
    for did, by_vm in sorted(anchor_medians_by_deck.items()):
        merged_state["host_spread_by_deck"][did] = proto.host_spread_warn(by_vm)
    if local_known_selection_path is not None:
        lks = json.loads(Path(local_known_selection_path).read_bytes())
        merged_state["page2_known_per_deck_diag"] = build_known_per_deck_diag(lks)

    md = render_v02_report_from_rows(merged_rows, merged_state, campaign_id=campaign_id)
    spread_items = [
        (did, info) for did, info in sorted(merged_state["host_spread_by_deck"].items())
        if info.get("spread") is not None
    ]
    if spread_items:
        md += "\n## Page 2 — Cross-VM Anchor Host Spread Diagnostic\n\n"
        md += "| Deck | Anchor Spread Across Pair VMs | Status |\n"
        md += "| :--- | :---: | :---: |\n"
        for did, info in spread_items:
            md += f"| `{did}` | `{info['spread'] * 100:.2f}%` | `{info['status']}` |\n"
    return merged_rows, merged_state, md
