# SPDX-License-Identifier: Apache-2.0
"""osb/4 Per-Deck Multi-Engine Interleaved VM Scheduler & Runner Primitives.

Implements the ratified osb/4 equal-timing AWS architecture (3/3 APPROVE):
- Eliminates ngspice-47 as a privileged 1.0x timing anchor by running ALL engines
  head-to-head on ONE identical physical VM boot per deck (powered by S3 Container
  Image Cache in `osb/cache.py`, strictly refused on frozen `sky130-core-v0.3`).
- Mathematical `<= 8h/VM` worst-case theorem (<= 7.0h compute + 1.0h headroom):
    * Core  (`cap_s = 300s`, <= 8 engines): `1` or `2` decks per VM with E1 tiered
      repeats keyed strictly from `t_tier = median(converging lineage-rep REFERENCE walls)`
      and symmetric per-engine Phase C timeout early-stop.
    * Large (`cap_s = 1800s`, <= 8 engines):
        - Phase C (`RECOMMENDED`) ALWAYS runs as `SINGLE_SHOT` (1m) on an exclusive
          `VM-Timed` boot (`<= 8 * 0.5h = 4.0h` worst case, zero cross-VM drift!).
        - Untimed phases (`VM-A` REFERENCE `<= 4.0h`, conditional `VM-A2` tmax/2 `<= 4.0h`,
          non-dedup `VM-B` DEFAULT `<= 4.0h`) NEVER exceed `6.5h < 7.0h` compute per VM
          (DEFAULT may co-pack onto `VM-A` ONLY if `elapsed(VM-A) <= 2.5h`).
- Deterministic seeded 10% (`>= 1` deck) `tmax/2` random audit selection.
- Deterministic balanced randomized rotation ordering for Phase C interleaved blocks.
- Reuses IAM-verified `build_ec2_run_instances_args` (IMDSv2, Encrypted 60 GiB gp3, tags).
"""
from __future__ import annotations

import hashlib
import math
import random
from typing import Any

from .aws_campaign import (
    FIXED_VM_OVERHEAD_CENTS,
    HARD_CAP_CENTS,
    M8A_HOURLY_USD,
    PLANNED_CAP_CENTS,
    build_m8a_userdata_watchdog,
)
from .aws_run_v03 import build_ec2_run_instances_args
from .cache import FORBIDDEN_CACHE_SUITES
from .schema import require


def estimate_m8a_vm_cents(hours: int) -> int:
    """Conservative ap-northeast-1 m8a.2xlarge cost estimate matching osb/aws_campaign.py."""
    require(1 <= hours <= int(HARD_VM_WATCHDOG_HOURS), f"invalid watchdog hours: {hours}")
    return int(round(hours * M8A_HOURLY_USD * 100)) + FIXED_VM_OVERHEAD_CENTS

OSB4_RUNNER_SCHEMA = "osb/4"
MAX_ENGINES_PER_VM = 8
MAX_VM_COMPUTE_HOURS = 7.0
HARD_VM_WATCHDOG_HOURS = 8.0
LARGE_DEFAULT_COPACK_MAX_ELAPSED_H = 2.5

CORE_RUN_CAP_S = 300
LARGE_RUN_CAP_S = 1800

ALLOWED_TRACKS = frozenset({"core", "large"})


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


def select_phase_c_schedule(
    t_tier_s: float | None,
    *,
    track: str,
) -> dict[str, Any]:
    """E1/E3 symmetric Phase C repeat schedule keyed strictly from `t_tier_s` (median REFERENCE wall).

    - Large track ALWAYS returns `SINGLE_SHOT` (0w + 1m) to guarantee `<= 4.0h` single-VM Phase C.
    - Core track keys strictly from `t_tier_s` (never downgraded by a single hung engine's timeout!).
    """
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
    """Generate deterministic balanced randomized rotation orders across `n_rounds`.

    Uses a cyclic shift of a seeded base permutation (alternating forward/reverse on
    consecutive rounds) so every engine experiences balanced early/late thermal & cache
    positions across rounds on the same VM boot.
    """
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
    """Codex E3 mathematical check: co-pack non-dedup DEFAULT on VM-A iff total worst-case
    stays strictly inside BOTH `<= 6.5h < 7.0h` compute AND `<= vm_a_watchdog_hours - 1.0h`!
    """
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
    """Execute Phase C rotations with E1 symmetric per-engine timeout early-stop.

    If engine `e` records `status == "TIMEOUT"` in any round (including warmup), `e` is
    skipped in all subsequent rounds without affecting or downgrading any other engine.
    """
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
    instance_type: str = "m8a.2xlarge",
    has_non_dedup_default: bool = True,
    max_budget_cents: int = PLANNED_CAP_CENTS,
) -> dict[str, Any]:
    """Deterministically plan osb/4 Per-Deck Multi-Engine Interleaved AWS VM jobs.

    Guarantees EVERY planned VM has worst-case compute <= 7.0h (< 8.0h hard watchdog)
    and EVERY deck's Phase C (`RECOMMENDED`) runs head-to-head on ONE identical VM boot.
    """
    assert_osb4_suite_allowed(suite_id)
    t = track.strip().lower()
    require(t in ALLOWED_TRACKS, f"unknown track {track!r}")
    clean_engines = sorted(set(engines))
    require(1 <= len(clean_engines) <= MAX_ENGINES_PER_VM,
            f"osb/4 requires 1..{MAX_ENGINES_PER_VM} engines, got {len(clean_engines)}")
    clean_decks = list(dict.fromkeys(deck_ids))
    require(len(clean_decks) > 0, "deck_ids must be non-empty")

    audit_decks = set(select_self_conv_audit_decks(clean_decks, campaign_id=campaign_id))
    jobs: list[dict[str, Any]] = []

    if t == "core":
        # Core (cap=300s): 1 deck per VM if worst-case > 3.5h, else up to 2 decks/VM
        # Worst-case per deck (cap=300s, 8 engines):
        #   Phase A (8*300s=0.67h) + Phase B (0.67h) + Phase C (5*8*300s/5 = <= 2.0h typical,
        #   with early-stop on timeout: a timed-out engine takes 1*300s, not 5*300s!).
        # Strict worst-case bound for 1 deck on Core:
        #   A (n*300s) + optional tmax/2 (n*300s) + B (n*300s) + C (n*max(1*300s, 5*120s)=n*600s)
        #   Wait: if t_tier <= 30s (1w+4m), a non-timeout engine could take up to 300s * 5? No:
        #   per-run cap on 1w+4m is 300s, so strict worst-case for 1 deck = (1+1+1+5)*n*300s = 5.33h <= 7.0h!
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
        # Large (cap=1800s = 0.5h): Codex E3 airtight <= 8h/VM split!
        n = len(clean_engines)
        single_phase_h = (n * LARGE_RUN_CAP_S) / 3600.0  # <= 4.0h for n <= 8
        require(
            single_phase_h <= MAX_VM_COMPUTE_HOURS,
            f"Large single-phase worst-case {single_phase_h:.2f}h exceeds {MAX_VM_COMPUTE_HOURS}h cap",
        )
        phase_wd_h = min(int(HARD_VM_WATCHDOG_HOURS), math.ceil(single_phase_h + 1.0))
        phase_cents = estimate_m8a_vm_cents(phase_wd_h)
        for idx, did in enumerate(clean_decks, 1):
            # VM-A: Phase A REFERENCE (<= 4.0h worst case; may co-pack DEFAULT dynamically iff elapsed <= 2.5h)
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
            # Conditional VM-A2: tmax/2 self-convergence ONLY spawned if disagreement or 10% audit triggers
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
            # VM-B: Non-dedup DEFAULT (standalone <= 4.0h worst case; skipped at runtime if co-packed on VM-A)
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
            # VM-Timed: Exclusive Phase C RECOMMENDED SINGLE_SHOT across ALL engines on ONE VM boot!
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
    # Worst-case conditional dispute reserve: if EVERY non-audit Large deck also disagrees in Phase A
    # and requires spawning a dedicated VM-A2 (`tmax/2`), account for it explicitly!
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
