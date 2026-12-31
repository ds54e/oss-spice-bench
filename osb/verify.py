# SPDX-License-Identifier: Apache-2.0
"""osb/3 Layer-2 independent verifier (reusing verify_v02 waveform math + worst-case multi-oracle q)."""
from __future__ import annotations

from typing import Any

from .schema import is_valid_nonneg_number, require
from .score import self_excluded_voters, worst_case_accuracy_q


def extract_max_q_fraction(verdict: dict[str, Any]) -> float | None:
    """Collapse a verify_v02 metric dict into a single worst-case normalized gate fraction q (<= 1.0 == PASS).

    Fail-closed rules:
      - Numeric validation applies strictly to `*_pct_of_gate` and `_supply.*.pct_of_gate`
        (allowing legitimate boolean diagnostics such as switching `bits_match` / `crossings_match`).
      - Any missing/None/bool/negative/non-finite gate metric immediately returns None (never 0.0, never inf).
      - A verdict with zero gate metrics ALWAYS returns None (cannot PASS without finite gate metrics).
    """
    metrics = verdict.get("metrics")
    if not isinstance(metrics, dict):
        return None
    worst = 0.0
    found = False
    for key, val in metrics.items():
        if key == "_supply":
            if not isinstance(val, dict):
                return None
            for sinfo in val.values():
                if not isinstance(sinfo, dict) or "pct_of_gate" not in sinfo:
                    return None
                mv = sinfo["pct_of_gate"]
                if not is_valid_nonneg_number(mv):
                    return None
                worst = max(worst, float(mv) / 100.0)
                found = True
        elif isinstance(val, dict):
            for mk, mv in val.items():
                if mk.endswith("_pct_of_gate"):
                    if not is_valid_nonneg_number(mv):
                        return None
                    worst = max(worst, float(mv) / 100.0)
                    found = True
    if not found:
        return None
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
            "failures": [],
        }

    per_oracle_q: dict[str, float | None] = {}
    failures: list[str] = []
    for oid in voters:
        require(oid in oracle_plots, f"missing reference plot for accredited oracle {oid!r} on {deck_id}")
        v = scorer_fn(domain, oracle_plots[oid], actual_plot, score_opts)
        q = extract_max_q_fraction(v)
        per_oracle_q[oid] = q
        if v.get("status") != "PASS":
            failures.append(f"{oid}: {v.get('reason') or 'WRONG_ANSWER'}")
        elif q is None:
            failures.append(f"{oid}: PASS verdict missing finite gate metrics")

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
