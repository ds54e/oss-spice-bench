# SPDX-License-Identifier: Apache-2.0
"""osb/3 CLI entrypoint: python3 -m osb {admit,freeze-manifest,collect,diff,replay}."""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

from .audit import build_suite_manifest, render_admission_audit
from .cache import (
    compute_image_cache_key,
    inspect_and_validate_image_archive,
    probe_host_cpu_signature,
    prune_local_cache,
)
from .collect import REPLAY_INPUTS_SCHEMA, collect_campaign
from .diff import diff_campaigns, render_diff_markdown
from .replay import assert_replay_matches_published, replay_campaign
from .schema import (
    load_ledger_with_phase1,
    load_oracle_registry_with_raw,
    require,
    strict_json_loads,
)
from .score import leave_one_oracle_out_sensitivity, select_verified_core_decks


def _resolve_repo_path(val: str | None, repo_root: Path) -> Path | None:
    if not val:
        return None
    p = Path(val)
    return p if p.is_absolute() else (repo_root / p)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="osb", description="osb/3 Clean-Slate All-Open OSS SPICE Benchmark CLI")
    sub = p.add_subparsers(dest="cmd", required=True)

    p_admit = sub.add_parser("admit", help="Deterministically select VERIFIED_CORE decks from candidate_ledger.jsonl")
    p_admit.add_argument("--ledger", type=Path, required=True)
    p_admit.add_argument("--phase1", type=Path, default=None, help="Optional sidecar phase1_evidence.jsonl")
    p_admit.add_argument("--oracle-registry", type=Path, default=None, help="Optional oracle_versions.toml")
    p_admit.add_argument("--n-target", type=int, default=8)
    p_admit.add_argument("--min-full-suite", type=int, default=6)
    p_admit.add_argument("--out", type=Path)

    p_fm = sub.add_parser("freeze-manifest", help="Deterministically build manifest.json + ADMISSION_AUDIT.md")
    p_fm.add_argument("--ledger", type=Path, required=True)
    p_fm.add_argument("--phase1", type=Path, required=True)
    p_fm.add_argument("--oracle-registry", type=Path, required=True)
    p_fm.add_argument("--pdk-json", type=Path, default=None, help="JSON file containing PDK archives object")
    p_fm.add_argument("--suite-id", default="sky130-core-v0.3")
    p_fm.add_argument("--lock-ref", default="v0.3-ledger-lock")
    p_fm.add_argument("--lock-commit", default=None)
    p_fm.add_argument("--repo-root", type=Path, default=Path(__file__).resolve().parent.parent)
    p_fm.add_argument("--n-target", type=int, default=8)
    p_fm.add_argument("--min-full-suite", type=int, default=6)
    p_fm.add_argument("--out-manifest", type=Path, required=True)
    p_fm.add_argument("--out-audit", type=Path, required=True)

    p_col = sub.add_parser("collect", help="Assemble verified Ref + Pair VM evidence into replay_inputs.json + published outputs")
    p_col.add_argument("--manifest", type=Path, required=True)
    p_col.add_argument("--ledger", type=Path, required=True)
    p_col.add_argument("--phase1", type=Path, default=None)
    p_col.add_argument("--oracle-registry", type=Path, default=None)
    p_col.add_argument("--ref-dir", type=Path, required=True)
    p_col.add_argument("--pair-dir", type=Path, action="append", required=True)
    p_col.add_argument("--repo-root", type=Path, default=Path(__file__).resolve().parent.parent)
    p_col.add_argument("--out-inputs", type=Path, required=True)
    p_col.add_argument("--published-dir", type=Path, default=None)
    p_col.add_argument("--audit-rel-path", default=None)
    p_col.add_argument("--audit-out", type=Path, default=None)
    p_col.add_argument("--n-target", type=int, default=8)
    p_col.add_argument("--min-full-suite", type=int, default=6)
    p_col.add_argument("--git-lock-ref", default="v0.3-ledger-lock")

    p_diff = sub.add_parser("diff", help="Compare two osb/3 derived campaign bundles with strict comparability gating")
    p_diff.add_argument("base", type=Path)
    p_diff.add_argument("new", type=Path)
    p_diff.add_argument("--markdown", action="store_true")

    p_rep = sub.add_parser("replay", help="CI gate: deterministically replay derived outputs and verify byte-identity")
    p_rep.add_argument("--inputs", type=Path, required=True, help="JSON bundle of replay inputs")
    p_rep.add_argument("--repo-root", type=Path, default=Path(__file__).resolve().parent.parent)
    p_rep.add_argument("--published-dir", type=Path)
    p_rep.add_argument("--audit-path", type=Path, default=None)

    p_cache = sub.add_parser("cache", help="Manage opt-in container image cache (for v0.3 Wave 2 / v0.4+)")
    cache_sub = p_cache.add_subparsers(dest="cache_cmd", required=True)
    p_ck = cache_sub.add_parser("key", help="Print host CPU signature and cache key for an adapter")
    p_ck.add_argument("--adapter-dir", type=Path, required=True)
    p_ck.add_argument("--environment-id", required=True)
    p_cp = cache_sub.add_parser("prune", help="Safely prune stale cached images respecting containers and leases")
    p_cp.add_argument("--runtime", choices=("docker", "podman"), default="docker")
    p_cp.add_argument("--cache-root", type=Path, default=None)
    p_cp.add_argument("--keep-per-engine", type=int, default=2)
    p_cp.add_argument("--dry-run", action="store_true")
    p_cv = cache_sub.add_parser("verify-archive", help="Fail-closed pre-load validation of a .tar.zst image archive")
    p_cv.add_argument("archive", type=Path)
    p_cv.add_argument("--expected-image-id", default=None)

    p_v4a = sub.add_parser("v04-audit", help="osb/4 Zero-All simulator-blind static SPICE & PDK graph audit")
    p_v4a.add_argument("--deck", type=Path, required=True)
    p_v4a.add_argument("--pdk", default="sky130")
    p_v4a.add_argument("--top-subckt", default=None)
    p_v4a.add_argument("--probe", action="append", default=[])
    p_v4a.add_argument("--declared-high-z", action="store_true")
    p_v4a.add_argument("--deck-id", default=None)
    p_v4a.add_argument("--out-json", type=Path, default=None)

    p_v4p = sub.add_parser("v04-plan", help="osb/4 Per-Deck Multi-Engine Interleaved AWS VM plan")
    p_v4p.add_argument("--campaign-id", required=True)
    p_v4p.add_argument("--suite-id", required=True)
    p_v4p.add_argument("--track", choices=("core", "large"), required=True)
    p_v4p.add_argument("--decks", required=True, help="Comma-separated deck IDs")
    p_v4p.add_argument("--engines", required=True, help="Comma-separated engine IDs")
    p_v4p.add_argument("--out-json", type=Path, default=None)

    p_v4r = sub.add_parser("v04-replay", help="osb/4 deterministic replay & raw-bytes published verification")
    p_v4r.add_argument("--inputs", type=Path, required=True)
    p_v4r.add_argument("--lineage", type=Path, default=Path(__file__).resolve().parent.parent / "LINEAGE.toml")
    p_v4r.add_argument("--published-dir", type=Path, default=None)

    p_v4vm = sub.add_parser("v04-run-vm", help="osb/4 unified guest VM runner (local worker or AWS m8a.2xlarge)")
    p_v4vm.add_argument("--manifest", type=Path, required=True)
    p_v4vm.add_argument("--campaign-id", required=True)
    p_v4vm.add_argument("--vm-id", required=True)
    p_v4vm.add_argument("--out-dir", type=Path, required=True)
    p_v4vm.add_argument("--work-dir", type=Path, required=True)
    p_v4vm.add_argument("--runtime", choices=("docker", "podman"), default="docker")
    p_v4vm.add_argument("--image-map", type=Path, required=True, help="JSON mapping engine_id -> container image")
    p_v4vm.add_argument("--pdk-dir", type=Path, default=None)
    p_v4vm.add_argument("--osdi-dir", type=Path, default=None)
    p_v4vm.add_argument("--pdk-stage-dir", type=Path, default=None)
    p_v4vm.add_argument("--decks", default=None, help="Optional comma-separated subset of deck IDs")
    p_v4vm.add_argument("--engines", default=None, help="Optional comma-separated roster override")
    p_v4vm.add_argument("--deck-cache-dir", type=Path, default=None)
    p_v4vm.add_argument("--phase-role", default="ALL_PHASES_INTERLEAVED")
    p_v4vm.add_argument("--prior-ref-waveforms", type=Path, default=None)
    p_v4vm.add_argument("--exec-wrapper", type=Path, default=None)
    p_v4vm.add_argument("--calib-bin", type=Path, required=True)
    p_v4vm.add_argument("--calib-quick", action="store_true")
    p_v4vm.add_argument("--threads", type=int, default=8)
    p_v4vm.add_argument("--cpus", type=int, default=8)
    p_v4vm.add_argument("--memory-gb", type=int, default=24)
    p_v4vm.add_argument("--timeout-s", type=int, default=None)
    p_v4vm.add_argument("--mandatory-self-conv", default=None, help="Comma-separated deck IDs requiring tmax/2")
    p_v4vm.add_argument("--repo-root", type=Path, default=Path(__file__).resolve().parent.parent)

    p_v4mc = sub.add_parser("v04-merge-core", help="Merge N osb/4 Core VM bundles into one campaign bundle")
    p_v4mc.add_argument("--vm-dir", type=Path, action="append", required=True)
    p_v4mc.add_argument("--out-dir", type=Path, required=True)
    p_v4mc.add_argument("--lineage", type=Path, default=Path(__file__).resolve().parent.parent / "LINEAGE.toml")
    p_v4mc.add_argument("--expected-decks", default=None, help="Optional comma-separated canonical deck list")

    p_v4ml = sub.add_parser("v04-merge-large", help="Merge osb/4 Large split-phase VM bundles")
    p_v4ml.add_argument("--campaign-id", required=True)
    p_v4ml.add_argument("--suite-id", required=True)
    p_v4ml.add_argument(
        "--bundles-json",
        type=Path,
        default=None,
        help="JSON list of per-deck phase bundle maps ([{PHASE_A_REFERENCE, PHASE_C_TIMED_EXCLUSIVE, ...}])",
    )
    p_v4ml.add_argument("--phase-a", type=Path, default=None, help="Single-deck convenience: PHASE_A_REFERENCE bundle")
    p_v4ml.add_argument("--phase-a2", type=Path, default=None, help="Single-deck convenience: PHASE_A2_SELFCONV bundle")
    p_v4ml.add_argument("--phase-b", type=Path, default=None, help="Single-deck convenience: PHASE_B_DEFAULT bundle")
    p_v4ml.add_argument("--phase-c", type=Path, default=None, help="Single-deck convenience: PHASE_C_TIMED_EXCLUSIVE bundle")
    p_v4ml.add_argument("--dedup-json", type=Path, default=None, help="Optional JSON default_same_as_recommended map")
    p_v4ml.add_argument("--quarantined-audits", type=Path, default=None, help="Optional JSON list of quarantined static audits")
    p_v4ml.add_argument("--out-dir", type=Path, required=True)
    p_v4ml.add_argument("--lineage", type=Path, default=Path(__file__).resolve().parent.parent / "LINEAGE.toml")

    args = p.parse_args(argv)

    if args.cmd == "admit":
        entries = load_ledger_with_phase1(args.ledger, args.phase1, args.oracle_registry)
        sel = select_verified_core_decks(entries, n_target=args.n_target, min_full_suite=args.min_full_suite)
        sel["looo_sensitivity"] = leave_one_oracle_out_sensitivity(entries, n_target=args.n_target)
        txt = json.dumps(sel, indent=2, sort_keys=True, allow_nan=False) + "\n"
        if args.out:
            args.out.write_text(txt, encoding="utf-8")
        else:
            sys.stdout.write(txt)
        return 0

    if args.cmd == "freeze-manifest":
        lock_commit = args.lock_commit
        if not lock_commit:
            lock_commit = subprocess.check_output(
                ["git", "-C", str(args.repo_root), "rev-parse", f"{args.lock_ref}^{{commit}}"],
                text=True,
            ).strip()
        _, oracle_raw, _ = load_oracle_registry_with_raw(args.oracle_registry)
        entries = load_ledger_with_phase1(args.ledger, args.phase1, args.oracle_registry)
        sel = select_verified_core_decks(entries, n_target=args.n_target, min_full_suite=args.min_full_suite)
        pdk_cfg = strict_json_loads(args.pdk_json.read_text(encoding="utf-8")) if args.pdk_json else None
        manifest = build_suite_manifest(
            entries, sel, oracle_raw, pdk_cfg,
            suite_id=args.suite_id, lock_ref=args.lock_ref, lock_commit=lock_commit,
        )
        audit_md = render_admission_audit(
            entries, sel, oracle_raw, lock_ref=args.lock_ref, lock_commit=lock_commit,
        )
        args.out_manifest.parent.mkdir(parents=True, exist_ok=True)
        args.out_manifest.write_bytes((json.dumps(manifest, indent=2, sort_keys=True, allow_nan=False) + "\n").encode("utf-8"))
        args.out_audit.parent.mkdir(parents=True, exist_ok=True)
        args.out_audit.write_bytes(audit_md.encode("utf-8"))
        print(f"OSB_FREEZE_MANIFEST_OK: {args.out_manifest} ({manifest['admitted_count']}/{manifest['locked_candidate_count']} admitted)")
        return 0

    if args.cmd == "collect":
        collect_campaign(
            manifest_path=args.manifest,
            ledger_path=args.ledger,
            phase1_path=args.phase1,
            oracle_registry_path=args.oracle_registry,
            ref_dir=args.ref_dir,
            pair_dirs=args.pair_dir,
            repo_root=args.repo_root,
            out_inputs_path=args.out_inputs,
            published_dir=args.published_dir,
            audit_rel_path=args.audit_rel_path,
            audit_out_path=args.audit_out,
            n_target=args.n_target,
            min_full_suite=args.min_full_suite,
            git_lock_ref=args.git_lock_ref,
        )
        print(f"OSB_COLLECT_OK: {args.out_inputs}")
        return 0

    if args.cmd == "diff":
        b = strict_json_loads(args.base.read_text(encoding="utf-8"))
        n = strict_json_loads(args.new.read_text(encoding="utf-8"))
        d = diff_campaigns(b, n)
        sys.stdout.write(render_diff_markdown(d) if args.markdown else json.dumps(d, indent=2, sort_keys=True, allow_nan=False) + "\n")
        return 0

    if args.cmd == "replay":
        inp = strict_json_loads(args.inputs.read_text(encoding="utf-8"))
        if "replay_inputs_schema" in inp:
            require(inp["replay_inputs_schema"] == REPLAY_INPUTS_SCHEMA,
                    f"unsupported replay_inputs_schema: {inp['replay_inputs_schema']!r}")
        ledger_p = _resolve_repo_path(inp["ledger_path"], args.repo_root)
        require(ledger_p is not None, "replay inputs missing ledger_path")
        rep = replay_campaign(
            meta=inp["meta"],
            ledger_path=ledger_p,
            phase1_path=_resolve_repo_path(inp.get("phase1_path"), args.repo_root),
            oracle_registry_path=_resolve_repo_path(inp.get("oracle_registry_path"), args.repo_root),
            adapters=inp["adapters"],
            adapter_commit_ts=inp["adapter_commit_ts"],
            ledger_lock_ts=int(inp["ledger_lock_ts"]),
            raw_pair_blocks=inp["raw_pair_blocks"],
            raw_verdicts_rec=inp["raw_verdicts_rec"],
            raw_verdicts_default=inp["raw_verdicts_default"],
            n_target=int(inp.get("n_target", 8)),
            min_full_suite=int(inp.get("min_full_suite", 6)),
            anchor_engine=str(inp.get("anchor_engine", "ngspice-47")),
        )
        if args.published_dir:
            assert_replay_matches_published(rep, args.published_dir, audit_path=args.audit_path)
            print("OSB_REPLAY_OK: byte-identical match with published artifacts")
        else:
            sys.stdout.write(rep["summary_md"])
        return 0

    if args.cmd == "cache":
        if args.cache_cmd == "key":
            import tomllib
            from .build import compute_engine_build_id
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

    if args.cmd == "v04-audit":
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

    if args.cmd == "v04-plan":
        from .aws_run_v04 import plan_osb4_vm_jobs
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

    if args.cmd == "v04-replay":
        from .v04_replay import replay_osb4_from_files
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

    if args.cmd == "v04-run-vm":
        from .v04_guest import run_osb4_guest_vm
        img_map = strict_json_loads(args.image_map.read_text(encoding="utf-8"))
        decks = [x.strip() for x in args.decks.split(",") if x.strip()] if args.decks else None
        engines = [x.strip() for x in args.engines.split(",") if x.strip()] if args.engines else None
        sc_decks = [x.strip() for x in args.mandatory_self_conv.split(",") if x.strip()] if args.mandatory_self_conv else None
        res = run_osb4_guest_vm(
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
        print(f"OSB4_VM_RUN_OK: vm_id={args.vm_id} out={args.out_dir}")
        return 0

    if args.cmd == "v04-merge-core":
        from .v04_campaign import merge_osb4_core_vm_bundles
        exp_decks = [x.strip() for x in args.expected_decks.split(",") if x.strip()] if args.expected_decks else None
        res = merge_osb4_core_vm_bundles(
            args.vm_dir, lineage_path=args.lineage, out_dir=args.out_dir, expected_deck_ids=exp_decks
        )
        print(f"OSB4_MERGE_CORE_OK: n_vms={res['campaign_manifest']['n_vms']} n_decks={res['campaign_manifest']['n_decks']} out={args.out_dir}")
        return 0

    if args.cmd == "v04-merge-large":
        from .v04_large_split import merge_osb4_large_phase_bundles
        if args.bundles_json is not None:
            require(
                args.phase_a is None and args.phase_c is None and args.phase_a2 is None and args.phase_b is None,
                "do not mix --bundles-json with --phase-a/--phase-a2/--phase-b/--phase-c",
            )
            deck_bundles = strict_json_loads(args.bundles_json.read_text(encoding="utf-8"))
        else:
            require(
                args.phase_a is not None and args.phase_c is not None,
                "v04-merge-large requires either --bundles-json or (--phase-a and --phase-c)",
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
        res = merge_osb4_large_phase_bundles(
            campaign_id=args.campaign_id,
            suite_id=args.suite_id,
            lineage_path=args.lineage,
            out_dir=args.out_dir,
            deck_phase_bundles=deck_bundles,
            default_same_as_recommended=dedup_map,
            quarantined_static_audits=q_audits,
        )
        print(f"OSB4_MERGE_LARGE_OK: out={args.out_dir}")
        return 0

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
