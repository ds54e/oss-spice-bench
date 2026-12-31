# SPDX-License-Identifier: Apache-2.0
"""osb/3 Pair-VM execution scheduler (ABBA 1w+4m RECOMMENDED + 1-shot DEFAULT, zero K=4 sweep)."""
from __future__ import annotations

import json
import statistics
from pathlib import Path
from typing import Any

from .schema import canonical_json, require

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
      1. Mandatory 1-shot DEFAULT coverage/accuracy gate (deduplicated when identical to RECOMMENDED).
      2. Full ABBA (1w + 4m) RECOMMENDED timed block (aborted cleanly on first contestant non-PASS).
      3. Annotates SHORT_RUNTIME (< 10s) ONLY — never demotes or substitutes decks.
    """
    dedup = (rec_flags == default_flags)
    default_row: dict[str, Any] | None = None
    if not dedup:
        default_row = exec_fn(engine_id=contestant_engine, deck_id=deck_id, profile="default", flags=default_flags)

    anchor_walls: list[float] = []
    cont_walls: list[float] = []
    raw_runs: list[dict[str, Any]] = []
    aborted_reason: str | None = None

    for step in build_abba_schedule(anchor_engine, contestant_engine, repeats=repeats):
        eng = step["engine_id"]
        flags = [] if eng == anchor_engine else rec_flags
        res = exec_fn(engine_id=eng, deck_id=deck_id, profile="recommended", flags=flags, phase=step["phase"])
        raw_runs.append({**step, **res})
        if step["phase"] == "warmup":
            if eng == contestant_engine and res.get("status") != "PASS":
                aborted_reason = f"warmup {res.get('status')}"
                break
            continue
        if res.get("status") != "PASS":
            aborted_reason = f"measured pair {step['pair_index']} {eng} {res.get('status')}"
            break
        if eng == anchor_engine:
            anchor_walls.append(float(res["wall_s"]))
        else:
            cont_walls.append(float(res["wall_s"]))

    if dedup:
        # First contestant run serves as 1-shot DEFAULT coverage record (no duplicate compute)
        first_c = next((r for r in raw_runs if r["engine_id"] == contestant_engine), None)
        default_row = dict(first_c) if first_c else {"status": "INFRA_ERROR"}

    short_runtime = bool(anchor_walls and statistics.median(anchor_walls) < SHORT_RUNTIME_THRESHOLD_S)
    block = {
        "deck_id": deck_id,
        "vm_id": vm_id,
        "anchor_engine": anchor_engine,
        "engine_id": contestant_engine,
        "default_deduplicated": dedup,
        "default_row": default_row,
        "recommended_status": "PASS" if (aborted_reason is None and len(cont_walls) == repeats) else "INCOMPLETE",
        "aborted_reason": aborted_reason,
        "anchor_walls_s": anchor_walls,
        "contestant_walls_s": cont_walls,
        "short_runtime": short_runtime,
        "raw_runs": raw_runs,
    }
    return block


def write_pair_evidence(out_dir: Path, meta: dict[str, Any], blocks: list[dict[str, Any]]) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "run_meta.json").write_text(canonical_json(meta) + "\n", encoding="utf-8")
    rows_dir = out_dir / "rows"
    rows_dir.mkdir(exist_ok=True)
    for b in blocks:
        (rows_dir / f"{b['deck_id']}.json").write_text(json.dumps(b, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    (out_dir / "complete.done").write_text(meta["campaign_id"] + "\n", encoding="utf-8")
