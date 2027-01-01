# SPDX-License-Identifier: Apache-2.0
"""osb/4 Multi-VM Campaign Orchestrator & Core Cross-VM Bundle Merger.

Provides:
  1. `merge_osb4_core_vm_bundles(...)`: Fail-closed merger combining N independent Core VM
     outputs (`replay_inputs.json` + `vm_manifest.json` + published VM artifacts) into ONE
     unified campaign bundle (`replay_inputs.json`, `SUMMARY.md`, `STATIC_AUDIT.md`,
     `consensus_report.json`, `campaign_manifest.json`) with:
       - Per-VM independent artifact SHA + `replay_osb4_from_files(..., published_dir=vdir)`
       - Strict `vm_manifest` integrity (schema, identity, `self_replay_verified`, `live_vs_replay_verified`,
         Canary audit boolean <-> gate status <-> per-deck ref_runs consistency)
       - VM-local static audit ownership (forbids cross-VM static-audit laundering!)
       - Atomic staging directory publish + byte-identical merged `OSB4_REPLAY_OK` verification.
  2. `build_osb4_aws_vm_guest_script(...)`: Hardened Ubuntu 24.04 m8a.2xlarge guest script with:
       - EBS PDK staging (`/work/inputs/pdk_stage`), keeping 6 GiB `/work/tmpfs` strictly for scratch
       - Real `osb/cache.py` image build/cache wiring (`local` + authenticated `s3-read`/`s3-rw`)
         with disk-space guard and build-cache reclamation
       - `trap EXIT` ownership repair so partial diagnostics remain downloadable via `scp`.
  3. `launch_osb4_aws_vm(...)`: Hardened AWS EC2 `m8a.2xlarge` launcher with pre-reservation
     validation, ephemeral per-VM SSH host-key pinning (`StrictHostKeyChecking=accept-new`),
     deep artifact-hash `complete.done` verification, retry-checked termination of ALL matching
     instances, and leftover EC2/EBS reconciliation.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shlex
import shutil
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Any

from .aws import (
    ALLOWED_PHASE_ROLES,
    ALLOWED_TRACKS,
    M8A_INSTANCE_TYPE,
    _aws,
    assert_osb4_suite_allowed,
    build_m8a_userdata_watchdog,
    build_osb4_ec2_launch_args,
    build_osb4_guest_script,
    check_leftovers,
    check_m8a_budget,
    find_instances_by_client_token,
    make_client_token,
    reserve_budget_atomically,
    verify_commit_on_origin,
    wait_for_zero_instances,
)
from .cache import load_hmac_keyring
from .consensus import load_lineage_registry
from .schema import canonical_json, require, strict_json_loads
from .replay import OSB4_REPLAY_SCHEMA, replay_osb4_from_files
from .vm_driver import OSB4_VM_MANIFEST_SCHEMA

_SAFE_S3_BUCKET_RE = re.compile(r"^[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]$")
OSB4_CORE_CAMPAIGN_MANIFEST_SCHEMA = "osb4-core-campaign-manifest/1"
LARGE_ONLY_PHASE_ROLES = frozenset({
    "PHASE_A_REFERENCE",
    "PHASE_A2_SELFCONV",
    "PHASE_B_DEFAULT",
    "PHASE_C_TIMED_EXCLUSIVE",
})
LARGE_FOLLOWUP_PHASE_ROLES = frozenset({
    "PHASE_A2_SELFCONV",
    "PHASE_B_DEFAULT",
    "PHASE_C_TIMED_EXCLUSIVE",
})


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _atomic_write_bytes(path: Path, data: bytes) -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    try:
        tmp.write_bytes(data)
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)
    return _sha256_bytes(data)


def _validate_manifest_rel(manifest_rel: str) -> str:
    raw = manifest_rel.strip()
    require(bool(raw) and not raw.startswith("-") and not raw.startswith("/"), f"unsafe manifest_rel: {manifest_rel!r}")
    p = Path(raw)
    require(not p.is_absolute() and ".." not in p.parts, f"path traversal in manifest_rel: {manifest_rel!r}")
    return p.as_posix()


def _validate_track_and_phase(track: str, phase_role: str) -> str:
    t = track.strip().lower()
    require(t in ALLOWED_TRACKS, f"unknown track: {track!r}")
    require(phase_role in ALLOWED_PHASE_ROLES, f"unknown phase_role: {phase_role!r}")
    if t == "core":
        require(
            phase_role == "ALL_PHASES_INTERLEAVED",
            f"core track requires phase_role='ALL_PHASES_INTERLEAVED', got {phase_role!r}",
        )
    else:
        require(
            phase_role in LARGE_ONLY_PHASE_ROLES,
            f"large track forbids phase_role={phase_role!r}",
        )
    return t


def merge_osb4_core_vm_bundles(
    vm_dirs: list[Path | str],
    *,
    lineage_path: Path | str,
    out_dir: Path | str,
    expected_deck_ids: list[str] | None = None,
) -> dict[str, Any]:
    """Deterministically merge N independent osb/4 Core VM bundles into one campaign bundle.

    Fail-closed guarantees:
      - Rejects source/output directory overlap and stages into a fresh temp directory before publish.
      - Independently verifies EVERY source VM's `vm_manifest.json` integrity, artifact SHA-256s,
        `self_replay_verified`/`live_vs_replay_verified`, Canary audit boolean <-> gate status <->
        per-deck `ref_runs` consistency, AND byte-identical per-VM `replay_osb4_from_files()`.
      - Requires VM-local `static_audit_records` covering every deck run on that VM (no cross-VM
        static-audit laundering) and unique ownership across VMs.
      - Cross-VM Canary consistency: refuses if an engine passes Canary on one VM and fails on another.
      - Self-verifies byte-identical merged `replay_osb4_from_files(..., published_dir=stage_dir)`.
    """
    require(isinstance(vm_dirs, list) and len(vm_dirs) >= 1, "vm_dirs must be a non-empty list")
    out_p = Path(out_dir).resolve()
    lineage_reg, reg_sha = load_lineage_registry(lineage_path)
    reg_engines = lineage_reg["engines"]

    loaded: list[tuple[Path, dict[str, Any], dict[str, Any], str, str]] = []
    seen_dirs: set[Path] = set()
    for raw_d in vm_dirs:
        vdir = Path(raw_d).resolve()
        require(vdir != out_p, f"out_dir {out_p} must not equal source vm_dir {vdir}")
        require(vdir not in seen_dirs, f"duplicate vm_dir passed to merger: {vdir}")
        seen_dirs.add(vdir)

        ri_p = vdir / "replay_inputs.json"
        vm_p = vdir / "vm_manifest.json"
        require(ri_p.is_file(), f"missing replay_inputs.json in {vdir}")
        require(vm_p.is_file(), f"missing vm_manifest.json in {vdir}")
        ri_obj = strict_json_loads(ri_p.read_text(encoding="utf-8"))
        vm_obj = strict_json_loads(vm_p.read_text(encoding="utf-8"))

        # Strict vm_manifest verification
        require(
            vm_obj.get("schema_version") == OSB4_VM_MANIFEST_SCHEMA,
            f"bad vm_manifest schema_version in {vdir}: {vm_obj.get('schema_version')!r}",
        )
        require(vm_obj.get("osb_schema") == OSB4_REPLAY_SCHEMA, f"bad vm_manifest osb_schema in {vdir}")
        require(vm_obj.get("self_replay_verified") is True, f"vm_manifest self_replay_verified != True in {vdir}")
        require(vm_obj.get("live_vs_replay_verified") is True, f"vm_manifest live_vs_replay_verified != True in {vdir}")

        artifacts = vm_obj.get("artifacts_sha256")
        require(isinstance(artifacts, dict), f"vm_manifest missing artifacts_sha256 in {vdir}")
        for fname in ("replay_inputs.json", "SUMMARY.md", "STATIC_AUDIT.md", "consensus_report.json"):
            fpath = vdir / fname
            require(fpath.is_file(), f"missing required VM artifact {fname} in {vdir}")
            require(
                artifacts.get(fname) == _sha256_file(fpath),
                f"vm_manifest {fname} SHA mismatch in {vdir}",
            )

        # Independently replay EVERY source VM against its published artifacts BEFORE merging!
        replay_osb4_from_files(ri_p, lineage_path=lineage_path, published_dir=vdir)
        loaded.append((vdir, ri_obj, vm_obj, str(artifacts["replay_inputs.json"]), _sha256_file(vm_p)))

    first_ri = loaded[0][1]
    campaign_id = str(first_ri.get("campaign_id", "")).strip()
    suite_id = str(first_ri.get("suite_id", "")).strip()
    track = str(first_ri.get("track", "")).strip().lower()
    roster = list(first_ri.get("roster", []))
    dedup_map = dict(first_ri.get("default_same_as_recommended", {}))

    require(bool(campaign_id), "first VM replay_inputs missing campaign_id")
    assert_osb4_suite_allowed(suite_id, schema_version=str(first_ri.get("schema_version", "")))
    require(track == "core", f"merge_osb4_core_vm_bundles requires track='core', got {track!r}")
    require(
        first_ri.get("lineage_registry_sha256") == reg_sha,
        f"lineage_registry_sha256 mismatch: {first_ri.get('lineage_registry_sha256')} != {reg_sha}",
    )

    seen_vm_ids: set[str] = set()
    canary_by_engine: dict[str, str] = {}
    decks_by_id: dict[str, dict[str, Any]] = {}
    audits_by_id: dict[str, dict[str, Any]] = {}
    vm_provenance: list[dict[str, Any]] = []

    for vdir, ri_obj, vm_obj, vm_ri_sha, vm_manifest_sha in loaded:
        require(ri_obj.get("schema_version") == OSB4_REPLAY_SCHEMA, f"bad schema_version in {vdir}")
        require(ri_obj.get("campaign_id") == campaign_id, f"campaign_id mismatch in {vdir}")
        require(ri_obj.get("suite_id") == suite_id, f"suite_id mismatch in {vdir}")
        require(ri_obj.get("track") == "core", f"track mismatch in {vdir}")
        require(ri_obj.get("lineage_registry_sha256") == reg_sha, f"lineage SHA mismatch in {vdir}")
        require(list(ri_obj.get("roster", [])) == roster, f"roster mismatch in {vdir}")
        require(
            dict(ri_obj.get("default_same_as_recommended", {})) == dedup_map,
            f"default_same_as_recommended mismatch in {vdir}",
        )

        # Verify vm_manifest identity parity with replay_inputs.json
        require(vm_obj.get("campaign_id") == campaign_id, f"vm_manifest campaign_id mismatch in {vdir}")
        require(vm_obj.get("suite_id") == suite_id, f"vm_manifest suite_id mismatch in {vdir}")
        require(vm_obj.get("track") == "core", f"vm_manifest track mismatch in {vdir}")
        require(vm_obj.get("lineage_registry_sha256") == reg_sha, f"vm_manifest lineage SHA mismatch in {vdir}")
        require(list(vm_obj.get("roster", [])) == roster, f"vm_manifest roster mismatch in {vdir}")

        vm_id = str(ri_obj.get("vm_id", "")).strip()
        require(bool(vm_id) and vm_id == str(vm_obj.get("vm_id", "")).strip(), f"vm_id mismatch in {vdir}")
        require(vm_id not in seen_vm_ids, f"duplicate vm_id across Core VM bundles: {vm_id!r}")
        seen_vm_ids.add(vm_id)

        # Strict Canary audit boolean <-> gate status verification
        vm_canary_audit = vm_obj.get("canary_audit")
        vm_canary = vm_obj.get("canary_gate_statuses")
        require(isinstance(vm_canary_audit, dict) and set(vm_canary_audit.keys()) == set(roster), f"bad canary_audit in {vdir}")
        require(isinstance(vm_canary, dict) and set(vm_canary.keys()) == set(roster), f"bad canary_gate_statuses in {vdir}")
        for eid in roster:
            cres = vm_canary_audit[eid]
            require(isinstance(cres, dict) and isinstance(cres.get("passed"), bool), f"bad canary_audit[{eid!r}] in {vdir}")
            expected_gate = "ELIGIBLE" if cres["passed"] else "CANARY_DISQUALIFIED"
            st = str(vm_canary[eid])
            require(
                st == expected_gate,
                f"canary_gate_statuses[{eid!r}]={st!r} disagrees with canary_audit passed={cres['passed']} in {vdir}",
            )
            if eid in canary_by_engine:
                require(
                    canary_by_engine[eid] == st,
                    f"cross-VM Canary inconsistency for {eid!r}: {canary_by_engine[eid]} vs {st} ({vm_id})",
                )
            else:
                canary_by_engine[eid] = st

        # VM-local static_audit_records ownership (prevents cross-VM audit laundering!)
        local_audits: dict[str, dict[str, Any]] = {}
        for a in ri_obj.get("static_audit_records", []):
            aid = str(a.get("deck_id", "")).strip()
            require(bool(aid), f"static_audit missing deck_id in {vdir}")
            require(aid not in local_audits, f"duplicate local static_audit {aid!r} in {vdir}")
            local_audits[aid] = a

        vm_deck_ids: list[str] = []
        for d in ri_obj.get("decks", []):
            did = str(d.get("deck_id", "")).strip()
            require(bool(did), f"deck missing deck_id in {vdir}")
            require(did not in decks_by_id, f"duplicate deck_id {did!r} across VMs ({vm_id})")
            require(did in local_audits, f"deck {did!r} missing VM-local static_audit in {vdir}")
            # Verify per-deck ref_runs gate_status matches this VM's verified Canary gate & PDK support
            deck_pdk = str(d.get("pdk", "")).strip().lower()
            ref_runs = d.get("ref_runs") or {}
            require(isinstance(ref_runs, dict), f"deck {did!r} missing ref_runs in {vdir}")
            for eid in roster:
                er = ref_runs.get(eid)
                require(isinstance(er, dict), f"deck {did!r} missing ref_runs[{eid!r}] in {vdir}")
                pdk_ok = deck_pdk in (reg_engines[eid].get("model_backends") or {})
                expected_gate = vm_canary[eid] if (vm_canary[eid] != "ELIGIBLE" or pdk_ok) else "UNSUPPORTED_PDK"
                require(
                    er.get("gate_status") == expected_gate,
                    f"deck {did!r} ref_runs[{eid!r}].gate_status={er.get('gate_status')!r} != expected {expected_gate!r}",
                )
            decks_by_id[did] = d
            vm_deck_ids.append(did)

        for aid, a in local_audits.items():
            if aid in audits_by_id:
                require(audits_by_id[aid] == a, f"conflicting static_audit for {aid!r} in {vdir}")
            else:
                audits_by_id[aid] = a

        vm_provenance.append({
            "vm_id": vm_id,
            "decks": vm_deck_ids,
            "replay_inputs_sha256": vm_ri_sha,
            "vm_manifest_sha256": vm_manifest_sha,
        })

    if expected_deck_ids is not None:
        exp_clean = list(dict.fromkeys(expected_deck_ids))
        missing = [d for d in exp_clean if d not in decks_by_id]
        extra = [d for d in decks_by_id if d not in set(exp_clean)]
        require(not missing, f"missing expected decks in Core VM merge: {missing}")
        require(not extra, f"unexpected extra decks in Core VM merge: {extra}")
        ordered_deck_ids = exp_clean
    else:
        ordered_deck_ids = sorted(decks_by_id.keys())

    require(set(ordered_deck_ids) <= set(audits_by_id.keys()), "merged decks missing static_audit_records coverage")
    ordered_audit_ids = list(ordered_deck_ids) + sorted(k for k in audits_by_id if k not in set(ordered_deck_ids))

    merged_inputs = {
        "schema_version": OSB4_REPLAY_SCHEMA,
        "campaign_id": campaign_id,
        "suite_id": suite_id,
        "vm_id": f"{campaign_id}-merged-{len(loaded)}vms",
        "track": "core",
        "lineage_registry_sha256": reg_sha,
        "roster": roster,
        "default_same_as_recommended": dedup_map,
        "static_audit_records": [audits_by_id[k] for k in ordered_audit_ids],
        "decks": [decks_by_id[k] for k in ordered_deck_ids],
    }

    # Stage into a fresh sibling temp directory and atomically rename ONLY after full replay verification!
    if out_p.exists():
        require(out_p.is_dir() and not any(out_p.iterdir()), f"refusing to publish into non-empty out_dir: {out_p}")
    out_p.parent.mkdir(parents=True, exist_ok=True)
    stage_p = Path(tempfile.mkdtemp(prefix=f".{out_p.name}_stage_", dir=str(out_p.parent)))
    published = False
    try:
        ri_stage = stage_p / "replay_inputs.json"
        ri_sha = _atomic_write_bytes(ri_stage, (canonical_json(merged_inputs) + "\n").encode("utf-8"))
        generated = replay_osb4_from_files(ri_stage, lineage_path=lineage_path, published_dir=None)
        summary_sha = _atomic_write_bytes(stage_p / "SUMMARY.md", generated["summary_md"].encode("utf-8"))
        static_sha = _atomic_write_bytes(stage_p / "STATIC_AUDIT.md", generated["static_audit_md"].encode("utf-8"))
        report_sha = _atomic_write_bytes(stage_p / "consensus_report.json", generated["report_json"].encode("utf-8"))

        verified = replay_osb4_from_files(ri_stage, lineage_path=lineage_path, published_dir=stage_p)
        require(verified["report_sha256"] == generated["report_sha256"], "merged Core self-replay SHA mismatch")

        c_manifest = {
            "schema_version": OSB4_CORE_CAMPAIGN_MANIFEST_SCHEMA,
            "osb_schema": OSB4_REPLAY_SCHEMA,
            "campaign_id": campaign_id,
            "suite_id": suite_id,
            "track": "core",
            "n_vms": len(loaded),
            "n_decks": len(ordered_deck_ids),
            "lineage_registry_sha256": reg_sha,
            "roster": roster,
            "canary_gate_statuses": canary_by_engine,
            "source_vms": sorted(vm_provenance, key=lambda x: x["vm_id"]),
            "self_replay_verified": True,
            "artifacts_sha256": {
                "replay_inputs.json": ri_sha,
                "SUMMARY.md": summary_sha,
                "STATIC_AUDIT.md": static_sha,
                "consensus_report.json": report_sha,
            },
        }
        cm_sha = _atomic_write_bytes(
            stage_p / "campaign_manifest.json",
            (canonical_json(c_manifest) + "\n").encode("utf-8"),
        )

        if out_p.exists():
            out_p.rmdir()
        os.rename(stage_p, out_p)
        published = True
    finally:
        if not published:
            shutil.rmtree(stage_p, ignore_errors=True)

    return {
        "campaign_manifest": c_manifest,
        "campaign_manifest_sha256": cm_sha,
        "verified_replay": verified,
        "out_dir": str(out_p),
    }


def build_osb4_aws_vm_guest_script(
    *,
    campaign_id: str,
    suite_id: str,
    manifest_rel: str,
    vm_id: str,
    track: str,
    phase_role: str,
    engines: list[str],
    decks: list[str],
    expected_commit: str,
    mandatory_self_conv_decks: list[str] | None = None,
    has_prior_ref_waveforms: bool = False,
    cache_mode: str = "local",
    s3_cache_bucket: str | None = None,
    has_s3_hmac_keyring: bool = False,
    repo_url: str = "https://github.com/ds54e/oss-spice-bench",
) -> str:
    """Emit complete Ubuntu 24.04 m8a.2xlarge guest execution script for an osb/4 VM job."""
    assert_osb4_suite_allowed(suite_id)
    t = _validate_track_and_phase(track, phase_role)
    clean_manifest_rel = _validate_manifest_rel(manifest_rel)
    if t == "large" and phase_role in LARGE_FOLLOWUP_PHASE_ROLES:
        require(has_prior_ref_waveforms, f"{phase_role} requires has_prior_ref_waveforms=True")
    for d in decks:
        require("," not in d and not any(ch.isspace() for ch in d), f"invalid deck_id for CSV: {d!r}")
    for e in engines:
        require("," not in e and not any(ch.isspace() for ch in e), f"invalid engine_id for CSV: {e!r}")
    if cache_mode in ("s3-read", "s3-rw"):
        clean_bucket = (s3_cache_bucket or "").strip()
        require(bool(_SAFE_S3_BUCKET_RE.fullmatch(clean_bucket)), f"unsafe/invalid s3_cache_bucket: {s3_cache_bucket!r}")
        require(has_s3_hmac_keyring, f"cache_mode={cache_mode!r} requires authenticated s3_hmac_keyring")

    bootstrap = build_osb4_guest_script(
        campaign_id=campaign_id,
        suite_id=suite_id,
        vm_id=vm_id,
        track=t,
        phase_role=phase_role,
        engines=engines,
        decks=decks,
        expected_commit=expected_commit,
        cache_mode=cache_mode,
        s3_cache_bucket=s3_cache_bucket,
        repo_url=repo_url,
    )
    q = shlex.quote
    clean_engines = sorted(set(e.strip() for e in engines))
    decks_csv = ",".join(d.strip() for d in decks)
    engines_csv = ",".join(clean_engines)
    sc_csv = ",".join(d.strip() for d in (mandatory_self_conv_decks or []))

    run_lines = [
        "",
        "# 6. Resolve/build native Docker images via osb.cache (with disk guard, optional HMAC S3 cache, and builder prune)",
        "sudo usermod -aG docker ubuntu || true",
        'IMAGE_MAP=/work/inputs/image_map.json',
        f"export OSB_ENGINES_JSON={q(json.dumps(clean_engines))}",
        "sudo -E env PYTHONPATH=/home/ubuntu/repo python3 - <<'PYEOF'",
        "import json, os, pathlib, shutil, subprocess, tempfile, time, tomllib",
        "from osb.cache import (",
        "    CACHE_SCHEMA_VERSION,",
        "    compute_engine_build_id,",
        "    compute_image_cache_key,",
        "    ensure_engine_image,",
        "    load_hmac_keyring,",
        "    probe_host_cpu_signature,",
        "    save_image_archive,",
        "    sign_cache_meta,",
        "    validate_compiler_probe,",
        "    verify_cache_meta,",
        ")",
        "from osb.schema import canonical_json, require, strict_json_loads",
        'repo = pathlib.Path("/home/ubuntu/repo")',
        'engines = json.loads(os.environ["OSB_ENGINES_JSON"])',
        'suite_id = os.environ["OSB_SUITE_ID"]',
        'cache_mode = os.environ["OSB_CACHE_MODE"]',
        's3_bucket = os.environ.get("OSB_CACHE_S3_BUCKET", "").strip()',
        'env_id = "m8a-ubuntu2404-osb4"',
        'keyring = load_hmac_keyring(pathlib.Path("/home/ubuntu/s3_hmac_keyring.json")) if cache_mode in ("s3-read", "s3-rw") else None',
        "cpu_sig = probe_host_cpu_signature()",
        "img_map = {}",
        "for eng in engines:",
        "    free_gb = shutil.disk_usage('/work').free / (1024 ** 3)",
        "    require(free_gb >= 8.0, f'insufficient free disk space before building {eng}: {free_gb:.1f} GiB < 8 GiB')",
        "    adir = repo / 'simulators' / eng",
        "    acfg = tomllib.loads((adir / 'adapter.toml').read_text(encoding='utf-8'))",
        "    prov = compute_engine_build_id(adir, acfg)",
        "    ckey = compute_image_cache_key(environment_id=env_id, engine_build_id=prov['engine_build_id'], cpu_sig_sha256=cpu_sig['cpu_sig_sha256'])",
        "    s3_arch = None",
        "    s3_meta = None",
        "    with tempfile.TemporaryDirectory(prefix=f'osb4_s3_{eng}_', dir='/work/inputs') as td:",
        "        tdir = pathlib.Path(td)",
        "        if cache_mode in ('s3-read', 's3-rw'):",
        "            m_local = tdir / f'{ckey}.json'",
        "            a_local = tdir / f'{ckey}.tar.zst'",
        "            m_rc = subprocess.run(['aws', 's3', 'cp', f's3://{s3_bucket}/osb4-images/{ckey}.json', str(m_local)], capture_output=True).returncode",
        "            if m_rc == 0 and m_local.is_file():",
        "                cand = strict_json_loads(m_local.read_text(encoding='utf-8'))",
        "                require(keyring is not None and verify_cache_meta(cand, keyring), f'HMAC_INVALID on remote S3 cache meta for {eng} ({ckey}); refusing auto-overwrite')",
        "                a_rc = subprocess.run(['aws', 's3', 'cp', f's3://{s3_bucket}/osb4-images/{ckey}.tar.zst', str(a_local)], capture_output=True).returncode",
        "                if a_rc == 0 and a_local.is_file():",
        "                    s3_meta = cand",
        "                    s3_arch = a_local",
        "        res = ensure_engine_image(",
        "            adir, acfg, environment_id=env_id, suite_id=suite_id, runtime='docker',",
        "            cache_mode=cache_mode, cpu_sig=cpu_sig, s3_archive_path=s3_arch, s3_meta=s3_meta,",
        "        )",
        "        require(res.get('status') == 'BUILT', f'failed building/loading image for {eng}: {res}')",
        "        img_id = res['image_tag']",
        "        img_map[eng] = img_id",
        "        print(f'[osb4-cache] engine={eng} status={res.get(\"cache_status\")} image={img_id[:19]}', flush=True)",
        "        req_rust = eng in ('zams', 'ohmic', 'sumac', 'sansho', 'electronsim')",
        "        if cache_mode == 's3-rw' and res.get('cache_status') == 'MISS_BUILT' and keyring is not None and validate_compiler_probe(res['provenance'].get('compiler_probe'), require_rust=req_rust):",
        "            exp_arch = tdir / f'{ckey}.tar.zst'",
        "            exp_info = save_image_archive('docker', img_id, exp_arch)",
        "            signed = sign_cache_meta({",
        "                'schema_version': CACHE_SCHEMA_VERSION, 'created_at': int(time.time()),",
        "                'cache_key': ckey, 'engine_id': eng, 'environment_id': env_id,",
        "                'engine_build_id': prov['engine_build_id'], 'cpu_sig_sha256': cpu_sig['cpu_sig_sha256'],",
        "                'image_id': img_id, 'tar_zst_sha256': exp_info['tar_zst_sha256'],",
        "                'compiler_probe': res['provenance']['compiler_probe'],",
        "            }, keyring)",
        "            exp_meta = tdir / f'{ckey}.json'",
        "            exp_meta.write_text(canonical_json(signed) + '\\n', encoding='utf-8')",
        "            subprocess.run(['aws', 's3', 'cp', str(exp_arch), f's3://{s3_bucket}/osb4-images/{ckey}.tar.zst'], check=True)",
        "            subprocess.run(['aws', 's3', 'cp', str(exp_meta), f's3://{s3_bucket}/osb4-images/{ckey}.json'], check=True)",
        "        if res.get('lease') is not None:",
        "            res['lease'].release()",
        "    subprocess.run(['docker', 'builder', 'prune', '-f'], capture_output=True)",
        "pathlib.Path('/work/inputs/image_map.json').write_text(json.dumps(img_map, indent=2) + '\\n', encoding='utf-8')",
        "PYEOF",
        "",
        "# 7. Execute unified osb/4 guest VM driver with EBS PDK staging (/work/inputs/pdk_stage) & tmpfs scratch",
        "trap 'sudo chown -R ubuntu:ubuntu /work/out 2>/dev/null || true' EXIT",
        "sudo env PYTHONPATH=/home/ubuntu/repo python3 -m osb run-vm \\",
        f"  --manifest {q('/home/ubuntu/repo/' + clean_manifest_rel)} \\",
        f"  --campaign-id {q(campaign_id)} \\",
        f"  --vm-id {q(vm_id)} \\",
        f"  --phase-role {q(phase_role)} \\",
        f"  --decks {q(decks_csv)} \\",
        f"  --engines {q(engines_csv)} \\",
        "  --out-dir /work/out \\",
        "  --work-dir /work/tmpfs/osb4_work \\",
        "  --pdk-stage-dir /work/inputs/pdk_stage \\",
        "  --runtime docker \\",
        '  --image-map "$IMAGE_MAP" \\',
        "  --exec-wrapper /usr/local/bin/osb-exec \\",
        "  --calib-bin /usr/local/bin/calib \\",
        "  --threads 8 --cpus 8 --memory-gb 24 \\",
        "  --repo-root /home/ubuntu/repo \\",
    ]
    if sc_csv:
        run_lines.append(f"  --mandatory-self-conv {q(sc_csv)} \\")
    if has_prior_ref_waveforms:
        run_lines.append("  --prior-ref-waveforms /home/ubuntu/prior_ref_waveforms.json \\")
    run_lines[-1] = run_lines[-1].rstrip(" \\")
    run_lines.extend([
        "sudo chown -R ubuntu:ubuntu /work/out",
        'test -f /work/out/complete.done || { echo "MISSING_COMPLETE_DONE"; exit 1; }',
        'echo "OSB4_GUEST_COMPLETE vm_id=${OSB_VM_ID}"',
        "",
    ])
    return bootstrap + "\n".join(run_lines)


def _verify_osb4_complete_done(
    out_dir: Path,
    *,
    campaign_id: str,
    suite_id: str,
    vm_id: str,
    track: str,
    phase_role: str,
    expected_decks: list[str] | None = None,
    expected_engines: list[str] | None = None,
) -> dict[str, Any]:
    """Deeply verify complete.done AND every declared downloaded artifact hash and scope."""
    done_p = out_dir / "complete.done"
    require(done_p.is_file(), f"missing complete.done in {out_dir}")
    done = strict_json_loads(done_p.read_text(encoding="utf-8"))
    require(done.get("schema_version") == "osb/4", f"bad complete.done schema: {done.get('schema_version')!r}")
    require(done.get("campaign_id") == campaign_id, "complete.done campaign_id mismatch")
    require(done.get("suite_id") == suite_id, "complete.done suite_id mismatch")
    require(done.get("vm_id") == vm_id, "complete.done vm_id mismatch")
    require(done.get("track") == track, "complete.done track mismatch")
    require(done.get("phase_role") == phase_role, "complete.done phase_role mismatch")

    if track == "core":
        require(phase_role == "ALL_PHASES_INTERLEAVED", f"core complete.done requires ALL_PHASES_INTERLEAVED, got {phase_role!r}")
        vm_p = out_dir / "vm_manifest.json"
        require(vm_p.is_file(), f"missing vm_manifest.json in {out_dir}")
        require(
            done.get("vm_manifest_sha256") == _sha256_file(vm_p),
            "complete.done vm_manifest_sha256 mismatch",
        )
        vm_obj = strict_json_loads(vm_p.read_text(encoding="utf-8"))
        require(vm_obj.get("schema_version") == OSB4_VM_MANIFEST_SCHEMA, "vm_manifest schema mismatch")
        require(vm_obj.get("campaign_id") == campaign_id, "vm_manifest campaign_id mismatch")
        require(vm_obj.get("suite_id") == suite_id, "vm_manifest suite_id mismatch")
        require(vm_obj.get("vm_id") == vm_id, "vm_manifest vm_id mismatch")
        require(vm_obj.get("track") == "core", "vm_manifest track mismatch")
        require(vm_obj.get("phase_role") in (None, phase_role), "vm_manifest phase_role mismatch")
        require(vm_obj.get("self_replay_verified") is True, "vm_manifest self_replay_verified != True")
        require(vm_obj.get("live_vs_replay_verified") is True, "vm_manifest live_vs_replay_verified != True")
        artifacts = vm_obj.get("artifacts_sha256") or {}
        for fname in ("replay_inputs.json", "SUMMARY.md", "STATIC_AUDIT.md", "consensus_report.json"):
            fp = out_dir / fname
            require(fp.is_file(), f"missing Core artifact {fname} in {out_dir}")
            require(artifacts.get(fname) == _sha256_file(fp), f"Core artifact {fname} SHA mismatch")
        ri = strict_json_loads((out_dir / "replay_inputs.json").read_text(encoding="utf-8"))
        require(
            ri.get("campaign_id") == campaign_id
            and ri.get("suite_id") == suite_id
            and ri.get("vm_id") == vm_id
            and ri.get("track") == "core"
            and ri.get("phase_role") in (None, phase_role),
            "replay_inputs.json identity/phase_role mismatch with complete.done",
        )
        if expected_engines is not None:
            require(
                sorted(vm_obj.get("roster", [])) == sorted(set(expected_engines)),
                "vm_manifest roster does not match expected_engines",
            )
        if expected_decks is not None:
            got_decks = {d["deck_id"] for d in ri.get("decks", [])}
            require(got_decks == set(expected_decks), f"Core decks mismatch: {got_decks} != {set(expected_decks)}")
    else:
        bf_name = str(done.get("phase_bundle_file", "")).strip()
        require(bool(bf_name) and "/" not in bf_name, f"bad phase_bundle_file: {bf_name!r}")
        bf_path = out_dir / bf_name
        require(bf_path.is_file(), f"missing Large phase bundle {bf_path}")
        require(
            done.get("phase_bundle_sha256") == _sha256_file(bf_path),
            "complete.done phase_bundle_sha256 mismatch",
        )
        b_obj = strict_json_loads(bf_path.read_text(encoding="utf-8"))
        require(
            b_obj.get("suite_id") == suite_id
            and b_obj.get("campaign_id") == campaign_id
            and b_obj.get("vm_id") == vm_id
            and b_obj.get("track") == "large"
            and b_obj.get("phase_role") == phase_role,
            "Large bundle identity/phase_role mismatch",
        )
        if expected_decks is not None:
            require([b_obj.get("deck_id")] == list(expected_decks), "Large bundle deck_id mismatch")
        if expected_engines is not None:
            require(sorted(b_obj.get("roster", [])) == sorted(set(expected_engines)), "Large bundle roster mismatch")
        if phase_role == "PHASE_A_REFERENCE":
            wf_name = str(done.get("ref_waveforms_file", "")).strip()
            require(bool(wf_name) and "/" not in wf_name, f"missing ref_waveforms_file in complete.done: {wf_name!r}")
            wf_path = out_dir / wf_name
            require(wf_path.is_file(), f"missing Phase A ref waveforms file {wf_path}")
            require(
                done.get("ref_waveforms_sha256") == _sha256_file(wf_path),
                "complete.done ref_waveforms_sha256 mismatch",
            )
    return done


def _check_single_durable_path(path: Path, label: str) -> Path:
    """Fail-closed validation ensuring a controller-side AWS artifact/ledger path is not ephemeral."""
    raw = Path(path).expanduser()
    if raw.is_symlink() and not raw.exists():
        raise ValueError(f"refusing broken symlink for {label}: {raw}")
    resolved = raw.resolve(strict=False)

    # Check exact '.gemini' path component on both raw and resolved paths
    for cand in (raw, resolved):
        if ".gemini" in cand.parts:
            raise ValueError(
                f"refusing ephemeral .gemini path for {label}: {cand} "
                "(store AWS campaign artifacts under a durable directory such as /home/admin/osb-runs/)"
            )

    # Check ephemeral roots using Path.is_relative_to (never substring match!)
    ephemeral_roots: list[Path] = [Path("/tmp"), Path("/var/tmp"), Path("/dev/shm"), Path("/run")]
    for env_key in ("TMPDIR", "CLAUDE_CODE_TMPDIR"):
        ev = os.environ.get(env_key)
        if ev and ev.strip():
            ephemeral_roots.append(Path(ev.strip()).expanduser())
    ephemeral_roots.append(Path(tempfile.gettempdir()).expanduser())

    expanded_roots: list[Path] = []
    for r in ephemeral_roots:
        expanded_roots.append(r)
        expanded_roots.append(r.resolve(strict=False))

    for cand in (raw, resolved):
        for root in expanded_roots:
            try:
                if cand == root or cand.is_relative_to(root):
                    raise ValueError(
                        f"refusing ephemeral path for {label}: {cand} (under {root}); "
                        "store AWS campaign artifacts under a durable directory such as /home/admin/osb-runs/"
                    )
            except ValueError as exc:
                if "refusing ephemeral path" in str(exc):
                    raise
    return resolved


def validate_durable_controller_paths(
    *,
    out_dir: Path,
    ledger_path: Path,
    prior_ref_waveforms: Path | None = None,
) -> tuple[Path, Path, Path | None]:
    """Fail-closed validation of controller-side out_dir, ledger_path, and prior_ref_waveforms."""
    out_res = _check_single_durable_path(out_dir, "out_dir")
    ledger_res = _check_single_durable_path(ledger_path, "ledger_path")
    if ledger_res == out_res or ledger_res.is_relative_to(out_res):
        raise ValueError(
            f"ledger_path ({ledger_res}) must live outside VM out_dir ({out_res})"
        )
    wf_res = (
        _check_single_durable_path(prior_ref_waveforms, "prior_ref_waveforms")
        if prior_ref_waveforms is not None
        else None
    )
    return out_res, ledger_res, wf_res


def launch_osb4_aws_vm(
    *,
    aws_profile: str,
    project_tag: str,
    ami: str,
    subnet: str,
    security_group: str,
    key_name: str,
    ssh_key: Path,
    ledger_path: Path,
    campaign_id: str,
    suite_id: str,
    manifest_rel: str,
    vm_id: str,
    track: str,
    phase_role: str,
    engines: list[str],
    decks: list[str],
    watchdog_hours: int,
    expected_commit: str,
    out_dir: Path,
    repo_root: Path | None = None,
    mandatory_self_conv_decks: list[str] | None = None,
    prior_ref_waveforms: Path | None = None,
    cache_mode: str = "local",
    s3_cache_bucket: str | None = None,
    s3_hmac_keyring: Path | None = None,
    iam_instance_profile: str | None = None,
    repo_url: str = "https://github.com/ds54e/oss-spice-bench",
    is_retry: bool = False,
    dry_run: bool = False,
    allow_ephemeral_paths: bool = False,
) -> dict[str, Any]:
    """Launch, monitor, download, verify, and unconditionally terminate ONE osb/4 AWS m8a.2xlarge VM."""
    assert_osb4_suite_allowed(suite_id)
    t = _validate_track_and_phase(track, phase_role)
    if not dry_run and not allow_ephemeral_paths:
        out_dir, ledger_path, prior_ref_waveforms = validate_durable_controller_paths(
            out_dir=out_dir,
            ledger_path=ledger_path,
            prior_ref_waveforms=prior_ref_waveforms,
        )
    if out_dir.exists() and any(out_dir.iterdir()):
        raise RuntimeError(f"refusing to run into non-empty out_dir: {out_dir}")
    if prior_ref_waveforms is not None:
        require(prior_ref_waveforms.is_file(), f"missing prior_ref_waveforms: {prior_ref_waveforms}")
    if cache_mode in ("s3-read", "s3-rw"):
        require(
            bool(iam_instance_profile and iam_instance_profile.strip()),
            f"cache_mode={cache_mode!r} requires iam_instance_profile (use cache_mode='local' without S3)",
        )
        require(
            s3_hmac_keyring is not None and s3_hmac_keyring.is_file(),
            f"cache_mode={cache_mode!r} requires an existing s3_hmac_keyring file",
        )
        load_hmac_keyring(s3_hmac_keyring)
    if not dry_run:
        require(ssh_key.is_file(), f"missing ssh_key: {ssh_key}")
        verify_commit_on_origin(
            repo_root if repo_root is not None else Path(__file__).resolve().parent.parent,
            expected_commit,
        )

    client_token = make_client_token(campaign_id, vm_id)
    userdata = build_m8a_userdata_watchdog(hours=watchdog_hours)
    guest_script = build_osb4_aws_vm_guest_script(
        campaign_id=campaign_id,
        suite_id=suite_id,
        manifest_rel=manifest_rel,
        vm_id=vm_id,
        track=t,
        phase_role=phase_role,
        engines=engines,
        decks=decks,
        expected_commit=expected_commit,
        mandatory_self_conv_decks=mandatory_self_conv_decks,
        has_prior_ref_waveforms=(prior_ref_waveforms is not None),
        cache_mode=cache_mode,
        s3_cache_bucket=s3_cache_bucket,
        has_s3_hmac_keyring=(s3_hmac_keyring is not None),
        repo_url=repo_url,
    )
    subprocess.run(["bash", "-n"], input=guest_script, text=True, check=True)
    subprocess.run(["bash", "-n"], input=userdata, text=True, check=True)

    run_args = build_osb4_ec2_launch_args(
        ami=ami,
        instance_type=M8A_INSTANCE_TYPE,
        key_name=key_name,
        subnet=subnet,
        security_group=security_group,
        campaign_id=campaign_id,
        vm_id=vm_id,
        client_token=client_token,
        suite_id=suite_id,
        watchdog_hours=watchdog_hours,
        project_tag=project_tag,
        volume_size_gb=60,
    )
    if iam_instance_profile and iam_instance_profile.strip():
        run_args.extend(["--iam-instance-profile", f"Name={iam_instance_profile.strip()}"])

    if dry_run:
        budget = check_m8a_budget(ledger_path, hours=watchdog_hours, is_retry=is_retry)
        return {
            "dry_run": True,
            "schema_version": "osb/4",
            "suite_id": suite_id,
            "campaign_id": campaign_id,
            "vm_id": vm_id,
            "track": t,
            "phase_role": phase_role,
            "instance_type": M8A_INSTANCE_TYPE,
            "client_token": client_token,
            "budget": budget,
            "ec2_args_count": len(run_args),
            "guest_script_sha256": _sha256_bytes(guest_script.encode("utf-8")),
        }

    wait_for_zero_instances(aws_profile, project_tag)
    budget = reserve_budget_atomically(
        ledger_path,
        campaign_id=campaign_id,
        vm_id=vm_id,
        mode=f"osb4_{t}_{phase_role.lower()}",
        engine=None,
        hours=watchdog_hours,
        is_retry=is_retry,
        client_token=client_token,
    )
    print(f"[aws-v04] reserved {budget['new_cents']}c (total {budget['total_cents']}c / cap {budget['cap_cents']}c) token={client_token}", flush=True)

    known_ids: set[str] = set()
    ip = ""
    ssh_ok = False
    kh_dir = Path(tempfile.mkdtemp(prefix=f"osb4_kh_{vm_id}_"))
    known_hosts = kh_dir / "known_hosts"
    ssh_opts = [
        "-i", str(ssh_key),
        "-o", "StrictHostKeyChecking=accept-new",
        "-o", f"UserKnownHostsFile={known_hosts}",
        "-o", "BatchMode=yes",
        "-o", "ConnectTimeout=10",
        "-o", "ServerAliveInterval=30",
        "-o", "ServerAliveCountMax=6",
    ]
    cleanup_errors: list[str] = []
    try:
        try:
            iid = _aws(aws_profile, *run_args, timeout_s=120).strip()
            if iid:
                known_ids.add(iid)
        except Exception as exc:
            for lid in find_instances_by_client_token(aws_profile, client_token, retries=3, sleep_s=2.0):
                known_ids.add(lid)
            raise RuntimeError(f"run-instances failed for token={client_token}: {exc}") from exc

        require(len(known_ids) == 1, f"expected 1 launched instance, got {sorted(known_ids)}")
        primary_iid = next(iter(known_ids))
        print(f"[aws-v04] launched {primary_iid} ({M8A_INSTANCE_TYPE}) for {vm_id}", flush=True)

        for _ in range(36):
            ip = _aws(
                aws_profile, "ec2", "describe-instances",
                "--instance-ids", primary_iid,
                "--query", "Reservations[0].Instances[0].PublicIpAddress",
                "--output", "text",
            ).strip()
            if ip and ip != "None":
                r = subprocess.run(["ssh", *ssh_opts, f"ubuntu@{ip}", "true"], capture_output=True, timeout=20)
                if r.returncode == 0:
                    ssh_ok = True
                    break
            time.sleep(5)
        require(ssh_ok and bool(ip) and ip != "None", f"failed to reach SSH on {primary_iid} (ip={ip!r})")

        if s3_hmac_keyring is not None and cache_mode in ("s3-read", "s3-rw"):
            subprocess.run(
                ["scp", *ssh_opts, str(s3_hmac_keyring), f"ubuntu@{ip}:/home/ubuntu/s3_hmac_keyring.json"],
                check=True, timeout=60,
            )
            subprocess.run(
                ["ssh", *ssh_opts, f"ubuntu@{ip}", "chmod 600 /home/ubuntu/s3_hmac_keyring.json"],
                check=True, timeout=30,
            )

        if prior_ref_waveforms is not None:
            expected_sha = _sha256_file(prior_ref_waveforms)
            subprocess.run(
                ["scp", *ssh_opts, str(prior_ref_waveforms), f"ubuntu@{ip}:/home/ubuntu/prior_ref_waveforms.json"],
                check=True, timeout=300,
            )
            remote_sha = subprocess.check_output(
                ["ssh", *ssh_opts, f"ubuntu@{ip}", "sha256sum /home/ubuntu/prior_ref_waveforms.json"],
                text=True, timeout=60,
            ).split()[0]
            require(remote_sha == expected_sha, f"prior_ref_waveforms upload SHA mismatch: {remote_sha} != {expected_sha}")

        subprocess.run(
            ["ssh", *ssh_opts, f"ubuntu@{ip}", "cat > /home/ubuntu/guest.sh && chmod +x /home/ubuntu/guest.sh"],
            input=guest_script, text=True, check=True, timeout=60,
        )
        subprocess.run(
            ["ssh", *ssh_opts, f"ubuntu@{ip}", "bash /home/ubuntu/guest.sh"],
            check=True, timeout=watchdog_hours * 3600,
        )

        out_dir.mkdir(parents=True, exist_ok=True)
        subprocess.run(["scp", "-r", *ssh_opts, f"ubuntu@{ip}:/work/out/.", str(out_dir)], check=True, timeout=300)
        done = _verify_osb4_complete_done(
            out_dir,
            campaign_id=campaign_id,
            suite_id=suite_id,
            vm_id=vm_id,
            track=t,
            phase_role=phase_role,
            expected_decks=decks,
            expected_engines=engines,
        )
        print(f"[aws-v04] verified complete.done + artifacts for {vm_id} -> {out_dir}", flush=True)
        return {"dry_run": False, "instance_id": primary_iid, "complete_done": done, "out_dir": str(out_dir)}
    finally:
        if ssh_ok and ip and ip != "None" and not (out_dir / "complete.done").is_file():
            try:
                out_dir.mkdir(parents=True, exist_ok=True)
                subprocess.run(
                    ["scp", "-r", *ssh_opts, f"ubuntu@{ip}:/work/out/.", str(out_dir)],
                    capture_output=True, timeout=300,
                )
            except Exception as exc:
                print(f"[aws-v04] best-effort partial scp failed: {exc}", flush=True)

        # Reconcile ALL matching instances by client_token + known_ids and retry termination!
        try:
            for lid in find_instances_by_client_token(aws_profile, client_token, retries=3, sleep_s=2.0):
                known_ids.add(lid)
        except Exception as exc:
            cleanup_errors.append(f"client_token lookup failed: {exc}")

        ids_to_kill = sorted(known_ids)
        if ids_to_kill:
            term_ok = False
            last_err = ""
            for attempt in range(1, 4):
                try:
                    proc = subprocess.run(
                        ["aws", "--profile", aws_profile, "ec2", "terminate-instances", "--instance-ids", *ids_to_kill],
                        capture_output=True, text=True, timeout=60,
                    )
                    if proc.returncode == 0:
                        term_ok = True
                        break
                    last_err = proc.stderr.strip() or proc.stdout.strip()
                except Exception as exc:
                    last_err = str(exc)
                time.sleep(2 * attempt)
            if not term_ok:
                cleanup_errors.append(f"terminate-instances failed for {ids_to_kill}: {last_err}")
            try:
                wait_for_zero_instances(aws_profile, project_tag)
            except Exception as exc:
                cleanup_errors.append(f"wait_for_zero_instances failed: {exc}")

        # ALWAYS reconcile project EC2/EBS leftovers even if ids_to_kill was empty!
        try:
            left = check_leftovers(aws_profile, project_tag)
            if left.get("instances") or left.get("volumes"):
                cleanup_errors.append(f"unresolved AWS leftovers after cleanup: {left}")
        except Exception as exc:
            cleanup_errors.append(f"check_leftovers failed: {exc}")
        if ids_to_kill and not cleanup_errors:
            print(f"[aws-v04] terminated {ids_to_kill} and verified zero EC2/EBS leftovers.", flush=True)

        shutil.rmtree(kh_dir, ignore_errors=True)
        if cleanup_errors:
            print(f"[aws-v04] CLEANUP_ERRORS: {cleanup_errors}", flush=True)
            raise RuntimeError(f"AWS cleanup unresolved for {vm_id}: {'; '.join(cleanup_errors)}")
