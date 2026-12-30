"""Operator-side launcher. Dry runs and policy generation never contact AWS."""
# SPDX-License-Identifier: Apache-2.0
import argparse
import json
import math
import os
from pathlib import Path
import re
import shlex
import subprocess
import tarfile
import tempfile
import time
import uuid

import fetch
import v02_protocol

INSTANCE = "m8a.2xlarge"
PROJECT = "oss-spice-bench"
# tmpfs size, per-simulator memory.max
HOSTS = {INSTANCE: ("6G", "24G"), "c8a.2xlarge": ("2G", "12G")}
BUILD_FILES = ("Dockerfile", "calib.c", "osb_exec.c", "bench.py", "verify.py",
               "verify_v02.py", "v02_protocol.py", "v02_runner.py", "host_runner.py",
               "fetch.py", "manifest.json", "result.schema.json", "LICENSE")
BUILD_DIRS = ("simulators",)
HARD_CAP = 25.0
CAMPAIGN_HARD_CAP = 40.0
DEFAULT_S3_HOURS = 6


def validate_hours(hours):
    if not 1 <= hours <= 24:
        raise ValueError("--hours must be between 1 and 24")
    return hours


def watchdog_hours(args):
    if getattr(args, "hours", None) is not None:
        return validate_hours(args.hours)
    if getattr(args, "ngspice_only_preflight", False):
        if getattr(args, "protocol", "v0.1") == "v0.2" or getattr(args, "preflight_refs", False):
            return 4
        return 2
    return 12 if getattr(args, "transport", "s3") == "ssh" else DEFAULT_S3_HOURS


def reservation_cents(hours):
    # Compute plus EBS, IPv4, S3 and startup allowance.
    return 46 * hours + 124


def check_budget(max_budget_usd, attempts=1, *, hours=DEFAULT_S3_HOURS, previous_cents=0):
    if not math.isfinite(max_budget_usd) or not 0 < max_budget_usd <= HARD_CAP:
        raise ValueError("budget must be positive and no higher than $25")
    if (previous_cents + attempts * reservation_cents(hours)) / 100 > max_budget_usd:
        raise ValueError("insufficient remaining budget for another VM")


def iam_policy(bucket, run_id):
    if not re.fullmatch(r"[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]", bucket) or not re.fullmatch(
            r"[a-zA-Z0-9_-]{1,64}", run_id):
        raise ValueError("unsafe bucket or run ID")
    return {"Version": "2012-10-17", "Statement": [
        {"Effect": "Allow", "Action": "s3:PutObject",
         "Resource": f"arn:aws:s3:::{bucket}/runs/{run_id}/*"}]}


def manifest_relpath(args):
    raw = getattr(args, "manifest", None) or "manifest.json"
    p = Path(raw)
    if p.is_absolute() or ".." in p.parts or "__pycache__" in p.parts or p.suffix in (".pyc", ".pyo"):
        raise ValueError("--manifest must be a repo-relative path without '..'")
    return p.as_posix()


def build_files_for(args):
    files = list(BUILD_FILES)
    mrel = manifest_relpath(args)
    if mrel not in files:
        files.append(mrel)
    slots_path = getattr(args, "slots_json", None)
    if slots_path is not None:
        sp = Path(slots_path)
        if not sp.is_absolute() and ".." not in sp.parts and sp.as_posix() not in files:
            files.append(sp.as_posix())
    return tuple(files)


def user_data(args, attempt, completed=(), selections=(), cache_url=None):
    """Return the shell body. EC2 transport adds the interpreter directive."""
    hours = watchdog_hours(args)
    body = f"shutdown -h +{hours*60}\n"
    deadline = f"$(( $(date +%s) + {hours*3600-10} ))"
    if getattr(args, "transport", "s3") == "ssh":
        return body+f"echo {deadline} > /run/osb-deadline\n"
    body += "set -euo pipefail\ntrap 'shutdown -h now' EXIT\n"
    if args.kill_test:
        return body+"shutdown -h now\n"
    prefix = f"s3://{args.s3_bucket}/runs/{args.run_id}/{attempt}"
    resume = ["--resume", "--completed", *completed] if args.resume else []
    if selections:
        resume.extend(["--selections", *selections])
    restore = ""
    if cache_url:
        restore = f"install -m 600 /dev/null /mnt/osb/cache-url\nprintf '%s' {shlex.quote(cache_url)} > /mnt/osb/cache-url\n"
        cache_path = "/mnt/osb/cache-url" if getattr(args, "protocol", "v0.1") == "v0.2" else "/work/cache-url"
        resume.extend(["--cache-url-file", cache_path])
    mrel = manifest_relpath(args)
    tag = getattr(args, "manifest_tag", None)
    if not tag and Path(mrel).is_file():
        tag = json.loads(Path(mrel).read_bytes()).get("manifest_tag")
    tag = tag or "manifest-freeze-v0.1"
    checkout = f"""git clone --depth 1 --branch {shlex.quote(tag)} {shlex.quote(args.repo)} /opt/osb
cd /opt/osb
test "$(git rev-parse HEAD)" = "$(git rev-parse {shlex.quote(f'refs/tags/{tag}^{{commit}}')})"
"""
    return body+f"deadline={deadline}\n"+guest_script(
        args, checkout, ["--s3-prefix", prefix, *resume], restore)


def ssh_script(args):
    checkout = """mkdir -p /opt/osb
tar -xzf /home/ubuntu/osb.tar.gz -C /opt/osb
cd /opt/osb
"""
    flags = ["--ngspice-only-preflight"] if args.ngspice_only_preflight else []
    if getattr(args, "preflight_refs", False):
        flags.append("--preflight-refs")
    return "set -euo pipefail\ndeadline=$(cat /run/osb-deadline)\n"+guest_script(
        args, checkout, flags)


def guest_script(args, checkout, flags, restore=""):
    protocol = getattr(args, "protocol", "v0.1")
    default_inst = "c8a.2xlarge" if protocol == "v0.2" else INSTANCE
    instance_type = getattr(args, "instance_type", None) or default_inst
    tmpfs, memory = HOSTS[instance_type]
    flags = ["--budget-s", str(watchdog_hours(args)*3600), *flags]
    mrel = manifest_relpath(args)
    if protocol == "v0.2":
        if getattr(args, "ngspice_only_preflight", False):
            engines = ["ngspice-47"]
        else:
            engines = list(getattr(args, "engines", None) or ["ngspice-47", "zams"])
        build_cmds = "\n".join(
            f"docker build -t osb-{shlex.quote(e)}:latest simulators/{shlex.quote(e)}"
            for e in engines
        )
        eng_flags = ["--protocol", "v0.2", "--runtime", "docker", "--exec-wrapper", "/usr/local/bin/osb-exec", "--engines", *engines]
        if getattr(args, "ref_only", False):
            eng_flags.append("--ref-only")
        if getattr(args, "ref_state", None):
            eng_flags.extend(["--ref-state", "/home/ubuntu/ref_state.json.gz"])
        slots_check = ""
        slots_path = getattr(args, "slots_json", None)
        if slots_path:
            sp = Path(slots_path)
            s_sha = fetch.sha256(sp)
            if getattr(args, "transport", "s3") == "ssh" and (sp.is_absolute() or ".." in sp.parts):
                guest_slots = "/home/ubuntu/slots.json"
            else:
                guest_slots = sp.as_posix()
            slots_check = f"printf '%s  %s\\n' {shlex.quote(s_sha)} {shlex.quote(guest_slots)} | sha256sum -c -\n"
            eng_flags.extend(["--slots-json", guest_slots])
        aws_cli_img = "public.ecr.aws/aws-cli/aws-cli:2.24.22@sha256:5e997ad5c46bf820a2d9cfcf107df438d9e6d4a4b93fbc5730ee05f1a0eee925"
        return f"""\
swapoff -a
mkdir -p /mnt/osb /opt/pdk /sys/fs/cgroup/osb
mount -t tmpfs -o size={tmpfs} tmpfs /mnt/osb
{restore}echo +memory > /sys/fs/cgroup/osb/cgroup.subtree_control
export DEBIAN_FRONTEND=noninteractive
systemctl mask --now apt-daily.timer apt-daily-upgrade.timer
systemctl mask --now apt-daily.service apt-daily-upgrade.service unattended-upgrades.service
apt-get -o DPkg::Lock::Timeout=300 update
apt-get -o DPkg::Lock::Timeout=300 install -y docker.io git gcc zstd python3
cid=$(docker create {aws_cli_img})
docker cp "$cid:/usr/local/aws-cli" /usr/local/aws-cli
docker rm -f "$cid"
ln -sf /usr/local/aws-cli/v2/current/bin/aws /usr/local/bin/aws && aws --version
{checkout}printf '%s  %s\\n' {shlex.quote(fetch.sha256(mrel))} {shlex.quote(mrel)} | sha256sum -c -
{slots_check}gcc -O2 -Wall -Wextra -Werror -static osb_exec.c -o /usr/local/bin/osb-exec
gcc -O3 -march=native calib.c -o /usr/local/bin/calib -lm
python3 fetch.py --fetch --protocol v0.2 --manifest {shlex.quote(mrel)} --dest /opt/pdk
{build_cmds}
iid=$(cat /var/lib/cloud/data/instance-id)
python3 bench.py --manifest {shlex.quote(mrel)} --inputs /opt/pdk --output /mnt/osb --instance "$iid" --deadline "$deadline" --run-id {args.run_id} --instance-type {instance_type} --memory-max {memory} {shlex.join([*eng_flags, *flags])}
"""
    if mrel != "manifest.json":
        raise ValueError("--manifest override requires --protocol v0.2")
    if getattr(args, "slots_json", None) is not None:
        raise ValueError("--slots-json requires --protocol v0.2")
    return f"""\
swapoff -a
mkdir -p /mnt/osb /opt/pdk /sys/fs/cgroup/osb
mount -t tmpfs -o size={tmpfs} tmpfs /mnt/osb
{restore}echo +memory > /sys/fs/cgroup/osb/cgroup.subtree_control
export DEBIAN_FRONTEND=noninteractive
systemctl mask --now apt-daily.timer apt-daily-upgrade.timer
systemctl mask --now apt-daily.service apt-daily-upgrade.service unattended-upgrades.service
apt-get -o DPkg::Lock::Timeout=300 update
apt-get -o DPkg::Lock::Timeout=300 install -y docker.io git
{checkout}printf '%s  %s\\n' {shlex.quote(fetch.sha256("manifest.json"))} manifest.json | sha256sum -c -
python3 fetch.py --check-only
docker build -t osb .
docker run --rm -v /opt/pdk:/pdk osb python3 fetch.py --fetch --dest /pdk
iid=$(cat /var/lib/cloud/data/instance-id)
docker run --rm --cgroupns=host -v /sys/fs/cgroup/osb:/delegated:rw -v /opt/pdk:/pdk:ro -v /mnt/osb:/work osb python3 bench.py --inputs /pdk --output /work --cgroup /delegated --instance "$iid" --deadline "$deadline" --run-id {args.run_id} --instance-type {instance_type} --memory-max {memory} {shlex.join(flags)}
"""


def validate_pair_tag(pair_tag):
    if pair_tag is not None and not re.fullmatch(r"[a-zA-Z0-9_.-]{1,64}", pair_tag):
        raise ValueError(f"unsafe --pair-tag {pair_tag!r}")
    return pair_tag


def launch_request(args, body):
    tags = [{"Key": "Project", "Value": getattr(args, "project_tag", PROJECT)},
            {"Key": "RunId", "Value": args.run_id}]
    pair_tag = validate_pair_tag(getattr(args, "pair_tag", None))
    if pair_tag:
        tags.append({"Key": "Pair", "Value": pair_tag})
    protocol = getattr(args, "protocol", "v0.1")
    default_inst = "c8a.2xlarge" if protocol == "v0.2" else INSTANCE
    inst_type = getattr(args, "instance_type", None) or default_inst
    req = dict(ImageId=args.ami, InstanceType=inst_type, MaxCount=1, MinCount=1,
               InstanceInitiatedShutdownBehavior="terminate",
               MetadataOptions={"HttpTokens": "required", "HttpEndpoint": "enabled",
                                "HttpPutResponseHopLimit": 2},
               BlockDeviceMappings=[{"DeviceName": "/dev/sda1", "Ebs": {
                   "VolumeType": "gp3", "VolumeSize": 30, "DeleteOnTermination": True,
                   "Encrypted": True}}],
               NetworkInterfaces=[{"DeviceIndex": 0, "Groups": [args.security_group],
                                   "SubnetId": args.subnet, "AssociatePublicIpAddress": True,
                                   "DeleteOnTermination": True}],
               TagSpecifications=[{"ResourceType": t, "Tags": tags} for t in ("instance", "volume")])
    if getattr(args, "transport", "s3") == "ssh":
        req["KeyName"] = args.key_name
    elif not args.kill_test:
        req["IamInstanceProfile"] = {"Name": args.profile}
    req["UserData"] = "#!/bin/bash -e\n"+body
    if len(req["UserData"].encode()) > 16384:
        raise ValueError("EC2 user data exceeds 16 KiB")
    return req


def aws(*cmd):
    timeout = 720 if cmd[:2] == ("ec2", "wait") else 120
    data = subprocess.check_output(["aws", *cmd, "--output", "json", "--no-cli-pager"],
                                   text=True, timeout=timeout)
    return json.loads(data) if data.strip() else {}


def retry(*cmd, tries=6):
    for attempt in range(tries):
        try:
            return aws(*cmd)
        except subprocess.SubprocessError:
            if attempt == tries-1:
                raise
            time.sleep(10)


def project_instances(project, *, pair_tag=None):
    filters = ["Name=tag:Project,Values="+project,
               "Name=instance-state-name,Values=pending,running,stopping,stopped,shutting-down"]
    if pair_tag:
        filters.append("Name=tag:Pair,Values="+pair_tag)
    records = retry("ec2", "describe-instances", "--filters", *filters)
    return [i["InstanceId"] for r in records["Reservations"] for i in r["Instances"]]


def leftovers(project=PROJECT, *, pair_tag=None):
    pair_tag = validate_pair_tag(pair_tag)
    instances = project_instances(project, pair_tag=pair_tag)
    vfilters = ["Name=tag:Project,Values="+project]
    if pair_tag:
        vfilters.append("Name=tag:Pair,Values="+pair_tag)
    volumes = retry("ec2", "describe-volumes", "--filters", *vfilters)
    return instances+[v["VolumeId"] for v in volumes["Volumes"]]


def wait_for_cleanup(project=PROJECT, *, pair_tag=None):
    for attempt in range(19):
        remaining = leftovers(project, pair_tag=pair_tag)
        if not remaining:
            return
        if attempt < 18:
            time.sleep(10)
    raise RuntimeError("check leftover resources "+", ".join(remaining))


def verify_public_freeze_tag(repo, tag, build_files):
    if not repo or not fetch.https(repo):
        raise ValueError("provide a public HTTPS --repo for SSH scoring")

    def git(*cmd, **kwargs):
        return subprocess.check_output(["git", *cmd], text=True, timeout=120, **kwargs).strip()

    status_lines = git("status", "--porcelain", "--untracked-files=all", "--ignored", "--", *build_files)
    dirty = [
        ln for ln in status_lines.splitlines()
        if not ("__pycache__" in ln or ln.rstrip().endswith((".pyc", ".pyo")))
    ]
    if dirty:
        raise ValueError("dirty or untracked SSH build inputs")
    ref = "refs/tags/"+tag
    head = git("rev-parse", "--verify", "HEAD")
    if git("rev-parse", "--verify", ref+"^{commit}") != head:
        raise ValueError("HEAD does not match local tag "+tag)

    # Query anonymously, outside the checkout and without operator Git credentials.
    with tempfile.TemporaryDirectory() as home:
        env = dict(PATH=os.environ["PATH"], HOME=home, GIT_CONFIG_NOSYSTEM="1", GIT_TERMINAL_PROMPT="0")
        remote = git("ls-remote", "--tags", repo, ref, ref+"^{}", cwd=home, env=env)
    refs = {name: sha for sha, name in (line.split() for line in remote.splitlines())}
    if refs.get(ref+"^{}", refs.get(ref)) != head:
        raise ValueError("missing or mismatched public tag "+tag)


def preflight(args):
    if any(x.startswith("REQUIRED") for x in (args.ami, args.security_group, args.subnet)):
        raise ValueError("provide --ami, --security-group and --subnet")
    if not args.kill_test:
        mrel = manifest_relpath(args)
        protocol = getattr(args, "protocol", "v0.1")
        if protocol != "v0.2" and mrel != "manifest.json":
            raise ValueError("--manifest override requires --protocol v0.2")
        if getattr(args, "slots_json", None) is not None and protocol != "v0.2":
            raise ValueError("--slots-json requires --protocol v0.2")
        if Path(mrel).is_symlink():
            raise ValueError(f"symlink forbidden for --manifest: {mrel}")
        manifest = json.loads(Path(mrel).read_bytes())
        if fetch.validate_manifest(manifest, protocol=protocol) != "FROZEN_READY":
            raise ValueError(f"cannot launch an unfrozen {protocol} benchmark")
        req_tag = getattr(args, "manifest_tag", None)
        if req_tag and req_tag != manifest["manifest_tag"]:
            raise ValueError(f"--manifest-tag {req_tag!r} does not match {mrel} {manifest['manifest_tag']!r}")
        freeze_paths = list(build_files_for(args)) + list(BUILD_DIRS)
        slots_path = getattr(args, "slots_json", None)
        if slots_path is not None:
            if protocol != "v0.2":
                raise ValueError("--slots-json requires --protocol v0.2")
            sp = Path(slots_path)
            if "__pycache__" in sp.parts or sp.suffix in (".pyc", ".pyo"):
                raise ValueError("--slots-json cannot point to Python cache files")
            if not sp.is_file() or sp.is_symlink():
                raise ValueError(f"missing or symlinked --slots-json file: {sp}")
            sdata = json.loads(sp.read_bytes())
            smap = sdata.get("slots_by_engine")
            if not isinstance(smap, dict) or not smap:
                raise ValueError("--slots-json requires non-empty slots_by_engine")
            k12_policy = sdata.get("selection_policy") == "local_known_k1_k2"
            max_k = 2 if k12_policy else 4
            tie_breaks = sdata.get("tie_breaks") or {}
            for eng, sl in smap.items():
                if not isinstance(sl, list) or not (1 <= len(sl) <= max_k):
                    raise ValueError(f"--slots-json {eng}: slot count must be in 1..{max_k}")
                if not all(isinstance(x, str) and x.strip() for x in sl) or len(set(sl)) != len(sl):
                    raise ValueError(f"--slots-json {eng}: slots must be unique non-empty strings")
                if k12_policy and len(sl) == 2:
                    tb = tie_breaks.get(eng)
                    valid_tb = (isinstance(tb, str) and bool(tb.strip())) or (isinstance(tb, dict) and bool(tb))
                    if not valid_tb:
                        raise ValueError(f"--slots-json {eng}: K=2 requires non-empty tie_breaks rationale under local_known_k1_k2")
            if getattr(args, "transport", "s3") != "ssh" or not getattr(args, "ngspice_only_preflight", False):
                if sp.is_absolute() or ".." in sp.parts or "__pycache__" in sp.parts or sp.suffix in (".pyc", ".pyo"):
                    raise ValueError("scored/S3 --slots-json must be a committed repo-relative path")
                if sp.as_posix() not in freeze_paths:
                    freeze_paths.append(sp.as_posix())
        if getattr(args, "transport", "s3") == "ssh":
            if not args.ssh_key.is_file():
                raise ValueError("missing SSH identity file")
            if getattr(args, "ref_state", None) and not Path(args.ref_state).is_file():
                raise ValueError("missing --ref-state file")
            if not args.ngspice_only_preflight:
                verify_public_freeze_tag(args.repo, manifest["manifest_tag"], tuple(freeze_paths))
            return
        if getattr(args, "ref_state", None):
            raise ValueError("--ref-state requires --transport ssh")
        if not fetch.https(args.repo) or args.profile.startswith("REQUIRED"):
            raise ValueError("provide --repo and --profile")
        verify_public_freeze_tag(args.repo, manifest["manifest_tag"], tuple(freeze_paths))
        role, = aws("iam", "get-instance-profile", "--instance-profile-name",
                    args.profile)["InstanceProfile"]["Roles"]
        name = role["RoleName"]
        policies = aws("iam", "list-role-policies", "--role-name", name)["PolicyNames"]
        attached = aws("iam", "list-attached-role-policies", "--role-name", name)["AttachedPolicies"]
        if attached or len(policies) != 1 or aws("iam", "get-role-policy", "--role-name", name,
                "--policy-name", policies[0])["PolicyDocument"] != iam_policy(args.s3_bucket, args.run_id):
            raise ValueError("profile must have exactly the printed inline policy")
    group, = aws("ec2", "describe-security-groups", "--group-ids", args.security_group)["SecurityGroups"]
    if group["IpPermissions"]:
        raise ValueError("inbound security group rules forbidden")
    ami, = aws("ec2", "describe-images", "--image-ids", args.ami)["Images"]
    ebs = [b["DeviceName"] for b in ami["BlockDeviceMappings"] if "Ebs" in b]
    if ami["RootDeviceName"] != "/dev/sda1" or ebs != ["/dev/sda1"]:
        raise ValueError("expected a single Ubuntu EBS root /dev/sda1")


def launch(req, kill_test, on_launch=None, *, hours=DEFAULT_S3_HOURS):
    instance = None
    token = uuid.uuid4().hex
    request = json.dumps({**req, "ClientToken": token})
    deadline = time.monotonic()+(600 if kill_test else hours*3600+300)
    try:
        instance = retry("ec2", "run-instances", "--cli-input-json",
                         request)["Instances"][0]["InstanceId"]
        if on_launch:
            return on_launch(instance)
        while time.monotonic() < deadline:
            try:
                info = aws("ec2", "describe-instances", "--instance-ids", instance)
                if any(i["State"]["Name"] == "terminated" for r in info["Reservations"]
                       for i in r["Instances"]):
                    return
            except subprocess.SubprocessError:
                pass  # Includes eventual consistency after RunInstances.
            time.sleep(20)
        raise RuntimeError("guest shutdown did not terminate the instance")
    finally:
        ids = [instance] if instance else []
        if not instance:
            # Even the last idempotent launch response may have been lost.
            for attempt in range(6):
                info = retry("ec2", "describe-instances", "--filters", "Name=client-token,Values="+token)
                ids = [i["InstanceId"] for r in info["Reservations"] for i in r["Instances"]]
                if ids or attempt == 5:
                    break
                time.sleep(10)
        if ids:
            retry("ec2", "terminate-instances", "--instance-ids", *ids)
            retry("ec2", "wait", "instance-terminated", "--instance-ids", *ids, tries=2)


def objects(args):
    return [o["Key"] for o in retry("s3api", "list-objects-v2", "--bucket", args.s3_bucket,
                                "--prefix", f"runs/{args.run_id}/").get("Contents", [])]


def presign(uri, *, expires_in=3600):
    url = subprocess.check_output(["aws", "s3", "presign", uri, "--expires-in", str(expires_in)],
                                  text=True, timeout=120).strip()
    if not fetch.https(url):
        raise ValueError("expected HTTPS presigned URL")
    return url


def resume_cache(args, label, keys):
    """One signed index keeps individual GET URLs out of EC2's 16 KiB user data."""
    prefix = f"runs/{args.run_id}/"
    digest = fetch.sha256(manifest_relpath(args))
    available = {}
    protocol = getattr(args, "protocol", "v0.1")
    for key in keys:
        attempt, _, name = key.removeprefix(prefix).partition("/")
        if not re.fullmatch(r"vm-\d+", attempt):
            continue
        if protocol == "v0.2":
            if name in ("v02_state.json", "ref_state.json.gz") or re.fullmatch(r"s[012]-[\w.-]+\.json", name):
                available[name] = key
        elif (re.fullmatch(rf"refs/{digest}/[0-9a-f]{{64}}-(ref-a|ref-b|diagnostic)\.json\.gz", name)
                or re.fullmatch(r"1-[\w.-]+\.json", name)):
            available[name] = key
    if not available:
        return None
    bucket = f"s3://{args.s3_bucket}/"
    ttl = 7200 if protocol == "v0.2" else 3600
    urls = {name: presign(bucket+key, expires_in=ttl) for name, key in available.items()}
    index = bucket+prefix+label+"/resume-index.json"
    subprocess.run(["aws", "s3", "cp", "-", index, "--only-show-errors"],
                   input=json.dumps(urls), text=True, check=True, timeout=120)
    return presign(index, expires_in=ttl)


def wait_for_ssh(instance, options):
    until = time.monotonic()+600
    while time.monotonic() < until:
        try:
            info = aws("ec2", "describe-instances", "--instance-ids", instance)
            for reservation in info["Reservations"]:
                for vm in reservation["Instances"]:
                    if vm["State"]["Name"] in ("terminated", "shutting-down", "stopped"):
                        raise RuntimeError("instance stopped before SSH was ready")
                    if vm.get("PublicIpAddress"):
                        host = "ubuntu@"+vm["PublicIpAddress"]
                        subprocess.run(["ssh", *options, host, "test -s /run/osb-deadline"],
                                       timeout=15, check=True, stderr=subprocess.DEVNULL)
                        return host
        except subprocess.SubprocessError:
            pass  # Account for EC2 eventual consistency, sshd and cloud-init startup.
        time.sleep(5)
    raise RuntimeError("timed out waiting for SSH and the guest watchdog")


def ssh_campaign(args, instance, archive, script):
    options = ["-i", str(args.ssh_key), "-o", "IdentitiesOnly=yes", "-o", "BatchMode=yes",
               "-o", "ConnectTimeout=10", "-o", "ServerAliveInterval=30",
               "-o", "StrictHostKeyChecking=accept-new",
               "-o", f"UserKnownHostsFile={archive.parent}/known_hosts"]
    host = wait_for_ssh(instance, options)
    subprocess.run(["scp", *options, str(archive), host+":/home/ubuntu/osb.tar.gz"],
                   check=True, timeout=120)
    if getattr(args, "ref_state", None):
        subprocess.run(["scp", *options, str(args.ref_state), host+":/home/ubuntu/ref_state.json.gz"],
                       check=True, timeout=120)
    if getattr(args, "slots_json", None):
        sp = Path(args.slots_json)
        if sp.is_absolute() or ".." in sp.parts:
            subprocess.run(["scp", *options, str(sp), host+":/home/ubuntu/slots.json"],
                           check=True, timeout=120)
    # Keep the VM running for retrieval even when preflight or a scored run fails.
    try:
        subprocess.run(["ssh", *options, host, "sudo -n bash -s"], input=script, text=True,
                       check=True, timeout=watchdog_hours(args)*3600)
    finally:
        subprocess.run(["scp", *options, "-r", f"{host}:/mnt/osb/{args.run_id}/*",
                        str(args.out_dir.resolve())], check=True, timeout=600)
    expected = "preflight_ngspice.json" if args.ngspice_only_preflight else "complete.done"
    if not (args.out_dir/expected).is_file():
        raise RuntimeError(f"incomplete SSH run, inspect {args.out_dir}")


def bundle_build_inputs(archive, files=BUILD_FILES, dirs=BUILD_DIRS):
    """Create a reproducible tar.gz bundle rejecting symlinks and requiring all BUILD_DIRS."""
    with tarfile.open(archive, "w:gz") as bundle:
        for name in files:
            p = Path(name)
            if not p.is_file() or p.is_symlink():
                raise ValueError("expected regular build input: "+name)
            bundle.add(name, recursive=False)
        for dname in dirs:
            dp = Path(dname)
            if not dp.is_dir() or dp.is_symlink():
                raise ValueError("expected regular build directory: "+dname)
            for child in sorted(dp.rglob("*")):
                if "__pycache__" in child.parts or child.suffix in (".pyc", ".pyo"):
                    continue
                if child.is_symlink():
                    raise ValueError("symlink forbidden in build inputs: "+str(child))
                if child.is_file():
                    bundle.add(str(child), recursive=False)


def execute_ssh(args):
    pair_tag = validate_pair_tag(getattr(args, "pair_tag", None))
    if project_instances(args.project_tag, pair_tag=pair_tag):
        raise RuntimeError("existing benchmark instances")
    args.out_dir.mkdir(parents=True, exist_ok=True)
    if any(args.out_dir.iterdir()):
        raise ValueError("choose an empty --out-dir for SSH results")
    script = ssh_script(args)
    request = launch_request(args, user_data(args, "vm-1"))
    with tempfile.TemporaryDirectory(dir=".") as tmp:
        archive = Path(tmp).resolve()/"osb.tar.gz"
        bundle_build_inputs(archive, build_files_for(args), BUILD_DIRS)
        ledger = getattr(args, "campaign_ledger", None)
        if not getattr(args, "ngspice_only_preflight", False) and not ledger:
            raise ValueError("--campaign-ledger is required for scored SSH launches")
        if ledger and not getattr(args, "ngspice_only_preflight", False):
            v02_protocol.reserve_campaign_vm(
                ledger,
                campaign_id=getattr(args, "campaign_id", None) or args.project_tag,
                vm_run_id=args.run_id,
                attempt="vm-1",
                hours=watchdog_hours(args),
                vm_cap_usd=getattr(args, "vm_cap_usd", v02_protocol.DEFAULT_VM_CAP_USD),
                campaign_cap_usd=getattr(args, "campaign_cap_usd", CAMPAIGN_HARD_CAP),
            )
        launch(request, False, lambda instance: ssh_campaign(args, instance, archive, script),
               hours=watchdog_hours(args))


def execute(args):
    preflight(args)
    if getattr(args, "transport", "s3") == "ssh":
        return execute_ssh(args)
    project = getattr(args, "project_tag", PROJECT)
    pair_tag = validate_pair_tag(getattr(args, "pair_tag", None))
    while True:
        if leftovers(project, pair_tag=pair_tag):
            raise RuntimeError("existing benchmark instances or volumes")
        keys = objects(args)
        reservations = [k for k in keys if k.endswith(".reserved")]
        if reservations and not args.resume:
            raise ValueError("run ID used, specify --resume or choose another")
        attempt = len(reservations)+1
        if any(re.search(r"/rerun-\d+/complete\.done$", k) for k in keys):
            return
        finished = any(re.search(r"/vm-\d+/complete\.done$", k) for k in keys)
        rerun = finished and any(re.search(r"/vm-\d+/noisy\.done$", k) for k in keys)
        if finished and not rerun:
            return
        hours = watchdog_hours(args)
        # Old reservation objects predate --hours and always covered six hours.
        previous_cents = 0
        for key in reservations:
            obj = retry("s3api", "head-object", "--bucket", args.s3_bucket, "--key", key)
            prior_hours = int(obj.get("Metadata", {}).get("hours", DEFAULT_S3_HOURS))
            previous_cents += reservation_cents(validate_hours(prior_hours))
        check_budget(args.max_budget_usd, hours=hours, previous_cents=previous_cents)
        group = "rerun-" if rerun else "vm-"
        label = group+str(attempt)
        completed = sorted({Path(k).stem for k in keys if re.search(
            rf"/{group}\d+/[\w-]+-[18](?:-default|-global_qualified)?\.done$", k)})
        selections = sorted({Path(k).stem[7:] for k in keys if "/config-" in k and k.endswith(".done")})
        cache_url = resume_cache(args, label, keys) if args.resume and not args.kill_test else None
        body = user_data(args, label, completed, selections, cache_url)
        request = launch_request(args, body)
        ledger = getattr(args, "campaign_ledger", None)
        if not getattr(args, "kill_test", False) and not ledger:
            raise ValueError("--campaign-ledger is required for scored S3 launches")
        cid = getattr(args, "campaign_id", None) or project
        reserved_in_ledger = False
        if ledger and not getattr(args, "kill_test", False):
            v02_protocol.reserve_campaign_vm(
                ledger,
                campaign_id=cid,
                vm_run_id=args.run_id,
                attempt=label,
                hours=hours,
                vm_cap_usd=getattr(args, "vm_cap_usd", v02_protocol.DEFAULT_VM_CAP_USD),
                campaign_cap_usd=getattr(args, "campaign_cap_usd", CAMPAIGN_HARD_CAP),
            )
            reserved_in_ledger = True
        try:
            aws("s3api", "put-object", "--bucket", args.s3_bucket, "--if-none-match", "*",
                "--key", f"runs/{args.run_id}/{label}.reserved", "--metadata", f"hours={hours}")
        except Exception:
            if reserved_in_ledger:
                v02_protocol.release_campaign_vm(ledger, campaign_id=cid, vm_run_id=args.run_id, attempt=label)
            raise
        launch(request, args.kill_test, hours=hours)
        wait_for_cleanup(project, pair_tag=pair_tag)
        if args.kill_test:
            print("Guest shutdown terminated VM and removed tagged volumes.")
            return
        keys = objects(args)
        if not any(f"/{label}/complete.done" in k for k in keys):
            raise RuntimeError("incomplete campaign, inspect uploaded rows before --resume")
        if rerun or not any(k.endswith("/noisy.done") for k in keys):
            return
        args.resume = True


def main():
    p = argparse.ArgumentParser()
    for name in ("dry-run", "print-iam-policy", "kill-test", "check-leftovers", "resume"):
        p.add_argument("--"+name, action="store_true")
    p.add_argument("--run-id", default="smoke-001")
    p.add_argument("--transport", choices=("s3", "ssh"), default="s3")
    p.add_argument("--instance-type", choices=HOSTS, default=None,
                   help="EC2 instance type (default c8a.2xlarge for v0.2, m8a.2xlarge for v0.1)")
    p.add_argument("--project-tag", default=PROJECT)
    p.add_argument("--key-name")
    p.add_argument("--ssh-key", type=lambda key: Path(key).expanduser())
    p.add_argument("--aws-profile", help="local AWS CLI profile")
    p.add_argument("--out-dir", type=Path, help="SSH result directory (default work/RUN_ID)")
    p.add_argument("--ngspice-only-preflight", action="store_true")
    p.add_argument("--preflight-refs", action="store_true",
                   help="also check both ngspice references during preflight")
    p.add_argument("--hours", type=int, help="watchdog hours (1–24, default 2 for v0.1 preflight, "
                   "4 for v0.2 preflight or --preflight-refs, 12 for SSH, 6 for S3)")
    p.add_argument("--s3-bucket")
    for name in ("ami", "subnet", "security-group", "profile", "repo"):
        p.add_argument("--"+name, default="REQUIRED-"+name)
    p.add_argument("--max-budget-usd", type=float, default=25.0)
    p.add_argument("--manifest", default="manifest.json",
                   help="repo-relative manifest JSON path (default manifest.json)")
    p.add_argument("--manifest-tag", default=None, help="override manifest freeze tag for git clone checkout")
    p.add_argument("--pair-tag", default=None, help="optional per-pair EC2 tag for parallel Pair-VM isolation")
    p.add_argument("--campaign-ledger", type=Path, default=Path("work/campaign-ledger.json"),
                   help="atomic cross-run_id campaign reservation ledger JSON (required for scored launches)")
    p.add_argument("--campaign-id", default=None, help="campaign identifier in --campaign-ledger")
    p.add_argument("--protocol", choices=("v0.1", "v0.2"), default="v0.1",
                   help="benchmark protocol epoch (v0.2 runs zero-trust per-engine containers on host)")
    p.add_argument("--engines", nargs="*", default=["ngspice-47", "zams"],
                   help="engine adapters to build and run on EC2 host when --protocol v0.2")
    p.add_argument("--ref-only", action="store_true",
                   help="Shared Reference VM mode for --protocol v0.2 (exports ref_state.json.gz)")
    p.add_argument("--ref-state", type=Path, default=None,
                   help="local ref_state.json(.gz) to copy to SSH Pair VM for --protocol v0.2")
    p.add_argument("--slots-json", type=Path, default=None,
                   help="frozen slots_by_engine JSON file (K=1..4) to verify & forward for --protocol v0.2")
    p.add_argument("--vm-cap-usd", type=float, default=v02_protocol.DEFAULT_VM_CAP_USD)
    p.add_argument("--campaign-cap-usd", type=float, default=CAMPAIGN_HARD_CAP)
    args = p.parse_args()
    if args.instance_type is None:
        args.instance_type = "c8a.2xlarge" if args.protocol == "v0.2" else INSTANCE
    try:
        if args.preflight_refs and not args.ngspice_only_preflight:
            p.error("--preflight-refs requires --ngspice-only-preflight")
        if args.ngspice_only_preflight and args.transport != "ssh":
            p.error("--ngspice-only-preflight requires --transport ssh")
        args.hours = watchdog_hours(args)
        check_budget(args.max_budget_usd, hours=args.hours)
        reserved = reservation_cents(args.hours) / 100
        if not re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", args.run_id):
            p.error("unsafe run ID")
        if not re.fullmatch(r"[a-zA-Z0-9_.-]{1,256}", args.project_tag):
            p.error("unsafe project tag")
        if args.aws_profile and not args.dry_run:
            os.environ["AWS_PROFILE"] = args.aws_profile
        if args.check_leftovers:
            print("dry-run" if args.dry_run else leftovers(args.project_tag))
            return
        if args.transport == "ssh":
            if not args.key_name or not args.ssh_key:
                p.error("SSH requires --key-name and --ssh-key")
            if args.resume or args.kill_test or args.print_iam_policy:
                p.error("--resume, --kill-test and --print-iam-policy require S3")
            args.out_dir = args.out_dir or Path("work")/args.run_id
            if args.dry_run:
                print(json.dumps(launch_request(args, user_data(args, "vm-1")), indent=2))
                print("Wait for SSH, scp local build inputs, run on Ubuntu, scp results to",
                      args.out_dir, "and terminate. Reserved USD", reserved)
                print(ssh_script(args))
            else:
                execute(args)
            return
        if not args.s3_bucket:
            p.error("--s3-bucket required")
        policy = iam_policy(args.s3_bucket, args.run_id)
        if args.print_iam_policy:
            print(json.dumps(policy, indent=2))
        elif args.dry_run:
            body = user_data(args, "vm-1")
            request = launch_request(args, body)
            del request["UserData"]
            print(json.dumps(request, indent=2))
            print("Requires verified zero inbound rules. Reserved USD", reserved)
            print(body)
        else:
            execute(args)
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
        p.error(str(exc))


if __name__ == "__main__":
    main()
