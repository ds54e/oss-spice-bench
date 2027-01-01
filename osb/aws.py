# SPDX-License-Identifier: Apache-2.0
"""Unified AWS m8a.2xlarge EC2 primitives, budget guards, interleaved VM scheduler, and SHA-pinned guest bootstrap."""
from __future__ import annotations

import fcntl
import hashlib
import json
import math
import os
import random
import re
import shlex
import subprocess
import time
import uuid
from pathlib import Path
from typing import Any

from .cache import FORBIDDEN_CACHE_SUITES
from .schema import require, strict_json_loads

M8A_INSTANCE_TYPE = "m8a.2xlarge"
# Conservative ap-northeast-1 on-demand rate (~$0.58/h) + fixed EBS gp3 + IPv4 overhead per VM ($1.25)
M8A_HOURLY_USD = 0.58
FIXED_VM_OVERHEAD_CENTS = 125
PLANNED_CAP_CENTS = 3800
HARD_CAP_CENTS = 4800
MAX_WATCHDOG_HOURS = 8
WATCHDOG_GRACE_MIN = 15

OSB4_RUNNER_SCHEMA = "osb/4"
MAX_ENGINES_PER_VM = 8
MAX_VM_COMPUTE_HOURS = 7.0
HARD_VM_WATCHDOG_HOURS = 8.0
LARGE_DEFAULT_COPACK_MAX_ELAPSED_H = 2.5

CORE_RUN_CAP_S = 300
LARGE_RUN_CAP_S = 1800

ALLOWED_TRACKS = frozenset({"core", "large"})
ALLOWED_PHASE_ROLES = frozenset({
    "ALL_PHASES_INTERLEAVED",
    "PHASE_A_REFERENCE",
    "PHASE_A2_SELFCONV",
    "PHASE_B_DEFAULT",
    "PHASE_C_TIMED_EXCLUSIVE",
})
_SAFE_ENGINE_ID_RE = re.compile(r"^[a-z0-9][a-z0-9._-]*$")
_SAFE_REPO_URL_PREFIXES = ("https://", "http://", "ssh://", "git@")
_SHA40_RE = re.compile(r"^[0-9a-f]{40}$")


# ---------------------------------------------------------------------------
# AWS EC2 & Budget Primitives
# ---------------------------------------------------------------------------

def _aws(profile: str, *args: str, timeout_s: int = 120) -> str:
    cmd = ["aws", "--profile", profile, *args]
    return subprocess.check_output(cmd, text=True, timeout=timeout_s)


def active_project_instances(profile: str, project_tag: str) -> list[str]:
    raw = _aws(
        profile, "ec2", "describe-instances",
        "--filters",
        f"Name=tag:Project,Values={project_tag}",
        "Name=instance-state-name,Values=pending,running,stopping,stopped,shutting-down",
        "--query", "Reservations[].Instances[].InstanceId",
        "--output", "json",
    )
    return json.loads(raw)


def active_project_volumes(profile: str, project_tag: str) -> list[str]:
    raw = _aws(
        profile, "ec2", "describe-volumes",
        "--filters",
        f"Name=tag:Project,Values={project_tag}",
        "Name=status,Values=creating,available,in-use",
        "--query", "Volumes[].VolumeId",
        "--output", "json",
    )
    return json.loads(raw)


def check_leftovers(profile: str, project_tag: str) -> dict[str, list[str]]:
    """Inspect BOTH active EC2 instances and EBS volumes tagged Project=<project_tag>."""
    return {
        "instances": active_project_instances(profile, project_tag),
        "volumes": active_project_volumes(profile, project_tag),
    }


def find_instances_by_client_token(
    profile: str, client_token: str, *, retries: int = 6, sleep_s: float = 5.0
) -> list[str]:
    """Bounded-retry leak recovery query when run-instances loses its response."""
    for attempt in range(retries):
        try:
            raw = _aws(
                profile, "ec2", "describe-instances",
                "--filters",
                f"Name=client-token,Values={client_token}",
                "Name=instance-state-name,Values=pending,running,stopping,stopped",
                "--query", "Reservations[].Instances[].InstanceId",
                "--output", "json",
                timeout_s=30,
            )
            ids = json.loads(raw)
            if ids:
                return ids
        except Exception:
            pass
        if attempt + 1 < retries:
            time.sleep(sleep_s)
    return []


def wait_for_zero_instances(profile: str, project_tag: str, timeout_s: int = 300) -> None:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        ids = active_project_instances(profile, project_tag)
        if not ids:
            return
        print(f"[aws] waiting for termination: {ids}", flush=True)
        time.sleep(10)
    raise RuntimeError(f"EC2 instances still active after {timeout_s}s: {active_project_instances(profile, project_tag)}")


def check_m8a_budget(ledger_path: Path, *, hours: int, is_retry: bool = False) -> dict[str, int]:
    """Fail closed if launching another m8a.2xlarge VM would exceed $38 planned / $48 hard cap."""
    require(1 <= hours <= MAX_WATCHDOG_HOURS, f"VM watchdog hours must be in [1, {MAX_WATCHDOG_HOURS}], got {hours}")
    est_cents = int(round(hours * M8A_HOURLY_USD * 100)) + FIXED_VM_OVERHEAD_CENTS
    prior = 0
    if ledger_path.is_file():
        data = json.loads(ledger_path.read_text(encoding="utf-8"))
        prior = sum(int(e.get("reserved_cents", 0)) for e in data.get("entries", []))
    cap = HARD_CAP_CENTS if is_retry else PLANNED_CAP_CENTS
    require(
        prior + est_cents <= cap,
        f"m8a budget cap exceeded: prior={prior}c + new={est_cents}c > cap={cap}c (retry={is_retry})",
    )
    return {"prior_cents": prior, "new_cents": est_cents, "total_cents": prior + est_cents, "cap_cents": cap}


def reserve_budget_atomically(
    ledger_path: Path,
    *,
    campaign_id: str,
    vm_id: str,
    mode: str,
    engine: str | None,
    hours: int,
    is_retry: bool,
    client_token: str,
) -> dict[str, int]:
    """Check & persist budget reservation atomically under a separate fixed lockfile."""
    ledger_path.parent.mkdir(parents=True, exist_ok=True)
    lock_path = ledger_path.with_name(ledger_path.name + ".lock")
    with lock_path.open("a+", encoding="utf-8") as lfh:
        fcntl.flock(lfh.fileno(), fcntl.LOCK_EX)
        try:
            budget = check_m8a_budget(ledger_path, hours=hours, is_retry=is_retry)
            ledger_data: dict[str, Any] = {"campaign_id": campaign_id, "entries": []}
            if ledger_path.is_file():
                ledger_data = strict_json_loads(ledger_path.read_text(encoding="utf-8"))
            ledger_data["entries"].append({
                "vm_id": vm_id,
                "mode": mode,
                "engine": engine,
                "instance_type": M8A_INSTANCE_TYPE,
                "hours": hours,
                "reserved_cents": budget["new_cents"],
                "is_retry": is_retry,
                "client_token": client_token,
            })
            tmp_path = ledger_path.with_name(f".{ledger_path.name}.{os.getpid()}.tmp")
            tmp_path.write_text(json.dumps(ledger_data, indent=2) + "\n", encoding="utf-8")
            os.replace(tmp_path, ledger_path)
            return budget
        finally:
            fcntl.flock(lfh.fileno(), fcntl.LOCK_UN)


def make_client_token(campaign_id: str, vm_id: str) -> str:
    """Unique per-attempt EC2 idempotency token (<= 64 ASCII chars)."""
    slug = re.sub(r"[^A-Za-z0-9_-]", "-", f"{campaign_id}-{vm_id}")[:48]
    return f"{slug}-{uuid.uuid4().hex[:12]}"


def build_m8a_userdata_watchdog(*, hours: int) -> str:
    """Hardware-level EC2 cloud-init watchdog firing at hours*60 + 15 min."""
    require(1 <= hours <= MAX_WATCHDOG_HOURS, "invalid hours")
    mins = hours * 60 + WATCHDOG_GRACE_MIN
    return f"#!/usr/bin/env bash\nset -e\nshutdown -h +{mins}\n"


def build_ec2_run_instances_args(
    *,
    client_token: str,
    instance_type: str,
    ami: str,
    key_name: str,
    security_group: str,
    subnet: str,
    userdata: str,
    vm_id: str,
    project_tag: str,
    campaign_id: str,
    volume_size_gb: int = 60,
) -> list[str]:
    """Construct IAM-compliant EC2 run-instances CLI arguments (IMDSv2, encrypted gp3, instance+volume tags)."""
    metadata_opts = json.dumps({
        "HttpTokens": "required",
        "HttpEndpoint": "enabled",
        "HttpPutResponseHopLimit": 2,
    })
    bdm = json.dumps([{
        "DeviceName": "/dev/sda1",
        "Ebs": {
            "VolumeSize": int(volume_size_gb),
            "VolumeType": "gp3",
            "DeleteOnTermination": True,
            "Encrypted": True,
        },
    }])
    net_ifs = json.dumps([{
        "DeviceIndex": 0,
        "Groups": [security_group],
        "SubnetId": subnet,
        "AssociatePublicIpAddress": True,
        "DeleteOnTermination": True,
    }])
    tag_list = [
        {"Key": "Name", "Value": vm_id},
        {"Key": "Project", "Value": project_tag},
        {"Key": "Campaign", "Value": campaign_id},
        {"Key": "RunId", "Value": vm_id},
    ]
    tags = json.dumps([
        {"ResourceType": "instance", "Tags": tag_list},
        {"ResourceType": "volume", "Tags": tag_list},
    ])
    return [
        "ec2", "run-instances",
        "--client-token", client_token,
        "--instance-type", instance_type,
        "--image-id", ami,
        "--key-name", key_name,
        "--instance-initiated-shutdown-behavior", "terminate",
        "--metadata-options", metadata_opts,
        "--user-data", userdata,
        "--block-device-mappings", bdm,
        "--network-interfaces", net_ifs,
        "--tag-specifications", tags,
        "--query", "Instances[0].InstanceId",
        "--output", "text",
    ]


def verify_commit_on_origin(repo_root: Path, commit_sha: str, *, remote: str = "origin") -> None:
    """Fail closed unless `commit_sha` is a valid 40-char commit already reachable on `remote`."""
    sha = commit_sha.strip().lower()
    require(bool(_SHA40_RE.fullmatch(sha)) and sha != "0" * 40, f"invalid 40-char commit SHA: {commit_sha!r}")
    branches = subprocess.check_output(
        ["git", "-C", str(repo_root), "branch", "-r", "--contains", sha],
        text=True,
        timeout=30,
    ).splitlines()
    remote_prefix = f"{remote}/"
    require(
        any(b.strip().startswith(remote_prefix) for b in branches),
        f"commit {sha} is not reachable on remote {remote!r} — push before launching AWS!",
    )


# ---------------------------------------------------------------------------
# Interleaved VM Scheduler & Guest Bootstrap
# ---------------------------------------------------------------------------

def estimate_m8a_vm_cents(hours: int) -> int:
    """Conservative ap-northeast-1 m8a.2xlarge cost estimate."""
    require(1 <= hours <= int(HARD_VM_WATCHDOG_HOURS), f"invalid watchdog hours: {hours}")
    return int(round(hours * M8A_HOURLY_USD * 100)) + FIXED_VM_OVERHEAD_CENTS


def assert_osb4_suite_allowed(suite_id: str, schema_version: str = OSB4_RUNNER_SCHEMA) -> None:
    """Fail-closed guard ensuring osb/4 cache/runner NEVER touches frozen v0.3 suites."""
    require(
        schema_version == OSB4_RUNNER_SCHEMA,
        f"osb/4 runner requires schema_version={OSB4_RUNNER_SCHEMA!r}, got {schema_version!r}",
    )
    require(
        suite_id not in FORBIDDEN_CACHE_SUITES,
        f"frozen v0.3 suite {suite_id!r} is strictly forbidden under osb/4 interleaved runner",
    )


def select_self_conv_audit_decks(
    deck_ids: list[str],
    *,
    campaign_id: str,
    fraction: float = 0.10,
) -> list[str]:
    """Deterministically select `max(1, ceil(fraction * N))` decks for mandatory tmax/2 audit."""
    unique_ids = sorted(set(deck_ids))
    require(len(unique_ids) > 0, "deck_ids must be non-empty")
    require(0.0 < fraction <= 1.0, f"fraction must be in (0, 1], got {fraction}")
    k = max(1, math.ceil(len(unique_ids) * fraction))
    ranked = sorted(
        unique_ids,
        key=lambda did: hashlib.sha256(f"osb4-selfconv-audit|{campaign_id}|{did}".encode("utf-8")).hexdigest(),
    )
    return sorted(ranked[:k])


def select_phase_c_schedule(t_tier_s: float | None, *, track: str) -> dict[str, Any]:
    """E1/E3 symmetric Phase C repeat schedule keyed strictly from `t_tier_s` (median REFERENCE wall)."""
    t = track.strip().lower()
    require(t in ALLOWED_TRACKS, f"unknown track {track!r}; expected one of {sorted(ALLOWED_TRACKS)}")
    if t == "large":
        return {"warmup": 0, "measured": 1, "tier_label": "LARGE_SINGLE_SHOT"}
    if t_tier_s is None or not math.isfinite(t_tier_s) or t_tier_s <= 0.0:
        return {"warmup": 0, "measured": 1, "tier_label": "SINGLE_SHOT_NO_CONVERGENCE"}
    if t_tier_s <= 30.0:
        return {"warmup": 1, "measured": 4, "tier_label": "CORE_FAST_1W4M"}
    if t_tier_s <= 120.0:
        return {"warmup": 1, "measured": 2, "tier_label": "CORE_MED_1W2M"}
    return {"warmup": 0, "measured": 1, "tier_label": "CORE_SLOW_SINGLE_SHOT"}


def generate_balanced_rotations(
    engines: list[str],
    *,
    n_rounds: int,
    campaign_id: str,
    deck_id: str,
) -> list[list[str]]:
    """Generate deterministic balanced randomized rotation orders across `n_rounds`."""
    clean = sorted(set(engines))
    require(len(clean) > 0, "engines must be non-empty")
    require(n_rounds >= 1, f"n_rounds must be >= 1, got {n_rounds}")
    seed_bytes = hashlib.sha256(f"osb4-rot|{campaign_id}|{deck_id}".encode("utf-8")).digest()
    rng = random.Random(int.from_bytes(seed_bytes[:8], "big"))
    base = list(clean)
    rng.shuffle(base)
    m = len(base)
    rotations: list[list[str]] = []
    for r in range(n_rounds):
        pair_shift = (r // 2) % m
        fwd = base[pair_shift:] + base[:pair_shift]
        order = fwd if (r % 2 == 0) else list(reversed(fwd))
        rotations.append(order)
    return rotations


def can_copack_large_default_on_vm_a(
    elapsed_vm_a_h: float,
    *,
    n_engines: int,
    vm_a_watchdog_hours: int,
    cap_s: int = LARGE_RUN_CAP_S,
) -> bool:
    """Co-pack non-dedup DEFAULT on VM-A iff worst-case stays inside <= 6.5h and watchdog - 1.0h."""
    require(1 <= n_engines <= MAX_ENGINES_PER_VM, f"n_engines must be 1..{MAX_ENGINES_PER_VM}")
    require(elapsed_vm_a_h >= 0.0 and math.isfinite(elapsed_vm_a_h), f"bad elapsed_vm_a_h: {elapsed_vm_a_h}")
    require(
        1 <= vm_a_watchdog_hours <= int(HARD_VM_WATCHDOG_HOURS),
        f"invalid vm_a_watchdog_hours: {vm_a_watchdog_hours}",
    )
    worst_default_h = (n_engines * cap_s) / 3600.0
    total_worst_h = elapsed_vm_a_h + worst_default_h
    return (
        elapsed_vm_a_h <= LARGE_DEFAULT_COPACK_MAX_ELAPSED_H
        and total_worst_h <= (MAX_VM_COMPUTE_HOURS - 0.5)
        and total_worst_h <= (float(vm_a_watchdog_hours) - 1.0)
    )


def apply_phase_c_timeout_early_stop(
    rotations: list[list[str]],
    *,
    run_fn: Any,
) -> dict[str, list[dict[str, Any]]]:
    """Execute Phase C rotations with symmetric per-engine timeout early-stop."""
    timed_out: set[str] = set()
    history: dict[str, list[dict[str, Any]]] = {}
    for round_idx, order in enumerate(rotations):
        for eid in order:
            history.setdefault(eid, [])
            if eid in timed_out:
                history[eid].append({"round": round_idx, "status": "SKIPPED_AFTER_TIMEOUT"})
                continue
            res = run_fn(eid, round_idx)
            status = str(res.get("status", "UNKNOWN"))
            rec = dict(res)
            rec["round"] = round_idx
            history[eid].append(rec)
            if status == "TIMEOUT":
                timed_out.add(eid)
    return history


def plan_osb4_vm_jobs(
    *,
    campaign_id: str,
    suite_id: str,
    track: str,
    deck_ids: list[str],
    engines: list[str],
    instance_type: str = M8A_INSTANCE_TYPE,
    has_non_dedup_default: bool = True,
    max_budget_cents: int = PLANNED_CAP_CENTS,
) -> dict[str, Any]:
    """Deterministically plan osb/4 Per-Deck Multi-Engine Interleaved AWS VM jobs."""
    assert_osb4_suite_allowed(suite_id)
    t = track.strip().lower()
    require(t in ALLOWED_TRACKS, f"unknown track {track!r}")
    clean_engines = sorted(set(engines))
    require(
        1 <= len(clean_engines) <= MAX_ENGINES_PER_VM,
        f"osb/4 requires 1..{MAX_ENGINES_PER_VM} engines, got {len(clean_engines)}",
    )
    clean_decks = list(dict.fromkeys(deck_ids))
    require(len(clean_decks) > 0, "deck_ids must be non-empty")

    audit_decks = set(select_self_conv_audit_decks(clean_decks, campaign_id=campaign_id))
    jobs: list[dict[str, Any]] = []

    if t == "core":
        n = len(clean_engines)
        worst_one_deck_h = (8 * n * CORE_RUN_CAP_S) / 3600.0
        require(
            worst_one_deck_h <= MAX_VM_COMPUTE_HOURS,
            f"Core 1-deck worst-case {worst_one_deck_h:.2f}h exceeds {MAX_VM_COMPUTE_HOURS}h cap",
        )
        decks_per_vm = 2 if (2 * worst_one_deck_h <= MAX_VM_COMPUTE_HOURS) else 1
        for i in range(0, len(clean_decks), decks_per_vm):
            shard = clean_decks[i : i + decks_per_vm]
            vm_idx = (i // decks_per_vm) + 1
            worst_h = len(shard) * worst_one_deck_h
            reserve_h = min(int(HARD_VM_WATCHDOG_HOURS), max(2, math.ceil(worst_h + 1.0)))
            jobs.append({
                "vm_id": f"{campaign_id}-core-{vm_idx:02d}",
                "track": "core",
                "phase_role": "ALL_PHASES_INTERLEAVED",
                "decks": shard,
                "engines": clean_engines,
                "mandatory_self_conv_decks": [d for d in shard if d in audit_decks],
                "run_cap_s": CORE_RUN_CAP_S,
                "worst_case_compute_h": round(worst_h, 3),
                "watchdog_hours": reserve_h,
                "estimated_cents": estimate_m8a_vm_cents(reserve_h),
                "cache_mode": "s3-rw",
            })
    else:
        n = len(clean_engines)
        single_phase_h = (n * LARGE_RUN_CAP_S) / 3600.0
        require(
            single_phase_h <= MAX_VM_COMPUTE_HOURS,
            f"Large single-phase worst-case {single_phase_h:.2f}h exceeds {MAX_VM_COMPUTE_HOURS}h cap",
        )
        phase_wd_h = min(int(HARD_VM_WATCHDOG_HOURS), math.ceil(single_phase_h + 1.0))
        phase_cents = estimate_m8a_vm_cents(phase_wd_h)
        for idx, did in enumerate(clean_decks, 1):
            jobs.append({
                "vm_id": f"{campaign_id}-lg{idx:02d}-ref",
                "track": "large",
                "phase_role": "PHASE_A_REFERENCE",
                "decks": [did],
                "engines": clean_engines,
                "mandatory_self_conv_decks": [did] if did in audit_decks else [],
                "run_cap_s": LARGE_RUN_CAP_S,
                "worst_case_compute_h": round(single_phase_h, 3),
                "watchdog_hours": phase_wd_h,
                "estimated_cents": phase_cents,
                "cache_mode": "s3-rw",
            })
            if did in audit_decks:
                jobs.append({
                    "vm_id": f"{campaign_id}-lg{idx:02d}-selfconv",
                    "track": "large",
                    "phase_role": "PHASE_A2_SELFCONV",
                    "decks": [did],
                    "engines": clean_engines,
                    "mandatory_self_conv_decks": [did],
                    "run_cap_s": LARGE_RUN_CAP_S,
                    "worst_case_compute_h": round(single_phase_h, 3),
                    "watchdog_hours": phase_wd_h,
                    "estimated_cents": phase_cents,
                    "cache_mode": "s3-rw",
                })
            if has_non_dedup_default:
                jobs.append({
                    "vm_id": f"{campaign_id}-lg{idx:02d}-default",
                    "track": "large",
                    "phase_role": "PHASE_B_DEFAULT",
                    "decks": [did],
                    "engines": clean_engines,
                    "mandatory_self_conv_decks": [],
                    "run_cap_s": LARGE_RUN_CAP_S,
                    "worst_case_compute_h": round(single_phase_h, 3),
                    "watchdog_hours": phase_wd_h,
                    "estimated_cents": phase_cents,
                    "cache_mode": "s3-rw",
                })
            jobs.append({
                "vm_id": f"{campaign_id}-lg{idx:02d}-timed",
                "track": "large",
                "phase_role": "PHASE_C_TIMED_EXCLUSIVE",
                "decks": [did],
                "engines": clean_engines,
                "mandatory_self_conv_decks": [],
                "run_cap_s": LARGE_RUN_CAP_S,
                "worst_case_compute_h": round(single_phase_h, 3),
                "watchdog_hours": phase_wd_h,
                "estimated_cents": phase_cents,
                "cache_mode": "s3-rw",
            })

    total_est_cents = sum(j["estimated_cents"] for j in jobs)
    conditional_self_conv_reserve_cents = 0
    if t == "large":
        n_non_audit = len([d for d in clean_decks if d not in audit_decks])
        single_phase_h = (len(clean_engines) * LARGE_RUN_CAP_S) / 3600.0
        phase_wd_h = min(int(HARD_VM_WATCHDOG_HOURS), math.ceil(single_phase_h + 1.0))
        conditional_self_conv_reserve_cents = n_non_audit * estimate_m8a_vm_cents(phase_wd_h)
    worst_case_total_cents = total_est_cents + conditional_self_conv_reserve_cents
    return {
        "schema_version": OSB4_RUNNER_SCHEMA,
        "campaign_id": campaign_id,
        "suite_id": suite_id,
        "track": t,
        "instance_type": instance_type,
        "n_decks": len(clean_decks),
        "n_engines": len(clean_engines),
        "mandatory_self_conv_decks": sorted(audit_decks),
        "n_vms": len(jobs),
        "total_estimated_cents": total_est_cents,
        "conditional_self_conv_reserve_cents": conditional_self_conv_reserve_cents,
        "worst_case_total_cents": worst_case_total_cents,
        "within_planned_budget": total_est_cents <= max_budget_cents,
        "within_hard_budget": total_est_cents <= HARD_CAP_CENTS,
        "within_hard_budget_worst_case": worst_case_total_cents <= HARD_CAP_CENTS,
        "jobs": jobs,
    }


def build_osb4_ec2_launch_args(
    *,
    ami: str,
    instance_type: str,
    key_name: str,
    subnet: str,
    security_group: str,
    campaign_id: str,
    vm_id: str,
    client_token: str,
    suite_id: str,
    watchdog_hours: int,
    project_tag: str = "zams-bench",
    volume_size_gb: int = 60,
) -> list[str]:
    """Build IAM-compliant EC2 run-instances CLI args for an osb/4 VM after verifying suite guard."""
    assert_osb4_suite_allowed(suite_id)
    userdata = build_m8a_userdata_watchdog(hours=watchdog_hours)
    return build_ec2_run_instances_args(
        client_token=client_token,
        instance_type=instance_type,
        ami=ami,
        key_name=key_name,
        security_group=security_group,
        subnet=subnet,
        userdata=userdata,
        vm_id=vm_id,
        project_tag=project_tag,
        campaign_id=campaign_id,
        volume_size_gb=volume_size_gb,
    )


def build_osb4_guest_script(
    *,
    campaign_id: str,
    suite_id: str,
    vm_id: str,
    track: str,
    phase_role: str,
    engines: list[str],
    decks: list[str],
    expected_commit: str,
    cache_mode: str = "local",
    s3_cache_bucket: str | None = None,
    repo_url: str = "https://github.com/ds54e/oss-spice-bench",
) -> str:
    """Emit hardened Ubuntu 24.04 m8a.2xlarge guest bootstrap script pinning an exact 40-char commit SHA.

    Zero tag dependency: fetches `expected_commit` directly via `git fetch --no-tags --depth=1 origin <sha>`,
    verifies `git cat-file -t FETCH_HEAD = commit` and exact SHA match, and detaches HEAD cleanly.
    """
    assert_osb4_suite_allowed(suite_id)
    require(bool(campaign_id.strip()), "campaign_id must be non-empty")
    require(bool(vm_id.strip()), "vm_id must be non-empty")
    clean_url = repo_url.strip()
    require(
        clean_url.startswith(_SAFE_REPO_URL_PREFIXES) and not clean_url.startswith("-"),
        f"unsafe repo_url: {repo_url!r}",
    )
    t = track.strip().lower()
    require(t in ALLOWED_TRACKS, f"unknown track {track!r}")
    require(phase_role in ALLOWED_PHASE_ROLES, f"unknown phase_role {phase_role!r}")
    require(cache_mode in ("local", "s3-read", "s3-rw"), f"unsupported osb/4 cache_mode: {cache_mode!r}")
    if cache_mode in ("s3-read", "s3-rw"):
        require(
            bool(s3_cache_bucket and s3_cache_bucket.strip()),
            f"cache_mode={cache_mode!r} requires non-empty s3_cache_bucket",
        )
    require(all(bool(e.strip()) for e in engines), "engines must not contain empty strings")
    clean_engines = sorted(set(e.strip() for e in engines))
    for eng in clean_engines:
        require(bool(_SAFE_ENGINE_ID_RE.fullmatch(eng)), f"unsafe engine_id: {eng!r}")
    require(1 <= len(clean_engines) <= MAX_ENGINES_PER_VM, f"invalid engines count: {len(clean_engines)}")
    require(len(decks) > 0 and all(bool(d.strip()) for d in decks), "decks must be non-empty strings")
    clean_decks = [d.strip() for d in decks]
    require(len(set(clean_decks)) == len(clean_decks), "decks must not contain duplicates")
    commit_lower = expected_commit.strip().lower()
    require(
        bool(_SHA40_RE.fullmatch(commit_lower)) and commit_lower != "0" * 40,
        f"expected_commit must be non-zero 40-char hex SHA, got {expected_commit!r}",
    )

    q = shlex.quote
    eng_list = " ".join(q(e) for e in clean_engines)
    deck_list = " ".join(q(d) for d in clean_decks)
    use_s3 = cache_mode in ("s3-read", "s3-rw")
    s3_export = (
        f"export OSB_CACHE_S3_BUCKET={q(s3_cache_bucket.strip())}"
        if use_s3 and s3_cache_bucket
        else "unset OSB_CACHE_S3_BUCKET"
    )
    aws_install_lines = (
        [
            "if ! command -v aws >/dev/null 2>&1; then",
            "  (",
            "    ARCH=$(uname -m)",
            "    AWS_TMPDIR=$(mktemp -d /tmp/osb4_awscli.XXXXXX)",
            '    trap \'rm -rf "${AWS_TMPDIR:?}"\' EXIT',
            '    curl -fsSL "https://awscli.amazonaws.com/awscli-exe-linux-${ARCH}.zip" -o "${AWS_TMPDIR}/awscliv2.zip"',
            '    unzip -q "${AWS_TMPDIR}/awscliv2.zip" -d "${AWS_TMPDIR}"',
            '    sudo "${AWS_TMPDIR}/aws/install" --update',
            "  )",
            "fi",
            'command -v aws >/dev/null 2>&1 || { echo "aws cli required for s3 cache"; exit 1; }',
        ]
        if use_s3
        else []
    )

    return "\n".join([
        "#!/usr/bin/env bash",
        "set -Eeuo pipefail",
        "export LC_ALL=C.UTF-8 LANG=C.UTF-8",
        f"export OSB_SCHEMA={q(OSB4_RUNNER_SCHEMA)}",
        f"export OSB_CAMPAIGN_ID={q(campaign_id)}",
        f"export OSB_SUITE_ID={q(suite_id)}",
        f"export OSB_VM_ID={q(vm_id)}",
        f"export OSB_TRACK={q(t)}",
        f"export OSB_PHASE_ROLE={q(phase_role)}",
        f"export OSB_CACHE_MODE={q(cache_mode)}",
        s3_export,
        "",
        "# 1. Enforce SwapTotal == 0 (fail-closed anti-swap guard)",
        "sudo swapoff -a || true",
        "grep -qE '^SwapTotal:[[:space:]]+0 kB$' /proc/meminfo",
        "",
        "# 2. Mount 6 GiB tmpfs scratch, Docker shared cache lock dir, and base tools",
        "sudo mkdir -p /work/inputs /work/out /work/tmpfs /var/lock/osb-image-cache-docker/leases",
        "sudo mount -t tmpfs -o size=6G,mode=1777 tmpfs /work/tmpfs",
        "sudo chmod 1777 /var/lock/osb-image-cache-docker /var/lock/osb-image-cache-docker/leases",
        "sudo chown -R ubuntu:ubuntu /work",
        "sudo LC_ALL=C.UTF-8 LANG=C.UTF-8 apt-get update -qq",
        "sudo DEBIAN_FRONTEND=noninteractive LC_ALL=C.UTF-8 LANG=C.UTF-8 apt-get install -y -qq git docker.io gcc-14 python3 zstd ca-certificates curl unzip",
        "sudo systemctl enable --now docker",
        *aws_install_lines,
        "",
        "# 3. Fetch exact 40-char pinned commit SHA into fresh directory (zero tag dependency)",
        'test ! -e /home/ubuntu/repo || { echo "REPO_DIR_ALREADY_EXISTS: /home/ubuntu/repo"; exit 1; }',
        "mkdir /home/ubuntu/repo",
        "cd /home/ubuntu/repo",
        "git init -q",
        f"git remote add origin -- {q(clean_url)}",
        f"git fetch --no-tags --depth=1 origin -- {q(commit_lower)}",
        'test "$(git cat-file -t FETCH_HEAD)" = "commit" || { echo "GIT_NOT_A_COMMIT"; exit 1; }',
        f'test "$(git rev-parse --verify FETCH_HEAD)" = {q(commit_lower)} || {{ echo "GIT_FETCH_MISMATCH"; exit 1; }}',
        "git checkout -q --detach FETCH_HEAD",
        f'ACTUAL_SHA=$(git rev-parse --verify HEAD); test "${{ACTUAL_SHA}}" = {q(commit_lower)} || {{ echo "GIT_PIN_MISMATCH: ${{ACTUAL_SHA}}"; exit 1; }}',
        "",
        "# 4. Compile static host osb-exec wrapper & full-DRAM calib probe",
        "gcc-14 -O2 -static -Wall -Wextra -Werror osb_exec.c -o /tmp/osb-exec",
        "sudo install -m 0755 /tmp/osb-exec /usr/local/bin/osb-exec",
        "gcc-14 -O3 -g0 -march=native calib.c -o /tmp/calib -lm",
        "sudo install -m 0755 /tmp/calib /usr/local/bin/calib",
        "",
        "# 5. Emit deterministic cache keys for all engines in this interleaved VM",
        f"ENGINES=({eng_list})",
        f"DECKS=({deck_list})",
        'for eng in "${ENGINES[@]}"; do',
        '  PYTHONPATH=/home/ubuntu/repo python3 -m osb cache key --adapter-dir "simulators/${eng}" --environment-id "m8a-ubuntu2404-osb4"',
        "done",
        'echo "OSB4_GUEST_BOOTSTRAP_READY vm_id=${OSB_VM_ID} decks=${#DECKS[@]} engines=${#ENGINES[@]}"',
        "",
    ])
