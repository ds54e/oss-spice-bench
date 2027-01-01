# SPDX-License-Identifier: Apache-2.0
"""Comprehensive unit & integration tests for clean-slate osb/3 core, collect, replay, and AWS safety."""
import hashlib
import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from osb import OSB_PROTOCOL_ID, OSB_SCHEMA_VERSION
from osb.__main__ import main as osb_cli_main
from osb.aws_campaign import (
    build_m8a_guest_script,
    build_m8a_userdata_watchdog,
    check_m8a_budget,
)
from osb.aws_run_v03 import (
    build_ec2_run_instances_args,
    launch_and_run_m8a_vm,
    make_client_token,
    reserve_budget_atomically,
)
from osb.build import UNIFORM_BASE_IMAGE, compute_engine_build_id
from osb.cache import (
    CACHE_SCHEMA_VERSION,
    assert_cache_allowed,
    classify_s3_cache_state,
    compute_image_cache_key,
    ensure_engine_image,
    inspect_and_validate_image_archive,
    is_image_leased,
    load_hmac_keyring,
    parse_cpuinfo_signature,
    prune_local_cache,
    resolve_lock_and_lease_paths,
    sign_cache_meta,
    validate_compiler_probe,
    verify_cache_meta,
    write_s3_cache_plan,
)
from osb.collect import collect_campaign, verify_git_temporal_lock
from osb.diff import diff_campaigns, render_diff_markdown
from osb.replay import assert_replay_matches_published, replay_campaign, write_published_artifacts
from osb.run import build_abba_schedule, run_pair_deck_block, write_pair_evidence
from osb.schema import (
    canonical_json,
    load_ledger_with_phase1,
    sha256_canonical,
    strict_json_loads,
    validate_adapter_config,
    validate_ledger_entry,
    validate_temporal_lock,
)
from osb.score import (
    evaluate_oracle_consensus,
    normalize_cross_vm_timings,
    select_verified_core_decks,
    worst_case_accuracy_q,
)
from osb.v03_exec import (
    _engine_threads,
    _map_container_status,
    _score_v02_dispatch,
    _verify_ref_pairwise_agreement,
)
from osb.verify import extract_max_q_fraction, score_against_all_oracles


def _cand(cid, bucket, org, lineage, origin="REAL_RC_PEX", oracles=None, pairs=None, sha_digit="a",
          include_phase1=True, static_rejected=False):
    rec = {
        "id": cid,
        "bucket": bucket,
        "origin": origin,
        "spdx_license": "Apache-2.0",
        "stimulus_origin": "upstream_tb",
        "org": org,
        "lineage_id": lineage,
        "repository": f"https://github.com/{org}/{cid}",
        "commit": sha_digit * 40,
        "source": f"pex/{cid}.spice",
        "url": f"https://raw.githubusercontent.com/{org}/{cid}/{sha_digit*40}/pex/{cid}.spice",
        "deck_sha256": sha_digit * 64,
        "domain": "analog",
        "recipe": {
            "analysis": "sim",
            "nodes": 10,
            "pex": True,
            "tmax_s": 1e-9,
            "stop_s": 1e-7,
            "stimulus": "{asset}",
            "score": {"vectors": ["v(out)"]},
        },
        "supply_sources": [],
        "extra_includes": [],
        "phase0": {"floor_oracle": "ngspice-47", "horizon_adjustments": 1},
    }
    if static_rejected:
        rec["static_rejected"] = True
        rec["static_reject_reason"] = "upstream_bug"
        rec["phase1"] = {"oracles": {}, "pairwise_max_q": {}}
    elif include_phase1:
        rec["phase1"] = {
            "oracles": oracles or {
                "ngspice-47": {"status": "SELF_CONVERGED", "backend": "bsim4_ng"},
                "xyce": {"status": "SELF_CONVERGED", "backend": "bsim4_xyce"},
                "ohmic": {"status": "SELF_CONVERGED", "backend": "bsim4_ohmic"},
            },
            "pairwise_max_q": pairs or {
                "ngspice-47|xyce": 0.05,
                "ngspice-47|ohmic": 0.08,
                "ohmic|xyce": 0.09,
            },
        }
    else:
        rec["phase1"] = {"oracles": {}, "pairwise_max_q": {}}
    return rec


def _adapter(eng, flags=None):
    return {
        "engine_id": eng,
        "spdx_license": "Apache-2.0",
        "build_mode": "source_native",
        "pinned_commit": "1" * 40,
        "profiles": {
            "default": {"flags": []},
            "core_recommended": {
                "flags": flags or [],
                "profile_origin": "upstream_documented",
                "help_doc_ref": f"{eng} --help",
            },
        },
    }


def _file_sha256(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


class TestOSB3Core(unittest.TestCase):
    def test_zero_zams_and_temporal_lock_guards(self):
        bad_p0 = _cand("c1", "ANALOG_POWER", "org1", "lin1")
        bad_p0["phase0"]["floor_oracle"] = "zams"
        with self.assertRaisesRegex(ValueError, "Zams is forbidden"):
            validate_ledger_entry(bad_p0)

        bad_p1 = _cand("c2", "ANALOG_POWER", "org1", "lin1")
        bad_p1["phase1"]["oracles"]["zams"] = {"status": "SELF_CONVERGED", "backend": "osdi"}
        with self.assertRaisesRegex(ValueError, "Zams is strictly forbidden"):
            validate_ledger_entry(bad_p1)

        bad_adp = _adapter("zams", ["--preset", "vx"])
        bad_adp["per_deck_overrides"] = {"d1": ["--preset", "ax"]}
        with self.assertRaisesRegex(ValueError, "per-deck overrides"):
            validate_adapter_config(bad_adp)

        validate_temporal_lock({"zams": 100, "ohmic": 150}, ledger_lock_ts=200)
        with self.assertRaisesRegex(ValueError, "Temporal Lock violation"):
            validate_temporal_lock({"zams": 201, "ohmic": 150}, ledger_lock_ts=200)

    def test_strict_json_and_switching_bool_diagnostics(self):
        # Reject NaN, Infinity, duplicate keys
        with self.assertRaisesRegex(ValueError, "non-standard JSON"):
            strict_json_loads('{"x": Infinity}')
        with self.assertRaisesRegex(ValueError, "non-standard JSON"):
            strict_json_loads('{"x": NaN}')
        with self.assertRaisesRegex(ValueError, "duplicate JSON"):
            strict_json_loads('{"a": 1, "a": 2}')
        with self.assertRaises(ValueError):
            canonical_json({"x": float("inf")})

        # Codex R3 regression: legitimate switching bool diagnostics MUST PASS!
        sw_verdict = {
            "status": "PASS",
            "metrics": {
                "v(out)": {
                    "bits_match": True,
                    "crossings_match": True,
                    "edge_pct_of_gate": 12.5,
                },
                "_supply": {"i(vdd)": {"pct_of_gate": 4.0}},
            },
        }
        self.assertAlmostEqual(extract_max_q_fraction(sw_verdict), 0.125)

        # Missing / None / bool / negative gate metrics MUST fail closed to None (never 0.0 or inf!)
        self.assertIsNone(extract_max_q_fraction({"status": "PASS", "metrics": {}}))
        self.assertIsNone(extract_max_q_fraction({"status": "PASS", "metrics": {"v(x)": {"rmse_pct_of_gate": None}}}))
        self.assertIsNone(extract_max_q_fraction({"status": "PASS", "metrics": {"v(x)": {"rmse_pct_of_gate": True}}}))
        self.assertIsNone(extract_max_q_fraction({"status": "PASS", "metrics": {"_supply": {"i(vdd)": {"pct_of_gate": None}}}}))
        self.assertIsNone(worst_case_accuracy_q({"ngspice-47": None, "ohmic": 0.1}, ["ngspice-47", "ohmic"]))
        self.assertIsNone(worst_case_accuracy_q({"ngspice-47": False}, ["ngspice-47"]))
        self.assertIsNone(worst_case_accuracy_q({"ngspice-47": -0.01}, ["ngspice-47"]))

    def test_binary_mechanical_oracle_refutation_and_strict_pairs(self):
        oracles = {
            "ngspice-47": {"status": "SELF_CONVERGED", "backend": "ng"},
            "xyce": {"status": "SELF_CONVERGED", "backend": "xyce"},
            "ohmic": {"status": "SELF_CONVERGED", "backend": "ohmic"},
        }
        pairs = {"ngspice-47|xyce": 0.04, "ngspice-47|ohmic": 0.25, "ohmic|xyce": 0.24}
        res = evaluate_oracle_consensus(oracles, pairs)
        self.assertEqual(res["verdict"], "ORACLE_DISPUTED")
        self.assertEqual(len(res["dispute_pairs"]), 2)

        # Reject bool, negative, numeric string, and duplicate unordered keys
        two_o = {"ngspice-47": oracles["ngspice-47"], "ohmic": oracles["ohmic"]}
        for bad_val in (False, True, -0.05, "0.05", float("nan"), None):
            with self.assertRaises(ValueError):
                evaluate_oracle_consensus(two_o, {"ngspice-47|ohmic": bad_val})
        with self.assertRaisesRegex(ValueError, "duplicate unordered"):
            evaluate_oracle_consensus(two_o, {"ngspice-47|ohmic": 0.05, "ohmic|ngspice-47": 0.05})

        res1 = evaluate_oracle_consensus({"ngspice-47": {"status": "SELF_CONVERGED", "backend": "ng"}}, {})
        self.assertEqual(res1["verdict"], "SINGLE_ORACLE")

    def test_5bucket_selection_lineage_org_and_rc_priority(self):
        entries = [
            _cand("rf-c", "RF_BICMOS_PLL", "org1", "l1", origin="REAL_C_PEX", sha_digit="1"),
            _cand("rf-rc", "RF_BICMOS_PLL", "org2", "l2", origin="REAL_RC_PEX", sha_digit="2"),
            _cand("dc-1", "DATA_CONVERTER", "org3", "l3", origin="REAL_RC_PEX", sha_digit="3"),
            _cand("an-1", "ANALOG_POWER", "org4", "l4", origin="REAL_RC_PEX", sha_digit="4"),
            _cand("an-dup-lin", "ANALOG_POWER", "org9", "l4", origin="REAL_RC_PEX", sha_digit="5"),
            _cand("ms-1", "MIXED_SIGNAL_TIMING", "org5", "l5", origin="REAL_RC_PEX", sha_digit="6"),
            _cand("dm-1", "DIGITAL_MEMORY_MUX", "org6", "l6", origin="REAL_RC_PEX", sha_digit="7"),
            _cand("dc-2", "DATA_CONVERTER", "org7", "l7", origin="REAL_RC_PEX", sha_digit="8"),
            _cand("ms-2", "MIXED_SIGNAL_TIMING", "org8", "l8", origin="REAL_RC_PEX", sha_digit="9"),
            _cand("an-extra", "ANALOG_POWER", "org10", "l10", origin="REAL_RC_PEX", sha_digit="a"),
        ]
        sel = select_verified_core_decks(entries, n_target=8)
        self.assertEqual(sel["n_admitted"], 8)
        self.assertEqual(sel["org_cap_used"], 1)
        self.assertEqual(sel["admitted_ids"][0], "rf-rc")
        self.assertEqual(sel["dispositions"]["an-dup-lin"]["status"], "DEFERRED_LINEAGE_CAP")
        self.assertEqual(sel["dispositions"]["ms-2"]["status"], "DEFERRED_CAP")

    def test_phase1_sidecar_join_and_rejections(self):
        with tempfile.TemporaryDirectory() as tmp:
            tdir = Path(tmp)
            lp = tdir / "candidate_ledger.jsonl"
            p1 = tdir / "phase1_evidence.jsonl"
            reg = tdir / "oracle_versions.toml"
            reg.write_text(
                '[oracles."ngspice-47"]\nbackend = "bsim4_ng"\n'
                '[oracles.ohmic]\nbackend = "bsim4_ohmic"\n'
            )
            c1 = _cand("d-ok", "ANALOG_POWER", "o1", "l1", sha_digit="1", include_phase1=False)
            c2 = _cand("d-rej", "RF_BICMOS_PLL", "o2", "l2", sha_digit="2", static_rejected=True)
            lp.write_text("\n".join(json.dumps(x) for x in (c1, c2)) + "\n")
            p1.write_text(
                json.dumps({
                    "id": "d-ok",
                    "deck_sha256": "1" * 64,
                    "status": "EVALUATED",
                    "oracles": {
                        "ngspice-47": {"status": "SELF_CONVERGED", "self_q": 0.05},
                        "ohmic": {"status": "SELF_CONVERGED", "self_q": 0.06},
                    },
                    "pairwise_max_q": {"ngspice-47|ohmic": 0.05},
                }) + "\n" + json.dumps({
                    "id": "d-rej",
                    "deck_sha256": "2" * 64,
                    "status": "STATIC_REJECTED",
                    "oracles": {},
                    "pairwise_max_q": {},
                }) + "\n"
            )

            merged = load_ledger_with_phase1(lp, p1, reg)
            self.assertEqual(merged[0]["phase1"]["oracles"]["ohmic"]["backend"], "bsim4_ohmic")
            sel = select_verified_core_decks(merged, n_target=2, min_full_suite=1)
            self.assertEqual(sel["admitted_ids"], ["d-ok"])
            self.assertEqual(sel["dispositions"]["d-rej"]["status"], "STATIC_REJECTED")

            # Omitting 2nd oracle from registry MUST fail closed!
            p1.write_text(
                json.dumps({
                    "id": "d-ok", "deck_sha256": "1" * 64, "status": "EVALUATED",
                    "oracles": {"ngspice-47": {"status": "SELF_CONVERGED", "self_q": 0.05}},
                    "pairwise_max_q": {},
                }) + "\n" + json.dumps({
                    "id": "d-rej", "deck_sha256": "2" * 64, "status": "STATIC_REJECTED",
                    "oracles": {}, "pairwise_max_q": {},
                }) + "\n"
            )
            with self.assertRaisesRegex(ValueError, "oracle set"):
                load_ledger_with_phase1(lp, p1, reg)

            # Self-declared SELF_CONVERGED with self_q > 0.20 MUST fail closed!
            p1.write_text(
                json.dumps({
                    "id": "d-ok", "deck_sha256": "1" * 64, "status": "EVALUATED",
                    "oracles": {
                        "ngspice-47": {"status": "SELF_CONVERGED", "self_q": 0.25},
                        "ohmic": {"status": "SELF_CONVERGED", "self_q": 0.05},
                    },
                    "pairwise_max_q": {"ngspice-47|ohmic": 0.05},
                }) + "\n" + json.dumps({
                    "id": "d-rej", "deck_sha256": "2" * 64, "status": "STATIC_REJECTED",
                    "oracles": {}, "pairwise_max_q": {},
                }) + "\n"
            )
            with self.assertRaisesRegex(ValueError, "SELF_CONVERGED requires"):
                load_ledger_with_phase1(lp, p1, reg)

            # SHA mismatch rejected
            p1.write_text(
                json.dumps({
                    "id": "d-ok", "deck_sha256": "f" * 64, "status": "EVALUATED",
                    "oracles": {
                        "ngspice-47": {"status": "SELF_CONVERGED", "self_q": 0.05},
                        "ohmic": {"status": "SELF_CONVERGED", "self_q": 0.05},
                    },
                    "pairwise_max_q": {"ngspice-47|ohmic": 0.05},
                }) + "\n" + json.dumps({
                    "id": "d-rej", "deck_sha256": "2" * 64, "status": "STATIC_REJECTED",
                    "oracles": {}, "pairwise_max_q": {},
                }) + "\n"
            )
            with self.assertRaisesRegex(ValueError, "deck_sha256 mismatch"):
                load_ledger_with_phase1(lp, p1, reg)

            # Unregistered oracle rejected
            p1.write_text(
                json.dumps({
                    "id": "d-ok", "deck_sha256": "1" * 64, "status": "EVALUATED",
                    "oracles": {"neospice": {"status": "SELF_CONVERGED", "self_q": 0.05}},
                    "pairwise_max_q": {},
                }) + "\n" + json.dumps({
                    "id": "d-rej", "deck_sha256": "2" * 64, "status": "STATIC_REJECTED",
                    "oracles": {}, "pairwise_max_q": {},
                }) + "\n"
            )
            with self.assertRaisesRegex(ValueError, "oracle set"):
                load_ledger_with_phase1(lp, p1, reg)

    def test_cross_vm_normalization_spread_and_replay_gate(self):
        with tempfile.TemporaryDirectory() as tmp:
            tdir = Path(tmp)
            ledger_p = tdir / "candidate_ledger.jsonl"
            cands = [
                _cand("d-rf", "RF_BICMOS_PLL", "o1", "l1", sha_digit="1"),
                _cand("d-dc", "DATA_CONVERTER", "o2", "l2", sha_digit="2"),
                _cand("d-an", "ANALOG_POWER", "o3", "l3", sha_digit="3"),
            ]
            ledger_p.write_text("\n".join(json.dumps(c) for c in cands) + "\n")

            meta = {
                "schema_version": OSB_SCHEMA_VERSION,
                "protocol_id": OSB_PROTOCOL_ID,
                "suite_id": "sky130-core-v0.3",
                "oracle_id": "a" * 64,
                "environment_id": "aws-m8a.2xlarge-zen5-gcc14-rust1.101.0-ubuntu24.04",
                "engine_build_id": "b" * 64,
                "campaign_id": "v03-test",
            }
            adapters = {"ngspice-47": _adapter("ngspice-47"), "zams": _adapter("zams", ["--preset", "vx"])}
            blocks = [
                {"deck_id": "d-rf", "engine_id": "zams", "vm_id": "vm-zams", "timing_status": "ANCHORED_PAIR",
                 "anchor_walls_s": [100, 100, 101, 99], "contestant_walls_s": [50, 50, 51, 49]},
                {"deck_id": "d-dc", "engine_id": "zams", "vm_id": "vm-zams", "timing_status": "ANCHORED_PAIR",
                 "anchor_walls_s": [200, 200, 200, 200], "contestant_walls_s": [100, 100, 100, 100]},
                # Normal contestant FAIL block (0 walls) MUST NOT crash replay!
                {"deck_id": "d-dc", "engine_id": "ohmic", "vm_id": "vm-ohmic", "timing_status": "FAILED",
                 "anchor_walls_s": [], "contestant_walls_s": []},
                # Unstable spread test on d-an (100 vs 110 -> 10% > 5%)
                {"deck_id": "d-an", "engine_id": "zams", "vm_id": "vm-zams", "timing_status": "ANCHORED_PAIR",
                 "anchor_walls_s": [100, 100, 100, 100], "contestant_walls_s": [80, 80, 80, 80]},
                {"deck_id": "d-an", "engine_id": "ohmic", "vm_id": "vm-ohmic", "timing_status": "ANCHORED_PAIR",
                 "anchor_walls_s": [110, 110, 110, 110], "contestant_walls_s": [90, 90, 90, 90]},
            ]
            rec = [
                {"engine_id": "ngspice-47", "deck_id": "d-rf", "status": "PASS", "per_oracle_q": {"xyce": 0.04, "ohmic": 0.06}},
                {"engine_id": "ngspice-47", "deck_id": "d-dc", "status": "PASS", "per_oracle_q": {"xyce": 0.03, "ohmic": 0.05}},
                {"engine_id": "ngspice-47", "deck_id": "d-an", "status": "PASS", "per_oracle_q": {"xyce": 0.03, "ohmic": 0.05}},
                {"engine_id": "zams", "deck_id": "d-rf", "status": "PASS", "per_oracle_q": {"ngspice-47": 0.12, "xyce": 0.15, "ohmic": 0.11}},
                {"engine_id": "zams", "deck_id": "d-dc", "status": "PASS", "per_oracle_q": {"ngspice-47": 0.20, "xyce": 0.22, "ohmic": 0.18}},
                {"engine_id": "zams", "deck_id": "d-an", "status": "PASS", "per_oracle_q": {"ngspice-47": 0.10, "xyce": 0.12, "ohmic": 0.11}},
            ]
            def_rows = [
                {"engine_id": "ngspice-47", "deck_id": "d-rf", "status": "PASS", "per_oracle_q": {"xyce": 0.04, "ohmic": 0.06}},
                {"engine_id": "zams", "deck_id": "d-rf", "status": "WRONG_ANSWER", "per_oracle_q": {}},
            ]
            rep = replay_campaign(
                meta=meta, ledger_path=ledger_p, adapters=adapters,
                adapter_commit_ts={"ngspice-47": 10, "zams": 20}, ledger_lock_ts=50,
                raw_pair_blocks=blocks, raw_verdicts_rec=rec, raw_verdicts_default=def_rows,
                n_target=3, min_full_suite=3,
            )
            self.assertEqual(rep["normalization"]["deck_anchor"]["d-an"]["status"], "HOST_UNSTABLE")
            self.assertEqual(rep["dolan_more"]["n_common"], 2)
            self.assertEqual(rep["dolan_more"]["profiles"]["zams"]["1.05x"]["pct"], 100.0)
            self.assertEqual(rep["accuracy_margin"]["zams"]["max_q"], 0.22)

            pub_dir = tdir / "pub"
            write_published_artifacts(rep, pub_dir)
            assert_replay_matches_published(rep, pub_dir)

            # Intentional corruption of EVERY single published file MUST fail closed!
            for fname in (
                "admission.json", "normalization.json", "dolan_more.json",
                "coverage_taxonomy.json", "pairwise_matrix.json",
                "accuracy_margin.json", "looo_sensitivity.json", "SUMMARY.md",
            ):
                orig = (pub_dir / fname).read_text()
                (pub_dir / fname).write_text(orig + "\n" if fname.endswith(".md") else '{"tampered":true}\n')
                with self.assertRaisesRegex(ValueError, "osb replay byte mismatch"):
                    assert_replay_matches_published(rep, pub_dir)
                (pub_dir / fname).write_text(orig)
            # CRLF line ending mutation MUST also fail true raw-byte comparison!
            orig_md = (pub_dir / "SUMMARY.md").read_bytes()
            (pub_dir / "SUMMARY.md").write_bytes(orig_md.replace(b"\n", b"\r\n"))
            with self.assertRaisesRegex(ValueError, "osb replay byte mismatch"):
                assert_replay_matches_published(rep, pub_dir)
            (pub_dir / "SUMMARY.md").write_bytes(orig_md)

            # Strict diff comparability gate suppresses speed ratios when environment_id changes
            b1 = {"meta": meta, "rows": [{"engine_id": "zams", "deck_id": "d-rf", "status": "PASS", "normalized_s": 50.0, "worst_q": 0.15}]}
            m2 = {**meta, "campaign_id": "v03-test-2", "environment_id": "different-host"}
            b2 = {"meta": m2, "rows": [{"engine_id": "zams", "deck_id": "d-rf", "status": "PASS", "normalized_s": 40.0, "worst_q": 0.12}]}
            d = diff_campaigns(b1, b2)
            self.assertFalse(d["comparable_speed"])
            self.assertIsNone(d["identical_pass_set_speedups"])
            self.assertIn("Speed Ratios Suppressed", render_diff_markdown(d))

    def test_abba_anchor_failure_isolation_and_no_retry_overwrite(self):
        # 1. Anchor fails on warmup -> contestant runs 1 standalone -> UNANCHORED_PASS!
        def exec_anchor_fail(**kw):
            if kw["engine_id"] == "ngspice-47":
                return {"status": "TIMEOUT", "wall_s": 900.0}
            return {"status": "PASS", "wall_s": 12.0, "per_oracle_q": {"ohmic": 0.05}}

        blk = run_pair_deck_block(
            deck_id="d1", vm_id="vm1", anchor_engine="ngspice-47", contestant_engine="ohmic",
            rec_flags=["--setting", "gear-1e-4"], default_flags=[], exec_fn=exec_anchor_fail, repeats=4,
        )
        self.assertEqual(blk["contestant_verdict"], "PASS")
        self.assertEqual(blk["timing_status"], "UNANCHORED_PASS")
        self.assertEqual(blk["anchor_verdict"], "TIMEOUT")
        self.assertEqual(blk["raw_runs"][-1]["phase"], "standalone")

        # 2. Contestant fails on measured pair 1 -> MUST NOT retry standalone or overwrite WRONG_ANSWER!
        calls = []
        def exec_cont_fail(**kw):
            calls.append(kw)
            if kw["engine_id"] == "ohmic" and kw["phase"] == "measured":
                return {"status": "WRONG_ANSWER", "wall_s": 10.0, "per_oracle_q": {"ngspice-47": 2.5}}
            return {"status": "PASS", "wall_s": 10.0, "per_oracle_q": {"ngspice-47": 0.04, "ohmic": 0.04}}

        blk2 = run_pair_deck_block(
            deck_id="d1", vm_id="vm1", anchor_engine="ngspice-47", contestant_engine="ohmic",
            rec_flags=["--setting", "gear-1e-4"], default_flags=[], exec_fn=exec_cont_fail, repeats=4,
        )
        self.assertEqual(blk2["contestant_verdict"], "WRONG_ANSWER")
        self.assertEqual(blk2["timing_status"], "FAILED")
        self.assertTrue(all(r["phase"] != "standalone" for r in blk2["raw_runs"]))

    def test_collect_to_replay_roundtrip_and_negative_gates(self):
        import subprocess
        real_repo = Path(__file__).resolve().parent.parent
        with tempfile.TemporaryDirectory() as tmp:
            tdir = Path(tmp)
            # Isolated non-shallow git repo seeded with frozen v0.3 adapters so verify_git_temporal_lock
            # exercises full commit/ancestry/blob checks even after main advances to osb/4.
            repo_root = tdir / "synth_repo"
            repo_root.mkdir()
            subprocess.run(["git", "-C", str(repo_root), "init", "-q"], check=True)
            subprocess.run(["git", "-C", str(repo_root), "config", "user.email", "test@example.invalid"], check=True)
            subprocess.run(["git", "-C", str(repo_root), "config", "user.name", "osb-test"], check=True)
            for eng in ("ngspice-47", "ohmic", "neospice"):
                rel = f"simulators/{eng}/adapter.toml"
                dst = repo_root / rel
                dst.parent.mkdir(parents=True, exist_ok=True)
                blob = subprocess.check_output(["git", "-C", str(real_repo), "show", f"v0.3-ledger-lock:{rel}"])
                dst.write_bytes(blob)
            subprocess.run(["git", "-C", str(repo_root), "add", "simulators"], check=True)
            subprocess.run(["git", "-C", str(repo_root), "commit", "-q", "-m", "seed v0.3 adapters"], check=True)
            subprocess.run(["git", "-C", str(repo_root), "tag", "v0.3-ledger-lock"], check=True)
            c1 = _cand("d-rc", "ANALOG_POWER", "o1", "l1", sha_digit="1", include_phase1=False)
            ledger_p = tdir / "candidate_ledger.jsonl"
            ledger_p.write_text(json.dumps(c1) + "\n")
            reg_p = tdir / "oracle_versions.toml"
            reg_p.write_text('[oracles."ngspice-47"]\nmodel_backend = "bsim4_ng"\n[oracles.ohmic]\nmodel_backend = "bsim4_ohmic"\n')
            from osb.schema import load_oracle_registry_with_raw
            _, _, real_oid = load_oracle_registry_with_raw(reg_p)
            p1_p = tdir / "phase1_evidence.jsonl"
            p1_p.write_text(json.dumps({
                "id": "d-rc", "deck_sha256": "1" * 64, "status": "EVALUATED",
                "oracles": {
                    "ngspice-47": {"status": "SELF_CONVERGED", "self_q": 0.03},
                    "ohmic": {"status": "SELF_CONVERGED", "self_q": 0.04},
                },
                "pairwise_max_q": {"ngspice-47|ohmic": 0.04},
            }) + "\n")

            manifest = {
                "schema_version": OSB_SCHEMA_VERSION,
                "protocol_id": OSB_PROTOCOL_ID,
                "suite_id": "synth-v0.3",
                "oracle_id": real_oid,
                "accredited_oracles": ["ngspice-47", "ohmic"],
                "locked_candidate_count": 1,
                "admitted_count": 1,
                "decks": [{**c1, "agreeing_oracles": ["ngspice-47", "ohmic"]}],
            }
            mpath = tdir / "manifest.json"
            mpath.write_text(canonical_json(manifest) + "\n")
            msha = sha256_canonical(manifest)

            # Build verified ref_dir
            ref_dir = tdir / "ref_out"
            ref_dir.mkdir()
            ref_gz = ref_dir / "ref_state_v03.json.gz"
            ref_gz.write_bytes(b"synthetic-ref-blob")
            ref_sha = _file_sha256(ref_gz)
            anchor_def_p = ref_dir / "anchor_default.json"
            anchor_def_p.write_text(canonical_json({
                "schema_version": OSB_SCHEMA_VERSION, "suite_id": "synth-v0.3",
                "manifest_sha256": msha, "ref_state_sha256": ref_sha, "anchor_engine": "ngspice-47",
                "canary": {"default": {"status": "PASS"}, "recommended": {"status": "PASS"}},
                "rows": [{"engine_id": "ngspice-47", "deck_id": "d-rc", "status": "PASS", "per_oracle_q": {"ohmic": 0.05}}],
            }) + "\n")
            ref_meta_p = ref_dir / "ref_meta.json"
            ref_meta_p.write_text(canonical_json({
                "schema_version": OSB_SCHEMA_VERSION, "protocol_id": OSB_PROTOCOL_ID,
                "suite_id": "synth-v0.3", "oracle_id": real_oid,
                "environment_id": "local-synth", "campaign_id": "synth-camp",
                "provenance": {"ngspice-47": {"engine_build_id": "a" * 64}},
            }) + "\n")
            (ref_dir / "complete.done").write_text(canonical_json({
                "schema_version": OSB_SCHEMA_VERSION, "mode": "ref",
                "campaign_id": "synth-camp", "vm_id": "ref-01",
                "manifest_sha256": msha, "ref_state_sha256": ref_sha,
                "anchor_default_sha256": _file_sha256(anchor_def_p),
                "ref_meta_sha256": _file_sha256(ref_meta_p),
            }) + "\n")

            def _make_pair_dir(name, eng, *, cont_canary_rec="PASS", anchor_fail=False):
                pdir = tdir / name
                def _exec(**kw):
                    if anchor_fail and kw["engine_id"] == "ngspice-47":
                        return {"status": "CRASH", "wall_s": 5.0}
                    if kw["engine_id"] == "ngspice-47":
                        q = {"ohmic": 0.04}
                    elif kw["engine_id"] == "ohmic":
                        q = {"ngspice-47": 0.06}
                    else:
                        q = {"ngspice-47": 0.06, "ohmic": 0.05}
                    return {"status": "PASS", "wall_s": 20.0 if kw["engine_id"] == "ngspice-47" else 12.0, "per_oracle_q": q}
                blk = run_pair_deck_block(
                    deck_id="d-rc", vm_id=f"vm-{eng}", anchor_engine="ngspice-47",
                    contestant_engine=eng, rec_flags=[], default_flags=[], exec_fn=_exec, repeats=4,
                )
                meta = {
                    "schema_version": OSB_SCHEMA_VERSION, "protocol_id": OSB_PROTOCOL_ID,
                    "suite_id": "synth-v0.3", "oracle_id": real_oid,
                    "environment_id": "local-synth", "engine_build_id": "b" * 64,
                    "campaign_id": "synth-camp", "vm_id": f"vm-{eng}", "engine_id": eng,
                    "manifest_sha256": msha, "ref_state_sha256": ref_sha,
                    "canary": {
                        "default": {"status": "PASS"},
                        "recommended": {"status": cont_canary_rec},
                        "anchor_recommended": {"status": "PASS"},
                    },
                    "provenance": {eng: {"engine_build_id": "b" * 64}},
                }
                write_pair_evidence(pdir, meta, [blk])
                return pdir

            p_ohmic = _make_pair_dir("pair_ohmic", "ohmic")
            out_inp = tdir / "replay_inputs.json"
            pub_dir = tdir / "pub"
            rep = collect_campaign(
                manifest_path=mpath, ledger_path=ledger_p, phase1_path=p1_p,
                oracle_registry_path=reg_p, ref_dir=ref_dir, pair_dirs=[p_ohmic],
                repo_root=repo_root, out_inputs_path=out_inp, published_dir=pub_dir,
                n_target=1, min_full_suite=1, git_lock_ref="v0.3-ledger-lock",
            )
            self.assertEqual(rep["dolan_more"]["n_common"], 1)
            # CLI `osb replay --inputs ... --published-dir ...` must pass bit-identically!
            self.assertEqual(osb_cli_main(["replay", "--inputs", str(out_inp), "--published-dir", str(pub_dir)]), 0)

            # Negative 1: Duplicate Pair VM for same engine rejected
            with self.assertRaisesRegex(ValueError, "duplicate Pair VM"):
                collect_campaign(
                    manifest_path=mpath, ledger_path=ledger_p, phase1_path=p1_p,
                    oracle_registry_path=reg_p, ref_dir=ref_dir, pair_dirs=[p_ohmic, p_ohmic],
                    repo_root=repo_root, out_inputs_path=out_inp, n_target=1, min_full_suite=1,
                )

            # Negative 2: Canary failure on recommended (even when default_deduplicated=True!) disqualifies ONLY recommended!
            p_canary_bad = _make_pair_dir("pair_ohmic_badc", "ohmic", cont_canary_rec="FAIL")
            rep_c = collect_campaign(
                manifest_path=mpath, ledger_path=ledger_p, phase1_path=p1_p,
                oracle_registry_path=reg_p, ref_dir=ref_dir, pair_dirs=[p_canary_bad],
                repo_root=repo_root, out_inputs_path=out_inp, n_target=1, min_full_suite=1,
            )
            self.assertEqual(rep_c["coverage_recommended"]["ohmic"]["canary_disqualified"], 1)
            self.assertEqual(rep_c["coverage_recommended"]["ohmic"]["pass"], 0)
            self.assertEqual(rep_c["coverage_default"]["ohmic"]["pass"], 1)

            # Negative 3: Anchor fails on 1 of 2 VMs -> deck becomes unanchored for ALL engines!
            p_neospice_afail = _make_pair_dir("pair_neo_afail", "neospice", anchor_fail=True)
            rep_a = collect_campaign(
                manifest_path=mpath, ledger_path=ledger_p, phase1_path=p1_p,
                oracle_registry_path=reg_p, ref_dir=ref_dir, pair_dirs=[p_ohmic, p_neospice_afail],
                repo_root=repo_root, out_inputs_path=out_inp, n_target=1, min_full_suite=1,
            )
            self.assertEqual(rep_a["normalization"]["deck_anchor"], {})
            self.assertEqual(rep_a["coverage_recommended"]["ohmic"]["pass"], 1)
            self.assertEqual(rep_a["coverage_recommended"]["neospice"]["pass"], 1)
            self.assertEqual(rep_a["coverage_recommended"]["ngspice-47"]["pass"], 0)

            # Negative 4: Tampered ref_state rejected by complete.done SHA check
            ref_gz.write_bytes(b"TAMPERED")
            with self.assertRaisesRegex(ValueError, "ref_state SHA mismatch"):
                collect_campaign(
                    manifest_path=mpath, ledger_path=ledger_p, phase1_path=p1_p,
                    oracle_registry_path=reg_p, ref_dir=ref_dir, pair_dirs=[p_ohmic],
                    repo_root=repo_root, out_inputs_path=out_inp, n_target=1, min_full_suite=1,
                )

    def test_build_provenance_verify_run_and_cli(self):
        with tempfile.TemporaryDirectory() as tmp:
            tdir = Path(tmp)
            adp_dir = tdir / "sim_neospice"
            adp_dir.mkdir()
            (adp_dir / "Dockerfile").write_text(f"FROM {UNIFORM_BASE_IMAGE}\nRUN apt-get install gcc-14\n")
            (adp_dir / "run").write_text("#!/bin/sh\nexec neospice \"$@\"\n")
            (adp_dir / "MODEL_LICENSES.toml").write_text(
                '[[models]]\nname = "core"\nspdx = "MIT"\nmay_run = true\nmay_publish = true\n'
            )
            prov = compute_engine_build_id(adp_dir, _adapter("neospice", ["--set", "wnflag=1"]))
            self.assertEqual(len(prov["engine_build_id"]), 64)

            # Reject -ffast-math in Dockerfile & reject comment-only gcc-14
            (adp_dir / "Dockerfile").write_text(f"FROM {UNIFORM_BASE_IMAGE}\n# gcc-14\nRUN gcc -ffast-math\n")
            with self.assertRaisesRegex(ValueError, "ffast-math"):
                compute_engine_build_id(adp_dir, _adapter("neospice"))
            (adp_dir / "Dockerfile").write_text(f"FROM {UNIFORM_BASE_IMAGE}\n# gcc-14 only in comment\nRUN echo ok\n")
            with self.assertRaisesRegex(ValueError, "gcc-14"):
                compute_engine_build_id(adp_dir, _adapter("neospice"))

            # Verify Layer-2 multi-oracle self-exclusion & worst-case q
            def fake_scorer(domain, ref, act, opts):
                pct = ref["err_pct"]
                return {"status": "PASS" if pct <= 100.0 else "WRONG", "metrics": {"v(x)": {"rmse_pct_of_gate": pct}}}

            res = score_against_all_oracles(
                engine_id="ohmic", deck_id="d1", domain="analog", actual_plot={},
                oracle_plots={"ngspice-47": {"err_pct": 12.0}, "xyce": {"err_pct": 28.0}, "ohmic": {"err_pct": 0.0}},
                agreeing_oracles=["ngspice-47", "xyce", "ohmic"], score_opts={}, scorer_fn=fake_scorer,
            )
            self.assertEqual(res["status"], "PASS")
            self.assertEqual(res["voters"], ["ngspice-47", "xyce"])
            self.assertAlmostEqual(res["worst_q"], 0.28)

            res_inel = score_against_all_oracles(
                engine_id="ohmic", deck_id="d1", domain="analog", actual_plot={},
                oracle_plots={"ohmic": {"err_pct": 0.0}},
                agreeing_oracles=["ohmic"], score_opts={}, scorer_fn=fake_scorer,
            )
            self.assertEqual(res_inel["status"], "ORACLE_INELIGIBLE")

            # Run Pair-VM ABBA + 1-shot DEFAULT (with SHORT_RUNTIME annotation, zero demotion)
            sched = build_abba_schedule("ngspice-47", "zams", repeats=4)
            self.assertEqual(len(sched), 10)
            calls = []
            def fake_exec(**kw):
                calls.append(kw)
                return {"status": "PASS", "wall_s": 8.0 if kw["engine_id"] == "ngspice-47" else 5.0}

            blk = run_pair_deck_block(
                deck_id="d1", vm_id="vm1", anchor_engine="ngspice-47", contestant_engine="zams",
                rec_flags=["--preset", "vx"], default_flags=[], exec_fn=fake_exec, repeats=4,
            )
            self.assertEqual(blk["recommended_status"], "PASS")
            self.assertEqual(blk["timing_status"], "ANCHORED_PAIR")
            self.assertTrue(blk["short_runtime"])
            self.assertEqual(len(calls), 11)

            # CLI admit smoke test
            lp = tdir / "ledger.jsonl"
            lp.write_text(json.dumps(_cand("d-rf", "RF_BICMOS_PLL", "o1", "l1", sha_digit="1")) + "\n")
            out_p = tdir / "admit.json"
            self.assertEqual(osb_cli_main(["admit", "--ledger", str(lp), "--n-target", "1", "--out", str(out_p)]), 0)
            self.assertEqual(json.loads(out_p.read_text())["admitted_ids"], ["d-rf"])

    def test_repo_all_7_simulator_adapters_licenses_and_git_temporal_lock(self):
        import subprocess
        import tomllib
        repo_root = Path(__file__).resolve().parent.parent
        sim_root = repo_root / "simulators"
        expected_v03 = ["neospice", "ngspice-47", "ohmic", "sansho", "sumac", "xyce", "zams"]
        expected_v04 = expected_v03 + ["electronsim"]
        for eng in expected_v04:
            edir = sim_root / eng
            cfg = tomllib.loads((edir / "adapter.toml").read_text(encoding="utf-8"))
            self.assertEqual(cfg["engine_id"], eng)
            self.assertIn("reference", cfg.get("profiles", {}), f"{eng} missing [profiles.reference] for osb/4")
            prov = compute_engine_build_id(edir, cfg)
            self.assertEqual(len(prov["engine_build_id"]), 64)
            self.assertIsNotNone(prov["model_licenses_sha256"])

        # Historical v0.3 Temporal Lock check: verify FULL commit ancestry, timestamps <= lock_ts,
        # frozen adapter blob equality, and frozen ledger/oracle-registry identity at manifest-freeze-v0.3
        # against v0.3-ledger-lock in immutable Git history (while HEAD evolves for osb/4).
        lock_commit = subprocess.check_output(
            ["git", "-C", str(repo_root), "rev-parse", "v0.3-ledger-lock^{commit}"], text=True
        ).strip()
        freeze_commit = subprocess.check_output(
            ["git", "-C", str(repo_root), "rev-parse", "manifest-freeze-v0.3^{commit}"], text=True
        ).strip()
        lock_ts = int(
            subprocess.check_output(["git", "-C", str(repo_root), "show", "-s", "--format=%ct", lock_commit], text=True).strip()
        )
        ts_map: dict[str, int] = {}
        for eng in expected_v03:
            rel = f"simulators/{eng}/adapter.toml"
            freeze_blob = subprocess.check_output(
                ["git", "-C", str(repo_root), "rev-parse", f"{freeze_commit}:{rel}"], text=True
            ).strip()
            lock_blob = subprocess.check_output(
                ["git", "-C", str(repo_root), "rev-parse", f"{lock_commit}:{rel}"], text=True
            ).strip()
            self.assertEqual(freeze_blob, lock_blob, f"v0.3 historical lock mismatch on {rel}")
            last_commit = subprocess.check_output(
                ["git", "-C", str(repo_root), "log", "-1", "--format=%H", lock_commit, "--", rel], text=True
            ).strip()
            self.assertTrue(last_commit)
            subprocess.run(
                ["git", "-C", str(repo_root), "merge-base", "--is-ancestor", last_commit, lock_commit], check=True
            )
            ts_map[eng] = int(
                subprocess.check_output(["git", "-C", str(repo_root), "show", "-s", "--format=%ct", last_commit], text=True).strip()
            )
        validate_temporal_lock(ts_map, lock_ts)
        for frozen_rel in (
            "suites/sky130-core-v0.3/candidate_ledger.jsonl",
            "suites/sky130-core-v0.3/oracle_versions.toml",
        ):
            cur_blob = subprocess.check_output(
                ["git", "-C", str(repo_root), "hash-object", str(repo_root / frozen_rel)], text=True
            ).strip()
            lock_blob = subprocess.check_output(
                ["git", "-C", str(repo_root), "rev-parse", f"{lock_commit}:{frozen_rel}"], text=True
            ).strip()
            self.assertEqual(cur_blob, lock_blob, f"frozen v0.3 file drifted: {frozen_rel}")

        # Real frozen oracle_versions.toml (uses model_backend) MUST load cleanly!
        from osb.schema import assert_clean_public_text, load_oracle_registry_with_raw
        norm, raw, oid = load_oracle_registry_with_raw(repo_root / "suites/sky130-core-v0.3/oracle_versions.toml")
        self.assertEqual(sorted(norm.keys()), ["ngspice-47", "ohmic", "xyce"])
        self.assertEqual(len(oid), 64)
        self.assertEqual(norm["ohmic"]["backend"], "native_va_hdl")

        # Privacy sanitizer: normal decimals PASS, internal hostnames/RFC1918/paths FAIL!
        assert_clean_public_text("10.64% and 10.5 mV and 172.0 mV are fine")
        for leak in ("dot-worker-08", "/home/admin/foo", "/tmp/v03_phase1", "10.0.1.5", "172.20.1.2", "192.168.1.1"):
            with self.assertRaisesRegex(ValueError, "forbidden"):
                assert_clean_public_text(f"log mentions {leak}")

    def test_freeze_manifest_audit_and_prelaunch_reconstruction_gate(self):
        from osb.audit import build_suite_manifest, render_admission_audit, verify_manifest_matches_locked_evidence
        from osb.schema import load_oracle_registry_with_raw
        with tempfile.TemporaryDirectory() as tmp:
            tdir = Path(tmp)
            c1 = _cand("d-ok", "ANALOG_POWER", "o1", "l1", sha_digit="1", include_phase1=False)
            c2 = _cand("d-disp", "DATA_CONVERTER", "o2", "l2", sha_digit="2", include_phase1=False)
            c3 = _cand("d-stat", "RF_BICMOS_PLL", "o3", "l3", sha_digit="3", static_rejected=True)
            lp = tdir / "candidate_ledger.jsonl"
            lp.write_text("\n".join(json.dumps(x) for x in (c1, c2, c3)) + "\n")
            reg = tdir / "oracle_versions.toml"
            reg.write_text(
                'suite_id = "test-v0.3"\n'
                '[oracles."ngspice-47"]\nmodel_backend = "bsim4_ng"\n'
                '[oracles.ohmic]\nmodel_backend = "bsim4_ohmic"\n'
            )
            p1 = tdir / "phase1_evidence.jsonl"
            p1.write_text("\n".join(json.dumps(x) for x in (
                {
                    "id": "d-ok", "deck_sha256": "1" * 64, "status": "EVALUATED",
                    "oracles": {
                        "ngspice-47": {"status": "SELF_CONVERGED", "self_q": 0.05, "wall_a_s": 10.0, "wall_b_s": 11.0},
                        "ohmic": {"status": "SELF_CONVERGED", "self_q": 0.06, "wall_a_s": 8.0, "wall_b_s": 9.0},
                    },
                    "pairwise_max_q": {"ngspice-47|ohmic": 0.07},
                },
                {
                    "id": "d-disp", "deck_sha256": "2" * 64, "status": "EVALUATED",
                    "oracles": {
                        "ngspice-47": {"status": "SELF_CONVERGED", "self_q": 0.15},
                        "ohmic": {"status": "SELF_CONVERGED", "self_q": 0.14},
                    },
                    "pairwise_max_q": {"ngspice-47|ohmic": 0.29},
                    "peak_detail": [{"pair": "ngspice-47 vs ohmic", "node": "v(out)", "t_peak_s": 1e-6, "rmse_pct": 6.1, "peak_pct": 29.0, "supply_pct": 4.2}],
                },
                {
                    "id": "d-stat", "deck_sha256": "3" * 64, "status": "STATIC_REJECTED",
                    "oracles": {}, "pairwise_max_q": {},
                },
            )) + "\n")

            _, raw, _ = load_oracle_registry_with_raw(reg)
            entries = load_ledger_with_phase1(lp, p1, reg)
            sel = select_verified_core_decks(entries, n_target=2, min_full_suite=2)
            m = build_suite_manifest(
                entries, sel, raw, None,
                suite_id="test-v0.3", lock_ref="v0.3-ledger-lock", lock_commit="a" * 40,
            )
            self.assertEqual(m["locked_candidate_count"], 3)
            self.assertEqual(m["admitted_count"], 1)
            self.assertEqual(m["decks"][0]["agreeing_oracles"], ["ngspice-47", "ohmic"])
            verify_manifest_matches_locked_evidence(m, ledger_path=lp, phase1_path=p1, oracle_registry_path=reg, n_target=2, min_full_suite=2)

            # Tampering manifest agreeing_oracles MUST be caught pre-launch!
            m_bad = json.loads(json.dumps(m))
            m_bad["decks"][0]["agreeing_oracles"] = ["ngspice-47"]
            with self.assertRaisesRegex(ValueError, "agreeing_oracles mismatch"):
                verify_manifest_matches_locked_evidence(m_bad, ledger_path=lp, phase1_path=p1, oracle_registry_path=reg, n_target=2, min_full_suite=2)

            md = render_admission_audit(entries, sel, raw, lock_ref="v0.3-ledger-lock", lock_commit="a" * 40)
            self.assertIn("Neutral Attribution", md)
            self.assertIn("`d-disp`", md)
            self.assertIn("`d-stat`", md)
            self.assertIn("29.00%", md)

    def test_real_v03_frozen_suite_manifest_and_admission_audit_byte_exact(self):
        from osb.audit import render_admission_audit, verify_manifest_matches_locked_evidence
        from osb.schema import load_oracle_registry_with_raw
        repo_root = Path(__file__).resolve().parent.parent
        suite = repo_root / "suites/sky130-core-v0.3"
        m_path = suite / "manifest.json"
        p1_path = suite / "phase1_evidence.jsonl"
        audit_path = suite / "ADMISSION_AUDIT.md"
        if not (m_path.is_file() and p1_path.is_file() and audit_path.is_file()):
            return
        m = strict_json_loads(m_path.read_text(encoding="utf-8"))
        adm = verify_manifest_matches_locked_evidence(
            m,
            ledger_path=suite / "candidate_ledger.jsonl",
            phase1_path=p1_path,
            oracle_registry_path=suite / "oracle_versions.toml",
        )
        self.assertEqual(m["locked_candidate_count"], 15)
        self.assertEqual(m["admitted_count"], 6)
        self.assertFalse(m["reduced_size"])
        _, raw, _ = load_oracle_registry_with_raw(suite / "oracle_versions.toml")
        entries = load_ledger_with_phase1(suite / "candidate_ledger.jsonl", p1_path, suite / "oracle_versions.toml")
        expected_audit = render_admission_audit(
            entries, adm, raw, lock_ref=m["lock_ref"], lock_commit=m["lock_commit"],
        )
        self.assertEqual(audit_path.read_bytes(), expected_audit.encode("utf-8"))

    def test_m8a_budget_guards_guest_script_and_mocked_aws_teardown(self):
        with tempfile.TemporaryDirectory() as tmp:
            tdir = Path(tmp)
            lp = tdir / "ledger.json"
            b = check_m8a_budget(lp, hours=4)
            # 4h * $0.58 + $1.25 = $3.57 -> 357c
            self.assertEqual(b["new_cents"], 357)
            self.assertLessEqual(b["total_cents"], 3800)

            # Atomic flock reservation
            tok = make_client_token("v03-camp", "vm-01")
            self.assertLessEqual(len(tok), 64)
            reserve_budget_atomically(
                lp, campaign_id="v03-camp", vm_id="vm-01", mode="ref",
                engine=None, hours=4, is_retry=False, client_token=tok,
            )
            self.assertEqual(len(json.loads(lp.read_text())["entries"]), 1)

            lp.write_text(json.dumps({"entries": [{"reserved_cents": 3700}]}))
            with self.assertRaisesRegex(ValueError, "budget cap exceeded"):
                check_m8a_budget(lp, hours=4, is_retry=False)
            b_retry = check_m8a_budget(lp, hours=2, is_retry=True)
            self.assertLessEqual(b_retry["total_cents"], 4800)
            with self.assertRaisesRegex(ValueError, "watchdog hours"):
                check_m8a_budget(lp, hours=9)

            ud = build_m8a_userdata_watchdog(hours=4)
            self.assertIn("shutdown -h +255", ud)  # 4*60 + 15m grace
            subprocess.run(["bash", "-n"], input=ud, text=True, check=True)

            script = build_m8a_guest_script(
                mode="pair", manifest_rel="suites/sky130-core-v0.3/manifest.json",
                campaign_id="v03-test", vm_id="v03-pair-ohmic", engine="ohmic", hours=4,
                expected_commit="a" * 40,
            )
            self.assertNotIn("sleep", script)
            self.assertIn("PYTHONPATH=/home/ubuntu/repo", script)
            self.assertIn("calib.c", script)
            self.assertIn("--work-parent /work/tmpfs", script)
            subprocess.run(["bash", "-n"], input=script, text=True, check=True)

            # Refuse dirty out_dir with existing complete.done
            dirty = tdir / "dirty_out"
            dirty.mkdir()
            (dirty / "complete.done").write_text("{}\n")
            fake_args = mock.MagicMock(
                mode="ref", manifest="m.json", campaign_id="c1", vm_id="v1", engine=None,
                hours=1, is_retry=False, ledger=tdir / "l2.json", out_dir=dirty,
                git_ref="main", expected_commit=None, repo="https://example.com/r",
                dry_run=True,
            )
            with self.assertRaisesRegex(RuntimeError, "dirty out_dir"):
                launch_and_run_m8a_vm(fake_args)

    def test_v03_exec_helpers_and_real_verify_v02(self):
        self.assertEqual(_engine_threads("xyce", "default"), 1)
        self.assertEqual(_engine_threads("xyce", "reltol-1e-4-np1"), 1)
        self.assertEqual(_engine_threads("xyce", "reltol-1e-4-np4"), 8)
        self.assertEqual(_engine_threads("ngspice-47", "default"), 8)
        self.assertEqual(_map_container_status({"status": None}, None), "INFRA_ERROR")
        self.assertEqual(_map_container_status({"status": None}, {"time": [0.0]}), "OK")
        self.assertEqual(_map_container_status({"status": "RESOURCE_LIMIT"}, None), "OOM")
        self.assertEqual(_map_container_status({"status": "TIMEOUT"}, None), "TIMEOUT")

        t = [i * 1e-9 for i in range(101)]
        plot = {"time": t, "v(x)": [0.9 + 0.5 * (i / 100.0) for i in range(101)], "i(vdd)": [-1e-3 for _ in range(101)]}
        r_an = _score_v02_dispatch("analog", plot, plot, {"vectors": ["v(x)"], "final_time_s": 1e-7, "start_s": 0.0, "supply_vectors": ["i(vdd)"]})
        self.assertEqual(r_an["status"], "PASS")
        sw = {"time": t, "v(y)": [0.0 if i < 50 else 1.8 for i in range(101)], "i(vdd)": [-1e-3 for _ in range(101)]}
        r_sw = _score_v02_dispatch("switching", sw, sw, {"vectors": ["v(y)"], "tclk_s": 5e-8, "sample_times": [2e-8, 8e-8], "start_s": 0.0, "final_time_s": 1e-7, "supply_vectors": ["i(vdd)"]})
        self.assertEqual(r_sw["status"], "PASS")
        self.assertIsNotNone(extract_max_q_fraction(r_sw))

        # Bidirectional ref agreement helper passes on identical plots & fails on huge divergence
        deck = {"id": "d-syn", "domain": "analog"}
        opts = {"vectors": ["v(x)"], "final_time_s": 1e-7, "start_s": 0.0, "supply_vectors": ["i(vdd)"]}
        pw = _verify_ref_pairwise_agreement(deck, {"ngspice-47": plot, "ohmic": plot}, ["ngspice-47", "ohmic"], opts)
        self.assertAlmostEqual(pw["ngspice-47|ohmic"], 0.0)
        bad_plot = {"time": t, "v(x)": [0.0 for _ in range(101)], "i(vdd)": [-1e-3 for _ in range(101)]}
        with self.assertRaisesRegex(ValueError, "REF pairwise disagreement"):
            _verify_ref_pairwise_agreement(deck, {"ngspice-47": plot, "ohmic": bad_plot}, ["ngspice-47", "ohmic"], opts)

    def test_aws_run_v03_iam_compliant_ec2_args(self):
        args = build_ec2_run_instances_args(
            client_token="tok-123",
            instance_type="m8a.2xlarge",
            ami="ami-07fdaa95eb85dd108",
            key_name="zams-bench-tokyo",
            security_group="sg-06e01ac8b3e1fbbc1",
            subnet="subnet-005d300c4c44639d4",
            userdata="#!/usr/bin/env bash\nshutdown -h +255\n",
            vm_id="v03-ref-01",
            project_tag="zams-bench",
            campaign_id="v03-sky130-core",
            volume_size_gb=60,
        )
        arg_map = {args[i]: args[i + 1] for i in range(2, len(args), 2)}
        meta = json.loads(arg_map["--metadata-options"])
        self.assertEqual(meta["HttpTokens"], "required")
        bdm = json.loads(arg_map["--block-device-mappings"])
        self.assertTrue(bdm[0]["Ebs"]["Encrypted"])
        self.assertEqual(bdm[0]["Ebs"]["VolumeSize"], 60)
        self.assertEqual(bdm[0]["Ebs"]["VolumeType"], "gp3")
        self.assertTrue(bdm[0]["Ebs"]["DeleteOnTermination"])
        net = json.loads(arg_map["--network-interfaces"])
        self.assertEqual(net[0]["Groups"], ["sg-06e01ac8b3e1fbbc1"])
        self.assertEqual(net[0]["SubnetId"], "subnet-005d300c4c44639d4")
        tags = json.loads(arg_map["--tag-specifications"])
        self.assertEqual({t["ResourceType"] for t in tags}, {"instance", "volume"})
        for t in tags:
            tmap = {kv["Key"]: kv["Value"] for kv in t["Tags"]}
            self.assertEqual(tmap["Project"], "zams-bench")
            self.assertEqual(tmap["RunId"], "v03-ref-01")

    def test_container_image_cache_all_4round_invariants(self):
        import io
        import os
        import tarfile

        # 1. Frozen sky130-core-v0.3 strictly forbids any non-off cache_mode
        assert_cache_allowed("sky130-core-v0.3", "off")
        for bad_mode in ("local", "s3-read", "s3-rw"):
            with self.assertRaisesRegex(ValueError, "strictly forbidden"):
                assert_cache_allowed("sky130-core-v0.3", bad_mode)
        assert_cache_allowed("sky130-large-v0.3", "local")
        assert_cache_allowed("ihp-core-v0.4", "s3-rw")

        # 2. Pure /proc/cpuinfo signature is deterministic & ignores whitespace/flag order
        cpu_a = "vendor_id\t: AuthenticAMD\ncpu family\t: 26\nmodel\t\t: 2\nstepping\t: 1\nmodel name\t: AMD EPYC Zen 5\nflags\t\t: avx512f avx2 sse4_2\n\nprocessor\t: 1\nflags\t\t: sse4_2 avx2 avx512f\n"
        cpu_b = "vendor_id : AuthenticAMD\ncpu family : 26\nmodel : 2\nstepping : 1\nmodel name : AMD EPYC Zen 5\nflags : sse4_2 avx512f avx2\n"
        sig_a = parse_cpuinfo_signature(cpu_a, arch="x86_64")
        sig_b = parse_cpuinfo_signature(cpu_b, arch="x86_64")
        self.assertEqual(sig_a["cpu_sig_sha256"], sig_b["cpu_sig_sha256"])
        k1 = compute_image_cache_key(
            environment_id="env-m8a", engine_build_id="a" * 64, cpu_sig_sha256=sig_a["cpu_sig_sha256"],
        )
        k2 = compute_image_cache_key(
            environment_id="env-m8a", engine_build_id="b" * 64, cpu_sig_sha256=sig_a["cpu_sig_sha256"],
        )
        self.assertNotEqual(k1, k2)

        # 3. Compiler probe validation rejects empty probes
        self.assertFalse(validate_compiler_probe({"gcc_14": None, "rustc": None}))
        self.assertTrue(validate_compiler_probe({"gcc_14": "gcc-14 14.2.0", "rustc": None}, require_rust=False))
        self.assertFalse(validate_compiler_probe({"gcc_14": "gcc-14 14.2.0", "rustc": None}, require_rust=True))
        self.assertTrue(validate_compiler_probe({"gcc_14": "gcc-14 14.2.0", "rustc": "rustc 1.101.0"}, require_rust=True))

        # 4. Pre-load tarball validation: legacy + Docker 25+ OCI + tag/multi-image/symlink/mismatch rejection
        cfg_hex = "1" * 64
        cfg_digest = f"sha256:{cfg_hex}"

        def _make_tar(path: Path, files: dict[str, bytes], symlink_name: str | None = None) -> None:
            with tarfile.open(path, "w") as tf:
                for name, data in files.items():
                    ti = tarfile.TarInfo(name=name)
                    ti.size = len(data)
                    tf.addfile(ti, io.BytesIO(data))
                if symlink_name:
                    sl = tarfile.TarInfo(name=symlink_name)
                    sl.type = tarfile.SYMTYPE
                    sl.linkname = "/etc/passwd"
                    tf.addfile(sl)

        with tempfile.TemporaryDirectory() as td:
            tdir = Path(td)
            # Legacy valid tagless archive
            leg = tdir / "legacy.tar"
            _make_tar(leg, {"manifest.json": json.dumps([{"Config": f"{cfg_hex}.json", "RepoTags": None}]).encode()})
            info = inspect_and_validate_image_archive(leg, expected_image_id=cfg_digest)
            self.assertEqual(info["config_digest"], cfg_digest)
            self.assertFalse(info["has_oci_index"])

            # Docker 25+ OCI valid tagless archive (manifest.json + index.json + matching OCI manifest blob)
            oci_man_bytes = json.dumps({"config": {"digest": cfg_digest}}).encode()
            oci_man_hex = hashlib.sha256(oci_man_bytes).hexdigest()
            oci_ok = tdir / "oci_ok.tar"
            _make_tar(oci_ok, {
                "manifest.json": json.dumps([{"Config": f"blobs/sha256/{cfg_hex}", "RepoTags": []}]).encode(),
                "index.json": json.dumps({"manifests": [{"digest": f"sha256:{oci_man_hex}", "annotations": {}}]}).encode(),
                f"blobs/sha256/{oci_man_hex}": oci_man_bytes,
            })
            info2 = inspect_and_validate_image_archive(oci_ok, expected_image_id=cfg_digest)
            self.assertTrue(info2["has_oci_index"])
            self.assertEqual(info2["config_digest"], cfg_digest)

            # Reject RepoTags tag-overwrite
            bad_tag = tdir / "bad_tag.tar"
            _make_tar(bad_tag, {"manifest.json": json.dumps([{"Config": f"{cfg_hex}.json", "RepoTags": ["evil:latest"]}]).encode()})
            with self.assertRaisesRegex(ValueError, "tagless archive required"):
                inspect_and_validate_image_archive(bad_tag)

            # Reject OCI index.json tag annotation (Codex R3 P1 #1)
            bad_oci_ann = tdir / "bad_oci_ann.tar"
            _make_tar(bad_oci_ann, {
                "manifest.json": json.dumps([{"Config": f"blobs/sha256/{cfg_hex}", "RepoTags": []}]).encode(),
                "index.json": json.dumps({"manifests": [{"digest": f"sha256:{oci_man_hex}", "annotations": {"io.containerd.image.name": "docker.io/library/ubuntu:24.04"}}]}).encode(),
                f"blobs/sha256/{oci_man_hex}": oci_man_bytes,
            })
            with self.assertRaisesRegex(ValueError, "forbidden tag/name annotation"):
                inspect_and_validate_image_archive(bad_oci_ann)

            # Reject OCI config digest mismatch
            other_man_bytes = json.dumps({"config": {"digest": f"sha256:{'2' * 64}"}}).encode()
            other_hex = hashlib.sha256(other_man_bytes).hexdigest()
            bad_oci_cfg = tdir / "bad_oci_cfg.tar"
            _make_tar(bad_oci_cfg, {
                "manifest.json": json.dumps([{"Config": f"blobs/sha256/{cfg_hex}", "RepoTags": []}]).encode(),
                "index.json": json.dumps({"manifests": [{"digest": f"sha256:{other_hex}"}]}).encode(),
                f"blobs/sha256/{other_hex}": other_man_bytes,
            })
            with self.assertRaisesRegex(ValueError, "OCI index.json config digest"):
                inspect_and_validate_image_archive(bad_oci_cfg)

            # Reject multi-image archive & symlink archive
            multi = tdir / "multi.tar"
            _make_tar(multi, {"manifest.json": json.dumps([{"Config": f"{cfg_hex}.json"}, {"Config": f"{cfg_hex}.json"}]).encode()})
            with self.assertRaisesRegex(ValueError, "exactly 1 image entry"):
                inspect_and_validate_image_archive(multi)
            sym = tdir / "sym.tar"
            _make_tar(sym, {"manifest.json": json.dumps([{"Config": f"{cfg_hex}.json"}]).encode()}, symlink_name="evil_link")
            with self.assertRaisesRegex(ValueError, "disallowed archive member type"):
                inspect_and_validate_image_archive(sym)

            # 5. Domain-separated canonical HMAC, key rotation, 0600 keyring & recovery state machine
            kr_path = tdir / "keyring.json"
            kr_data = {
                "active_key_id": "k2",
                "keys": {"k1": "11" * 32, "k2": "22" * 32},
            }
            kr_path.write_text(json.dumps(kr_data), encoding="utf-8")
            os.chmod(kr_path, 0o644)
            with self.assertRaisesRegex(ValueError, "overly permissive mode"):
                load_hmac_keyring(kr_path)
            os.chmod(kr_path, 0o600)
            kr = load_hmac_keyring(kr_path)

            signed = sign_cache_meta({"cache_key": k1, "image_id": cfg_digest, "created_at": 1_700_000_000}, kr)
            self.assertEqual(signed["hmac_key_id"], "k2")
            self.assertTrue(verify_cache_meta(signed, kr))
            # Key rotation: old k1-signed meta still verifies under rotated keyring
            kr_old = {"active_key_id": "k1", "keys": {"k1": "11" * 32}}
            signed_old = sign_cache_meta({"cache_key": k1, "image_id": cfg_digest, "created_at": 1_700_000_000}, kr_old)
            self.assertTrue(verify_cache_meta(signed_old, kr))
            # Tampered meta -> HMAC_INVALID (never auto-overwrite!)
            tampered = {**signed, "image_id": f"sha256:{'9' * 64}"}
            self.assertEqual(classify_s3_cache_state(tampered, keyring=kr, blob_exists_and_valid=True, now_ts=1_700_000_100), "HMAC_INVALID")
            # Valid HMAC + missing/corrupt blob -> REPAIR_WITH_ETAG
            self.assertEqual(classify_s3_cache_state(signed, keyring=kr, blob_exists_and_valid=False, now_ts=1_700_000_100), "REPAIR_WITH_ETAG")
            # Valid HMAC + expired (>30d) -> REFRESH_WITH_ETAG
            self.assertEqual(classify_s3_cache_state(signed, keyring=kr, blob_exists_and_valid=True, now_ts=1_700_000_000 + 31 * 86400), "REFRESH_WITH_ETAG")
            # Valid HMAC + fresh + valid blob -> HIT
            self.assertEqual(classify_s3_cache_state(signed, keyring=kr, blob_exists_and_valid=True, now_ts=1_700_000_100), "HIT")
            # 404 -> MISS_PUT_IF_NONE_MATCH
            self.assertEqual(classify_s3_cache_state(None, keyring=kr, blob_exists_and_valid=False), "MISS_PUT_IF_NONE_MATCH")

            # 0600 cache plan file
            plan_p = tdir / "cache_plan.json"
            write_s3_cache_plan(plan_p, {"url": "https://example.invalid/signed"})
            self.assertEqual(plan_p.stat().st_mode & 0o777, 0o600)

            # 6. Atomic lease acquisition + lease-aware prune + Docker shared-lock refusal (Codex R4 P1-1 & P1-2)
            croot = tdir / "croot"
            shared_dir = tdir / "docker_shared_lock"
            fake_adir = Path(__file__).resolve().parent.parent / "simulators" / "ngspice-47"
            import tomllib
            fake_cfg = tomllib.loads((fake_adir / "adapter.toml").read_text(encoding="utf-8"))
            fake_prov = compute_engine_build_id(fake_adir, fake_cfg)
            fake_built = {
                "status": "BUILT",
                "image_tag": "osb3-ngspice-47:test",
                "provenance": {
                    **fake_prov,
                    "image_id": cfg_digest,
                    "compiler_probe": {"gcc_14": "gcc-14 14.2.0", "gxx_14": "g++-14 14.2.0", "rustc": None},
                },
            }
            with mock.patch("osb.cache.build_engine_image", return_value=fake_built), \
                 mock.patch("osb.cache._inspect_local_image_id", return_value=cfg_digest), \
                 mock.patch("osb.cache._active_containers_for_image", return_value=[]):
                # First call: MISS_BUILT + acquires lease inside global lock
                r1 = ensure_engine_image(
                    fake_adir, fake_cfg, environment_id="env-m8a", suite_id="sky130-large-v0.3",
                    runtime="docker", cache_mode="local", cache_root=croot,
                    shared_lock_dir=shared_dir, cpu_sig=sig_a,
                )
                self.assertEqual(r1["cache_status"], "MISS_BUILT")
                self.assertIsNotNone(r1["lease"])
                _, leases_dir, shared_ok = resolve_lock_and_lease_paths("docker", croot, shared_lock_dir=shared_dir)
                self.assertTrue(shared_ok)
                self.assertTrue(is_image_leased(leases_dir, cfg_digest))

                # Second call: LOCAL_HIT (no rebuild!)
                with mock.patch("osb.cache.build_engine_image", side_effect=AssertionError("must not rebuild on LOCAL_HIT")):
                    r2 = ensure_engine_image(
                        fake_adir, fake_cfg, environment_id="env-m8a", suite_id="sky130-large-v0.3",
                        runtime="docker", cache_mode="local", cache_root=croot,
                        shared_lock_dir=shared_dir, cpu_sig=sig_a,
                    )
                self.assertEqual(r2["cache_status"], "LOCAL_HIT")
                self.assertEqual(r2["image_tag"], cfg_digest)

                # Seed a newer fake entry so cfg_digest falls outside keep_per_engine=1 -> prune MUST skip leased cfg_digest!
                newer_meta = croot / "meta" / ("f" * 64 + ".json")
                newer_meta.write_text(json.dumps({
                    "engine_id": "ngspice-47", "image_id": f"sha256:{'3' * 64}", "created_at": 9_999_999_999,
                }), encoding="utf-8")
                pr = prune_local_cache(
                    runtime="docker", cache_root=croot, keep_per_engine=1,
                    shared_lock_dir=shared_dir, dry_run=True,
                )
                self.assertIn(cfg_digest, pr["skipped_active"])
                self.assertNotIn(cfg_digest, pr["removed"])

                # Release leases -> now prune sees cfg_digest as removable!
                r1["lease"].release()
                r2["lease"].release()
                self.assertFalse(is_image_leased(leases_dir, cfg_digest))
                pr2 = prune_local_cache(
                    runtime="docker", cache_root=croot, keep_per_engine=1,
                    shared_lock_dir=shared_dir, dry_run=True,
                )
                self.assertIn(cfg_digest, pr2["removed"])

            # Docker prune MUST fail closed if shared daemon lock/lease dir is not writable (Codex R4 P1-1)
            unwritable = tdir / "not_a_dir"
            unwritable.write_text("file-blocking-mkdir", encoding="utf-8")
            with self.assertRaisesRegex(PermissionError, "shared daemon lock/lease dir"):
                prune_local_cache(runtime="docker", cache_root=croot, shared_lock_dir=unwritable, dry_run=True)


if __name__ == "__main__":
    unittest.main()
