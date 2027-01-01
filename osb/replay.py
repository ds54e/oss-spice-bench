# SPDX-License-Identifier: Apache-2.0
"""osb/3 mandatory CI publication gate: deterministic byte-identical replay from public inputs + raw evidence."""
from __future__ import annotations

from pathlib import Path
from typing import Any

from .audit import render_admission_audit
from .report import render_4view_summary
from .schema import (
    canonical_json,
    load_ledger_with_phase1,
    load_oracle_registry_with_raw,
    require,
    validate_adapter_config,
    validate_temporal_lock,
    validate_version_ids,
)
from .score import (
    accuracy_margin_summary,
    dolan_more_profile,
    leave_one_oracle_out_sensitivity,
    normalize_cross_vm_timings,
    pairwise_identical_pass_matrix,
    select_verified_core_decks,
    self_excluded_voters,
    worst_case_accuracy_q,
)


def replay_campaign(
    *,
    meta: dict[str, Any],
    ledger_path: Path,
    adapters: dict[str, dict[str, Any]],
    adapter_commit_ts: dict[str, int],
    ledger_lock_ts: int,
    raw_pair_blocks: list[dict[str, Any]],
    raw_verdicts_rec: list[dict[str, Any]],
    raw_verdicts_default: list[dict[str, Any]],
    phase1_path: Path | None = None,
    oracle_registry_path: Path | None = None,
    n_target: int = 8,
    min_full_suite: int = 6,
    anchor_engine: str = "ngspice-47",
    audit_rel_path: str | None = None,
) -> dict[str, Any]:
    """Deterministically regenerate ALL Layer 2 & Layer 3 outputs solely from public inputs + raw logs."""
    validate_version_ids(meta)
    for cfg in adapters.values():
        validate_adapter_config(cfg)
    validate_temporal_lock(adapter_commit_ts, ledger_lock_ts)

    oracle_raw = None
    if oracle_registry_path is not None:
        _, oracle_raw, recomputed_oid = load_oracle_registry_with_raw(oracle_registry_path)
        require(
            meta.get("oracle_id") == recomputed_oid,
            f"meta oracle_id ({meta.get('oracle_id')}) != recomputed ({recomputed_oid})",
        )

    ledger = load_ledger_with_phase1(ledger_path, phase1_path, oracle_registry_path)
    admission = select_verified_core_decks(ledger, n_target=n_target, min_full_suite=min_full_suite)
    admitted_ids = set(admission["admitted_ids"])
    agreeing_by_deck = {
        cid: admission["dispositions"][cid]["agreeing_oracles"]
        for cid in admitted_ids
    }

    def _tally_verdicts(rows: list[dict[str, Any]]):
        cov: dict[str, dict[str, int]] = {}
        pass_sets: dict[str, set[str]] = {}
        elig_sets: dict[str, set[str]] = {}
        q_map: dict[str, dict[str, float]] = {}
        short_rt: set[str] = set()
        for r in rows:
            d = r["deck_id"]
            if d not in admitted_ids:
                continue
            eng = r["engine_id"]
            c = cov.setdefault(eng, {
                "eligible": 0, "pass": 0, "wrong_answer": 0,
                "oracle_ineligible": 0, "canary_disqualified": 0, "fail_other": 0,
            })
            pass_sets.setdefault(eng, set())
            elig_sets.setdefault(eng, set())
            q_map.setdefault(eng, {})

            voters = self_excluded_voters(agreeing_by_deck[d], eng)
            if not voters:
                c["oracle_ineligible"] += 1
                continue
            c["eligible"] += 1
            elig_sets[eng].add(d)
            st = r["status"]
            if st == "PASS":
                wq = worst_case_accuracy_q(r.get("per_oracle_q") or {}, voters)
                if wq is not None and wq <= 1.0:
                    c["pass"] += 1
                    pass_sets[eng].add(d)
                    q_map[eng][d] = wq
                    if r.get("short_runtime"):
                        short_rt.add(d)
                else:
                    c["wrong_answer"] += 1
            elif st == "WRONG_ANSWER":
                c["wrong_answer"] += 1
            elif st == "CANARY_DISQUALIFIED":
                c["canary_disqualified"] += 1
            else:
                c["fail_other"] += 1
        return cov, pass_sets, elig_sets, q_map, sorted(short_rt)

    cov_rec, pass_rec, elig_rec, q_rec, short_rt = _tally_verdicts(raw_verdicts_rec)
    cov_def, _, _, _, _ = _tally_verdicts(raw_verdicts_default)

    anchor_passed_decks = pass_rec.get(anchor_engine, set())
    valid_blocks = []
    for blk in raw_pair_blocks:
        did = blk["deck_id"]
        if did not in admitted_ids:
            continue
        if not self_excluded_voters(agreeing_by_deck[did], anchor_engine):
            continue
        if anchor_engine in pass_rec and did not in anchor_passed_decks:
            continue
        tstat = blk.get("timing_status")
        if tstat is not None and tstat != "ANCHORED_PAIR":
            continue
        ng_ws = blk.get("anchor_walls_s") or []
        e_ws = blk.get("contestant_walls_s") or []
        if len(ng_ws) < 4 or len(e_ws) != len(ng_ws):
            continue
        valid_blocks.append(blk)

    normalization = normalize_cross_vm_timings(valid_blocks, anchor_engine=anchor_engine)
    anchored_decks = sorted(
        d for d, info in normalization["deck_anchor"].items()
        if info["status"] == "ANCHORED"
    )

    dm = dolan_more_profile(
        normalization["normalized_times_s"],
        anchored_decks,
        pass_rec,
        eligible_by_engine=elig_rec,
    )
    pw = pairwise_identical_pass_matrix(normalization["normalized_times_s"], pass_rec, anchored_decks)
    am = accuracy_margin_summary(q_rec)
    looo = leave_one_oracle_out_sensitivity(ledger, n_target=n_target)

    eff_audit_rel = audit_rel_path if audit_rel_path is not None else meta.get("audit_rel_path")
    summary_md = render_4view_summary(
        meta=meta,
        admission=admission,
        normalization=normalization,
        dolan_more=dm,
        coverage_rec=cov_rec,
        coverage_default=cov_def,
        pairwise=pw,
        acc_margin=am,
        short_runtime_decks=short_rt,
        ledger_entries=ledger,
        audit_rel_path=eff_audit_rel,
    )

    audit_md = None
    if oracle_raw is not None:
        audit_md = render_admission_audit(
            ledger,
            admission,
            oracle_raw,
            lock_ref=str(meta.get("lock_ref") or "v0.3-ledger-lock"),
            lock_commit=str(meta.get("lock_commit") or "unknown"),
        )

    return {
        "meta": meta,
        "admission": admission,
        "normalization": normalization,
        "dolan_more": dm,
        "coverage_recommended": cov_rec,
        "coverage_default": cov_def,
        "pairwise_matrix": pw,
        "accuracy_margin": am,
        "looo_sensitivity": looo,
        "summary_md": summary_md,
        "admission_audit_md": audit_md,
    }


def _published_json_artifacts(replayed: dict[str, Any]) -> list[tuple[str, Any]]:
    return [
        ("admission.json", replayed["admission"]),
        ("normalization.json", replayed["normalization"]),
        ("dolan_more.json", replayed["dolan_more"]),
        ("coverage_taxonomy.json", {
            "recommended": replayed["coverage_recommended"],
            "default": replayed["coverage_default"],
        }),
        ("pairwise_matrix.json", replayed["pairwise_matrix"]),
        ("accuracy_margin.json", replayed["accuracy_margin"]),
        ("looo_sensitivity.json", replayed["looo_sensitivity"]),
    ]


def write_published_artifacts(
    replayed: dict[str, Any],
    published_dir: Path,
    *,
    audit_out_path: Path | None = None,
) -> None:
    """Persist all 7 derived Layer-2/3 JSON artifacts + SUMMARY.md (+ optional ADMISSION_AUDIT.md) byte-canonically."""
    published_dir.mkdir(parents=True, exist_ok=True)
    for fname, obj in _published_json_artifacts(replayed):
        (published_dir / fname).write_bytes((canonical_json(obj) + "\n").encode("utf-8"))
    (published_dir / "SUMMARY.md").write_bytes(replayed["summary_md"].encode("utf-8"))
    if replayed.get("admission_audit_md") is not None:
        target = audit_out_path if audit_out_path is not None else (published_dir / "ADMISSION_AUDIT.md")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(replayed["admission_audit_md"].encode("utf-8"))


def assert_replay_matches_published(
    replayed: dict[str, Any],
    published_dir: Path,
    *,
    audit_path: Path | None = None,
) -> None:
    """Fail-closed CI gate asserting TRUE raw-byte identity across ALL 7 JSONs + SUMMARY.md + ADMISSION_AUDIT.md."""
    for fname, obj in _published_json_artifacts(replayed):
        p = published_dir / fname
        require(p.is_file(), f"missing published artifact: {fname}")
        expected_bytes = (canonical_json(obj) + "\n").encode("utf-8")
        require(p.read_bytes() == expected_bytes, f"osb replay byte mismatch in {fname}")

    md_p = published_dir / "SUMMARY.md"
    require(md_p.is_file(), "missing published artifact: SUMMARY.md")
    require(md_p.read_bytes() == replayed["summary_md"].encode("utf-8"), "osb replay byte mismatch in SUMMARY.md")

    if replayed.get("admission_audit_md") is not None:
        ap = audit_path if audit_path is not None else (published_dir / "ADMISSION_AUDIT.md")
        require(ap.is_file(), f"missing published audit artifact: {ap}")
        require(
            ap.read_bytes() == replayed["admission_audit_md"].encode("utf-8"),
            f"osb replay byte mismatch in {ap.name}",
        )
