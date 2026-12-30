"""v0.2 Multi-Engine 8-vCPU Campaign Runner (hardened across Carbon/Opus/Codex 3-party code review).

Resolved all P0/P1 findings:
- Single 8-vCPU main track (caps per-engine threads to min(8, max(spec.supports_threads)) for serial engines)
- Per-(engine, slot) Step-0 parity + High-Z Charge-Hold Canary + Signed DC central-FD dI/dV oracle for res_high_po*
- INFRA_INVALID retries once then aborts via V02InfraError (NEVER quarantines, disqualifies, or disputes decks!)
- Shared Reference VM state export/import (--ref-state) + explicit Stage-0 rows for DISPUTED/UNAVAILABLE/INELIGIBLE
- Stage-1 K=4 Timed KNOWN selection (preserves initial failure row on confirmations, respects pass_decks in Stage-2)
- UNSEEN independent Gate (_gate_with_confirmation) before ABBA + COVERAGE_ONLY Gate runs on UNSEEN & GATE_ONLY
- Stage-2 Single-Row AB/BA/BA/AB (1 warmup + 4 measured), immediate per-run persistence, append-only probes[],
  steal_pct=None preserved (never masked to 0.0), 1x NOISY full-block retry
- Full resume via resume_key_multi_engine + persisted v02_state.json + complete.done marker + S3 upload
- 100% JSON Schema compliant rows (result.schema.json) + Page-1/Page-2 report rendering
- Staged input verification (fetch.verify_staged), exact file SHA-256 manifest digest, real image_digest resolution,
  mandatory exec_wrapper_path (unless explicit allow_unwrapped_dev=True)
"""
# SPDX-License-Identifier: Apache-2.0
from datetime import datetime, timezone
import hashlib
import json
import math
from pathlib import Path
import statistics
import subprocess
import tempfile
import time

import fetch
import host_runner as hr
import v02_protocol as proto
import verify
import verify_v02 as v2

ANCHOR_ENGINE = hr.ANCHOR_ENGINE
REFERENCE_TIMEOUT_S = 3600
DEFAULT_SLOTS_V02 = {
    "ngspice-47": ["klu-1e-3", "klu-1e-4", "klu-1e-5", "klu-gear-1e-4"],
    "zams": ["default", "cx", "ax", "vx"],
    "xyce": ["default-np1", "reltol-1e-4-np1", "reltol-1e-4-np4", "reltol-1e-4-np8"],
    "ohmic": ["default", "reltol-1e-4", "reltol-1e-5", "gear-1e-4"],
    "sansho": ["default", "reltol-1e-4", "reltol-1e-5", "gear-1e-4"],
    "sumac": ["default", "reltol-1e-4", "reltol-1e-5", "gear-1e-4"],
}
NONLINEAR_RES_FD_FAMILIES = ("res_high_po_0p35", "res_high_po")


class V02Deadline(Exception):
    """Watchdog margin reached before starting a block; spill whole block to fresh VM."""


class V02InfraError(RuntimeError):
    """Persistent host/container infrastructure error (never penalized against a contestant)."""


def _supply_vectors(deck):
    """Read supply vectors from top-level supply_sources OR recipe.supply_vectors."""
    top = deck.get("supply_sources") or ()
    rec = deck.get("recipe", {}).get("supply_vectors") or ()
    seen = []
    for v in (*top, *rec):
        if v not in seen:
            seen.append(v)
    return seen


def score_options_v02(deck):
    r = deck["recipe"]
    opts = dict(r["score"])
    if r["analysis"] != "sim":
        opts["dc"] = True
    else:
        opts["final_time_s"] = r["stop_s"]
        if deck["domain"] == "analog":
            opts["start_s"] = r["tmax_s"] if r.get("uic") else 0.0
        svs = _supply_vectors(deck)
        if svs:
            opts["supply_vectors"] = svs
    return opts


def build_deck_text_v02(deck, root, *, tmax_multiplier=1.0, ref_mode=None, pdk_mount="/pdk/sky130A",
                        include_scale_option=False):
    """Generate identical neutral SPICE netlist for all engines (never mutates topology or injects rshunt)."""
    r = deck["recipe"]
    asset = (root / (deck["id"] + ".sp")).read_text()
    stimulus = fetch.render_stimulus(deck, root, asset)
    vectors = list(r["score"]["vectors"])
    for sv in _supply_vectors(deck):
        if sv not in vectors:
            vectors.append(sv)
    lines = [
        deck["id"],
        f'.lib "{pdk_mount}/libs.tech/ngspice/sky130.lib.spice" tt',
        ".param mc_mm_switch=0 mc_pr_switch=0",
        f".temp {deck.get('temperature_c', 27)}",
        stimulus,
        ".save " + " ".join(vectors),
    ]
    if include_scale_option and r.get("scale_m") is not None:
        lines.append(f".option scale={r['scale_m']}")
    if ref_mode == "ref-a":
        lines.append(".options " + verify.REF_A)
    elif ref_mode == "ref-b":
        lines.append(".options " + verify.REF_B)
    if r["analysis"] == "sim":
        step = r["tmax_s"] * tmax_multiplier
        limit = (step / 2.0) if ref_mode in ("ref-a", "ref-b") else step
        uic = " uic" if r.get("uic") else ""
        lines.append(f".tran {step} {r['stop_s']} 0 {limit}{uic}")
    lines.append(".end")
    text = "\n".join(lines) + "\n"
    fetch.check_mc(text)
    return text.replace("$PDK_ROOT/$PDK", pdk_mount)


def _resistor_fd_dc_deck(family, params, v_bias, pdk_mount="/pdk/sky130A"):
    """Single-point DC bias deck for signed central FD dI/dV oracle."""
    inst = "R1 p 0" if family == "res_generic_po" else "X1 p 0 0"
    return (
        f"parity {family} fd_{v_bias:.6f}\n"
        f'.lib "{pdk_mount}/libs.tech/ngspice/sky130.lib.spice" tt\n'
        ".param mc_mm_switch=0 mc_pr_switch=0\n"
        ".temp 27\n"
        ".options reltol=1e-6\n"
        f"Vx p 0 {v_bias:.9f}\n"
        f"{inst} sky130_fd_pr__{family} {params}\n"
        ".op\n"
        ".save i(vx)\n"
        ".end\n"
    )


def _upload_s3(path, prefix):
    if not prefix:
        return
    subprocess.run(
        ["aws", "s3", "cp", str(path), prefix.rstrip("/") + "/" + Path(path).name, "--only-show-errors"],
        check=True, timeout=110,
    )


def render_v02_report_from_rows(rows, state=None, *, campaign_id="v0.2"):
    """Render Page-1 transparency scoreboard + Page-2 appendix from persisted v0.2 rows & state."""
    state = state or {}
    selections = state.get("selections") or {}
    admissions = state.get("admissions") or {}
    disputed = set(state.get("disputed_decks") or [])
    slot_meta = state.get("slot_metadata") or {}
    page2_tmax = state.get("page2_tmax_diag") or []

    decks_meta = {}
    for r in rows:
        did = r["deck_id"]
        if did not in decks_meta and r.get("cohort") in ("KNOWN", "UNSEEN"):
            decks_meta[did] = r["cohort"]
    for did, coh in (state.get("deck_cohorts") or {}).items():
        decks_meta.setdefault(did, coh)

    engines = sorted({r["engine_id"] for r in rows if r.get("engine_id") != ANCHOR_ENGINE}
                     | {e for e in selections if e != ANCHOR_ENGINE})

    # Per-(deck, engine) latest Stage-2 / gate status & paired median ratios
    summary_rows = []
    deck_matrix = []

    active_decks = [d for d in sorted(decks_meta) if d not in disputed and admissions.get(d) in ("TIMED_CORE", "GATE_ONLY", None)]
    known_active = [d for d in active_decks if decks_meta[d] == "KNOWN"]
    unseen_active = [d for d in active_decks if decks_meta[d] == "UNSEEN"]
    known_timed = [d for d in known_active if admissions.get(d, "TIMED_CORE") == "TIMED_CORE"]
    unseen_timed = [d for d in unseen_active if admissions.get(d, "TIMED_CORE") == "TIMED_CORE"]

    per_deck_status = {d: {} for d in sorted(decks_meta)}
    for eng in engines:
        sel = selections.get(eng) or {}
        adopted = sel.get("setting") or "default"
        k_pass = u_pass = def_pass = 0
        k_ratios, u_ratios = [], []
        rss_vals, eff_vals = [], []

        for d in sorted(decks_meta):
            if d in disputed:
                per_deck_status[d][eng] = "DISPUTED_REF"
                continue
            # Check Stage-2 measured rows (prefer highest attempt)
            s2_eng = [r for r in rows if r["deck_id"] == d and r["engine_id"] == eng and r["stage"] == 2]
            if s2_eng:
                max_att = max(r.get("attempt", 1) for r in s2_eng)
                att_rows = [r for r in s2_eng if r.get("attempt", 1) == max_att]
                meas = [r for r in att_rows if r["repeat"] > 0]
                if meas:
                    if all(r["status"] == "PASS" for r in meas) and len(meas) == 4:
                        st = "PASS"
                        t_st = {r.get("timing_status") for r in meas}
                        pair_id = meas[0].get("pair_id")
                        a_meas = [
                            r for r in rows if r["deck_id"] == d and r["engine_id"] == ANCHOR_ENGINE
                            and r["stage"] == 2 and r.get("pair_id") == pair_id and r["repeat"] > 0
                        ]
                        if t_st == {"OK"} and len(a_meas) == 4 and all(r["status"] == "PASS" and r.get("timing_status") == "OK" for r in a_meas):
                            ratio = statistics.median(r["wall_s"] for r in a_meas) / statistics.median(r["wall_s"] for r in meas)
                            (k_ratios if decks_meta[d] == "KNOWN" else u_ratios).append(ratio)
                            per_deck_status[d][eng] = f"PASS ({ratio:.2f}×)"
                        else:
                            t_lbl = "NOISY" if "NOISY" in t_st else "INVALID"
                            per_deck_status[d][eng] = f"PASS ({t_lbl})"
                        for r in meas:
                            if r.get("peak_rss_bytes"):
                                rss_vals.append(r["peak_rss_bytes"] / 1048576.0)
                            if r.get("effective_cores") is not None:
                                eff_vals.append(r["effective_cores"])
                    else:
                        bad = next((r["status"] for r in att_rows if r["status"] != "PASS"), "INCOMPLETE")
                        st = bad
                        per_deck_status[d][eng] = bad
                else:
                    st = att_rows[-1]["status"]
                    per_deck_status[d][eng] = st
            else:
                s1 = [r for r in rows if r["deck_id"] == d and r["engine_id"] == eng and r["stage"] == 1 and r["setting"] == adopted]
                st = s1[-1]["status"] if s1 else "N/A"
                per_deck_status[d][eng] = st

            if st == "PASS":
                if decks_meta[d] == "KNOWN":
                    k_pass += 1
                elif decks_meta[d] == "UNSEEN":
                    u_pass += 1

            # Out-of-the-box default check
            def_rows = [r for r in rows if r["deck_id"] == d and r["engine_id"] == eng and r["setting"] == "default"]
            if def_rows and any(r["status"] == "PASS" for r in def_rows):
                def_pass += 1

        meta_k = slot_meta.get(f"{eng}:{adopted}") or {}
        summary_rows.append({
            "engine_id": eng,
            "version": next((r.get("version") for r in rows if r["engine_id"] == eng and r.get("version")), "pinned"),
            "adopted_slot": adopted if sel.get("qualified") else "COVERAGE_ONLY",
            "cli": meta_k.get("cli", f"--setting {adopted}"),
            "approx_badges": meta_k.get("approx_badges", "none"),
            "max_dt_ratio": None,
            "parallelism": "8T",
            "effective_cores": statistics.median(eff_vals) if eff_vals else None,
            "peak_rss_mib": max(rss_vals) if rss_vals else None,
            "default_pass": def_pass,
            "default_total": len(active_decks),
            "unseen_pass": u_pass,
            "unseen_total": len(unseen_active),
            "unseen_paired": len(u_ratios),
            "unseen_timed": len(unseen_timed),
            "unseen_geomean": statistics.geometric_mean(u_ratios) if u_ratios else None,
            "known_pass": k_pass,
            "known_total": len(known_active),
            "known_paired": len(k_ratios),
            "known_timed": len(known_timed),
            "known_geomean": statistics.geometric_mean(k_ratios) if k_ratios else None,
            "accuracy_pct_summary": "N/A",
        })

    for d in sorted(decks_meta):
        coh = "GATE_ONLY" if admissions.get(d) == "GATE_ONLY" else decks_meta[d]
        deck_matrix.append({"deck_id": d, "cohort": coh, "statuses": per_deck_status[d]})

    md = proto.render_v02_scoreboard_markdown(summary_rows, deck_matrix, campaign_id=campaign_id)
    if page2_tmax:
        md += "\n## Page 2 — Unranked M× TMAX Anchor Diagnostic\n\n"
        for item in page2_tmax:
            md += f"- `{item['deck_id']}` (triggered by `{item['triggered_by']}`, `{item['tmax_multiplier']}× TMAX`): `{item['status']}` (`wall_s={item['wall_s']}`)\n"
    return md


class V02Runner:
    """Host-side v0.2 multi-engine 8-vCPU orchestrator with full resume, schema compliance & Step-0 FD oracle."""

    def __init__(self, manifest, *, inputs_dir, output_dir, run_id, instance_id,
                 manifest_path=None, instance_type="c8a.2xlarge", boot_id=None,
                 deadline_epoch=None, budget_s=28800, runtime="podman",
                 exec_wrapper_path=None, allow_unwrapped_dev=False,
                 specs=None, slots_by_engine=None, slot_metadata=None,
                 anchor_setting="klu-1e-4", memory_limit="12g", cpuset="0-7",
                 enforce_swap_zero=True, verify_inputs=True, resume=False,
                 s3_prefix=None, ref_state_path=None,
                 calibrate_fn=None, run_container_fn=None, upload_fn=None):
        if exec_wrapper_path is None and not allow_unwrapped_dev:
            raise ValueError("--exec-wrapper is required for scored v0.2 runs (pass allow_unwrapped_dev=True for dev only)")
        self.m = manifest
        self.manifest_path = Path(manifest_path).resolve() if manifest_path else None
        self.root = Path(inputs_dir).resolve()
        self.out = Path(output_dir).resolve() / run_id
        self.out.mkdir(parents=True, exist_ok=True)
        self.run_id = run_id
        self.instance_id = instance_id
        self.instance_type = instance_type
        self.boot_id = boot_id or hr.read_boot_id()
        self.runtime = runtime
        self.exec_wrapper_path = Path(exec_wrapper_path).resolve() if exec_wrapper_path else None
        self.memory_limit = memory_limit
        self.cpuset = cpuset
        self.enforce_swap_zero = enforce_swap_zero
        self.verify_inputs = verify_inputs
        self.resume = resume
        self.s3_prefix = s3_prefix
        self.ref_state_path = Path(ref_state_path).resolve() if ref_state_path else None
        self.anchor_setting = anchor_setting
        self.manifest_sha256 = (
            fetch.sha256(self.manifest_path) if self.manifest_path and self.manifest_path.is_file()
            else hashlib.sha256(json.dumps(manifest, sort_keys=True).encode()).hexdigest()
        )
        now_wall = time.time()
        rem = budget_s if deadline_epoch is None else min(budget_s, deadline_epoch - now_wall)
        self.end = time.monotonic() + rem

        self.specs = {}
        self.dockerfile_sha256 = {}
        self.startup_overhead_s = {}
        for eng, spec in (specs or {}).items():
            img_digest = spec.image_digest
            if img_digest is None and run_container_fn is None:
                img_digest = hr.resolve_image_digest(runtime, spec.image_ref)
            self.specs[eng] = hr.AdapterSpec(
                engine_id=spec.engine_id, adapter_version=spec.adapter_version,
                license_engine=spec.license_engine, model_backend=spec.model_backend,
                supports_threads=spec.supports_threads, supports_pdks=spec.supports_pdks,
                directory=spec.directory, image_ref=spec.image_ref, image_digest=img_digest,
            )
            dfp = Path(spec.directory) / "Dockerfile"
            self.dockerfile_sha256[eng] = fetch.sha256(dfp) if dfp.is_file() else None

        self.slots_by_engine = {
            eng: list((slots_by_engine or DEFAULT_SLOTS_V02).get(eng, ["default"]))
            for eng in self.specs
        }
        for eng, sl in self.slots_by_engine.items():
            if len(sl) > 4:
                raise ValueError(f"{eng}: K=4 slot cap exceeded ({len(sl)})")
        self.slot_metadata = dict(slot_metadata or {})
        self.calibrate_fn = calibrate_fn
        self.run_container_fn = run_container_fn or hr.run_container_once
        self.upload_fn = upload_fn or _upload_s3

        self.baseline_calib = None
        self.step0_quarantined = {}      # (engine_id, slot, deck_id) -> reason
        self.engine_highz_failed = {}    # (engine_id, slot) -> reason
        self.refs = {}                   # deck_id -> (plot_a, ref_info)
        self.anchor_walls_8t = {}        # deck_id -> float
        self.admissions = {}             # deck_id -> SMOKE|TIMED_CORE|GATE_ONLY|INELIGIBLE
        self.disputed_decks = set()
        self.selections = {}             # engine_id -> selection dict
        self.stage1_status = {}          # (engine_id, slot, deck_id) -> status
        self.done_keys = {}              # resume_key_multi_engine(row) -> row
        self.rows = []
        self.page2_tmax_diag = []

        if self.resume:
            self._load_resume_state()

    def _state_path(self):
        return self.out / "v02_state.json"

    def _save_state(self, decks=None):
        data = {
            "run_id": self.run_id,
            "manifest_sha256": self.manifest_sha256,
            "instance_id": self.instance_id,
            "boot_id": self.boot_id,
            "admissions": self.admissions,
            "anchor_walls_8t": self.anchor_walls_8t,
            "disputed_decks": sorted(self.disputed_decks),
            "selections": self.selections,
            "stage1_status": {f"{e}|{s}|{d}": v for (e, s, d), v in self.stage1_status.items()},
            "step0_quarantined": {f"{e}|{s}|{d}": v for (e, s, d), v in self.step0_quarantined.items()},
            "engine_highz_failed": {f"{e}|{s}": v for (e, s), v in self.engine_highz_failed.items()},
            "slot_metadata": {f"{k[0]}:{k[1]}" if isinstance(k, tuple) else str(k): v for k, v in self.slot_metadata.items()},
            "page2_tmax_diag": self.page2_tmax_diag,
            "deck_cohorts": {d["id"]: d["cohort"] for d in decks} if decks else {},
        }
        p = self._state_path()
        tmp = p.with_suffix(".part")
        tmp.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n")
        tmp.replace(p)
        self.upload_fn(p, self.s3_prefix)

    def _load_resume_state(self):
        st_path = self._state_path()
        if st_path.is_file():
            data = json.loads(st_path.read_bytes())
            if data.get("run_id") != self.run_id or data.get("manifest_sha256") != self.manifest_sha256:
                raise ValueError("v02 resume state manifest/run_id mismatch")
            if data.get("instance_id") != self.instance_id or data.get("boot_id") != self.boot_id:
                raise ValueError("v02 resume requires matching instance_id and boot_id for in-place resume")
            self.admissions.update(data.get("admissions") or {})
            self.anchor_walls_8t.update(data.get("anchor_walls_8t") or {})
            self.disputed_decks.update(data.get("disputed_decks") or [])
            self.selections.update(data.get("selections") or {})
            for k, v in (data.get("stage1_status") or {}).items():
                e, s, d = k.split("|", 2)
                self.stage1_status[(e, s, d)] = v
            for k, v in (data.get("step0_quarantined") or {}).items():
                e, s, d = k.split("|", 2)
                self.step0_quarantined[(e, s, d)] = v
            for k, v in (data.get("engine_highz_failed") or {}).items():
                e, s = k.split("|", 1)
                self.engine_highz_failed[(e, s)] = v
            self.page2_tmax_diag.extend(data.get("page2_tmax_diag") or [])

        for path in sorted(self.out.glob("s*.json")):
            r = json.loads(path.read_bytes())
            if r.get("run_id") != self.run_id or r.get("manifest_sha256") != self.manifest_sha256:
                raise ValueError(f"stale row in resume dir: {path.name}")
            self.rows.append(r)
            rk = hr.resume_key_multi_engine(r) + (r.get("attempt", 1), r.get("role"))
            self.done_keys[rk] = r

    def remaining_s(self):
        return self.end - time.monotonic()

    def guard(self, needed_s, upload_margin_s=120):
        if self.remaining_s() < needed_s + upload_margin_s:
            raise V02Deadline(f"insufficient budget: need {needed_s + upload_margin_s}s, left {self.remaining_s():.1f}s")

    def _calib(self):
        if self.calibrate_fn is None:
            return None
        return self.calibrate_fn()

    def _engine_threads(self, eng):
        return min(8, max(self.specs[eng].supports_threads))

    def _invoke(self, eng, deck_text, *, setting="default", timeout_s=600,
                subcommand="sim", scale_m=None):
        """Invoke container with 1 automatic retry on transient INFRA_INVALID; raises V02InfraError if persistent."""
        spec = self.specs[eng]
        thr = self._engine_threads(eng)
        ov = self.startup_overhead_s.get(eng)
        last_res, last_plot, started = None, None, None
        for try_idx in (1, 2):
            started = datetime.now(timezone.utc).isoformat()
            with tempfile.TemporaryDirectory(dir=self.out) as tmp:
                dp = Path(tmp) / "deck.sp"
                dp.write_text(deck_text)
                res, plot = self.run_container_fn(
                    spec, dp, threads=thr, setting=setting, timeout_s=timeout_s,
                    pdk_dir=self.root, runtime=self.runtime, memory_limit=self.memory_limit,
                    work_parent=self.out, read_raw_fn=verify.read_raw,
                    enforce_swap_zero=self.enforce_swap_zero, cpuset=self.cpuset,
                    exec_wrapper_path=self.exec_wrapper_path, startup_overhead_s=ov,
                    subcommand=subcommand, scale_m=scale_m,
                )
            last_res, last_plot = res, plot
            if res.get("status") != "INFRA_INVALID":
                return res, plot, started
            if try_idx == 1:
                self.guard(timeout_s)
        raise V02InfraError(f"persistent INFRA_INVALID for {eng}/{setting}: {last_res.get('reason')}")

    def _emit_row(self, deck, eng, *, stage, role, setting, repeat, block, order,
                  res, status, reason, started_at=None, accuracy=None, pair_id=None,
                  timing_status=None, calib_probes=None, attempt=1, ref_info=None,
                  hard_flags=None, diag_warns=None, persist=True):
        spec = self.specs[eng]
        sim_name = "ngspice" if eng == ANCHOR_ENGINE else eng
        peak_b = res.get("peak_rss_bytes") if res else None
        probes_list = list(calib_probes or [])
        c_before = probes_list[0] if probes_list else None
        c_after = probes_list[-1] if probes_list else None
        row = {
            "schema_version": "bench.result/2",
            "run_id": self.run_id,
            "manifest_sha256": self.manifest_sha256,
            "deck_id": deck["id"],
            "deck_sha256": deck["hash"],
            "license": deck["spdx_license"],
            "cohort": deck["cohort"],
            "simulator": sim_name,
            "engine_id": eng,
            "adapter_version": spec.adapter_version,
            "image_digest": spec.image_digest,
            "version": spec.adapter_version,
            "binary_sha256": None,
            "dockerfile_sha256": self.dockerfile_sha256.get(eng),
            "osdi_sha256": None,
            "argv": [eng, "--setting", setting, "--threads", str(self._engine_threads(eng))],
            "solver": setting if eng == ANCHOR_ENGINE else eng,
            "campaign_mode": "V02_8VCPU_PAIRED",
            "pair_id": pair_id,
            "determinism_0ulp": None,
            "threads": self._engine_threads(eng),
            "stage": stage,
            "role": role,
            "setting": setting,
            "repeat": repeat,
            "block": block,
            "order": order,
            "attempt": attempt,
            "solve_s": None,
            "wall_s": res.get("wall_s") if res else None,
            "outer_wall_s": res.get("outer_wall_s") if res else None,
            "cpu_s": res.get("cpu_s") if res else None,
            "effective_cores": res.get("effective_cores") if res else None,
            "peak_rss_bytes": peak_b,
            "memory_peak_bytes": peak_b,
            "maxrss_bytes": peak_b,
            "steal_pct": res.get("steal_pct") if res else None,
            "exit_code": res.get("exit_code") if res else None,
            "timed_out": bool(res.get("timed_out", False)) if res else False,
            "exec_wrapper_used": self.exec_wrapper_path is not None,
            "status": status,
            "timing_status": timing_status,
            "reason": reason,
            "accuracy": accuracy or {},
            "reference": dict(ref_info or {}),
            "parity_status": "QUARANTINED" if status == "QUARANTINED_STEP0" else "PASS",
            "noise_flags": list(hard_flags or []),
            "diagnostic_warns": list(diag_warns or []),
            "calib_before": c_before,
            "calib_after": c_after,
            "calib_probes": probes_list,
            "started_at": started_at or datetime.now(timezone.utc).isoformat(),
            "instance": {
                "id": self.instance_id,
                "type": self.instance_type,
                "boot_id": self.boot_id,
                "baseline": self.baseline_calib,
            },
        }
        if sim_name == "ngspice":
            row["source_sha256"] = self.m.get("simulators", {}).get("ngspice-47", {}).get("sha256")
        if sim_name == "zams":
            # Keep 64-hex osdi pin when present in manifest
            osdi_inputs = self.m.get("simulators", {}).get("zams", {}).get("osdi", {}).get("inputs") or []
            row["osdi_sha256"] = osdi_inputs[0]["sha256"] if osdi_inputs else ("0" * 64)
        self.rows.append(row)
        rk = hr.resume_key_multi_engine(row) + (attempt, role)
        self.done_keys[rk] = row
        if persist:
            self._persist_row(row)
        return row

    def _persist_row(self, row):
        parts = [
            f"s{row['stage']}", row["deck_id"], row["engine_id"], row["setting"],
            row["role"], f"r{row['repeat']}", f"a{row['attempt']}", row.get("pair_id") or "nopair",
        ]
        safe = "-".join(str(p).replace("/", "_") for p in parts) + ".json"
        target = self.out / safe
        tmp = target.with_suffix(".part")
        tmp.write_text(json.dumps(row, allow_nan=False, sort_keys=True) + "\n")
        tmp.replace(target)
        self.upload_fn(target, self.s3_prefix)

    def _compute_anchor_resistor_fd_oracles(self, passives, pdk_mount="/pdk/sky130A"):
        """Compute signed DC central FD dI/dV (h=1 mV & 0.5 mV) on anchor for nonlinear resistors."""
        oracles = {}
        for fam, params in passives.items():
            if fam not in NONLINEAR_RES_FD_FAMILIES:
                continue
            pts = {}
            for tag, vb in (("p1", 1.001), ("m1", 0.999), ("p05", 1.0005), ("m05", 0.9995)):
                self.guard(60)
                res, plot, _ = self._invoke(
                    ANCHOR_ENGINE, _resistor_fd_dc_deck(fam, params, vb, pdk_mount),
                    setting="default", timeout_s=60, subcommand="op",
                )
                if res.get("status") is not None or not plot or "i(vx)" not in plot:
                    pts = None
                    break
                # Supply current i(vx) has opposite sign to resistor current -> negate for positive G
                pts[tag] = -float(plot["i(vx)"][0].real)
            oracles[fam] = pts
        return oracles

    def run_step0_per_engine(self, decks):
        """Per-(engine, slot) Step-0 parity + High-Z Charge-Hold Canary + signed DC central-FD dI/dV oracle."""
        pdk_mount = "/pdk/sky130A"
        passives = self.m.get("passives", {})
        benches = verify.parity_benches(passives)

        # 1. Anchor Step-0 measurements, High-Z Canary & signed DC central-FD resistor oracles
        self.guard(60)
        res_hz_a, plot_hz_a, _ = self._invoke(ANCHOR_ENGINE, v2.highz_charge_hold_deck(), setting="default", timeout_s=60)
        if res_hz_a.get("status") is not None or not plot_hz_a or v2.evaluate_highz_canary(plot_hz_a)["status"] != "PASS":
            raise RuntimeError("frozen anchor failed High-Z Charge-Hold Canary")

        anchor_meas = {}
        for key, txt in benches.items():
            self.guard(120)
            sub = "dc" if ".dc " in txt else ("op" if ".op\n" in txt else "ac")
            res, plot, _ = self._invoke(ANCHOR_ENGINE, txt.replace("$PDK_ROOT/$PDK", pdk_mount),
                                        setting="default", timeout_s=120, subcommand=sub)
            if res.get("status") is None and plot:
                anchor_meas[key] = verify.parity_values(key[1], plot)
        if len(anchor_meas) != len(benches):
            raise RuntimeError(f"anchor Step-0 incomplete: {len(anchor_meas)}/{len(benches)}")

        fd_oracles = self._compute_anchor_resistor_fd_oracles(passives, pdk_mount)

        # 2. Per-(engine, slot) High-Z Canary + Step-0 parity (EVERY candidate slot checked!)
        deck_families = {d["id"]: fetch.passive_families(d["text"]) for d in decks}
        mos_fams = set(verify.STEP0_PARITY["mos"])
        deck_mos = {
            d["id"]: {mf for mf in mos_fams if f"sky130_fd_pr__{mf}" in d["text"]}
            for d in decks
        }

        for eng in self.specs:
            if eng == ANCHOR_ENGINE:
                continue
            for slot in self.slots_by_engine[eng]:
                self.guard(60)
                res_hz, plot_hz, _ = self._invoke(eng, v2.highz_charge_hold_deck(), setting=slot, timeout_s=60)
                hz_ev = (
                    v2.evaluate_highz_canary(plot_hz)
                    if (res_hz.get("status") is None and plot_hz)
                    else {"status": "FAIL", "reason": res_hz.get("reason") or "no plot"}
                )
                if hz_ev["status"] != "PASS":
                    reason = f"High-Z Charge-Hold Canary failed ({slot}): {hz_ev.get('reason')}"
                    self.engine_highz_failed[(eng, slot)] = reason
                    for d in decks:
                        self.step0_quarantined[(eng, slot, d["id"])] = reason
                    continue

                cand_meas = {}
                cand_ac_signed_re = {}
                for key, txt in benches.items():
                    self.guard(120)
                    sub = "dc" if ".dc " in txt else ("op" if ".op\n" in txt else "ac")
                    # Non-transient Step-0 benches use 'default' for Zams (presets are transient-only),
                    # while Xyce MPI ranks (-np 1/4/8) run at the slot itself!
                    run_slot = "default" if (eng == "zams" and sub != "sim") else slot
                    res, plot, _ = self._invoke(eng, txt.replace("$PDK_ROOT/$PDK", pdk_mount),
                                                setting=run_slot, timeout_s=120, subcommand=sub)
                    if res.get("status") is None and plot:
                        try:
                            cand_meas[key] = verify.parity_values(key[1], plot)
                            if key[1] == "ac" and key[0] in fd_oracles and "i(vx)" in plot:
                                cand_ac_signed_re[key[0]] = -float(plot["i(vx)"][0].real)
                        except Exception:
                            pass

                # Standard parity for non-FD families + signed DC central-FD oracle for nonlinear resistors
                bad_fams = set(verify.evaluate_parity(anchor_meas, cand_meas, passives))
                for fam, pts in fd_oracles.items():
                    # Re-evaluate nonlinear resistor AC using signed DC central FD dI/dV oracle instead of buggy ngspice .ac
                    dc_ok = (fam, "dc") in cand_meas and (fam, "dc") in anchor_meas and verify._within(
                        abs(cand_meas[(fam, "dc")][0] - anchor_meas[(fam, "dc")][0]),
                        verify.STEP0_PARITY["resistance_relative"] * anchor_meas[(fam, "dc")][0],
                    )
                    if pts is not None and fam in cand_ac_signed_re:
                        fd_ev = v2.evaluate_resistor_fd_oracle(
                            pts["p1"], pts["m1"], pts["p05"], pts["m05"], cand_ac_signed_re[fam],
                        )
                        if dc_ok and fd_ev["status"] == "PASS":
                            bad_fams.discard(fam)
                        else:
                            bad_fams.add(fam)

                for d in decks:
                    used_mos = deck_mos[d["id"]] or mos_fams
                    bad_m = sorted(bad_fams & used_mos)
                    bad_p = sorted(bad_fams & deck_families[d["id"]])
                    if bad_m:
                        self.step0_quarantined[(eng, slot, d["id"])] = f"MOS Step-0 failed ({slot}): " + ", ".join(bad_m)
                    elif bad_p:
                        self.step0_quarantined[(eng, slot, d["id"])] = f"passive Step-0 failed ({slot}): " + ", ".join(bad_p)

    def run_references_and_admission(self, decks):
        """Stage-0 ngspice ref-a/ref-b + independent xyce/ohmic cross-check + 8T admission (with --ref-state reuse)."""
        if self.ref_state_path and self.ref_state_path.is_file():
            blob = json.loads(self.ref_state_path.read_bytes())
            if blob.get("manifest_sha256") != self.manifest_sha256:
                raise ValueError("--ref-state manifest_sha256 mismatch")
            self.admissions.update(blob.get("admissions") or {})
            self.anchor_walls_8t.update(blob.get("anchor_walls_8t") or {})
            self.disputed_decks.update(blob.get("disputed_decks") or [])
            for did, ref_entry in (blob.get("refs") or {}).items():
                self.refs[did] = (ref_entry["plot_a"], ref_entry["info"])
            return

        for d in decks:
            if d["id"] in self.refs or d["id"] in self.disputed_decks:
                continue
            opts = score_options_v02(d)
            sub = d["recipe"]["analysis"]
            scale_m = d["recipe"].get("scale_m")
            plots = {}
            for rmode in ("ref-a", "ref-b"):
                self.guard(REFERENCE_TIMEOUT_S)
                txt = build_deck_text_v02(d, self.root, ref_mode=rmode, include_scale_option=(scale_m is not None))
                res, plot, st_at = self._invoke(ANCHOR_ENGINE, txt, setting=rmode,
                                                timeout_s=REFERENCE_TIMEOUT_S, subcommand=sub)
                plots[rmode] = plot if res.get("status") is None else None
                if not plots[rmode]:
                    self._emit_row(
                        d, ANCHOR_ENGINE, stage=0, role="reference", setting=rmode,
                        repeat=0, block=0, order=0, res=res,
                        status=res.get("status") or "INCONCLUSIVE",
                        reason=f"reference unavailable ({rmode}): {res.get('reason') or 'missing plot'}",
                        started_at=st_at, ref_info={"status": "UNAVAILABLE"},
                    )

            if not plots["ref-a"] or not plots["ref-b"]:
                self.admissions[d["id"]] = "INELIGIBLE"
                continue

            # Independent multi-engine cross-check (ONLY xyce & ohmic; zams NEVER votes!)
            ind_refs = {}
            for voter in sorted(v2.INDEPENDENT_REF_VOTERS):
                v_slot = self.slots_by_engine.get(voter, ["default"])[0] if voter in self.specs else None
                if voter in self.specs and (voter, v_slot, d["id"]) not in self.step0_quarantined:
                    self.guard(REFERENCE_TIMEOUT_S)
                    txt_v = build_deck_text_v02(d, self.root, ref_mode="ref-a",
                                                include_scale_option=(scale_m is not None and voter != "xyce"))
                    res_v, plot_v, _ = self._invoke(voter, txt_v, setting=v_slot,
                                                    timeout_s=REFERENCE_TIMEOUT_S, subcommand=sub,
                                                    scale_m=scale_m if voter == "xyce" else None)
                    if res_v.get("status") is None and plot_v:
                        ind_refs[voter] = plot_v

            ref_info = v2.check_reference_v02(
                d["domain"], plots["ref-a"], plots["ref-b"],
                independent_refs=ind_refs or None, **opts,
            )
            if ref_info["status"] != "VALID":
                self.disputed_decks.add(d["id"])
                self.admissions[d["id"]] = "INELIGIBLE"
                self._emit_row(
                    d, ANCHOR_ENGINE, stage=0, role="reference", setting="ref-a",
                    repeat=0, block=0, order=0, res=None, status="DISPUTED",
                    reason=ref_info.get("reason") or "DISPUTED_REF", ref_info=ref_info,
                )
                continue

            # Anchor 8T admission at frozen anchor setting
            self.guard(1850)
            res_a, plot_a, st_a = self._invoke(ANCHOR_ENGINE, d["text"], setting=self.anchor_setting,
                                               timeout_s=1850, subcommand=sub)
            score_a = (
                v2.SCORERS_V02[d["domain"]](plots["ref-a"], plot_a, **opts)
                if (res_a.get("status") is None and plot_a) else {"status": "WRONG", "reason": res_a.get("reason")}
            )
            w8 = res_a.get("wall_s")
            if res_a.get("status") is not None or score_a["status"] != "PASS" or not (isinstance(w8, (int, float)) and w8 > 0):
                self.admissions[d["id"]] = "INELIGIBLE"
                self._emit_row(
                    d, ANCHOR_ENGINE, stage=1, role="stage1", setting=self.anchor_setting,
                    repeat=0, block=0, order=0, res=res_a, status=res_a.get("status") or score_a["status"],
                    reason=res_a.get("reason") or score_a.get("reason") or "anchor 8T admission failed",
                    started_at=st_a, accuracy=score_a, ref_info={**ref_info, "admission": "INELIGIBLE"},
                )
                continue

            adm = proto.admission_v02(w8)
            self.admissions[d["id"]] = adm
            self.anchor_walls_8t[d["id"]] = w8
            self.refs[d["id"]] = (plots["ref-a"], ref_info)
            self._emit_row(
                d, ANCHOR_ENGINE, stage=1, role="stage1", setting=self.anchor_setting,
                repeat=0, block=0, order=0, res=res_a, status="PASS", reason=None,
                started_at=st_a, accuracy=score_a, ref_info={**ref_info, "admission": adm},
            )

    def _run_and_score_once(self, deck, eng, setting, *, timeout_s, tmax_mult=1.0):
        scale_m = deck["recipe"].get("scale_m")
        txt = (
            build_deck_text_v02(deck, self.root, tmax_multiplier=tmax_mult,
                                include_scale_option=(scale_m is not None and eng != "xyce"))
            if (tmax_mult != 1.0 or (scale_m is not None and eng != "xyce")) else deck["text"]
        )
        res, plot, started_at = self._invoke(
            eng, txt, setting=setting, timeout_s=timeout_s,
            subcommand=deck["recipe"]["analysis"],
            scale_m=scale_m if eng == "xyce" else None,
        )
        status = res.get("status")
        reason = res.get("reason")
        acc = {}
        if status is None:
            ref_plot, _ = self.refs[deck["id"]]
            acc = v2.SCORERS_V02[deck["domain"]](ref_plot, plot, **score_options_v02(deck))
            status = acc["status"]
            reason = acc.get("reason")
        return res, status, reason, acc, started_at

    def _gate_with_confirmation(self, deck, eng, setting, *, stage, role, timeout_s, allow_confirm=True):
        """Run Gate with symmetric early-stop confirmation, persisting BOTH initial and confirmation rows."""
        self.guard(timeout_s)
        res, status, reason, acc, st_at = self._run_and_score_once(deck, eng, setting, timeout_s=timeout_s)
        row1 = self._emit_row(
            deck, eng, stage=stage, role=role, setting=setting, repeat=0, block=0, order=0,
            res=res, status=status, reason=reason, started_at=st_at, accuracy=acc, attempt=1,
            ref_info=self.refs[deck["id"]][1],
        )
        if allow_confirm and proto.should_confirm_failure(status, res.get("wall_s"), res.get("steal_pct") or 0.0):
            self.guard(timeout_s)
            res2, status2, reason2, acc2, st_at2 = self._run_and_score_once(deck, eng, setting, timeout_s=timeout_s)
            final_st = "FLAKY" if status2 == "PASS" else status2
            final_rsn = f"non-deterministic: {status} then PASS" if status2 == "PASS" else reason2
            row2 = self._emit_row(
                deck, eng, stage=stage, role=role, setting=setting, repeat=0, block=0, order=0,
                res=res2, status=final_st, reason=final_rsn, started_at=st_at2, accuracy=acc2, attempt=2,
                ref_info=self.refs[deck["id"]][1],
            )
            return row2
        return row1

    def qualify_stage1(self, decks):
        """Stage-1 K=4 selection strictly on Timed KNOWN 8-vCPU decks (resumable, zero overwrite)."""
        known_timed = [d for d in decks if d["cohort"] == "KNOWN" and self.admissions.get(d["id"]) == "TIMED_CORE"]
        known_ids = [d["id"] for d in known_timed]
        for eng in self.specs:
            if eng == ANCHOR_ENGINE:
                self.selections[eng] = {"qualified": True, "status": "ANCHOR", "setting": self.anchor_setting}
                continue
            if eng in self.selections:
                continue  # Already frozen before resume!
            slots = self.slots_by_engine[eng]
            stage1_rows = []
            for s in slots:
                for d in known_timed:
                    rk1 = (d["id"], eng, s, self._engine_threads(eng), 1, None, 0, 1, "stage1")
                    rk2 = (d["id"], eng, s, self._engine_threads(eng), 1, None, 0, 2, "stage1")
                    if rk2 in self.done_keys:
                        row = self.done_keys[rk2]
                        stage1_rows.extend([self.done_keys[rk1], row] if rk1 in self.done_keys else [row])
                        self.stage1_status[(eng, s, d["id"])] = row["status"]
                        continue
                    if rk1 in self.done_keys:
                        row = self.done_keys[rk1]
                        stage1_rows.append(row)
                        self.stage1_status[(eng, s, d["id"])] = row["status"]
                        continue
                    if (eng, s, d["id"]) in self.step0_quarantined:
                        row = self._emit_row(
                            d, eng, stage=1, role="stage1", setting=s, repeat=0, block=0, order=0,
                            res=None, status="QUARANTINED_STEP0", reason=self.step0_quarantined[(eng, s, d["id"])],
                            ref_info=self.refs[d["id"]][1],
                        )
                        stage1_rows.append(row)
                        self.stage1_status[(eng, s, d["id"])] = "QUARANTINED_STEP0"
                        continue
                    t_s = proto.timeouts_v02(self.anchor_walls_8t[d["id"]])["timeout_s"]
                    row = self._gate_with_confirmation(d, eng, s, stage=1, role="stage1", timeout_s=t_s)
                    # Collect both attempt 1 and attempt 2 if confirmation ran
                    if rk1 in self.done_keys and self.done_keys[rk1] is not row:
                        stage1_rows.append(self.done_keys[rk1])
                    stage1_rows.append(row)
                    self.stage1_status[(eng, s, d["id"])] = row["status"]
            self.selections[eng] = proto.select_global_config_v02(
                stage1_rows, known_ids, self.anchor_walls_8t, slots
            )
            self._save_state(decks)

    def run_paired_stage2(self, decks):
        """Stage-2 Single-Row AB/BA/BA/AB (n=4 + 1 warmup), UNSEEN Gate, COVERAGE_ONLY, 1x NOISY retry."""
        timed_decks = [d for d in decks if self.admissions.get(d["id"]) == "TIMED_CORE"]
        gate_only_decks = [d for d in decks if self.admissions.get(d["id"]) == "GATE_ONLY"]
        contestants = [e for e in self.specs if e != ANCHOR_ENGINE]

        for d in timed_decks:
            a8 = self.anchor_walls_8t[d["id"]]
            t_info = proto.timeouts_v02(a8, gate_only=False)
            t_s, guard_s = t_info["timeout_s"], t_info["block_guard_s"]

            for eng in contestants:
                sel = self.selections.get(eng, {})
                qualified = bool(sel.get("qualified"))
                chosen = sel["setting"] if qualified else self.slots_by_engine[eng][0]

                if (eng, chosen, d["id"]) in self.step0_quarantined:
                    rk_q = (d["id"], eng, chosen, self._engine_threads(eng), 2, None, 0, 1, "global_qualified" if qualified else "coverage_only")
                    if rk_q not in self.done_keys:
                        self._emit_row(
                            d, eng, stage=2, role="global_qualified" if qualified else "coverage_only",
                            setting=chosen, repeat=0, block=0, order=0, res=None,
                            status="QUARANTINED_STEP0", reason=self.step0_quarantined[(eng, chosen, d["id"])],
                            ref_info=self.refs[d["id"]][1],
                        )
                    continue

                # COVERAGE_ONLY engine (p_max < 2): run UNSEEN n=1 Gate ONLY (zero ABBA repeats)
                if not qualified:
                    if d["cohort"] == "UNSEEN":
                        rk_c = (d["id"], eng, chosen, self._engine_threads(eng), 2, None, 0, 1, "coverage_only")
                        if rk_c not in self.done_keys:
                            self._gate_with_confirmation(d, eng, chosen, stage=2, role="coverage_only", timeout_s=t_s)
                    continue

                # On KNOWN: NEVER resurrect a deck that failed Stage-1!
                if d["cohort"] == "KNOWN" and self.stage1_status.get((eng, chosen, d["id"])) != "PASS":
                    continue

                # Out-of-the-box default n=1 Gate on UNSEEN if default did not win selection
                def_slot = self.slots_by_engine[eng][0]
                if d["cohort"] == "UNSEEN" and chosen != def_slot and (eng, def_slot, d["id"]) not in self.step0_quarantined:
                    rk_def = (d["id"], eng, def_slot, self._engine_threads(eng), 1, None, 0, 1, "default_unseen_gate")
                    if rk_def not in self.done_keys:
                        self._gate_with_confirmation(d, eng, def_slot, stage=1, role="default_unseen_gate", timeout_s=t_s)

                # On UNSEEN: run 1-shot independent Gate BEFORE entering ABBA (preserves deterministic CRASH/WRONG!)
                if d["cohort"] == "UNSEEN":
                    rk_ug1 = (d["id"], eng, chosen, self._engine_threads(eng), 1, None, 0, 1, "stage1")
                    rk_ug2 = (d["id"], eng, chosen, self._engine_threads(eng), 1, None, 0, 2, "stage1")
                    if rk_ug2 in self.done_keys:
                        ug_row = self.done_keys[rk_ug2]
                    elif rk_ug1 in self.done_keys:
                        ug_row = self.done_keys[rk_ug1]
                    else:
                        ug_row = self._gate_with_confirmation(d, eng, chosen, stage=1, role="stage1", timeout_s=t_s)
                    if ug_row["status"] != "PASS":
                        continue

                # Up to 2 attempts (initial + at most 1 automatic full-block retry on HARD NOISY)
                for attempt in (1, 2):
                    sched = hr.pairwise_anchor_schedule(
                        d["id"], d["hash"], [eng], repeats=4,
                        run_id=f"{self.run_id}-a{attempt}", boot_id=self.boot_id, threads=8,
                    )[0]
                    pair_id = sched["pair_id"]
                    # Resume skip if attempt already completed cleanly
                    existing_cont = [
                        r for r in self.rows
                        if r["deck_id"] == d["id"] and r["engine_id"] == eng and r["stage"] == 2
                        and r.get("pair_id") == pair_id and r["repeat"] > 0
                    ]
                    if len(existing_cont) == 4 and all(r.get("timing_status") is not None for r in existing_cont):
                        if any(r["timing_status"] == "NOISY" for r in existing_cont) and attempt == 1:
                            continue
                        break

                    # guard_s already includes upload_margin_s=120 from timeouts_v02() -> pass upload_margin_s=0!
                    self.guard(guard_s, upload_margin_s=0)
                    probes = []
                    p0 = self._calib()
                    if p0 is not None:
                        probes.append(p0)

                    measured_anchor_rows = []
                    measured_cont_rows = []
                    aborted = False

                    for blk in sched["blocks"]:
                        rep = blk["repeat"]
                        for order_idx, run_eng in enumerate(blk["order"]):
                            run_setting = self.anchor_setting if run_eng == ANCHOR_ENGINE else chosen
                            res, st, rsn, acc, st_at = self._run_and_score_once(d, run_eng, run_setting, timeout_s=t_s)
                            if st != "PASS":
                                # Gate already passed -> any non-PASS (except TIMEOUT/RESOURCE_LIMIT) is FLAKY!
                                final_st = st if st in ("TIMEOUT", "RESOURCE_LIMIT") else "FLAKY"
                                self._emit_row(
                                    d, run_eng, stage=2, role="global_qualified", setting=run_setting,
                                    repeat=rep, block=blk["block"], order=order_idx, res=res,
                                    status=final_st, reason=rsn, started_at=st_at, accuracy=acc,
                                    pair_id=pair_id, timing_status="INVALID" if rep > 0 else None,
                                    calib_probes=probes, attempt=attempt, ref_info=self.refs[d["id"]][1],
                                )
                                aborted = True
                                break
                            # Persist EVERY completed run immediately so crash never loses completed runs!
                            row = self._emit_row(
                                d, run_eng, stage=2, role="global_qualified", setting=run_setting,
                                repeat=rep, block=blk["block"], order=order_idx, res=res,
                                status="PASS", reason=None, started_at=st_at, accuracy=acc,
                                pair_id=pair_id, timing_status="INVALID" if rep > 0 else None,
                                calib_probes=probes, attempt=attempt, ref_info=self.refs[d["id"]][1],
                            )
                            if rep > 0:
                                (measured_anchor_rows if run_eng == ANCHOR_ENGINE else measured_cont_rows).append(row)
                        p_after = self._calib()
                        if p_after is not None:
                            probes.append(p_after)
                        if aborted:
                            break

                    if aborted:
                        for r_part in (*measured_anchor_rows, *measured_cont_rows):
                            r_part["timing_status"] = "INVALID"
                            r_part["calib_probes"] = list(probes)
                            r_part["calib_after"] = probes[-1] if probes else None
                            self._persist_row(r_part)
                        break

                    # Evaluate block timing ONCE at block close (NEVER overwrites accuracy status; preserves None steal!)
                    a_walls = [r["wall_s"] for r in measured_anchor_rows]
                    c_walls = [r["wall_s"] for r in measured_cont_rows]
                    steals = [
                        None if (ra.get("steal_pct") is None or rc.get("steal_pct") is None)
                        else max(ra["steal_pct"], rc["steal_pct"])
                        for ra, rc in zip(measured_anchor_rows, measured_cont_rows)
                    ]
                    boots = [r["instance"]["boot_id"] for r in measured_cont_rows]
                    insts = [r["instance"]["id"] for r in measured_cont_rows]
                    ev = proto.evaluate_block_timing_v02(
                        a_walls, c_walls, steal_pcts=steals, boot_ids=boots, instance_ids=insts,
                        calib_probes=probes if self.baseline_calib is not None else None,
                        baseline_calib=self.baseline_calib,
                    )
                    for r_fin in (*measured_anchor_rows, *measured_cont_rows):
                        r_fin["timing_status"] = ev["timing_status"]
                        r_fin["noise_flags"] = ev["hard_flags"]
                        r_fin["diagnostic_warns"] = ev["diagnostic_warns"]
                        r_fin["calib_probes"] = list(probes)
                        r_fin["calib_after"] = probes[-1] if probes else None
                        self._persist_row(r_fin)

                    if ev["timing_status"] != "NOISY" or attempt == 2:
                        break

                # Page-2 M*TMAX unranked anchor diagnostic if winning slot relaxes TMAX
                meta = self.slot_metadata.get((eng, chosen)) or self.slot_metadata.get(f"{eng}:{chosen}") or {}
                mult = meta.get("tmax_relax_factor")
                if mult and mult > 1.0 and not any(
                    x["deck_id"] == d["id"] and x["triggered_by"] == f"{eng}:{chosen}" for x in self.page2_tmax_diag
                ):
                    self.guard(t_s)
                    res_m, st_m, rsn_m, _, _ = self._run_and_score_once(
                        d, ANCHOR_ENGINE, self.anchor_setting, timeout_s=t_s, tmax_mult=mult
                    )
                    self.page2_tmax_diag.append({
                        "deck_id": d["id"], "triggered_by": f"{eng}:{chosen}",
                        "tmax_multiplier": mult, "status": st_m, "wall_s": res_m.get("wall_s"), "reason": rsn_m,
                    })
                    self._save_state(decks)

        # Gate-only decks (600-1800s): run ONCE at frozen setting (or default for COVERAGE_ONLY), 0 repeats, run last
        for d in gate_only_decks:
            a8 = self.anchor_walls_8t[d["id"]]
            g_info = proto.timeouts_v02(a8, gate_only=True)
            t_gate, guard_gate = g_info["timeout_s"], g_info["block_guard_s"]
            for eng in contestants:
                sel = self.selections.get(eng, {})
                qualified = bool(sel.get("qualified"))
                chosen = sel["setting"] if qualified else self.slots_by_engine[eng][0]
                rk_g = (d["id"], eng, chosen, self._engine_threads(eng), 2, None, 0, 1, "gate_only")
                if rk_g in self.done_keys:
                    continue
                if (eng, chosen, d["id"]) in self.step0_quarantined:
                    self._emit_row(
                        d, eng, stage=2, role="gate_only", setting=chosen, repeat=0, block=0, order=0,
                        res=None, status="QUARANTINED_STEP0", reason=self.step0_quarantined[(eng, chosen, d["id"])],
                        ref_info=self.refs[d["id"]][1],
                    )
                    continue
                self.guard(guard_gate, upload_margin_s=0)
                res, st, rsn, acc, st_at = self._run_and_score_once(d, eng, chosen, timeout_s=t_gate)
                if st == "TIMEOUT":
                    rsn = f"TIMEOUT (limit {t_gate}s, {t_gate / a8:.1f}× anchor)"
                self._emit_row(
                    d, eng, stage=2, role="gate_only", setting=chosen, repeat=0, block=0, order=0,
                    res=res, status=st, reason=rsn, started_at=st_at, accuracy=acc,
                    ref_info=self.refs[d["id"]][1],
                )

    def run(self):
        if self.verify_inputs:
            fetch.verify_staged(self.m, self.root, require_osdi=False)
        if self.enforce_swap_zero:
            hr.assert_swap_zero()
        if self.calibrate_fn is not None:
            probes = [self.calibrate_fn() for _ in range(5)]
            self.baseline_calib = {
                k: statistics.median(p[k] for p in probes)
                for k in proto.CALIB_NUMERIC_METRICS if k in probes[0]
            }

        decks = []
        for group, label in fetch.GROUPS.items():
            for d in self.m["cohorts"].get(group, []):
                text = build_deck_text_v02(d, self.root)
                decks.append(dict(d, cohort=label, text=text, hash=hashlib.sha256(text.encode()).hexdigest()))

        self.run_step0_per_engine(decks)
        self._save_state(decks)
        self.run_references_and_admission(decks)
        self._save_state(decks)
        active = [d for d in decks if self.admissions.get(d["id"]) in ("TIMED_CORE", "GATE_ONLY")]
        self.qualify_stage1(active)
        self._save_state(decks)
        self.run_paired_stage2(active)
        self._save_state(decks)

        # Render Page-1 & Page-2 report + write complete.done marker
        state_data = json.loads(self._state_path().read_bytes())
        report_md = render_v02_report_from_rows(self.rows, state_data)
        rep_path = self.out / "report.md"
        rep_path.write_text(report_md)
        self.upload_fn(rep_path, self.s3_prefix)

        done_path = self.out / "complete.done"
        done_path.write_text(self.manifest_sha256 + "\n")
        self.upload_fn(done_path, self.s3_prefix)
        return self.rows
