# SPDX-License-Identifier: Apache-2.0
"""osb/4 Equal-Simulator Peer Consensus Engine.

Hardened against 4-party adversarial code review (Carbon, Codex Fast, Opus 5.6):
- Fail-closed on `self_conv_q = MISSING` when `self_conv_required=True` (`SELF_CONV_MISSING`).
- Phase C `pass_threshold` defaults to `1.0` (contestant accuracy gate; distinct from
  `0.20` oracle-to-oracle consensus agreement threshold).
- Irreversible disqualification: if EITHER consensus OR Phase C records a disqualifying
  gate (`CANARY_DISQUALIFIED`, `INVALID_MODEL`, `UNSUPPORTED_PDK`, `UNSUPPORTED_DEVICE`),
  neither `"ELIGIBLE"` nor forged statuses can override it.
- Fail-closed on missing PDK entries in `LINEAGE.toml` (missing PDK -> `UNSUPPORTED_PDK`,
  never silent `None` -> false `shared_model=True`).
- Strict finite non-negative validation on all `pairwise_q`, `self_conv_q`, and `wall_s`
  (rejects `bool`, `NaN`, `Inf`, `<0`, asymmetry, and missing active-pair distances).
- Deduplicates identical non-empty `model_binary_sha256` across differently named backends.
- Preserves full pre-declared `roster` in Phase C Coverage denominator (missing -> `NOT_RUN`).
- Recomputes Phase C `max_q_vs_consensus` from per-consensus-lineage distances when provided.
- Records exact post-LOLO recalculated winning clique & tier in `lolo_audit`.
"""
from __future__ import annotations

from collections import defaultdict
from itertools import combinations
import math
from pathlib import Path
import statistics
import tomllib
from typing import Any

from .schema import require, sha256_canonical

OSB4_CONSENSUS_SCHEMA = "osb/4"
CONSENSUS_AGREE_THRESHOLD = 0.20  # Oracle-to-oracle agreement gate (20% of accuracy gate)
SELF_CONV_MAX_THRESHOLD = 0.20    # E2: empirically calibrated <= 20% of gate (v0.3 PEX 13.3-15.9%)
CONTESTANT_PASS_THRESHOLD = 1.0   # Contestant accuracy gate (normalized q <= 1.0 -> PASS)

QUORUM_TIERS = frozenset({
    "STRONG_CONSENSUS",
    "PROVISIONAL_CONSENSUS",
    "CONTESTED_ORACLE",
    "SINGLE_SOLVER",
    "NO_CONVERGENCE",
})

DISQUALIFYING_GATE_STATUSES = frozenset({
    "CANARY_DISQUALIFIED",
    "INVALID_MODEL",
    "UNSUPPORTED_PDK",
    "UNSUPPORTED_DEVICE",
})

ALLOWED_GATE_STATUSES = frozenset({"ELIGIBLE"}) | DISQUALIFYING_GATE_STATUSES
CONVERGED_RUN_STATUSES = frozenset({"OK", "CONVERGED"})


def _is_valid_nonneg_float(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) and v >= 0.0


def _is_valid_pos_float(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) and v > 0.0


def load_lineage_registry(path: Path | str) -> tuple[dict[str, Any], str]:
    """Load and validate versioned LINEAGE.toml; return (registry_dict, registry_sha256)."""
    p = Path(path)
    require(p.is_file(), f"LINEAGE.toml not found: {p}")
    raw = tomllib.loads(p.read_text(encoding="utf-8"))
    require(
        raw.get("schema_version") == OSB4_CONSENSUS_SCHEMA,
        f"LINEAGE.toml schema_version must be {OSB4_CONSENSUS_SCHEMA!r}",
    )
    require(isinstance(raw.get("lineage_version"), str) and bool(raw["lineage_version"].strip()),
            "LINEAGE.toml missing lineage_version")
    engines = raw.get("engines")
    require(isinstance(engines, dict) and len(engines) > 0, "LINEAGE.toml engines table missing/empty")
    for eid, meta in engines.items():
        require(isinstance(meta, dict), f"engine {eid!r} entry must be table")
        require(
            isinstance(meta.get("solver_lineage"), str) and bool(meta["solver_lineage"].strip()),
            f"engine {eid!r} missing solver_lineage",
        )
        mbs = meta.get("model_backends")
        require(isinstance(mbs, dict) and len(mbs) > 0, f"engine {eid!r} missing model_backends")
    return raw, sha256_canonical(raw)


def _pair_key(a: str, b: str) -> tuple[str, str]:
    return (a, b) if a <= b else (b, a)


def _validate_and_normalize_pairwise_q(pairwise_q: dict[tuple[str, str], float]) -> dict[tuple[str, str], float]:
    """Validate symmetry, finiteness, and non-negativity of all pairwise q entries."""
    norm: dict[tuple[str, str], float] = {}
    for pair, val in pairwise_q.items():
        require(isinstance(pair, tuple) and len(pair) == 2, f"bad pairwise_q key: {pair!r}")
        a, b = pair
        require(isinstance(a, str) and isinstance(b, str), f"bad pairwise_q engine names: {pair!r}")
        require(_is_valid_nonneg_float(val), f"invalid pairwise_q[{pair!r}] = {val!r}")
        fval = float(val)
        if a == b:
            require(fval == 0.0, f"non-zero self-distance pairwise_q[{pair!r}] = {fval}")
            continue
        k = _pair_key(a, b)
        if k in norm:
            require(
                math.isclose(norm[k], fval, rel_tol=1e-9, abs_tol=1e-12),
                f"asymmetric pairwise_q for {k}: {norm[k]} vs {fval}",
            )
        else:
            norm[k] = fval
    return norm


def _lookup_pairwise_q(norm_q: dict[tuple[str, str], float], a: str, b: str) -> float | None:
    if a == b:
        return 0.0
    return norm_q.get(_pair_key(a, b))


def _all_maximal_cliques(nodes: list[str], adj: dict[str, set[str]]) -> list[frozenset[str]]:
    """Exact Bron-Kerbosch maximal clique enumeration (small graph: <= 16 lineages)."""
    cliques: list[frozenset[str]] = []

    def _bk(r: set[str], p: set[str], x: set[str]) -> None:
        if not p and not x:
            if r:
                cliques.append(frozenset(r))
            return
        u_candidates = p | x
        pivot = max(u_candidates, key=lambda u: len(p & adj[u])) if u_candidates else None
        iter_nodes = sorted(p - adj[pivot]) if pivot is not None else sorted(p)
        for v in iter_nodes:
            _bk(r | {v}, p & adj[v], x & adj[v])
            p = p - {v}
            x = x | {v}

    _bk(set(), set(nodes), set())
    return cliques


def _resolve_quorum(
    lineage_votes: dict[str, dict[str, Any]],
    lineage_pairwise_q: dict[tuple[str, str], float],
    *,
    agree_threshold: float,
) -> dict[str, Any]:
    """Compute quorum tier and unique winning clique over eligible voting lineages."""
    voters = sorted(lineage_votes.keys())
    n_voters = len(voters)
    if n_voters == 0:
        return {
            "quorum_tier": "NO_CONVERGENCE",
            "consensus_lineages": [],
            "dissenting_lineages": [],
            "max_cliques": [],
            "consensus_max_pairwise_q": None,
        }
    if n_voters == 1:
        return {
            "quorum_tier": "SINGLE_SOLVER",
            "consensus_lineages": [],
            "dissenting_lineages": [],
            "max_cliques": [voters],
            "consensus_max_pairwise_q": None,
        }

    # Build agreement graph: edge iff pairwise q exists, is valid, and <= agree_threshold
    adj: dict[str, set[str]] = {v: set() for v in voters}
    for a, b in combinations(voters, 2):
        q = _lookup_pairwise_q(lineage_pairwise_q, a, b)
        if q is not None and q <= agree_threshold:
            adj[a].add(b)
            adj[b].add(a)

    cliques = _all_maximal_cliques(voters, adj)
    cliques_sorted = sorted((sorted(c) for c in cliques), key=lambda c: (-len(c), c))
    max_size = len(cliques_sorted[0]) if cliques_sorted else 0
    top_cliques = [c for c in cliques_sorted if len(c) == max_size]

    if len(top_cliques) == 1 and max_size >= 3 and (max_size * 2 > n_voters):
        winner = top_cliques[0]
        wset = set(winner)
        dissenters = sorted(set(voters) - wset)
        max_q = max(
            _lookup_pairwise_q(lineage_pairwise_q, a, b)  # type: ignore[arg-type]
            for a, b in combinations(winner, 2)
        )
        return {
            "quorum_tier": "STRONG_CONSENSUS",
            "consensus_lineages": winner,
            "dissenting_lineages": dissenters,
            "max_cliques": cliques_sorted,
            "consensus_max_pairwise_q": max_q,
        }

    if n_voters == 2 and len(top_cliques) == 1 and max_size == 2:
        winner = top_cliques[0]
        q_pair = _lookup_pairwise_q(lineage_pairwise_q, winner[0], winner[1])
        return {
            "quorum_tier": "PROVISIONAL_CONSENSUS",
            "consensus_lineages": winner,
            "dissenting_lineages": [],
            "max_cliques": cliques_sorted,
            "consensus_max_pairwise_q": q_pair,
        }

    return {
        "quorum_tier": "CONTESTED_ORACLE",
        "consensus_lineages": [],
        "dissenting_lineages": voters,
        "max_cliques": cliques_sorted,
        "consensus_max_pairwise_q": None,
    }


def evaluate_osb4_consensus(
    *,
    deck_id: str,
    pdk: str,
    lineage_registry: dict[str, Any],
    engine_runs: dict[str, dict[str, Any]],
    pairwise_q: dict[tuple[str, str], float],
    agree_threshold: float = CONSENSUS_AGREE_THRESHOLD,
    self_conv_threshold: float = SELF_CONV_MAX_THRESHOLD,
    force_self_conv_audit: bool = False,
) -> dict[str, Any]:
    """Evaluate osb/4 equal-peer consensus for one deck across all engines."""
    require(_is_valid_pos_float(agree_threshold), f"invalid agree_threshold: {agree_threshold!r}")
    require(_is_valid_pos_float(self_conv_threshold), f"invalid self_conv_threshold: {self_conv_threshold!r}")

    reg_engines = lineage_registry["engines"]
    reg_sha = sha256_canonical(lineage_registry)
    pdk_norm = pdk.strip().lower()
    norm_q = _validate_and_normalize_pairwise_q(pairwise_q)

    engine_dispositions: dict[str, dict[str, Any]] = {}
    by_lineage: dict[str, list[str]] = defaultdict(list)

    for eid in sorted(engine_runs.keys()):
        require(eid in reg_engines, f"engine {eid!r} missing from LINEAGE.toml")
        meta = reg_engines[eid]
        lineage = meta["solver_lineage"]
        run = engine_runs[eid]

        raw_gate = run.get("gate_status", "ELIGIBLE")
        require(
            isinstance(raw_gate, str) and raw_gate in ALLOWED_GATE_STATUSES,
            f"unknown gate_status for {eid!r}: {raw_gate!r}",
        )
        gate_status = raw_gate
        ref_status = str(run.get("ref_status", "NOT_RUN"))
        ref_wall = run.get("ref_wall_s")
        if ref_wall is not None:
            require(_is_valid_pos_float(ref_wall), f"invalid ref_wall_s for {eid!r}: {ref_wall!r}")
            ref_wall = float(ref_wall)

        reg_backend = meta.get("model_backends", {}).get(pdk_norm)
        run_backend = run.get("model_backend")
        if reg_backend and run_backend is not None:
            require(
                run_backend == reg_backend,
                f"engine {eid!r} model_backend mismatch on {pdk_norm}: run={run_backend!r} != registry={reg_backend!r}",
            )
        model_backend = reg_backend
        model_sha = run.get("model_binary_sha256")

        # Fail-closed: LINEAGE.toml is sole authority for PDK support (cannot be bypassed by run.model_backend!)
        if gate_status == "ELIGIBLE" and not model_backend:
            gate_status = "UNSUPPORTED_PDK"

        if gate_status in DISQUALIFYING_GATE_STATUSES:
            engine_dispositions[eid] = {
                "solver_lineage": lineage,
                "model_backend": model_backend,
                "model_binary_sha256": model_sha,
                "gate_status": gate_status,
                "voting_status": gate_status,
                "eligible_to_vote": False,
                "eligible_for_pass": False,
                "ref_wall_s": ref_wall,
            }
            continue

        if ref_status not in CONVERGED_RUN_STATUSES:
            engine_dispositions[eid] = {
                "solver_lineage": lineage,
                "model_backend": model_backend,
                "model_binary_sha256": model_sha,
                "gate_status": "ELIGIBLE",
                "voting_status": ref_status,
                "eligible_to_vote": False,
                "eligible_for_pass": True,  # Phase C RECOMMENDED can still run & score
                "ref_wall_s": ref_wall,
            }
            continue

        engine_dispositions[eid] = {
            "solver_lineage": lineage,
            "model_backend": model_backend,
            "model_binary_sha256": model_sha,
            "gate_status": "ELIGIBLE",
            "voting_status": "CONVERGED",
            "eligible_to_vote": True,
            "eligible_for_pass": True,
            "ref_wall_s": ref_wall,
        }
        by_lineage[lineage].append(eid)

    # Step 2: Require complete pairwise_q across all converged eligible engines & check disagreement
    converged_engines = sorted(
        eid for eid, d in engine_dispositions.items() if d["eligible_to_vote"]
    )
    any_disagreement = False
    for a, b in combinations(converged_engines, 2):
        q = _lookup_pairwise_q(norm_q, a, b)
        require(q is not None, f"missing pairwise_q for converged engine pair ({a!r}, {b!r})")
        if q > agree_threshold:
            any_disagreement = True
    self_conv_required = bool(any_disagreement or force_self_conv_audit)

    def _check_self_conv(eid: str) -> str:
        run = engine_runs[eid]
        sc_status = run.get("self_conv_status")
        sc_q = run.get("self_conv_q")
        if sc_status is not None and sc_status not in CONVERGED_RUN_STATUSES:
            return f"SELF_CONV_{sc_status}"
        if sc_q is not None:
            require(_is_valid_nonneg_float(sc_q), f"invalid self_conv_q for {eid!r}: {sc_q!r}")
            return "PASS" if float(sc_q) <= self_conv_threshold else "SELF_UNSTABLE"
        return "SELF_CONV_MISSING" if self_conv_required else "NOT_NEEDED"

    # Step 3: Resolve each solver_lineage to 0 or 1 representative vote (E2 sibling tiebreak)
    lineage_votes: dict[str, dict[str, Any]] = {}
    lineage_audit: dict[str, dict[str, Any]] = {}

    for lineage in sorted(by_lineage.keys()):
        members = sorted(by_lineage[lineage])
        if len(members) == 1:
            eid = members[0]
            sc = _check_self_conv(eid)
            if sc not in ("PASS", "NOT_NEEDED"):
                engine_dispositions[eid]["voting_status"] = sc
                engine_dispositions[eid]["eligible_to_vote"] = False
                lineage_audit[lineage] = {"status": sc, "members": members, "active_members": []}
                continue
            lineage_votes[lineage] = {
                "members": [eid],
                "ref_wall_s": engine_dispositions[eid]["ref_wall_s"],
                "backend_keys": {
                    _canonical_backend_key(
                        engine_dispositions[eid]["model_backend"],
                        engine_dispositions[eid]["model_binary_sha256"],
                    )
                },
                "model_backends": {engine_dispositions[eid]["model_backend"]},
            }
            lineage_audit[lineage] = {"status": "VOTED", "members": members, "active_members": [eid]}
            continue

        def _pair_exceeds(a: str, b: str) -> bool:
            q = _lookup_pairwise_q(norm_q, a, b)
            return q is None or q > agree_threshold

        sibling_disagree = any(_pair_exceeds(a, b) for a, b in combinations(members, 2))
        surviving: list[str] = []
        for eid in members:
            sc = _check_self_conv(eid)
            if sc not in ("PASS", "NOT_NEEDED"):
                engine_dispositions[eid]["voting_status"] = sc
                engine_dispositions[eid]["eligible_to_vote"] = False
            else:
                surviving.append(eid)

        if not surviving:
            lineage_audit[lineage] = {
                "status": "SELF_CONV_FAILED_ALL",
                "members": members,
                "active_members": [],
            }
            continue

        still_split = any(_pair_exceeds(a, b) for a, b in combinations(surviving, 2))
        if still_split:
            for eid in surviving:
                engine_dispositions[eid]["voting_status"] = "LINEAGE_SPLIT"
                engine_dispositions[eid]["eligible_to_vote"] = False
            lineage_audit[lineage] = {
                "status": "LINEAGE_SPLIT",
                "members": members,
                "active_members": [],
                "split_siblings": surviving,
            }
            continue

        walls = [
            engine_dispositions[e]["ref_wall_s"]
            for e in surviving
            if engine_dispositions[e]["ref_wall_s"] is not None
        ]
        lineage_votes[lineage] = {
            "members": surviving,
            "ref_wall_s": statistics.median(walls) if walls else None,
            "backend_keys": {
                _canonical_backend_key(
                    engine_dispositions[e]["model_backend"],
                    engine_dispositions[e]["model_binary_sha256"],
                )
                for e in surviving
            },
            "model_backends": {engine_dispositions[e]["model_backend"] for e in surviving},
        }
        lineage_audit[lineage] = {
            "status": "VOTED_AFTER_SIBLING_TIEBREAK" if sibling_disagree else "VOTED",
            "members": members,
            "active_members": surviving,
        }

    # Step 4: Lineage-level pairwise distance matrix (complete, worst-case max across active siblings)
    lineage_pairwise_q: dict[tuple[str, str], float] = {}
    for la, lb in combinations(sorted(lineage_votes.keys()), 2):
        qs: list[float] = []
        for ea in lineage_votes[la]["members"]:
            for eb in lineage_votes[lb]["members"]:
                q = _lookup_pairwise_q(norm_q, ea, eb)
                require(q is not None, f"missing pairwise_q for active lineage pair ({ea!r}, {eb!r})")
                qs.append(q)
        lineage_pairwise_q[_pair_key(la, lb)] = max(qs)

    # Step 5: Compute primary quorum & exact 2-axis model-backend independence
    primary = _resolve_quorum(lineage_votes, lineage_pairwise_q, agree_threshold=agree_threshold)
    quorum_tier = primary["quorum_tier"]
    consensus_lineages = primary["consensus_lineages"]

    cons_backend_keys: set[str] = set()
    cons_backend_names: set[str] = set()
    for lin in consensus_lineages:
        cons_backend_keys |= lineage_votes[lin]["backend_keys"]
        cons_backend_names |= lineage_votes[lin]["model_backends"]

    distinct_model_backends = len(cons_backend_keys)
    shared_model = (len(consensus_lineages) >= 2 and distinct_model_backends == 1)

    # Step 6: Symmetric Leave-One-Lineage-Out (LOLO) audit across EVERY lineage
    lolo_audit: dict[str, dict[str, Any]] = {}
    all_seen_lineages = sorted({reg_engines[e]["solver_lineage"] for e in engine_runs})
    for lin in all_seen_lineages:
        reduced_votes = {k: v for k, v in lineage_votes.items() if k != lin}
        reduced_q = {k: v for k, v in lineage_pairwise_q.items() if lin not in k}
        res_without = _resolve_quorum(reduced_votes, reduced_q, agree_threshold=agree_threshold)
        remaining_consensus_support = len([c for c in consensus_lineages if c != lin])
        lolo_weak = (
            quorum_tier == "STRONG_CONSENSUS"
            and lin in consensus_lineages
            and res_without["quorum_tier"] != "STRONG_CONSENSUS"
        )
        lolo_audit[lin] = {
            "in_consensus": lin in consensus_lineages,
            "quorum_without_lineage": res_without["quorum_tier"],
            "consensus_lineages_without": res_without["consensus_lineages"],
            "lolo_support": remaining_consensus_support if consensus_lineages else 0,
            "lolo_weak": lolo_weak,
        }

    # Step 7: Compute E1 t_tier = median(converging lineage-representative REFERENCE walls)
    rep_walls = [
        v["ref_wall_s"]
        for v in lineage_votes.values()
        if v.get("ref_wall_s") is not None
    ]
    t_tier_s = statistics.median(rep_walls) if rep_walls else None

    return {
        "schema_version": OSB4_CONSENSUS_SCHEMA,
        "lineage_version": lineage_registry["lineage_version"],
        "lineage_registry_sha256": reg_sha,
        "deck_id": deck_id,
        "pdk": pdk_norm,
        "quorum_tier": quorum_tier,
        "is_headline_scored": quorum_tier == "STRONG_CONSENSUS",
        "is_provisional_scored": quorum_tier == "PROVISIONAL_CONSENSUS",
        "consensus_lineages": consensus_lineages,
        "consensus_solver_lineage_count": len(consensus_lineages),
        "consensus_model_backends": sorted(b for b in cons_backend_names if b),
        "consensus_model_backend_count": distinct_model_backends,
        "shared_model": shared_model,
        "dissenting_lineages": primary["dissenting_lineages"],
        "consensus_max_pairwise_q": primary["consensus_max_pairwise_q"],
        "self_conv_required": self_conv_required,
        "t_tier_s": t_tier_s,
        "lineage_audit": lineage_audit,
        "lolo_audit": lolo_audit,
        "lolo_weak_any": any(v["lolo_weak"] for v in lolo_audit.values()),
        "engine_dispositions": engine_dispositions,
    }


def _canonical_backend_key(model_backend: str | None, model_binary_sha256: str | None) -> str:
    """Collapse identically-hashed compiled model binaries (e.g. shared .osdi SHA) into 1 backend key."""
    if isinstance(model_binary_sha256, str) and model_binary_sha256.strip():
        return f"sha256:{model_binary_sha256.strip().lower()}"
    require(isinstance(model_backend, str) and bool(model_backend.strip()), "voting engine missing model_backend")
    return f"name:{model_backend.strip().lower()}"


def score_phase_c_against_consensus(
    consensus: dict[str, Any],
    lineage_registry: dict[str, Any],
    phase_c_runs: dict[str, dict[str, Any]],
    *,
    roster: list[str] | None = None,
    pass_threshold: float = CONTESTANT_PASS_THRESHOLD,
) -> dict[str, Any]:
    """Score Phase C (RECOMMENDED) runs symmetrically against osb/4 consensus.

    - Contestant accuracy gate defaults to `pass_threshold = 1.0` (normalized q <= 1.0 -> PASS).
    - Disqualifications from EITHER consensus OR Phase C are irreversible (never overridden by "ELIGIBLE").
    - Full pre-declared `roster` (defaulting to consensus engines union phase_c engines) stays in Coverage denominator.
    - When `q_vs_consensus_lineages` dict is supplied, recomputes worst-case `max_q_vs_consensus` across ALL consensus lineages.
    """
    require(_is_valid_pos_float(pass_threshold), f"invalid pass_threshold: {pass_threshold!r}")
    reg_engines = lineage_registry["engines"]
    require(
        consensus.get("lineage_registry_sha256") == sha256_canonical(lineage_registry),
        "lineage_registry SHA mismatch between consensus and Phase C scoring",
    )

    tier = consensus["quorum_tier"]
    consensus_lineages = sorted(consensus["consensus_lineages"])
    cons_set = set(consensus_lineages)
    eng_disp = consensus["engine_dispositions"]
    lolo = consensus["lolo_audit"]
    pdk_norm = consensus["pdk"]

    full_roster = sorted(set(roster or []) | set(eng_disp.keys()) | set(phase_c_runs.keys()))
    rows: dict[str, dict[str, Any]] = {}
    pass_walls_by_lineage: dict[str, list[float]] = defaultdict(list)

    for eid in full_roster:
        require(eid in reg_engines, f"engine {eid!r} missing from LINEAGE.toml")
        meta = reg_engines[eid]
        lineage = meta["solver_lineage"]
        run = phase_c_runs.get(eid)

        # Irreversible disqualification check across consensus + Phase C + LINEAGE.toml PDK coverage
        cons_gate = eng_disp[eid]["gate_status"] if eid in eng_disp else "UNVERIFIED_CONSENSUS_ABSENT"
        run_gate = run.get("gate_status", "ELIGIBLE") if run is not None else "ELIGIBLE"
        require(
            isinstance(run_gate, str) and run_gate in ALLOWED_GATE_STATUSES,
            f"unknown Phase C gate_status for {eid!r}: {run_gate!r}",
        )
        # Authoritative PDK support comes strictly from LINEAGE.toml (cannot be spoofed via run.model_backend)
        reg_pdk_backend = meta.get("model_backends", {}).get(pdk_norm)
        if run is not None and run.get("model_backend") is not None and reg_pdk_backend:
            require(
                run.get("model_backend") == reg_pdk_backend,
                f"Phase C engine {eid!r} model_backend mismatch: {run.get('model_backend')!r} != {reg_pdk_backend!r}",
            )
        has_pdk_backend = bool(reg_pdk_backend)

        effective_disq: str | None = None
        if cons_gate in DISQUALIFYING_GATE_STATUSES:
            effective_disq = cons_gate
        elif run_gate in DISQUALIFYING_GATE_STATUSES:
            effective_disq = run_gate
        elif not has_pdk_backend:
            effective_disq = "UNSUPPORTED_PDK"
        elif cons_gate == "UNVERIFIED_CONSENSUS_ABSENT":
            effective_disq = "UNVERIFIED_CONSENSUS_ABSENT"

        wall_s: float | None = None
        max_q: float | None = None
        if run is None:
            verdict = effective_disq if (effective_disq in DISQUALIFYING_GATE_STATUSES) else "NOT_RUN"
        else:
            raw_wall = run.get("wall_s")
            if raw_wall is not None:
                require(_is_valid_pos_float(raw_wall), f"invalid Phase C wall_s for {eid!r}: {raw_wall!r}")
                wall_s = float(raw_wall)

            raw_status = str(run.get("status", "NOT_RUN"))
            # Reject forged verdict statuses in input status field
            require(
                raw_status not in ("PASS", "PASS_PROVISIONAL"),
                f"Phase C input status for {eid!r} must be execution status ('OK'), not forged verdict {raw_status!r}",
            )

            # Recompute worst-case q across all consensus lineages when per-lineage map is provided
            per_lin_q = run.get("q_vs_consensus_lineages")
            if per_lin_q is not None and consensus_lineages:
                require(isinstance(per_lin_q, dict), f"q_vs_consensus_lineages for {eid!r} must be dict")
                vals: list[float] = []
                for clin in consensus_lineages:
                    if clin not in per_lin_q:
                        vals = []
                        break
                    qv = per_lin_q[clin]
                    require(_is_valid_nonneg_float(qv), f"invalid q_vs_consensus_lineages[{clin!r}] for {eid!r}: {qv!r}")
                    vals.append(float(qv))
                max_q = max(vals) if len(vals) == len(consensus_lineages) else None
            elif run.get("max_q_vs_consensus") is not None:
                qv = run["max_q_vs_consensus"]
                require(_is_valid_nonneg_float(qv), f"invalid max_q_vs_consensus for {eid!r}: {qv!r}")
                max_q = float(qv)

            if effective_disq is not None:
                verdict = effective_disq
            elif raw_status not in CONVERGED_RUN_STATUSES:
                verdict = raw_status  # TIMEOUT, DC_FAIL, CRASH, OOM, etc.
            elif tier not in ("STRONG_CONSENSUS", "PROVISIONAL_CONSENSUS"):
                verdict = "UNSCORED_NO_CONSENSUS"
            elif max_q is None:
                verdict = "MISSING_WAVEFORM_COMPARE"
            elif max_q <= pass_threshold:
                verdict = "PASS" if tier == "STRONG_CONSENSUS" else "PASS_PROVISIONAL"
                if wall_s is not None:
                    pass_walls_by_lineage[lineage].append(wall_s)
            else:
                verdict = "WRONG_ANSWER"

        lolo_info = lolo.get(lineage, {})
        rows[eid] = {
            "engine_id": eid,
            "solver_lineage": lineage,
            "verdict": verdict,
            "wall_s": wall_s,
            "max_q_vs_consensus": max_q,
            "in_consensus": lineage in cons_set,
            "lolo_support": lolo_info.get("lolo_support", len(consensus_lineages)),
            "relative_to_median_pass_lineage": None,
        }

    # Neutral per-deck timing denominator: median of PASS lineage representative walls (ZERO privileged anchor!)
    lineage_med_walls = [statistics.median(ws) for ws in pass_walls_by_lineage.values() if ws]
    neutral_baseline_s = statistics.median(lineage_med_walls) if lineage_med_walls else None
    if neutral_baseline_s is not None and neutral_baseline_s > 0.0:
        for r in rows.values():
            if r["verdict"] in ("PASS", "PASS_PROVISIONAL") and r["wall_s"] is not None:
                r["relative_to_median_pass_lineage"] = round(r["wall_s"] / neutral_baseline_s, 4)

    return {
        "schema_version": OSB4_CONSENSUS_SCHEMA,
        "deck_id": consensus["deck_id"],
        "pdk": pdk_norm,
        "quorum_tier": tier,
        "table_bucket": (
            "HEADLINE_STRONG"
            if tier == "STRONG_CONSENSUS"
            else ("PROVISIONAL" if tier == "PROVISIONAL_CONSENSUS" else "UNSCORED")
        ),
        "shared_model": consensus["shared_model"],
        "neutral_baseline_s": neutral_baseline_s,
        "rows": rows,
    }
