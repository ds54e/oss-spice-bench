# SPDX-License-Identifier: Apache-2.0
"""osb/3 AWS m8a.2xlarge SSH VM launcher with fail-closed teardown, atomic budget ledger, and leak recovery."""
from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
import os
import re
import subprocess
import time
import uuid
from pathlib import Path
from typing import Any

from .audit import validate_manifest_basic, verify_manifest_matches_locked_evidence
from .aws_campaign import (
    M8A_INSTANCE_TYPE,
    build_m8a_guest_script,
    build_m8a_userdata_watchdog,
    check_m8a_budget,
)
from .schema import require, strict_json_loads


def _aws(profile: str, *args: str, timeout_s: int = 120) -> str:
    cmd = ["aws", "--profile", profile, *args]
    return subprocess.check_output(cmd, text=True, timeout=timeout_s)


def active_project_instances(profile: str, project_tag: str) -> list[str]:
    raw = _aws(
        profile, "ec2", "describe-instances",
        "--filters",
        f"Name=tag:Project,Values={project_tag}",
        "Name=instance-state-name,Values=pending,running,stopping,stopped,shutting-down",
        "--query", "Reservations[].Instances[].InstanceId",
        "--output", "json",
    )
    return json.loads(raw)


def active_project_volumes(profile: str, project_tag: str) -> list[str]:
    raw = _aws(
        profile, "ec2", "describe-volumes",
        "--filters",
        f"Name=tag:Project,Values={project_tag}",
        "Name=status,Values=creating,available,in-use",
        "--query", "Volumes[].VolumeId",
        "--output", "json",
    )
    return json.loads(raw)


def check_leftovers(profile: str, project_tag: str) -> dict[str, list[str]]:
    """Inspect BOTH active EC2 instances and EBS volumes tagged Project=<project_tag>."""
    return {
        "instances": active_project_instances(profile, project_tag),
        "volumes": active_project_volumes(profile, project_tag),
    }


def find_instances_by_client_token(profile: str, client_token: str, *, retries: int = 6, sleep_s: float = 5.0) -> list[str]:
    """Bounded-retry leak recovery query when run-instances loses its response."""
    for attempt in range(retries):
        try:
            raw = _aws(
                profile, "ec2", "describe-instances",
                "--filters",
                f"Name=client-token,Values={client_token}",
                "Name=instance-state-name,Values=pending,running,stopping,stopped",
                "--query", "Reservations[].Instances[].InstanceId",
                "--output", "json",
                timeout_s=30,
            )
            ids = json.loads(raw)
            if ids:
                return ids
        except Exception:
            pass
        if attempt + 1 < retries:
            time.sleep(sleep_s)
    return []


def wait_for_zero_instances(profile: str, project_tag: str, timeout_s: int = 300) -> None:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        ids = active_project_instances(profile, project_tag)
        if not ids:
            return
        print(f"[aws] waiting for termination: {ids}", flush=True)
        time.sleep(10)
    raise RuntimeError(f"EC2 instances still active after {timeout_s}s: {active_project_instances(profile, project_tag)}")


def reserve_budget_atomically(
    ledger_path: Path,
    *,
    campaign_id: str,
    vm_id: str,
    mode: str,
    engine: str | None,
    hours: int,
    is_retry: bool,
    client_token: str,
) -> dict[str, int]:
    """Check & persist budget reservation atomically under a separate fixed lockfile."""
    ledger_path.parent.mkdir(parents=True, exist_ok=True)
    lock_path = ledger_path.with_name(ledger_path.name + ".lock")
    with lock_path.open("a+", encoding="utf-8") as lfh:
        fcntl.flock(lfh.fileno(), fcntl.LOCK_EX)
        try:
            budget = check_m8a_budget(ledger_path, hours=hours, is_retry=is_retry)
            ledger_data: dict[str, Any] = {"campaign_id": campaign_id, "entries": []}
            if ledger_path.is_file():
                ledger_data = strict_json_loads(ledger_path.read_text(encoding="utf-8"))
            ledger_data["entries"].append({
                "vm_id": vm_id,
                "mode": mode,
                "engine": engine,
                "instance_type": M8A_INSTANCE_TYPE,
                "hours": hours,
                "reserved_cents": budget["new_cents"],
                "is_retry": is_retry,
                "client_token": client_token,
            })
            tmp_path = ledger_path.with_name(f".{ledger_path.name}.{os.getpid()}.tmp")
            tmp_path.write_text(json.dumps(ledger_data, indent=2) + "\n", encoding="utf-8")
            os.replace(tmp_path, ledger_path)
            return budget
        finally:
            fcntl.flock(lfh.fileno(), fcntl.LOCK_UN)


def make_client_token(campaign_id: str, vm_id: str) -> str:
    """Unique per-attempt EC2 idempotency token (<= 64 ASCII chars)."""
    slug = re.sub(r"[^A-Za-z0-9_-]", "-", f"{campaign_id}-{vm_id}")[:48]
    return f"{slug}-{uuid.uuid4().hex[:12]}"


def _verify_downloaded_complete_done(out_dir: Path, *, mode: str, campaign_id: str, vm_id: str) -> dict[str, Any]:
    done_p = out_dir / "complete.done"
    require(done_p.is_file(), f"missing complete.done after downloading {vm_id}")
    done = strict_json_loads(done_p.read_text(encoding="utf-8"))
    require(done.get("mode") == mode, f"complete.done mode mismatch: {done.get('mode')} != {mode}")
    require(done.get("campaign_id") == campaign_id, f"complete.done campaign_id mismatch: {done.get('campaign_id')}")
    require(done.get("vm_id") == vm_id, f"complete.done vm_id mismatch: {done.get('vm_id')}")
    return done


def build_ec2_run_instances_args(
    *,
    client_token: str,
    instance_type: str,
    ami: str,
    key_name: str,
    security_group: str,
    subnet: str,
    userdata: str,
    vm_id: str,
    project_tag: str,
    campaign_id: str,
    volume_size_gb: int = 60,
) -> list[str]:
    """Construct IAM-compliant EC2 run-instances CLI arguments (IMDSv2, encrypted gp3, instance+volume tags)."""
    metadata_opts = json.dumps({
        "HttpTokens": "required",
        "HttpEndpoint": "enabled",
        "HttpPutResponseHopLimit": 2,
    })
    bdm = json.dumps([{
        "DeviceName": "/dev/sda1",
        "Ebs": {
            "VolumeSize": int(volume_size_gb),
            "VolumeType": "gp3",
            "DeleteOnTermination": True,
            "Encrypted": True,
        },
    }])
    net_ifs = json.dumps([{
        "DeviceIndex": 0,
        "Groups": [security_group],
        "SubnetId": subnet,
        "AssociatePublicIpAddress": True,
        "DeleteOnTermination": True,
    }])
    tag_list = [
        {"Key": "Name", "Value": vm_id},
        {"Key": "Project", "Value": project_tag},
        {"Key": "Campaign", "Value": campaign_id},
        {"Key": "RunId", "Value": vm_id},
    ]
    tags = json.dumps([
        {"ResourceType": "instance", "Tags": tag_list},
        {"ResourceType": "volume", "Tags": tag_list},
    ])
    return [
        "ec2", "run-instances",
        "--client-token", client_token,
        "--instance-type", instance_type,
        "--image-id", ami,
        "--key-name", key_name,
        "--instance-initiated-shutdown-behavior", "terminate",
        "--metadata-options", metadata_opts,
        "--user-data", userdata,
        "--block-device-mappings", bdm,
        "--network-interfaces", net_ifs,
        "--tag-specifications", tags,
        "--query", "Instances[0].InstanceId",
        "--output", "text",
    ]


def launch_and_run_m8a_vm(args) -> None:
    # Refuse dirty out_dir carrying stale complete.done!
    if (args.out_dir / "complete.done").exists():
        raise RuntimeError(f"refusing to run into dirty out_dir with existing complete.done: {args.out_dir}")

    # Pre-launch manifest verification against locked evidence (Codex R3 P0 fix: never spend AWS on tampered/empty manifest!)
    repo_root = Path(__file__).resolve().parent.parent
    local_manifest_path = Path(args.manifest) if Path(args.manifest).is_absolute() else (repo_root / args.manifest)
    if local_manifest_path.is_file():
        m_obj = strict_json_loads(local_manifest_path.read_text(encoding="utf-8"))
        validate_manifest_basic(m_obj)
        sdir = local_manifest_path.resolve().parent
        lp, p1p, regp = sdir / "candidate_ledger.jsonl", sdir / "phase1_evidence.jsonl", sdir / "oracle_versions.toml"
        if lp.is_file() and p1p.is_file() and regp.is_file():
            verify_manifest_matches_locked_evidence(
                m_obj, ledger_path=lp, phase1_path=p1p, oracle_registry_path=regp,
            )

    client_token = make_client_token(args.campaign_id, args.vm_id)
    userdata = build_m8a_userdata_watchdog(hours=args.hours)
    guest_script = build_m8a_guest_script(
        mode=args.mode,
        manifest_rel=args.manifest,
        campaign_id=args.campaign_id,
        vm_id=args.vm_id,
        engine=args.engine,
        hours=args.hours,
        repo_url=args.repo,
        git_ref=args.git_ref,
        expected_commit=args.expected_commit,
    )
    subprocess.run(["bash", "-n"], input=guest_script, text=True, check=True)
    subprocess.run(["bash", "-n"], input=userdata, text=True, check=True)

    if args.dry_run:
        budget = check_m8a_budget(args.ledger, hours=args.hours, is_retry=args.is_retry)
        print(json.dumps({
            "dry_run": True,
            "instance_type": M8A_INSTANCE_TYPE,
            "client_token": client_token,
            "budget": budget,
        }, indent=2))
        return

    wait_for_zero_instances(args.aws_profile, args.project_tag)
    budget = reserve_budget_atomically(
        args.ledger,
        campaign_id=args.campaign_id,
        vm_id=args.vm_id,
        mode=args.mode,
        engine=args.engine,
        hours=args.hours,
        is_retry=args.is_retry,
        client_token=client_token,
    )
    print(f"[aws] reserved {budget['new_cents']}c (total {budget['total_cents']}c / cap {budget['cap_cents']}c) token={client_token}", flush=True)

    run_args = build_ec2_run_instances_args(
        client_token=client_token,
        instance_type=M8A_INSTANCE_TYPE,
        ami=args.ami,
        key_name=args.key_name,
        security_group=args.security_group,
        subnet=args.subnet,
        userdata=userdata,
        vm_id=args.vm_id,
        project_tag=args.project_tag,
        campaign_id=args.campaign_id,
        volume_size_gb=60,
    )

    iid: str | None = None
    ip = ""
    ssh_ok = False
    ssh_opts = [
        "-i", str(args.ssh_key),
        "-o", "StrictHostKeyChecking=no",
        "-o", "UserKnownHostsFile=/dev/null",
        "-o", "BatchMode=yes",
        "-o", "ConnectTimeout=10",
        "-o", "ServerAliveInterval=30",
        "-o", "ServerAliveCountMax=6",
    ]

    try:
        try:
            iid = _aws(args.aws_profile, *run_args, timeout_s=120).strip()
        except Exception as exc:
            leaked = find_instances_by_client_token(args.aws_profile, client_token)
            if leaked:
                iid = leaked[0]
            raise RuntimeError(f"run-instances failed for token={client_token}: {exc}") from exc

        print(f"[aws] launched {iid} ({M8A_INSTANCE_TYPE}) for {args.vm_id}", flush=True)

        # Wait for BOTH public IP AND working SSH connectivity
        for _ in range(36):
            ip = _aws(
                args.aws_profile, "ec2", "describe-instances",
                "--instance-ids", iid,
                "--query", "Reservations[0].Instances[0].PublicIpAddress",
                "--output", "text",
            ).strip()
            if ip and ip != "None":
                r = subprocess.run(["ssh", *ssh_opts, f"ubuntu@{ip}", "true"], capture_output=True, timeout=20)
                if r.returncode == 0:
                    ssh_ok = True
                    break
            time.sleep(5)
        require(ssh_ok and bool(ip) and ip != "None", f"failed to reach SSH on {iid} (ip={ip!r})")
        print(f"[aws] SSH ready on {iid} ({ip})", flush=True)

        if args.mode == "pair":
            require(args.ref_state is not None and args.ref_state.is_file(), "--ref-state file required for pair mode")
            expected_sha = hashlib.sha256(args.ref_state.read_bytes()).hexdigest()
            subprocess.run(
                ["scp", *ssh_opts, str(args.ref_state), f"ubuntu@{ip}:/home/ubuntu/ref_state_v03.json.gz"],
                check=True, timeout=300,
            )
            remote_sha = subprocess.check_output(
                ["ssh", *ssh_opts, f"ubuntu@{ip}", "sha256sum /home/ubuntu/ref_state_v03.json.gz"],
                text=True, timeout=60,
            ).split()[0]
            require(remote_sha == expected_sha, f"ref_state upload SHA mismatch: {remote_sha} != {expected_sha}")
            print(f"[aws] uploaded ref_state_v03.json.gz ({expected_sha[:12]}...)", flush=True)

        # Upload and execute guest script with explicit timeout (< hardware shutdown +15m grace!)
        subprocess.run(
            ["ssh", *ssh_opts, f"ubuntu@{ip}", "cat > /home/ubuntu/guest.sh && chmod +x /home/ubuntu/guest.sh"],
            input=guest_script, text=True, check=True, timeout=60,
        )
        subprocess.run(
            ["ssh", *ssh_opts, f"ubuntu@{ip}", "bash /home/ubuntu/guest.sh"],
            check=True, timeout=args.hours * 3600,
        )

        # Retrieve and verify outputs
        args.out_dir.mkdir(parents=True, exist_ok=True)
        subprocess.run(["scp", "-r", *ssh_opts, f"ubuntu@{ip}:/work/out/.", str(args.out_dir)], check=True, timeout=300)
        _verify_downloaded_complete_done(args.out_dir, mode=args.mode, campaign_id=args.campaign_id, vm_id=args.vm_id)
        print(f"[aws] retrieved verified outputs to {args.out_dir}", flush=True)
    finally:
        # Nested best-effort scp for partial diagnostics BEFORE guaranteed terminate-instances!
        if ssh_ok and ip and ip != "None" and not (args.out_dir / "complete.done").is_file():
            try:
                args.out_dir.mkdir(parents=True, exist_ok=True)
                subprocess.run(
                    ["scp", "-r", *ssh_opts, f"ubuntu@{ip}:/work/out/.", str(args.out_dir)],
                    capture_output=True, timeout=300,
                )
            except Exception as exc:
                print(f"[aws] best-effort partial scp skipped/failed: {exc}", flush=True)

        ids_to_kill = [iid] if iid else find_instances_by_client_token(args.aws_profile, client_token, retries=3, sleep_s=2.0)
        if ids_to_kill:
            print(f"[aws] terminating {ids_to_kill}...", flush=True)
            subprocess.run(
                ["aws", "--profile", args.aws_profile, "ec2", "terminate-instances", "--instance-ids", *ids_to_kill],
                capture_output=True, timeout=60,
            )
            wait_for_zero_instances(args.aws_profile, args.project_tag)
            print(f"[aws] {ids_to_kill} terminated cleanly.", flush=True)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="osb/3 AWS m8a.2xlarge SSH runner")
    p.add_argument("--check-leftovers", action="store_true", help="Print active project EC2 instances & EBS volumes and exit")
    p.add_argument("--mode", choices=("ref", "pair"), default=None)
    p.add_argument("--manifest", default=None, help="Repo-relative path to manifest.json")
    p.add_argument("--campaign-id", default=None)
    p.add_argument("--vm-id", default=None)
    p.add_argument("--engine", default=None)
    p.add_argument("--ref-state", type=Path, default=None)
    p.add_argument("--hours", type=int, default=4)
    p.add_argument("--is-retry", action="store_true")
    p.add_argument("--ledger", type=Path, default=None)
    p.add_argument("--out-dir", type=Path, default=None)
    p.add_argument("--git-ref", default="manifest-freeze-v0.3")
    p.add_argument("--expected-commit", default=None)
    p.add_argument("--repo", default="https://github.com/ds54e/oss-spice-bench")
    p.add_argument("--aws-profile", default="zams-bench")
    p.add_argument("--project-tag", default="zams-bench")
    p.add_argument("--ami", default="ami-07fdaa95eb85dd108")
    p.add_argument("--security-group", default="sg-06e01ac8b3e1fbbc1")
    p.add_argument("--subnet", default="subnet-005d300c4c44639d4")
    p.add_argument("--key-name", default="zams-bench-tokyo")
    p.add_argument("--ssh-key", type=Path, default=Path.home() / ".ssh/id_ed25519_aws_zams_bench")
    p.add_argument("--dry-run", action="store_true")
    args = p.parse_args(argv)
    if args.check_leftovers:
        print(json.dumps(check_leftovers(args.aws_profile, args.project_tag), indent=2))
        return 0
    for req_field in ("mode", "manifest", "campaign_id", "vm_id", "ledger", "out_dir"):
        require(getattr(args, req_field) is not None, f"--{req_field.replace('_', '-')} is required")
    launch_and_run_m8a_vm(args)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
