# SPDX-License-Identifier: Apache-2.0
"""osb/3 Pair-VM execution scheduler (ABBA 1w+4m RECOMMENDED + 1-shot DEFAULT, zero K=4 sweep)."""
from __future__ import annotations

import hashlib
import json
import statistics
from pathlib import Path
from typing import Any

from . import OSB_SCHEMA_VERSION
from .schema import canonical_json, is_valid_nonneg_number, is_valid_pos_number, require

SHORT_RUNTIME_THRESHOLD_S = 10.0


def build_abba_schedule(anchor_engine: str, contestant_engine: str, *, repeats: int = 4) -> list[dict[str, Any]]:
    """Deterministic ABBA paired schedule: 1 uncounted warmup pair + N measured AB/BA alternating pairs."""
    require(repeats >= 4 and repeats % 2 == 0, "repeats must be an even integer >= 4")
    steps: list[dict[str, Any]] = [
        {"phase": "warmup", "pair_index": 0, "engine_id": anchor_engine},
        {"phase": "warmup", "pair_index": 0, "engine_id": contestant_engine},
    ]
    for i in range(1, repeats + 1):
        order = (anchor_engine, contestant_engine) if (i % 2 == 1) else (contestant_engine, anchor_engine)
        for eng in order:
            steps.append({"phase": "measured", "pair_index": i, "engine_id": eng})
    return steps


def _merge_worst_q(runs: list[dict[str, Any]]) -> dict[str, float | None]:
    merged: dict[str, float | None] = {}
    for r in runs:
        pq = r.get("per_oracle_q")
        if not isinstance(pq, dict):
            continue
        for oid, q in pq.items():
            if oid not in merged:
                merged[oid] = q if is_valid_nonneg_number(q) else None
            elif merged[oid] is None or not is_valid_nonneg_number(q):
                merged[oid] = None
            else:
                merged[oid] = max(float(merged[oid]), float(q))
    return merged


def run_pair_deck_block(
    *,
    deck_id: str,
    vm_id: str,
    anchor_engine: str,
    contestant_engine: str,
    rec_flags: list[str],
    default_flags: list[str],
    exec_fn,
    repeats: int = 4,
) -> dict[str, Any]:
    """Execute one Pair-VM deck block:
      1. Mandatory 1-shot DEFAULT coverage/accuracy gate (deduplicated when rec_flags == default_flags).
      2. Full ABBA (1w + 4m) RECOMMENDED timed block:
         - Never overwrites an already-failed contestant run with a standalone retry.
         - If anchor fails BEFORE any contestant failure, runs at most 1 standalone contestant check
           so Coverage Taxonomy records honest UNANCHORED_PASS / failure while timing excludes the block.
      3. Annotates SHORT_RUNTIME (< 10s) ONLY — never demotes or substitutes decks.
    """
    dedup = (rec_flags == default_flags)
    default_row: dict[str, Any] | None = None
    if not dedup:
        default_row = exec_fn(
            engine_id=contestant_engine, deck_id=deck_id,
            profile="default", flags=default_flags, phase="default", pair_index=0,
        )

    anchor_walls: list[float] = []
    cont_walls: list[float] = []
    raw_runs: list[dict[str, Any]] = []
    aborted_reason: str | None = None
    contestant_failed_status: str | None = None
    anchor_failed_status: str | None = None

    for step in build_abba_schedule(anchor_engine, contestant_engine, repeats=repeats):
        eng = step["engine_id"]
        flags = [] if eng == anchor_engine else rec_flags
        res = exec_fn(
            engine_id=eng, deck_id=deck_id, profile="recommended",
            flags=flags, phase=step["phase"], pair_index=step["pair_index"],
        )
        raw_runs.append({**step, **res})
        st = str(res.get("status") or "CRASH")

        if st != "PASS":
            if eng == contestant_engine:
                contestant_failed_status = st
                aborted_reason = f"{step['phase']} pair {step['pair_index']} {eng} {st}"
                break
            anchor_failed_status = st
            aborted_reason = f"{step['phase']} pair {step['pair_index']} {eng} {st}"
            break

        if step["phase"] == "measured":
            w = res.get("wall_s")
            if not is_valid_pos_number(w):
                if eng == contestant_engine:
                    contestant_failed_status = "INFRA_ERROR"
                else:
                    anchor_failed_status = "INFRA_ERROR"
                aborted_reason = f"measured pair {step['pair_index']} {eng} non-positive wall_s"
                break
            if eng == anchor_engine:
                anchor_walls.append(float(w))
            else:
                cont_walls.append(float(w))

    # Anchor-only failure isolation: if anchor failed BEFORE contestant ever failed,
    # ensure contestant has at least 1 RECOMMENDED accuracy check (never retrying a prior contestant failure!).
    cont_runs = [r for r in raw_runs if r["engine_id"] == contestant_engine]
    if anchor_failed_status is not None and contestant_failed_status is None and not cont_runs:
        standalone = exec_fn(
            engine_id=contestant_engine, deck_id=deck_id, profile="recommended",
            flags=rec_flags, phase="standalone", pair_index=0,
        )
        raw_runs.append({"phase": "standalone", "pair_index": 0, "engine_id": contestant_engine, **standalone})
        cont_runs = [r for r in raw_runs if r["engine_id"] == contestant_engine]
        st = str(standalone.get("status") or "CRASH")
        if st != "PASS":
            contestant_failed_status = st

    if dedup:
        first_c = cont_runs[0] if cont_runs else None
        default_row = dict(first_c) if first_c else {"status": "INFRA_ERROR"}

    if contestant_failed_status is not None:
        contestant_verdict = contestant_failed_status
        timing_status = "FAILED"
    elif aborted_reason is None and len(cont_walls) == repeats and len(anchor_walls) == repeats:
        contestant_verdict = "PASS"
        timing_status = "ANCHORED_PAIR"
    elif anchor_failed_status is not None and cont_runs and all(r.get("status") == "PASS" for r in cont_runs):
        contestant_verdict = "PASS"
        timing_status = "UNANCHORED_PASS"
    else:
        contestant_verdict = "INFRA_ERROR"
        timing_status = "FAILED"

    anchor_runs = [r for r in raw_runs if r["engine_id"] == anchor_engine]
    if anchor_failed_status is not None:
        anchor_verdict = anchor_failed_status
    elif anchor_runs and all(r.get("status") == "PASS" for r in anchor_runs):
        anchor_verdict = "PASS"
    else:
        anchor_verdict = "NOT_RUN"

    short_runtime = bool(
        timing_status == "ANCHORED_PAIR"
        and anchor_walls
        and statistics.median(anchor_walls) < SHORT_RUNTIME_THRESHOLD_S
    )
    return {
        "deck_id": deck_id,
        "vm_id": vm_id,
        "anchor_engine": anchor_engine,
        "engine_id": contestant_engine,
        "repeats": repeats,
        "default_deduplicated": dedup,
        "default_row": default_row,
        "recommended_status": contestant_verdict,
        "contestant_verdict": contestant_verdict,
        "contestant_per_oracle_q": _merge_worst_q(cont_runs),
        "anchor_verdict": anchor_verdict,
        "anchor_per_oracle_q": _merge_worst_q(anchor_runs),
        "timing_status": timing_status,
        "aborted_reason": aborted_reason,
        "anchor_walls_s": anchor_walls if timing_status == "ANCHORED_PAIR" else [],
        "contestant_walls_s": cont_walls if timing_status == "ANCHORED_PAIR" else [],
        "short_runtime": short_runtime,
        "raw_runs": raw_runs,
    }


def _file_sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def write_pair_evidence(out_dir: Path, meta: dict[str, Any], blocks: list[dict[str, Any]]) -> dict[str, Any]:
    """Persist Pair-VM evidence + structured SHA-256-bound complete.done marker."""
    out_dir.mkdir(parents=True, exist_ok=True)
    meta_path = out_dir / "run_meta.json"
    meta_path.write_text(canonical_json(meta) + "\n", encoding="utf-8")

    rows_dir = out_dir / "rows"
    rows_dir.mkdir(exist_ok=True)
    rows_sha: dict[str, str] = {}
    for b in sorted(blocks, key=lambda x: x["deck_id"]):
        rp = rows_dir / f"{b['deck_id']}.json"
        rp.write_text(json.dumps(b, indent=2, sort_keys=True, allow_nan=False) + "\n", encoding="utf-8")
        rows_sha[rp.name] = _file_sha256(rp)

    wf_dir = out_dir / "waveforms"
    waveforms_sha: dict[str, str] = {}
    if wf_dir.is_dir():
        for wp in sorted(wf_dir.iterdir()):
            if wp.is_file():
                waveforms_sha[wp.name] = _file_sha256(wp)

    done = {
        "schema_version": OSB_SCHEMA_VERSION,
        "mode": "pair",
        "campaign_id": meta["campaign_id"],
        "vm_id": meta["vm_id"],
        "engine_id": meta["engine_id"],
        "manifest_sha256": meta["manifest_sha256"],
        "ref_state_sha256": meta.get("ref_state_sha256", ""),
        "run_meta_sha256": _file_sha256(meta_path),
        "rows_sha256": rows_sha,
        "waveforms_sha256": waveforms_sha,
    }
    (out_dir / "complete.done").write_text(canonical_json(done) + "\n", encoding="utf-8")
    return done
