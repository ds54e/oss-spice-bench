# SPDX-License-Identifier: Apache-2.0
"""osb/3 Pure Markdown + JSON 4-View report renderer (zero HTML/SVG/JS/SQL bloat)."""
from __future__ import annotations

from typing import Any

from . import DOLAN_MORE_TAUS


def render_4view_summary(
    *,
    meta: dict[str, Any],
    admission: dict[str, Any],
    normalization: dict[str, Any],
    dolan_more: dict[str, Any],
    coverage_rec: dict[str, dict[str, Any]],
    coverage_default: dict[str, dict[str, Any]],
    pairwise: dict[str, Any],
    acc_margin: dict[str, dict[str, Any]],
    short_runtime_decks: list[str] | None = None,
) -> str:
    """Render deterministic Page-1 + Page-2 Markdown summary (4 Primary Views)."""
    n_core = admission["n_admitted"]
    anchored_ids = sorted(
        d for d, info in normalization["deck_anchor"].items()
        if info["status"] == "ANCHORED"
    )
    excluded_ids = sorted(set(admission["admitted_ids"]) - set(anchored_ids))
    lines = [
        f"# `oss-spice-bench` `{meta['suite_id']}` — `{meta['campaign_id']}`",
        "",
        f"- **Schema / Protocol**: `{meta['schema_version']}` / `{meta['protocol_id']}`",
        f"- **Environment**: `{meta['environment_id']}` | **Oracle ID**: `{meta['oracle_id'][:12]}`",
        f"- **Deck Denominator**: **Core `{n_core}` / Anchored `{len(anchored_ids)}` / Excluded `{len(excluded_ids)}`**"
        + (" *(REDUCED_SIZE)*" if admission.get("reduced_size") else ""),
    ]
    if short_runtime_decks:
        lines.append(f"- **`SHORT_RUNTIME` Annotations** (`< 10s` during scored run, never demoted): {', '.join(f'`{d}`' for d in sorted(short_runtime_decks))}")
    lines.append("")

    # View 1: Dolan-Moré Performance Profile
    lines.append("## View 1 — Dolan-Moré Accuracy-Gated Performance Profile (`RECOMMENDED` Global Profiles)")
    lines.append("")
    if dolan_more["status"] != "OK":
        lines.append(f"> **Status**: `{dolan_more['status']}` (`|D_common| = 0` — Primary timing comparison suppressed).")
    else:
        tau_labels = ["inf" if t == float("inf") else f"{t:g}x" for t in DOLAN_MORE_TAUS]
        lines.append(f"Strict global intersection denominator `|D_common| = {dolan_more['n_common']}`: " + ", ".join(f"`{d}`" for d in dolan_more["d_common"]))
        lines.append("")
        lines.append("| Engine | " + " | ".join(f"`tau <= {tl}`" for tl in tau_labels) + " |")
        lines.append("| :--- | " + " | ".join(":---:" for _ in tau_labels) + " |")
        for eng, prof in sorted(dolan_more["profiles"].items()):
            cells = [f"{prof[tl]['pct']:.1f}% ({prof[tl]['k']}/{prof[tl]['n']})" for tl in tau_labels]
            lines.append(f"| `{eng}` | " + " | ".join(cells) + " |")
    lines.append("")

    # View 2: Coverage & Failure Taxonomy (RECOMMENDED vs DEFAULT side-by-side)
    lines.append("## View 2 — Coverage & Failure Taxonomy (`RECOMMENDED` vs Mandatory Zero-Flag `DEFAULT`)")
    lines.append("")
    lines.append("| Engine | `RECOMMENDED` PASS | `RECOMMENDED` `WRONG_ANSWER` | `RECOMMENDED` `ORACLE_INELIGIBLE` | `DEFAULT` (1-shot) PASS | `DEFAULT` `WRONG_ANSWER` |")
    lines.append("| :--- | :---: | :---: | :---: | :---: | :---: |")
    all_engines = sorted(set(coverage_rec) | set(coverage_default))
    for eng in all_engines:
        rc = coverage_rec.get(eng, {})
        dc = coverage_default.get(eng, {})
        r_pass = f"{rc.get('pass', 0)}/{rc.get('eligible', 0)}"
        r_wrong = f"**{rc.get('wrong_answer', 0)}**" if rc.get("wrong_answer", 0) else "0"
        r_inel = str(rc.get("oracle_ineligible", 0))
        d_pass = f"{dc.get('pass', 0)}/{dc.get('eligible', 0)}"
        d_wrong = f"**{dc.get('wrong_answer', 0)}**" if dc.get("wrong_answer", 0) else "0"
        lines.append(f"| `{eng}` | `{r_pass}` | {r_wrong} | `{r_inel}` | `{d_pass}` | {d_wrong} |")
    lines.append("")

    # View 3: Identical-PASS-Set Pairwise Speedup Matrix
    lines.append("## View 3 — Identical-PASS-Set Pairwise Speedup Matrix (`S_{row / col}` over `D_{row,col}`)")
    lines.append("")
    mat = pairwise["matrix"]
    engs = sorted(mat.keys())
    if engs:
        lines.append("| Row vs Col | " + " | ".join(f"`{e}`" for e in engs) + " |")
        lines.append("| :--- | " + " | ".join(":---:" for _ in engs) + " |")
        for a in engs:
            row_cells = []
            for b in engs:
                cell = mat[a][b]
                if a == b:
                    row_cells.append("`1.00x`")
                elif cell["speedup_a_over_b"] is None:
                    row_cells.append("`N/A (0)`")
                else:
                    row_cells.append(f"`{cell['speedup_a_over_b']:.2f}x` ({cell['n_common']}/{cell['n_anchored']}, `{cell['set_hash']}`)")
            lines.append(f"| `{a}` | " + " | ".join(row_cells) + " |")
    lines.append("")

    # View 4: Worst-Case Normalized Accuracy Margin
    lines.append("## View 4 — Worst-Case Normalized Accuracy Margin (`q_{e,d}` vs All Agreeing Non-Self Oracles)")
    lines.append("")
    lines.append("| Engine | Scored Decks | Median `q` | P95 `q` | Max `q` |")
    lines.append("| :--- | :---: | :---: | :---: | :---: |")
    for eng, info in sorted(acc_margin.items()):
        if info["n"] == 0:
            lines.append(f"| `{eng}` | `0` | `N/A` | `N/A` | `N/A` |")
        else:
            lines.append(
                f"| `{eng}` | `{info['n']}` | `{info['median_q']*100:.2f}%` | `{info['p95_q']*100:.2f}%` | `{info['max_q']*100:.2f}%` |"
            )
    lines.append("")
    return "\n".join(lines)
