# SPDX-License-Identifier: Apache-2.0
"""osb/3 AWS m8a.2xlarge campaign launcher & budget guard ($38 planned / $48 hard cap)."""
from __future__ import annotations

import json
import shlex
from pathlib import Path
from typing import Any

from .schema import require

M8A_INSTANCE_TYPE = "m8a.2xlarge"
# Conservative ap-northeast-1 on-demand rate (~$0.58/h) + fixed EBS gp3 + IPv4 overhead per VM ($1.25)
M8A_HOURLY_USD = 0.58
FIXED_VM_OVERHEAD_CENTS = 125
PLANNED_CAP_CENTS = 3800
HARD_CAP_CENTS = 4800
MAX_WATCHDOG_HOURS = 8
WATCHDOG_GRACE_MIN = 15


def check_m8a_budget(ledger_path: Path, *, hours: int, is_retry: bool = False) -> dict[str, int]:
    """Fail closed if launching another m8a.2xlarge VM would exceed $38 planned / $48 hard cap."""
    require(1 <= hours <= MAX_WATCHDOG_HOURS, f"VM watchdog hours must be in [1, {MAX_WATCHDOG_HOURS}], got {hours}")
    est_cents = int(round(hours * M8A_HOURLY_USD * 100)) + FIXED_VM_OVERHEAD_CENTS
    prior = 0
    if ledger_path.is_file():
        data = json.loads(ledger_path.read_text(encoding="utf-8"))
        prior = sum(int(e.get("reserved_cents", 0)) for e in data.get("entries", []))
    cap = HARD_CAP_CENTS if is_retry else PLANNED_CAP_CENTS
    require(prior + est_cents <= cap,
            f"m8a budget cap exceeded: prior={prior}c + new={est_cents}c > cap={cap}c (retry={is_retry})")
    return {"prior_cents": prior, "new_cents": est_cents, "total_cents": prior + est_cents, "cap_cents": cap}


def build_m8a_userdata_watchdog(*, hours: int) -> str:
    """Single hardware-level EC2 cloud-init watchdog active BEFORE SSH connects.

    Fires at hours*60 + 15 min so host SSH timeout (hours*3600s) has a clean 15-minute
    recovery window for best-effort scp + explicit terminate-instances.
    """
    require(1 <= hours <= MAX_WATCHDOG_HOURS, "invalid hours")
    mins = hours * 60 + WATCHDOG_GRACE_MIN
    return f"#!/usr/bin/env bash\nset -e\nshutdown -h +{mins}\n"


def build_m8a_guest_script(
    *,
    mode: str,
    manifest_rel: str,
    campaign_id: str,
    vm_id: str,
    engine: str | None = None,
    hours: int = 4,
    repo_url: str = "https://github.com/ds54e/oss-spice-bench",
    git_ref: str = "manifest-freeze-v0.3",
    expected_commit: str | None = None,
) -> str:
    """Emit hardened Ubuntu 24.04 m8a.2xlarge guest script (24G cgroup, SwapTotal==0, 6G tmpfs, calib, osb-exec).

    Note: NO background sleep watchdog here (handled cleanly by EC2 --user-data so SSH exits immediately!).
    """
    require(mode in ("ref", "pair"), f"invalid mode: {mode}")
    require(1 <= hours <= MAX_WATCHDOG_HOURS, "invalid hours")
    cmd_parts = [
        "python3", "-u", "-m", "osb.v03_exec",
        "--mode", mode,
        "--manifest", manifest_rel,
        "--inputs-dir", "/work/inputs",
        "--out-dir", "/work/out",
        "--work-parent", "/work/tmpfs",
        "--campaign-id", campaign_id,
        "--vm-id", vm_id,
        "--runtime", "docker",
        "--exec-wrapper", "/usr/local/bin/osb-exec",
    ]
    if mode == "pair":
        require(bool(engine), "pair mode requires engine")
        cmd_parts.extend(["--engine", str(engine), "--ref-state", "/home/ubuntu/ref_state_v03.json.gz"])
    exec_line = " ".join(shlex.quote(x) for x in cmd_parts)

    commit_check = ""
    if expected_commit:
        commit_check = (
            f'test "$(git rev-parse HEAD)" = {shlex.quote(expected_commit)} '
            f'|| {{ echo "GIT_PIN_MISMATCH: $(git rev-parse HEAD)"; exit 1; }}\n'
        )

    return f"""#!/usr/bin/env bash
set -Eeuo pipefail

# Enforce SwapTotal == 0 on m8a.2xlarge
sudo swapoff -a || true
awk '/^SwapTotal:/ {{ if ($2 != 0) exit 1 }}' /proc/meminfo

# Prepare 6 GiB tmpfs scratch + Docker + gcc-14/zstd
sudo apt-get update -qq
sudo DEBIAN_FRONTEND=noninteractive apt-get install -y -qq docker.io git python3 zstd gcc-14
sudo mkdir -p /work/inputs /work/out /work/tmpfs
sudo mount -t tmpfs -o size=6G tmpfs /work/tmpfs
sudo chown -R ubuntu:ubuntu /work

cd /home/ubuntu
rm -rf repo
git clone --depth=1 --branch {shlex.quote(git_ref)} {shlex.quote(repo_url)} repo
cd repo
{commit_check}
# Build static host osb-exec wrapper and full-DRAM calib probe
gcc-14 -O2 -static -Wall -Wextra -Werror osb_exec.c -o /tmp/osb-exec
sudo install -m 0755 /tmp/osb-exec /usr/local/bin/osb-exec
gcc-14 -O3 -g0 -march=native calib.c -o /tmp/calib -lm
sudo install -m 0755 /tmp/calib /usr/local/bin/calib

sudo env PYTHONPATH=/home/ubuntu/repo {exec_line}
sudo chown -R ubuntu:ubuntu /work/out
echo "OSB3_GUEST_DONE"
"""
