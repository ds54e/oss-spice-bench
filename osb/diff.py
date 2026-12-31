# SPDX-License-Identifier: Apache-2.0
"""osb/3 minimal cross-campaign diff with strict comparability gate (~150 LOC)."""
from __future__ import annotations

import statistics
from typing import Any

from .schema import validate_version_ids

COMPARABILITY_KEYS = ("schema_version", "protocol_id", "suite_id", "oracle_id", "environment_id")


def diff_campaigns(base_bundle: dict[str, Any], new_bundle: dict[str, Any]) -> dict[str, Any]:
    """Compare two osb/3 derived bundles with strict comparability gating.

    Suppresses speed ratios whenever schema/protocol/suite/oracle/environment differ,
    always reporting explicit reasons, PASS <-> FAIL/WRONG_ANSWER transitions, and accuracy shifts.
    """
    bm, nm = base_bundle["meta"], new_bundle["meta"]
    validate_version_ids(bm)
    validate_version_ids(nm)

    mismatches = [
        {"key": k, "base": bm[k], "new": nm[k]}
        for k in COMPARABILITY_KEYS
        if bm[k] != nm[k]
    ]
    comparable_speed = len(mismatches) == 0

    b_rows = {(r["engine_id"], r["deck_id"]): r for r in base_bundle.get("rows", [])}
    n_rows = {(r["engine_id"], r["deck_id"]): r for r in new_bundle.get("rows", [])}

    transitions = []
    common_pass_ratios: dict[str, list[tuple[str, float]]] = {}
    accuracy_shifts = []

    for key in sorted(set(b_rows) | set(n_rows)):
        eng, deck = key
        br = b_rows.get(key)
        nr = n_rows.get(key)
        bs = br["status"] if br else "ABSENT"
        ns = nr["status"] if nr else "ABSENT"
        if bs != ns:
            transitions.append({"engine_id": eng, "deck_id": deck, "from": bs, "to": ns})
        if br and nr and bs == "PASS" and ns == "PASS":
            bq, nq = br.get("worst_q"), nr.get("worst_q")
            if bq is not None and nq is not None:
                accuracy_shifts.append({
                    "engine_id": eng, "deck_id": deck,
                    "base_q": bq, "new_q": nq, "delta_q": nq - bq,
                })
            if comparable_speed:
                bt, nt = br.get("normalized_s"), nr.get("normalized_s")
                if bt and nt and bt > 0 and nt > 0:
                    common_pass_ratios.setdefault(eng, []).append((deck, bt / nt))

    speed_summary = {}
    if comparable_speed:
        for eng, pairs in sorted(common_pass_ratios.items()):
            speed_summary[eng] = {
                "common_pass_decks": [d for d, _ in pairs],
                "geomean_speedup_new_over_base": statistics.geometric_mean(r for _, r in pairs),
            }

    return {
        "base_campaign_id": bm["campaign_id"],
        "new_campaign_id": nm["campaign_id"],
        "comparable_speed": comparable_speed,
        "incomparability_reasons": mismatches,
        "status_transitions": transitions,
        "identical_pass_set_speedups": speed_summary if comparable_speed else None,
        "accuracy_shifts": accuracy_shifts,
    }


def render_diff_markdown(diff: dict[str, Any]) -> str:
    lines = [
        f"# `osb diff`: `{diff['base_campaign_id']}` -> `{diff['new_campaign_id']}`",
        "",
    ]
    if not diff["comparable_speed"]:
        reasons = "; ".join(f"`{m['key']}`: `{m['base']}` != `{m['new']}`" for m in diff["incomparability_reasons"])
        lines.append(f"> **Speed Ratios Suppressed (Incomparable Epochs)**: {reasons}")
        lines.append("")
    else:
        lines.append("## Identical-PASS-Set Speedups (New / Base)")
        lines.append("")
        lines.append("| Engine | Common PASS Decks | Geomean Speedup |")
        lines.append("| :--- | :---: | :---: |")
        for eng, info in sorted((diff["identical_pass_set_speedups"] or {}).items()):
            lines.append(f"| `{eng}` | `{len(info['common_pass_decks'])}` | `{info['geomean_speedup_new_over_base']:.3f}x` |")
        lines.append("")

    lines.append("## Status Transitions")
    lines.append("")
    if not diff["status_transitions"]:
        lines.append("None.")
    else:
        lines.append("| Engine | Deck | Base | New |")
        lines.append("| :--- | :--- | :---: | :---: |")
        for t in diff["status_transitions"]:
            lines.append(f"| `{t['engine_id']}` | `{t['deck_id']}` | `{t['from']}` | `{t['to']}` |")
    lines.append("")
    return "\n".join(lines)
