# SPDX-License-Identifier: Apache-2.0
"""Unit tests for container build provenance, MODEL_LICENSES, EC2 launch args, and image cache invariants."""
from __future__ import annotations

import hashlib
import io
import json
import os
import tarfile
import tempfile
import tomllib
import unittest
from pathlib import Path
from unittest import mock

from osb.aws import build_ec2_run_instances_args, check_m8a_budget
from osb.build import compute_engine_build_id
from osb.cache import (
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

REPO_ROOT = Path(__file__).resolve().parent.parent


class TestBuildAndCache(unittest.TestCase):
    def test_all_9_simulators_uniform_gcc14_and_model_licenses(self) -> None:
        engines = ["ngspice-47", "ngspice-aug", "sumac", "ohmic", "neospice", "xyce", "sansho", "zams", "electronsim"]
        for eng in engines:
            sdir = REPO_ROOT / "simulators" / eng
            self.assertTrue((sdir / "Dockerfile").is_file(), f"missing Dockerfile for {eng}")
            self.assertTrue((sdir / "adapter.toml").is_file(), f"missing adapter.toml for {eng}")
            self.assertTrue((sdir / "MODEL_LICENSES.toml").is_file(), f"missing MODEL_LICENSES.toml for {eng}")
            df = (sdir / "Dockerfile").read_text(encoding="utf-8")
            self.assertIn("gcc-14", df, f"{eng} Dockerfile missing uniform gcc-14")
            cfg = tomllib.loads((sdir / "adapter.toml").read_text(encoding="utf-8"))
            self.assertEqual(cfg["engine_id"], eng)
            prov = compute_engine_build_id(sdir, cfg)
            self.assertEqual(len(prov["engine_build_id"]), 64)

    def test_aws_iam_compliant_ec2_args_and_budget_caps(self) -> None:
        args = build_ec2_run_instances_args(
            client_token="tok-123",
            instance_type="m8a.2xlarge",
            ami="ami-07fdaa95eb85dd108",
            key_name="zams-bench-tokyo",
            security_group="sg-06e01ac8b3e1fbbc1",
            subnet="subnet-005d300c4c44639d4",
            userdata="#!/usr/bin/env bash\nshutdown -h +255\n",
            vm_id="v04-ihp-01",
            project_tag="zams-bench",
            campaign_id="v04-ihp-core",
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
            self.assertEqual(tmap["RunId"], "v04-ihp-01")

        with tempfile.TemporaryDirectory() as td:
            lp = Path(td) / "ledger.json"
            b = check_m8a_budget(lp, hours=5, is_retry=False)
            self.assertEqual(b["new_cents"], 415)
            lp.write_text(json.dumps({"entries": [{"reserved_cents": 3500}]}), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "budget cap exceeded"):
                check_m8a_budget(lp, hours=5, is_retry=False)
            # Retry uses $48 hard cap
            b_retry = check_m8a_budget(lp, hours=5, is_retry=True)
            self.assertEqual(b_retry["cap_cents"], 4800)

    def test_container_image_cache_invariants(self) -> None:
        assert_cache_allowed("sky130-core-v0.3", "off")
        for bad_mode in ("local", "s3-read", "s3-rw"):
            with self.assertRaisesRegex(ValueError, "strictly forbidden"):
                assert_cache_allowed("sky130-core-v0.3", bad_mode)
        assert_cache_allowed("ihp-core-v0.4", "s3-rw")

        cpu_a = "vendor_id\t: AuthenticAMD\ncpu family\t: 26\nmodel\t\t: 2\nstepping\t: 1\nmodel name\t: AMD EPYC Zen 5\nflags\t\t: avx512f avx2 sse4_2\n"
        cpu_b = "vendor_id : AuthenticAMD\ncpu family : 26\nmodel : 2\nstepping : 1\nmodel name : AMD EPYC Zen 5\nflags : sse4_2 avx512f avx2\n"
        sig_a = parse_cpuinfo_signature(cpu_a, arch="x86_64")
        sig_b = parse_cpuinfo_signature(cpu_b, arch="x86_64")
        self.assertEqual(sig_a["cpu_sig_sha256"], sig_b["cpu_sig_sha256"])
        k1 = compute_image_cache_key(environment_id="env-m8a", engine_build_id="a" * 64, cpu_sig_sha256=sig_a["cpu_sig_sha256"])
        k2 = compute_image_cache_key(environment_id="env-m8a", engine_build_id="b" * 64, cpu_sig_sha256=sig_a["cpu_sig_sha256"])
        self.assertNotEqual(k1, k2)

        self.assertFalse(validate_compiler_probe({"gcc_14": None, "rustc": None}))
        self.assertTrue(validate_compiler_probe({"gcc_14": "gcc-14 14.2.0", "rustc": None}, require_rust=False))
        self.assertFalse(validate_compiler_probe({"gcc_14": "gcc-14 14.2.0", "rustc": None}, require_rust=True))
        self.assertTrue(validate_compiler_probe({"gcc_14": "gcc-14 14.2.0", "rustc": "rustc 1.101.0"}, require_rust=True))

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
            leg = tdir / "legacy.tar"
            _make_tar(leg, {"manifest.json": json.dumps([{"Config": f"{cfg_hex}.json", "RepoTags": None}]).encode()})
            info = inspect_and_validate_image_archive(leg, expected_image_id=cfg_digest)
            self.assertEqual(info["config_digest"], cfg_digest)

            oci_cfg_bytes = b'{"architecture":"amd64","os":"linux"}'
            oci_cfg_hex = hashlib.sha256(oci_cfg_bytes).hexdigest()
            oci_cfg_digest = f"sha256:{oci_cfg_hex}"
            oci_man_bytes = json.dumps({"config": {"digest": oci_cfg_digest}}).encode()
            oci_man_hex = hashlib.sha256(oci_man_bytes).hexdigest()
            oci_ok = tdir / "oci_ok.tar"
            _make_tar(oci_ok, {
                "manifest.json": json.dumps([{"Config": f"blobs/sha256/{oci_cfg_hex}", "RepoTags": []}]).encode(),
                "index.json": json.dumps({"manifests": [{"digest": f"sha256:{oci_man_hex}", "annotations": {}}]}).encode(),
                f"blobs/sha256/{oci_man_hex}": oci_man_bytes,
                f"blobs/sha256/{oci_cfg_hex}": oci_cfg_bytes,
            })
            oci_res = inspect_and_validate_image_archive(oci_ok, expected_image_id=oci_cfg_digest)
            self.assertTrue(oci_res["has_oci_index"])
            self.assertEqual(oci_res["oci_manifest_digest"], f"sha256:{oci_man_hex}")
            # Docker 28 / containerd 2.2 reports OCI manifest digest as docker image inspect {{.Id}}
            oci_by_man = inspect_and_validate_image_archive(oci_ok, expected_image_id=f"sha256:{oci_man_hex}")
            self.assertEqual(oci_by_man["config_digest"], oci_cfg_digest)
            with self.assertRaisesRegex(ValueError, "archive digest mismatch"):
                inspect_and_validate_image_archive(oci_ok, expected_image_id=f"sha256:{'9' * 64}")

            # Tampered OCI config blob content (small AND >4 MiB) and missing config blob MUST fail closed
            oci_missing_cfg = tdir / "oci_missing_cfg.tar"
            _make_tar(oci_missing_cfg, {
                "manifest.json": json.dumps([{"Config": f"blobs/sha256/{oci_cfg_hex}", "RepoTags": []}]).encode(),
                "index.json": json.dumps({"manifests": [{"digest": f"sha256:{oci_man_hex}", "annotations": {}}]}).encode(),
                f"blobs/sha256/{oci_man_hex}": oci_man_bytes,
            })
            with self.assertRaisesRegex(ValueError, "OCI config blob missing"):
                inspect_and_validate_image_archive(oci_missing_cfg, expected_image_id=f"sha256:{oci_man_hex}")

            oci_bad_cfg = tdir / "oci_bad_cfg.tar"
            _make_tar(oci_bad_cfg, {
                "manifest.json": json.dumps([{"Config": f"blobs/sha256/{oci_cfg_hex}", "RepoTags": []}]).encode(),
                "index.json": json.dumps({"manifests": [{"digest": f"sha256:{oci_man_hex}", "annotations": {}}]}).encode(),
                f"blobs/sha256/{oci_man_hex}": oci_man_bytes,
                f"blobs/sha256/{oci_cfg_hex}": b'{"tampered":true}',
            })
            with self.assertRaisesRegex(ValueError, "OCI config blob digest mismatch"):
                inspect_and_validate_image_archive(oci_bad_cfg, expected_image_id=f"sha256:{oci_man_hex}")

            oci_big_bad_cfg = tdir / "oci_big_bad_cfg.tar"
            _make_tar(oci_big_bad_cfg, {
                "manifest.json": json.dumps([{"Config": f"blobs/sha256/{oci_cfg_hex}", "RepoTags": []}]).encode(),
                "index.json": json.dumps({"manifests": [{"digest": f"sha256:{oci_man_hex}", "annotations": {}}]}).encode(),
                f"blobs/sha256/{oci_man_hex}": oci_man_bytes,
                f"blobs/sha256/{oci_cfg_hex}": b"X" * (4 * 1024 * 1024 + 64),
            })
            with self.assertRaisesRegex(ValueError, "OCI config blob digest mismatch"):
                inspect_and_validate_image_archive(oci_big_bad_cfg, expected_image_id=f"sha256:{oci_man_hex}")

            # Exercise load_image_archive OCI manifest digest -> config digest fallback (Docker 28 -> Docker 27/Podman)
            from osb.cache import load_image_archive
            oci_man_id = f"sha256:{oci_man_hex}"
            fake_proc = mock.MagicMock(returncode=0, stdout=io.BytesIO(b""))
            fake_proc.communicate.return_value = (b"", b"")
            with mock.patch("osb.cache.subprocess.Popen", return_value=fake_proc), \
                 mock.patch("osb.cache._inspect_local_image_id", side_effect=[None, oci_cfg_digest]):
                loaded = load_image_archive("docker", oci_ok, expected_image_id=oci_man_id)
                self.assertEqual(loaded["image_id"], oci_cfg_digest)
                self.assertEqual(loaded["archive_check"]["oci_manifest_digest"], oci_man_id)
            with mock.patch("osb.cache.subprocess.Popen", return_value=fake_proc), \
                 mock.patch("osb.cache._inspect_local_image_id", return_value=f"sha256:{'e' * 64}"):
                with self.assertRaisesRegex(ValueError, "loaded image_id mismatch"):
                    load_image_archive("docker", oci_ok, expected_image_id=oci_man_id)

            bad_tag = tdir / "bad_tag.tar"
            _make_tar(bad_tag, {"manifest.json": json.dumps([{"Config": f"{cfg_hex}.json", "RepoTags": ["evil:latest"]}]).encode()})
            with self.assertRaisesRegex(ValueError, "tagless archive required"):
                inspect_and_validate_image_archive(bad_tag)

            sym = tdir / "sym.tar"
            _make_tar(sym, {"manifest.json": json.dumps([{"Config": f"{cfg_hex}.json"}]).encode()}, symlink_name="evil_link")
            with self.assertRaisesRegex(ValueError, "disallowed archive member type"):
                inspect_and_validate_image_archive(sym)

            kr_path = tdir / "keyring.json"
            kr_path.write_text(json.dumps({"active_key_id": "k2", "keys": {"k1": "11" * 32, "k2": "22" * 32}}), encoding="utf-8")
            os.chmod(kr_path, 0o644)
            with self.assertRaisesRegex(ValueError, "overly permissive mode"):
                load_hmac_keyring(kr_path)
            os.chmod(kr_path, 0o600)
            kr = load_hmac_keyring(kr_path)

            signed = sign_cache_meta({"cache_key": k1, "image_id": cfg_digest, "created_at": 1_700_000_000}, kr)
            self.assertTrue(verify_cache_meta(signed, kr))
            tampered = {**signed, "image_id": f"sha256:{'9' * 64}"}
            self.assertEqual(classify_s3_cache_state(tampered, keyring=kr, blob_exists_and_valid=True, now_ts=1_700_000_100), "HMAC_INVALID")
            self.assertEqual(classify_s3_cache_state(signed, keyring=kr, blob_exists_and_valid=False, now_ts=1_700_000_100), "REPAIR_WITH_ETAG")
            self.assertEqual(classify_s3_cache_state(signed, keyring=kr, blob_exists_and_valid=True, now_ts=1_700_000_100), "HIT")

            plan_p = tdir / "cache_plan.json"
            write_s3_cache_plan(plan_p, {"url": "https://example.invalid/signed"})
            self.assertEqual(plan_p.stat().st_mode & 0o777, 0o600)

            croot = tdir / "croot"
            shared_dir = tdir / "docker_shared_lock"
            fake_adir = REPO_ROOT / "simulators" / "ngspice-47"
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
                r1 = ensure_engine_image(
                    fake_adir, fake_cfg, environment_id="env-m8a", suite_id="ihp-core-v0.4",
                    runtime="docker", cache_mode="local", cache_root=croot,
                    shared_lock_dir=shared_dir, cpu_sig=sig_a,
                )
                self.assertEqual(r1["cache_status"], "MISS_BUILT")
                _, leases_dir, shared_ok = resolve_lock_and_lease_paths("docker", croot, shared_lock_dir=shared_dir)
                self.assertTrue(shared_ok)
                self.assertTrue(is_image_leased(leases_dir, cfg_digest))

                with mock.patch("osb.cache.build_engine_image", side_effect=AssertionError("must not rebuild")):
                    r2 = ensure_engine_image(
                        fake_adir, fake_cfg, environment_id="env-m8a", suite_id="ihp-core-v0.4",
                        runtime="docker", cache_mode="local", cache_root=croot,
                        shared_lock_dir=shared_dir, cpu_sig=sig_a,
                    )
                self.assertEqual(r2["cache_status"], "LOCAL_HIT")
                r1["lease"].release()
                r2["lease"].release()

                newer_meta = croot / "meta" / ("f" * 64 + ".json")
                newer_meta.write_text(json.dumps({
                    "engine_id": "ngspice-47", "image_id": f"sha256:{'3' * 64}", "created_at": 9_999_999_999,
                }), encoding="utf-8")
                pr = prune_local_cache(runtime="docker", cache_root=croot, keep_per_engine=1, shared_lock_dir=shared_dir, dry_run=True)
                self.assertIn(cfg_digest, pr["removed"])


if __name__ == "__main__":
    unittest.main()
