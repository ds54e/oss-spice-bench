# SPDX-License-Identifier: Apache-2.0
"""osb/3 raw evidence collector: Ref + Pair VM out_dirs -> replay_inputs.json + published artifacts."""
from __future__ import annotations

import hashlib
import json
import subprocess
import tomllib
from pathlib import Path
from typing import Any

from . import OSB_PROTOCOL_ID, OSB_SCHEMA_VERSION
from .audit import verify_manifest_matches_locked_evidence
from .replay import replay_campaign, write_published_artifacts
from .run import build_abba_schedule
from .schema import (
    canonical_json,
    is_valid_nonneg_number,
    is_valid_pos_number,
    load_ledger_with_phase1,
    load_oracle_registry_with_raw,
    require,
    sha256_canonical,
    strict_json_loads,
    validate_adapter_config,
)
from .score import select_verified_core_decks

REPLAY_INPUTS_SCHEMA = "osb3-replay-inputs/1"
ANCHOR_ENGINE = "ngspice-47"
_DECK_IDENTITY_KEYS = ("id", "url", "deck_sha256", "domain", "recipe", "supply_sources", "extra_includes")


def _file_sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _git(repo_root: Path, *args: str) -> str:
    return subprocess.check_output(["git", "-C", str(repo_root), *args], text=True).strip()


def verify_git_temporal_lock(
    repo_root: Path,
    engines: list[str],
    *,
    lock_ref: str = "v0.3-ledger-lock",
    ledger_rel: str | None = None,
    oracle_registry_rel: str | None = None,
) -> tuple[dict[str, int], int]:
    """Extract & cryptographically verify Temporal Lock directly from non-shallow Git history."""
    is_shallow = _git(repo_root, "rev-parse", "--is-shallow-repository")
    require(is_shallow == "false", "Git repository is shallow; Temporal Lock requires fetch-depth: 0")

    lock_commit = _git(repo_root, "rev-parse", f"{lock_ref}^{{commit}}")
    ledger_lock_ts = int(_git(repo_root, "show", "-s", "--format=%ct", lock_commit))

    adapter_commit_ts: dict[str, int] = {}
    for eng in sorted(engines):
        rel = f"simulators/{eng}/adapter.toml"
        cur_blob = _git(repo_root, "hash-object", str(repo_root / rel))
        lock_blob = _git(repo_root, "rev-parse", f"{lock_commit}:{rel}")
        require(
            cur_blob == lock_blob,
            f"Temporal Lock violation: {rel} blob ({cur_blob[:12]}) differs from {lock_ref} ({lock_blob[:12]})",
        )
        last_commit = _git(repo_root, "log", "-1", "--format=%H", lock_commit, "--", rel)
        require(bool(last_commit), f"missing git history for {rel}")
        subprocess.run(
            ["git", "-C", str(repo_root), "merge-base", "--is-ancestor", last_commit, lock_commit],
            check=True,
        )
        adapter_commit_ts[eng] = int(_git(repo_root, "show", "-s", "--format=%ct", last_commit))

    for locked_rel in (ledger_rel, oracle_registry_rel):
        if locked_rel:
            cur_b = _git(repo_root, "hash-object", str(repo_root / locked_rel))
            lock_b = _git(repo_root, "rev-parse", f"{lock_commit}:{locked_rel}")
            require(
                cur_b == lock_b,
                f"Locked ledger/registry modified since {lock_ref}: {locked_rel}",
            )

    return adapter_commit_ts, ledger_lock_ts


def _verify_ref_complete_done(ref_dir: Path, expected_manifest_sha: str, expected_campaign_id: str) -> dict[str, Any]:
    done_p = ref_dir / "complete.done"
    require(done_p.is_file(), f"missing ref complete.done in {ref_dir}")
    done = strict_json_loads(done_p.read_text(encoding="utf-8"))
    require(done.get("mode") == "ref", f"{done_p}: expected mode=='ref'")
    require(done.get("campaign_id") == expected_campaign_id, f"{done_p}: campaign_id mismatch")
    require(done.get("manifest_sha256") == expected_manifest_sha, f"{done_p}: manifest_sha256 mismatch")

    ref_gz = ref_dir / "ref_state_v03.json.gz"
    anchor_def = ref_dir / "anchor_default.json"
    ref_meta = ref_dir / "ref_meta.json"
    require(ref_gz.is_file() and anchor_def.is_file() and ref_meta.is_file(),
            f"{ref_dir}: missing ref artifacts")
    require(_file_sha256(ref_gz) == done["ref_state_sha256"], f"{ref_dir}: ref_state SHA mismatch")
    require(_file_sha256(anchor_def) == done["anchor_default_sha256"], f"{ref_dir}: anchor_default SHA mismatch")
    require(_file_sha256(ref_meta) == done["ref_meta_sha256"], f"{ref_dir}: ref_meta SHA mismatch")
    return done


def _verify_pair_complete_done(
    pair_dir: Path,
    expected_manifest_sha: str,
    expected_ref_sha: str,
    expected_campaign_id: str,
) -> tuple[dict[str, Any], dict[str, Any], list[dict[str, Any]]]:
    done_p = pair_dir / "complete.done"
    require(done_p.is_file(), f"missing pair complete.done in {pair_dir}")
    done = strict_json_loads(done_p.read_text(encoding="utf-8"))
    require(done.get("mode") == "pair", f"{done_p}: expected mode=='pair'")
    require(done.get("campaign_id") == expected_campaign_id, f"{done_p}: campaign_id mismatch")
    require(done.get("manifest_sha256") == expected_manifest_sha, f"{done_p}: manifest_sha256 mismatch")
    require(done.get("ref_state_sha256") == expected_ref_sha, f"{done_p}: ref_state_sha256 mismatch")

    meta_p = pair_dir / "run_meta.json"
    require(meta_p.is_file(), f"{pair_dir}: missing run_meta.json")
    require(_file_sha256(meta_p) == done["run_meta_sha256"], f"{pair_dir}: run_meta SHA mismatch")
    meta = strict_json_loads(meta_p.read_text(encoding="utf-8"))
    require(meta.get("engine_id") == done.get("engine_id"), f"{pair_dir}: engine_id mismatch in run_meta")
    require(meta.get("vm_id") == done.get("vm_id"), f"{pair_dir}: vm_id mismatch in run_meta")

    rows_dir = pair_dir / "rows"
    require(rows_dir.is_dir(), f"{pair_dir}: missing rows/")
    actual_rows = {p.name: _file_sha256(p) for p in sorted(rows_dir.iterdir()) if p.is_file()}
    require(actual_rows == done["rows_sha256"], f"{pair_dir}: rows SHA manifest mismatch")

    wf_dir = pair_dir / "waveforms"
    actual_wf = (
        {p.name: _file_sha256(p) for p in sorted(wf_dir.iterdir()) if p.is_file()}
        if wf_dir.is_dir() else {}
    )
    require(actual_wf == done["waveforms_sha256"], f"{pair_dir}: waveforms SHA manifest mismatch")

    blocks = [strict_json_loads((rows_dir / name).read_text(encoding="utf-8")) for name in sorted(actual_rows)]
    return done, meta, blocks


def _validate_block_abba_raw_runs(blk: dict[str, Any], anchor_engine: str) -> tuple[str, dict[str, float | None], str, dict[str, float | None], str]:
    """Re-verify raw_runs schedule & reconstruct verdicts from raw evidence (never blindly trusting summary flags).

    Returns: (contestant_status, contestant_q, anchor_status, anchor_q, timing_status)
    """
    cont = blk["engine_id"]
    repeats = int(blk.get("repeats", 4))
    sched = build_abba_schedule(anchor_engine, cont, repeats=repeats)
    raw = blk.get("raw_runs")
    require(isinstance(raw, list) and len(raw) > 0, f"{cont}/{blk['deck_id']}: empty raw_runs")

    # Separate optional trailing standalone run from ABBA prefix
    has_standalone = raw[-1].get("phase") == "standalone"
    abba_runs = raw[:-1] if has_standalone else raw
    require(len(abba_runs) <= len(sched), f"{cont}/{blk['deck_id']}: raw_runs exceeds ABBA schedule")

    anchor_walls: list[float] = []
    cont_walls: list[float] = []
    first_fail_eng: str | None = None
    first_fail_status: str | None = None

    for idx, (run, step) in enumerate(zip(abba_runs, sched)):
        require(
            run.get("phase") == step["phase"]
            and run.get("pair_index") == step["pair_index"]
            and run.get("engine_id") == step["engine_id"],
            f"{cont}/{blk['deck_id']}: ABBA order violation at step {idx}",
        )
        st = str(run.get("status") or "CRASH")
        if st != "PASS":
            require(idx == len(abba_runs) - 1, f"{cont}/{blk['deck_id']}: ABBA continued after failure at step {idx}")
            first_fail_eng = step["engine_id"]
            first_fail_status = st
            break
        if step["phase"] == "measured":
            w = run.get("wall_s")
            require(is_valid_pos_number(w), f"{cont}/{blk['deck_id']}: non-positive wall_s on PASS at step {idx}")
            if step["engine_id"] == anchor_engine:
                anchor_walls.append(float(w))
            else:
                cont_walls.append(float(w))

    if has_standalone:
        st_run = raw[-1]
        require(st_run.get("engine_id") == cont, f"{cont}/{blk['deck_id']}: standalone run must be contestant")
        require(first_fail_eng == anchor_engine, f"{cont}/{blk['deck_id']}: standalone allowed only after anchor failure")
        require(all(r["engine_id"] != cont for r in abba_runs),
                f"{cont}/{blk['deck_id']}: standalone forbidden if contestant already ran")

    cont_runs = [r for r in raw if r["engine_id"] == cont]
    anchor_runs = [r for r in raw if r["engine_id"] == anchor_engine]

    def _worst_q(runs: list[dict[str, Any]]) -> dict[str, float | None]:
        out: dict[str, float | None] = {}
        for r in runs:
            pq = r.get("per_oracle_q") or {}
            for oid, q in pq.items():
                if oid not in out:
                    out[oid] = float(q) if is_valid_nonneg_number(q) else None
                elif out[oid] is None or not is_valid_nonneg_number(q):
                    out[oid] = None
                else:
                    out[oid] = max(float(out[oid]), float(q))
        return out

    cont_q = _worst_q(cont_runs)
    anchor_q = _worst_q(anchor_runs)

    # Reconstruct statuses strictly from raw_runs
    cont_fails = [str(r.get("status") or "CRASH") for r in cont_runs if r.get("status") != "PASS"]
    anchor_fails = [str(r.get("status") or "CRASH") for r in anchor_runs if r.get("status") != "PASS"]

    cont_status = cont_fails[0] if cont_fails else ("PASS" if cont_runs else "INFRA_ERROR")
    anchor_status = anchor_fails[0] if anchor_fails else ("PASS" if anchor_runs else "NOT_RUN")

    if first_fail_eng is None and len(abba_runs) == len(sched) and len(anchor_walls) == repeats and len(cont_walls) == repeats:
        timing_status = "ANCHORED_PAIR"
        require(
            [float(x) for x in blk.get("anchor_walls_s") or []] == anchor_walls
            and [float(x) for x in blk.get("contestant_walls_s") or []] == cont_walls,
            f"{cont}/{blk['deck_id']}: summarized walls diverge from raw_runs",
        )
    elif cont_status == "PASS" and first_fail_eng == anchor_engine:
        timing_status = "UNANCHORED_PASS"
    else:
        timing_status = "FAILED"

    return cont_status, cont_q, anchor_status, anchor_q, timing_status


def _canary_passed(canary_obj: Any) -> bool:
    if isinstance(canary_obj, dict):
        return canary_obj.get("status") == "PASS"
    return bool(canary_obj)


def _rel_if_inside(path: Path | None, repo_root: Path) -> str | None:
    if path is None:
        return None
    rp = path.resolve()
    rr = repo_root.resolve()
    return str(rp.relative_to(rr)) if rp.is_relative_to(rr) else str(path)


def collect_campaign(
    *,
    manifest_path: Path,
    ledger_path: Path,
    phase1_path: Path | None,
    oracle_registry_path: Path | None,
    ref_dir: Path,
    pair_dirs: list[Path],
    repo_root: Path,
    out_inputs_path: Path,
    published_dir: Path | None = None,
    audit_rel_path: str | None = None,
    audit_out_path: Path | None = None,
    expected_engines: list[str] | None = None,
    anchor_engine: str = ANCHOR_ENGINE,
    n_target: int = 8,
    min_full_suite: int = 6,
    git_lock_ref: str | None = "v0.3-ledger-lock",
    adapter_commit_ts_override: dict[str, int] | None = None,
    ledger_lock_ts_override: int | None = None,
) -> dict[str, Any]:
    """Assemble verified Ref + Pair raw evidence into replay_inputs.json and Layer-2/3 published outputs."""
    manifest = strict_json_loads(manifest_path.read_text(encoding="utf-8"))
    msha = sha256_canonical(manifest)

    # 1. Verify Ref output + immutable ledger + recomputed oracle_id + exact manifest deck recipe identity
    ref_meta = strict_json_loads((ref_dir / "ref_meta.json").read_text(encoding="utf-8"))
    campaign_id = ref_meta["campaign_id"]
    ref_done = _verify_ref_complete_done(ref_dir, msha, campaign_id)
    ref_sha = ref_done["ref_state_sha256"]
    anchor_def_blob = strict_json_loads((ref_dir / "anchor_default.json").read_text(encoding="utf-8"))

    recomputed_oracle_id = manifest["oracle_id"]
    if oracle_registry_path is not None:
        _, _, recomputed_oracle_id = load_oracle_registry_with_raw(oracle_registry_path)
        require(
            manifest.get("oracle_id") == recomputed_oracle_id,
            f"manifest oracle_id ({manifest.get('oracle_id')}) != recomputed ({recomputed_oracle_id})",
        )

    ledger_entries = load_ledger_with_phase1(ledger_path, phase1_path, oracle_registry_path)
    admission = select_verified_core_decks(ledger_entries, n_target=n_target, min_full_suite=min_full_suite)
    admitted_ids = list(admission["admitted_ids"])
    manifest_deck_ids = [d["id"] for d in manifest["decks"]]
    require(sorted(manifest_deck_ids) == sorted(admitted_ids),
            f"manifest decks {manifest_deck_ids} != deterministic admission {admitted_ids}")

    ledger_by_id = {e["id"]: e for e in ledger_entries}
    for md in manifest["decks"]:
        cid = md["id"]
        le = ledger_by_id[cid]
        expected_agree = sorted(admission["dispositions"][cid]["agreeing_oracles"])
        require(sorted(md["agreeing_oracles"]) == expected_agree,
                f"manifest agreeing_oracles mismatch for {cid}: {md['agreeing_oracles']} != {expected_agree}")
        for k in _DECK_IDENTITY_KEYS:
            if k in le:
                require(md.get(k) == le.get(k),
                        f"manifest deck {cid!r} field {k!r} diverges from locked ledger")

    # 2. Verify every Pair VM complete.done & gather raw blocks
    seen_engines: set[str] = set()
    pair_metas: dict[str, dict[str, Any]] = {}
    all_blocks: list[dict[str, Any]] = []
    anchor_vm_verdicts: dict[str, list[tuple[str, dict[str, float | None], bool]]] = {d: [] for d in admitted_ids}

    for pdir in pair_dirs:
        _, pmeta, blocks = _verify_pair_complete_done(pdir, msha, ref_sha, campaign_id)
        eng = pmeta["engine_id"]
        require(eng != anchor_engine, f"Pair VM {pdir} cannot have contestant == anchor {anchor_engine!r}")
        require(eng not in seen_engines, f"duplicate Pair VM evidence for engine {eng!r}")
        seen_engines.add(eng)
        pair_metas[eng] = pmeta

        seen_decks: set[str] = set()
        anchor_canary_ok = _canary_passed(pmeta.get("canary", {}).get("anchor_recommended"))
        for blk in blocks:
            did = blk["deck_id"]
            require(did in admitted_ids, f"unexpected deck {did!r} in {pdir}")
            require(did not in seen_decks, f"duplicate deck {did!r} for {eng} in {pdir}")
            require(blk["engine_id"] == eng, f"block engine_id mismatch in {pdir}/{did}")
            seen_decks.add(did)

            cont_st, cont_q, anch_st, anch_q, timing_st = _validate_block_abba_raw_runs(blk, anchor_engine)
            # Track anchor across ALL Pair VMs for deck-level eligibility
            if not anchor_canary_ok:
                anchor_vm_verdicts[did].append(("CANARY_DISQUALIFIED", {}, False))
            elif anch_st != "NOT_RUN":
                anchor_vm_verdicts[did].append((anch_st, anch_q, True))

            all_blocks.append({
                "blk": blk,
                "meta": pmeta,
                "cont_status": cont_st,
                "cont_q": cont_q,
                "timing_status": timing_st,
            })

        require(seen_decks == set(admitted_ids),
                f"{eng}: missing admitted decks {sorted(set(admitted_ids) - seen_decks)}")

    all_engines = sorted(seen_engines | {anchor_engine})
    if expected_engines is not None:
        require(sorted(expected_engines) == all_engines,
                f"expected engines {sorted(expected_engines)} != collected {all_engines}")

    # 3. Deck-level Anchor aggregation FIRST (if anchor failed/canary-failed on ANY VM for deck d -> deck d unanchored!)
    anchor_ref_rec_ok = _canary_passed(anchor_def_blob.get("canary", {}).get("recommended"))
    anchor_ref_def_ok = _canary_passed(anchor_def_blob.get("canary", {}).get("default"))

    anchor_deck_valid: dict[str, bool] = {}
    raw_verdicts_rec: list[dict[str, Any]] = []
    raw_verdicts_default: list[dict[str, Any]] = []

    for did in sorted(admitted_ids):
        obs = anchor_vm_verdicts[did]
        if not anchor_ref_rec_ok or any(not cok for _, _, cok in obs):
            anchor_deck_valid[did] = False
            raw_verdicts_rec.append({
                "engine_id": anchor_engine, "deck_id": did, "status": "CANARY_DISQUALIFIED", "per_oracle_q": {},
            })
            continue
        non_pass = [st for st, _, _ in obs if st != "PASS"]
        if not obs or non_pass:
            anchor_deck_valid[did] = False
            raw_verdicts_rec.append({
                "engine_id": anchor_engine,
                "deck_id": did,
                "status": non_pass[0] if non_pass else "INFRA_ERROR",
                "per_oracle_q": {},
            })
            continue
        # Unanimous PASS across all Pair VMs where anchor ran -> merge worst-case per_oracle_q
        merged_aq: dict[str, float | None] = {}
        for _, qd, _ in obs:
            for oid, q in qd.items():
                if oid not in merged_aq:
                    merged_aq[oid] = q
                elif merged_aq[oid] is None or q is None:
                    merged_aq[oid] = None
                else:
                    merged_aq[oid] = max(merged_aq[oid], q)
        anchor_deck_valid[did] = True
        raw_verdicts_rec.append({
            "engine_id": anchor_engine, "deck_id": did, "status": "PASS", "per_oracle_q": merged_aq,
        })

    # Anchor 1-shot DEFAULT verdicts from Ref VM
    anchor_def_by_deck = {r["deck_id"]: r for r in anchor_def_blob.get("rows", [])}
    require(set(anchor_def_by_deck) == set(admitted_ids), "anchor_default.json missing admitted decks")
    for did in sorted(admitted_ids):
        r = anchor_def_by_deck[did]
        if not anchor_ref_def_ok:
            raw_verdicts_default.append({
                "engine_id": anchor_engine, "deck_id": did, "status": "CANARY_DISQUALIFIED", "per_oracle_q": {},
            })
        else:
            raw_verdicts_default.append({
                "engine_id": anchor_engine,
                "deck_id": did,
                "status": r["status"],
                "per_oracle_q": r.get("per_oracle_q") or {},
            })

    # 4. Build contestant verdicts (applying default/recommended Canary independently!) & anchored pair blocks
    raw_pair_blocks: list[dict[str, Any]] = []
    for item in all_blocks:
        blk = item["blk"]
        pmeta = item["meta"]
        eng = blk["engine_id"]
        did = blk["deck_id"]
        c_rec_ok = _canary_passed(pmeta.get("canary", {}).get("recommended"))
        c_def_ok = _canary_passed(pmeta.get("canary", {}).get("default"))

        rec_status = item["cont_status"] if c_rec_ok else "CANARY_DISQUALIFIED"
        rec_q = item["cont_q"] if c_rec_ok else {}
        raw_verdicts_rec.append({
            "engine_id": eng,
            "deck_id": did,
            "status": rec_status,
            "per_oracle_q": rec_q,
            "short_runtime": bool(blk.get("short_runtime")),
        })

        drow = blk.get("default_row") or {"status": "INFRA_ERROR"}
        def_status = str(drow.get("status") or "INFRA_ERROR") if c_def_ok else "CANARY_DISQUALIFIED"
        def_q = (drow.get("per_oracle_q") or {}) if c_def_ok else {}
        raw_verdicts_default.append({
            "engine_id": eng,
            "deck_id": did,
            "status": def_status,
            "per_oracle_q": def_q,
        })

        # Only genuinely anchored blocks on decks where anchor passed ALL VMs enter timing normalization!
        effective_timing = item["timing_status"]
        if not c_rec_ok:
            effective_timing = "FAILED"
        elif not anchor_deck_valid.get(did, False) and effective_timing == "ANCHORED_PAIR":
            effective_timing = "UNANCHORED_PASS"

        if effective_timing == "ANCHORED_PAIR":
            raw_pair_blocks.append({
                "deck_id": did,
                "engine_id": eng,
                "vm_id": blk["vm_id"],
                "timing_status": "ANCHORED_PAIR",
                "anchor_walls_s": blk["anchor_walls_s"],
                "contestant_walls_s": blk["contestant_walls_s"],
            })

    # 5. Load adapters & Git-verified Temporal Lock
    adapters: dict[str, dict[str, Any]] = {}
    for eng in all_engines:
        ap = repo_root / "simulators" / eng / "adapter.toml"
        cfg = tomllib.loads(ap.read_text(encoding="utf-8"))
        validate_adapter_config(cfg)
        adapters[eng] = cfg

    lock_commit = manifest.get("lock_commit") or ""
    if adapter_commit_ts_override is not None and ledger_lock_ts_override is not None:
        adapter_commit_ts = dict(adapter_commit_ts_override)
        ledger_lock_ts = int(ledger_lock_ts_override)
    else:
        require(git_lock_ref is not None, "git_lock_ref required for Temporal Lock verification")
        resolved_commit = _git(repo_root, "rev-parse", f"{git_lock_ref}^{{commit}}")
        if lock_commit:
            require(resolved_commit == lock_commit,
                    f"manifest lock_commit ({lock_commit}) != git {git_lock_ref} ({resolved_commit})")
        lock_commit = resolved_commit
        l_rel = str(ledger_path.resolve().relative_to(repo_root.resolve())) if ledger_path.resolve().is_relative_to(repo_root.resolve()) else None
        o_rel = str(oracle_registry_path.resolve().relative_to(repo_root.resolve())) if (oracle_registry_path and oracle_registry_path.resolve().is_relative_to(repo_root.resolve())) else None
        adapter_commit_ts, ledger_lock_ts = verify_git_temporal_lock(
            repo_root, all_engines, lock_ref=git_lock_ref, ledger_rel=l_rel, oracle_registry_rel=o_rel,
        )

    campaign_build_id = sha256_canonical({
        eng: (pair_metas[eng]["provenance"][eng]["engine_build_id"] if eng in pair_metas
              else ref_meta["provenance"][eng]["engine_build_id"])
        for eng in all_engines
    })
    meta = {
        "schema_version": OSB_SCHEMA_VERSION,
        "protocol_id": OSB_PROTOCOL_ID,
        "suite_id": manifest["suite_id"],
        "oracle_id": recomputed_oracle_id,
        "environment_id": ref_meta["environment_id"],
        "engine_build_id": campaign_build_id,
        "campaign_id": campaign_id,
        "manifest_sha256": msha,
        "ref_state_sha256": ref_sha,
        "lock_ref": git_lock_ref or manifest.get("lock_ref") or "v0.3-ledger-lock",
        "lock_commit": lock_commit,
        "audit_rel_path": audit_rel_path,
    }

    replay_inputs = {
        "replay_inputs_schema": REPLAY_INPUTS_SCHEMA,
        "meta": meta,
        "ledger_path": _rel_if_inside(ledger_path, repo_root),
        "phase1_path": _rel_if_inside(phase1_path, repo_root),
        "oracle_registry_path": _rel_if_inside(oracle_registry_path, repo_root),
        "adapters": adapters,
        "adapter_commit_ts": adapter_commit_ts,
        "ledger_lock_ts": ledger_lock_ts,
        "anchor_engine": anchor_engine,
        "n_target": n_target,
        "min_full_suite": min_full_suite,
        "raw_pair_blocks": raw_pair_blocks,
        "raw_verdicts_rec": raw_verdicts_rec,
        "raw_verdicts_default": raw_verdicts_default,
    }
    out_inputs_path.parent.mkdir(parents=True, exist_ok=True)
    out_inputs_path.write_text(json.dumps(replay_inputs, indent=2, sort_keys=True, allow_nan=False) + "\n", encoding="utf-8")

    replayed = replay_campaign(
        meta=meta,
        ledger_path=ledger_path,
        phase1_path=phase1_path,
        oracle_registry_path=oracle_registry_path,
        adapters=adapters,
        adapter_commit_ts=adapter_commit_ts,
        ledger_lock_ts=ledger_lock_ts,
        raw_pair_blocks=raw_pair_blocks,
        raw_verdicts_rec=raw_verdicts_rec,
        raw_verdicts_default=raw_verdicts_default,
        n_target=n_target,
        min_full_suite=min_full_suite,
        anchor_engine=anchor_engine,
        audit_rel_path=audit_rel_path,
    )
    if published_dir is not None:
        write_published_artifacts(replayed, published_dir, audit_out_path=audit_out_path)
    return replayed
