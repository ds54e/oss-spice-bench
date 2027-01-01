# SPDX-License-Identifier: Apache-2.0
"""Unit tests for osb/4 Per-Deck Multi-Engine Interleaved VM scheduler (osb/aws_run_v04.py)."""
from __future__ import annotations

import io
import json
import subprocess
import tarfile
import tempfile
import unittest
from pathlib import Path

from osb.__main__ import main as osb_cli_main
from osb.cache import VALID_CACHE_MODES, inspect_and_validate_image_archive
from osb.aws_run_v04 import (
    HARD_VM_WATCHDOG_HOURS,
    MAX_VM_COMPUTE_HOURS,
    apply_phase_c_timeout_early_stop,
    assert_osb4_suite_allowed,
    build_osb4_ec2_launch_args,
    build_osb4_guest_script,
    can_copack_large_default_on_vm_a,
    generate_balanced_rotations,
    plan_osb4_vm_jobs,
    select_phase_c_schedule,
    select_self_conv_audit_decks,
)


class TestOsb4Runner(unittest.TestCase):
    ENGINES_7 = ["ngspice-47", "neospice", "xyce", "ohmic", "sumac", "sansho", "zams"]
    ENGINES_8 = ENGINES_7 + ["electronsim"]

    def test_refuses_frozen_v03_suite(self) -> None:
        with self.assertRaises(ValueError):
            assert_osb4_suite_allowed("sky130-core-v0.3")
        with self.assertRaises(ValueError):
            plan_osb4_vm_jobs(
                campaign_id="bad",
                suite_id="sky130-core-v0.3",
                track="core",
                deck_ids=["d1"],
                engines=self.ENGINES_7,
            )

    def test_e1_phase_c_schedule_and_early_stop(self) -> None:
        self.assertEqual(select_phase_c_schedule(15.0, track="core")["tier_label"], "CORE_FAST_1W4M")
        self.assertEqual(select_phase_c_schedule(75.0, track="core")["tier_label"], "CORE_MED_1W2M")
        self.assertEqual(select_phase_c_schedule(180.0, track="core")["tier_label"], "CORE_SLOW_SINGLE_SHOT")
        self.assertEqual(select_phase_c_schedule(None, track="core")["tier_label"], "SINGLE_SHOT_NO_CONVERGENCE")
        # Large ALWAYS returns SINGLE_SHOT even if t_tier <= 30s (Codex E3 theorem!)
        self.assertEqual(select_phase_c_schedule(10.0, track="large")["tier_label"], "LARGE_SINGLE_SHOT")

        # Per-engine early stop on TIMEOUT does NOT downgrade other engines
        rots = generate_balanced_rotations(["a", "b", "c"], n_rounds=5, campaign_id="c1", deck_id="d1")
        calls = {"a": 0, "b": 0, "c": 0}

        def fake_run(eid: str, ridx: int) -> dict:
            calls[eid] += 1
            if eid == "b" and ridx == 0:
                return {"status": "TIMEOUT", "wall_s": 300.0}
            return {"status": "OK", "wall_s": 5.0}

        hist = apply_phase_c_timeout_early_stop(rots, run_fn=fake_run)
        self.assertEqual(calls["a"], 5)
        self.assertEqual(calls["c"], 5)
        self.assertEqual(calls["b"], 1)
        self.assertEqual(hist["b"][1]["status"], "SKIPPED_AFTER_TIMEOUT")

    def test_balanced_rotations_deterministic_and_balanced(self) -> None:
        r1 = generate_balanced_rotations(self.ENGINES_7, n_rounds=5, campaign_id="c1", deck_id="d1")
        r2 = generate_balanced_rotations(self.ENGINES_7, n_rounds=5, campaign_id="c1", deck_id="d1")
        self.assertEqual(r1, r2)
        for rnd in r1:
            self.assertEqual(sorted(rnd), sorted(self.ENGINES_7))
        # Consecutive rounds do not keep the exact same first engine
        self.assertNotEqual(r1[0][0], r1[1][0])

    def test_e3_large_plan_strictly_bounded_under_8h_per_vm(self) -> None:
        plan = plan_osb4_vm_jobs(
            campaign_id="v04-sky130-large",
            suite_id="sky130-large-v0.4",
            track="large",
            deck_ids=["openram-1k-sram", "sky130-ook-23k-rc", "vga-core-38k-rc"],
            engines=self.ENGINES_8,
        )
        self.assertTrue(plan["within_hard_budget"])
        self.assertEqual(len(plan["mandatory_self_conv_decks"]), 1)  # ceil(0.10 * 3) = 1
        for job in plan["jobs"]:
            self.assertLessEqual(job["worst_case_compute_h"], MAX_VM_COMPUTE_HOURS)
            self.assertLessEqual(job["watchdog_hours"], HARD_VM_WATCHDOG_HOURS)
            self.assertEqual(job["cache_mode"], "s3-rw")
            self.assertIn(job["cache_mode"], VALID_CACHE_MODES)
        self.assertGreater(plan["conditional_self_conv_reserve_cents"], 0)
        self.assertEqual(
            plan["worst_case_total_cents"],
            plan["total_estimated_cents"] + plan["conditional_self_conv_reserve_cents"],
        )
        # Every Large deck has an exclusive single-VM Phase C timed job across ALL 8 engines
        timed_jobs = [j for j in plan["jobs"] if j["phase_role"] == "PHASE_C_TIMED_EXCLUSIVE"]
        self.assertEqual(len(timed_jobs), 3)
        for tj in timed_jobs:
            self.assertEqual(tj["worst_case_compute_h"], 4.0)
            self.assertEqual(len(tj["engines"]), 8)

        # Codex + Carbon E3 co-pack theorem: respects BOTH <= 6.5h compute AND <= vm_a_watchdog_hours - 1.0h!
        self.assertFalse(can_copack_large_default_on_vm_a(2.5, n_engines=8, vm_a_watchdog_hours=5))
        self.assertTrue(can_copack_large_default_on_vm_a(2.5, n_engines=8, vm_a_watchdog_hours=8))
        self.assertFalse(can_copack_large_default_on_vm_a(2.6, n_engines=8, vm_a_watchdog_hours=8))

    def test_core_plan_6_decks_within_budget_and_iam_compliant_launch_args(self) -> None:
        decks = [f"ihp-deck-{i}" for i in range(1, 7)]
        plan = plan_osb4_vm_jobs(
            campaign_id="v04-ihp-core",
            suite_id="ihp-core-v0.4",
            track="core",
            deck_ids=decks,
            engines=self.ENGINES_7,
        )
        self.assertTrue(plan["within_planned_budget"])
        self.assertEqual(len(plan["mandatory_self_conv_decks"]), 1)
        for job in plan["jobs"]:
            self.assertLessEqual(job["worst_case_compute_h"], MAX_VM_COMPUTE_HOURS)
            self.assertLessEqual(job["watchdog_hours"], HARD_VM_WATCHDOG_HOURS)

        args = build_osb4_ec2_launch_args(
            ami="ami-123",
            instance_type="m8a.2xlarge",
            key_name="k",
            subnet="subnet-1",
            security_group="sg-1",
            campaign_id="v04-ihp-core",
            vm_id="v04-ihp-core-01",
            client_token="tok-1",
            suite_id="ihp-core-v0.4",
            watchdog_hours=6,
        )
        joined = " ".join(args)
        self.assertIn('"HttpTokens": "required"', joined)
        self.assertIn('"Encrypted": true', joined)
        self.assertIn('"VolumeSize": 60', joined)

    def test_seeded_10pct_audit_is_deterministic(self) -> None:
        decks = [f"d{i}" for i in range(12)]
        a1 = select_self_conv_audit_decks(decks, campaign_id="camp-x")
        a2 = select_self_conv_audit_decks(list(reversed(decks)), campaign_id="camp-x")
        self.assertEqual(a1, a2)
        self.assertEqual(len(a1), 2)  # ceil(12 * 0.10) = 2

    def test_guest_script_hardening_planner_roundtrip_and_bash_syntax(self) -> None:
        sha = "a" * 40
        # Round-trip EVERY job emitted by plan_osb4_vm_jobs() (both core and large) into build_osb4_guest_script()
        for track, suite_id, decks in (
            ("core", "ihp-sg13g2-core-v0.4", ["ihp-opamp-01", "ihp-pll-02", "ihp-ldo-03"]),
            ("large", "sky130-large-v0.4", ["sky130-sram-1k", "sky130-vga-38k"]),
        ):
            plan = plan_osb4_vm_jobs(
                campaign_id=f"v04-{track}-rt",
                suite_id=suite_id,
                track=track,
                deck_ids=decks,
                engines=self.ENGINES_8,
            )
            for job in plan["jobs"]:
                script = build_osb4_guest_script(
                    campaign_id=plan["campaign_id"],
                    suite_id=plan["suite_id"],
                    vm_id=job["vm_id"],
                    track=job["track"],
                    phase_role=job["phase_role"],
                    engines=job["engines"],
                    decks=job["decks"],
                    git_ref="main",
                    expected_commit=sha,
                    cache_mode=job["cache_mode"],
                    s3_cache_bucket="my-osb4-cache",
                )
                self.assertIn("gcc-14 -O2 -static -Wall -Wextra -Werror osb_exec.c", script)
                self.assertIn("gcc-14 -O3 -g0 -march=native calib.c", script)
                self.assertIn("/var/lock/osb-image-cache-docker/leases", script)
                self.assertIn("OSB_CACHE_MODE=s3-rw", script)
                self.assertIn("awscli-exe-linux-", script)
                self.assertIn("grep -qE '^SwapTotal:[[:space:]]+0 kB$' /proc/meminfo", script)
                proc = subprocess.run(["bash", "-n"], input=script, text=True, capture_output=True)
                self.assertEqual(proc.returncode, 0, f"bash -n failed for {job['vm_id']}: {proc.stderr}")

        # Local mode also parses cleanly and does not require awscli
        script_local = build_osb4_guest_script(
            campaign_id="v04-ihp-core",
            suite_id="ihp-sg13g2-core-v0.4",
            vm_id="v04-ihp-core-01",
            track="core",
            phase_role="ALL_PHASES_INTERLEAVED",
            engines=["ngspice-47", "ohmic"],
            decks=["ihp-opamp-01"],
            git_ref="main",
            expected_commit=sha,
            cache_mode="local",
        )
        self.assertIn("OSB_CACHE_MODE=local", script_local)
        self.assertNotIn("awscli-exe-linux-", script_local)
        self.assertEqual(subprocess.run(["bash", "-n"], input=script_local, text=True).returncode, 0)

        # Fail closed on frozen v0.3, invalid phase_role, bad commit SHA, duplicate decks,
        # engine traversal, flag-injection git_ref, bad repo_url, and s3-rw without bucket
        bad_cases = [
            dict(suite_id="sky130-core-v0.3"),
            dict(phase_role="BOGUS_ROLE"),
            dict(expected_commit="not-a-sha"),
            dict(expected_commit="g" * 40),
            dict(decks=["d1", "d1"]),
            dict(engines=["../evil"]),
            dict(git_ref="--upload-pack=id"),
            dict(repo_url="--upload-pack=id"),
            dict(cache_mode="s3-rw", s3_cache_bucket=None),
        ]
        base_kw = dict(
            campaign_id="v04-test",
            suite_id="ihp-sg13g2-core-v0.4",
            vm_id="v1",
            track="core",
            phase_role="ALL_PHASES_INTERLEAVED",
            engines=["ngspice-47"],
            decks=["d1"],
            git_ref="main",
            expected_commit=sha,
            cache_mode="local",
            s3_cache_bucket=None,
            repo_url="https://github.com/ds54e/oss-spice-bench",
        )
        for overrides in bad_cases:
            kw = {**base_kw, **overrides}
            with self.subTest(overrides=overrides):
                with self.assertRaises(ValueError):
                    build_osb4_guest_script(**kw)

    def test_cache_archive_safe_in_archive_hardlinks_and_tamper_blocks(self) -> None:
        cfg_hex = "9" * 64
        cfg_digest = f"sha256:{cfg_hex}"
        manifest_bytes = json.dumps([{"Config": f"{cfg_hex}.json", "RepoTags": None}]).encode()

        def _build_tar(path: Path, files: list[tuple[str, bytes]], hardlinks: list[tuple[str, str]] = (), symlinks: list[tuple[str, str]] = ()) -> None:
            with tarfile.open(path, "w") as tf:
                for name, data in files:
                    ti = tarfile.TarInfo(name)
                    ti.size = len(data)
                    tf.addfile(ti, io.BytesIO(data))
                for src, dst in hardlinks:
                    hl = tarfile.TarInfo(src)
                    hl.type = tarfile.LNKTYPE
                    hl.linkname = dst
                    tf.addfile(hl)
                for src, dst in symlinks:
                    sl = tarfile.TarInfo(src)
                    sl.type = tarfile.SYMTYPE
                    sl.linkname = dst
                    tf.addfile(sl)

        with tempfile.TemporaryDirectory() as td:
            tdir = Path(td)
            # 1. Legitimate docker/podman save deduplicated layer.tar hardlink + canonical layer symlinks + empty repositories PASS
            layer_a = "1" * 64
            layer_b = "2" * 64
            layer_c = "3" * 64
            blob_a = "a" * 64
            blob_b = "b" * 64
            ok = tdir / "ok_links.tar"
            _build_tar(
                ok,
                [
                    ("manifest.json", manifest_bytes),
                    ("repositories", b"{}"),
                    (f"{cfg_hex}.json", b"{}"),
                    (f"{blob_a}.tar", b"layerdata"),
                    (f"blobs/sha256/{blob_b}", b"ocilayer"),
                    (f"{layer_a}/layer.tar", b"direct"),
                ],
                hardlinks=[(f"{layer_b}/layer.tar", f"{layer_a}/layer.tar")],
                symlinks=[
                    (f"{layer_c}/layer.tar", f"../{blob_a}.tar"),
                    (f"{'4' * 64}/layer.tar", f"../blobs/sha256/{blob_b}"),
                ],
            )
            info = inspect_and_validate_image_archive(ok, expected_image_id=cfg_digest)
            self.assertEqual(info["config_digest"], cfg_digest)
            self.assertEqual(info["layer_link_count"], 3)

            # 2. Dangling or forward hardlink FAILS (strict POSIX order + canonical target)
            dangling = tdir / "dangling.tar"
            _build_tar(
                dangling,
                [("manifest.json", manifest_bytes)],
                hardlinks=[(f"{layer_b}/layer.tar", f"{layer_a}/layer.tar")],
            )
            with self.assertRaisesRegex(ValueError, "dangling or forward hardlink"):
                inspect_and_validate_image_archive(dangling)

            # 2b. Forward hardlink (hardlink emitted BEFORE target regular file) FAILS
            fwd_hl = tdir / "fwd_hl.tar"
            with tarfile.open(fwd_hl, "w") as tf:
                hl = tarfile.TarInfo(f"{layer_b}/layer.tar")
                hl.type = tarfile.LNKTYPE
                hl.linkname = f"{layer_a}/layer.tar"
                tf.addfile(hl)
                for nm, data in [(f"{layer_a}/layer.tar", b"x"), ("manifest.json", manifest_bytes)]:
                    ti = tarfile.TarInfo(nm)
                    ti.size = len(data)
                    tf.addfile(ti, io.BytesIO(data))
            with self.assertRaisesRegex(ValueError, "dangling or forward hardlink"):
                inspect_and_validate_image_archive(fwd_hl)

            # 3. Path-traversal hardlink target FAILS
            escape = tdir / "escape.tar"
            _build_tar(
                escape,
                [("manifest.json", manifest_bytes)],
                hardlinks=[(f"{layer_b}/layer.tar", "../../etc/passwd")],
            )
            with self.assertRaisesRegex(ValueError, "unsafe archive hardlink target"):
                inspect_and_validate_image_archive(escape)

            # 4. Hardlink on or targeting metadata path (including legacy <64hex>.json) FAILS
            meta_src = tdir / "meta_src.tar"
            _build_tar(
                meta_src,
                [("evil.json", manifest_bytes)],
                hardlinks=[("manifest.json", "evil.json")],
            )
            with self.assertRaisesRegex(ValueError, "hardlink not permitted on metadata"):
                inspect_and_validate_image_archive(meta_src)

            cfg_hl = tdir / "cfg_hl.tar"
            _build_tar(
                cfg_hl,
                [("manifest.json", manifest_bytes), ("evil.json", b"{}")],
                hardlinks=[(f"{cfg_hex}.json", "evil.json")],
            )
            with self.assertRaisesRegex(ValueError, "hardlink not permitted on metadata"):
                inspect_and_validate_image_archive(cfg_hl)

            meta_dst = tdir / "meta_dst.tar"
            _build_tar(
                meta_dst,
                [("manifest.json", manifest_bytes)],
                hardlinks=[(f"{layer_b}/layer.tar", "manifest.json")],
            )
            with self.assertRaisesRegex(ValueError, "hardlink target not permitted on metadata"):
                inspect_and_validate_image_archive(meta_dst)

            # 5. Duplicate manifest.json AND duplicate non-metadata regular files AND trailing slash ALL FAIL
            dup_man = tdir / "dup_man.tar"
            _build_tar(
                dup_man,
                [
                    ("manifest.json", manifest_bytes),
                    ("./manifest.json", json.dumps([{"Config": f"{cfg_hex}.json", "RepoTags": ["evil:1"]}]).encode()),
                ],
            )
            with self.assertRaisesRegex(ValueError, "duplicate archive member path"):
                inspect_and_validate_image_archive(dup_man)

            dup_reg = tdir / "dup_reg.tar"
            _build_tar(
                dup_reg,
                [
                    ("manifest.json", manifest_bytes),
                    (f"{blob_a}.tar", b"first"),
                    (f"./{blob_a}.tar", b"second"),
                ],
            )
            with self.assertRaisesRegex(ValueError, "duplicate archive member path"):
                inspect_and_validate_image_archive(dup_reg)

            trail = tdir / "trail.tar"
            _build_tar(trail, [("manifest.json/", manifest_bytes)])
            with self.assertRaisesRegex(ValueError, "trailing slash"):
                inspect_and_validate_image_archive(trail)

            # 6. Non-empty legacy `repositories` tag-smuggling FAILS
            bad_repos = tdir / "bad_repos.tar"
            _build_tar(
                bad_repos,
                [
                    ("manifest.json", manifest_bytes),
                    ("repositories", json.dumps({"ubuntu": {"latest": cfg_hex}}).encode()),
                ],
            )
            with self.assertRaisesRegex(ValueError, "non-empty legacy repositories"):
                inspect_and_validate_image_archive(bad_repos)

            # 7. Non-canonical symlink AND escaping/dangling layer symlink ALL FAIL
            sym = tdir / "sym.tar"
            _build_tar(
                sym,
                [("manifest.json", manifest_bytes), (f"{blob_a}.tar", b"x")],
                symlinks=[("2222/layer.tar", f"../{blob_a}.tar")],
            )
            with self.assertRaisesRegex(ValueError, "disallowed archive member type"):
                inspect_and_validate_image_archive(sym)

            esc_sym = tdir / "esc_sym.tar"
            _build_tar(
                esc_sym,
                [("manifest.json", manifest_bytes)],
                symlinks=[(f"{layer_c}/layer.tar", "../../etc/passwd")],
            )
            with self.assertRaisesRegex(ValueError, "unsafe layer symlink target"):
                inspect_and_validate_image_archive(esc_sym)

            dangling_sym = tdir / "dangling_sym.tar"
            _build_tar(
                dangling_sym,
                [("manifest.json", manifest_bytes)],
                symlinks=[(f"{layer_c}/layer.tar", f"../{blob_a}.tar")],
            )
            with self.assertRaisesRegex(ValueError, "dangling or non-regular link"):
                inspect_and_validate_image_archive(dangling_sym)

            # 8. Real zstd-compressed archive: magic-byte detection (.tmp suffix) + early rejection NO DEADLOCK on >512 KiB
            import shutil
            if shutil.which("zstd"):
                ok_zst = tdir / "ok_links.tmp"  # non-.zst suffix tests magic-byte detection!
                subprocess.run(["zstd", "-q", "-f", "-o", str(ok_zst), str(ok)], check=True)
                info_z = inspect_and_validate_image_archive(ok_zst, expected_image_id=cfg_digest)
                self.assertEqual(info_z["config_digest"], cfg_digest)
                self.assertEqual(info_z["layer_link_count"], 3)

                # Early rejection on large (>1 MiB uncompressed) zstd tar MUST NOT deadlock zstd pipe
                big_bad = tdir / "big_bad.tar"
                with tarfile.open(big_bad, "w") as tf:
                    sl = tarfile.TarInfo("evil_link")
                    sl.type = tarfile.SYMTYPE
                    sl.linkname = "/etc/passwd"
                    tf.addfile(sl)
                    pad = b"A" * (1024 * 1024)
                    ti = tarfile.TarInfo(f"{blob_a}.tar")
                    ti.size = len(pad)
                    tf.addfile(ti, io.BytesIO(pad))
                big_bad_zst = tdir / "big_bad.tar.zst"
                subprocess.run(["zstd", "-q", "-f", "-o", str(big_bad_zst), str(big_bad)], check=True)
                with self.assertRaisesRegex(ValueError, "disallowed archive member type"):
                    inspect_and_validate_image_archive(big_bad_zst)

    def test_v04_cli_subcommands_smoke(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tdir = Path(td)
            deck = tdir / "inv.sp"
            deck.write_text(
                "* simple inverter\n"
                "Vdd vdd 0 1.8\n"
                "Vin in 0 0.9\n"
                "X1 out in vdd vdd sky130_fd_pr__pfet_01v8 w=1.0 l=0.15\n"
                "X2 out in 0 0 sky130_fd_pr__nfet_01v8 w=0.5 l=0.15\n"
                "C1 out 0 10f\n"
                ".tran 1n 10n\n"
                ".end\n",
                encoding="utf-8",
            )
            audit_out = tdir / "audit.json"
            rc = osb_cli_main(["v04-audit", "--deck", str(deck), "--pdk", "sky130", "--out-json", str(audit_out)])
            self.assertEqual(rc, 0)
            audit_data = json.loads(audit_out.read_text(encoding="utf-8"))
            self.assertEqual(audit_data["disposition"], "CORE")

            plan_out = tdir / "plan.json"
            rc2 = osb_cli_main([
                "v04-plan",
                "--campaign-id", "v04-ihp-core",
                "--suite-id", "ihp-sg13g2-core-v0.4",
                "--track", "core",
                "--decks", "d1,d2",
                "--engines", "ngspice-47,ohmic,electronsim",
                "--out-json", str(plan_out),
            ])
            self.assertEqual(rc2, 0)
            plan_data = json.loads(plan_out.read_text(encoding="utf-8"))
            self.assertEqual(plan_data["schema_version"], "osb/4")
            self.assertEqual(len(plan_data["jobs"]), 1)
            self.assertEqual(plan_data["jobs"][0]["decks"], ["d1", "d2"])

            # v04-replay CLI smoke test (both generate and byte-identical --published-dir check)
            from osb.consensus import load_lineage_registry
            from osb.v04_replay import replay_osb4_campaign
            lineage_p = Path(__file__).resolve().parents[1] / "LINEAGE.toml"
            _, reg_sha = load_lineage_registry(lineage_p)
            inp_obj = {
                "schema_version": "osb/4",
                "suite_id": "sky130-cli-smoke-v0.4",
                "lineage_registry_sha256": reg_sha,
                "roster": ["ngspice-47", "xyce", "ohmic"],
                "static_audit_records": [audit_data],
                "decks": [
                    {
                        "deck_id": audit_data["deck_id"],
                        "pdk": "sky130",
                        "calib_blocks": [{"before": 1.0, "after": 1.0}],
                        "ref_runs": {
                            "ngspice-47": {"ref_status": "OK", "ref_wall_s": 10.0},
                            "xyce": {"ref_status": "OK", "ref_wall_s": 12.0},
                            "ohmic": {"ref_status": "OK", "ref_wall_s": 8.0},
                        },
                        "pairwise_q": {
                            "ngspice-47|xyce": 0.02,
                            "ngspice-47|ohmic": 0.01,
                            "xyce|ohmic": 0.02,
                        },
                        "phase_c_runs": {
                            "ngspice-47": {"status": "OK", "wall_s": 10.0, "max_q_vs_consensus": 0.02},
                            "xyce": {"status": "OK", "wall_s": 12.0, "max_q_vs_consensus": 0.03},
                            "ohmic": {"status": "OK", "wall_s": 8.0, "max_q_vs_consensus": 0.01},
                        },
                        "default_runs": {
                            "ngspice-47": {"status": "OK", "wall_s": 10.5, "max_q_vs_consensus": 0.02},
                            "xyce": {"status": "OK", "wall_s": 12.5, "max_q_vs_consensus": 0.03},
                            "ohmic": {"status": "OK", "wall_s": 8.1, "max_q_vs_consensus": 0.01},
                        },
                    }
                ],
            }
            inp_path = tdir / "replay_inputs.json"
            inp_path.write_text(json.dumps(inp_obj), encoding="utf-8")
            rep = replay_osb4_campaign(inp_obj, lineage_path=lineage_p)
            pub_dir = tdir / "pub"
            pub_dir.mkdir()
            (pub_dir / "SUMMARY.md").write_bytes(rep["summary_md"].encode("utf-8"))
            (pub_dir / "STATIC_AUDIT.md").write_bytes(rep["static_audit_md"].encode("utf-8"))
            (pub_dir / "consensus_report.json").write_bytes(rep["report_json"].encode("utf-8"))
            rc3 = osb_cli_main(["v04-replay", "--inputs", str(inp_path), "--published-dir", str(pub_dir)])
            self.assertEqual(rc3, 0)


if __name__ == "__main__":
    unittest.main()
