# SPDX-License-Identifier: Apache-2.0
"""osb/3 VM-side execution engine (reuses host_runner.run_container_once + verify_v02 waveform math).

Supports:
  --mode ref  : Generate canonical multi-oracle ref_state_v03.json.gz on m8a.2xlarge (Zero Zams!).
  --mode pair : Run High-Z Canary + 1-shot DEFAULT + ABBA (1w+4m) RECOMMENDED vs ngspice-47 anchor,
                scoring every waveform against ALL agreeing non-self oracles (worst-case q_{e,d}).
"""
from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import math
import os
import subprocess
import sys
import tempfile
import tomllib
import urllib.request
from pathlib import Path
from typing import Any

import host_runner as hr
import verify
import verify_v02 as v2
import v02_runner as v2r

from . import OSB_PROTOCOL_ID, OSB_SCHEMA_VERSION
from .build import build_engine_image
from .run import run_pair_deck_block, write_pair_evidence
from .schema import canonical_json, require, sha256_canonical
from .verify import score_against_all_oracles

M8A_MEMORY_LIMIT = "24g"
M8A_ENV_ID = "aws-m8a.2xlarge-zen5-gcc14-rust1.101.0-ubuntu24.04"
ANCHOR_ENGINE = "ngspice-47"


def _score_v02_dispatch(domain: str, ref_plot: dict, act_plot: dict, opts: dict) -> dict:
    if domain == "analog":
        return v2.score_analog_v02(
            ref_plot, act_plot, opts["vectors"],
            intervals=opts.get("intervals", 2000),
            final_time_s=opts["final_time_s"],
            start_s=opts.get("start_s", 0.0),
            supply_vectors=opts.get("supply_vectors"),
        )
    if domain == "switching":
        return v2.score_switching_v02(
            ref_plot, act_plot, opts["vectors"],
            tclk_s=opts["tclk_s"],
            sample_times=opts["sample_times"],
            start_s=opts.get("start_s", 0.0),
            final_time_s=opts["final_time_s"],
            supply_vectors=opts.get("supply_vectors"),
        )
    if domain == "oscillator":
        return v2.score_oscillator_v02(
            ref_plot, act_plot, opts["vectors"],
            settle_time_s=opts.get("settle_time_s", 0.0),
            final_time_s=opts["final_time_s"],
            supply_vectors=opts.get("supply_vectors"),
        )
    raise ValueError(f"unsupported domain {domain!r}")


def _extract_setting(flags: list[str]) -> str:
    for i, tok in enumerate(flags):
        if tok == "--setting" and i + 1 < len(flags):
            return flags[i + 1]
    return "default"


def fetch_suite_inputs(manifest: dict[str, Any], inputs_dir: Path) -> Path:
    """Download & SHA-256 verify SKY130A PDK + all admitted deck assets."""
    pdk_root = inputs_dir / "pdk"
    lib_check = pdk_root / "sky130A" / "libs.tech" / "ngspice" / "sky130.lib.spice"
    if not lib_check.is_file():
        pdk_root.mkdir(parents=True, exist_ok=True)
        for arch in manifest["pdk"]["archives"]:
            tgz = inputs_dir / arch["name"]
            if not tgz.is_file():
                urllib.request.urlretrieve(arch["url"], tgz)
            got = hashlib.sha256(tgz.read_bytes()).hexdigest()
            require(got == arch["sha256"], f"PDK archive SHA mismatch: {arch['name']}")
            subprocess.run(["tar", "--zstd", "-xf", str(tgz), "-C", str(pdk_root)], check=True)
        require(lib_check.is_file(), "SKY130A sky130.lib.spice missing after unpack")

    assets_dir = inputs_dir / "assets"
    assets_dir.mkdir(parents=True, exist_ok=True)
    for d in manifest["decks"]:
        ap = assets_dir / f"{d['id']}.spice"
        if not ap.is_file():
            req = urllib.request.Request(d["url"], headers={"User-Agent": "osb3-fetch"})
            ap.write_bytes(urllib.request.urlopen(req, timeout=30).read())
        got = hashlib.sha256(ap.read_bytes()).hexdigest()
        require(got == d["deck_sha256"], f"deck SHA mismatch for {d['id']}: {got} != {d['deck_sha256']}")
    return pdk_root / "sky130A"


def render_deck_text(deck: dict[str, Any], asset_path: Path, *, pdk_mount: str = "/pdk",
                     reltol: str | None = None, method: str | None = None, tmax_div: float = 1.0) -> str:
    r = deck["recipe"]
    tmax = r["tmax_s"] / tmax_div
    stop = r["stop_s"]
    uic = " uic" if r.get("uic") else ""
    saves = " ".join(list(r["score"]["vectors"]) + list(deck.get("supply_sources") or ()))
    stim = r["stimulus"].replace("{asset}", asset_path.read_text(encoding="utf-8", errors="replace"))
    opt_parts = ["temp=27"]
    if method:
        opt_parts.append(f"method={method}")
    if reltol:
        opt_parts.append(f"reltol={reltol}")
    return (
        f"* osb/3 {deck['id']}\n"
        f'.lib "{pdk_mount}/libs.tech/ngspice/sky130.lib.spice" tt\n'
        f".option {' '.join(opt_parts)}\n"
        f"{stim}\n"
        f".save {saves}\n"
        f".tran {tmax:.6g} {stop:.6g} 0 {tmax:.6g}{uic}\n"
        f".end\n"
    )


def run_highz_canary(spec, *, pdk_dir: Path, runtime: str, exec_wrapper: Path | None,
                     setting: str, enforce_swap_zero: bool) -> bool:
    with tempfile.TemporaryDirectory() as tmp:
        dp = Path(tmp) / "canary.sp"
        dp.write_text("* High-Z Charge-Hold Canary\nC1 hold 0 1p ic=1.8\n.tran 1u 1m uic\n.save v(hold)\n.end\n")
        res = hr.run_container_once(
            spec, dp, threads=1, setting=setting, timeout_s=60, pdk_dir=pdk_dir,
            runtime=runtime, memory_limit=M8A_MEMORY_LIMIT, read_raw_fn=verify.read_raw,
            enforce_swap_zero=enforce_swap_zero, exec_wrapper_path=exec_wrapper,
        )
        if res.status != "OK" or not res.plot or "v(hold)" not in res.plot:
            return False
        vals = res.plot["v(hold)"]
        return (1.8 - min(vals)) <= 0.003


def run_ref_mode(args, manifest: dict[str, Any], repo_root: Path) -> None:
    """Build accredited non-Zams oracles and save multi-oracle ref_state_v03.json.gz (Zero Zams!)."""
    pdk_dir = fetch_suite_inputs(manifest, args.inputs_dir)
    assets_dir = args.inputs_dir / "assets"
    oracles = sorted(manifest["accredited_oracles"])
    require("zams" not in {o.lower() for o in oracles}, "Zams forbidden in ref mode")

    specs = {}
    provenance = {}
    for oid in oracles:
        adir = repo_root / "simulators" / oid
        cfg = tomllib.loads((adir / "adapter.toml").read_text(encoding="utf-8"))
        b = build_engine_image(adir, cfg, runtime=args.runtime)
        require(b["status"] == "BUILT", f"failed building oracle {oid}: {b.get('error')}")
        provenance[oid] = b["provenance"]
        spec = hr.load_adapter(adir)
        spec.image = b["image_tag"]
        specs[oid] = spec

    refs: dict[str, dict[str, Any]] = {}
    for d in manifest["decks"]:
        cid = d["id"]
        ap = assets_dir / f"{cid}.spice"
        agreeing = list(d["agreeing_oracles"])
        refs[cid] = {}
        for oid in agreeing:
            method = "gear" if oid == "ohmic" else "trap"
            with tempfile.TemporaryDirectory() as tmp:
                dp = Path(tmp) / f"{cid}.sp"
                dp.write_text(render_deck_text(d, ap, reltol="3e-5", method=method, tmax_div=2.0))
                setting = "klu-1e-4" if oid == "ngspice-47" else "default"
                thr = 1 if oid == "xyce" else 8
                res = hr.run_container_once(
                    specs[oid], dp, threads=thr, setting=setting, timeout_s=args.timeout_s,
                    pdk_dir=pdk_dir, runtime=args.runtime, memory_limit=M8A_MEMORY_LIMIT,
                    read_raw_fn=verify.read_raw, enforce_swap_zero=args.enforce_swap_zero,
                    exec_wrapper_path=args.exec_wrapper,
                )
                require(res.status == "OK" and res.plot, f"ref oracle {oid} failed on {cid}: {res.status} {res.reason}")
                refs[cid][oid] = v2r._encode_plot(res.plot)
                print(f"[REF] {cid} | {oid} OK ({res.wall_s:.2f}s)", flush=True)

    args.out_dir.mkdir(parents=True, exist_ok=True)
    blob = {
        "schema_version": OSB_SCHEMA_VERSION,
        "protocol_id": OSB_PROTOCOL_ID,
        "suite_id": manifest["suite_id"],
        "oracle_id": manifest["oracle_id"],
        "manifest_sha256": sha256_canonical(manifest),
        "provenance": provenance,
        "refs": refs,
    }
    ref_out = args.out_dir / "ref_state_v03.json.gz"
    with gzip.open(ref_out, "wb", compresslevel=6) as f:
        f.write(json.dumps(blob, sort_keys=True).encode("utf-8"))
    (args.out_dir / "ref_state_v03.sha256").write_text(hashlib.sha256(ref_out.read_bytes()).hexdigest() + "\n")
    (args.out_dir / "complete.done").write_text(blob["manifest_sha256"] + "\n")
    print(f"REF_V03_COMPLETE: {ref_out}", flush=True)


def run_pair_mode(args, manifest: dict[str, Any], repo_root: Path) -> None:
    """Run one Pair VM (ngspice-47 anchor + 1 contestant) on m8a.2xlarge."""
    with gzip.open(args.ref_state, "rb") as f:
        ref_blob = json.loads(f.read().decode("utf-8"))
    msha = sha256_canonical(manifest)
    require(ref_blob.get("manifest_sha256") == msha, "ref_state manifest_sha256 mismatch")
    require(ref_blob.get("oracle_id") == manifest["oracle_id"], "ref_state oracle_id mismatch")

    pdk_dir = fetch_suite_inputs(manifest, args.inputs_dir)
    assets_dir = args.inputs_dir / "assets"
    cont = args.engine

    specs = {}
    cfgs = {}
    prov = {}
    for eng in (ANCHOR_ENGINE, cont):
        adir = repo_root / "simulators" / eng
        cfg = tomllib.loads((adir / "adapter.toml").read_text(encoding="utf-8"))
        b = build_engine_image(adir, cfg, runtime=args.runtime)
        require(b["status"] == "BUILT", f"failed building {eng}: {b.get('status')} {b.get('error')}")
        cfgs[eng] = cfg
        prov[eng] = b["provenance"]
        spec = hr.load_adapter(adir)
        spec.image = b["image_tag"]
        specs[eng] = spec

    rec_flags = list(cfgs[cont]["profiles"]["core_recommended"]["flags"])
    def_flags = list(cfgs[cont]["profiles"]["default"]["flags"])
    rec_setting = _extract_setting(rec_flags)
    anchor_setting = _extract_setting(cfgs[ANCHOR_ENGINE]["profiles"]["core_recommended"]["flags"])

    canary_def = run_highz_canary(specs[cont], pdk_dir=pdk_dir, runtime=args.runtime,
                                  exec_wrapper=args.exec_wrapper, setting="default",
                                  enforce_swap_zero=args.enforce_swap_zero)
    canary_rec = run_highz_canary(specs[cont], pdk_dir=pdk_dir, runtime=args.runtime,
                                  exec_wrapper=args.exec_wrapper, setting=rec_setting,
                                  enforce_swap_zero=args.enforce_swap_zero)
    print(f"[CANARY] {cont}: default={canary_def} recommended({rec_setting})={canary_rec}", flush=True)

    blocks = []
    for d in manifest["decks"]:
        cid = d["id"]
        ap = assets_dir / f"{cid}.spice"
        oracle_plots = {o: v2r._decode_plot(p) for o, p in ref_blob["refs"][cid].items()}
        agreeing = list(d["agreeing_oracles"])
        score_opts = v2r.score_options_v02(d)
        score_opts["intervals"] = d["recipe"].get("intervals", 2000)

        with tempfile.TemporaryDirectory() as tmp:
            dp = Path(tmp) / f"{cid}.sp"
            dp.write_text(render_deck_text(d, ap))

            def exec_fn(*, engine_id, deck_id, profile, flags, phase="single"):
                sett = anchor_setting if engine_id == ANCHOR_ENGINE else _extract_setting(flags)
                thr = 1 if (engine_id == "xyce" and "np1" in sett) else 8
                r = hr.run_container_once(
                    specs[engine_id], dp, threads=thr, setting=sett, timeout_s=args.timeout_s,
                    pdk_dir=pdk_dir, runtime=args.runtime, memory_limit=M8A_MEMORY_LIMIT,
                    read_raw_fn=verify.read_raw, enforce_swap_zero=args.enforce_swap_zero,
                    exec_wrapper_path=args.exec_wrapper,
                )
                if r.status != "OK" or not r.plot:
                    st = "OOM" if r.status == "OOM" else ("TIMEOUT" if r.status == "TIMEOUT" else "CRASH")
                    return {"status": st, "wall_s": r.wall_s, "peak_rss_bytes": r.peak_rss_bytes,
                            "effective_cores": r.effective_cores, "reason": r.reason}
                ver = score_against_all_oracles(
                    engine_id=engine_id, deck_id=cid, domain=d["domain"],
                    actual_plot=r.plot, oracle_plots=oracle_plots, agreeing_oracles=agreeing,
                    score_opts=score_opts, scorer_fn=_score_v02_dispatch,
                )
                return {
                    "status": ver["status"], "wall_s": r.wall_s, "peak_rss_bytes": r.peak_rss_bytes,
                    "effective_cores": r.effective_cores, "steal_pct": r.steal_pct,
                    "per_oracle_q": ver["per_oracle_q"], "worst_q": ver["worst_q"],
                    "voters": ver["voters"], "failures": ver.get("failures", []),
                }

            blk = run_pair_deck_block(
                deck_id=cid, vm_id=args.vm_id, anchor_engine=ANCHOR_ENGINE,
                contestant_engine=cont, rec_flags=rec_flags, default_flags=def_flags,
                exec_fn=exec_fn, repeats=4,
            )
            blocks.append(blk)
            print(f"[PAIR] {cid} | {cont}: def={blk['default_row'].get('status')} rec={blk['recommended_status']} short={blk['short_runtime']}", flush=True)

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
        "boot_id": hr.read_boot_id() if Path("/proc/sys/kernel/random/boot_id").is_file() else "unknown",
        "manifest_sha256": msha,
        "canary": {"default": canary_def, "recommended": canary_rec},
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
    p.add_argument("--exec-wrapper", type=Path, default=None)
    p.add_argument("--no-swap-check", action="store_true")
    args = p.parse_args(argv)
    args.enforce_swap_zero = not args.no_swap_check

    repo_root = Path(__file__).resolve().parent.parent
    manifest = json.loads(args.manifest.read_text(encoding="utf-8"))
    if args.mode == "ref":
        run_ref_mode(args, manifest, repo_root)
    else:
        require(bool(args.engine) and args.ref_state is not None, "--mode pair requires --engine and --ref-state")
        run_pair_mode(args, manifest, repo_root)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
