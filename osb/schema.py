# SPDX-License-Identifier: Apache-2.0
"""osb/3 fail-closed schemas, strict JSON helpers, orthogonal version IDs, and deterministic hashing."""
from __future__ import annotations

import hashlib
import json
import math
import re
import tomllib
from pathlib import Path
from typing import Any

from . import OSB_BUCKETS, OSB_PROTOCOL_ID, OSB_SCHEMA_VERSION

ALLOWED_SPDX = frozenset({
    "Apache-2.0", "MIT", "BSD-3-Clause", "BSD-2-Clause", "SHL-2.1", "ISC", "ECL-2.0",
    "MPL-2.0", "GPL-3.0-only", "GPL-3.0-or-later", "LGPL-2.1-or-later",
})
ALLOWED_ORIGINS = frozenset({"REAL_RC_PEX", "REAL_C_PEX"})
ALLOWED_STIMULUS_ORIGINS = frozenset({"upstream_tb", "minimal_standard_tb"})
ALLOWED_PROFILE_ORIGINS = frozenset({
    "upstream_documented",
    "upstream_maintainer_pr",
    "standard_engineering_default",
})
ALLOWED_BUILD_MODES = frozenset({"source_native", "binary_only"})
ALLOWED_ROW_STATUSES = frozenset({
    "PASS",
    "WRONG_ANSWER",
    "CONVERGENCE_FAIL",
    "CRASH",
    "OOM",
    "TIMEOUT",
    "PARSE_UNSUPPORTED",
    "QUARANTINED_STEP0",
    "ORACLE_INELIGIBLE",
    "CANARY_DISQUALIFIED",
    "INFRA_ERROR",
})

SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
COMMIT40_RE = re.compile(r"^[0-9a-f]{40}$")
ID_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{1,63}$")

ORTHOGONAL_VERSION_KEYS = (
    "schema_version",
    "protocol_id",
    "suite_id",
    "oracle_id",
    "environment_id",
    "engine_build_id",
    "campaign_id",
)


def is_valid_nonneg_number(x: Any) -> bool:
    """Return True iff x is a finite non-negative non-bool int/float."""
    return isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x) and float(x) >= 0.0


def is_valid_pos_number(x: Any) -> bool:
    """Return True iff x is a finite strictly-positive non-bool int/float."""
    return isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x) and float(x) > 0.0


def canonical_json(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False)


def _reject_constant(val: str) -> Any:
    raise ValueError(f"non-standard JSON constant rejected: {val!r}")


def _reject_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for k, v in pairs:
        if k in out:
            raise ValueError(f"duplicate JSON object key rejected: {k!r}")
        out[k] = v
    return out


def strict_json_loads(text: str) -> Any:
    """Fail-closed JSON parser rejecting NaN/Infinity and duplicate object keys."""
    return json.loads(text, parse_constant=_reject_constant, object_pairs_hook=_reject_duplicate_keys)


def sha256_canonical(obj: Any) -> str:
    return hashlib.sha256(canonical_json(obj).encode("utf-8")).hexdigest()


def upstream_tiebreak_hash(repo_url: str, commit_sha: str, original_path: str) -> str:
    """Immutable Phase 1 lexicographic tie-breaker: SHA256(repo_url || commit_sha || original_path)."""
    payload = f"{repo_url.strip()}||{commit_sha.strip().lower()}||{original_path.strip()}"
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def require(cond: bool, msg: str) -> None:
    if not cond:
        raise ValueError(msg)


def validate_version_ids(meta: dict[str, Any], *, require_all: bool = True) -> None:
    require(meta.get("schema_version") == OSB_SCHEMA_VERSION,
            f"unsupported schema_version: {meta.get('schema_version')!r}")
    require(meta.get("protocol_id") == OSB_PROTOCOL_ID,
            f"unsupported protocol_id: {meta.get('protocol_id')!r}")
    if require_all:
        for k in ORTHOGONAL_VERSION_KEYS:
            v = meta.get(k)
            require(isinstance(v, str) and bool(v.strip()), f"missing orthogonal version key: {k}")


def validate_adapter_config(cfg: dict[str, Any]) -> None:
    """Validate simulators/<engine>/adapter.toml (parsed dict). Bans per-deck overrides."""
    eng = cfg.get("engine_id")
    require(isinstance(eng, str) and bool(ID_RE.match(eng)), f"invalid engine_id: {eng!r}")
    require(cfg.get("spdx_license") in ALLOWED_SPDX, f"{eng}: disallowed spdx_license {cfg.get('spdx_license')!r}")
    require(cfg.get("build_mode") in ALLOWED_BUILD_MODES, f"{eng}: invalid build_mode {cfg.get('build_mode')!r}")
    commit = cfg.get("pinned_commit", "")
    require(isinstance(commit, str) and (bool(COMMIT40_RE.match(commit)) or bool(SHA256_RE.match(commit))),
            f"{eng}: pinned_commit must be 40-char git SHA or 64-char tarball SHA-256")
    require("per_deck_overrides" not in cfg and "deck_overrides" not in cfg,
            f"{eng}: per-deck overrides are strictly forbidden in osb/3")

    profiles = cfg.get("profiles")
    require(isinstance(profiles, dict) and "default" in profiles, f"{eng}: missing profiles.default")
    default_p = profiles["default"]
    require(isinstance(default_p, dict) and not default_p.get("flags"),
            f"{eng}: profiles.default must have zero extra flags")

    for pname in ("core_recommended", "large_recommended"):
        if pname not in profiles:
            continue
        p = profiles[pname]
        require(isinstance(p, dict), f"{eng}: invalid profile {pname}")
        require(isinstance(p.get("flags"), list) and all(isinstance(x, str) for x in p["flags"]),
                f"{eng}: {pname}.flags must be list[str]")
        require(p.get("profile_origin") in ALLOWED_PROFILE_ORIGINS,
                f"{eng}: {pname}.profile_origin must be one of {sorted(ALLOWED_PROFILE_ORIGINS)}")
        require(isinstance(p.get("help_doc_ref"), str) and bool(p["help_doc_ref"].strip()),
                f"{eng}: {pname}.help_doc_ref required (public --help/doc citation)")
        require("decks" not in p and "per_deck" not in p, f"{eng}: {pname} cannot contain per-deck overrides")


def validate_ledger_entry(entry: dict[str, Any]) -> None:
    """Validate one candidate_ledger.jsonl record (Zero-Zams All-Open two-phase admission)."""
    cid = entry.get("id")
    require(isinstance(cid, str) and bool(ID_RE.match(cid)), f"invalid candidate id: {cid!r}")
    require(entry.get("bucket") in OSB_BUCKETS, f"{cid}: invalid bucket {entry.get('bucket')!r}")
    require(entry.get("origin") in ALLOWED_ORIGINS, f"{cid}: invalid origin {entry.get('origin')!r}")
    require(entry.get("spdx_license") in ALLOWED_SPDX, f"{cid}: disallowed license {entry.get('spdx_license')!r}")
    require(entry.get("stimulus_origin") in ALLOWED_STIMULUS_ORIGINS,
            f"{cid}: invalid stimulus_origin {entry.get('stimulus_origin')!r}")
    require(isinstance(entry.get("org"), str) and bool(entry["org"].strip()), f"{cid}: missing org")
    require(isinstance(entry.get("lineage_id"), str) and bool(entry["lineage_id"].strip()), f"{cid}: missing lineage_id")
    require(isinstance(entry.get("repository"), str) and entry["repository"].startswith("https://"),
            f"{cid}: invalid repository URL")
    require(isinstance(entry.get("commit"), str) and bool(COMMIT40_RE.match(entry["commit"])),
            f"{cid}: commit must be 40-char SHA")
    require(isinstance(entry.get("source"), str) and bool(entry["source"].strip()), f"{cid}: missing source path")
    require(isinstance(entry.get("deck_sha256"), str) and bool(SHA256_RE.match(entry["deck_sha256"])),
            f"{cid}: invalid deck_sha256")

    # Zero-Zams invariant on Phase 0 & Phase 1!
    p0 = entry.get("phase0") or {}
    require(p0.get("floor_oracle") != "zams", f"{cid}: Zams is forbidden as floor_oracle")
    scale_count = p0.get("horizon_adjustments", 0)
    require(isinstance(scale_count, int) and not isinstance(scale_count, bool) and 0 <= scale_count <= 1,
            f"{cid}: Phase 0 allows at most 1 stop_s horizon adjustment")

    p1 = entry.get("phase1") or {}
    oracles = p1.get("oracles") or {}
    require("zams" not in {k.lower() for k in oracles}, f"{cid}: Zams is strictly forbidden in Phase 1 oracles")


def load_ledger(path: Path) -> list[dict[str, Any]]:
    entries = []
    seen = set()
    for lineno, raw in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        s = raw.strip()
        if not s:
            continue
        rec = strict_json_loads(s)
        validate_ledger_entry(rec)
        if rec["id"] in seen:
            raise ValueError(f"{path}:{lineno}: duplicate candidate id {rec['id']!r}")
        seen.add(rec["id"])
        entries.append(rec)
    return entries


def load_oracle_registry(path: Path) -> dict[str, dict[str, Any]]:
    """Load frozen oracle_versions.toml and enforce Zero-Zams."""
    data = tomllib.loads(path.read_text(encoding="utf-8"))
    oracles = data.get("oracles")
    require(isinstance(oracles, dict) and bool(oracles), f"{path}: missing [oracles] registry")
    require("zams" not in {k.lower() for k in oracles}, f"{path}: Zams forbidden in oracle registry")
    out: dict[str, dict[str, Any]] = {}
    for oid, info in oracles.items():
        require(isinstance(info, dict), f"{path}: invalid oracle record {oid!r}")
        backend = info.get("backend")
        require(isinstance(backend, str) and bool(backend.strip()), f"{path}: oracle {oid!r} missing backend")
        out[oid] = dict(info)
    return out


def load_ledger_with_phase1(
    ledger_path: Path,
    phase1_path: Path | None = None,
    oracle_registry_path: Path | None = None,
) -> list[dict[str, Any]]:
    """Join immutable candidate_ledger.jsonl with sidecar phase1_evidence.jsonl by (id, deck_sha256)."""
    entries = load_ledger(ledger_path)
    if phase1_path is None:
        return entries

    registry = load_oracle_registry(oracle_registry_path) if oracle_registry_path is not None else None
    p1_by_id: dict[str, dict[str, Any]] = {}
    for lineno, raw in enumerate(phase1_path.read_text(encoding="utf-8").splitlines(), 1):
        s = raw.strip()
        if not s:
            continue
        rec = strict_json_loads(s)
        cid = rec.get("id")
        require(isinstance(cid, str) and bool(cid), f"{phase1_path}:{lineno}: missing candidate id")
        require(cid not in p1_by_id, f"{phase1_path}:{lineno}: duplicate phase1 record for {cid!r}")
        p1_by_id[cid] = rec

    ledger_ids = {e["id"] for e in entries}
    extra_ids = sorted(set(p1_by_id) - ledger_ids)
    require(not extra_ids, f"phase1 sidecar contains unknown candidate ids: {extra_ids}")

    merged: list[dict[str, Any]] = []
    for e in entries:
        ec = dict(e)
        cid = ec["id"]
        if ec.get("static_rejected"):
            if cid in p1_by_id:
                rec = p1_by_id[cid]
                require(rec.get("deck_sha256") == ec["deck_sha256"],
                        f"phase1 sidecar deck_sha256 mismatch for static_rejected {cid!r}")
                require(rec.get("status") == "STATIC_REJECTED" and not (rec.get("oracles") or {}),
                        f"static_rejected candidate {cid!r} must not carry Phase 1 oracle runs")
            merged.append(ec)
            continue

        require(cid in p1_by_id, f"phase1 sidecar missing active candidate {cid!r}")
        rec = p1_by_id[cid]
        require(rec.get("deck_sha256") == ec["deck_sha256"],
                f"phase1 sidecar deck_sha256 mismatch for {cid!r}: {rec.get('deck_sha256')} != {ec['deck_sha256']}")

        raw_oracles = rec.get("oracles")
        require(isinstance(raw_oracles, dict), f"phase1 sidecar {cid!r}: missing oracles dict")
        require("zams" not in {k.lower() for k in raw_oracles}, f"phase1 sidecar {cid!r}: Zams forbidden")

        norm_oracles: dict[str, dict[str, Any]] = {}
        for oid, oinfo in raw_oracles.items():
            require(isinstance(oinfo, dict), f"phase1 sidecar {cid!r}: invalid oracle entry {oid!r}")
            if registry is not None:
                require(oid in registry, f"phase1 sidecar {cid!r}: unregistered oracle {oid!r}")
                backend = registry[oid]["backend"]
            else:
                backend = str(oinfo.get("backend") or oid)
            norm_oracles[oid] = {**oinfo, "backend": backend}

        pw = rec.get("pairwise_max_q")
        require(isinstance(pw, dict), f"phase1 sidecar {cid!r}: missing pairwise_max_q dict")
        ec["phase1"] = {
            "oracles": norm_oracles,
            "pairwise_max_q": dict(pw),
        }
        validate_ledger_entry(ec)
        merged.append(ec)

    return merged


def validate_temporal_lock(adapter_commit_ts: dict[str, int], ledger_lock_ts: int) -> None:
    """CI guard: every adapter.toml RECOMMENDED profile MUST be committed <= Ledger Lock."""
    violations = sorted(
        f"{eng} (adapter_ts={ts} > ledger_lock_ts={ledger_lock_ts})"
        for eng, ts in adapter_commit_ts.items()
        if ts > ledger_lock_ts
    )
    require(not violations, "Temporal Lock violation (adapter.toml modified after Ledger Lock): " + "; ".join(violations))
