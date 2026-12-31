# SPDX-License-Identifier: Apache-2.0
"""osb/3 AWS m8a.2xlarge SSH VM launcher with fail-closed teardown, budget ledger, and leftover checks."""
from __future__ import annotations

import argparse
import hashlib
import json
import shlex
import subprocess
import time
from pathlib import Path

from .aws_campaign import M8A_INSTANCE_TYPE, build_m8a_guest_script, check_m8a_budget
from .schema import require


def _aws(profile: str, *args: str) -> str:
    cmd = ["aws", "--profile", profile, *args]
    out = subprocess.check_output(cmd, text=True)
    return out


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


def wait_for_zero_instances(profile: str, project_tag: str, timeout_s: int = 300) -> None:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        ids = active_project_instances(profile, project_tag)
        if not ids:
            return
        print(f"[aws] waiting for termination: {ids}", flush=True)
        time.sleep(10)
    raise RuntimeError(f"EC2 instances still active after {timeout_s}s: {active_project_instances(profile, project_tag)}")


def launch_and_run_m8a_vm(args) -> None:
    budget = check_m8a_budget(args.ledger, hours=args.hours, is_retry=args.is_retry)
    guest_script = build_m8a_guest_script(
        mode=args.mode,
        manifest_rel=args.manifest,
        campaign_id=args.campaign_id,
        vm_id=args.vm_id,
        engine=args.engine,
        hours=args.hours,
        repo_url=args.repo,
        git_ref=args.git_ref,
    )
    subprocess.run(["bash", "-n"], input=guest_script, text=True, check=True)

    if args.dry_run:
        print(json.dumps({"dry_run": True, "instance_type": M8A_INSTANCE_TYPE, "budget": budget}, indent=2))
        return

    wait_for_zero_instances(args.aws_profile, args.project_tag)

    # Record ledger reservation BEFORE launch
    ledger_data = {"campaign_id": args.campaign_id, "entries": []}
    if args.ledger.is_file():
        ledger_data = json.loads(args.ledger.read_text(encoding="utf-8"))
    ledger_data["entries"].append({
        "vm_id": args.vm_id,
        "mode": args.mode,
        "engine": args.engine,
        "instance_type": M8A_INSTANCE_TYPE,
        "hours": args.hours,
        "reserved_cents": budget["new_cents"],
        "is_retry": args.is_retry,
    })
    args.ledger.parent.mkdir(parents=True, exist_ok=True)
    args.ledger.write_text(json.dumps(ledger_data, indent=2) + "\n", encoding="utf-8")

    bdm = json.dumps([{
        "DeviceName": "/dev/sda1",
        "Ebs": {"VolumeSize": 60, "VolumeType": "gp3", "DeleteOnTermination": True},
    }])
    tags = json.dumps([{
        "ResourceType": "instance",
        "Tags": [
            {"Key": "Name", "Value": args.vm_id},
            {"Key": "Project", "Value": args.project_tag},
            {"Key": "Campaign", "Value": args.campaign_id},
        ],
    }])
    iid = _aws(
        args.aws_profile, "ec2", "run-instances",
        "--instance-type", M8A_INSTANCE_TYPE,
        "--image-id", args.ami,
        "--key-name", args.key_name,
        "--security-group-ids", args.security_group,
        "--subnet-id", args.subnet,
        "--associate-public-ip-address",
        "--instance-initiated-shutdown-behavior", "terminate",
        "--block-device-mappings", bdm,
        "--tag-specifications", tags,
        "--query", "Instances[0].InstanceId",
        "--output", "text",
    ).strip()
    print(f"[aws] launched {iid} ({M8A_INSTANCE_TYPE}) for {args.vm_id}", flush=True)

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
        # Wait for public IP + SSH
        ip = ""
        for _ in range(36):
            ip = _aws(
                args.aws_profile, "ec2", "describe-instances",
                "--instance-ids", iid,
                "--query", "Reservations[0].Instances[0].PublicIpAddress",
                "--output", "text",
            ).strip()
            if ip and ip != "None":
                r = subprocess.run(["ssh", *ssh_opts, f"ubuntu@{ip}", "true"], capture_output=True)
                if r.returncode == 0:
                    break
            time.sleep(5)
        require(bool(ip) and ip != "None", f"failed to reach SSH on {iid}")
        print(f"[aws] SSH ready on {iid} ({ip})", flush=True)

        if args.mode == "pair":
            require(args.ref_state is not None and args.ref_state.is_file(), "--ref-state file required for pair mode")
            expected_sha = hashlib.sha256(args.ref_state.read_bytes()).hexdigest()
            subprocess.run(["scp", *ssh_opts, str(args.ref_state), f"ubuntu@{ip}:/home/ubuntu/ref_state_v03.json.gz"], check=True)
            remote_sha = subprocess.check_output(
                ["ssh", *ssh_opts, f"ubuntu@{ip}", "sha256sum /home/ubuntu/ref_state_v03.json.gz"], text=True
            ).split()[0]
            require(remote_sha == expected_sha, f"ref_state upload SHA mismatch: {remote_sha} != {expected_sha}")
            print(f"[aws] uploaded ref_state_v03.json.gz ({expected_sha[:12]}...)", flush=True)

        # Upload and execute guest script
        subprocess.run(
            ["ssh", *ssh_opts, f"ubuntu@{ip}", "cat > /home/ubuntu/guest.sh && chmod +x /home/ubuntu/guest.sh"],
            input=guest_script, text=True, check=True,
        )
        subprocess.run(["ssh", *ssh_opts, f"ubuntu@{ip}", "bash /home/ubuntu/guest.sh"], check=True)

        # Retrieve outputs
        args.out_dir.mkdir(parents=True, exist_ok=True)
        subprocess.run(["scp", "-r", *ssh_opts, f"ubuntu@{ip}:/work/out/.", str(args.out_dir)], check=True)
        # Stamp EC2 instance_id into run_meta.json if present
        rm = args.out_dir / "run_meta.json"
        if rm.is_file():
            meta = json.loads(rm.read_text(encoding="utf-8"))
            meta["instance_id"] = iid
            rm.write_text(json.dumps(meta, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        require((args.out_dir / "complete.done").is_file(), f"missing complete.done after downloading {args.vm_id}")
        print(f"[aws] retrieved verified outputs to {args.out_dir}", flush=True)
    finally:
        print(f"[aws] terminating {iid}...", flush=True)
        subprocess.run(
            ["aws", "--profile", args.aws_profile, "ec2", "terminate-instances", "--instance-ids", iid],
            capture_output=True,
        )
        wait_for_zero_instances(args.aws_profile, args.project_tag)
        print(f"[aws] {iid} terminated cleanly.", flush=True)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="osb/3 AWS m8a.2xlarge SSH runner")
    p.add_argument("--mode", choices=("ref", "pair"), required=True)
    p.add_argument("--manifest", required=True, help="Repo-relative path to manifest.json")
    p.add_argument("--campaign-id", required=True)
    p.add_argument("--vm-id", required=True)
    p.add_argument("--engine", default=None)
    p.add_argument("--ref-state", type=Path, default=None)
    p.add_argument("--hours", type=int, default=4)
    p.add_argument("--is-retry", action="store_true")
    p.add_argument("--ledger", type=Path, required=True)
    p.add_argument("--out-dir", type=Path, required=True)
    p.add_argument("--git-ref", default="manifest-freeze-v0.3")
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
    launch_and_run_m8a_vm(args)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
