# SPDX-License-Identifier: Apache-2.0
"""osb/4 Per-Deck Multi-Engine Interleaved Execution Pipeline & Anti-Survivor-Bias Reporter.

Hardened against 4-party adversarial code review (Carbon, Codex Fast, Opus 5.6):
- Fail-closed calibration drift guard: if `calib_fn` returns None/NaN/<=0 or drift > 5%
  persists after retry, `host_unstable=True` excludes the deck from Headline/Pairwise timing
  (ZERO drifted timings leak into Primary speedups; ZERO formula rescaling).
- Fail-closed Phase A `OK` + `waveform=None` -> `"MISSING_WAVEFORM"`.
- Fail-closed Phase C measured rounds: requires valid finite positive `wall_s` on EVERY
  measured round (`len(walls) == len(ok_recs)`), never silently drops bad timing samples.
- Validates finite non-negative `d_max_q` and `wall_s` in Phase B `DEFAULT`.
- Renders strictly segregated Markdown scoreboards (Headline Strong / Provisional / Unscored /
  Identical-PASS-Set Pairwise Matrix) verified by `assert_clean_public_text()`.
"""
from __future__ import annotations

from itertools import combinations
import math
import statistics
from typing import Any, Callable

from .aws import (
    apply_phase_c_timeout_early_stop,
    assert_osb4_suite_allowed,
    generate_balanced_rotations,
    select_phase_c_schedule,
)
from .consensus import (
    CONSENSUS_AGREE_THRESHOLD,
    CONTESTANT_PASS_THRESHOLD,
    CONVERGED_RUN_STATUSES,
    DISQUALIFYING_GATE_STATUSES,
    OSB4_CONSENSUS_SCHEMA,
    evaluate_osb4_consensus,
    score_phase_c_against_consensus,
)
from .schema import assert_clean_public_text, require

MAX_CALIB_DRIFT_FRAC = 0.05  # Legacy v2 scalar drift ceiling (5%)
CALIB_V3_POLICY_ID = "osb4-calib-v3-cpu5-bw10"
MAX_CALIB_CPU_DRIFT_FRAC = 0.05  # v3 CPU compute drift ceiling (5%, symmetric max/min - 1)
MAX_CALIB_BW_DRIFT_FRAC = 0.10  # v3 STREAM triad bandwidth drift ceiling (10%, symmetric max/min - 1)


def _is_valid_pos(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) and v > 0.0


def _is_valid_nonneg(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) and v >= 0.0


def _symmetric_drift(a: float, b: float) -> float:
    lo = min(a, b)
    hi = max(a, b)
    return (hi / lo) - 1.0


def _extract_v3_probe_medians(probe: Any, *, allow_quick: bool = False) -> tuple[int, float, float, int] | None:
    """Validate a raw calib_version=3 probe dict and recompute (pinned_cpu, cpu_med, bw_med, n_samples)."""
    if not isinstance(probe, dict):
        return None
    if probe.get("calib_version") != 3 or isinstance(probe.get("calib_version"), bool):
        return None
    q_flag = probe.get("quick")
    if not isinstance(q_flag, bool) or (q_flag and not allow_quick):
        return None
    cpu_id = probe.get("pinned_cpu")
    if not isinstance(cpu_id, int) or isinstance(cpu_id, bool) or cpu_id < 0:
        return None
    cpu_s = probe.get("cpu_samples_ns")
    bw_s = probe.get("triad_samples_gbs")
    if (
        not isinstance(cpu_s, list)
        or not isinstance(bw_s, list)
        or len(cpu_s) == 0
        or len(cpu_s) != len(bw_s)
    ):
        return None
    if not all(_is_valid_pos(x) for x in cpu_s) or not all(_is_valid_pos(x) for x in bw_s):
        return None
    cpu_med = float(statistics.median(float(x) for x in cpu_s))
    bw_med = float(statistics.median(float(x) for x in bw_s))
    if not (_is_valid_pos(cpu_med) and _is_valid_pos(bw_med)):
        return None
    return cpu_id, cpu_med, bw_med, len(cpu_s)


def evaluate_calib_block(
    before: Any,
    after: Any,
    *,
    attempt: int,
    allow_quick: bool = False,
) -> dict[str, Any]:
    """Pure, fail-closed host calibration block evaluator shared by Core, Large, and Replay.

    Supports both:
      - `calib_version: 3` structured probe dicts (`cpu_compute_ns <= 5%` AND `stream_triad_gbs <= 10%`,
        symmetric `max/min - 1`, recomputed strictly from raw sample arrays, matching `pinned_cpu`).
      - Legacy v2 scalar probes (`abs(after - before) / before <= 5%`) for historical replay & unit tests.
    """
    if isinstance(before, dict) or isinstance(after, dict):
        b_info = _extract_v3_probe_medians(before, allow_quick=allow_quick)
        a_info = _extract_v3_probe_medians(after, allow_quick=allow_quick)
        if b_info is None or a_info is None:
            return {
                "attempt": attempt,
                "calib_version": 3,
                "policy_id": CALIB_V3_POLICY_ID,
                "before": before if isinstance(before, dict) else None,
                "after": after if isinstance(after, dict) else None,
                "cpu_drift_frac": None,
                "bw_drift_frac": None,
                "drift_frac": None,
                "failed_metrics": ["invalid_probe"],
                "accepted": False,
            }
        b_cpu, b_cpu_med, b_bw_med, b_n = b_info
        a_cpu, a_cpu_med, a_bw_med, a_n = a_info
        if b_cpu != a_cpu or b_n != a_n:
            fail_reason = "pinned_cpu_mismatch" if b_cpu != a_cpu else "sample_count_mismatch"
            return {
                "attempt": attempt,
                "calib_version": 3,
                "policy_id": CALIB_V3_POLICY_ID,
                "before": before,
                "after": after,
                "cpu_drift_frac": None,
                "bw_drift_frac": None,
                "drift_frac": None,
                "failed_metrics": [fail_reason],
                "accepted": False,
            }
        cpu_drift = _symmetric_drift(b_cpu_med, a_cpu_med)
        bw_drift = _symmetric_drift(b_bw_med, a_bw_med)
        failed: list[str] = []
        if cpu_drift > MAX_CALIB_CPU_DRIFT_FRAC:
            failed.append("cpu_compute_ns")
        if bw_drift > MAX_CALIB_BW_DRIFT_FRAC:
            failed.append("stream_triad_gbs")
        accepted = len(failed) == 0
        return {
            "attempt": attempt,
            "calib_version": 3,
            "policy_id": CALIB_V3_POLICY_ID,
            "before": before,
            "after": after,
            "cpu_drift_frac": round(cpu_drift, 5),
            "bw_drift_frac": round(bw_drift, 5),
            "drift_frac": round(max(cpu_drift, bw_drift), 5),
            "failed_metrics": failed,
            "accepted": accepted,
        }

    # Legacy v2 scalar path
    if _is_valid_pos(before) and _is_valid_pos(after):
        drift = abs(float(after) - float(before)) / float(before)
        return {
            "attempt": attempt,
            "before": float(before),
            "after": float(after),
            "drift_frac": round(drift, 5),
            "accepted": drift <= MAX_CALIB_DRIFT_FRAC,
        }
    return {
        "attempt": attempt,
        "before": None,
        "after": None,
        "drift_frac": None,
        "accepted": False,
    }


def _checked_compare(compare_fn: Callable[[Any, Any], float], wf_a: Any, wf_b: Any, *, ctx: str) -> float:
    """Validate EVERY individual compare_fn value BEFORE max() aggregation (prevents NaN/neg hiding!)."""
    raw = compare_fn(wf_a, wf_b)
    require(_is_valid_nonneg(raw), f"invalid compare_fn result ({ctx}): {raw!r}")
    return float(raw)


def run_osb4_deck_pipeline(
    *,
    campaign_id: str,
    suite_id: str,
    deck_id: str,
    pdk: str,
    track: str,
    engines: list[str],
    lineage_registry: dict[str, Any],
    gate_statuses: dict[str, str],
    exec_fn: Callable[[str, str, int], dict[str, Any]],
    compare_fn: Callable[[Any, Any], float],
    mandatory_self_conv: bool = False,
    default_same_as_recommended: dict[str, bool] | None = None,
    calib_fn: Callable[[], float] | None = None,
    max_calib_retries: int = 1,
) -> dict[str, Any]:
    """Execute full osb/4 Phase A -> C -> B pipeline for one deck on ONE VM boot."""
    assert_osb4_suite_allowed(suite_id)
    roster = sorted(set(engines))
    require(len(roster) > 0, "engines roster must be non-empty")
    for eid in roster:
        require("|" not in eid, f"engine ID must not contain '|': {eid!r}")
    dedup_map = default_same_as_recommended or {}
    reg_engines = lineage_registry["engines"]
    pdk_norm = pdk.strip().lower()

    # Phase A: Uniform REFERENCE (1x per eligible engine)
    ref_runs: dict[str, dict[str, Any]] = {}
    ref_waveforms: dict[str, Any] = {}
    for eid in roster:
        require(eid in reg_engines, f"engine {eid!r} missing from LINEAGE.toml")
        gstat = gate_statuses.get(eid, "ELIGIBLE")
        if gstat == "ELIGIBLE" and not reg_engines[eid].get("model_backends", {}).get(pdk_norm):
            gstat = "UNSUPPORTED_PDK"
        if gstat in DISQUALIFYING_GATE_STATUSES:
            ref_runs[eid] = {"gate_status": gstat, "ref_status": "SKIPPED_DISQUALIFIED"}
            continue
        rr = exec_fn(eid, "REFERENCE", 0)
        st = str(rr.get("status", "CRASH"))
        wf = rr.get("waveform")
        raw_wall = rr.get("wall_s")
        valid_wall = float(raw_wall) if _is_valid_pos(raw_wall) else None
        # Fail-closed: OK without waveform is MISSING_WAVEFORM (prevents consensus crash!)
        if st in CONVERGED_RUN_STATUSES and wf is None:
            st = "MISSING_WAVEFORM"
        ref_runs[eid] = {
            "gate_status": "ELIGIBLE",
            "ref_status": st,
            "ref_wall_s": valid_wall,
            "model_binary_sha256": rr.get("model_binary_sha256"),
        }
        if st in CONVERGED_RUN_STATUSES and wf is not None:
            ref_waveforms[eid] = wf

    # All-pairs waveform comparison across converged Phase A engines
    pairwise_q: dict[tuple[str, str], float] = {}
    converged_ref = sorted(ref_waveforms.keys())
    any_disagree = False
    for a, b in combinations(converged_ref, 2):
        q = _checked_compare(compare_fn, ref_waveforms[a], ref_waveforms[b], ctx=f"ref:{a}-{b}")
        pairwise_q[(a, b)] = q
        if q > CONSENSUS_AGREE_THRESHOLD:
            any_disagree = True

    # Conditional E2 tmax/2 self-convergence (disagreement > 20% OR mandatory 10% audit)
    if (any_disagree or mandatory_self_conv) and converged_ref:
        for eid in converged_ref:
            sc_rr = exec_fn(eid, "SELF_CONV_TMAX2", 0)
            sc_st = str(sc_rr.get("status", "CRASH"))
            sc_wf = sc_rr.get("waveform")
            if sc_st in CONVERGED_RUN_STATUSES and sc_wf is None:
                sc_st = "MISSING_WAVEFORM"
            ref_runs[eid]["self_conv_status"] = sc_st
            if sc_st in CONVERGED_RUN_STATUSES and sc_wf is not None:
                ref_runs[eid]["self_conv_q"] = _checked_compare(
                    compare_fn, ref_waveforms[eid], sc_wf, ctx=f"selfconv:{eid}"
                )

    consensus = evaluate_osb4_consensus(
        deck_id=deck_id,
        pdk=pdk_norm,
        lineage_registry=lineage_registry,
        engine_runs=ref_runs,
        pairwise_q=pairwise_q,
        force_self_conv_audit=mandatory_self_conv,
    )

    # Phase C: Balanced randomized interleaved rotations with E1 early-stop & fail-closed calib guard
    sched = select_phase_c_schedule(consensus["t_tier_s"], track=track)
    total_rounds = int(sched["warmup"]) + int(sched["measured"])
    runnable_engines = [
        e for e in roster
        if consensus["engine_dispositions"][e]["gate_status"] not in DISQUALIFYING_GATE_STATUSES
    ]

    calib_blocks: list[dict[str, Any]] = []
    phase_c_history: dict[str, list[dict[str, Any]]] = {}
    if runnable_engines:
        rots = generate_balanced_rotations(
            runnable_engines, n_rounds=total_rounds, campaign_id=campaign_id, deck_id=deck_id
        )
        attempts = 0
        while True:
            attempts += 1
            c_before = calib_fn() if calib_fn is not None else None
            hist = apply_phase_c_timeout_early_stop(
                rots, run_fn=lambda eid, ridx: exec_fn(eid, "RECOMMENDED", ridx)
            )
            c_after = calib_fn() if calib_fn is not None else None
            if calib_fn is None:
                blk = {
                    "attempt": attempts,
                    "before": None,
                    "after": None,
                    "drift_frac": None,
                    "accepted": True,
                }
            else:
                blk = evaluate_calib_block(c_before, c_after, attempt=attempts)
            calib_blocks.append(blk)
            phase_c_history = hist
            if blk["accepted"] or attempts > max_calib_retries:
                break
    elif calib_fn is not None:
        # All engines disqualified/unsupported: still record a single host calib probe so replay_inputs
        # has a valid non-empty calib_blocks audit trail (matches replay fail-closed invariant).
        c_val = calib_fn()
        calib_blocks.append(evaluate_calib_block(c_val, c_val, attempt=1))

    host_unstable = bool(calib_blocks and not calib_blocks[-1]["accepted"])

    # Build consensus lineage reference waveforms (active members of winning clique)
    cons_lineage_wfs: dict[str, list[Any]] = {}
    for lin in consensus["consensus_lineages"]:
        members = consensus["lineage_audit"][lin]["active_members"]
        cons_lineage_wfs[lin] = [ref_waveforms[m] for m in members if m in ref_waveforms]

    # Summarize Phase C per engine (discard warmup rounds, strict wall_s completeness)
    phase_c_inputs: dict[str, dict[str, Any]] = {}
    warmup_n = int(sched["warmup"])
    for eid in roster:
        disp = consensus["engine_dispositions"][eid]
        if disp["gate_status"] in DISQUALIFYING_GATE_STATUSES:
            phase_c_inputs[eid] = {"gate_status": disp["gate_status"], "status": "SKIPPED_DISQUALIFIED"}
            continue
        hist = phase_c_history.get(eid, [])
        measured_recs = [r for r in hist[warmup_n:] if r.get("status") != "SKIPPED_AFTER_TIMEOUT"]
        ok_recs = [r for r in measured_recs if r.get("status") in CONVERGED_RUN_STATUSES]
        if not measured_recs:
            first_st = hist[0].get("status", "NOT_RUN") if hist else "NOT_RUN"
            fw = hist[0].get("wall_s") if hist else None
            phase_c_inputs[eid] = {
                "gate_status": "ELIGIBLE",
                "status": first_st,
                "wall_s": float(fw) if _is_valid_pos(fw) else None,
            }
            continue
        if len(ok_recs) != len(measured_recs):
            bad = next(r for r in measured_recs if r.get("status") not in CONVERGED_RUN_STATUSES)
            bw = bad.get("wall_s")
            phase_c_inputs[eid] = {
                "gate_status": "ELIGIBLE",
                "status": bad["status"],
                "wall_s": float(bw) if _is_valid_pos(bw) else None,
            }
            continue

        # Require EVERY measured OK round to carry a valid finite positive wall_s
        walls = [float(r["wall_s"]) for r in ok_recs if _is_valid_pos(r.get("wall_s"))]
        if len(walls) != len(ok_recs):
            phase_c_inputs[eid] = {"gate_status": "ELIGIBLE", "status": "INVALID_WALL_TIME", "wall_s": None}
            continue
        med_wall = statistics.median(walls)

        last_wf = ok_recs[-1].get("waveform")
        per_lin_q: dict[str, float] | None = None
        if last_wf is not None and cons_lineage_wfs:
            per_lin_q = {}
            for lin, wfs in cons_lineage_wfs.items():
                if wfs:
                    qs = [_checked_compare(compare_fn, last_wf, ref_wf, ctx=f"phaseC:{eid}-{lin}") for ref_wf in wfs]
                    per_lin_q[lin] = max(qs)
        phase_c_inputs[eid] = {
            "gate_status": "ELIGIBLE",
            "status": "OK",
            "wall_s": med_wall,
            "q_vs_consensus_lineages": per_lin_q,
        }

    phase_c_scored = score_phase_c_against_consensus(
        consensus,
        lineage_registry,
        phase_c_inputs,
        roster=roster,
        pass_threshold=CONTESTANT_PASS_THRESHOLD,
    )

    # If host_unstable=True, strip relative timing ratios and mark timing_status="HOST_UNSTABLE"
    # so rejected drifted timings NEVER enter Headline/Pairwise speedups!
    phase_c_scored["timing_status"] = "HOST_UNSTABLE" if host_unstable else "STABLE"
    if host_unstable:
        phase_c_scored["neutral_baseline_s"] = None
        for r in phase_c_scored["rows"].values():
            r["relative_to_median_pass_lineage"] = None

    # Phase B: DEFAULT 1-shot baseline (deduplicated cleanly if identical to RECOMMENDED)
    # Uses the exact same score_phase_c_against_consensus() path as v04_replay.py so live
    # execution and deterministic replay are 100% mechanically identical!
    default_runs_raw: dict[str, dict[str, Any]] = {}
    non_dedup_inputs: dict[str, dict[str, Any]] = {}
    dedup_engines: set[str] = set()
    for eid in roster:
        disp = consensus["engine_dispositions"][eid]
        if disp["gate_status"] in DISQUALIFYING_GATE_STATUSES:
            raw_entry = {"gate_status": disp["gate_status"], "status": "SKIPPED_DISQUALIFIED"}
            default_runs_raw[eid] = raw_entry
            non_dedup_inputs[eid] = raw_entry
            continue
        if dedup_map.get(eid, False):
            default_runs_raw[eid] = {"deduplicated": True}
            dedup_engines.add(eid)
            continue
        dr = exec_fn(eid, "DEFAULT", 0)
        dst = str(dr.get("status", "CRASH"))
        dwf = dr.get("waveform")
        raw_dw = dr.get("wall_s")
        valid_dw = float(raw_dw) if _is_valid_pos(raw_dw) else None
        if dst in CONVERGED_RUN_STATUSES and dwf is None:
            dst = "MISSING_WAVEFORM"
        d_per_lin_q: dict[str, float] | None = None
        if dst in CONVERGED_RUN_STATUSES and dwf is not None and cons_lineage_wfs:
            d_per_lin_q = {}
            for lin, wfs in cons_lineage_wfs.items():
                if wfs:
                    qs = [_checked_compare(compare_fn, dwf, ref_wf, ctx=f"phaseB:{eid}-{lin}") for ref_wf in wfs]
                    d_per_lin_q[lin] = max(qs)
        raw_entry = {
            "gate_status": "ELIGIBLE",
            "status": dst,
            "wall_s": valid_dw,
            "q_vs_consensus_lineages": d_per_lin_q,
        }
        default_runs_raw[eid] = raw_entry
        non_dedup_inputs[eid] = raw_entry

    non_dedup_roster = [e for e in roster if e not in dedup_engines]
    default_scored = (
        score_phase_c_against_consensus(
            consensus,
            lineage_registry,
            non_dedup_inputs,
            roster=non_dedup_roster,
            pass_threshold=CONTESTANT_PASS_THRESHOLD,
        )
        if non_dedup_roster
        else {"rows": {}}
    )
    default_rows: dict[str, dict[str, Any]] = {}
    for eid in roster:
        if eid in dedup_engines:
            rc_row = phase_c_scored["rows"][eid]
            default_rows[eid] = {
                "verdict": rc_row["verdict"],
                "deduplicated": True,
                "wall_s": rc_row["wall_s"],
                "max_q_vs_consensus": rc_row["max_q_vs_consensus"],
            }
        else:
            dr_row = default_scored["rows"][eid]
            default_rows[eid] = {
                "verdict": dr_row["verdict"],
                "deduplicated": False,
                "wall_s": dr_row["wall_s"],
                "max_q_vs_consensus": dr_row["max_q_vs_consensus"],
            }

    replay_deck_input = {
        "deck_id": deck_id,
        "pdk": pdk_norm,
        "mandatory_self_conv": bool(mandatory_self_conv),
        "calib_blocks": calib_blocks,
        "host_unstable": host_unstable,
        "ref_runs": ref_runs,
        "pairwise_q": {f"{a}|{b}": q for (a, b), q in sorted(pairwise_q.items())},
        "phase_c_runs": phase_c_inputs,
        "default_runs": default_runs_raw,
    }

    return {
        "schema_version": OSB4_CONSENSUS_SCHEMA,
        "campaign_id": campaign_id,
        "suite_id": suite_id,
        "deck_id": deck_id,
        "pdk": pdk_norm,
        "track": track,
        "schedule": sched,
        "calib_blocks": calib_blocks,
        "host_unstable": host_unstable,
        "consensus": consensus,
        "phase_c_scored": phase_c_scored,
        "default_rows": default_rows,
        "replay_deck_input": replay_deck_input,
    }


def compute_identical_pass_pairwise_matrix(
    deck_results: list[dict[str, Any]],
    *,
    engines: list[str],
) -> dict[str, dict[str, dict[str, Any]]]:
    """Compute Identical-PASS-Set Pairwise Speedup Matrix strictly over STABLE STRONG_CONSENSUS decks.

    Excludes `host_unstable=True` decks so drifted timings never pollute Primary speedups.
    """
    strong_stable = [
        d for d in deck_results
        if d["phase_c_scored"]["table_bucket"] == "HEADLINE_STRONG" and not d.get("host_unstable", False)
    ]
    n_strong = len(strong_stable)
    clean_e = sorted(set(engines))
    matrix: dict[str, dict[str, dict[str, Any]]] = {a: {} for a in clean_e}

    for a in clean_e:
        for b in clean_e:
            if a == b:
                matrix[a][b] = {"ratio": 1.0, "n_common": n_strong, "n_strong": n_strong}
                continue
            ratios: list[float] = []
            for d in strong_stable:
                ra = d["phase_c_scored"]["rows"].get(a, {})
                rb = d["phase_c_scored"]["rows"].get(b, {})
                if (
                    ra.get("verdict") == "PASS"
                    and rb.get("verdict") == "PASS"
                    and _is_valid_pos(ra.get("wall_s"))
                    and _is_valid_pos(rb.get("wall_s"))
                ):
                    ratios.append(float(rb["wall_s"]) / float(ra["wall_s"]))
            if ratios:
                gmean = math.exp(sum(math.log(x) for x in ratios) / len(ratios))
                matrix[a][b] = {"ratio": round(gmean, 3), "n_common": len(ratios), "n_strong": n_strong}
            else:
                matrix[a][b] = {"ratio": None, "n_common": 0, "n_strong": n_strong}
    return matrix


def render_osb4_summary_md(
    deck_results: list[dict[str, Any]],
    *,
    suite_id: str,
    engines: list[str],
) -> str:
    """Render deterministic, anti-survivor-bias, hygiene-checked osb/4 SUMMARY.md."""
    clean_e = sorted(set(engines))
    strong = [d for d in deck_results if d["phase_c_scored"]["table_bucket"] == "HEADLINE_STRONG"]
    strong_stable = [d for d in strong if not d.get("host_unstable", False)]
    strong_unstable = [d for d in strong if d.get("host_unstable", False)]
    provisional = [d for d in deck_results if d["phase_c_scored"]["table_bucket"] == "PROVISIONAL"]
    unscored = [d for d in deck_results if d["phase_c_scored"]["table_bucket"] == "UNSCORED"]

    lines = [
        f"# `{suite_id}` — Equal-Simulator Benchmark Summary (`{OSB4_CONSENSUS_SCHEMA}`)",
        "",
        f"- **Admitted decks**: `{len(deck_results)}` "
        f"(`STRONG_CONSENSUS`: {len(strong)} [timing-stable: {len(strong_stable)}, `HOST_UNSTABLE`: {len(strong_unstable)}], "
        f"`PROVISIONAL_CONSENSUS`: {len(provisional)}, `UNSCORED`: {len(unscored)})",
        "- **Equal-Simulator Guarantees**: Zero privileged 3-oracle club, zero privileged 1.0x timing anchor, "
        "Per-Deck Multi-Engine Interleaved VMs, primary timing in absolute wall-clock seconds, "
        "no mixed-PASS-set composite ranking, `HOST_UNSTABLE` blocks excluded from Headline timing.",
        "",
        "## 1. Coverage & Accuracy (`STRONG_CONSENSUS` Headline Decks)",
        "",
        "| Engine | Strong PASS (`RECOMMENDED`) | Strong PASS (`DEFAULT`) | `WRONG_ANSWER` | Disqualified / Unsupported |",
        "| :--- | ---: | ---: | ---: | ---: |",
    ]
    n_strong = len(strong)
    for e in clean_e:
        rec_pass = sum(1 for d in strong if d["phase_c_scored"]["rows"].get(e, {}).get("verdict") == "PASS")
        def_pass = sum(1 for d in strong if d["default_rows"].get(e, {}).get("verdict") == "PASS")
        wa = sum(1 for d in strong if d["phase_c_scored"]["rows"].get(e, {}).get("verdict") == "WRONG_ANSWER")
        disq = sum(
            1
            for d in deck_results
            if d["phase_c_scored"]["rows"].get(e, {}).get("verdict") in DISQUALIFYING_GATE_STATUSES
        )
        lines.append(f"| `{e}` | {rec_pass}/{n_strong} | {def_pass}/{n_strong} | {wa} | {disq} |")

    lines += ["", "## 2. Per-Deck Wall-Clock Seconds (`STRONG_CONSENSUS`, Timing-Stable Only)", ""]
    if strong_stable:
        hdr = "| Deck | Lineages (Solvers/Models) | " + " | ".join(f"`{e}`" for e in clean_e) + " |"
        sep = "| :--- | :--- | " + " | ".join("---:" for _ in clean_e) + " |"
        lines.extend([hdr, sep])
        for d in sorted(strong_stable, key=lambda x: x["deck_id"]):
            c = d["consensus"]
            badge = f"{c['consensus_solver_lineage_count']}s/{c['consensus_model_backend_count']}m"
            if c["shared_model"]:
                badge += " `SHARED_MODEL`"
            if c["lolo_weak_any"]:
                badge += " `LOLO_WEAK`"
            cells = []
            for e in clean_e:
                r = d["phase_c_scored"]["rows"].get(e, {})
                v = r.get("verdict", "NOT_RUN")
                if v == "PASS" and _is_valid_pos(r.get("wall_s")):
                    rel = r.get("relative_to_median_pass_lineage")
                    cells.append(f"{r['wall_s']:.2f}s ({rel:.2f}x)" if rel is not None else f"{r['wall_s']:.2f}s")
                else:
                    cells.append(f"`{v}`")
            lines.append(f"| `{d['deck_id']}` | {badge} | " + " | ".join(cells) + " |")
    else:
        lines.append("*(No timing-stable `STRONG_CONSENSUS` decks in this campaign.)*")

    if strong_unstable:
        lines += [
            "",
            "### Excluded `HOST_UNSTABLE` Decks (Persistent Calibration Drift — Omitted from Timing Aggregates)",
            "",
        ]
        for d in sorted(strong_unstable, key=lambda x: x["deck_id"]):
            last_b = d["calib_blocks"][-1] if d.get("calib_blocks") else {}
            if last_b.get("calib_version") == 3:
                lines.append(
                    f"- `{d['deck_id']}`: `HOST_UNSTABLE` "
                    f"(cpu_drift={last_b.get('cpu_drift_frac')}, bw_drift={last_b.get('bw_drift_frac')}, "
                    f"failed={last_b.get('failed_metrics')})"
                )
            else:
                lines.append(f"- `{d['deck_id']}`: `HOST_UNSTABLE` (last probe drift={last_b.get('drift_frac')})")

    if provisional:
        lines += [
            "",
            "## 3. Dedicated Provisional Table (`PROVISIONAL_CONSENSUS` — Excluded from Headline Aggregates)",
            "",
            "| Deck | Founding Lineages | " + " | ".join(f"`{e}` (lolo)" for e in clean_e) + " |",
            "| :--- | :--- | " + " | ".join("---:" for _ in clean_e) + " |",
        ]
        for d in sorted(provisional, key=lambda x: x["deck_id"]):
            c = d["consensus"]
            founders = ", ".join(c["consensus_lineages"])
            is_unstab = d.get("host_unstable", False)
            cells = []
            for e in clean_e:
                r = d["phase_c_scored"]["rows"].get(e, {})
                v = r.get("verdict", "NOT_RUN")
                lsup = r.get("lolo_support", 0)
                if is_unstab and v == "PASS_PROVISIONAL":
                    cells.append(f"`HOST_UNSTABLE` (L={lsup})")
                elif v == "PASS_PROVISIONAL" and _is_valid_pos(r.get("wall_s")):
                    cells.append(f"{r['wall_s']:.2f}s (L={lsup})")
                else:
                    cells.append(f"`{v}`")
            lines.append(f"| `{d['deck_id']}` | `{founders}` | " + " | ".join(cells) + " |")

    if unscored:
        lines += [
            "",
            "## 4. Unscored Diagnostic Decks (`CONTESTED_ORACLE` / `SINGLE_SOLVER` / `NO_CONVERGENCE`)",
            "",
            "| Deck | Quorum Tier | " + " | ".join(f"`{e}`" for e in clean_e) + " |",
            "| :--- | :--- | " + " | ".join("---:" for _ in clean_e) + " |",
        ]
        for d in sorted(unscored, key=lambda x: x["deck_id"]):
            tier = d["consensus"]["quorum_tier"]
            cells = []
            for e in clean_e:
                r = d["phase_c_scored"]["rows"].get(e, {})
                w = r.get("wall_s")
                v = r.get("verdict", "NOT_RUN")
                cells.append(f"`{v}` ({w:.1f}s)" if _is_valid_pos(w) else f"`{v}`")
            lines.append(f"| `{d['deck_id']}` | `{tier}` | " + " | ".join(cells) + " |")

    pw = compute_identical_pass_pairwise_matrix(deck_results, engines=clean_e)
    lines += [
        "",
        "## 5. Identical-PASS-Set Pairwise Speedup Matrix (Timing-Stable `STRONG_CONSENSUS` Only)",
        "",
        "| Row / Col | " + " | ".join(f"`{e}`" for e in clean_e) + " |",
        "| :--- | " + " | ".join("---:" for _ in clean_e) + " |",
    ]
    for a in clean_e:
        cells = []
        for b in clean_e:
            m = pw[a][b]
            if a == b:
                cells.append("1.00x")
            elif m["ratio"] is not None:
                cells.append(f"{m['ratio']:.2f}x ({m['n_common']}/{m['n_strong']})")
            else:
                cells.append(f"n/a (0/{m['n_strong']})")
        lines.append(f"| `{a}` | " + " | ".join(cells) + " |")

    out = "\n".join(lines) + "\n"
    assert_clean_public_text(out)
    return out
