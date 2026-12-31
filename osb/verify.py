# SPDX-License-Identifier: Apache-2.0
"""osb/3 Layer-2 independent verifier (reusing verify_v02 waveform math + worst-case multi-oracle q)."""
from __future__ import annotations

import math
from typing import Any

from .schema import require
from .score import self_excluded_voters, worst_case_accuracy_q


def extract_max_q_fraction(verdict: dict[str, Any]) -> float:
    """Collapse a verify_v02 metric dict into a single worst-case normalized gate fraction q (<= 1.0 == PASS)."""
    metrics = verdict.get("metrics") or {}
    worst = 0.0
    found = False
    for key, val in metrics.items():
        if key == "_supply" and isinstance(val, dict):
            for sinfo in val.values():
                if isinstance(sinfo, dict) and "pct_of_gate" in sinfo:
                    worst = max(worst, float(sinfo["pct_of_gate"]) / 100.0)
                    found = True
        elif isinstance(val, dict):
            for mk, mv in val.items():
                if mk.endswith("_pct_of_gate") and isinstance(mv, (int, float)) and math.isfinite(mv):
                    worst = max(worst, float(mv) / 100.0)
                    found = True
    if not found:
        return 0.0 if verdict.get("status") == "PASS" else float("inf")
    return worst


def score_against_all_oracles(
    *,
    engine_id: str,
    deck_id: str,
    domain: str,
    actual_plot: dict[str, Any],
    oracle_plots: dict[str, dict[str, Any]],
    agreeing_oracles: list[str],
    score_opts: dict[str, Any],
    scorer_fn,
) -> dict[str, Any]:
    """Layer-2 independent scoring with symmetric self-exclusion and worst-case q_{e,d}.

    Args:
        scorer_fn: callable(domain, ref_plot, act_plot, score_opts) -> verify_v02 verdict dict.
    """
    voters = self_excluded_voters(agreeing_oracles, engine_id)
    if not voters:
        return {
            "engine_id": engine_id,
            "deck_id": deck_id,
            "status": "ORACLE_INELIGIBLE",
            "voters": [],
            "per_oracle_q": {},
            "worst_q": None,
        }

    per_oracle_q: dict[str, float] = {}
    failures: list[str] = []
    for oid in voters:
        require(oid in oracle_plots, f"missing reference plot for accredited oracle {oid!r} on {deck_id}")
        v = scorer_fn(domain, oracle_plots[oid], actual_plot, score_opts)
        q = extract_max_q_fraction(v)
        per_oracle_q[oid] = q
        if v.get("status") != "PASS":
            failures.append(f"{oid}: {v.get('reason') or 'WRONG_ANSWER'}")

    wq = worst_case_accuracy_q(per_oracle_q, voters)
    passed = (not failures) and (wq is not None) and (wq <= 1.0)
    return {
        "engine_id": engine_id,
        "deck_id": deck_id,
        "status": "PASS" if passed else "WRONG_ANSWER",
        "voters": voters,
        "per_oracle_q": per_oracle_q,
        "worst_q": wq,
        "failures": failures,
    }
