# SPDX-License-Identifier: Apache-2.0
"""osb/3 uniform gcc-14 / pinned-Rust container builder and component provenance tree extractor."""
from __future__ import annotations

import hashlib
import subprocess
from pathlib import Path
from typing import Any

from .schema import require, sha256_canonical, validate_adapter_config

UNIFORM_C_COMPILER = "gcc-14"
UNIFORM_CXX_COMPILER = "g++-14"
UNIFORM_RUST_VERSION = "1.101.0"
UNIFORM_BASE_IMAGE = "ubuntu:24.04@sha256:2cdbdced2e493da98397988c0b9d4da21e8d4e4294a9bda51ee17d2df95e246a"


def file_sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def compute_engine_build_id(adapter_dir: Path, adapter_cfg: dict[str, Any]) -> dict[str, Any]:
    """Build full component provenance tree & content-addressed engine_build_id."""
    validate_adapter_config(adapter_cfg)
    df_path = adapter_dir / "Dockerfile"
    run_path = adapter_dir / "run"
    require(df_path.is_file(), f"missing Dockerfile in {adapter_dir}")
    require(run_path.is_file(), f"missing adapter run script in {adapter_dir}")

    df_text = df_path.read_text(encoding="utf-8")
    require(UNIFORM_BASE_IMAGE in df_text,
            f"{df_path}: must pin uniform base image {UNIFORM_BASE_IMAGE}")
    require("-ffast-math" not in df_text and "-Ofast" not in df_text,
            f"{df_path}: -ffast-math / -Ofast are strictly forbidden")

    tree = {
        "engine_id": adapter_cfg["engine_id"],
        "spdx_license": adapter_cfg["spdx_license"],
        "build_mode": adapter_cfg["build_mode"],
        "pinned_commit": adapter_cfg["pinned_commit"],
        "base_image": UNIFORM_BASE_IMAGE,
        "uniform_toolchains": {
            "c": UNIFORM_C_COMPILER,
            "cxx": UNIFORM_CXX_COMPILER,
            "rust": UNIFORM_RUST_VERSION,
        },
        "dockerfile_sha256": file_sha256(df_path),
        "adapter_run_sha256": file_sha256(run_path),
        "profiles": adapter_cfg["profiles"],
    }
    tree["engine_build_id"] = sha256_canonical(tree)
    return tree


def build_engine_image(
    adapter_dir: Path,
    adapter_cfg: dict[str, Any],
    *,
    runtime: str = "docker",
    no_cache: bool = False,
) -> dict[str, Any]:
    """Build pinned container image natively on the host and capture image digest + provenance."""
    prov = compute_engine_build_id(adapter_dir, adapter_cfg)
    tag = f"osb3-{adapter_cfg['engine_id']}:{prov['engine_build_id'][:12]}"
    cmd = [runtime, "build", "-t", tag]
    if no_cache:
        cmd.append("--no-cache")
    cmd.append(str(adapter_dir))
    proc = subprocess.run(cmd, capture_output=True, text=True)
    if proc.returncode != 0:
        # Classify honest BUILD_OOM vs BUILD_FAIL (no cross-VM FALLBACK_BUILD hacks)
        out = (proc.stderr + "\n" + proc.stdout)[-1200:]
        status = "BUILD_OOM" if ("killed" in out.lower() or "137" in out) else "BUILD_FAIL"
        return {"status": status, "image_tag": tag, "provenance": prov, "error": out}
    insp = subprocess.run(
        [runtime, "image", "inspect", "--format", "{{.Id}}", tag],
        capture_output=True, text=True, check=True,
    )
    prov["image_id"] = insp.stdout.strip()
    return {"status": "BUILT", "image_tag": tag, "provenance": prov}
