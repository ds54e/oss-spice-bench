# SPDX-License-Identifier: Apache-2.0
"""osb/4 Split-Phase Large Track VM Driver & Deterministic Cross-VM Merger.

Implements Codex E3 <= 8h/VM split-phase execution for Large track (`SKY130 Large`, `IHP Large`):
  - `PHASE_A_REFERENCE` (VM-A): Uniform tight-tol REFERENCE (1x per eligible engine), emits
    `ref_waveforms_sha256` cryptographic provenance binding, pairwise_q, measured elapsed time,
    and `copack_default_allowed` (`can_copack_large_default_on_vm_a`).
  - `PHASE_A2_SELFCONV` (Conditional VM-A2): `tmax/2` self-convergence across ALL converged Phase A
    engines, cryptographically bound to VM-A via `prior_ref_waveforms_sha256`.
  - `PHASE_B_DEFAULT` (VM-B or dynamically co-packed on VM-A): Non-deduplicated 1-shot `DEFAULT`
    comparing against EVERY converged Phase A engine (`q_vs_ref_engines`), cryptographically bound
    to VM-A via `prior_ref_waveforms_sha256`. May be skipped iff ALL non-disqualified engines are
    declared deduplicated.
  - `PHASE_C_TIMED_EXCLUSIVE` (VM-Timed): Exclusive SINGLE_SHOT `RECOMMENDED` across ALL eligible
    engines on ONE dedicated VM boot in seeded randomized order (`generate_balanced_rotations`),
    with mandatory host `calib_fn` before/after (fail-closed >5% drift retry), storing per-engine
    `q_vs_ref_engines` cryptographically bound to VM-A.
  - `merge_osb4_large_phase_bundles(...)`: Fail-closed cross-VM verification (`phase_role`,
    `campaign_id`, `suite_id`, `track`, `deck_id`, `pdk`, `roster`, `lineage_registry_sha256`,
    `deck_sha256`, `ref_waveforms_sha256`, distinct `vm_id`, Canary audit consistency), computes
    irreversible cross-VM Canary disqualification (preserving `UNSUPPORTED_PDK`), recomputes
    authoritative post-merge consensus, projects `q_vs_ref_engines` onto the FINAL surviving
    consensus lineages, emits canonical artifacts, and self-verifies byte-identical replay!
"""
from __future__ import annotations

import hashlib
import math
import os
import time
from itertools import combinations
from pathlib import Path
from typing import Any, Callable

from .aws_run_v04 import (
    MAX_ENGINES_PER_VM,
    assert_osb4_suite_allowed,
    can_copack_large_default_on_vm_a,
    generate_balanced_rotations,
)
from .consensus import (
    CONSENSUS_AGREE_THRESHOLD,
    CONVERGED_RUN_STATUSES,
    DISQUALIFYING_GATE_STATUSES,
    evaluate_osb4_consensus,
    load_lineage_registry,
)
from .schema import canonical_json, require, sha256_canonical, strict_json_loads
from .static_audit import OSB4_STATIC_AUDIT_VERSION, STATIC_DISPOSITIONS, audit_spice_deck
from .v04_exec import MAX_CALIB_DRIFT_FRAC
from .v04_replay import ADMITTED_STATIC_DISPOSITIONS, OSB4_REPLAY_SCHEMA, replay_osb4_from_files

OSB4_LARGE_PHASE_SCHEMA = "osb4-large-phase/1"
LARGE_SPLIT_PHASES = frozenset({
    "PHASE_A_REFERENCE",
    "PHASE_A2_SELFCONV",
    "PHASE_B_DEFAULT",
    "PHASE_C_TIMED_EXCLUSIVE",
})
QUARANTINED_ONLY_DISPOSITIONS = frozenset({"QUARANTINE_DEAD_CAP_ISLAND", "REJECTED_SYNTAX"})


def _is_pos(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) and v > 0.0


def _is_nonneg(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) and v >= 0.0


def _checked_cmp(compare_fn: Callable[[Any, Any], float], wf_a: Any, wf_b: Any, *, ctx: str) -> float:
    raw = compare_fn(wf_a, wf_b)
    require(_is_nonneg(raw), f"invalid compare_fn result ({ctx}): {raw!r}")
    return float(raw)


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _atomic_write_bytes(path: Path, data: bytes) -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    try:
        tmp.write_bytes(data)
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)
    return _sha256_bytes(data)


def compute_waveforms_sha256(waveforms: dict[str, Any]) -> dict[str, Any]:
    """Compute deterministic per-engine and aggregate SHA-256 digests for Phase A reference waveforms."""
    require(isinstance(waveforms, dict), "waveforms must be a dict")
    per_engine = {eid: sha256_canonical(waveforms[eid]) for eid in sorted(waveforms.keys())}
    return {
        "per_engine": per_engine,
        "aggregate": sha256_canonical(per_engine),
    }


def _run_canary_gate(
    roster: list[str],
    pdk: str,
    reg_engines: dict[str, Any],
    canary_fn: Callable[[str], dict[str, Any]],
) -> tuple[dict[str, dict[str, Any]], dict[str, str]]:
    canary_audit: dict[str, dict[str, Any]] = {}
    gate_statuses: dict[str, str] = {}
    for eid in roster:
        if not reg_engines[eid].get("model_backends", {}).get(pdk):
            canary_audit[eid] = {"passed": None, "skipped_reason": "UNSUPPORTED_PDK"}
            gate_statuses[eid] = "UNSUPPORTED_PDK"
            continue
        cres = canary_fn(eid)
        require(isinstance(cres, dict) and isinstance(cres.get("passed"), bool),
                f"canary_fn({eid!r}) must return dict with boolean 'passed'")
        canary_audit[eid] = dict(cres)
        gate_statuses[eid] = "ELIGIBLE" if cres["passed"] else "CANARY_DISQUALIFIED"
    return canary_audit, gate_statuses


def run_osb4_large_phase_vm(
    *,
    campaign_id: str,
    suite_id: str,
    vm_id: str,
    phase_role: str,
    deck_spec: dict[str, Any],
    roster: list[str],
    lineage_path: Path | str,
    out_path: Path | str,
    canary_fn: Callable[[str], dict[str, Any]],
    exec_fn: Callable[[str, str, int], dict[str, Any]],
    compare_fn: Callable[[Any, Any], float],
    calib_fn: Callable[[], float | None],
    prior_ref_waveforms: dict[str, Any] | None = None,
    default_same_as_recommended: dict[str, bool] | None = None,
    max_calib_retries: int = 0,
    phase_a_elapsed_s: float = 0.0,
    vm_a_watchdog_hours: int = 5,
    copacked_on_vm_a: bool = False,
) -> dict[str, Any]:
    """Execute ONE split-phase Large VM (`PHASE_A_REFERENCE`, `PHASE_A2_SELFCONV`, `PHASE_B_DEFAULT`, `PHASE_C_TIMED_EXCLUSIVE`)."""
    assert_osb4_suite_allowed(suite_id, schema_version=OSB4_REPLAY_SCHEMA)
    require(bool(campaign_id.strip()) and bool(vm_id.strip()), "campaign_id and vm_id must be non-empty")
    require(phase_role in LARGE_SPLIT_PHASES, f"unsupported Large split phase_role: {phase_role!r}")
    require(callable(canary_fn) and callable(exec_fn) and callable(compare_fn) and callable(calib_fn),
            "canary_fn, exec_fn, compare_fn, and calib_fn are all mandatory and must be callable")
    require(
        isinstance(phase_a_elapsed_s, (int, float))
        and not isinstance(phase_a_elapsed_s, bool)
        and math.isfinite(phase_a_elapsed_s)
        and phase_a_elapsed_s >= 0.0,
        f"phase_a_elapsed_s must be finite non-negative, got {phase_a_elapsed_s!r}",
    )

    clean_roster = sorted(set(e.strip() for e in roster if isinstance(e, str) and e.strip()))
    require(
        1 <= len(clean_roster) <= MAX_ENGINES_PER_VM and len(clean_roster) == len(roster),
        f"roster must have 1..{MAX_ENGINES_PER_VM} unique engine IDs",
    )
    for eid in clean_roster:
        require("|" not in eid, f"engine ID must not contain '|': {eid!r}")

    lineage_reg, reg_sha = load_lineage_registry(lineage_path)
    reg_engines = lineage_reg["engines"]
    for eid in clean_roster:
        require(eid in reg_engines, f"engine {eid!r} missing from LINEAGE.toml")

    did = str(deck_spec.get("deck_id", "")).strip()
    pdk = str(deck_spec.get("pdk", "")).strip().lower()
    require(bool(did) and bool(pdk), "deck_spec requires non-empty deck_id and pdk")

    # Zero-All static audit validation
    if deck_spec.get("static_audit") is not None:
        srec = dict(deck_spec["static_audit"])
        require(srec.get("deck_id") == did and str(srec.get("pdk", "")).strip().lower() == pdk,
                f"static_audit mismatch for {did!r}")
        require(srec.get("disposition") in STATIC_DISPOSITIONS, f"invalid disposition for {did!r}")
        require(srec.get("zero_simulator_runs") is True and srec.get("zero_netlist_edits") is True,
                f"Zero-All/Zero-Edit violation on {did!r}")
        require(
            srec.get("audit_version") == OSB4_STATIC_AUDIT_VERSION,
            f"missing or stale static_audit version {srec.get('audit_version')!r} != {OSB4_STATIC_AUDIT_VERSION!r}",
        )
        if deck_spec.get("deck_path") is not None:
            actual_sha = _sha256_bytes(Path(deck_spec["deck_path"]).read_bytes())
            require(actual_sha == srec.get("deck_sha256"), f"stale static_audit SHA for {did!r}")
    else:
        require(deck_spec.get("deck_path") is not None, f"deck {did!r} requires static_audit or deck_path")
        srec = audit_spice_deck(
            Path(deck_spec["deck_path"]),
            pdk=pdk,
            top_subckt=deck_spec.get("top_subckt"),
            probe_nodes=deck_spec.get("probe_nodes"),
            declared_high_z=bool(deck_spec.get("declared_high_z", False)),
            deck_id=did,
        )

    require(
        srec["disposition"] in ADMITTED_STATIC_DISPOSITIONS,
        f"quarantined/rejected deck {did!r} ({srec['disposition']}) cannot run Large split-phase VM",
    )

    dedup_map = dict(default_same_as_recommended or {})
    for k, v in dedup_map.items():
        require(k in clean_roster and isinstance(v, bool), f"invalid default_same_as_recommended[{k!r}]")

    canary_audit, gate_statuses = _run_canary_gate(clean_roster, pdk, reg_engines, canary_fn)
    mandatory_sc = bool(deck_spec.get("mandatory_self_conv", False))

    payload: dict[str, Any] = {}
    emitted_waveforms: dict[str, Any] = {}

    if phase_role == "PHASE_A_REFERENCE":
        t0 = time.monotonic()
        ref_runs: dict[str, dict[str, Any]] = {}
        ref_wfs: dict[str, Any] = {}
        for eid in clean_roster:
            gstat = gate_statuses[eid]
            if gstat in DISQUALIFYING_GATE_STATUSES:
                ref_runs[eid] = {"gate_status": gstat, "ref_status": "SKIPPED_DISQUALIFIED"}
                continue
            rr = exec_fn(eid, "REFERENCE", 0)
            st = str(rr.get("status", "CRASH"))
            wf = rr.get("waveform")
            rw = rr.get("wall_s")
            valid_w = float(rw) if _is_pos(rw) else None
            if st in CONVERGED_RUN_STATUSES and wf is None:
                st = "MISSING_WAVEFORM"
            ref_runs[eid] = {
                "gate_status": "ELIGIBLE",
                "ref_status": st,
                "ref_wall_s": valid_w,
                "model_binary_sha256": rr.get("model_binary_sha256"),
            }
            if st in CONVERGED_RUN_STATUSES and wf is not None:
                ref_wfs[eid] = wf

        pairwise_q: dict[str, float] = {}
        converged = sorted(ref_wfs.keys())
        any_disagree = False
        for a, b in combinations(converged, 2):
            q = _checked_cmp(compare_fn, ref_wfs[a], ref_wfs[b], ctx=f"large-ref:{a}-{b}")
            pairwise_q[f"{a}|{b}"] = q
            if q > CONSENSUS_AGREE_THRESHOLD:
                any_disagree = True

        measured_s = time.monotonic() - t0
        effective_elapsed_s = max(measured_s, float(phase_a_elapsed_s))
        needs_self_conv = bool((any_disagree or mandatory_sc) and converged)
        copack_default_allowed = can_copack_large_default_on_vm_a(
            effective_elapsed_s / 3600.0,
            n_engines=len(clean_roster),
            vm_a_watchdog_hours=vm_a_watchdog_hours,
        )
        payload = {
            "ref_runs": ref_runs,
            "pairwise_q": pairwise_q,
            "converged_engines": converged,
            "ref_waveforms_sha256": compute_waveforms_sha256(ref_wfs),
            "any_disagree": any_disagree,
            "mandatory_self_conv": mandatory_sc,
            "needs_self_conv": needs_self_conv,
            "elapsed_s": round(effective_elapsed_s, 6),
            "vm_a_watchdog_hours": int(vm_a_watchdog_hours),
            "copack_default_allowed": copack_default_allowed,
        }
        emitted_waveforms = ref_wfs

    elif phase_role == "PHASE_A2_SELFCONV":
        require(isinstance(prior_ref_waveforms, dict), "PHASE_A2_SELFCONV requires prior_ref_waveforms from VM-A")
        for eid in prior_ref_waveforms:
            require(eid in clean_roster, f"prior_ref_waveforms engine {eid!r} not in roster")
        wf_sha = compute_waveforms_sha256(prior_ref_waveforms)
        self_conv_runs: dict[str, dict[str, Any]] = {}
        for eid in sorted(prior_ref_waveforms.keys()):
            if gate_statuses[eid] in DISQUALIFYING_GATE_STATUSES:
                self_conv_runs[eid] = {"self_conv_status": gate_statuses[eid], "self_conv_q": None}
                continue
            sc_rr = exec_fn(eid, "SELF_CONV_TMAX2", 0)
            sc_st = str(sc_rr.get("status", "CRASH"))
            sc_wf = sc_rr.get("waveform")
            if sc_st in CONVERGED_RUN_STATUSES and sc_wf is None:
                sc_st = "MISSING_WAVEFORM"
            sc_q: float | None = None
            if sc_st in CONVERGED_RUN_STATUSES and sc_wf is not None:
                sc_q = _checked_cmp(compare_fn, prior_ref_waveforms[eid], sc_wf, ctx=f"large-sc:{eid}")
            self_conv_runs[eid] = {"self_conv_status": sc_st, "self_conv_q": sc_q}
        payload = {
            "prior_ref_waveforms_sha256": wf_sha,
            "self_conv_runs": self_conv_runs,
        }

    elif phase_role == "PHASE_B_DEFAULT":
        require(isinstance(prior_ref_waveforms, dict), "PHASE_B_DEFAULT requires prior_ref_waveforms from VM-A")
        for eid in prior_ref_waveforms:
            require(eid in clean_roster, f"prior_ref_waveforms engine {eid!r} not in roster")
        wf_sha = compute_waveforms_sha256(prior_ref_waveforms)
        ref_keys = sorted(prior_ref_waveforms.keys())
        default_runs: dict[str, dict[str, Any]] = {}
        for eid in clean_roster:
            gstat = gate_statuses[eid]
            if gstat in DISQUALIFYING_GATE_STATUSES:
                default_runs[eid] = {"gate_status": gstat, "status": "SKIPPED_DISQUALIFIED"}
                continue
            if dedup_map.get(eid, False):
                default_runs[eid] = {"deduplicated": True}
                continue
            dr = exec_fn(eid, "DEFAULT", 0)
            dst = str(dr.get("status", "CRASH"))
            dwf = dr.get("waveform")
            rw = dr.get("wall_s")
            valid_w = float(rw) if _is_pos(rw) else None
            if dst in CONVERGED_RUN_STATUSES and dwf is None:
                dst = "MISSING_WAVEFORM"
            q_vs_ref: dict[str, float] | None = None
            if dst in CONVERGED_RUN_STATUSES and dwf is not None and ref_keys:
                q_vs_ref = {
                    rk: _checked_cmp(compare_fn, dwf, prior_ref_waveforms[rk], ctx=f"large-def:{eid}-{rk}")
                    for rk in ref_keys
                }
            default_runs[eid] = {
                "gate_status": "ELIGIBLE",
                "status": dst,
                "wall_s": valid_w,
                "q_vs_ref_engines": q_vs_ref,
            }
        payload = {
            "prior_ref_waveforms_sha256": wf_sha,
            "copacked_on_vm_a": bool(copacked_on_vm_a),
            "default_runs": default_runs,
            "default_same_as_recommended": dedup_map,
        }

    else:  # PHASE_C_TIMED_EXCLUSIVE (SINGLE_SHOT in seeded randomized order across ALL eligible engines!)
        require(isinstance(prior_ref_waveforms, dict), "PHASE_C_TIMED_EXCLUSIVE requires prior_ref_waveforms from VM-A")
        require(max_calib_retries == 0,
                f"Large PHASE_C_TIMED_EXCLUSIVE forbids in-VM retry (max_calib_retries={max_calib_retries}); "
                "use campaign-level replacement VM on HOST_UNSTABLE to stay within 5h watchdog")
        for eid in prior_ref_waveforms:
            require(eid in clean_roster, f"prior_ref_waveforms engine {eid!r} not in roster")
        wf_sha = compute_waveforms_sha256(prior_ref_waveforms)
        ref_keys = sorted(prior_ref_waveforms.keys())
        runnable = [e for e in clean_roster if gate_statuses[e] not in DISQUALIFYING_GATE_STATUSES]
        exec_order = (
            generate_balanced_rotations(runnable, n_rounds=1, campaign_id=campaign_id, deck_id=did)[0]
            if runnable
            else []
        )
        calib_blocks: list[dict[str, Any]] = []
        raw_runs: dict[str, dict[str, Any]] = {}
        if exec_order:
            attempts = 0
            while True:
                attempts += 1
                c_before = calib_fn()
                attempt_runs: dict[str, dict[str, Any]] = {}
                for eid in exec_order:
                    attempt_runs[eid] = exec_fn(eid, "RECOMMENDED", 0)
                c_after = calib_fn()
                if _is_pos(c_before) and _is_pos(c_after):
                    drift = abs(float(c_after) - float(c_before)) / float(c_before)
                    ok = drift <= MAX_CALIB_DRIFT_FRAC
                    rec_b, rec_a = float(c_before), float(c_after)
                else:
                    drift, ok, rec_b, rec_a = None, False, None, None
                calib_blocks.append({
                    "attempt": attempts,
                    "before": rec_b,
                    "after": rec_a,
                    "drift_frac": round(drift, 5) if drift is not None else None,
                    "accepted": ok,
                })
                raw_runs = attempt_runs
                if ok or attempts > max_calib_retries:
                    break
        else:
            c_val = calib_fn()
            if _is_pos(c_val):
                calib_blocks.append({"attempt": 1, "before": float(c_val), "after": float(c_val), "drift_frac": 0.0, "accepted": True})
            else:
                calib_blocks.append({"attempt": 1, "before": None, "after": None, "drift_frac": None, "accepted": False})

        host_unstable = bool(calib_blocks and not calib_blocks[-1]["accepted"])
        phase_c_runs: dict[str, dict[str, Any]] = {}
        for eid in clean_roster:
            gstat = gate_statuses[eid]
            if gstat in DISQUALIFYING_GATE_STATUSES:
                phase_c_runs[eid] = {"gate_status": gstat, "status": "SKIPPED_DISQUALIFIED"}
                continue
            rr = raw_runs.get(eid, {})
            st = str(rr.get("status", "NOT_RUN"))
            wf = rr.get("waveform")
            rw = rr.get("wall_s")
            valid_w = float(rw) if _is_pos(rw) else None
            if st in CONVERGED_RUN_STATUSES and wf is None:
                st = "MISSING_WAVEFORM"
            elif st in CONVERGED_RUN_STATUSES and valid_w is None:
                st = "INVALID_WALL_TIME"
            q_vs_ref: dict[str, float] | None = None
            if st in CONVERGED_RUN_STATUSES and wf is not None and ref_keys:
                q_vs_ref = {
                    rk: _checked_cmp(compare_fn, wf, prior_ref_waveforms[rk], ctx=f"large-pc:{eid}-{rk}")
                    for rk in ref_keys
                }
            phase_c_runs[eid] = {
                "gate_status": "ELIGIBLE",
                "status": st,
                "wall_s": valid_w,
                "q_vs_ref_engines": q_vs_ref,
            }
        payload = {
            "prior_ref_waveforms_sha256": wf_sha,
            "execution_order": exec_order,
            "calib_blocks": calib_blocks,
            "host_unstable": host_unstable,
            "phase_c_runs": phase_c_runs,
        }

    bundle = {
        "schema_version": OSB4_LARGE_PHASE_SCHEMA,
        "osb_schema": OSB4_REPLAY_SCHEMA,
        "campaign_id": campaign_id,
        "suite_id": suite_id,
        "vm_id": vm_id,
        "track": "large",
        "phase_role": phase_role,
        "deck_id": did,
        "pdk": pdk,
        "roster": clean_roster,
        "lineage_registry_sha256": reg_sha,
        "static_audit": srec,
        "canary_audit": canary_audit,
        "canary_gate_statuses": gate_statuses,
        "payload": payload,
    }
    b_bytes = (canonical_json(bundle) + "\n").encode("utf-8")
    b_sha = _atomic_write_bytes(Path(out_path), b_bytes)
    return {
        "bundle": bundle,
        "bundle_sha256": b_sha,
        "out_path": str(out_path),
        "waveforms": emitted_waveforms,
    }


def _project_q_to_consensus_lineages(
    q_vs_ref: dict[str, float] | None,
    consensus: dict[str, Any],
    *,
    ctx: str,
) -> dict[str, float] | None:
    """Project per-ref-engine distances onto FINAL post-merge surviving consensus lineages (fail-closed)."""
    cons_lins = consensus.get("consensus_lineages") or []
    if not cons_lins:
        return None
    require(isinstance(q_vs_ref, dict), f"missing q_vs_ref_engines dict for converged run ({ctx})")
    out: dict[str, float] = {}
    for lin in cons_lins:
        active = consensus["lineage_audit"][lin]["active_members"]
        require(len(active) > 0, f"consensus lineage {lin!r} has zero active_members ({ctx})")
        qs: list[float] = []
        for m in active:
            require(m in q_vs_ref, f"missing q_vs_ref_engines for surviving consensus member {m!r} ({ctx})")
            v = q_vs_ref[m]
            require(_is_nonneg(v), f"invalid q_vs_ref_engines[{m!r}]={v!r} ({ctx})")
            qs.append(float(v))
        out[lin] = max(qs)
    return out


def merge_osb4_large_phase_bundles(
    *,
    campaign_id: str,
    suite_id: str,
    lineage_path: Path | str,
    out_dir: Path | str,
    deck_phase_bundles: list[dict[str, Path | str | dict[str, Any]]],
    default_same_as_recommended: dict[str, bool] | None = None,
    quarantined_static_audits: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Deterministically merge Large split-phase VM bundles into canonical osb/4 artifacts & self-verify replay."""
    assert_osb4_suite_allowed(suite_id, schema_version=OSB4_REPLAY_SCHEMA)
    require(bool(campaign_id.strip()), "campaign_id must be non-empty")
    lineage_reg, reg_sha = load_lineage_registry(lineage_path)
    reg_engines = lineage_reg["engines"]
    require(isinstance(deck_phase_bundles, list) and len(deck_phase_bundles) > 0,
            "deck_phase_bundles must be a non-empty list")

    def _load(b: Path | str | dict[str, Any]) -> dict[str, Any]:
        if isinstance(b, dict):
            return b
        return strict_json_loads(Path(b).read_text(encoding="utf-8"))

    static_audit_records: list[dict[str, Any]] = []
    seen_decks: set[str] = set()
    campaign_seen_vm_ids: dict[str, tuple[str, str]] = {}  # vm_id -> (deck_id, phase_role)
    campaign_roster: list[str] | None = None
    merged_dedup_map: dict[str, bool] = dict(default_same_as_recommended or {})
    replay_decks: list[dict[str, Any]] = []

    for qrec in (quarantined_static_audits or []):
        require(isinstance(qrec, dict), "quarantined_static_audits entries must be dicts")
        qdid = str(qrec.get("deck_id", "")).strip()
        qpdk = str(qrec.get("pdk", "")).strip().lower()
        qdisp = qrec.get("disposition")
        require(bool(qdid) and bool(qpdk), f"quarantined static audit missing deck_id/pdk: {qrec!r}")
        require(qdid not in seen_decks, f"duplicate quarantined deck_id: {qdid!r}")
        require(
            qdisp in QUARANTINED_ONLY_DISPOSITIONS,
            f"non-quarantined disposition {qdisp!r} forbidden in quarantined_static_audits for {qdid!r}",
        )
        require(qrec.get("zero_simulator_runs") is True and qrec.get("zero_netlist_edits") is True,
                f"Zero-All/Zero-Edit violation on quarantined deck {qdid!r}")
        require(
            qrec.get("audit_version") == OSB4_STATIC_AUDIT_VERSION,
            f"quarantined static_audit audit_version mismatch for {qdid!r}: {qrec.get('audit_version')!r}",
        )
        seen_decks.add(qdid)
        static_audit_records.append(dict(qrec))

    for entry in deck_phase_bundles:
        require("PHASE_A_REFERENCE" in entry and "PHASE_C_TIMED_EXCLUSIVE" in entry,
                "each Large deck merge entry requires PHASE_A_REFERENCE and PHASE_C_TIMED_EXCLUSIVE")
        ba = _load(entry["PHASE_A_REFERENCE"])
        bc = _load(entry["PHASE_C_TIMED_EXCLUSIVE"])
        ba2 = _load(entry["PHASE_A2_SELFCONV"]) if entry.get("PHASE_A2_SELFCONV") is not None else None
        bb = _load(entry["PHASE_B_DEFAULT"]) if entry.get("PHASE_B_DEFAULT") is not None else None

        expected_slots = [
            ("PHASE_A_REFERENCE", ba),
            ("PHASE_A2_SELFCONV", ba2),
            ("PHASE_B_DEFAULT", bb),
            ("PHASE_C_TIMED_EXCLUSIVE", bc),
        ]
        present = [(role, b) for role, b in expected_slots if b is not None]

        did = str(ba["deck_id"])
        pdk = str(ba["pdk"]).strip().lower()
        roster = list(ba["roster"])
        require(did not in seen_decks, f"duplicate deck_id in Large merge: {did!r}")
        seen_decks.add(did)

        if campaign_roster is None:
            campaign_roster = roster
        else:
            require(roster == campaign_roster, f"roster mismatch across Large decks: {roster} != {campaign_roster}")

        base_sha = ba["static_audit"]["deck_sha256"]
        pa = ba["payload"]
        ref_wf_sha = pa.get("ref_waveforms_sha256")
        require(isinstance(ref_wf_sha, dict) and isinstance(ref_wf_sha.get("aggregate"), str),
                f"PHASE_A_REFERENCE missing ref_waveforms_sha256 for {did!r}")

        for expected_role, b in present:
            require(b.get("schema_version") == OSB4_LARGE_PHASE_SCHEMA, f"bad phase schema: {b.get('schema_version')!r}")
            require(b.get("osb_schema") == OSB4_REPLAY_SCHEMA, f"bad osb_schema: {b.get('osb_schema')!r}")
            require(b.get("phase_role") == expected_role,
                    f"phase_role slot mismatch: expected {expected_role!r}, got {b.get('phase_role')!r}")
            require(b.get("campaign_id") == campaign_id,
                    f"campaign_id mismatch across VMs: {b.get('campaign_id')!r} != {campaign_id!r}")
            require(b.get("suite_id") == suite_id, f"suite_id mismatch across VMs: {b.get('suite_id')!r} != {suite_id!r}")
            require(b.get("track") == "large", f"track mismatch in Large merge: {b.get('track')!r}")
            require(b.get("deck_id") == did, f"deck_id mismatch across VMs: {b.get('deck_id')!r} != {did!r}")
            require(str(b.get("pdk", "")).strip().lower() == pdk, f"pdk mismatch across VMs for {did!r}")
            require(list(b.get("roster", [])) == roster, f"roster mismatch across VMs for {did!r}")
            require(b.get("lineage_registry_sha256") == reg_sha, f"LINEAGE.toml SHA mismatch in VM {b.get('vm_id')!r}")
            require(b.get("static_audit", {}).get("deck_sha256") == base_sha,
                    f"deck_sha256 drift across split VMs for {did!r}")
            require(
                b.get("static_audit", {}).get("audit_version") == OSB4_STATIC_AUDIT_VERSION,
                f"audit_version mismatch in {expected_role}: {b.get('static_audit', {}).get('audit_version')!r} != {OSB4_STATIC_AUDIT_VERSION!r}",
            )
            vid = str(b.get("vm_id", "")).strip()
            require(bool(vid), f"missing vm_id in {expected_role}")
            if vid in campaign_seen_vm_ids:
                prev_did, prev_role = campaign_seen_vm_ids[vid]
                # Only legal shared vm_id is PHASE_B_DEFAULT co-packed on the SAME deck's VM-A when mechanically allowed!
                pa_elapsed_s = pa.get("elapsed_s")
                pa_wd_h = pa.get("vm_a_watchdog_hours")
                recomp_copack = (
                    _is_nonneg(pa_elapsed_s)
                    and isinstance(pa_wd_h, int)
                    and not isinstance(pa_wd_h, bool)
                    and pa_wd_h >= 2
                    and can_copack_large_default_on_vm_a(
                        float(pa_elapsed_s) / 3600.0,
                        n_engines=len(roster),
                        vm_a_watchdog_hours=pa_wd_h,
                    )
                )
                copack_ok = (
                    prev_did == did
                    and expected_role == "PHASE_B_DEFAULT"
                    and prev_role == "PHASE_A_REFERENCE"
                    and bool(b.get("payload", {}).get("copacked_on_vm_a"))
                    and recomp_copack
                )
                require(copack_ok, f"duplicate vm_id {vid!r} across ({prev_did}/{prev_role} & {did}/{expected_role})")
            else:
                campaign_seen_vm_ids[vid] = (did, expected_role)

            # Verify canary_audit consistency with canary_gate_statuses (fail-closed!)
            ca = b.get("canary_audit")
            cg = b.get("canary_gate_statuses")
            require(isinstance(ca, dict) and isinstance(cg, dict), f"missing canary audit/gate dicts in {expected_role}")
            for eid in roster:
                require(eid in ca and eid in cg, f"missing canary entry for {eid!r} in {expected_role}")
                has_pdk = bool(reg_engines[eid].get("model_backends", {}).get(pdk))
                if not has_pdk:
                    require(cg[eid] == "UNSUPPORTED_PDK", f"unsupported engine {eid!r} has wrong gate {cg[eid]!r}")
                else:
                    passed = ca[eid].get("passed")
                    require(isinstance(passed, bool), f"canary_audit[{eid!r}].passed must be bool in {expected_role}")
                    want_g = "ELIGIBLE" if passed else "CANARY_DISQUALIFIED"
                    require(cg[eid] == want_g, f"canary_audit vs canary_gate_statuses mismatch for {eid!r} in {expected_role}")

            # Cryptographic waveform provenance binding for all downstream phases
            if expected_role != "PHASE_A_REFERENCE":
                got_wf_sha = b.get("payload", {}).get("prior_ref_waveforms_sha256")
                require(
                    got_wf_sha == ref_wf_sha,
                    f"prior_ref_waveforms_sha256 mismatch in {expected_role} for {did!r} (forged or cross-VM waveforms!)",
                )

        # Irreversible cross-VM disqualification union (preserving UNSUPPORTED_PDK for unsupported PDKs!)
        global_gate: dict[str, str] = {}
        for eid in roster:
            if not reg_engines[eid].get("model_backends", {}).get(pdk):
                global_gate[eid] = "UNSUPPORTED_PDK"
            elif any(b["canary_gate_statuses"][eid] == "CANARY_DISQUALIFIED" for _, b in present):
                global_gate[eid] = "CANARY_DISQUALIFIED"
            else:
                global_gate[eid] = "ELIGIBLE"

        global_disq = {e for e, g in global_gate.items() if g in DISQUALIFYING_GATE_STATUSES}

        # Mechanically recompute self-convergence trigger from pairwise_q + mandatory_self_conv!
        pairwise_q_clean: dict[str, float] = {}
        any_disagree_clean = False
        for k, v in (pa.get("pairwise_q") or {}).items():
            a, b_e = k.split("|", 1)
            if a not in global_disq and b_e not in global_disq:
                pairwise_q_clean[k] = v
                if float(v) > CONSENSUS_AGREE_THRESHOLD:
                    any_disagree_clean = True

        # Mechanically derive converged_surviving strictly from ref_runs (never trust claimed converged_engines!)
        converged_surviving = [
            e for e in roster
            if e not in global_disq and (pa.get("ref_runs") or {}).get(e, {}).get("ref_status") in CONVERGED_RUN_STATUSES
        ]
        mandatory_sc = bool(pa.get("mandatory_self_conv", False))
        needs_sc = bool((any_disagree_clean or mandatory_sc) and converged_surviving)
        if needs_sc:
            require(ba2 is not None, f"deck {did!r} triggered self-convergence but PHASE_A2_SELFCONV bundle is missing")
            sc_map = ba2["payload"].get("self_conv_runs") or {}
            for eid in converged_surviving:
                require(eid in sc_map, f"PHASE_A2_SELFCONV missing converged engine {eid!r} on {did!r}")

        ref_runs: dict[str, dict[str, Any]] = {}
        for eid in roster:
            if eid in global_disq:
                ref_runs[eid] = {"gate_status": global_gate[eid], "ref_status": "SKIPPED_DISQUALIFIED"}
            else:
                rr = dict(pa["ref_runs"][eid])
                if ba2 is not None and eid in (ba2["payload"].get("self_conv_runs") or {}):
                    sc = ba2["payload"]["self_conv_runs"][eid]
                    rr["self_conv_status"] = sc["self_conv_status"]
                    if sc.get("self_conv_q") is not None:
                        rr["self_conv_q"] = sc["self_conv_q"]
                ref_runs[eid] = rr

        # Compute authoritative FINAL post-merge consensus BEFORE projecting VM-B / VM-C q_vs_ref_engines!
        pq_tuples = {tuple(k.split("|", 1)): v for k, v in pairwise_q_clean.items()}
        final_consensus = evaluate_osb4_consensus(
            deck_id=did,
            pdk=pdk,
            lineage_registry=lineage_reg,
            engine_runs=ref_runs,
            pairwise_q=pq_tuples,
            force_self_conv_audit=mandatory_sc,
        )

        # Verify VM-C seeded execution_order AND strict single-attempt calib_blocks (no in-VM retry on Large!)
        pc = bc["payload"]
        pc_calibs = pc.get("calib_blocks")
        require(
            isinstance(pc_calibs, list) and len(pc_calibs) == 1,
            f"Large PHASE_C_TIMED_EXCLUSIVE requires exactly 1 calib_blocks entry (no in-VM retry), got {len(pc_calibs) if isinstance(pc_calibs, list) else type(pc_calibs).__name__}",
        )
        vm_c_runnable = [e for e in roster if bc["canary_gate_statuses"][e] not in DISQUALIFYING_GATE_STATUSES]
        want_order = (
            generate_balanced_rotations(vm_c_runnable, n_rounds=1, campaign_id=campaign_id, deck_id=did)[0]
            if vm_c_runnable
            else []
        )
        require(
            pc.get("execution_order") == want_order,
            f"PHASE_C_TIMED_EXCLUSIVE execution_order mismatch on {did!r}: {pc.get('execution_order')} != {want_order}",
        )

        # Project VM-C per-engine distances onto FINAL post-merge consensus lineages (strip forged max_q_vs_consensus!)
        phase_c_runs: dict[str, dict[str, Any]] = {}
        for eid in roster:
            if eid in global_disq:
                phase_c_runs[eid] = {"gate_status": global_gate[eid], "status": "SKIPPED_DISQUALIFIED"}
                continue
            pr = dict(pc["phase_c_runs"][eid])
            pr.pop("max_q_vs_consensus", None)
            q_ref = pr.pop("q_vs_ref_engines", None)
            if pr.get("status") in CONVERGED_RUN_STATUSES:
                pr["q_vs_consensus_lineages"] = _project_q_to_consensus_lineages(
                    q_ref, final_consensus, ctx=f"large-merge-pc:{did}:{eid}"
                )
            else:
                pr["q_vs_consensus_lineages"] = None
            phase_c_runs[eid] = pr

        # Handle PHASE_B_DEFAULT (allowing bb is None iff ALL eligible engines are declared deduplicated!)
        default_runs: dict[str, dict[str, Any]] = {}
        if bb is None:
            non_disq = [e for e in roster if e not in global_disq]
            require(
                all(merged_dedup_map.get(e) is True for e in non_disq),
                f"deck {did!r} omitted PHASE_B_DEFAULT bundle while non-deduplicated eligible engines exist",
            )
            for eid in roster:
                if eid in global_disq:
                    default_runs[eid] = {"gate_status": global_gate[eid], "status": "SKIPPED_DISQUALIFIED"}
                else:
                    default_runs[eid] = {"deduplicated": True}
        else:
            pb = bb["payload"]
            for k, v in (pb.get("default_same_as_recommended") or {}).items():
                require(isinstance(v, bool), f"default_same_as_recommended[{k!r}] must be strict bool, got {v!r}")
                if k in merged_dedup_map:
                    require(merged_dedup_map[k] == v, f"inconsistent default_same_as_recommended[{k!r}] across decks")
                else:
                    merged_dedup_map[k] = v
            for eid in roster:
                if eid in global_disq:
                    default_runs[eid] = {"gate_status": global_gate[eid], "status": "SKIPPED_DISQUALIFIED"}
                    continue
                dr = dict(pb["default_runs"][eid])
                dr.pop("max_q_vs_consensus", None)
                if dr.get("deduplicated") is True:
                    default_runs[eid] = {"deduplicated": True}
                else:
                    q_ref = dr.pop("q_vs_ref_engines", None)
                    if dr.get("status") in CONVERGED_RUN_STATUSES:
                        dr["q_vs_consensus_lineages"] = _project_q_to_consensus_lineages(
                            q_ref, final_consensus, ctx=f"large-merge-def:{did}:{eid}"
                        )
                    else:
                        dr["q_vs_consensus_lineages"] = None
                    default_runs[eid] = dr

        static_audit_records.append(dict(ba["static_audit"]))
        replay_decks.append({
            "deck_id": did,
            "pdk": pdk,
            "mandatory_self_conv": mandatory_sc,
            "calib_blocks": list(pc["calib_blocks"]),
            "host_unstable": bool(pc["host_unstable"]),
            "ref_runs": ref_runs,
            "pairwise_q": pairwise_q_clean,
            "phase_c_runs": phase_c_runs,
            "default_runs": default_runs,
        })

    assert campaign_roster is not None
    out_p = Path(out_dir)
    out_p.mkdir(parents=True, exist_ok=True)
    replay_inputs_obj = {
        "schema_version": OSB4_REPLAY_SCHEMA,
        "campaign_id": campaign_id,
        "suite_id": suite_id,
        "track": "large",
        "lineage_registry_sha256": reg_sha,
        "roster": campaign_roster,
        "default_same_as_recommended": merged_dedup_map,
        "static_audit_records": static_audit_records,
        "decks": replay_decks,
    }
    replay_inputs_path = out_p / "replay_inputs.json"
    replay_inputs_sha = _atomic_write_bytes(replay_inputs_path, (canonical_json(replay_inputs_obj) + "\n").encode("utf-8"))

    generated = replay_osb4_from_files(replay_inputs_path, lineage_path=lineage_path, published_dir=None)
    summary_sha = _atomic_write_bytes(out_p / "SUMMARY.md", generated["summary_md"].encode("utf-8"))
    static_sha = _atomic_write_bytes(out_p / "STATIC_AUDIT.md", generated["static_audit_md"].encode("utf-8"))
    report_sha = _atomic_write_bytes(out_p / "consensus_report.json", generated["report_json"].encode("utf-8"))

    verified = replay_osb4_from_files(replay_inputs_path, lineage_path=lineage_path, published_dir=out_p)
    require(verified["report_sha256"] == generated["report_sha256"], "Large merge self-replay SHA mismatch")

    return {
        "suite_id": suite_id,
        "n_decks": len(replay_decks),
        "self_replay_verified": True,
        "verified_replay": verified,
        "artifacts_sha256": {
            "replay_inputs.json": replay_inputs_sha,
            "SUMMARY.md": summary_sha,
            "STATIC_AUDIT.md": static_sha,
            "consensus_report.json": report_sha,
        },
        "out_dir": str(out_p),
    }
