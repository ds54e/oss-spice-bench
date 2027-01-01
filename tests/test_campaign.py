# SPDX-License-Identifier: Apache-2.0
"""Unit tests for osb/4 Core multi-VM merger and AWS VM orchestrator (osb/v04_campaign.py)."""

from __future__ import annotations

import hashlib
import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from osb.schema import canonical_json
from osb.campaign import (
    _verify_osb4_complete_done,
    build_osb4_aws_vm_guest_script,
    launch_osb4_aws_vm,
    merge_osb4_core_vm_bundles,
)
from osb.vm_driver import run_osb4_vm_job

REPO_ROOT = Path(__file__).resolve().parent.parent
LINEAGE_PATH = REPO_ROOT / "LINEAGE.toml"


def _make_synth_core_vm(
    base_dir: Path,
    *,
    campaign_id: str = "camp-ihp-test",
    suite_id: str = "ihp-core-v0.4",
    vm_id: str,
    deck_ids: list[str],
    roster: list[str] | None = None,
    canary_fail_engine: str | None = None,
) -> Path:
    engines = roster or ["ngspice-47", "ohmic", "electronsim", "zams"]
    vdir = base_dir / vm_id
    deck_specs = []
    for did in deck_ids:
        dp = base_dir / f"{did}.sp"
        dp.write_text(f"* {did}\nV1 a 0 1.2\nR1 a 0 1k\n.end\n", encoding="utf-8")
        deck_specs.append({"deck_id": did, "pdk": "ihp-sg13g2", "deck_path": str(dp), "top_subckt": None})

    def _canary(eid: str):
        return {"passed": eid != canary_fail_engine}

    def _exec_factory(dspec):
        def _exec(eid: str, phase: str, ridx: int):
            w = {"ngspice-47": 10.0, "ohmic": 8.0, "electronsim": 12.0, "zams": 9.0}[eid]
            return {"status": "OK", "wall_s": w, "waveform": {"t": [0.0, 1.0], "v": [0.0, 1.2]}}
        return _exec

    def _cmp_factory(dspec):
        return lambda a, b: 0.02

    run_osb4_vm_job(
        campaign_id=campaign_id,
        suite_id=suite_id,
        vm_id=vm_id,
        track="core",
        roster=engines,
        decks=deck_specs,
        lineage_path=LINEAGE_PATH,
        out_dir=vdir,
        canary_fn=_canary,
        exec_fn_factory=_exec_factory,
        compare_fn_factory=_cmp_factory,
        calib_fn=lambda: 100.0,
    )
    return vdir


class TestOsb4Campaign(unittest.TestCase):
    def test_merge_core_vm_bundles_happy_path_and_replay(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tdir = Path(tmp)
            v1 = _make_synth_core_vm(tdir, vm_id="vm-01", deck_ids=["d-alpha", "d-beta"])
            v2 = _make_synth_core_vm(tdir, vm_id="vm-02", deck_ids=["d-gamma", "d-delta"])
            out = tdir / "merged"
            res = merge_osb4_core_vm_bundles(
                [v1, v2],
                lineage_path=LINEAGE_PATH,
                out_dir=out,
                expected_deck_ids=["d-delta", "d-alpha", "d-gamma", "d-beta"],
            )
            cm = res["campaign_manifest"]
            self.assertEqual(cm["n_vms"], 2)
            self.assertEqual(cm["n_decks"], 4)
            self.assertTrue(cm["self_replay_verified"])
            # Provenance hashes MUST match EACH distinct source VM (never overwritten by last VM!)
            prov_by_vm = {p["vm_id"]: p for p in cm["source_vms"]}
            for vid, vdir in [("vm-01", v1), ("vm-02", v2)]:
                self.assertEqual(
                    prov_by_vm[vid]["replay_inputs_sha256"],
                    hashlib.sha256((vdir / "replay_inputs.json").read_bytes()).hexdigest(),
                )
                self.assertEqual(
                    prov_by_vm[vid]["vm_manifest_sha256"],
                    hashlib.sha256((vdir / "vm_manifest.json").read_bytes()).hexdigest(),
                )
            self.assertNotEqual(prov_by_vm["vm-01"]["vm_manifest_sha256"], prov_by_vm["vm-02"]["vm_manifest_sha256"])
            # Publishing again into non-empty out_dir MUST fail closed
            with self.assertRaisesRegex(ValueError, "non-empty out_dir"):
                merge_osb4_core_vm_bundles([v1, v2], lineage_path=LINEAGE_PATH, out_dir=out)
            rep = json.loads((out / "consensus_report.json").read_text(encoding="utf-8"))
            self.assertEqual([d["deck_id"] for d in rep["decks"]], ["d-delta", "d-alpha", "d-gamma", "d-beta"])

    def test_merge_core_vm_bundles_tampering_and_negative_gates(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tdir = Path(tmp)
            v1 = _make_synth_core_vm(tdir, vm_id="vm-01", deck_ids=["d-alpha"])
            v2_dup_deck = _make_synth_core_vm(tdir, vm_id="vm-02", deck_ids=["d-alpha"])
            with self.assertRaisesRegex(ValueError, "duplicate deck_id"):
                merge_osb4_core_vm_bundles([v1, v2_dup_deck], lineage_path=LINEAGE_PATH, out_dir=tdir / "m1")

            with self.assertRaisesRegex(ValueError, "duplicate vm_dir"):
                merge_osb4_core_vm_bundles([v1, v1], lineage_path=LINEAGE_PATH, out_dir=tdir / "m2")

            # Source/output overlap MUST fail closed
            with self.assertRaisesRegex(ValueError, "must not equal source vm_dir"):
                merge_osb4_core_vm_bundles([v1], lineage_path=LINEAGE_PATH, out_dir=v1)

            v3_canary = _make_synth_core_vm(tdir, vm_id="vm-03", deck_ids=["d-beta"], canary_fail_engine="ohmic")
            with self.assertRaisesRegex(ValueError, "cross-VM Canary inconsistency"):
                merge_osb4_core_vm_bundles([v1, v3_canary], lineage_path=LINEAGE_PATH, out_dir=tdir / "m3")

            # Tampering vm_manifest Canary status from CANARY_DISQUALIFIED -> ELIGIBLE MUST fail!
            v3_tampered = _make_synth_core_vm(tdir, vm_id="vm-03t", deck_ids=["d-beta"], canary_fail_engine="ohmic")
            vm_p = v3_tampered / "vm_manifest.json"
            vm_obj = json.loads(vm_p.read_text(encoding="utf-8"))
            vm_obj["canary_gate_statuses"]["ohmic"] = "ELIGIBLE"
            vm_p.write_text(canonical_json(vm_obj) + "\n", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "disagrees with canary_audit"):
                merge_osb4_core_vm_bundles([v1, v3_tampered], lineage_path=LINEAGE_PATH, out_dir=tdir / "m3t")

            # Tampering vm_manifest campaign_id MUST fail!
            v4_bad_meta = _make_synth_core_vm(tdir, vm_id="vm-04m", deck_ids=["d-gamma"])
            vm4_p = v4_bad_meta / "vm_manifest.json"
            vm4_obj = json.loads(vm4_p.read_text(encoding="utf-8"))
            vm4_obj["campaign_id"] = "forged-campaign"
            vm4_p.write_text(canonical_json(vm4_obj) + "\n", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "vm_manifest campaign_id mismatch"):
                merge_osb4_core_vm_bundles([v1, v4_bad_meta], lineage_path=LINEAGE_PATH, out_dir=tdir / "m4m")

            # Cross-VM static_audit laundering (removing VM B's static_audit from VM B) MUST fail per-VM replay!
            v5_launder = _make_synth_core_vm(tdir, vm_id="vm-05l", deck_ids=["d-delta"])
            ri5_p = v5_launder / "replay_inputs.json"
            ri5_obj = json.loads(ri5_p.read_text(encoding="utf-8"))
            ri5_obj["static_audit_records"] = []
            ri5_bytes = (canonical_json(ri5_obj) + "\n").encode("utf-8")
            ri5_p.write_bytes(ri5_bytes)
            vm5_p = v5_launder / "vm_manifest.json"
            vm5_obj = json.loads(vm5_p.read_text(encoding="utf-8"))
            vm5_obj["artifacts_sha256"]["replay_inputs.json"] = hashlib.sha256(ri5_bytes).hexdigest()
            vm5_p.write_text(canonical_json(vm5_obj) + "\n", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "static_audit_records"):
                merge_osb4_core_vm_bundles([v1, v5_launder], lineage_path=LINEAGE_PATH, out_dir=tdir / "m5l")

    def test_verify_complete_done_rejects_missing_artifacts(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tdir = Path(tmp)
            # 5-field complete.done with ZERO artifacts MUST fail!
            (tdir / "complete.done").write_text(
                json.dumps({
                    "schema_version": "osb/4",
                    "campaign_id": "c1",
                    "suite_id": "ihp-core-v0.4",
                    "vm_id": "vm-01",
                    "track": "core",
                    "phase_role": "ALL_PHASES_INTERLEAVED",
                    "vm_manifest_sha256": "0" * 64,
                }),
                encoding="utf-8",
            )
            with self.assertRaisesRegex(ValueError, "missing vm_manifest.json"):
                _verify_osb4_complete_done(
                    tdir,
                    campaign_id="c1",
                    suite_id="ihp-core-v0.4",
                    vm_id="vm-01",
                    track="core",
                    phase_role="ALL_PHASES_INTERLEAVED",
                )

            # Real VM-A artifacts paired with a complete.done claiming VM-B MUST fail!
            v1 = _make_synth_core_vm(tdir, vm_id="vm-a", deck_ids=["d-alpha"])
            (v1 / "complete.done").write_text(
                json.dumps({
                    "schema_version": "osb/4",
                    "campaign_id": "camp-ihp-test",
                    "suite_id": "ihp-core-v0.4",
                    "vm_id": "vm-b",
                    "track": "core",
                    "phase_role": "ALL_PHASES_INTERLEAVED",
                    "vm_manifest_sha256": hashlib.sha256((v1 / "vm_manifest.json").read_bytes()).hexdigest(),
                }),
                encoding="utf-8",
            )
            with self.assertRaisesRegex(ValueError, "vm_manifest vm_id mismatch"):
                _verify_osb4_complete_done(
                    v1,
                    campaign_id="camp-ihp-test",
                    suite_id="ihp-core-v0.4",
                    vm_id="vm-b",
                    track="core",
                    phase_role="ALL_PHASES_INTERLEAVED",
                )

    def test_aws_guest_script_syntax_cache_modes_and_dry_run(self) -> None:
        commit = "103683ebbd2c1fa795d8445d660a62d50275fb73"
        for suite_id, manifest_rel, track, role, engines, decks in [
            (
                "ihp-core-v0.4",
                "suites/ihp-core-v0.4/manifest.json",
                "core",
                "ALL_PHASES_INTERLEAVED",
                ["ngspice-47", "ohmic", "electronsim", "zams"],
                ["ihp-oa-gnss-lna-rc-pex", "ihp-433-qpsk-dac-rc-pex"],
            ),
            (
                "sky130-large-v0.4",
                "suites/sky130-large-v0.4/manifest.json",
                "large",
                "PHASE_A_REFERENCE",
                ["ngspice-47", "sumac", "ohmic", "neospice", "xyce", "sansho", "zams"],
                ["sky-vga-core-12t-rc-pex"],
            ),
        ]:
            script = build_osb4_aws_vm_guest_script(
                campaign_id=f"dry-{suite_id}",
                suite_id=suite_id,
                manifest_rel=manifest_rel,
                vm_id="vm-01",
                track=track,
                phase_role=role,
                engines=engines,
                decks=decks,
                expected_commit=commit,
            )
            subprocess.run(["bash", "-n"], input=script, text=True, check=True)
            self.assertIn("python3 -m osb run-vm", script)
            self.assertIn("--pdk-stage-dir /work/inputs/pdk_stage", script)
            self.assertIn("ensure_engine_image", script)
            self.assertIn("<<'PYEOF'", script)
            self.assertIn("trap 'sudo chown -R ubuntu:ubuntu /work/out", script)

            with tempfile.TemporaryDirectory() as tmp:
                tdir = Path(tmp)
                res = launch_osb4_aws_vm(
                    aws_profile="zams-bench",
                    project_tag="zams-bench",
                    ami="ami-0123456789abcdef0",
                    subnet="subnet-0123456789abcdef0",
                    security_group="sg-0123456789abcdef0",
                    key_name="zams-bench-tokyo",
                    ssh_key=tdir / "fake.key",
                    ledger_path=tdir / "ledger.json",
                    campaign_id=f"dry-{suite_id}",
                    suite_id=suite_id,
                    manifest_rel=manifest_rel,
                    vm_id="vm-01",
                    track=track,
                    phase_role=role,
                    engines=engines,
                    decks=decks,
                    watchdog_hours=5,
                    expected_commit=commit,
                    out_dir=tdir / "out",
                    dry_run=True,
                )
                self.assertTrue(res["dry_run"])
                self.assertEqual(res["suite_id"], suite_id)
                self.assertEqual(res["instance_type"], "m8a.2xlarge")

        # Must fail closed on s3-rw without iam_instance_profile / keyring, manifest traversal, or v0.3 suite!
        with tempfile.TemporaryDirectory() as tmp:
            tdir = Path(tmp)
            with self.assertRaisesRegex(ValueError, "requires iam_instance_profile"):
                launch_osb4_aws_vm(
                    aws_profile="zams-bench", project_tag="zams-bench", ami="ami-1", subnet="sub-1",
                    security_group="sg-1", key_name="k", ssh_key=tdir / "k.pem", ledger_path=tdir / "l.json",
                    campaign_id="c1", suite_id="ihp-core-v0.4", manifest_rel="suites/ihp-core-v0.4/manifest.json",
                    vm_id="vm-01", track="core", phase_role="ALL_PHASES_INTERLEAVED",
                    engines=["zams"], decks=["ihp-oa-gnss-lna-rc-pex"], watchdog_hours=2,
                    expected_commit=commit,
                    out_dir=tdir / "out", cache_mode="s3-rw", s3_cache_bucket="my-bucket", dry_run=True,
                )
            with self.assertRaisesRegex(ValueError, "path traversal"):
                build_osb4_aws_vm_guest_script(
                    campaign_id="c1", suite_id="ihp-core-v0.4", manifest_rel="../etc/passwd",
                    vm_id="vm-01", track="core", phase_role="ALL_PHASES_INTERLEAVED",
                    engines=["zams"], decks=["ihp-oa-gnss-lna-rc-pex"],
                    expected_commit=commit,
                )

    def test_launch_aws_vm_failure_path_terminates_all_leaked_instances(self) -> None:
        """Mocked non-dry-run test: lost launch response MUST find and terminate all token instances & check leftovers."""
        commit = "103683ebbd2c1fa795d8445d660a62d50275fb73"
        with tempfile.TemporaryDirectory() as tmp:
            tdir = Path(tmp)
            key = tdir / "k.pem"
            key.write_text("fake-key")
            terminated: list[list[str]] = []

            def _fake_run(cmd, *args, **kwargs):
                if isinstance(cmd, list) and "terminate-instances" in cmd:
                    terminated.append(cmd)
                    return subprocess.CompletedProcess(cmd, 0, "", "")
                if isinstance(cmd, list) and cmd[:2] == ["bash", "-n"]:
                    return subprocess.CompletedProcess(cmd, 0, "", "")
                return subprocess.CompletedProcess(cmd, 0, "", "")

            with (
                mock.patch("osb.campaign.verify_commit_on_origin"),
                mock.patch("osb.campaign.wait_for_zero_instances"),
                mock.patch("osb.campaign._aws", side_effect=RuntimeError("network timeout")),
                mock.patch("osb.campaign.find_instances_by_client_token", return_value=["i-aaa", "i-bbb"]),
                mock.patch("osb.campaign.check_leftovers", return_value={"instances": [], "volumes": []}),
                mock.patch("osb.campaign.subprocess.run", side_effect=_fake_run),
            ):
                with self.assertRaisesRegex(RuntimeError, "run-instances failed"):
                    launch_osb4_aws_vm(
                        aws_profile="zams-bench", project_tag="zams-bench", ami="ami-1", subnet="sub-1",
                        security_group="sg-1", key_name="k", ssh_key=key, ledger_path=tdir / "ledger.json",
                        campaign_id="c-fail", suite_id="ihp-core-v0.4",
                        manifest_rel="suites/ihp-core-v0.4/manifest.json",
                        vm_id="vm-01", track="core", phase_role="ALL_PHASES_INTERLEAVED",
                        engines=["zams"], decks=["ihp-oa-gnss-lna-rc-pex"], watchdog_hours=2,
                        expected_commit=commit,
                        out_dir=tdir / "out", dry_run=False, allow_ephemeral_paths=True,
                    )
                self.assertEqual(len(terminated), 1)
                self.assertIn("i-aaa", terminated[0])
                self.assertIn("i-bbb", terminated[0])

    def test_durable_controller_path_guard_refuses_ephemeral_paths(self) -> None:
        from osb.campaign import validate_durable_controller_paths

        # Refuses .gemini component, /tmp, /var/tmp, /dev/shm, and ledger inside out_dir
        with self.assertRaisesRegex(ValueError, "ephemeral .gemini"):
            validate_durable_controller_paths(
                out_dir=Path("/home/admin/.gemini/antigravity/brain/abc/scratch/out"),
                ledger_path=Path("/home/admin/osb-runs/ledger.json"),
            )
        with self.assertRaisesRegex(ValueError, "ephemeral path"):
            validate_durable_controller_paths(
                out_dir=Path("/tmp/osb_bad_out"),
                ledger_path=Path("/home/admin/osb-runs/ledger.json"),
            )
        with self.assertRaisesRegex(ValueError, "ephemeral path"):
            validate_durable_controller_paths(
                out_dir=Path("/home/admin/osb-runs/vm1"),
                ledger_path=Path("/var/tmp/ledger.json"),
            )
        with self.assertRaisesRegex(ValueError, "ephemeral .gemini"):
            validate_durable_controller_paths(
                out_dir=Path("/home/admin/osb-runs/vm1"),
                ledger_path=Path("/home/admin/osb-runs/ledger.json"),
                prior_ref_waveforms=Path("/home/admin/.gemini/wf.json"),
            )
        with self.assertRaisesRegex(ValueError, "outside VM out_dir"):
            validate_durable_controller_paths(
                out_dir=Path("/home/admin/osb-runs/vm1"),
                ledger_path=Path("/home/admin/osb-runs/vm1/ledger.json"),
            )
        # Durable paths outside ephemeral roots pass cleanly (and /tmp2 is NOT falsely rejected!)
        out_r, led_r, wf_r = validate_durable_controller_paths(
            out_dir=Path("/home/admin/osb-runs/v0.4.0/vm1"),
            ledger_path=Path("/home/admin/osb-runs/v0.4.0/ledger.json"),
            prior_ref_waveforms=Path("/home/admin/osb-runs/v0.4.0/wf.json"),
        )
        self.assertEqual(out_r, Path("/home/admin/osb-runs/v0.4.0/vm1"))
        self.assertEqual(led_r, Path("/home/admin/osb-runs/v0.4.0/ledger.json"))
        self.assertEqual(wf_r, Path("/home/admin/osb-runs/v0.4.0/wf.json"))


if __name__ == "__main__":
    unittest.main()
