# SPDX-License-Identifier: Apache-2.0
"""osb/4 Deterministic Replay Gate & Evidence Integrity Verifier.

Hardened against 4-party adversarial code review (Carbon, Codex Fast, Opus 5.6):
- Enforces `assert_osb4_suite_allowed(suite_id)` (refuses frozen `sky130-core-v0.3`) and
  requires explicit `lineage_registry_sha256` matching on-disk `LINEAGE.toml`.
- Mandatory complete `static_audit_records`: unique `deck_id`s, Zero-All + Zero-Edit flags,
  every scored deck MUST exist in `static_audit_records` as `CORE`/`CHALLENGE_HIGH_Z` with
  matching `pdk`, and `STATIC_AUDIT.md` is ALWAYS byte-verified against `published_dir`.
- Recomputes `host_unstable` mechanically from raw `calib_blocks` (`MAX_CALIB_DRIFT_FRAC = 0.05`,
  fail-closed on None/NaN/<=0 probes) — never trusts pre-computed `host_unstable` flags!
- Recomputes `default_rows` mechanically from raw `default_runs` + consensus + irreversible
  disqualifications (or copies `phase_c_scored` when `deduplicated=True`) — never blindly trusts
  pre-baked `default_rows` verdicts!
- True raw-bytes equality (`read_bytes() == expected.encode("utf-8")`) catches LF->CRLF tampering.
"""
from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any

from .aws_run_v04 import assert_osb4_suite_allowed
from .consensus import (
    CONTESTANT_PASS_THRESHOLD,
    evaluate_osb4_consensus,
    load_lineage_registry,
    score_phase_c_against_consensus,
)
from .schema import assert_clean_public_text, require, sha256_canonical, strict_json_loads
from .static_audit import STATIC_DISPOSITIONS, render_static_audit_md
from .v04_exec import (
    MAX_CALIB_DRIFT_FRAC,
    compute_identical_pass_pairwise_matrix,
    render_osb4_summary_md,
)

OSB4_REPLAY_SCHEMA = "osb/4"
ADMITTED_STATIC_DISPOSITIONS = frozenset({"CORE", "CHALLENGE_HIGH_Z"})


def _is_valid_pos(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) and v > 0.0


def _parse_pairwise_q_json(raw_map: dict[str, Any]) -> dict[tuple[str, str], float]:
    """Decode canonical JSON `"engineA|engineB": q` dict into `(a, b) -> float`."""
    require(isinstance(raw_map, dict), "pairwise_q must be JSON object")
    out: dict[tuple[str, str], float] = {}
    for k, v in raw_map.items():
        require(isinstance(k, str) and k.count("|") == 1, f"bad pairwise_q key {k!r}; expected exact single '|'")
        a, b = k.split("|", 1)
        require(bool(a) and bool(b), f"empty engine name in pairwise_q key {k!r}")
        out[(a, b)] = v
    return out


def _recompute_calib_and_host_unstable(calib_blocks: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], bool]:
    """Recompute block acceptance & host_unstable strictly from raw calib probe before/after readings.

    Fail-closed: `calib_blocks` MUST be a non-empty list (missing/empty cannot silently pass as STABLE!).
    """
    require(isinstance(calib_blocks, list) and len(calib_blocks) > 0, "calib_blocks must be a non-empty list")
    recomputed: list[dict[str, Any]] = []
    for idx, blk in enumerate(calib_blocks, start=1):
        require(isinstance(blk, dict), f"calib_blocks[{idx - 1}] must be object")
        before = blk.get("before")
        after = blk.get("after")
        if _is_valid_pos(before) and _is_valid_pos(after):
            drift = abs(float(after) - float(before)) / float(before)
            accepted = drift <= MAX_CALIB_DRIFT_FRAC
            recomputed.append({
                "attempt": idx,
                "before": float(before),
                "after": float(after),
                "drift_frac": round(drift, 5),
                "accepted": accepted,
            })
        else:
            recomputed.append({
                "attempt": idx,
                "before": None,
                "after": None,
                "drift_frac": None,
                "accepted": False,
            })
    host_unstable = bool(recomputed and not recomputed[-1]["accepted"])
    return recomputed, host_unstable


def replay_osb4_campaign(
    replay_inputs: dict[str, Any],
    *,
    lineage_path: Path | str,
    published_dir: Path | str | None = None,
) -> dict[str, Any]:
    """Deterministically regenerate all osb/4 artifacts from replay_inputs + LINEAGE.toml.

    If `published_dir` is provided, enforces exact raw-byte match (`read_bytes()`) against:
      - `SUMMARY.md`
      - `STATIC_AUDIT.md`
      - `consensus_report.json`
    """
    require(
        replay_inputs.get("schema_version") == OSB4_REPLAY_SCHEMA,
        f"replay_inputs schema_version must be {OSB4_REPLAY_SCHEMA!r}",
    )
    suite_id = str(replay_inputs.get("suite_id", ""))
    require(bool(suite_id), "replay_inputs missing suite_id")
    assert_osb4_suite_allowed(suite_id, schema_version=OSB4_REPLAY_SCHEMA)

    roster = replay_inputs.get("roster")
    require(isinstance(roster, list) and len(roster) > 0, "replay_inputs missing non-empty roster")
    clean_roster = sorted(set(roster))
    require(len(clean_roster) == len(roster), "replay_inputs roster contains duplicates")

    lineage_reg, reg_sha = load_lineage_registry(lineage_path)
    expected_reg_sha = replay_inputs.get("lineage_registry_sha256")
    require(
        isinstance(expected_reg_sha, str) and expected_reg_sha == reg_sha,
        f"LINEAGE.toml SHA missing or mismatch: inputs={expected_reg_sha!r} != disk={reg_sha!r}",
    )

    # 1) Mandatory complete static_audit_records (cannot be omitted to skip Zero-All checks!)
    static_records = replay_inputs.get("static_audit_records")
    require(
        isinstance(static_records, list) and len(static_records) > 0,
        "replay_inputs requires non-empty static_audit_records (Zero-All audit cannot be omitted)",
    )
    static_by_id: dict[str, dict[str, Any]] = {}
    for sr in static_records:
        require(isinstance(sr, dict), "static_audit_records entry must be object")
        sdid = str(sr.get("deck_id", ""))
        require(bool(sdid), "static_audit_records entry missing deck_id")
        require(sdid not in static_by_id, f"duplicate deck_id in static_audit_records: {sdid!r}")
        disp = sr.get("disposition")
        require(disp in STATIC_DISPOSITIONS, f"unknown static disposition: {disp!r}")
        require(sr.get("zero_simulator_runs") is True, f"deck {sdid!r} violated Zero-All invariant")
        require(sr.get("zero_netlist_edits") is True, f"deck {sdid!r} violated Zero-Edit invariant")
        static_by_id[sdid] = sr
    static_md = render_static_audit_md(static_records, suite_id=suite_id)

    # 2) Recompute consensus, calib host_unstable, Phase C, and Phase B DEFAULT for EVERY admitted deck
    decks_in = replay_inputs.get("decks")
    require(isinstance(decks_in, list) and len(decks_in) > 0, "replay_inputs missing non-empty decks list")

    dedup_declared = replay_inputs.get("default_same_as_recommended") or {}
    require(isinstance(dedup_declared, dict), "default_same_as_recommended must be object")

    seen_decks: set[str] = set()
    replayed_decks: list[dict[str, Any]] = []
    for d in decks_in:
        did = str(d.get("deck_id", ""))
        require(bool(did), "deck entry missing deck_id")
        require(did not in seen_decks, f"duplicate deck_id in replay_inputs: {did!r}")
        seen_decks.add(did)

        require(did in static_by_id, f"scored deck {did!r} missing from static_audit_records")
        srec = static_by_id[did]
        require(
            srec["disposition"] in ADMITTED_STATIC_DISPOSITIONS,
            f"quarantined/rejected deck {did!r} ({srec['disposition']}) illegally admitted into scored decks",
        )
        pdk = str(d.get("pdk", "")).strip().lower()
        require(bool(pdk), f"deck {did!r} missing pdk")
        require(
            pdk == str(srec.get("pdk", "")).strip().lower(),
            f"deck {did!r} pdk mismatch between scored deck ({pdk!r}) and static_audit_records ({srec.get('pdk')!r})",
        )

        pairwise_q = _parse_pairwise_q_json(d.get("pairwise_q") or {})
        cons = evaluate_osb4_consensus(
            deck_id=did,
            pdk=pdk,
            lineage_registry=lineage_reg,
            engine_runs=d.get("ref_runs") or {},
            pairwise_q=pairwise_q,
            force_self_conv_audit=bool(d.get("mandatory_self_conv", False)),
        )

        # Mechanically recompute host_unstable from raw calib_blocks (never trust caller flag!)
        recomp_calib, host_unstable = _recompute_calib_and_host_unstable(d.get("calib_blocks") or [])
        if "host_unstable" in d:
            require(
                bool(d["host_unstable"]) == host_unstable,
                f"deck {did!r} host_unstable flag ({d['host_unstable']}) disagrees with calib_blocks ({host_unstable})",
            )

        phase_c_scored = score_phase_c_against_consensus(
            cons,
            lineage_reg,
            d.get("phase_c_runs") or {},
            roster=clean_roster,
            pass_threshold=CONTESTANT_PASS_THRESHOLD,
        )
        phase_c_scored["timing_status"] = "HOST_UNSTABLE" if host_unstable else "STABLE"
        if host_unstable:
            phase_c_scored["neutral_baseline_s"] = None
            for r in phase_c_scored["rows"].values():
                r["relative_to_median_pass_lineage"] = None

        # Mechanically recompute DEFAULT verdicts from raw `default_runs` (zero trust in pre-baked verdicts!)
        raw_default_runs = d.get("default_runs")
        require(isinstance(raw_default_runs, dict), f"deck {did!r} missing raw default_runs dict")
        non_dedup_inputs: dict[str, dict[str, Any]] = {}
        dedup_engines: set[str] = set()
        for eid in clean_roster:
            drun = raw_default_runs.get(eid)
            if isinstance(drun, dict) and drun.get("deduplicated") is True:
                require(
                    dedup_declared.get(eid) is True,
                    f"deck {did!r} engine {eid!r} claims deduplicated=True without default_same_as_recommended[{eid!r}]=True",
                )
                dedup_engines.add(eid)
            elif drun is not None:
                non_dedup_inputs[eid] = drun

        non_dedup_roster = [e for e in clean_roster if e not in dedup_engines]
        default_scored = (
            score_phase_c_against_consensus(
                cons,
                lineage_reg,
                non_dedup_inputs,
                roster=non_dedup_roster,
                pass_threshold=CONTESTANT_PASS_THRESHOLD,
            )
            if non_dedup_roster
            else {"rows": {}}
        )
        default_rows: dict[str, dict[str, Any]] = {}
        for eid in clean_roster:
            if eid in dedup_engines:
                rc_r = phase_c_scored["rows"][eid]
                default_rows[eid] = {
                    "verdict": rc_r["verdict"],
                    "deduplicated": True,
                    "wall_s": rc_r["wall_s"],
                    "max_q_vs_consensus": rc_r["max_q_vs_consensus"],
                }
            else:
                dr_r = default_scored["rows"][eid]
                default_rows[eid] = {
                    "verdict": dr_r["verdict"],
                    "deduplicated": False,
                    "wall_s": dr_r["wall_s"],
                    "max_q_vs_consensus": dr_r["max_q_vs_consensus"],
                }

        replayed_decks.append({
            "deck_id": did,
            "pdk": pdk,
            "host_unstable": host_unstable,
            "calib_blocks": recomp_calib,
            "consensus": cons,
            "phase_c_scored": phase_c_scored,
            "default_rows": default_rows,
        })

    # 3) Regenerate pairwise matrix, SUMMARY.md, and canonical consensus_report.json
    pairwise_matrix = compute_identical_pass_pairwise_matrix(replayed_decks, engines=clean_roster)
    summary_md = render_osb4_summary_md(replayed_decks, suite_id=suite_id, engines=clean_roster)
    report_obj = {
        "schema_version": OSB4_REPLAY_SCHEMA,
        "suite_id": suite_id,
        "lineage_registry_sha256": reg_sha,
        "roster": clean_roster,
        "pairwise_matrix": pairwise_matrix,
        "decks": replayed_decks,
    }
    report_json = json.dumps(report_obj, indent=2, sort_keys=True) + "\n"
    assert_clean_public_text(report_json)

    # 4) Exact raw-bytes verification against published_dir (catches LF->CRLF and any 1-byte edit!)
    if published_dir is not None:
        pdir = Path(published_dir)
        require(pdir.is_dir(), f"published_dir not found: {pdir}")

        for fname, expected_str in (
            ("SUMMARY.md", summary_md),
            ("STATIC_AUDIT.md", static_md),
            ("consensus_report.json", report_json),
        ):
            fp = pdir / fname
            require(fp.is_file(), f"missing published {fname} in {pdir}")
            require(
                fp.read_bytes() == expected_str.encode("utf-8"),
                f"{fname} byte-identity mismatch during osb/4 replay",
            )

    return {
        "schema_version": OSB4_REPLAY_SCHEMA,
        "suite_id": suite_id,
        "lineage_registry_sha256": reg_sha,
        "summary_md": summary_md,
        "static_audit_md": static_md,
        "report_json": report_json,
        "report_sha256": sha256_canonical(report_obj),
        "n_decks": len(replayed_decks),
    }


def replay_osb4_from_files(
    inputs_path: Path | str,
    *,
    lineage_path: Path | str,
    published_dir: Path | str | None = None,
) -> dict[str, Any]:
    """Load replay_inputs.json strictly (rejecting NaN/Inf/duplicate keys) and replay."""
    p = Path(inputs_path)
    require(p.is_file(), f"replay inputs file not found: {p}")
    data = strict_json_loads(p.read_text(encoding="utf-8"))
    return replay_osb4_campaign(data, lineage_path=lineage_path, published_dir=published_dir)
