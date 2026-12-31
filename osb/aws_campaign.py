# SPDX-License-Identifier: Apache-2.0
"""osb/3 AWS m8a.2xlarge campaign launcher & budget guard ($38 planned / $48 hard cap)."""
from __future__ import annotations

import json
import shlex
import subprocess
from pathlib import Path
from typing import Any

from .schema import require

M8A_INSTANCE_TYPE = "m8a.2xlarge"
M8A_HOURLY_USD = 0.47  # ap-northeast-1 conservative upper bound for m8a.2xlarge on-demand
PLANNED_CAP_CENTS = 3800
HARD_CAP_CENTS = 4800
MAX_WATCHDOG_HOURS = 8


def check_m8a_budget(ledger_path: Path, *, hours: int, is_retry: bool = False) -> dict[str, int]:
    """Fail closed if launching another m8a.2xlarge VM would exceed $38 planned / $48 hard cap."""
    require(1 <= hours <= MAX_WATCHDOG_HOURS, f"VM watchdog hours must be in [1, {MAX_WATCHDOG_HOURS}], got {hours}")
    est_cents = int(round(hours * M8A_HOURLY_USD * 100))
    prior = 0
    if ledger_path.is_file():
        data = json.loads(ledger_path.read_text(encoding="utf-8"))
        prior = sum(int(e.get("reserved_cents", 0)) for e in data.get("entries", []))
    cap = HARD_CAP_CENTS if is_retry else PLANNED_CAP_CENTS
    require(prior + est_cents <= cap,
            f"m8a budget cap exceeded: prior={prior}c + new={est_cents}c > cap={cap}c (retry={is_retry})")
    return {"prior_cents": prior, "new_cents": est_cents, "total_cents": prior + est_cents, "cap_cents": cap}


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
) -> str:
    """Emit hardened Ubuntu 24.04 m8a.2xlarge guest script (24G cgroup, SwapTotal==0, 6G tmpfs)."""
    require(mode in ("ref", "pair"), f"invalid mode: {mode}")
    require(1 <= hours <= MAX_WATCHDOG_HOURS, "invalid hours")
    cmd_parts = [
        "python3", "-u", "-m", "osb.v03_exec",
        "--mode", mode,
        "--manifest", manifest_rel,
        "--inputs-dir", "/work/inputs",
        "--out-dir", "/work/out",
        "--campaign-id", campaign_id,
        "--vm-id", vm_id,
        "--runtime", "docker",
        "--exec-wrapper", "/usr/local/bin/osb-exec",
    ]
    if mode == "pair":
        require(bool(engine), "pair mode requires engine")
        cmd_parts.extend(["--engine", str(engine), "--ref-state", "/home/ubuntu/ref_state_v03.json.gz"])
    exec_line = " ".join(shlex.quote(x) for x in cmd_parts)

    return f"""#!/usr/bin/env bash
set -Eeuo pipefail
# Watchdog auto-poweroff after {hours}h
(sleep $(( {hours} * 3600 )) && sudo poweroff) &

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

# Build static host osb-exec wrapper
gcc-14 -O2 -static -Wall -Wextra -Werror osb_exec.c -o /tmp/osb-exec
sudo install -m 0755 /tmp/osb-exec /usr/local/bin/osb-exec

sudo {exec_line}
sudo chown -R ubuntu:ubuntu /work/out
echo "OSB3_GUEST_DONE"
"""
