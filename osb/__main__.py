# SPDX-License-Identifier: Apache-2.0
"""Clean versionless CLI entrypoint for `python3 -m osb`."""
from __future__ import annotations

import argparse
import json
import sys
import tomllib
from pathlib import Path

from .schema import require, strict_json_loads


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="osb", description="oss-spice-bench equal-simulator benchmark CLI (osb/4)")
    sub = p.add_subparsers(dest="cmd", required=True)

    p_aud = sub.add_parser("audit", help="Zero-All static topology & DC audit of a SPICE deck")
    p_aud.add_argument("--deck", type=Path, required=True)
    p_aud.add_argument("--pdk", required=True)
    p_aud.add_argument("--top-subckt", default=None)
    p_aud.add_argument("--probe", action="append", default=[])
    p_aud.add_argument("--declared-high-z", action="store_true")
    p_aud.add_argument("--deck-id", default=None)
    p_aud.add_argument("--out-json", type=Path, default=None)

    p_plan = sub.add_parser("plan", help="Plan Per-Deck Multi-Engine Interleaved AWS m8a.2xlarge VM jobs")
    p_plan.add_argument("--campaign-id", required=True)
    p_plan.add_argument("--suite-id", required=True)
    p_plan.add_argument("--track", choices=("core", "large"), required=True)
    p_plan.add_argument("--decks", required=True, help="Comma-separated deck IDs")
    p_plan.add_argument("--engines", required=True, help="Comma-separated engine IDs (<= 8)")
    p_plan.add_argument("--out-json", type=Path, default=None)

    p_rep = sub.add_parser("replay", help="Deterministic replay & raw-bytes published artifact verification")
    p_rep.add_argument("--inputs", type=Path, required=True)
    p_rep.add_argument("--lineage", type=Path, default=Path(__file__).resolve().parent.parent / "LINEAGE.toml")
    p_rep.add_argument("--published-dir", type=Path, default=None)

    p_vm = sub.add_parser("run-vm", help="Unified guest VM runner (local worker or AWS m8a.2xlarge)")
    p_vm.add_argument("--manifest", type=Path, required=True)
    p_vm.add_argument("--campaign-id", required=True)
    p_vm.add_argument("--vm-id", required=True)
    p_vm.add_argument("--out-dir", type=Path, required=True)
    p_vm.add_argument("--work-dir", type=Path, required=True)
    p_vm.add_argument("--runtime", choices=("docker", "podman"), default="docker")
    p_vm.add_argument("--image-map", type=Path, required=True, help="JSON mapping engine_id -> container image")
    p_vm.add_argument("--pdk-dir", type=Path, default=None)
    p_vm.add_argument("--osdi-dir", type=Path, default=None)
    p_vm.add_argument("--pdk-stage-dir", type=Path, default=None)
    p_vm.add_argument("--decks", default=None, help="Optional comma-separated subset of deck IDs")
    p_vm.add_argument("--engines", default=None, help="Optional comma-separated roster override")
    p_vm.add_argument("--deck-cache-dir", type=Path, default=None)
    p_vm.add_argument("--phase-role", default="ALL_PHASES_INTERLEAVED")
    p_vm.add_argument("--prior-ref-waveforms", type=Path, default=None)
    p_vm.add_argument("--exec-wrapper", type=Path, default=None)
    p_vm.add_argument("--calib-bin", type=Path, required=True)
    p_vm.add_argument("--calib-quick", action="store_true")
    p_vm.add_argument("--threads", type=int, default=8)
    p_vm.add_argument("--cpus", type=int, default=8)
    p_vm.add_argument("--memory-gb", type=int, default=24)
    p_vm.add_argument("--timeout-s", type=int, default=None)
    p_vm.add_argument("--mandatory-self-conv", default=None, help="Comma-separated deck IDs requiring tmax/2")
    p_vm.add_argument("--repo-root", type=Path, default=Path(__file__).resolve().parent.parent)

    p_mc = sub.add_parser("merge-core", help="Merge N Core VM bundles into one verified campaign bundle")
    p_mc.add_argument("--vm-dir", type=Path, action="append", required=True)
    p_mc.add_argument("--out-dir", type=Path, required=True)
    p_mc.add_argument("--lineage", type=Path, default=Path(__file__).resolve().parent.parent / "LINEAGE.toml")
    p_mc.add_argument("--expected-decks", default=None, help="Optional comma-separated canonical deck list")

    p_ml = sub.add_parser("merge-large", help="Merge Large split-phase VM bundles into one verified campaign bundle")
    p_ml.add_argument("--campaign-id", required=True)
    p_ml.add_argument("--suite-id", required=True)
    p_ml.add_argument("--bundles-json", type=Path, default=None)
    p_ml.add_argument("--phase-a", type=Path, default=None)
    p_ml.add_argument("--phase-a2", type=Path, default=None)
    p_ml.add_argument("--phase-b", type=Path, default=None)
    p_ml.add_argument("--phase-c", type=Path, default=None)
    p_ml.add_argument("--dedup-json", type=Path, default=None)
    p_ml.add_argument("--quarantined-audits", type=Path, default=None)
    p_ml.add_argument("--out-dir", type=Path, required=True)
    p_ml.add_argument("--lineage", type=Path, default=Path(__file__).resolve().parent.parent / "LINEAGE.toml")

    p_cache = sub.add_parser("cache", help="Inspect, prune, or validate native container image cache")
    csub = p_cache.add_subparsers(dest="cache_cmd", required=True)
    p_ck = csub.add_parser("key", help="Print deterministic image cache key for an adapter on this host")
    p_ck.add_argument("--adapter-dir", type=Path, required=True)
    p_ck.add_argument("--environment-id", required=True)
    p_cp = csub.add_parser("prune", help="Safely prune stale cached images while honoring active leases")
    p_cp.add_argument("--runtime", choices=("docker", "podman"), default="docker")
    p_cp.add_argument("--cache-root", type=Path, default=None)
    p_cp.add_argument("--shared-lock-dir", type=Path, default=None)
    p_cp.add_argument("--keep-per-engine", type=int, default=2)
    p_cp.add_argument("--dry-run", action="store_true")
    p_cv = csub.add_parser("verify-archive", help="Fail-closed validate a tagless .tar/.tar.zst image archive")
    p_cv.add_argument("--archive", type=Path, required=True)
    p_cv.add_argument("--expected-image-id", default=None)

    args = p.parse_args(argv)

    if args.cmd == "audit":
        from .static_audit import audit_spice_deck
        res = audit_spice_deck(
            args.deck,
            pdk=args.pdk,
            top_subckt=args.top_subckt,
            probe_nodes=args.probe or None,
            declared_high_z=args.declared_high_z,
            deck_id=args.deck_id,
        )
        txt = json.dumps(res, indent=2, sort_keys=True, allow_nan=False) + "\n"
        if args.out_json:
            args.out_json.parent.mkdir(parents=True, exist_ok=True)
            args.out_json.write_bytes(txt.encode("utf-8"))
        else:
            sys.stdout.write(txt)
        return 0

    if args.cmd == "plan":
        from .aws import plan_osb4_vm_jobs
        decks = [x.strip() for x in args.decks.split(",") if x.strip()]
        engines = [x.strip() for x in args.engines.split(",") if x.strip()]
        plan = plan_osb4_vm_jobs(
            campaign_id=args.campaign_id,
            suite_id=args.suite_id,
            track=args.track,
            deck_ids=decks,
            engines=engines,
        )
        txt = json.dumps(plan, indent=2, sort_keys=True, allow_nan=False) + "\n"
        if args.out_json:
            args.out_json.parent.mkdir(parents=True, exist_ok=True)
            args.out_json.write_bytes(txt.encode("utf-8"))
        else:
            sys.stdout.write(txt)
        return 0

    if args.cmd == "replay":
        from .replay import replay_osb4_from_files
        res = replay_osb4_from_files(
            args.inputs,
            lineage_path=args.lineage,
            published_dir=args.published_dir,
        )
        if args.published_dir:
            print(f"OSB4_REPLAY_OK: byte-identical match ({res['n_decks']} decks, sha={res['report_sha256'][:12]})")
        else:
            sys.stdout.write(res["summary_md"])
        return 0

    if args.cmd == "run-vm":
        from .guest import run_osb4_guest_vm
        img_map = strict_json_loads(args.image_map.read_text(encoding="utf-8"))
        decks = [x.strip() for x in args.decks.split(",") if x.strip()] if args.decks else None
        engines = [x.strip() for x in args.engines.split(",") if x.strip()] if args.engines else None
        sc_decks = [x.strip() for x in args.mandatory_self_conv.split(",") if x.strip()] if args.mandatory_self_conv else None
        run_osb4_guest_vm(
            repo_root=args.repo_root,
            manifest_path=args.manifest,
            campaign_id=args.campaign_id,
            vm_id=args.vm_id,
            out_dir=args.out_dir,
            work_dir=args.work_dir,
            runtime=args.runtime,
            engine_images=img_map,
            pdk_dir=args.pdk_dir,
            osdi_dir=args.osdi_dir,
            pdk_stage_dir=args.pdk_stage_dir,
            deck_ids=decks,
            roster_override=engines,
            deck_cache_dir=args.deck_cache_dir,
            phase_role=args.phase_role,
            prior_ref_waveforms_path=args.prior_ref_waveforms,
            exec_wrapper=args.exec_wrapper,
            calib_bin=args.calib_bin,
            calib_quick=args.calib_quick,
            threads=args.threads,
            cpus=args.cpus,
            memory_gb=args.memory_gb,
            timeout_s=args.timeout_s,
            mandatory_self_conv_decks=sc_decks,
        )
        print(f"OSB_VM_RUN_OK: vm_id={args.vm_id} out={args.out_dir}")
        return 0

    if args.cmd == "merge-core":
        from .campaign import merge_osb4_core_vm_bundles
        exp_decks = [x.strip() for x in args.expected_decks.split(",") if x.strip()] if args.expected_decks else None
        res = merge_osb4_core_vm_bundles(
            args.vm_dir, lineage_path=args.lineage, out_dir=args.out_dir, expected_deck_ids=exp_decks
        )
        print(f"OSB_MERGE_CORE_OK: n_vms={res['campaign_manifest']['n_vms']} n_decks={res['campaign_manifest']['n_decks']} out={args.out_dir}")
        return 0

    if args.cmd == "merge-large":
        from .large_split import merge_osb4_large_phase_bundles
        if args.bundles_json is not None:
            require(
                args.phase_a is None and args.phase_c is None and args.phase_a2 is None and args.phase_b is None,
                "do not mix --bundles-json with --phase-a/--phase-a2/--phase-b/--phase-c",
            )
            deck_bundles = strict_json_loads(args.bundles_json.read_text(encoding="utf-8"))
        else:
            require(
                args.phase_a is not None and args.phase_c is not None,
                "merge-large requires either --bundles-json or (--phase-a and --phase-c)",
            )
            entry: dict[str, Path] = {
                "PHASE_A_REFERENCE": args.phase_a,
                "PHASE_C_TIMED_EXCLUSIVE": args.phase_c,
            }
            if args.phase_a2 is not None:
                entry["PHASE_A2_SELFCONV"] = args.phase_a2
            if args.phase_b is not None:
                entry["PHASE_B_DEFAULT"] = args.phase_b
            deck_bundles = [entry]
        dedup_map = strict_json_loads(args.dedup_json.read_text(encoding="utf-8")) if args.dedup_json else None
        q_audits = strict_json_loads(args.quarantined_audits.read_text(encoding="utf-8")) if args.quarantined_audits else None
        merge_osb4_large_phase_bundles(
            campaign_id=args.campaign_id,
            suite_id=args.suite_id,
            lineage_path=args.lineage,
            out_dir=args.out_dir,
            deck_phase_bundles=deck_bundles,
            default_same_as_recommended=dedup_map,
            quarantined_static_audits=q_audits,
        )
        print(f"OSB_MERGE_LARGE_OK: out={args.out_dir}")
        return 0

    if args.cmd == "cache":
        from .build import compute_engine_build_id
        from .cache import (
            compute_image_cache_key,
            inspect_and_validate_image_archive,
            probe_host_cpu_signature,
            prune_local_cache,
        )
        if args.cache_cmd == "key":
            cfg = tomllib.loads((args.adapter_dir / "adapter.toml").read_text(encoding="utf-8"))
            prov = compute_engine_build_id(args.adapter_dir, cfg)
            sig = probe_host_cpu_signature()
            key = compute_image_cache_key(
                environment_id=args.environment_id,
                engine_build_id=prov["engine_build_id"],
                cpu_sig_sha256=sig["cpu_sig_sha256"],
            )
            print(json.dumps({
                "engine_id": cfg["engine_id"],
                "environment_id": args.environment_id,
                "engine_build_id": prov["engine_build_id"],
                "cpu_sig_sha256": sig["cpu_sig_sha256"],
                "cache_key": key,
            }, indent=2, sort_keys=True))
            return 0
        if args.cache_cmd == "prune":
            res = prune_local_cache(
                runtime=args.runtime,
                cache_root=args.cache_root,
                keep_per_engine=args.keep_per_engine,
                shared_lock_dir=args.shared_lock_dir,
                dry_run=args.dry_run,
            )
            print(json.dumps(res, indent=2, sort_keys=True))
            return 0
        if args.cache_cmd == "verify-archive":
            info = inspect_and_validate_image_archive(
                args.archive, expected_image_id=args.expected_image_id,
            )
            print(json.dumps(info, indent=2, sort_keys=True))
            return 0

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
