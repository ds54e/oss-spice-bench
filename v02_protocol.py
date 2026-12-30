"""v0.2 Core Protocol, Selection, Noise, Early-Stop & Atomic Campaign Budget Ledger.

Audited across 3-party code review (all P0/P1 findings fixed):
- Single 8-vCPU c8a.2xlarge admission (10-600s Timed Core, 600-1800s Gate-only)
- Per-run timeouts (T_core = min(3600, max(600, ceil(8*A_8T))), T_gate = min(5400, ceil(4*A_8T)))
  and separate Timed Core (5*(A+T)) vs Gate-only (A+T_gate) block guards
- Deterministic K=4 selection strictly over Timed KNOWN decks (ignores UNSEEN/Gate-only rows;
  any non-PASS or conflicting duplicate row disqualifies that setting/deck)
- Symmetric early-stop confirmations (WRONG=0, TIMEOUT=steal>1%, CRASH/OOM=wall<=60s)
- Separate accuracy status vs track-level timing_status (OK | NOISY | INVALID); requires 4 valid
  non-empty boot_ids/instance_ids & finite steal_pcts; calib_version: 2 metrics diagnostic WARN ONLY
- Atomic cross-run_id campaign cumulative budget ledger ($10/VM default, $40 absolute hard cap,
  unique (vm_run_id, attempt) keys)
"""
# SPDX-License-Identifier: Apache-2.0
import fcntl
import json
import math
from pathlib import Path
import statistics

VM_RESERVATION_RATE_CENTS = 46
VM_RESERVATION_BASE_CENTS = 124
DEFAULT_VM_CAP_USD = 10.0
HARD_VM_CAP_USD = 25.0
HARD_CAMPAIGN_CAP_USD = 40.0
CALIB_NUMERIC_METRICS = ("pointer_chase_ns", "l3_chase_ns", "dram_chase_ns", "stream_triad_gbs")


def _valid_str(v):
    return isinstance(v, str) and bool(v.strip())


def admission_v02(anchor_wall_8t):
    if not math.isfinite(anchor_wall_8t) or anchor_wall_8t <= 0:
        raise ValueError("invalid 8T anchor wall time")
    if anchor_wall_8t < 10.0:
        return "SMOKE"
    if anchor_wall_8t <= 600.0:
        return "TIMED_CORE"
    if anchor_wall_8t <= 1800.0:
        return "GATE_ONLY"
    return "INELIGIBLE"


def timeouts_v02(anchor_wall_8t, *, gate_only=False, upload_margin_s=120):
    if not math.isfinite(anchor_wall_8t) or anchor_wall_8t <= 0:
        raise ValueError("invalid anchor wall time")
    if gate_only:
        t_gate = min(5400, math.ceil(4.0 * anchor_wall_8t))
        guard = math.ceil(anchor_wall_8t) + t_gate + upload_margin_s
        return {"timeout_s": t_gate, "block_guard_s": guard}
    t_core = min(3600, max(600, math.ceil(8.0 * anchor_wall_8t)))
    guard = 5 * (math.ceil(anchor_wall_8t) + t_core) + upload_margin_s
    return {"timeout_s": t_core, "block_guard_s": guard}


def should_confirm_failure(status, wall_s, steal_pct=0.0):
    """Symmetric early-stop confirmation rule (A-R2 / Round 8)."""
    if status == "WRONG":
        return False
    if status == "TIMEOUT":
        return bool(steal_pct is not None and math.isfinite(steal_pct) and steal_pct > 1.0)
    if status in ("CRASH", "RESOURCE_LIMIT"):
        return bool(wall_s is not None and math.isfinite(wall_s) and wall_s <= 60.0)
    return False


def select_global_config_v02(stage1_rows, known_deck_ids, anchor_walls_8t, slot_order, *, deadband_rel=0.02):
    """Select 1 winning global setting among <= 4 pre-registered slots on Timed KNOWN 8-vCPU.

    Strictly filters to known_deck_ids (UNSEEN/Gate-only rows are ignored).
    Any non-PASS row (e.g. CRASH then PASS) disqualifies that (setting, deck).
    """
    if len(slot_order) > 4:
        raise ValueError("K=4 cap exceeded")
    known_set = set(known_deck_ids)
    missing_anchor = known_set - set(anchor_walls_8t)
    if missing_anchor:
        raise ValueError(f"missing anchor 8T walls for known decks: {sorted(missing_anchor)}")

    slot_rank = {s: idx for idx, s in enumerate(slot_order)}
    ordered_decks = sorted(known_set, key=lambda d: (-float(anchor_walls_8t[d]), d))

    pass_walls = {s: {} for s in slot_order}
    disqualified = set()
    for r in stage1_rows:
        d = r["deck_id"]
        s = r["setting"]
        if d not in known_set or s not in slot_rank:
            continue
        if r.get("status") != "PASS":
            disqualified.add((s, d))
            pass_walls[s].pop(d, None)
            continue
        if (s, d) in disqualified:
            continue
        w = float(r["wall_s"])
        if not (math.isfinite(w) and w > 0):
            raise ValueError(f"invalid wall_s for {s} on {d}")
        if d in pass_walls[s]:
            raise ValueError(f"duplicate PASS row for setting {s!r} on deck {d!r}")
        pass_walls[s][d] = w

    p_max = max((len(v) for v in pass_walls.values()), default=0)
    if p_max < 2:
        return {"qualified": False, "status": "COVERAGE_ONLY", "setting": None, "p_max": p_max}

    tied = [s for s in slot_order if len(pass_walls[s]) == p_max]
    bitvecs = {s: tuple(1 if d in pass_walls[s] else 0 for d in ordered_decks) for s in tied}
    best_bv = max(bitvecs.values())
    same_set = [s for s in tied if bitvecs[s] == best_bv]

    geomeans = {s: statistics.geometric_mean(pass_walls[s].values()) for s in same_set}
    fastest = min(geomeans.values())
    within_deadband = [s for s in same_set if geomeans[s] <= fastest * (1.0 + deadband_rel)]
    winner = min(within_deadband, key=lambda s: (slot_rank[s], s))
    return {
        "qualified": True,
        "status": "QUALIFIED",
        "setting": winner,
        "slot_index": slot_rank[winner],
        "p_max": p_max,
        "pass_decks": sorted(pass_walls[winner]),
        "stage1_geomean_s": geomeans[winner],
    }


def evaluate_block_timing_v02(anchor_walls, cont_walls, *, steal_pcts, boot_ids, instance_ids,
                              calib_probes=None, baseline_calib=None):
    """Evaluate HARD NOISY vs diagnostic calib WARN once at block close (uniform n=4).

    Fails closed INVALID on missing/None/empty/mismatched boot_ids/instance_ids, missing/NaN steal_pcts,
    incomplete walls, or missing/nonfinite calibration probes (when baseline_calib is provided).
    """
    if (not isinstance(boot_ids, (list, tuple)) or not isinstance(instance_ids, (list, tuple))
            or len(boot_ids) != 4 or len(instance_ids) != 4
            or any(not _valid_str(b) for b in boot_ids)
            or any(not _valid_str(i) for i in instance_ids)
            or len(set(boot_ids)) != 1 or len(set(instance_ids)) != 1):
        return {"timing_status": "INVALID", "hard_flags": ["HOST_OR_BOOT_MISMATCH"], "diagnostic_warns": []}
    if (not isinstance(anchor_walls, (list, tuple)) or not isinstance(cont_walls, (list, tuple))
            or len(anchor_walls) != 4 or len(cont_walls) != 4):
        return {"timing_status": "INVALID", "hard_flags": ["INCOMPLETE_BLOCK"], "diagnostic_warns": []}
    if any(not (isinstance(w, (int, float)) and not isinstance(w, bool) and math.isfinite(w) and w > 0) for w in (*anchor_walls, *cont_walls)):
        return {"timing_status": "INVALID", "hard_flags": ["NONFINITE_WALL"], "diagnostic_warns": []}
    if (not isinstance(steal_pcts, (list, tuple)) or len(steal_pcts) != 4
            or any(not (isinstance(s, (int, float)) and not isinstance(s, bool) and math.isfinite(s) and 0.0 <= s <= 100.0) for s in steal_pcts)):
        return {"timing_status": "INVALID", "hard_flags": ["INVALID_STEAL"], "diagnostic_warns": []}

    hard_flags = []
    if any(s > 1.0 for s in steal_pcts):
        hard_flags.append("STEAL")

    def _range_ratio(vals):
        med = statistics.median(vals)
        return (max(vals) - min(vals)) / med

    if _range_ratio(anchor_walls) > 0.08:
        hard_flags.append("ANCHOR_RANGE_GT_8PCT")
    if _range_ratio(cont_walls) > 0.08:
        hard_flags.append("CONTESTANT_RANGE_GT_8PCT")
    ratios = [a / b for a, b in zip(anchor_walls, cont_walls)]
    if _range_ratio(ratios) > 0.08:
        hard_flags.append("PAIR_RATIO_RANGE_GT_8PCT")

    diag_warns = []
    if baseline_calib is not None:
        if not isinstance(calib_probes, (list, tuple)) or not calib_probes or not isinstance(baseline_calib, dict):
            return {"timing_status": "INVALID", "hard_flags": ["MISSING_CALIB_PROBES"], "diagnostic_warns": []}
        active_metrics = [m for m in CALIB_NUMERIC_METRICS if m in baseline_calib]
        if not active_metrics:
            return {"timing_status": "INVALID", "hard_flags": ["INVALID_CALIB"], "diagnostic_warns": []}
        for metric in active_metrics:
            base = baseline_calib[metric]
            if not (isinstance(base, (int, float)) and not isinstance(base, bool) and math.isfinite(base) and base > 0):
                return {"timing_status": "INVALID", "hard_flags": ["INVALID_CALIB"], "diagnostic_warns": []}
            drifted = False
            for p in calib_probes:
                val = p.get(metric) if isinstance(p, dict) else None
                if not (isinstance(val, (int, float)) and not isinstance(val, bool) and math.isfinite(val) and val > 0):
                    return {"timing_status": "INVALID", "hard_flags": ["INVALID_CALIB"], "diagnostic_warns": []}
                if abs(val - base) > 0.10 * base:
                    drifted = True
            if drifted:
                diag_warns.append(f"CALIB_DRIFT:{metric}")

    return {
        "timing_status": "NOISY" if hard_flags else "OK",
        "hard_flags": sorted(set(hard_flags)),
        "diagnostic_warns": sorted(set(diag_warns)),
        "anchor_median_s": statistics.median(anchor_walls),
        "contestant_median_s": statistics.median(cont_walls),
        "ratio_median": statistics.median(ratios),
    }


def host_spread_warn(anchor_medians_by_vm, *, threshold=0.08):
    """Cross-VM anchor spread diagnostic across E-1 pair VMs."""
    vals = [float(v) for v in anchor_medians_by_vm.values() if v is not None and math.isfinite(v) and v > 0]
    if len(vals) < 2:
        return {"status": "INSUFFICIENT", "spread": None, "warn": False}
    spread = (max(vals) - min(vals)) / min(vals)
    return {"status": "WARN" if spread > threshold else "OK", "spread": spread, "warn": spread > threshold}


def geomean_threshold_met(n_paired, n_cohort_timed):
    required = max(2, math.ceil(n_cohort_timed / 2))
    return n_paired >= required, required


def reservation_cents(hours):
    if not (isinstance(hours, int) and 1 <= hours <= 24):
        raise ValueError("hours must be an integer in 1..24")
    return VM_RESERVATION_RATE_CENTS * hours + VM_RESERVATION_BASE_CENTS


def reserve_campaign_vm(ledger_path, *, campaign_id, vm_run_id, hours, attempt="vm-1",
                        vm_cap_usd=DEFAULT_VM_CAP_USD, campaign_cap_usd=HARD_CAMPAIGN_CAP_USD):
    """Atomically reserve VM budget in a cross-run_id campaign ledger using flock ($40 hard cap)."""
    if not (0 < vm_cap_usd <= HARD_VM_CAP_USD):
        raise ValueError(f"vm_cap_usd must be in (0, {HARD_VM_CAP_USD}]")
    if not (0 < campaign_cap_usd <= HARD_CAMPAIGN_CAP_USD):
        raise ValueError(f"campaign_cap_usd must be in (0, {HARD_CAMPAIGN_CAP_USD}]")
    cents = reservation_cents(hours)
    if cents > round(vm_cap_usd * 100):
        raise ValueError(f"VM reservation ${cents/100:.2f} exceeds per-VM cap ${vm_cap_usd:.2f}")

    path = Path(ledger_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    lock_path = path.with_suffix(path.suffix + ".lock")
    with lock_path.open("a+") as lf:
        fcntl.flock(lf.fileno(), fcntl.LOCK_EX)
        try:
            data = json.loads(path.read_text()) if path.exists() else {"campaign_id": campaign_id, "entries": []}
            if data.get("campaign_id") != campaign_id:
                raise ValueError("campaign_id mismatch in ledger")
            key = (vm_run_id, str(attempt))
            if any((e.get("vm_run_id"), str(e.get("attempt", "vm-1"))) == key for e in data["entries"]):
                raise ValueError(f"duplicate reservation for {vm_run_id}/{attempt}")
            total_cents = sum(e["reserved_cents"] for e in data["entries"])
            if total_cents + cents > round(campaign_cap_usd * 100):
                raise ValueError(
                    f"campaign cumulative reservation ${(total_cents + cents)/100:.2f} exceeds cap ${campaign_cap_usd:.2f}"
                )
            data["entries"].append({
                "vm_run_id": vm_run_id,
                "attempt": str(attempt),
                "hours": hours,
                "reserved_cents": cents,
            })
            tmp = path.with_suffix(path.suffix + ".tmp")
            tmp.write_text(json.dumps(data, indent=2) + "\n")
            tmp.replace(path)
            return {"reserved_cents": cents, "campaign_total_cents": total_cents + cents}
        finally:
            fcntl.flock(lf.fileno(), fcntl.LOCK_UN)


def release_campaign_vm(ledger_path, *, campaign_id, vm_run_id, attempt="vm-1"):
    """Atomically roll back an unlaunched reservation (e.g. if S3 put-object fails before EC2 launch)."""
    path = Path(ledger_path)
    if not path.exists():
        return False
    lock_path = path.with_suffix(path.suffix + ".lock")
    with lock_path.open("a+") as lf:
        fcntl.flock(lf.fileno(), fcntl.LOCK_EX)
        try:
            data = json.loads(path.read_text())
            if data.get("campaign_id") != campaign_id:
                return False
            key = (vm_run_id, str(attempt))
            before = len(data["entries"])
            data["entries"] = [
                e for e in data["entries"]
                if (e.get("vm_run_id"), str(e.get("attempt", "vm-1"))) != key
            ]
            if len(data["entries"]) == before:
                return False
            tmp = path.with_suffix(path.suffix + ".tmp")
            tmp.write_text(json.dumps(data, indent=2) + "\n")
            tmp.replace(path)
            return True
        finally:
            fcntl.flock(lf.fileno(), fcntl.LOCK_UN)


def render_v02_scoreboard_markdown(summary_rows, deck_matrix, *, stress_matrix=None, campaign_id="v0.2",
                                   reference_note="ngspice-47 (KLU, TMAX/2, ref-a/ref-b <= 20% gate)"):
    """Render the locked v0.2 Page-1 3-table transparency scoreboard (Best on 8-vCPU c8a.2xlarge)."""
    lines = [
        f"# oss-spice-bench {campaign_id} — Best on 8-vCPU `c8a.2xlarge`",
        "",
        "> The same author maintains Zams and oss-spice-bench. All engines compete under identical published rules.",
        f"> Reference: {reference_note}. Direct same-VM `ngspice-47 / contestant` ratios ONLY (zero transitive rankings).",
        "> Geomean speedups across different PASS sets are non-comparable and serve as reference only; Coverage is the primary sort key.",
        "",
        "## Page 1 — Table 1: Core Leaderboard (Sorted by UNSEEN Coverage -> KNOWN Coverage -> Alphabetical)",
        "",
        "| Engine | Adopted Slot & CLI | Approx & max_dt/TMAX | Parallelism & Util | Peak RSS | Core Default Gate | UNSEEN Core (Cov / Geomean) | KNOWN Core (Cov / Geomean) | Accuracy (% of Gate, Med / Worst) |",
        "| :--- | :--- | :--- | :--- | :---: | :---: | :--- | :--- | :--- |",
    ]

    ordered = sorted(
        summary_rows,
        key=lambda r: (-int(r["unseen_pass"]), -int(r["known_pass"]), r["engine_id"]),
    )
    for r in ordered:
        u_ok, u_req = geomean_threshold_met(r["unseen_paired"], r["unseen_timed"])
        k_ok, k_req = geomean_threshold_met(r["known_paired"], r["known_timed"])
        u_geo = f"{r['unseen_geomean']:.3f}×" if (u_ok and r.get("unseen_geomean")) else f"N/A (<{u_req}; see matrix)"
        k_geo = f"{r['known_geomean']:.3f}×" if (k_ok and r.get("known_geomean")) else f"N/A (<{k_req}; see matrix)"
        eff = r.get("effective_cores")
        eff_str = f"{eff:.2f}c" + (" `LOW_UTIL`" if eff <= 1.10 else "") if eff is not None else "N/A"
        rss = f"{r['peak_rss_mib']:.0f} MiB" if r.get("peak_rss_mib") is not None else "N/A"
        max_dt_ratio = f"{r['max_dt_ratio']:.2f}×" if r.get("max_dt_ratio") is not None else "N/A"
        approx = f"{r.get('approx_badges') or 'none'} ({max_dt_ratio})"
        acc = r.get("accuracy_pct_summary") or "N/A"
        lines.append(
            f"| `{r['engine_id']}` ({r.get('version', 'pinned')}) "
            f"| `{r['adopted_slot']}` (`{r['cli']}`) "
            f"| {approx} "
            f"| {r['parallelism']} / {eff_str} "
            f"| {rss} "
            f"| `{r['default_pass']}/{r['default_total']}` PASS "
            f"| `{r['unseen_pass']}/{r['unseen_total']}` (`{r['unseen_paired']}/{r['unseen_timed']}` paired, {u_geo}) "
            f"| `{r['known_pass']}/{r['known_total']}` (`{r['known_paired']}/{r['known_timed']}` paired, {k_geo}) "
            f"| {acc} |"
        )

    engines = [r["engine_id"] for r in ordered]
    has_oracle = any(d.get("oracle") for d in deck_matrix)
    # Group UNSEEN Core above KNOWN Core so the sealed holdout set is unambiguously primary
    cohort_rank = {"UNSEEN": 0, "KNOWN": 1, "GATE_ONLY": 2}
    ordered_decks = sorted(deck_matrix, key=lambda d: (cohort_rank.get(d.get("cohort"), 3), d["deck_id"]))
    lines += [
        "",
        "## Page 1 — Table 2: Per-Deck Core Status & Speedup Matrix (UNSEEN Core First, Zero Blank Cells)",
        "",
        "| Deck | Cohort |" + (" Dual-Oracle |" if has_oracle else "") + " " + " | ".join(f"`{e}`" for e in engines) + " |",
        "| :--- | :---: |" + (" :---: |" if has_oracle else "") + " " + " | ".join([":---:"] * len(engines)) + " |",
    ]
    for deck in ordered_decks:
        cells = [str(deck["statuses"].get(e) or "N/A") for e in engines]
        ora_col = f" `{deck.get('oracle') or 'N/A'}` |" if has_oracle else ""
        lines.append(f"| `{deck['deck_id']}` | `{deck['cohort']}` |{ora_col} " + " | ".join(cells) + " |")

    if stress_matrix:
        lines += [
            "",
            "## Page 1 — Table 3: Stress & Compatibility Track (Decoupled from Core Selection & Geomean)",
            "",
            "| Deck | Category | " + " | ".join(f"`{e}`" for e in engines) + " |",
            "| :--- | :---: | " + " | ".join([":---:"] * len(engines)) + " |",
        ]
        for deck in sorted(stress_matrix, key=lambda d: d["deck_id"]):
            cells = [str(deck["statuses"].get(e) or "N/A") for e in engines]
            lines.append(f"| `{deck['deck_id']}` | `{deck.get('category') or 'STRESS_COMPAT'}` | " + " | ".join(cells) + " |")

    return "\n".join(lines) + "\n"
