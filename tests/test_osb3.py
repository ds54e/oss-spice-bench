# SPDX-License-Identifier: Apache-2.0
"""Comprehensive unit tests for clean-slate osb/3 core (schema, admission, 4-View scoring, diff, replay)."""
import json
import tempfile
import unittest
from pathlib import Path

from osb import OSB_PROTOCOL_ID, OSB_SCHEMA_VERSION
from osb.__main__ import main as osb_cli_main
from osb.aws_campaign import build_m8a_guest_script, check_m8a_budget
from osb.build import UNIFORM_BASE_IMAGE, compute_engine_build_id
from osb.diff import diff_campaigns, render_diff_markdown
from osb.replay import assert_replay_matches_published, replay_campaign
from osb.run import build_abba_schedule, run_pair_deck_block, write_pair_evidence
from osb.schema import (
    canonical_json,
    validate_adapter_config,
    validate_ledger_entry,
    validate_temporal_lock,
)
from osb.score import (
    dolan_more_profile,
    evaluate_oracle_consensus,
    normalize_cross_vm_timings,
    select_verified_core_decks,
)
from osb.verify import extract_max_q_fraction, score_against_all_oracles


def _cand(cid, bucket, org, lineage, origin="REAL_RC_PEX", oracles=None, pairs=None, sha_digit="a"):
    return {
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
        "deck_sha256": sha_digit * 64,
        "phase0": {"floor_oracle": "ngspice-47", "horizon_adjustments": 1},
        "phase1": {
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
        },
    }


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

    def test_binary_mechanical_oracle_refutation(self):
        # 2 agreeing + 1 disagreeing (> 20%) MUST yield ORACLE_DISPUTED (zero majority vote)
        oracles = {
            "ngspice-47": {"status": "SELF_CONVERGED", "backend": "ng"},
            "xyce": {"status": "SELF_CONVERGED", "backend": "xyce"},
            "ohmic": {"status": "SELF_CONVERGED", "backend": "ohmic"},
        }
        pairs = {"ngspice-47|xyce": 0.04, "ngspice-47|ohmic": 0.25, "ohmic|xyce": 0.24}
        res = evaluate_oracle_consensus(oracles, pairs)
        self.assertEqual(res["verdict"], "ORACLE_DISPUTED")
        self.assertEqual(len(res["dispute_pairs"]), 2)

        # Single oracle -> SINGLE_ORACLE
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
        # Round-robin starts with RF_BICMOS_PLL picking REAL_RC_PEX over REAL_C_PEX
        self.assertEqual(sel["admitted_ids"][0], "rf-rc")
        self.assertEqual(sel["dispositions"]["an-dup-lin"]["status"], "DEFERRED_LINEAGE_CAP")
        self.assertEqual(sel["dispositions"]["ms-2"]["status"], "DEFERRED_CAP")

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
                {"deck_id": "d-rf", "engine_id": "zams", "vm_id": "vm-zams", "anchor_walls_s": [100, 100, 101, 99], "contestant_walls_s": [50, 50, 51, 49]},
                {"deck_id": "d-dc", "engine_id": "zams", "vm_id": "vm-zams", "anchor_walls_s": [200, 200, 200, 200], "contestant_walls_s": [100, 100, 100, 100]},
                # Unstable spread test on d-an (100 vs 110 -> 10% > 5%)
                {"deck_id": "d-an", "engine_id": "zams", "vm_id": "vm-zams", "anchor_walls_s": [100, 100, 100, 100], "contestant_walls_s": [80, 80, 80, 80]},
                {"deck_id": "d-an", "engine_id": "ohmic", "vm_id": "vm-ohmic", "anchor_walls_s": [110, 110, 110, 110], "contestant_walls_s": [90, 90, 90, 90]},
            ]
            rec = [
                {"engine_id": "ngspice-47", "deck_id": "d-rf", "status": "PASS", "per_oracle_q": {"xyce": 0.04, "ohmic": 0.06}},
                {"engine_id": "ngspice-47", "deck_id": "d-dc", "status": "PASS", "per_oracle_q": {"xyce": 0.03, "ohmic": 0.05}},
                {"engine_id": "zams", "deck_id": "d-rf", "status": "PASS", "per_oracle_q": {"ngspice-47": 0.12, "xyce": 0.15, "ohmic": 0.11}},
                {"engine_id": "zams", "deck_id": "d-dc", "status": "PASS", "per_oracle_q": {"ngspice-47": 0.20, "xyce": 0.22, "ohmic": 0.18}},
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
            # Zams is 2x faster on both anchored decks -> 100% at tau <= 1.05x
            self.assertEqual(rep["dolan_more"]["profiles"]["zams"]["1.05x"]["pct"], 100.0)
            self.assertEqual(rep["accuracy_margin"]["zams"]["max_q"], 0.22)

            pub_dir = tdir / "pub"
            pub_dir.mkdir()
            (pub_dir / "dolan_more.json").write_text(canonical_json(rep["dolan_more"]))
            (pub_dir / "coverage_taxonomy.json").write_text(canonical_json({"recommended": rep["coverage_recommended"], "default": rep["coverage_default"]}))
            (pub_dir / "pairwise_matrix.json").write_text(canonical_json(rep["pairwise_matrix"]))
            (pub_dir / "accuracy_margin.json").write_text(canonical_json(rep["accuracy_margin"]))
            (pub_dir / "SUMMARY.md").write_text(rep["summary_md"])
            assert_replay_matches_published(rep, pub_dir)

            # Strict diff comparability gate suppresses speed ratios when environment_id changes
            b1 = {"meta": meta, "rows": [{"engine_id": "zams", "deck_id": "d-rf", "status": "PASS", "normalized_s": 50.0, "worst_q": 0.15}]}
            m2 = {**meta, "campaign_id": "v03-test-2", "environment_id": "different-host"}
            b2 = {"meta": m2, "rows": [{"engine_id": "zams", "deck_id": "d-rf", "status": "PASS", "normalized_s": 40.0, "worst_q": 0.12}]}
            d = diff_campaigns(b1, b2)
            self.assertFalse(d["comparable_speed"])
            self.assertIsNone(d["identical_pass_set_speedups"])
            self.assertIn("Speed Ratios Suppressed", render_diff_markdown(d))

    def test_build_provenance_verify_run_and_cli(self):
        with tempfile.TemporaryDirectory() as tmp:
            tdir = Path(tmp)
            adp_dir = tdir / "sim_neospice"
            adp_dir.mkdir()
            (adp_dir / "Dockerfile").write_text(f"FROM {UNIFORM_BASE_IMAGE}\nRUN echo gcc-14 -march=native\n")
            (adp_dir / "run").write_text("#!/bin/sh\nexec neospice \"$@\"\n")
            prov = compute_engine_build_id(adp_dir, _adapter("neospice", ["--set", "wnflag=1"]))
            self.assertEqual(len(prov["engine_build_id"]), 64)

            # Reject -ffast-math in Dockerfile
            (adp_dir / "Dockerfile").write_text(f"FROM {UNIFORM_BASE_IMAGE}\nRUN gcc -ffast-math\n")
            with self.assertRaisesRegex(ValueError, "ffast-math"):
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

            # Self-exclusion removing sole second oracle -> ORACLE_INELIGIBLE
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
            self.assertTrue(blk["short_runtime"])
            self.assertEqual(len(calls), 11)  # 1 DEFAULT + 2 warmup + 8 measured

            # CLI admit smoke test
            lp = tdir / "ledger.jsonl"
            lp.write_text(json.dumps(_cand("d-rf", "RF_BICMOS_PLL", "o1", "l1", sha_digit="1")) + "\n")
            out_p = tdir / "admit.json"
            self.assertEqual(osb_cli_main(["admit", "--ledger", str(lp), "--n-target", "1", "--out", str(out_p)]), 0)
            self.assertEqual(json.loads(out_p.read_text())["admitted_ids"], ["d-rf"])

    def test_repo_all_7_simulator_adapters_and_gcc14_parity(self):
        import tomllib
        sim_root = Path(__file__).resolve().parent.parent / "simulators"
        expected = ["neospice", "ngspice-47", "ohmic", "sansho", "sumac", "xyce", "zams"]
        for eng in expected:
            edir = sim_root / eng
            cfg = tomllib.loads((edir / "adapter.toml").read_text(encoding="utf-8"))
            self.assertEqual(cfg["engine_id"], eng)
            prov = compute_engine_build_id(edir, cfg)
            self.assertEqual(len(prov["engine_build_id"]), 64)
            df_txt = (edir / "Dockerfile").read_text(encoding="utf-8")
            self.assertIn("gcc-14", df_txt, f"{eng}: Dockerfile must use uniform gcc-14")

    def test_m8a_budget_guards_and_guest_script_syntax(self):
        import subprocess
        with tempfile.TemporaryDirectory() as tmp:
            lp = Path(tmp) / "ledger.json"
            b = check_m8a_budget(lp, hours=4)
            self.assertLessEqual(b["total_cents"], 3800)
            lp.write_text(json.dumps({"entries": [{"reserved_cents": 3700}]}))
            with self.assertRaisesRegex(ValueError, "budget cap exceeded"):
                check_m8a_budget(lp, hours=4, is_retry=False)
            # Retry buffer up to $48 hard cap allows +$10
            b_retry = check_m8a_budget(lp, hours=2, is_retry=True)
            self.assertLessEqual(b_retry["total_cents"], 4800)
            with self.assertRaisesRegex(ValueError, "watchdog hours"):
                check_m8a_budget(lp, hours=9)

            script = build_m8a_guest_script(
                mode="pair", manifest_rel="suites/sky130-core-v0.3/manifest.json",
                campaign_id="v03-test", vm_id="v03-pair-zams", engine="zams", hours=4,
            )
            self.assertIn("SwapTotal", script)
            self.assertIn("size=6G", script)
            self.assertIn("gcc-14", script)
            subprocess.run(["bash", "-n"], input=script, text=True, check=True)

    def test_v03_exec_score_dispatch_real_verify_v02(self):
        from osb.v03_exec import _score_v02_dispatch
        t = [i * 1e-9 for i in range(101)]
        plot = {"time": t, "v(x)": [0.9 + 0.5 * (i / 100.0) for i in range(101)], "i(vdd)": [-1e-3 for _ in range(101)]}
        r_an = _score_v02_dispatch("analog", plot, plot, {"vectors": ["v(x)"], "final_time_s": 1e-7, "start_s": 0.0, "supply_vectors": ["i(vdd)"]})
        self.assertEqual(r_an["status"], "PASS")
        sw = {"time": t, "v(y)": [0.0 if i < 50 else 1.8 for i in range(101)], "i(vdd)": [-1e-3 for _ in range(101)]}
        r_sw = _score_v02_dispatch("switching", sw, sw, {"vectors": ["v(y)"], "tclk_s": 5e-8, "sample_times": [2e-8, 8e-8], "start_s": 0.0, "final_time_s": 1e-7, "supply_vectors": ["i(vdd)"]})
        self.assertEqual(r_sw["status"], "PASS")


if __name__ == "__main__":
    unittest.main()
