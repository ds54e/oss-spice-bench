# SPDX-License-Identifier: Apache-2.0
"""osb/3 fail-closed schemas, strict JSON helpers, privacy sanitizer, and sidecar ledger join."""
from __future__ import annotations

import hashlib
import json
import math
import re
import tomllib
from pathlib import Path
from typing import Any

from . import ORACLE_AGREE_MAX_FRACTION, OSB_BUCKETS, OSB_PROTOCOL_ID, OSB_SCHEMA_VERSION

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

PHASE1_RECORD_KEYS = frozenset({"id", "deck_sha256", "status", "oracles", "pairwise_max_q", "peak_detail"})
PHASE1_RECORD_STATUSES = frozenset({"EVALUATED", "STATIC_REJECTED"})
PHASE1_ORACLE_KEYS = frozenset({
    "status", "backend", "self_q", "self_pass", "wall_a_s", "wall_b_s", "diagnostic_code", "error_summary",
})
PHASE1_ORACLE_STATUSES = frozenset({
    "SELF_CONVERGED", "SELF_DIVERGED", "FAILED", "TIMEOUT", "QUARANTINED_STEP0",
})
PHASE1_PEAK_DETAIL_KEYS = frozenset({"pair", "node", "t_peak_s", "rmse_pct", "peak_pct", "supply_pct"})

SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
COMMIT40_RE = re.compile(r"^[0-9a-f]{40}$")
ID_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{1,63}$")

_FORBIDDEN_PUBLIC_PATTERNS = (
    ("internal_worker_hostname", re.compile(r"\bdot-worker-\d+\b", re.IGNORECASE)),
    ("local_home_path", re.compile(r"(?:/home/[A-Za-z0-9._-]+|/Users/[A-Za-z0-9._-]+)")),
    ("local_scratch_path", re.compile(r"/tmp/v03_[A-Za-z0-9._-]*")),
    ("ssh_user_target", re.compile(r"\bubuntu@")),
    ("rfc1918_private_ip", re.compile(
        r"\b(?:10(?:\.\d{1,3}){3}|172\.(?:1[6-9]|2\d|3[01])(?:\.\d{1,3}){2}|192\.168(?:\.\d{1,3}){2})\b"
    )),
)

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


def assert_clean_public_text(text: str, *, context: str = "public artifact") -> None:
    """Fail closed if any internal hostname, private IPv4, or local path leaks into public text."""
    for label, pat in _FORBIDDEN_PUBLIC_PATTERNS:
        m = pat.search(text)
        if m:
            raise ValueError(f"{context}: forbidden {label} leaked ({m.group(0)!r})")


def assert_clean_public_obj(obj: Any, *, context: str = "public object") -> None:
    """Recursively scan all dict keys and string values for forbidden private/internal leaks."""
    if isinstance(obj, str):
        assert_clean_public_text(obj, context=context)
    elif isinstance(obj, dict):
        for k, v in obj.items():
            if isinstance(k, str):
                assert_clean_public_text(k, context=f"{context}.key")
            assert_clean_public_obj(v, context=f"{context}.{k}")
    elif isinstance(obj, (list, tuple)):
        for i, item in enumerate(obj):
            assert_clean_public_obj(item, context=f"{context}[{i}]")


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


def load_oracle_registry_with_raw(path: Path) -> tuple[dict[str, dict[str, Any]], dict[str, Any], str]:
    """Load frozen oracle_versions.toml, normalize backend/model_backend, and compute canonical oracle_id."""
    parsed = tomllib.loads(path.read_text(encoding="utf-8"))
    oracles = parsed.get("oracles")
    require(isinstance(oracles, dict) and bool(oracles), f"{path}: missing [oracles] registry")
    require("zams" not in {k.lower() for k in oracles}, f"{path}: Zams forbidden in oracle registry")
    norm: dict[str, dict[str, Any]] = {}
    for oid, info in oracles.items():
        require(isinstance(info, dict), f"{path}: invalid oracle record {oid!r}")
        b1 = info.get("backend")
        b2 = info.get("model_backend")
        if b1 is not None and b2 is not None:
            require(b1 == b2, f"{path}: oracle {oid!r} has conflicting backend ({b1!r}) vs model_backend ({b2!r})")
        backend = b1 if b1 is not None else b2
        require(isinstance(backend, str) and bool(backend.strip()),
                f"{path}: oracle {oid!r} missing backend / model_backend")
        norm[oid] = {**info, "backend": backend}
    oracle_id = sha256_canonical(parsed)
    return norm, parsed, oracle_id


def load_oracle_registry(path: Path) -> dict[str, dict[str, Any]]:
    norm, _, _ = load_oracle_registry_with_raw(path)
    return norm


def _validate_safe_md_str(val: Any, *, field: str) -> str:
    require(isinstance(val, str) and bool(val.strip()), f"{field}: must be non-empty string")
    require(not any(ch in val for ch in ("\n", "\r", "|", "`")),
            f"{field}: contains disallowed markdown control character: {val!r}")
    assert_clean_public_text(val, context=field)
    return val


def _validate_peak_detail(raw: Any, *, cid: str) -> list[dict[str, Any]]:
    if raw is None:
        return []
    require(isinstance(raw, list), f"{cid}: peak_detail must be a list of flat dicts")
    out: list[dict[str, Any]] = []
    for idx, item in enumerate(raw):
        require(isinstance(item, dict), f"{cid}: peak_detail[{idx}] must be a dict")
        unknown = set(item) - PHASE1_PEAK_DETAIL_KEYS
        require(not unknown, f"{cid}: peak_detail[{idx}] has unknown keys: {sorted(unknown)}")
        clean: dict[str, Any] = {}
        clean["pair"] = _validate_safe_md_str(item.get("pair"), field=f"{cid}.peak_detail[{idx}].pair")
        clean["node"] = _validate_safe_md_str(item.get("node"), field=f"{cid}.peak_detail[{idx}].node")
        for nf in ("t_peak_s", "rmse_pct", "peak_pct"):
            v = item.get(nf)
            require(is_valid_nonneg_number(v), f"{cid}: peak_detail[{idx}].{nf} invalid: {v!r}")
            clean[nf] = float(v)
        sp = item.get("supply_pct")
        if sp is not None:
            require(is_valid_nonneg_number(sp), f"{cid}: peak_detail[{idx}].supply_pct invalid: {sp!r}")
            clean["supply_pct"] = float(sp)
        else:
            clean["supply_pct"] = None
        out.append(clean)
    return out


def load_ledger_with_phase1(
    ledger_path: Path,
    phase1_path: Path | None = None,
    oracle_registry_path: Path | None = None,
    *,
    require_all_ids: bool = True,
) -> list[dict[str, Any]]:
    """Join immutable candidate_ledger.jsonl with strict allowlisted sidecar phase1_evidence.jsonl."""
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
        require(isinstance(rec, dict), f"{phase1_path}:{lineno}: record must be a JSON object")
        unknown_top = set(rec) - PHASE1_RECORD_KEYS
        require(not unknown_top, f"{phase1_path}:{lineno}: disallowed keys {sorted(unknown_top)}")
        assert_clean_public_obj(rec, context=f"{phase1_path}:{lineno}")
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
            if require_all_ids:
                require(cid in p1_by_id, f"phase1 sidecar missing static_rejected candidate {cid!r}")
            if cid in p1_by_id:
                rec = p1_by_id[cid]
                require(rec.get("deck_sha256") == ec["deck_sha256"],
                        f"phase1 sidecar deck_sha256 mismatch for static_rejected {cid!r}")
                require(rec.get("status") == "STATIC_REJECTED",
                        f"static_rejected candidate {cid!r} must have status=='STATIC_REJECTED'")
                require(not (rec.get("oracles") or {}) and not (rec.get("pairwise_max_q") or {}),
                        f"static_rejected candidate {cid!r} must not carry Phase 1 oracle runs")
                ec["phase1"] = {"status": "STATIC_REJECTED", "oracles": {}, "pairwise_max_q": {}, "peak_detail": []}
            merged.append(ec)
            continue

        require(cid in p1_by_id, f"phase1 sidecar missing active candidate {cid!r}")
        rec = p1_by_id[cid]
        require(rec.get("deck_sha256") == ec["deck_sha256"],
                f"phase1 sidecar deck_sha256 mismatch for {cid!r}: {rec.get('deck_sha256')} != {ec['deck_sha256']}")

        rec_status = rec.get("status", "EVALUATED")
        require(rec_status in PHASE1_RECORD_STATUSES and rec_status == "EVALUATED",
                f"phase1 sidecar {cid!r}: active candidate must have status=='EVALUATED', got {rec_status!r}")

        raw_oracles = rec.get("oracles")
        require(isinstance(raw_oracles, dict) and bool(raw_oracles),
                f"phase1 sidecar {cid!r}: missing non-empty oracles dict")
        require("zams" not in {k.lower() for k in raw_oracles}, f"phase1 sidecar {cid!r}: Zams forbidden")

        # P0 guard: prevent omitting a disagreeing 3rd oracle!
        if registry is not None:
            require(
                set(raw_oracles.keys()) == set(registry.keys()),
                f"phase1 sidecar {cid!r}: oracle set {sorted(raw_oracles)} != frozen registry {sorted(registry)}",
            )

        norm_oracles: dict[str, dict[str, Any]] = {}
        converged_ids: list[str] = []
        for oid, oinfo in sorted(raw_oracles.items()):
            require(isinstance(oinfo, dict), f"phase1 sidecar {cid!r}: invalid oracle entry {oid!r}")
            unknown_o = set(oinfo) - PHASE1_ORACLE_KEYS
            require(not unknown_o, f"phase1 sidecar {cid!r}/{oid}: disallowed oracle keys {sorted(unknown_o)}")
            ost = oinfo.get("status")
            require(ost in PHASE1_ORACLE_STATUSES, f"phase1 sidecar {cid!r}/{oid}: invalid oracle status {ost!r}")

            if registry is not None:
                require(oid in registry, f"phase1 sidecar {cid!r}: unregistered oracle {oid!r}")
                backend = registry[oid]["backend"]
            else:
                backend = str(oinfo.get("backend") or oid)

            sq = oinfo.get("self_q")
            sp = oinfo.get("self_pass")
            if ost == "SELF_CONVERGED":
                require(
                    is_valid_nonneg_number(sq) and float(sq) <= ORACLE_AGREE_MAX_FRACTION,
                    f"phase1 sidecar {cid!r}/{oid}: SELF_CONVERGED requires 0 <= self_q <= {ORACLE_AGREE_MAX_FRACTION}, got {sq!r}",
                )
                if sp is not None:
                    require(sp is True, f"phase1 sidecar {cid!r}/{oid}: SELF_CONVERGED conflicts with self_pass={sp!r}")
                converged_ids.append(oid)
            elif ost == "SELF_DIVERGED":
                ok_div = (sp is False) or (is_valid_nonneg_number(sq) and float(sq) > ORACLE_AGREE_MAX_FRACTION)
                require(
                    ok_div,
                    f"phase1 sidecar {cid!r}/{oid}: SELF_DIVERGED requires self_q > {ORACLE_AGREE_MAX_FRACTION} or self_pass=False, got self_q={sq!r}",
                )
            else:
                dc = oinfo.get("diagnostic_code")
                require(isinstance(dc, str) and bool(dc.strip()),
                        f"phase1 sidecar {cid!r}/{oid}: status {ost} requires diagnostic_code")

            for wf in ("wall_a_s", "wall_b_s"):
                wv = oinfo.get(wf)
                if wv is not None:
                    require(is_valid_nonneg_number(wv), f"phase1 sidecar {cid!r}/{oid}: invalid {wf}={wv!r}")

            norm_oracles[oid] = {**oinfo, "backend": backend}

        pw = rec.get("pairwise_max_q")
        require(isinstance(pw, dict), f"phase1 sidecar {cid!r}: missing pairwise_max_q dict")
        expected_pairs = {
            f"{a}|{b}"
            for i, a in enumerate(sorted(converged_ids))
            for b in sorted(converged_ids)[i + 1:]
        }
        seen_unordered: set[str] = set()
        for pk, pv in pw.items():
            require(isinstance(pk, str) and pk.count("|") == 1, f"phase1 sidecar {cid!r}: bad pair key {pk!r}")
            pa, pb = pk.split("|")
            canon_k = f"{min(pa, pb)}|{max(pa, pb)}"
            require(canon_k not in seen_unordered, f"phase1 sidecar {cid!r}: duplicate unordered pair {pk!r}")
            seen_unordered.add(canon_k)
            require(is_valid_nonneg_number(pv), f"phase1 sidecar {cid!r}: invalid pair q for {pk!r}: {pv!r}")
        require(
            seen_unordered == expected_pairs,
            f"phase1 sidecar {cid!r}: pairwise_max_q keys {sorted(seen_unordered)} != expected converged pairs {sorted(expected_pairs)}",
        )

        peak_detail = _validate_peak_detail(rec.get("peak_detail"), cid=cid)
        ec["phase1"] = {
            "status": "EVALUATED",
            "oracles": norm_oracles,
            "pairwise_max_q": dict(pw),
            "peak_detail": peak_detail,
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
