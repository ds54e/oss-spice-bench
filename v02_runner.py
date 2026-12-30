"""v0.2 Multi-Engine 8-vCPU Campaign Runner (no handcuffs, hardened verify_v02, zero-trust containers).

Implements the locked 15-round v0.2 specification:
- Single 8-vCPU main track (NO 4T loop, NO mandatory 1T Stage-2 loop)
- Per-engine Step-0 quarantine: (engine_id, deck_id) -> QUARANTINED_STEP0 for MOS, passives & High-Z Canary
- ZERO ZAMS_REF_MISMATCH: independent multi-engine reference cross-check (xyce + ohmic ONLY; zams never votes)
- Symmetric K=4 global slot qualification on Timed KNOWN ONLY + symmetric early-stop confirmations
- Stage-2 Single-Row AB/BA/BA/AB (1 warmup + 4 measured) with append-only probes[] & 1x NOISY full-block retry
- Separate accuracy status vs track-level timing_status (OK | NOISY | INVALID); diagnostic-only calib_version: 2
- Gate-only decks (600-1800s) run once at frozen setting, count in coverage ONLY
- Page-1 full transparency scoreboard + Page-2 default n=1 / Stage-1 slots / Mx TMAX diagnostic
"""
# SPDX-License-Identifier: Apache-2.0
from datetime import datetime, timezone
import hashlib
import json
import math
from pathlib import Path
import statistics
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


class V02Deadline(Exception):
    """Watchdog margin reached before starting a block; spill whole block to fresh VM."""


def score_options_v02(deck):
    r = deck["recipe"]
    opts = dict(r["score"])
    if r["analysis"] != "sim":
        opts["dc"] = True
    else:
        opts["final_time_s"] = r["stop_s"]
        if deck["domain"] == "analog":
            opts["start_s"] = r["tmax_s"] if r.get("uic") else 0.0
        if r.get("supply_vectors"):
            opts["supply_vectors"] = list(r["supply_vectors"])
    return opts


def build_deck_text_v02(deck, root, *, tmax_multiplier=1.0, ref_mode=None, pdk_mount="/pdk/sky130A"):
    """Generate identical neutral SPICE netlist for all engines (never mutates topology or injects rshunt)."""
    r = deck["recipe"]
    asset = (root / (deck["id"] + ".sp")).read_text()
    stimulus = fetch.render_stimulus(deck, root, asset)
    vectors = list(r["score"]["vectors"])
    for sv in r.get("supply_vectors", ()):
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


class V02Runner:
    """Host-side v0.2 multi-engine 8-vCPU orchestrator."""

    def __init__(self, manifest, *, inputs_dir, output_dir, run_id, instance_id,
                 instance_type="c8a.2xlarge", boot_id=None, deadline_epoch=None,
                 budget_s=28800, runtime="podman", exec_wrapper_path=None,
                 specs=None, slots_by_engine=None, slot_metadata=None,
                 anchor_setting="klu-1e-4", memory_limit="12g", cpuset="0-7",
                 enforce_swap_zero=True, calibrate_fn=None, run_container_fn=None):
        self.m = manifest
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
        self.anchor_setting = anchor_setting
        self.manifest_sha256 = hashlib.sha256(
            json.dumps(manifest, sort_keys=True).encode()
        ).hexdigest()
        now_wall = time.time()
        rem = budget_s if deadline_epoch is None else min(budget_s, deadline_epoch - now_wall)
        self.end = time.monotonic() + rem

        self.specs = dict(specs or {})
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

        self.baseline_calib = None
        self.step0_quarantined = {}      # (engine_id, deck_id) -> reason
        self.engine_highz_failed = {}    # engine_id -> reason
        self.refs = {}                   # deck_id -> (plot_a, ref_info)
        self.anchor_walls_8t = {}        # deck_id -> float
        self.admissions = {}             # deck_id -> SMOKE|TIMED_CORE|GATE_ONLY|INELIGIBLE
        self.disputed_decks = set()
        self.selections = {}             # engine_id -> selection dict
        self.rows = []
        self.page2_tmax_diag = []

    def remaining_s(self):
        return self.end - time.monotonic()

    def guard(self, needed_s, upload_margin_s=120):
        if self.remaining_s() < needed_s + upload_margin_s:
            raise V02Deadline(f"insufficient budget: need {needed_s + upload_margin_s}s, left {self.remaining_s():.1f}s")

    def _calib(self):
        if self.calibrate_fn is None:
            return None
        return self.calibrate_fn()

    def _invoke(self, eng, deck_text, *, setting="default", timeout_s=600,
                subcommand="sim", scale_m=None):
        spec = self.specs[eng]
        with tempfile.TemporaryDirectory(dir=self.out) as tmp:
            dp = Path(tmp) / "deck.sp"
            dp.write_text(deck_text)
            res, plot = self.run_container_fn(
                spec, dp, threads=8, setting=setting, timeout_s=timeout_s,
                pdk_dir=self.root, runtime=self.runtime, memory_limit=self.memory_limit,
                work_parent=self.out, read_raw_fn=verify.read_raw,
                enforce_swap_zero=self.enforce_swap_zero, cpuset=self.cpuset,
                exec_wrapper_path=self.exec_wrapper_path,
                subcommand=subcommand, scale_m=scale_m,
            )
        return res, plot

    def _emit_row(self, deck, eng, *, stage, role, setting, repeat, block, order,
                  res, status, reason, accuracy=None, pair_id=None, timing_status=None,
                  calib_probes=None, attempt=1, ref_info=None, hard_flags=None, diag_warns=None):
        row = {
            "schema_version": "bench.result/2",
            "run_id": self.run_id,
            "manifest_sha256": self.manifest_sha256,
            "deck_id": deck["id"],
            "deck_sha256": deck["hash"],
            "license": deck["spdx_license"],
            "cohort": deck["cohort"],
            "simulator": "ngspice" if eng == ANCHOR_ENGINE else eng,
            "engine_id": eng,
            "adapter_version": self.specs[eng].adapter_version,
            "image_digest": self.specs[eng].image_digest,
            "campaign_mode": "V02_8VCPU_PAIRED",
            "pair_id": pair_id,
            "determinism_0ulp": None,
            "threads": 8,
            "stage": stage,
            "role": role,
            "setting": setting,
            "repeat": repeat,
            "block": block,
            "order": order,
            "attempt": attempt,
            "wall_s": res.get("wall_s") if res else None,
            "outer_wall_s": res.get("outer_wall_s") if res else None,
            "cpu_s": res.get("cpu_s") if res else None,
            "effective_cores": res.get("effective_cores") if res else None,
            "peak_rss_bytes": res.get("peak_rss_bytes") if res else None,
            "steal_pct": res.get("steal_pct") if res else None,
            "exit_code": res.get("exit_code") if res else None,
            "timed_out": bool(res.get("timed_out", False)) if res else False,
            "status": status,
            "timing_status": timing_status,
            "reason": reason,
            "accuracy": accuracy or {},
            "reference": dict(ref_info or {}),
            "parity_status": "QUARANTINED" if status == "QUARANTINED_STEP0" else "PASS",
            "noise_flags": list(hard_flags or []),
            "diagnostic_warns": list(diag_warns or []),
            "calib_probes": list(calib_probes or []),
            "started_at": datetime.now(timezone.utc).isoformat(),
            "instance": {
                "id": self.instance_id,
                "type": self.instance_type,
                "boot_id": self.boot_id,
                "baseline": self.baseline_calib,
            },
        }
        self.rows.append(row)
        return row

    def _persist_row(self, row):
        parts = [
            f"s{row['stage']}", row["deck_id"], row["engine_id"], row["setting"],
            f"r{row['repeat']}", f"a{row['attempt']}", row.get("pair_id") or "nopair",
        ]
        safe = "-".join(str(p).replace("/", "_") for p in parts) + ".json"
        target = self.out / safe
        tmp = target.with_suffix(".part")
        tmp.write_text(json.dumps(row, allow_nan=False, sort_keys=True) + "\n")
        tmp.replace(target)

    def run_step0_per_engine(self, decks):
        """Per-engine Step-0 parity + High-Z Charge-Hold Canary -> (engine, deck) QUARANTINED_STEP0."""
        pdk_mount = "/pdk/sky130A"
        passives = self.m.get("passives", {})
        benches = verify.parity_benches(passives)

        # 1. Anchor Step-0 measurements & High-Z Canary
        anchor_meas = {}
        res_hz_a, plot_hz_a = self._invoke(ANCHOR_ENGINE, v2.highz_charge_hold_deck(), setting="default", timeout_s=60)
        if res_hz_a.get("status") is not None or not plot_hz_a or v2.evaluate_highz_canary(plot_hz_a)["status"] != "PASS":
            raise RuntimeError("frozen anchor failed High-Z Charge-Hold Canary")

        for key, txt in benches.items():
            sub = "dc" if ".dc " in txt else ("op" if ".op\n" in txt else "ac")
            res, plot = self._invoke(ANCHOR_ENGINE, txt.replace("$PDK_ROOT/$PDK", pdk_mount),
                                     setting="default", timeout_s=120, subcommand=sub)
            if res.get("status") is None and plot:
                anchor_meas[key] = verify.parity_values(key[1], plot)
        if len(anchor_meas) != len(benches):
            raise RuntimeError(f"anchor Step-0 incomplete: {len(anchor_meas)}/{len(benches)}")

        # 2. Per-contestant Step-0 & High-Z Canary (NEVER aborts other engines!)
        deck_families = {d["id"]: fetch.passive_families(d["text"]) for d in decks}
        mos_fams = set(verify.STEP0_PARITY["mos"])

        for eng in self.specs:
            if eng == ANCHOR_ENGINE:
                continue
            res_hz, plot_hz = self._invoke(eng, v2.highz_charge_hold_deck(), setting="default", timeout_s=60)
            hz_ev = v2.evaluate_highz_canary(plot_hz) if (res_hz.get("status") is None and plot_hz) else {"status": "FAIL", "reason": res_hz.get("reason") or "no plot"}
            if hz_ev["status"] != "PASS":
                reason = f"High-Z Charge-Hold Canary failed: {hz_ev.get('reason')}"
                self.engine_highz_failed[eng] = reason
                for d in decks:
                    self.step0_quarantined[(eng, d["id"])] = reason
                continue

            cand_meas = {}
            for key, txt in benches.items():
                sub = "dc" if ".dc " in txt else ("op" if ".op\n" in txt else "ac")
                res, plot = self._invoke(eng, txt.replace("$PDK_ROOT/$PDK", pdk_mount),
                                         setting="default", timeout_s=120, subcommand=sub)
                if res.get("status") is None and plot:
                    try:
                        cand_meas[key] = verify.parity_values(key[1], plot)
                    except Exception:
                        pass
            bad_fams = set(verify.evaluate_parity(anchor_meas, cand_meas, passives))
            failed_mos = sorted(bad_fams & mos_fams)
            for d in decks:
                if failed_mos:
                    self.step0_quarantined[(eng, d["id"])] = "MOS Step-0 failed: " + ", ".join(failed_mos)
                else:
                    bad_p = sorted(bad_fams & deck_families[d["id"]])
                    if bad_p:
                        self.step0_quarantined[(eng, d["id"])] = "passive Step-0 failed: " + ", ".join(bad_p)

    def run_references_and_admission(self, decks):
        """Stage-0 ngspice ref-a/ref-b + independent xyce/ohmic cross-check + 8T admission."""
        for d in decks:
            opts = score_options_v02(d)
            sub = d["recipe"]["analysis"]
            plots = {}
            for rmode in ("ref-a", "ref-b"):
                self.guard(REFERENCE_TIMEOUT_S)
                txt = build_deck_text_v02(d, self.root, ref_mode=rmode)
                res, plot = self._invoke(ANCHOR_ENGINE, txt, setting="default",
                                         timeout_s=REFERENCE_TIMEOUT_S, subcommand=sub)
                plots[rmode] = plot if res.get("status") is None else None

            if not plots["ref-a"] or not plots["ref-b"]:
                self.disputed_decks.add(d["id"])
                self.admissions[d["id"]] = "INELIGIBLE"
                continue

            # Independent multi-engine cross-check (ONLY xyce & ohmic; zams NEVER votes!)
            ind_refs = {}
            for voter in sorted(v2.INDEPENDENT_REF_VOTERS):
                if voter in self.specs and (voter, d["id"]) not in self.step0_quarantined:
                    self.guard(REFERENCE_TIMEOUT_S)
                    txt_v = build_deck_text_v02(d, self.root, ref_mode="ref-a")
                    res_v, plot_v = self._invoke(voter, txt_v, setting="default",
                                                 timeout_s=REFERENCE_TIMEOUT_S, subcommand=sub)
                    if res_v.get("status") is None and plot_v:
                        ind_refs[voter] = plot_v

            ref_info = v2.check_reference_v02(
                d["domain"], plots["ref-a"], plots["ref-b"],
                independent_refs=ind_refs or None, **opts,
            )
            if ref_info["status"] != "VALID":
                self.disputed_decks.add(d["id"])
                self.admissions[d["id"]] = "INELIGIBLE"
                continue

            # Anchor 8T admission at frozen anchor setting
            self.guard(1800)
            res_a, plot_a = self._invoke(ANCHOR_ENGINE, d["text"], setting=self.anchor_setting,
                                         timeout_s=1850, subcommand=sub)
            score_a = v2.SCORERS_V02[d["domain"]](plots["ref-a"], plot_a, **opts) if (res_a.get("status") is None and plot_a) else {"status": "WRONG"}
            w8 = res_a.get("wall_s")
            if res_a.get("status") is not None or score_a["status"] != "PASS" or not (isinstance(w8, (int, float)) and w8 > 0):
                self.admissions[d["id"]] = "INELIGIBLE"
                continue

            adm = proto.admission_v02(w8)
            self.admissions[d["id"]] = adm
            self.anchor_walls_8t[d["id"]] = w8
            self.refs[d["id"]] = (plots["ref-a"], ref_info)

    def _run_and_score_once(self, deck, eng, setting, *, timeout_s, tmax_mult=1.0):
        txt = deck["text"] if tmax_mult == 1.0 else build_deck_text_v02(deck, self.root, tmax_multiplier=tmax_mult)
        res, plot = self._invoke(eng, txt, setting=setting, timeout_s=timeout_s,
                                 subcommand=deck["recipe"]["analysis"])
        status = res.get("status")
        reason = res.get("reason")
        acc = {}
        if status is None:
            ref_plot, _ = self.refs[deck["id"]]
            acc = v2.SCORERS_V02[deck["domain"]](ref_plot, plot, **score_options_v02(deck))
            status = acc["status"]
            reason = acc.get("reason")
        return res, status, reason, acc

    def _gate_with_confirmation(self, deck, eng, setting, *, timeout_s, allow_confirm=True):
        """Run one Gate evaluation with symmetric early-stop confirmation rule."""
        res, status, reason, acc = self._run_and_score_once(deck, eng, setting, timeout_s=timeout_s)
        if allow_confirm and proto.should_confirm_failure(status, res.get("wall_s"), res.get("steal_pct") or 0.0):
            self.guard(timeout_s)
            res2, status2, reason2, acc2 = self._run_and_score_once(deck, eng, setting, timeout_s=timeout_s)
            if status2 == "PASS":
                # Mismatch (CRASH/TIMEOUT -> PASS) is FLAKY and NEVER promoted to PASS!
                return res2, "FLAKY", f"non-deterministic: {status} then PASS", acc2
            return res2, status2, reason2, acc2
        return res, status, reason, acc

    def qualify_stage1(self, decks):
        """Stage-1 K=4 selection strictly on Timed KNOWN 8-vCPU decks."""
        known_timed = [d for d in decks if d["cohort"] == "KNOWN" and self.admissions.get(d["id"]) == "TIMED_CORE"]
        known_ids = [d["id"] for d in known_timed]
        for eng in self.specs:
            if eng == ANCHOR_ENGINE:
                self.selections[eng] = {"qualified": True, "status": "ANCHOR", "setting": self.anchor_setting}
                continue
            slots = self.slots_by_engine[eng]
            stage1_rows = []
            for s in slots:
                for d in known_timed:
                    if (eng, d["id"]) in self.step0_quarantined:
                        row = self._emit_row(
                            d, eng, stage=1, role="stage1", setting=s, repeat=0, block=0, order=0,
                            res=None, status="QUARANTINED_STEP0", reason=self.step0_quarantined[(eng, d["id"])],
                            ref_info=self.refs[d["id"]][1],
                        )
                        self._persist_row(row)
                        stage1_rows.append(row)
                        continue
                    t_s = proto.timeouts_v02(self.anchor_walls_8t[d["id"]])["timeout_s"]
                    self.guard(t_s)
                    res, st, rsn, acc = self._gate_with_confirmation(d, eng, s, timeout_s=t_s, allow_confirm=True)
                    row = self._emit_row(
                        d, eng, stage=1, role="stage1", setting=s, repeat=0, block=0, order=0,
                        res=res, status=st, reason=rsn, accuracy=acc, ref_info=self.refs[d["id"]][1],
                    )
                    self._persist_row(row)
                    stage1_rows.append(row)
            self.selections[eng] = proto.select_global_config_v02(
                stage1_rows, known_ids, self.anchor_walls_8t, slots
            )

    def run_paired_stage2(self, decks):
        """Stage-2 Single-Row AB/BA/BA/AB (n=4 + 1 warmup), append-only probes[], 1x NOISY retry."""
        timed_decks = [d for d in decks if self.admissions.get(d["id"]) == "TIMED_CORE"]
        gate_only_decks = [d for d in decks if self.admissions.get(d["id"]) == "GATE_ONLY"]
        contestants = [e for e in self.specs if e != ANCHOR_ENGINE]

        for d in timed_decks:
            a8 = self.anchor_walls_8t[d["id"]]
            t_info = proto.timeouts_v02(a8, gate_only=False)
            t_s, guard_s = t_info["timeout_s"], t_info["block_guard_s"]

            for eng in contestants:
                sel = self.selections.get(eng, {})
                if not sel.get("qualified"):
                    continue
                chosen = sel["setting"]
                if (eng, d["id"]) in self.step0_quarantined:
                    row = self._emit_row(
                        d, eng, stage=2, role="global_qualified", setting=chosen, repeat=0, block=0, order=0,
                        res=None, status="QUARANTINED_STEP0", reason=self.step0_quarantined[(eng, d["id"])],
                        ref_info=self.refs[d["id"]][1],
                    )
                    self._persist_row(row)
                    continue

                # Out-of-the-box default n=1 Gate on UNSEEN if default did not win selection
                if d["cohort"] == "UNSEEN" and chosen != self.slots_by_engine[eng][0]:
                    def_slot = self.slots_by_engine[eng][0]
                    self.guard(t_s)
                    res_d, st_d, rsn_d, acc_d = self._gate_with_confirmation(d, eng, def_slot, timeout_s=t_s)
                    row_d = self._emit_row(
                        d, eng, stage=1, role="default_unseen_gate", setting=def_slot, repeat=0, block=0, order=0,
                        res=res_d, status=st_d, reason=rsn_d, accuracy=acc_d, ref_info=self.refs[d["id"]][1],
                    )
                    self._persist_row(row_d)

                # Up to 2 attempts (initial + at most 1 automatic full-block retry on HARD NOISY)
                for attempt in (1, 2):
                    self.guard(guard_s)
                    sched = hr.pairwise_anchor_schedule(
                        d["id"], d["hash"], [eng], repeats=4,
                        run_id=f"{self.run_id}-a{attempt}", boot_id=self.boot_id, threads=8,
                    )[0]
                    pair_id = sched["pair_id"]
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
                            res, st, rsn, acc = self._run_and_score_once(d, run_eng, run_setting, timeout_s=t_s)
                            if st != "PASS":
                                final_st = st if st in ("TIMEOUT", "RESOURCE_LIMIT", "INFRA_INVALID", "WRONG") else "FLAKY"
                                if rep > 0 and final_st == "WRONG":
                                    final_st = "FLAKY"
                                row = self._emit_row(
                                    d, run_eng, stage=2, role="global_qualified", setting=run_setting,
                                    repeat=rep, block=blk["block"], order=order_idx, res=res,
                                    status=final_st, reason=rsn, accuracy=acc, pair_id=pair_id,
                                    timing_status="INVALID" if rep > 0 else None,
                                    calib_probes=probes, attempt=attempt, ref_info=self.refs[d["id"]][1],
                                )
                                self._persist_row(row)
                                aborted = True
                                break
                            row = self._emit_row(
                                d, run_eng, stage=2, role="global_qualified", setting=run_setting,
                                repeat=rep, block=blk["block"], order=order_idx, res=res,
                                status="PASS", reason=None, accuracy=acc, pair_id=pair_id,
                                timing_status=None, calib_probes=probes, attempt=attempt,
                                ref_info=self.refs[d["id"]][1],
                            )
                            if rep == 0:
                                self._persist_row(row)
                            elif run_eng == ANCHOR_ENGINE:
                                measured_anchor_rows.append(row)
                            else:
                                measured_cont_rows.append(row)
                        p_after = self._calib()
                        if p_after is not None:
                            probes.append(p_after)
                        if aborted:
                            break

                    if aborted:
                        # Mark any already-collected measured rows INVALID (no partial medians!)
                        for r_part in (*measured_anchor_rows, *measured_cont_rows):
                            r_part["timing_status"] = "INVALID"
                            r_part["calib_probes"] = list(probes)
                            self._persist_row(r_part)
                        break

                    # Evaluate block timing ONCE at block close (NEVER overwrites accuracy status!)
                    a_walls = [r["wall_s"] for r in measured_anchor_rows]
                    c_walls = [r["wall_s"] for r in measured_cont_rows]
                    steals = [
                        max(ra.get("steal_pct") or 0.0, rc.get("steal_pct") or 0.0)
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
                        self._persist_row(r_fin)

                    if ev["timing_status"] != "NOISY" or attempt == 2:
                        break

                # Page-2 M*TMAX unranked anchor diagnostic if winning slot relaxes TMAX
                meta = self.slot_metadata.get((eng, chosen), {})
                mult = meta.get("tmax_relax_factor")
                if mult and mult > 1.0:
                    self.guard(t_s)
                    res_m, st_m, rsn_m, _ = self._run_and_score_once(
                        d, ANCHOR_ENGINE, self.anchor_setting, timeout_s=t_s, tmax_mult=mult
                    )
                    self.page2_tmax_diag.append({
                        "deck_id": d["id"], "triggered_by": f"{eng}:{chosen}",
                        "tmax_multiplier": mult, "status": st_m, "wall_s": res_m.get("wall_s"), "reason": rsn_m,
                    })

        # Gate-only decks (600-1800s): run ONCE at frozen setting, 0 repeats, run last
        for d in gate_only_decks:
            a8 = self.anchor_walls_8t[d["id"]]
            g_info = proto.timeouts_v02(a8, gate_only=True)
            t_gate, guard_gate = g_info["timeout_s"], g_info["block_guard_s"]
            for eng in contestants:
                sel = self.selections.get(eng, {})
                if not sel.get("qualified"):
                    continue
                chosen = sel["setting"]
                if (eng, d["id"]) in self.step0_quarantined:
                    row = self._emit_row(
                        d, eng, stage=2, role="gate_only", setting=chosen, repeat=0, block=0, order=0,
                        res=None, status="QUARANTINED_STEP0", reason=self.step0_quarantined[(eng, d["id"])],
                        ref_info=self.refs[d["id"]][1],
                    )
                    self._persist_row(row)
                    continue
                self.guard(guard_gate)
                res, st, rsn, acc = self._run_and_score_once(d, eng, chosen, timeout_s=t_gate)
                if st == "TIMEOUT":
                    rsn = f"TIMEOUT (>4× anchor, limit {t_gate}s)"
                row = self._emit_row(
                    d, eng, stage=2, role="gate_only", setting=chosen, repeat=0, block=0, order=0,
                    res=res, status=st, reason=rsn, accuracy=acc, ref_info=self.refs[d["id"]][1],
                )
                self._persist_row(row)

    def run(self):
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
        self.run_references_and_admission(decks)
        active = [d for d in decks if self.admissions.get(d["id"]) in ("TIMED_CORE", "GATE_ONLY")]
        self.qualify_stage1(active)
        self.run_paired_stage2(active)
        return self.rows
