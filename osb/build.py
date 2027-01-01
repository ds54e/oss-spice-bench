# SPDX-License-Identifier: Apache-2.0
"""osb/3 uniform gcc-14 / pinned-Rust container builder and component provenance tree extractor."""
from __future__ import annotations

import hashlib
import re
import subprocess
import tomllib
from pathlib import Path
from typing import Any

from .schema import require, sha256_canonical, validate_adapter_config

UNIFORM_C_COMPILER = "gcc-14"
UNIFORM_CXX_COMPILER = "g++-14"
UNIFORM_RUST_VERSION = "1.101.0"
UNIFORM_BASE_IMAGE = "ubuntu:24.04@sha256:2cdbdced2e493da98397988c0b9d4da21e8d4e4294a9bda51ee17d2df95e246a"


def file_sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _strip_dockerfile_comments(df_text: str) -> str:
    return "\n".join(
        ln for ln in df_text.splitlines()
        if ln.strip() and not ln.lstrip().startswith("#")
    )


def validate_model_licenses(adapter_dir: Path, engine_id: str) -> list[dict[str, Any]]:
    """Fail-closed validation of simulators/<engine>/MODEL_LICENSES.toml."""
    if engine_id == "_canary":
        return []
    lic_path = adapter_dir / "MODEL_LICENSES.toml"
    require(lic_path.is_file(), f"{adapter_dir}: missing MODEL_LICENSES.toml")
    data = tomllib.loads(lic_path.read_text(encoding="utf-8"))
    models = data.get("models")
    require(isinstance(models, list) and len(models) > 0,
            f"{adapter_dir}: MODEL_LICENSES.toml has zero [[models]] entries")
    for m in models:
        require(isinstance(m, dict), f"{adapter_dir}: invalid [[models]] entry")
        require(
            m.get("may_run") is True and m.get("may_redistribute") is True and m.get("may_publish") is True,
            f"{adapter_dir}: model {m.get('name')!r} disallowed "
            f"(may_run={m.get('may_run')}, may_redistribute={m.get('may_redistribute')}, may_publish={m.get('may_publish')})",
        )
    return models


def compute_engine_build_id(adapter_dir: Path, adapter_cfg: dict[str, Any]) -> dict[str, Any]:
    """Build full component provenance tree & content-addressed engine_build_id."""
    validate_adapter_config(adapter_cfg)
    df_path = adapter_dir / "Dockerfile"
    run_path = adapter_dir / "run"
    require(df_path.is_file(), f"missing Dockerfile in {adapter_dir}")
    require(run_path.is_file(), f"missing adapter run script in {adapter_dir}")
    validate_model_licenses(adapter_dir, adapter_cfg["engine_id"])

    df_text = df_path.read_text(encoding="utf-8")
    active_df = _strip_dockerfile_comments(df_text)
    require(UNIFORM_BASE_IMAGE in active_df,
            f"{df_path}: must pin uniform base image {UNIFORM_BASE_IMAGE}")
    require("-ffast-math" not in active_df and "-Ofast" not in active_df,
            f"{df_path}: -ffast-math / -Ofast are strictly forbidden")
    require(bool(re.search(r"\bgcc-14\b", active_df)),
            f"{df_path}: must explicitly install/use uniform gcc-14 in non-comment Dockerfile instructions")

    lic_path = adapter_dir / "MODEL_LICENSES.toml"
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
        "model_licenses_sha256": file_sha256(lic_path) if lic_path.is_file() else None,
        "profiles": adapter_cfg["profiles"],
    }
    tree["engine_build_id"] = sha256_canonical(tree)
    return tree


def _probe_container_toolchains(runtime: str, tag: str) -> dict[str, str | None]:
    """Best-effort inspect actual installed compiler versions inside built container."""
    probe_cmd = (
        "echo GCC=$(gcc-14 --version 2>/dev/null | head -n1 || true); "
        "echo GXX=$(g++-14 --version 2>/dev/null | head -n1 || true); "
        "echo RUSTC=$(rustc --version 2>/dev/null | head -n1 || true)"
    )
    try:
        proc = subprocess.run(
            [runtime, "run", "--rm", "--network=none", "--entrypoint", "/bin/sh", tag, "-c", probe_cmd],
            capture_output=True, text=True, timeout=30,
        )
        out: dict[str, str | None] = {"gcc_14": None, "gxx_14": None, "rustc": None}
        if proc.returncode == 0:
            for ln in proc.stdout.splitlines():
                if ln.startswith("GCC=") and ln[4:].strip():
                    out["gcc_14"] = ln[4:].strip()
                elif ln.startswith("GXX=") and ln[4:].strip():
                    out["gxx_14"] = ln[4:].strip()
                elif ln.startswith("RUSTC=") and ln[6:].strip():
                    out["rustc"] = ln[6:].strip()
        return out
    except Exception:
        return {"gcc_14": None, "gxx_14": None, "rustc": None}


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
        out = (proc.stderr + "\n" + proc.stdout)[-1200:]
        status = "BUILD_OOM" if ("killed" in out.lower() or "137" in out) else "BUILD_FAIL"
        return {"status": status, "image_tag": tag, "provenance": prov, "error": out}
    insp = subprocess.run(
        [runtime, "image", "inspect", "--format", "{{.Id}}", tag],
        capture_output=True, text=True, check=True,
    )
    prov["image_id"] = insp.stdout.strip()
    prov["compiler_probe"] = _probe_container_toolchains(runtime, tag)
    return {"status": "BUILT", "image_tag": tag, "provenance": prov}
