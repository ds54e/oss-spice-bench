# SPDX-License-Identifier: Apache-2.0
"""osb/3 VM-side execution engine (reuses host_runner.run_container_once + verify_v02 waveform math).

Supports:
  --mode ref  : Generate canonical multi-oracle ref_state_v03.json.gz + ngspice-47 1-shot DEFAULT
                on m8a.2xlarge (Zero Zams, bidirectional pairwise q <= 0.20 verified fail-closed!).
  --mode pair : Run High-Z Canary + 1-shot DEFAULT + ABBA (1w+4m) RECOMMENDED vs ngspice-47 anchor,
                scoring every waveform against ALL agreeing non-self oracles (worst-case q_{e,d}).
"""
from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import tomllib
import urllib.request
from pathlib import Path
from typing import Any

_REPO_ROOT = Path(__file__).resolve().parent.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

import fetch
import host_runner as hr
import verify
import verify_v02 as v2
import v02_runner as v2r

from . import ORACLE_AGREE_MAX_FRACTION, OSB_PROTOCOL_ID, OSB_SCHEMA_VERSION
from .audit import validate_manifest_basic, verify_manifest_matches_locked_evidence
from .build import build_engine_image
from .cache import assert_cache_allowed, ensure_engine_image
from .run import run_pair_deck_block, write_pair_evidence
from .schema import canonical_json, require, sha256_canonical, strict_json_loads
from .verify import extract_max_q_fraction, score_against_all_oracles

M8A_MEMORY_LIMIT = "24g"
M8A_ENV_ID = "aws-m8a.2xlarge-zen5-gcc14-rust1.101.0-ubuntu24.04"
ANCHOR_ENGINE = "ngspice-47"
ACCREDITED_ORACLE_ALLOWLIST = frozenset({"ngspice-47", "xyce", "ohmic"})
_CONFLICTING_RELTOL_RE = re.compile(r"(?im)^\s*\.option(?:s)?\b[^\n]*\breltol\s*=")


def _engine_threads(engine_id: str, setting: str) -> int:
    """Explicit thread budget: Xyce default/np1 ALWAYS serial (1), never accidental mpirun -np 8."""
    s = (setting or "default").strip().lower()
    if engine_id == "xyce" and (s == "default" or "np1" in s):
        return 1
    return 8


def _extract_setting(flags: list[str]) -> str:
    for i, tok in enumerate(flags):
        if tok == "--setting" and i + 1 < len(flags):
            return flags[i + 1]
    return "default"


def _score_v02_dispatch(domain: str, ref_plot: dict, act_plot: dict, opts: dict) -> dict:
    if domain == "analog":
        return v2.score_analog_v02(
            ref_plot, act_plot, opts["vectors"],
            final_time_s=opts["final_time_s"],
            start_s=opts.get("start_s", 0.0),
            supply_vectors=opts.get("supply_vectors") or (),
        )
    if domain == "switching":
        return v2.score_switching_v02(
            ref_plot, act_plot, opts["vectors"],
            tclk_s=opts["tclk_s"],
            sample_times=opts["sample_times"],
            start_s=opts.get("start_s", 0.0),
            final_time_s=opts["final_time_s"],
            supply_vectors=opts.get("supply_vectors") or (),
        )
    if domain == "oscillator":
        return v2.score_oscillator_v02(
            ref_plot, act_plot, opts["vectors"],
            settle_time_s=opts.get("settle_time_s", 0.0),
            final_time_s=opts["final_time_s"],
            supply_vectors=opts.get("supply_vectors") or (),
        )
    raise ValueError(f"unsupported domain {domain!r}")


def _map_container_status(row: dict[str, Any], plot: Any) -> str:
    """Exhaustively map host_runner.run_container_once (row, plot) to osb/3 status."""
    st = row.get("status")
    if st is None:
        return "OK" if plot is not None else "INFRA_ERROR"
    if row.get("oom_killed") or st == "RESOURCE_LIMIT":
        return "OOM"
    if st == "TIMEOUT":
        return "TIMEOUT"
    if st == "INFRA_INVALID":
        return "INFRA_ERROR"
    if st == "WRONG":
        return "WRONG_ANSWER"
    return "CRASH"


def _run_once(
    spec: hr.AdapterSpec,
    deck_path: Path,
    *,
    threads: int,
    setting: str,
    timeout_s: int,
    pdk_dir: Path,
    runtime: str,
    enforce_swap_zero: bool,
    exec_wrapper: Path | None,
    work_parent: Path | None = None,
    scale_m: float | None = None,
    archive_zst_path: Path | None = None,
) -> tuple[dict[str, Any], dict[str, Any] | None, str]:
    row, plot = hr.run_container_once(
        spec,
        deck_path,
        threads=threads,
        setting=setting,
        timeout_s=timeout_s,
        pdk_dir=pdk_dir,
        runtime=runtime,
        memory_limit=M8A_MEMORY_LIMIT,
        read_raw_fn=verify.read_raw,
        enforce_swap_zero=enforce_swap_zero,
        exec_wrapper_path=exec_wrapper,
        work_parent=work_parent,
        scale_m=scale_m,
        archive_zst_path=archive_zst_path,
    )
    mapped = _map_container_status(row, plot)
    return row, plot, mapped


def _download_bytes(url: str) -> bytes:
    if url.startswith("file://"):
        return Path(url[len("file://"):]).read_bytes()
    req = urllib.request.Request(url, headers={"User-Agent": "osb3-fetch"})
    return urllib.request.urlopen(req, timeout=60).read()


def fetch_suite_inputs(manifest: dict[str, Any], inputs_dir: Path) -> Path:
    """Download & SHA-256 verify PDK archives + all admitted deck assets and extra_includes."""
    inputs_dir.mkdir(parents=True, exist_ok=True)
    pdk_cfg = manifest.get("pdk")
    if pdk_cfg and pdk_cfg.get("archives"):
        pdk_root = inputs_dir / "pdk"
        lib_check = pdk_root / "sky130A" / "libs.tech" / "ngspice" / "sky130.lib.spice"
        if not lib_check.is_file():
            pdk_root.mkdir(parents=True, exist_ok=True)
            for arch in pdk_cfg["archives"]:
                tgz = inputs_dir / arch["name"]
                if not tgz.is_file():
                    tgz.write_bytes(_download_bytes(arch["url"]))
                got = hashlib.sha256(tgz.read_bytes()).hexdigest()
                require(got == arch["sha256"], f"PDK archive SHA mismatch: {arch['name']}")
                subprocess.run(["tar", "--zstd", "-xf", str(tgz), "-C", str(pdk_root)], check=True)
            require(lib_check.is_file(), "SKY130A sky130.lib.spice missing after unpack")
        pdk_dir = pdk_root / "sky130A"
    else:
        pdk_dir = inputs_dir / "pdk_empty"
        pdk_dir.mkdir(parents=True, exist_ok=True)

    assets_dir = inputs_dir / "assets"
    assets_dir.mkdir(parents=True, exist_ok=True)
    for d in manifest["decks"]:
        ap = assets_dir / f"{d['id']}.sp"
        if not ap.is_file():
            ap.write_bytes(_download_bytes(d["url"]))
        got = hashlib.sha256(ap.read_bytes()).hexdigest()
        require(got == d["deck_sha256"], f"deck SHA mismatch for {d['id']}: {got} != {d['deck_sha256']}")

        for extra in d.get("extra_includes") or []:
            ep = assets_dir / extra["name"]
            if not ep.is_file():
                ep.write_bytes(_download_bytes(extra["url"]))
            egot = hashlib.sha256(ep.read_bytes()).hexdigest()
            require(egot == extra["sha256"],
                    f"extra_include SHA mismatch for {d['id']}/{extra['name']}: {egot} != {extra['sha256']}")
    return pdk_dir


def render_deck_text(
    deck: dict[str, Any],
    assets_dir: Path,
    *,
    engine_id: str,
    pdk_mount: str = "/pdk",
    ref_oracle: str | None = None,
    tmax_div: float = 1.0,
) -> str:
    """Render deterministic SPICE netlist with extra_includes, scale_m, MC=0, and clean oracle options."""
    r = deck["recipe"]
    ap = assets_dir / f"{deck['id']}.sp"
    asset_txt = ap.read_text(encoding="utf-8", errors="replace")
    stim = fetch.render_stimulus(deck, assets_dir, asset_txt)

    if ref_oracle == "ohmic":
        require(
            not _CONFLICTING_RELTOL_RE.search(stim),
            f"{deck['id']}: raw deck contains conflicting .option reltol before ohmic ref injection",
        )

    vectors = list(r["score"]["vectors"])
    for sv in v2r._supply_vectors(deck):
        if sv not in vectors:
            vectors.append(sv)

    lines = [f"* osb/3 {deck['id']}"]
    if deck.get("uses_pdk", True):
        lines.append(f'.lib "{pdk_mount}/libs.tech/ngspice/sky130.lib.spice" tt')
    lines.append(".param mc_mm_switch=0 mc_pr_switch=0")
    lines.append(f".temp {deck.get('temperature_c', 27)}")
    lines.append(stim)
    lines.append(".save " + " ".join(vectors))

    # Non-Xyce engines read .option scale=<scale_m>; Xyce receives scale_m via host_runner/adapter CLI.
    if r.get("scale_m") is not None and engine_id != "xyce":
        lines.append(f".option scale={r['scale_m']}")

    # Only Ohmic receives deck-injected ref tolerances (ngspice uses ref-a, xyce uses reltol-3e-5).
    if ref_oracle == "ohmic":
        lines.append(".option method=gear reltol=3e-5")

    tmax = r["tmax_s"] / tmax_div
    stop = r["stop_s"]
    uic = " uic" if r.get("uic") else ""
    lines.append(f".tran {tmax:.6g} {stop:.6g} 0 {tmax:.6g}{uic}")
    lines.append(".end")

    text = "\n".join(lines) + "\n"
    fetch.check_mc(text)
    return text.replace("$PDK_ROOT/$PDK", pdk_mount)


def run_highz_canary(
    spec: hr.AdapterSpec,
    *,
    pdk_dir: Path,
    runtime: str,
    exec_wrapper: Path | None,
    setting: str,
    threads: int,
    enforce_swap_zero: bool,
    work_parent: Path | None = None,
) -> dict[str, Any]:
    """Run canonical verify_v02 High-Z Charge-Hold Canary with exact profile (threads, setting)."""
    with tempfile.TemporaryDirectory(dir=work_parent) as tmp:
        dp = Path(tmp) / "canary.sp"
        dp.write_text(v2.highz_charge_hold_deck(), encoding="utf-8")
        row, plot, st = _run_once(
            spec, dp, threads=threads, setting=setting, timeout_s=60,
            pdk_dir=pdk_dir, runtime=runtime, enforce_swap_zero=enforce_swap_zero,
            exec_wrapper=exec_wrapper, work_parent=work_parent,
        )
        if st != "OK" or plot is None:
            return {
                "status": "FAIL",
                "container_status": st,
                "setting": setting,
                "threads": threads,
                "v_end_v": None,
                "droop_v": None,
                "limit_v": v2.ACCURACY_GATES_V02["highz_canary"]["max_droop_v"],
                "reason": row.get("reason") or f"canary container status {st}",
            }
        ev = v2.evaluate_highz_canary(plot)
        return {**ev, "container_status": st, "setting": setting, "threads": threads}


def _read_ec2_instance_id() -> str | None:
    p = Path("/var/lib/cloud/data/instance-id")
    if p.is_file():
        val = p.read_text(encoding="utf-8", errors="replace").strip()
        if val:
            return val
    return None


def _run_host_calib(quick: bool = False) -> dict[str, Any] | None:
    calib_bin = Path("/usr/local/bin/calib")
    if not calib_bin.is_file():
        return None
    cmd = [str(calib_bin)] + (["--quick"] if quick else [])
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=60, check=True)
        return strict_json_loads(proc.stdout.strip())
    except Exception as exc:
        return {"error": str(exc)}


def _file_sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _verify_ref_pairwise_agreement(
    deck: dict[str, Any],
    plots_by_oracle: dict[str, dict[str, Any]],
    agreeing: list[str],
    score_opts: dict[str, Any],
) -> dict[str, float]:
    """Fail-closed bidirectional pairwise cross-check: BOTH (a->b) and (b->a) PASS & max <= 0.20."""
    require(len(agreeing) >= 2, f"{deck['id']}: ref mode requires >= 2 agreeing non-Zams oracles")
    pair_max: dict[str, float] = {}
    ordered = sorted(agreeing)
    for i, a in enumerate(ordered):
        for b in ordered[i + 1:]:
            v_ab = _score_v02_dispatch(deck["domain"], plots_by_oracle[a], plots_by_oracle[b], score_opts)
            v_ba = _score_v02_dispatch(deck["domain"], plots_by_oracle[b], plots_by_oracle[a], score_opts)
            q_ab = extract_max_q_fraction(v_ab)
            q_ba = extract_max_q_fraction(v_ba)
            require(
                v_ab.get("status") == "PASS" and v_ba.get("status") == "PASS",
                f"REF pairwise disagreement on {deck['id']} ({a} vs {b}): ab={v_ab.get('status')} ba={v_ba.get('status')}",
            )
            require(
                q_ab is not None and q_ba is not None,
                f"REF pairwise missing finite gate metric on {deck['id']} ({a} vs {b}): q_ab={q_ab}, q_ba={q_ba}",
            )
            q_worst = max(q_ab, q_ba)
            require(
                q_worst <= ORACLE_AGREE_MAX_FRACTION,
                f"REF pairwise q={q_worst:.4f} > {ORACLE_AGREE_MAX_FRACTION} on {deck['id']} ({a} vs {b})",
            )
            pair_max[f"{a}|{b}"] = q_worst
    return pair_max


def run_ref_mode(args, manifest: dict[str, Any], repo_root: Path) -> None:
    """Build accredited non-Zams oracles, verify bidirectional agreement, and save ref_state_v03.json.gz."""
    oracles = sorted(manifest["accredited_oracles"])
    require("zams" not in {o.lower() for o in oracles}, "Zams strictly forbidden in ref mode")
    for oid in oracles:
        require(oid in ACCREDITED_ORACLE_ALLOWLIST, f"unaccredited oracle {oid!r} rejected before build")
    for d in manifest["decks"]:
        for oid in d["agreeing_oracles"]:
            require(oid in oracles and oid in ACCREDITED_ORACLE_ALLOWLIST,
                    f"deck {d['id']} lists unaccredited/disallowed oracle {oid!r}")

    pdk_dir = fetch_suite_inputs(manifest, args.inputs_dir)
    assets_dir = args.inputs_dir / "assets"
    work_parent = args.work_parent

    specs: dict[str, hr.AdapterSpec] = {}
    cfgs: dict[str, dict[str, Any]] = {}
    provenance: dict[str, Any] = {}
    cache_mode = getattr(args, "cache_mode", "off")
    cache_root = getattr(args, "cache_root", None)
    assert_cache_allowed(manifest.get("suite_id"), cache_mode)
    leases = []
    try:
        for oid in oracles:
            adir = repo_root / "simulators" / oid
            cfg = tomllib.loads((adir / "adapter.toml").read_text(encoding="utf-8"))
            b = (
                build_engine_image(adir, cfg, runtime=args.runtime)
                if cache_mode == "off"
                else ensure_engine_image(
                    adir, cfg, environment_id=M8A_ENV_ID, suite_id=manifest.get("suite_id"),
                    runtime=args.runtime, cache_mode=cache_mode, cache_root=cache_root,
                )
            )
            if b.get("lease") is not None:
                leases.append(b["lease"])
            require(b["status"] == "BUILT", f"failed building oracle {oid}: {b.get('status')} {b.get('error')}")
            cfgs[oid] = cfg
            provenance[oid] = b["provenance"]
            specs[oid] = hr.load_adapter(
                adir,
                image_ref=b["image_tag"],
                image_digest=b["provenance"].get("image_id"),
            )
        _run_ref_mode_body(args, manifest, pdk_dir, assets_dir, work_parent, specs, cfgs, provenance)
    finally:
        for lease in leases:
            lease.release()


def _run_ref_mode_body(args, manifest, pdk_dir, assets_dir, work_parent, specs, cfgs, provenance) -> None:

    # Anchor High-Z Canary (default & core_recommended) with actual profile threads & settings
    anchor_rec_setting = _extract_setting(cfgs[ANCHOR_ENGINE]["profiles"]["core_recommended"]["flags"])
    anchor_canary = {
        "default": run_highz_canary(
            specs[ANCHOR_ENGINE], pdk_dir=pdk_dir, runtime=args.runtime,
            exec_wrapper=args.exec_wrapper, setting="default",
            threads=_engine_threads(ANCHOR_ENGINE, "default"),
            enforce_swap_zero=args.enforce_swap_zero, work_parent=work_parent,
        ),
        "recommended": run_highz_canary(
            specs[ANCHOR_ENGINE], pdk_dir=pdk_dir, runtime=args.runtime,
            exec_wrapper=args.exec_wrapper, setting=anchor_rec_setting,
            threads=_engine_threads(ANCHOR_ENGINE, anchor_rec_setting),
            enforce_swap_zero=args.enforce_swap_zero, work_parent=work_parent,
        ),
    }

    refs: dict[str, dict[str, Any]] = {}
    pairwise_verified: dict[str, dict[str, float]] = {}
    anchor_default_rows: list[dict[str, Any]] = []

    for d in manifest["decks"]:
        cid = d["id"]
        agreeing = list(d["agreeing_oracles"])
        score_opts = v2r.score_options_v02(d)
        scale_m = d["recipe"].get("scale_m")
        refs[cid] = {}
        plots_by_oracle: dict[str, dict[str, Any]] = {}

        for oid in agreeing:
            with tempfile.TemporaryDirectory(dir=work_parent) as tmp:
                dp = Path(tmp) / f"{cid}.sp"
                dp.write_text(
                    render_deck_text(d, assets_dir, engine_id=oid, ref_oracle=oid, tmax_div=2.0),
                    encoding="utf-8",
                )
                if oid == "ngspice-47":
                    setting, thr = "ref-a", 8
                elif oid == "xyce":
                    setting, thr = "reltol-3e-5", 1
                else:
                    setting, thr = "default", 8
                row, plot, st = _run_once(
                    specs[oid], dp, threads=thr, setting=setting, timeout_s=args.timeout_s,
                    pdk_dir=pdk_dir, runtime=args.runtime, enforce_swap_zero=args.enforce_swap_zero,
                    exec_wrapper=args.exec_wrapper, work_parent=work_parent,
                    scale_m=scale_m if oid == "xyce" else None,
                )
                require(st == "OK" and plot is not None,
                        f"ref oracle {oid} failed on {cid}: {st} {row.get('reason')}")
                plots_by_oracle[oid] = plot
                refs[cid][oid] = v2r._encode_plot(plot)
                print(f"[REF] {cid} | {oid} ({setting}) OK ({row['wall_s']:.2f}s)", flush=True)

        pairwise_verified[cid] = _verify_ref_pairwise_agreement(d, plots_by_oracle, agreeing, score_opts)

        # Mandatory symmetric 1-shot DEFAULT coverage run for anchor (self-excluded scoring!)
        with tempfile.TemporaryDirectory(dir=work_parent) as tmp:
            dp = Path(tmp) / f"{cid}_anchor_default.sp"
            dp.write_text(render_deck_text(d, assets_dir, engine_id=ANCHOR_ENGINE), encoding="utf-8")
            row, plot, st = _run_once(
                specs[ANCHOR_ENGINE], dp, threads=_engine_threads(ANCHOR_ENGINE, "default"),
                setting="default", timeout_s=args.timeout_s, pdk_dir=pdk_dir, runtime=args.runtime,
                enforce_swap_zero=args.enforce_swap_zero, exec_wrapper=args.exec_wrapper,
                work_parent=work_parent,
            )
            if st != "OK" or plot is None:
                anchor_default_rows.append({
                    "engine_id": ANCHOR_ENGINE,
                    "deck_id": cid,
                    "status": st,
                    "wall_s": row.get("wall_s"),
                    "voters": [],
                    "per_oracle_q": {},
                    "worst_q": None,
                    "reason": row.get("reason"),
                })
            else:
                ver = score_against_all_oracles(
                    engine_id=ANCHOR_ENGINE, deck_id=cid, domain=d["domain"],
                    actual_plot=plot, oracle_plots=plots_by_oracle,
                    agreeing_oracles=agreeing, score_opts=score_opts, scorer_fn=_score_v02_dispatch,
                )
                anchor_default_rows.append({
                    "engine_id": ANCHOR_ENGINE,
                    "deck_id": cid,
                    "status": ver["status"],
                    "wall_s": row.get("wall_s"),
                    "voters": ver["voters"],
                    "per_oracle_q": ver["per_oracle_q"],
                    "worst_q": ver["worst_q"],
                    "failures": ver.get("failures", []),
                })

    args.out_dir.mkdir(parents=True, exist_ok=True)
    msha = sha256_canonical(manifest)
    blob = {
        "schema_version": OSB_SCHEMA_VERSION,
        "protocol_id": OSB_PROTOCOL_ID,
        "suite_id": manifest["suite_id"],
        "oracle_id": manifest["oracle_id"],
        "manifest_sha256": msha,
        "provenance": provenance,
        "pairwise_verified": pairwise_verified,
        "refs": refs,
    }
    ref_out = args.out_dir / "ref_state_v03.json.gz"
    with gzip.open(ref_out, "wb", compresslevel=6) as f:
        f.write(json.dumps(blob, sort_keys=True, allow_nan=False).encode("utf-8"))
    ref_sha = _file_sha256(ref_out)
    (args.out_dir / "ref_state_v03.sha256").write_text(ref_sha + "\n", encoding="utf-8")

    anchor_def_path = args.out_dir / "anchor_default.json"
    anchor_def_obj = {
        "schema_version": OSB_SCHEMA_VERSION,
        "suite_id": manifest["suite_id"],
        "manifest_sha256": msha,
        "ref_state_sha256": ref_sha,
        "anchor_engine": ANCHOR_ENGINE,
        "canary": anchor_canary,
        "rows": anchor_default_rows,
    }
    anchor_def_path.write_text(canonical_json(anchor_def_obj) + "\n", encoding="utf-8")

    ref_meta_path = args.out_dir / "ref_meta.json"
    ref_meta = {
        "schema_version": OSB_SCHEMA_VERSION,
        "protocol_id": OSB_PROTOCOL_ID,
        "suite_id": manifest["suite_id"],
        "oracle_id": manifest["oracle_id"],
        "environment_id": M8A_ENV_ID,
        "campaign_id": args.campaign_id,
        "vm_id": args.vm_id,
        "instance_id": _read_ec2_instance_id(),
        "boot_id": hr.read_boot_id() if Path("/proc/sys/kernel/random/boot_id").is_file() else "unknown",
        "manifest_sha256": msha,
        "ref_state_sha256": ref_sha,
        "calib": _run_host_calib(quick=args.quick_calib),
        "anchor_canary": anchor_canary,
        "pairwise_verified": pairwise_verified,
        "provenance": provenance,
    }
    ref_meta_path.write_text(canonical_json(ref_meta) + "\n", encoding="utf-8")

    done = {
        "schema_version": OSB_SCHEMA_VERSION,
        "mode": "ref",
        "campaign_id": args.campaign_id,
        "vm_id": args.vm_id,
        "manifest_sha256": msha,
        "ref_state_sha256": ref_sha,
        "anchor_default_sha256": _file_sha256(anchor_def_path),
        "ref_meta_sha256": _file_sha256(ref_meta_path),
    }
    (args.out_dir / "complete.done").write_text(canonical_json(done) + "\n", encoding="utf-8")
    print(f"REF_V03_COMPLETE: {ref_out}", flush=True)


def run_pair_mode(args, manifest: dict[str, Any], repo_root: Path) -> None:
    """Run one Pair VM (ngspice-47 anchor + 1 contestant) on m8a.2xlarge."""
    cont = args.engine
    require(bool(cont) and cont != ANCHOR_ENGINE,
            f"invalid contestant engine {cont!r}: cannot equal anchor {ANCHOR_ENGINE!r}")
    if args.forbid_zams:
        require(cont.lower() != "zams", "Zams is strictly forbidden in --forbid-zams rehearsal mode")
    registered = sorted(
        p.name for p in (repo_root / "simulators").iterdir()
        if p.is_dir() and (p / "adapter.toml").is_file()
    )
    require(cont in registered, f"unregistered contestant engine {cont!r}; registered={registered}")

    ref_sha = _file_sha256(args.ref_state)
    with gzip.open(args.ref_state, "rb") as f:
        ref_blob = strict_json_loads(f.read().decode("utf-8"))
    msha = sha256_canonical(manifest)
    require(ref_blob.get("manifest_sha256") == msha, "ref_state manifest_sha256 mismatch")
    require(ref_blob.get("oracle_id") == manifest["oracle_id"], "ref_state oracle_id mismatch")

    pdk_dir = fetch_suite_inputs(manifest, args.inputs_dir)
    assets_dir = args.inputs_dir / "assets"
    work_parent = args.work_parent

    specs: dict[str, hr.AdapterSpec] = {}
    cfgs: dict[str, dict[str, Any]] = {}
    prov: dict[str, Any] = {}
    cache_mode = getattr(args, "cache_mode", "off")
    cache_root = getattr(args, "cache_root", None)
    assert_cache_allowed(manifest.get("suite_id"), cache_mode)
    leases = []
    try:
        for eng in (ANCHOR_ENGINE, cont):
            adir = repo_root / "simulators" / eng
            cfg = tomllib.loads((adir / "adapter.toml").read_text(encoding="utf-8"))
            b = (
                build_engine_image(adir, cfg, runtime=args.runtime)
                if cache_mode == "off"
                else ensure_engine_image(
                    adir, cfg, environment_id=M8A_ENV_ID, suite_id=manifest.get("suite_id"),
                    runtime=args.runtime, cache_mode=cache_mode, cache_root=cache_root,
                )
            )
            if b.get("lease") is not None:
                leases.append(b["lease"])
            require(b["status"] == "BUILT", f"failed building {eng}: {b.get('status')} {b.get('error')}")
            cfgs[eng] = cfg
            prov[eng] = b["provenance"]
            specs[eng] = hr.load_adapter(
                adir,
                image_ref=b["image_tag"],
                image_digest=b["provenance"].get("image_id"),
            )
        _run_pair_mode_body(args, manifest, cont, msha, ref_sha, ref_blob, pdk_dir, assets_dir, work_parent, specs, cfgs, prov)
    finally:
        for lease in leases:
            lease.release()


def _run_pair_mode_body(args, manifest, cont, msha, ref_sha, ref_blob, pdk_dir, assets_dir, work_parent, specs, cfgs, prov) -> None:

    rec_flags = list(cfgs[cont]["profiles"]["core_recommended"]["flags"])
    def_flags = list(cfgs[cont]["profiles"]["default"]["flags"])
    rec_setting = _extract_setting(rec_flags)
    anchor_setting = _extract_setting(cfgs[ANCHOR_ENGINE]["profiles"]["core_recommended"]["flags"])

    canary_cont_def = run_highz_canary(
        specs[cont], pdk_dir=pdk_dir, runtime=args.runtime, exec_wrapper=args.exec_wrapper,
        setting="default", threads=_engine_threads(cont, "default"),
        enforce_swap_zero=args.enforce_swap_zero, work_parent=work_parent,
    )
    canary_cont_rec = run_highz_canary(
        specs[cont], pdk_dir=pdk_dir, runtime=args.runtime, exec_wrapper=args.exec_wrapper,
        setting=rec_setting, threads=_engine_threads(cont, rec_setting),
        enforce_swap_zero=args.enforce_swap_zero, work_parent=work_parent,
    )
    canary_anchor_rec = run_highz_canary(
        specs[ANCHOR_ENGINE], pdk_dir=pdk_dir, runtime=args.runtime, exec_wrapper=args.exec_wrapper,
        setting=anchor_setting, threads=_engine_threads(ANCHOR_ENGINE, anchor_setting),
        enforce_swap_zero=args.enforce_swap_zero, work_parent=work_parent,
    )
    print(
        f"[CANARY] {cont}: default={canary_cont_def['status']} rec({rec_setting})={canary_cont_rec['status']} "
        f"| anchor({anchor_setting})={canary_anchor_rec['status']}",
        flush=True,
    )

    args.out_dir.mkdir(parents=True, exist_ok=True)
    wf_dir = args.out_dir / "waveforms"
    wf_dir.mkdir(parents=True, exist_ok=True)

    blocks = []
    for d in manifest["decks"]:
        cid = d["id"]
        oracle_plots = {o: v2r._decode_plot(p) for o, p in ref_blob["refs"][cid].items()}
        agreeing = list(d["agreeing_oracles"])
        score_opts = v2r.score_options_v02(d)
        scale_m = d["recipe"].get("scale_m")
        saved_wf: set[tuple[str, str]] = set()

        with tempfile.TemporaryDirectory(dir=work_parent) as tmp:
            deck_paths = {}
            for eng in (ANCHOR_ENGINE, cont):
                dp = Path(tmp) / f"{cid}__{eng}.sp"
                dp.write_text(render_deck_text(d, assets_dir, engine_id=eng), encoding="utf-8")
                deck_paths[eng] = dp

            def exec_fn(*, engine_id, deck_id, profile, flags, phase="single", pair_index=0):
                sett = anchor_setting if engine_id == ANCHOR_ENGINE else _extract_setting(flags)
                thr = _engine_threads(engine_id, sett)
                # Archive 1 waveform per (engine_id, profile): default, standalone, or final measured repeat
                want_archive = (
                    (profile == "default")
                    or (phase == "standalone")
                    or (phase == "measured" and pair_index == args.repeats)
                ) and ((engine_id, profile) not in saved_wf)
                arch_path = (
                    wf_dir / f"{cid}__{engine_id}__{profile}__{phase}_p{pair_index}.raw.zst"
                    if want_archive else None
                )
                row, plot, st = _run_once(
                    specs[engine_id], deck_paths[engine_id], threads=thr, setting=sett,
                    timeout_s=args.timeout_s, pdk_dir=pdk_dir, runtime=args.runtime,
                    enforce_swap_zero=args.enforce_swap_zero, exec_wrapper=args.exec_wrapper,
                    work_parent=work_parent, scale_m=scale_m if engine_id == "xyce" else None,
                    archive_zst_path=arch_path,
                )
                if arch_path is not None and arch_path.is_file():
                    saved_wf.add((engine_id, profile))
                if st != "OK" or plot is None:
                    return {
                        "status": st,
                        "wall_s": row.get("wall_s"),
                        "peak_rss_bytes": row.get("peak_rss_bytes"),
                        "effective_cores": row.get("effective_cores"),
                        "steal_pct": row.get("steal_pct"),
                        "reason": row.get("reason"),
                    }
                ver = score_against_all_oracles(
                    engine_id=engine_id, deck_id=cid, domain=d["domain"],
                    actual_plot=plot, oracle_plots=oracle_plots, agreeing_oracles=agreeing,
                    score_opts=score_opts, scorer_fn=_score_v02_dispatch,
                )
                return {
                    "status": ver["status"],
                    "wall_s": row.get("wall_s"),
                    "peak_rss_bytes": row.get("peak_rss_bytes"),
                    "effective_cores": row.get("effective_cores"),
                    "steal_pct": row.get("steal_pct"),
                    "per_oracle_q": ver["per_oracle_q"],
                    "worst_q": ver["worst_q"],
                    "voters": ver["voters"],
                    "failures": ver.get("failures", []),
                }

            blk = run_pair_deck_block(
                deck_id=cid, vm_id=args.vm_id, anchor_engine=ANCHOR_ENGINE,
                contestant_engine=cont, rec_flags=rec_flags, default_flags=def_flags,
                exec_fn=exec_fn, repeats=args.repeats,
            )
            blocks.append(blk)
            print(
                f"[PAIR] {cid} | {cont}: def={blk['default_row'].get('status')} "
                f"rec={blk['contestant_verdict']} timing={blk['timing_status']} short={blk['short_runtime']}",
                flush=True,
            )

    meta = {
        "schema_version": OSB_SCHEMA_VERSION,
        "protocol_id": OSB_PROTOCOL_ID,
        "suite_id": manifest["suite_id"],
        "oracle_id": manifest["oracle_id"],
        "environment_id": M8A_ENV_ID,
        "engine_build_id": prov[cont]["engine_build_id"],
        "campaign_id": args.campaign_id,
        "vm_id": args.vm_id,
        "engine_id": cont,
        "instance_id": _read_ec2_instance_id(),
        "boot_id": hr.read_boot_id() if Path("/proc/sys/kernel/random/boot_id").is_file() else "unknown",
        "manifest_sha256": msha,
        "ref_state_sha256": ref_sha,
        "calib": _run_host_calib(quick=args.quick_calib),
        "canary": {
            "default": canary_cont_def,
            "recommended": canary_cont_rec,
            "anchor_recommended": canary_anchor_rec,
        },
        "provenance": prov,
    }
    write_pair_evidence(args.out_dir, meta, blocks)
    print(f"PAIR_V03_COMPLETE: {args.out_dir}", flush=True)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="osb/3 VM execution engine (ref / pair)")
    p.add_argument("--mode", choices=("ref", "pair"), required=True)
    p.add_argument("--manifest", type=Path, required=True)
    p.add_argument("--inputs-dir", type=Path, required=True)
    p.add_argument("--out-dir", type=Path, required=True)
    p.add_argument("--engine", help="Contestant engine_id (required for --mode pair)")
    p.add_argument("--ref-state", type=Path, help="ref_state_v03.json.gz (required for --mode pair)")
    p.add_argument("--campaign-id", default="v03-sky130-core")
    p.add_argument("--vm-id", default="vm-local")
    p.add_argument("--runtime", default="docker")
    p.add_argument("--timeout-s", type=int, default=900)
    p.add_argument("--repeats", type=int, default=4)
    p.add_argument("--exec-wrapper", type=Path, default=None)
    p.add_argument("--work-parent", type=Path, default=None)
    p.add_argument("--no-swap-check", action="store_true")
    p.add_argument("--forbid-zams", action="store_true")
    p.add_argument("--quick-calib", action="store_true")
    p.add_argument("--cache-mode", choices=("off", "local", "s3-read", "s3-rw"), default="off")
    p.add_argument("--cache-root", type=Path, default=None)
    args = p.parse_args(argv)
    args.enforce_swap_zero = not args.no_swap_check

    manifest = strict_json_loads(args.manifest.read_text(encoding="utf-8"))
    validate_manifest_basic(manifest)
    assert_cache_allowed(manifest.get("suite_id"), args.cache_mode)
    suite_dir = args.manifest.resolve().parent
    lp, p1p, regp = (
        suite_dir / "candidate_ledger.jsonl",
        suite_dir / "phase1_evidence.jsonl",
        suite_dir / "oracle_versions.toml",
    )
    if lp.is_file() and p1p.is_file() and regp.is_file():
        verify_manifest_matches_locked_evidence(
            manifest, ledger_path=lp, phase1_path=p1p, oracle_registry_path=regp,
        )
    if args.mode == "ref":
        run_ref_mode(args, manifest, _REPO_ROOT)
    else:
        require(bool(args.engine) and args.ref_state is not None, "--mode pair requires --engine and --ref-state")
        run_pair_mode(args, manifest, _REPO_ROOT)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
