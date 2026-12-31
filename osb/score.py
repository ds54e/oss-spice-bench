# SPDX-License-Identifier: Apache-2.0
"""osb/3 deterministic admission, All-Oracles Consensus, cross-VM normalization, and 4-View scoring."""
from __future__ import annotations

import hashlib
import math
import statistics
from typing import Any

from . import DOLAN_MORE_TAUS, HOST_SPREAD_MAX, ORACLE_AGREE_MAX_FRACTION, OSB_BUCKETS
from .schema import is_valid_nonneg_number, is_valid_pos_number, require, upstream_tiebreak_hash


def evaluate_oracle_consensus(
    oracles: dict[str, dict[str, Any]],
    pairwise_max_q: dict[str, float],
    *,
    agree_limit: float = ORACLE_AGREE_MAX_FRACTION,
) -> dict[str, Any]:
    """Binary mechanical Phase 1 All-Oracles Consensus (zero human adjudication).

    Args:
        oracles: {oracle_id: {"status": "SELF_CONVERGED"|"FAILED"|"QUARANTINED_STEP0", "backend": str}}
        pairwise_max_q: {"a|b": max_normalized_gate_error_fraction} for all unordered pairs (a < b)
            of self-converged accredited oracles.
        agree_limit: 0.20 (20% of every accuracy gate).

    Returns:
        {"verdict": "VERIFIED_CORE"|"ORACLE_DISPUTED"|"SINGLE_ORACLE"|"NO_ORACLE",
         "agreeing_oracles": [...], "distinct_backends": int, "dispute_pairs": [...]}
    """
    require("zams" not in {k.lower() for k in oracles}, "Zams is strictly forbidden in oracle consensus")
    converged = sorted(
        oid for oid, info in oracles.items()
        if info.get("status") == "SELF_CONVERGED"
    )
    if len(converged) == 0:
        return {"verdict": "NO_ORACLE", "agreeing_oracles": [], "distinct_backends": 0, "dispute_pairs": []}
    if len(converged) == 1:
        b = oracles[converged[0]].get("backend", converged[0])
        return {"verdict": "SINGLE_ORACLE", "agreeing_oracles": converged, "distinct_backends": 1, "dispute_pairs": [], "backends": [b]}

    disputes = []
    for i, a in enumerate(converged):
        for b in converged[i + 1:]:
            key = f"{a}|{b}"
            key_rev = f"{b}|{a}"
            has_fwd = key in pairwise_max_q
            has_rev = key_rev in pairwise_max_q
            require(not (has_fwd and has_rev),
                    f"duplicate unordered pairwise oracle keys for {a} vs {b}: both {key!r} and {key_rev!r} present")
            require(has_fwd or has_rev, f"missing pairwise oracle comparison for {a} vs {b}")
            raw_q = pairwise_max_q[key] if has_fwd else pairwise_max_q[key_rev]
            require(is_valid_nonneg_number(raw_q),
                    f"invalid pairwise oracle max_q for {a} vs {b}: {raw_q!r} (must be finite non-negative non-bool)")
            q = float(raw_q)
            if q > agree_limit:
                disputes.append({"pair": [a, b], "max_q": q})

    if disputes:
        return {
            "verdict": "ORACLE_DISPUTED",
            "agreeing_oracles": [],
            "distinct_backends": 0,
            "dispute_pairs": disputes,
        }

    backends = sorted({str(oracles[oid].get("backend", oid)) for oid in converged})
    return {
        "verdict": "VERIFIED_CORE",
        "agreeing_oracles": converged,
        "distinct_backends": len(backends),
        "backends": backends,
        "dispute_pairs": [],
    }


def select_verified_core_decks(
    ledger_entries: list[dict[str, Any]],
    *,
    n_target: int = 8,
    min_full_suite: int = 6,
    buckets: tuple[str, ...] = OSB_BUCKETS,
) -> dict[str, Any]:
    """Deterministic 5-bucket round-robin selection from Phase 1 VERIFIED_CORE candidates.

    Lexicographic rules (locked 4/4 GO):
      1. lineage_id cap ALWAYS 1 (never relaxed).
      2. org cap = 1; relaxes to 2 ONLY if < n_target distinct orgs pass VERIFIED_CORE.
      3. Round-robin across the 5 frozen buckets in priority order.
      4. Within each bucket: REAL_RC_PEX > REAL_C_PEX, higher distinct_backends,
         then ascending SHA256(repo_url || commit_sha || original_path).
      5. Excess passing decks logged as DEFERRED_CAP.
    """
    verified = []
    dispositions: dict[str, dict[str, Any]] = {}

    for e in ledger_entries:
        cid = e["id"]
        p1 = e.get("phase1") or {}
        if e.get("static_rejected"):
            dispositions[cid] = {"status": "STATIC_REJECTED", "reason": e.get("static_reject_reason", "")}
            continue
        cons = evaluate_oracle_consensus(p1.get("oracles") or {}, p1.get("pairwise_max_q") or {})
        if cons["verdict"] != "VERIFIED_CORE":
            dispositions[cid] = {"status": cons["verdict"], "consensus": cons}
            continue
        thash = upstream_tiebreak_hash(e["repository"], e["commit"], e["source"])
        verified.append({
            **e,
            "_consensus": cons,
            "_tiebreak_hash": thash,
            "_origin_rank": 0 if e["origin"] == "REAL_RC_PEX" else 1,
            "_backend_rank": -int(cons["distinct_backends"]),
        })

    # Determine org cap: 1 unless fewer than n_target distinct orgs pass
    distinct_orgs = {e["org"].lower() for e in verified}
    org_cap = 1 if len(distinct_orgs) >= n_target else 2

    by_bucket: dict[str, list[dict[str, Any]]] = {b: [] for b in buckets}
    for e in verified:
        by_bucket[e["bucket"]].append(e)
    for b in buckets:
        by_bucket[b].sort(key=lambda x: (x["_origin_rank"], x["_backend_rank"], x["_tiebreak_hash"], x["id"]))

    admitted: list[dict[str, Any]] = []
    used_lineages: set[str] = set()
    org_counts: dict[str, int] = {}
    deferred: list[dict[str, Any]] = []

    progressed = True
    while len(admitted) < n_target and progressed:
        progressed = False
        for b in buckets:
            if len(admitted) >= n_target:
                break
            queue = by_bucket[b]
            while queue:
                cand = queue.pop(0)
                lin = cand["lineage_id"].lower()
                org = cand["org"].lower()
                if lin in used_lineages:
                    dispositions[cand["id"]] = {"status": "DEFERRED_LINEAGE_CAP", "lineage_id": cand["lineage_id"]}
                    continue
                if org_counts.get(org, 0) >= org_cap:
                    deferred.append(cand)
                    continue
                used_lineages.add(lin)
                org_counts[org] = org_counts.get(org, 0) + 1
                admitted.append(cand)
                dispositions[cand["id"]] = {
                    "status": "ADMITTED_CORE",
                    "bucket": b,
                    "tiebreak_hash": cand["_tiebreak_hash"],
                    "agreeing_oracles": cand["_consensus"]["agreeing_oracles"],
                    "distinct_backends": cand["_consensus"]["distinct_backends"],
                }
                progressed = True
                break

    for b in buckets:
        deferred.extend(by_bucket[b])
    for cand in deferred:
        if cand["id"] not in dispositions:
            if cand["lineage_id"].lower() in used_lineages:
                dispositions[cand["id"]] = {
                    "status": "DEFERRED_LINEAGE_CAP",
                    "lineage_id": cand["lineage_id"],
                }
            else:
                dispositions[cand["id"]] = {
                    "status": "DEFERRED_CAP",
                    "bucket": cand["bucket"],
                    "tiebreak_hash": cand["_tiebreak_hash"],
                }

    return {
        "n_target": n_target,
        "n_admitted": len(admitted),
        "reduced_size": len(admitted) < min_full_suite,
        "org_cap_used": org_cap,
        "admitted_ids": [c["id"] for c in admitted],
        "admitted_decks": [
            {k: v for k, v in c.items() if not k.startswith("_")}
            for c in admitted
        ],
        "dispositions": dispositions,
    }


def self_excluded_voters(agreeing_oracles: list[str], engine_id: str) -> list[str]:
    """Symmetric per-(deck, engine) self-exclusion (applies equally to anchor and contestants)."""
    return [o for o in agreeing_oracles if o != engine_id]


def worst_case_accuracy_q(per_oracle_q: dict[str, Any], voters: list[str]) -> float | None:
    """Worst-case normalized accuracy error q_{e,d} across ALL agreeing non-self oracles.

    Returns None if voters is empty OR any voter's q is missing/None/bool/negative/non-finite.
    """
    if not voters or not isinstance(per_oracle_q, dict):
        return None
    vals = []
    for o in voters:
        if o not in per_oracle_q:
            return None
        v = per_oracle_q[o]
        if not is_valid_nonneg_number(v):
            return None
        vals.append(float(v))
    return max(vals)


def normalize_cross_vm_timings(
    pair_blocks: list[dict[str, Any]],
    *,
    anchor_engine: str = "ngspice-47",
    spread_limit: float = HOST_SPREAD_MAX,
) -> dict[str, Any]:
    """Cross-VM Pair-VM anchor normalization:
      R_{e,d} = median_i(t_{e,d,i} / t_{ng,e,d,i})
      A_d     = median_v(median_i t_{ng,v,d,i})
      T_{e,d} = R_{e,d} * A_d,   T_{ng,d} = A_d
      S_d     = max_v(a_{v,d}) / min_v(a_{v,d}) - 1 <= 5% -> ANCHORED else HOST_UNSTABLE.
    """
    anchor_vm_medians: dict[str, dict[str, float]] = {}
    ratios: dict[tuple[str, str], float] = {}

    for blk in pair_blocks:
        d = blk["deck_id"]
        eng = blk["engine_id"]
        vm = blk["vm_id"]
        raw_ng = blk["anchor_walls_s"]
        raw_e = blk["contestant_walls_s"]
        require(len(raw_ng) == len(raw_e) and len(raw_ng) >= 4,
                f"invalid paired block for ({eng}, {d}) on {vm}: need >=4 paired repeats")
        require(all(is_valid_pos_number(x) for x in raw_ng),
                f"non-positive or invalid anchor wall_s in ({eng}, {d}) on {vm}")
        require(all(is_valid_pos_number(x) for x in raw_e),
                f"non-positive or invalid contestant wall_s in ({eng}, {d}) on {vm}")
        ng_ws = [float(x) for x in raw_ng]
        e_ws = [float(x) for x in raw_e]
        a_vd = statistics.median(ng_ws)
        anchor_vm_medians.setdefault(d, {})[vm] = a_vd
        pair_ratios = [ew / aw for ew, aw in zip(e_ws, ng_ws)]
        ratios[(eng, d)] = statistics.median(pair_ratios)

    deck_anchor: dict[str, dict[str, Any]] = {}
    norm_times: dict[str, dict[str, float]] = {}
    for d, vm_map in sorted(anchor_vm_medians.items()):
        vals = list(vm_map.values())
        a_d = statistics.median(vals)
        spread = (max(vals) / min(vals) - 1.0) if len(vals) >= 2 else 0.0
        status = "ANCHORED" if spread <= spread_limit else "HOST_UNSTABLE"
        deck_anchor[d] = {
            "A_d_s": a_d,
            "spread": spread,
            "vm_count": len(vals),
            "single_vm_note": len(vals) == 1,
            "status": status,
            "vm_medians": vm_map,
        }
        if status == "ANCHORED":
            norm_times.setdefault(anchor_engine, {})[d] = a_d

    for (eng, d), r_ed in sorted(ratios.items()):
        if deck_anchor[d]["status"] == "ANCHORED":
            norm_times.setdefault(eng, {})[d] = r_ed * deck_anchor[d]["A_d_s"]

    return {
        "anchor_engine": anchor_engine,
        "deck_anchor": deck_anchor,
        "normalized_times_s": norm_times,
        "ratios": {f"{e}|{d}": r for (e, d), r in sorted(ratios.items())},
    }


def dolan_more_profile(
    normalized_times_s: dict[str, dict[str, float]],
    anchored_decks: list[str],
    pass_by_engine: dict[str, set[str]],
    *,
    eligible_by_engine: dict[str, set[str]] | None = None,
    taus: tuple[float, ...] = DOLAN_MORE_TAUS,
) -> dict[str, Any]:
    """View 1: Dolan-Moré Accuracy-Gated Performance Profile over strict global intersection D_common."""
    engines = sorted(pass_by_engine.keys())
    anchored_set = set(anchored_decks)
    if eligible_by_engine:
        d_common = sorted(anchored_set.intersection(*(eligible_by_engine[e] for e in engines)))
    else:
        d_common = sorted(anchored_set)

    if not d_common:
        return {"status": "NO_COMPARABLE_SET", "d_common": [], "n_common": 0, "profiles": {}}

    best_t: dict[str, float | None] = {}
    for d in d_common:
        ts = [
            normalized_times_s[e][d]
            for e in engines
            if d in pass_by_engine[e] and d in normalized_times_s.get(e, {})
        ]
        best_t[d] = min(ts) if ts else None

    profiles = {}
    n_c = len(d_common)
    for e in engines:
        r_vals = []
        for d in d_common:
            if d in pass_by_engine[e] and d in normalized_times_s.get(e, {}) and best_t[d] is not None:
                r_vals.append(normalized_times_s[e][d] / best_t[d])
            else:
                r_vals.append(float("inf"))
        buckets_out = {}
        for tau in taus:
            label = "inf" if math.isinf(tau) else f"{tau:g}x"
            if math.isinf(tau):
                k = sum(1 for r in r_vals if math.isfinite(r))
            else:
                k = sum(1 for r in r_vals if r <= tau + 1e-12)
            buckets_out[label] = {"k": k, "n": n_c, "pct": round(100.0 * k / n_c, 2)}
        profiles[e] = buckets_out

    return {"status": "OK", "d_common": d_common, "n_common": n_c, "profiles": profiles}


def pairwise_identical_pass_matrix(
    normalized_times_s: dict[str, dict[str, float]],
    pass_by_engine: dict[str, set[str]],
    anchored_decks: list[str],
) -> dict[str, Any]:
    """View 3: Identical-PASS-Set Pairwise Speedup Matrix S_{A/B} over D_{A,B}."""
    engines = sorted(pass_by_engine.keys())
    anchored_set = set(anchored_decks)
    n_anch = len(anchored_set)
    matrix: dict[str, dict[str, Any]] = {}
    for a in engines:
        matrix[a] = {}
        for b in engines:
            if a == b:
                matrix[a][b] = {"speedup_a_over_b": 1.0, "n_common": len(pass_by_engine[a] & anchored_set), "n_anchored": n_anch, "set_hash": None}
                continue
            common = sorted(
                d for d in (pass_by_engine[a] & pass_by_engine[b] & anchored_set)
                if d in normalized_times_s.get(a, {}) and d in normalized_times_s.get(b, {})
            )
            if not common:
                matrix[a][b] = {"speedup_a_over_b": None, "n_common": 0, "n_anchored": n_anch, "set_hash": None}
                continue
            ratios = [normalized_times_s[b][d] / normalized_times_s[a][d] for d in common]
            sh = hashlib.sha256(",".join(common).encode()).hexdigest()[:8]
            matrix[a][b] = {
                "speedup_a_over_b": statistics.geometric_mean(ratios),
                "n_common": len(common),
                "n_anchored": n_anch,
                "set_hash": sh,
                "decks": common,
            }
    return {"n_anchored": n_anch, "matrix": matrix}


def accuracy_margin_summary(q_by_engine: dict[str, dict[str, float]]) -> dict[str, Any]:
    """View 4: Worst-case normalized accuracy margin (median, P95, max q_{e,d})."""
    out = {}
    for eng, dmap in sorted(q_by_engine.items()):
        vals = sorted(float(v) for v in dmap.values() if v is not None and math.isfinite(v))
        if not vals:
            out[eng] = {"n": 0, "median_q": None, "p95_q": None, "max_q": None}
            continue
        p95_idx = min(len(vals) - 1, math.ceil(0.95 * len(vals)) - 1)
        out[eng] = {
            "n": len(vals),
            "median_q": statistics.median(vals),
            "p95_q": vals[p95_idx],
            "max_q": vals[-1],
        }
    return out


def leave_one_oracle_out_sensitivity(ledger_entries: list[dict[str, Any]], *, n_target: int = 8) -> dict[str, Any]:
    """Zero-cost Leave-One-Oracle-Out (LOOO) admission sensitivity diagnostic."""
    all_oracles = sorted({
        o for e in ledger_entries for o in (e.get("phase1", {}).get("oracles") or {})
    })
    base = select_verified_core_decks(ledger_entries, n_target=n_target)["admitted_ids"]
    out = {"baseline_admitted": base, "dropped": {}}
    for drop_o in all_oracles:
        mod = []
        for e in ledger_entries:
            ec = dict(e)
            p1 = dict(e.get("phase1") or {})
            p1["oracles"] = {k: v for k, v in (p1.get("oracles") or {}).items() if k != drop_o}
            ec["phase1"] = p1
            mod.append(ec)
        admitted = select_verified_core_decks(mod, n_target=n_target)["admitted_ids"]
        out["dropped"][drop_o] = {
            "admitted_ids": admitted,
            "removed_vs_baseline": sorted(set(base) - set(admitted)),
            "added_vs_baseline": sorted(set(admitted) - set(base)),
        }
    return out
