#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
# Fail-closed local & CI pre-AWS verification gate for oss-spice-bench.
set -Eeuo pipefail

CI_MODE=0
ALLOW_DIRTY=0
for arg in "$@"; do
  case "$arg" in
    --ci) CI_MODE=1; ALLOW_DIRTY=1 ;;
    --allow-dirty) ALLOW_DIRTY=1 ;;
    *) echo "Usage: $0 [--ci] [--allow-dirty]" >&2; exit 2 ;;
  esac
done

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

echo "=== 1. Git Tree & VERSION Check ==="
VER="$(tr -d '\r\n' < VERSION)"
[[ "$VER" =~ ^[0-9]+\.[0-9]+\.[0-9]+(-[a-z0-9.]+)?$ ]] || { echo "INVALID VERSION: $VER" >&2; exit 1; }
if [ "$ALLOW_DIRTY" -eq 0 ]; then
  if [ -n "$(git status --porcelain)" ]; then
    echo "ERROR: dirty working tree; commit changes before running pre-AWS gate." >&2
    git status --short >&2
    exit 1
  fi
fi
HEAD_SHA="$(git rev-parse --verify HEAD)"
[[ "$HEAD_SHA" =~ ^[0-9a-f]{40}$ ]] || { echo "INVALID HEAD SHA: $HEAD_SHA" >&2; exit 1; }
echo "VERSION=$VER HEAD=$HEAD_SHA"

echo "=== 2. Compile C Helpers (osb_exec.c & calib.c) ==="
TMPBIN="$(mktemp -d /tmp/osb_gate_bin.XXXXXX)"
trap 'rm -rf "${TMPBIN:?}"' EXIT
CC_BIN="$(command -v gcc-14 || command -v gcc)"
"$CC_BIN" -O2 -Wall -Wextra -Werror osb_exec.c -o "$TMPBIN/osb-exec"
"$CC_BIN" -O3 -Wall -Wextra -Werror calib.c -o "$TMPBIN/calib" -lm
echo "C_HELPERS_OK ($CC_BIN)"

echo "=== 3. Sealed Historical & Published Checksums ==="
for cs in results/v*/CHECKSUMS.sha256; do
  dir="$(dirname "$cs")"
  (cd "$dir" && sha256sum -c --quiet CHECKSUMS.sha256)
  echo "CHECKSUMS_OK: $cs"
done

echo "=== 4. Zero Stale Legacy References in Active Code ==="
if grep -rnE 'test_osb3|v04-run-vm|v04-merge|v04-replay|v04-audit|v04-plan|manifest-freeze' osb/ simulators/ scripts/ .github/ 2>/dev/null | grep -v 'scripts/pre_aws_gate.sh'; then
  echo "ERROR: stale legacy references found!" >&2
  exit 1
fi
echo "LEGACY_REF_SCAN_OK"

echo "=== 5. Full Python Unit, Suite, Provenance & Guest-Script Syntax Suite ==="
python3 -m unittest discover -s tests -v

echo "=== 6. AWS Guest Script Syntax Verification (All Active Suites) ==="
python3 - <<PY
import json, subprocess
from pathlib import Path
from osb.campaign import build_osb4_aws_vm_guest_script

sha = "${HEAD_SHA}"
for suite_dir in ("suites/ihp-core-v0.4", "suites/sky130-large-v0.4", "suites/ihp-large-v0.5", "suites/sky130-large-v0.5"):
    plan = json.loads((Path(suite_dir) / "vm_plan.json").read_text(encoding="utf-8"))
    for job in plan["jobs"]:
        script = build_osb4_aws_vm_guest_script(
            campaign_id=plan["campaign_id"],
            suite_id=plan["suite_id"],
            manifest_rel=f"{suite_dir}/manifest.json",
            vm_id=job["vm_id"],
            track=job["track"],
            phase_role=job["phase_role"],
            engines=job["engines"],
            decks=job["decks"],
            expected_commit=sha,
            mandatory_self_conv_decks=job["mandatory_self_conv_decks"],
            has_prior_ref_waveforms=(job["phase_role"] != "ALL_PHASES_INTERLEAVED" and job["phase_role"] != "PHASE_A_REFERENCE"),
            cache_mode="s3-rw" if "v0.5" in suite_dir else "local",
            s3_cache_bucket="osb4-image-cache-example" if "v0.5" in suite_dir else None,
            has_s3_hmac_keyring=("v0.5" in suite_dir),
        )
        subprocess.run(["bash", "-n"], input=script, text=True, check=True)
    print(f"GUEST_SCRIPTS_OK: {suite_dir} ({len(plan['jobs'])} VMs)")
PY

echo "PRE_AWS_GATE_OK: version=$VER sha=$HEAD_SHA ci=$CI_MODE"
