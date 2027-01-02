# SPDX-License-Identifier: Apache-2.0
"""Unified osb/4 Guest VM Runner (works identically locally on worker hosts and on AWS m8a.2xlarge).

Connects frozen osb/4 manifests (`suites/{sky130-large-v0.4,ihp-core-v0.4}/manifest.json`) to:
  - Fail-closed deck fetching + SHA-256 verification + live canonical Zero-All static audit
  - Reproducible PDK & native OSDI 0.4 staging (SKY130A Ciel archives / IHP-Open-PDK + OpenVAF-Reloaded)
    with versioned atomic completion markers, archive cleanup, and EBS/tmpfs separation
  - Container image resolution / build (Docker or Podman)
  - Uniform High-Z Charge-Hold Canary pre-flight gate (`t_end >= 99 ns`, `|v0 - 1| <= 10 mV`, `droop <= 3 mV`)
  - Core interleaved (`run_osb4_vm_job`) and Large split-phase (`run_osb4_large_phase_vm`) execution
    with atomic `prior_ref_waveforms.json` export & SHA-256 round-trip verification for Phase A -> A2/B/C.
"""
from __future__ import annotations

import ctypes
import hashlib
import math
import os
import shutil
import subprocess
import tarfile
import tomllib
import urllib.request
from pathlib import Path
from typing import Any

from .aws import ALLOWED_PHASE_ROLES, CORE_RUN_CAP_S, LARGE_RUN_CAP_S, assert_osb4_suite_allowed
from .large_split import compute_waveforms_sha256, run_osb4_large_phase_vm
from .raw import read_plots
from .schema import canonical_json, require, strict_json_loads
from .static_audit import audit_spice_deck
from .vm_driver import (
    make_container_exec_fn,
    make_raw_waveform_compare_fn,
    run_host_calib_probe_v3,
    run_osb4_vm_job,
)

HIGHZ_CANARY_SPICE = (
    "* osb/4 Uniform High-Z Charge-Hold Canary (droop <= 3 mV)\n"
    "C1 n1 0 1p ic=1.0\n"
    ".save v(n1)\n"
    ".tran 1n 100n 0 1n uic\n"
    ".end\n"
)
HIGHZ_CANARY_MAX_DROOP_V = 0.003
HIGHZ_CANARY_MIN_STOP_S = 99e-9
HIGHZ_CANARY_MAX_T_INIT_S = 1e-9
HIGHZ_CANARY_INIT_MIN_V = 0.990
HIGHZ_CANARY_INIT_MAX_V = 1.010
HIGHZ_CANARY_HOLD_MIN_V = 0.997
HIGHZ_CANARY_HOLD_MAX_V = 1.003
LARGE_ONLY_PHASE_ROLES = frozenset({
    "PHASE_A_REFERENCE",
    "PHASE_A2_SELFCONV",
    "PHASE_B_DEFAULT",
    "PHASE_C_TIMED_EXCLUSIVE",
})
LARGE_FOLLOWUP_PHASE_ROLES = frozenset({
    "PHASE_A2_SELFCONV",
    "PHASE_B_DEFAULT",
    "PHASE_C_TIMED_EXCLUSIVE",
})
OSDI_ENGINES = frozenset({"ngspice-47", "ngspice-aug", "electronsim", "zams"})


def _resolve_subckt_audit_probe_nodes(deck: dict[str, Any]) -> list[str]:
    """Map top-level stimulus probe_nodes through Xdut positional pins to subckt port names for asset audit."""
    raw_probes = [str(p) for p in (deck.get("probe_nodes") or [])]
    ports = [str(p) for p in (deck.get("ports") or [])]
    if not raw_probes or not ports:
        return raw_probes
    port_lset = {p.lower() for p in ports}
    if all(p.lower() in port_lset for p in raw_probes):
        return raw_probes
    xdut_pins: list[str] = []
    for raw in str(deck.get("stimulus") or "").splitlines():
        s = raw.strip()
        if not s or s.startswith("*") or s.startswith("."):
            continue
        toks = s.split()
        if toks and toks[0].lower() == "xdut":
            xdut_pins = toks[1:-1]
            break
    if len(xdut_pins) != len(ports):
        return raw_probes
    mapped: list[str] = []
    for pr in raw_probes:
        pl = pr.lower()
        if pl in port_lset:
            mapped.append(pr)
        else:
            matches = [port for port, pin in zip(ports, xdut_pins) if pin.lower() == pl]
            mapped.extend(matches if matches else [pr])
    return mapped


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _atomic_write_bytes(path: Path, data: bytes) -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    try:
        tmp.write_bytes(data)
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)
    return hashlib.sha256(data).hexdigest()


def _extract_setting_from_flags(flags: list[str]) -> str:
    if not flags:
        return "default"
    for i, tok in enumerate(flags):
        if tok == "--setting" and i + 1 < len(flags):
            return str(flags[i + 1])
    return "default"


def load_adapter_settings(repo_root: Path, roster: list[str], track: str) -> dict[str, dict[str, str]]:
    """Load exact per-phase `--setting` strings from `simulators/<eng>/adapter.toml`."""
    rec_key = "large_recommended" if track.strip().lower() == "large" else "core_recommended"
    out: dict[str, dict[str, str]] = {}
    for eid in roster:
        cfg_path = repo_root / "simulators" / eid / "adapter.toml"
        require(cfg_path.is_file(), f"missing adapter.toml for {eid}: {cfg_path}")
        cfg = tomllib.loads(cfg_path.read_text(encoding="utf-8"))
        profs = cfg.get("profiles", {})
        require("reference" in profs, f"adapter {eid} missing [profiles.reference]")
        require(rec_key in profs, f"adapter {eid} missing [profiles.{rec_key}]")
        ref_set = _extract_setting_from_flags(profs["reference"].get("flags", []))
        def_set = _extract_setting_from_flags(profs.get("default", {}).get("flags", []))
        rec_set = _extract_setting_from_flags(profs[rec_key].get("flags", []))
        out[eid] = {
            "REFERENCE": ref_set,
            "SELF_CONV_TMAX2": ref_set,
            "DEFAULT": def_set,
            "RECOMMENDED": rec_set,
        }
    return out


def parse_raw_to_waveform(raw_path: Path) -> dict[str, list[float]] | None:
    """Parse SPICE3 binary/ascii raw file into normalized lowercase waveform dict via `osb.raw.read_plots`.

    Enforces real-valued finite samples (rejecting non-zero imaginary parts), equal vector lengths,
    and monotonically non-decreasing `time` axis.
    """
    plots = list(read_plots(raw_path))
    if not plots:
        return None
    plot = next((p for p in plots if any(str(k).strip().lower() == "time" for k in p)), plots[-1])
    out: dict[str, list[float]] = {}
    for k, vals in plot.items():
        kl = str(k).strip().lower()
        floats: list[float] = []
        for v in vals:
            if isinstance(v, complex):
                if not math.isfinite(v.real) or not math.isfinite(v.imag):
                    raise ValueError(f"non-finite complex sample in vector {k!r}")
                if v.imag != 0.0:
                    raise ValueError(f"complex sample with non-zero imaginary part in vector {k!r}: {v!r}")
                fv = float(v.real)
            else:
                fv = float(v)
                if not math.isfinite(fv):
                    raise ValueError(f"non-finite sample in vector {k!r}")
            floats.append(fv)
        out[kl] = floats
        if kl.startswith("v(") and kl.endswith(")"):
            out[kl[2:-1]] = floats

    time_vec = out.get("time")
    if time_vec is None or len(time_vec) < 2:
        return None
    if time_vec[0] < 0.0:
        raise ValueError(f"negative start time in waveform: {time_vec[0]!r}")
    n_pts = len(time_vec)
    for idx in range(1, n_pts):
        if time_vec[idx] < time_vec[idx - 1]:
            raise ValueError(f"non-monotonic time vector at index {idx}: {time_vec[idx]} < {time_vec[idx - 1]}")
    for k, vec in out.items():
        if len(vec) != n_pts:
            raise ValueError(f"vector {k!r} length {len(vec)} != time length {n_pts}")
    return out


def resolve_pdk_layout(pdk_id: str, pdk_dir: Path) -> dict[str, str]:
    """Detect container-relative PDK library and Verilog-A roots inside mounted `/pdk`."""
    p = pdk_dir.resolve()
    if pdk_id == "sky130":
        if (p / "sky130A/libs.tech/ngspice/sky130.lib.spice").is_file():
            return {"sky130_lib": "/pdk/sky130A/libs.tech/ngspice/sky130.lib.spice"}
        if (p / "libs.tech/ngspice/sky130.lib.spice").is_file():
            return {"sky130_lib": "/pdk/libs.tech/ngspice/sky130.lib.spice"}
        raise ValueError(f"sky130.lib.spice not found under {p}")
    if pdk_id == "ihp-sg13g2":
        if (p / "ihp-sg13g2/libs.tech/ngspice/models/cornerMOSlv.lib").is_file():
            return {
                "models_root": "/pdk/ihp-sg13g2/libs.tech/ngspice/models",
                "va_root": "/pdk/ihp-sg13g2/libs.tech/verilog-a",
                "host_va_root": str(p / "ihp-sg13g2/libs.tech/verilog-a"),
            }
        if (p / "models/cornerMOSlv.lib").is_file():
            return {
                "models_root": "/pdk/models",
                "va_root": "/pdk/verilog-a",
                "host_va_root": str(p / "verilog-a"),
            }
        raise ValueError(f"cornerMOSlv.lib not found under {p}")
    raise ValueError(f"unsupported pdk_id: {pdk_id!r}")


def render_deck_spice(
    deck: dict[str, Any],
    *,
    pdk_id: str,
    pdk_layout: dict[str, str],
    asset_filename: str = "asset.spice",
    tmax_scale: float = 1.0,
) -> str:
    """Render deterministic standalone SPICE wrapper deck (normal or tmax/2 self-conv)."""
    require(tmax_scale > 0.0 and math.isfinite(tmax_scale), f"bad tmax_scale: {tmax_scale}")
    stop_s = float(deck["stop_s"])
    tmax_s = float(deck["tmax_s"]) * tmax_scale
    probes = [str(p).strip() for p in deck["probe_nodes"] if str(p).strip()]
    require(len(probes) > 0, f"deck {deck['deck_id']} missing probe_nodes")

    lines = [f"* osb/4 deck {deck['deck_id']} (tmax_scale={tmax_scale:g})"]
    if pdk_id == "sky130":
        lines.append(f'.lib "{pdk_layout["sky130_lib"]}" tt')
    elif pdk_id == "ihp-sg13g2":
        mroot = pdk_layout["models_root"]
        for spec in deck.get("pdk_libs", ["cornerMOSlv.lib mos_tt"]):
            parts = str(spec).split()
            require(len(parts) == 2, f"invalid pdk_lib spec: {spec!r}")
            lines.append(f'.lib "{mroot}/{parts[0]}" {parts[1]}')
    else:
        raise ValueError(f"unsupported pdk_id: {pdk_id!r}")

    lines.append(f'.include "{asset_filename}"')
    lines.append(".temp 27")
    lines.append(str(deck["stimulus"]).rstrip())
    save_toks = " ".join(f"v({n})" if not n.lower().startswith("v(") else n for n in probes)
    lines.append(f".save {save_toks}")
    lines.append(f".tran {tmax_s:.12g} {stop_s:.12g} 0 {tmax_s:.12g}")
    lines.append(".end")
    return "\n".join(lines) + "\n"


def build_engine_extra_args(
    *,
    pdk_id: str,
    roster: list[str],
    manifest: dict[str, Any],
    pdk_layout: dict[str, str],
    osdi_dir: Path | None,
) -> dict[str, list[str]]:
    """Compute per-engine adapter CLI flags (`--osdi` / `--hdl`) with fail-closed completeness checks."""
    if pdk_id != "ihp-sg13g2":
        return {}
    extra: dict[str, list[str]] = {}
    need_osdi = [eid for eid in roster if eid in OSDI_ENGINES]
    osdi_modules = [str(m).strip() for m in manifest.get("pdk", {}).get("openvaf_compiler", {}).get("osdi_modules", []) if str(m).strip()]
    if need_osdi:
        require(osdi_dir is not None, f"IHP OSDI engines {need_osdi} require non-null osdi_dir")
        require(len(osdi_modules) > 0, "IHP manifest missing pdk.openvaf_compiler.osdi_modules")
        osdi_flags: list[str] = []
        missing_mods: list[str] = []
        for mod in osdi_modules:
            if (osdi_dir / mod).is_file():
                osdi_flags.extend(["--osdi", f"/osdi/{mod}"])
            else:
                missing_mods.append(mod)
        require(not missing_mods, f"missing required IHP .osdi module(s) under {osdi_dir}: {missing_mods}")
        for eid in need_osdi:
            extra[eid] = list(osdi_flags)

    if "ohmic" in roster:
        va_root = pdk_layout["va_root"]
        host_va_root = Path(pdk_layout["host_va_root"]) if "host_va_root" in pdk_layout else None
        va_sources = [str(rel) for rel in manifest.get("pdk", {}).get("verilog_a_sources", []) if str(rel).strip()]
        require(len(va_sources) > 0, "IHP manifest missing pdk.verilog_a_sources for ohmic")
        hdl_flags: list[str] = []
        for rel_s in va_sources:
            # Skip psp103_nqs.va because psp103.va already registers the psp103va module in Ohmic
            if rel_s.endswith("psp103_nqs.va"):
                continue
            suffix = rel_s.split("verilog-a/", 1)[-1]
            if host_va_root is not None:
                host_va = host_va_root / suffix
                require(host_va.is_file(), f"missing required IHP Verilog-A source for ohmic: {host_va}")
            hdl_flags.extend(["--hdl", f"{va_root}/{suffix}"])
        require(len(hdl_flags) > 0, "ohmic resolved zero --hdl Verilog-A files for IHP")
        extra["ohmic"] = hdl_flags
    return extra


def stage_sky130_pdk(manifest: dict[str, Any], dest_root: Path) -> Path:
    """Reproducibly fetch, SHA-256 verify, and safely extract SKY130A Ciel archives (rejecting traversal/links).

    Uses a versioned atomic completion marker `.osb4_sky130_staged.json` matching all manifest archive SHAs
    and deletes each compressed `.tar.zst` archive immediately after verified extraction.
    """
    archives = list(manifest.get("pdk", {}).get("archives", []))
    require(len(archives) > 0, "sky130 manifest missing pdk.archives")
    expected_marker = {
        "schema_version": "osb4-sky130-stage/1",
        "archives": [
            {"name": str(a["name"]), "sha256": str(a["sha256"]).strip().lower()}
            for a in archives
        ],
    }

    pdk_dir = dest_root / "sky130-pdk"
    marker_path = dest_root / ".osb4_sky130_staged.json"
    lib_marker = pdk_dir / "sky130A" / "libs.tech" / "ngspice" / "sky130.lib.spice"
    if marker_path.is_file() and lib_marker.is_file():
        try:
            if strict_json_loads(marker_path.read_text(encoding="utf-8")) == expected_marker:
                return pdk_dir
        except Exception:
            pass

    marker_path.unlink(missing_ok=True)
    if pdk_dir.exists():
        shutil.rmtree(pdk_dir)
    pdk_dir.mkdir(parents=True, exist_ok=True)
    tmp_dir = dest_root / "sky130-archives"
    tmp_dir.mkdir(parents=True, exist_ok=True)
    pdk_root_resolved = pdk_dir.resolve()
    try:
        for arch in archives:
            name = str(arch["name"])
            require(bool(name) and "/" not in name and ".." not in name, f"unsafe archive name: {name!r}")
            url = str(arch["url"])
            expected_sha = str(arch["sha256"]).strip().lower()
            dest_file = tmp_dir / name
            try:
                if not dest_file.is_file():
                    print(f"[osb4] fetching SKY130 archive {name}...", flush=True)
                    req = urllib.request.Request(url, headers={"User-Agent": "osb4-guest"})
                    with urllib.request.urlopen(req, timeout=300) as resp, dest_file.open("wb") as out_fh:
                        shutil.copyfileobj(resp, out_fh, length=1 << 20)
                got_sha = _sha256_file(dest_file)
                require(got_sha == expected_sha, f"SKY130 archive {name} SHA-256 mismatch: {got_sha} != {expected_sha}")
                print(f"[osb4] extracting verified {name}...", flush=True)
                proc = subprocess.Popen(
                    ["zstd", "-dc", "--", str(dest_file)],
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                )
                assert proc.stdout is not None
                failed = False
                try:
                    with tarfile.open(fileobj=proc.stdout, mode="r|") as tf:
                        for member in tf:
                            if member.issym() or member.islnk() or member.isdev() or member.isfifo():
                                raise ValueError(f"unsafe non-regular entry in {name}: {member.name!r}")
                            rel = Path(member.name)
                            if rel.is_absolute() or ".." in rel.parts:
                                raise ValueError(f"path traversal entry in {name}: {member.name!r}")
                            target = (pdk_dir / rel).resolve()
                            require(
                                target == pdk_root_resolved or pdk_root_resolved in target.parents,
                                f"escape path in {name}: {member.name!r}",
                            )
                            if member.isdir():
                                target.mkdir(parents=True, exist_ok=True)
                            elif member.isfile():
                                target.parent.mkdir(parents=True, exist_ok=True)
                                src_f = tf.extractfile(member)
                                if src_f is not None:
                                    with target.open("wb") as wf:
                                        shutil.copyfileobj(src_f, wf, length=1 << 20)
                    # Drain any trailing tar padding bytes so zstd exits cleanly without SIGPIPE
                    while proc.stdout.read(1 << 16):
                        pass
                except BaseException:
                    failed = True
                    raise
                finally:
                    if failed:
                        try:
                            proc.stdout.close()
                        except Exception:
                            pass
                        try:
                            proc.terminate()
                            proc.wait(timeout=5)
                        except Exception:
                            try:
                                proc.kill()
                                proc.wait(timeout=5)
                            except Exception:
                                pass
                    else:
                        _, stderr_b = proc.communicate(timeout=120)
                        require(
                            proc.returncode == 0,
                            f"zstd -dc failed on {name} (rc={proc.returncode}): {stderr_b.decode(errors='replace')[-200:]}",
                        )
            finally:
                dest_file.unlink(missing_ok=True)
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)

    require(lib_marker.is_file(), f"sky130.lib.spice missing after staging: {lib_marker}")
    _atomic_write_bytes(marker_path, (canonical_json(expected_marker) + "\n").encode("utf-8"))
    return pdk_dir


def build_engine_images_locally(
    repo_root: Path,
    roster: list[str],
    *,
    runtime: str = "docker",
    tag_prefix: str = "osb4",
) -> dict[str, str]:
    """Build native container images from `simulators/<eng>/Dockerfile` and return `{engine_id: image_tag}`."""
    require(runtime in ("docker", "podman"), f"unsupported runtime: {runtime!r}")
    images: dict[str, str] = {}
    for eid in roster:
        ctx_dir = repo_root / "simulators" / eid
        require((ctx_dir / "Dockerfile").is_file(), f"missing Dockerfile for {eid}: {ctx_dir}")
        tag = f"{tag_prefix}-{eid}:native"
        print(f"[osb4] building {runtime} image {tag} from {ctx_dir}...", flush=True)
        subprocess.run([runtime, "build", "--network=host", "-t", tag, str(ctx_dir)], check=True)
        images[eid] = tag
    return images


def stage_ihp_pdk_and_osdi(manifest: dict[str, Any], dest_root: Path) -> tuple[Path, Path]:
    """Reproducibly clone pinned IHP-Open-PDK and compile native OSDI 0.4 modules via pinned OpenVAF-Reloaded.

    Uses a versioned atomic completion marker `.osb4_ihp_staged.json` verifying PDK commit,
    OpenVAF-Reloaded SHA-256, compile flags, Verilog-A sources, and compiled `.osdi` file hashes.
    """
    pdk_cfg = manifest["pdk"]
    ov_cfg = pdk_cfg["openvaf_compiler"]
    commit = str(pdk_cfg["commit"]).strip().lower()
    ov_sha = str(ov_cfg["sha256"]).strip().lower()
    flags = [str(f) for f in ov_cfg.get("compile_flags", ["-D__NGSPICE__"])]
    va_rels = [str(rel) for rel in pdk_cfg["verilog_a_sources"]]
    expected_osdi_mods = [str(m) for m in ov_cfg.get("osdi_modules", [])]

    pdk_dir = dest_root / "ihp-pdk"
    osdi_dir = dest_root / "ihp-osdi"
    marker_path = dest_root / ".osb4_ihp_staged.json"

    if marker_path.is_file() and (pdk_dir / "ihp-sg13g2/libs.tech/ngspice/models/cornerMOSlv.lib").is_file():
        try:
            rec = strict_json_loads(marker_path.read_text(encoding="utf-8"))
            if (
                rec.get("schema_version") == "osb4-ihp-stage/1"
                and rec.get("commit") == commit
                and rec.get("openvaf_sha256") == ov_sha
                and rec.get("compile_flags") == flags
                and rec.get("verilog_a_sources") == va_rels
                and isinstance(rec.get("osdi_sha256"), dict)
                and set(rec["osdi_sha256"].keys()) == set(expected_osdi_mods)
                and all(
                    (osdi_dir / mod).is_file() and _sha256_file(osdi_dir / mod) == digest
                    for mod, digest in rec["osdi_sha256"].items()
                )
            ):
                return pdk_dir, osdi_dir
        except Exception:
            pass

    marker_path.unlink(missing_ok=True)
    for d in (pdk_dir, osdi_dir, dest_root / "openvaf-r"):
        if d.exists():
            shutil.rmtree(d)
    pdk_dir.mkdir(parents=True, exist_ok=True)
    osdi_dir.mkdir(parents=True, exist_ok=True)

    repo_url = str(pdk_cfg["upstream_repo"])
    subprocess.run(["git", "init", "-q", str(pdk_dir)], check=True)
    subprocess.run(["git", "-C", str(pdk_dir), "fetch", "--depth=1", repo_url, commit], check=True)
    subprocess.run(["git", "-C", str(pdk_dir), "checkout", "-q", "FETCH_HEAD"], check=True)
    got = subprocess.check_output(["git", "-C", str(pdk_dir), "rev-parse", "HEAD"], text=True).strip().lower()
    require(got == commit, f"IHP-Open-PDK commit mismatch: {got} != {commit}")

    ov_dir = dest_root / "openvaf-r"
    ov_dir.mkdir(parents=True, exist_ok=True)
    ov_bin = ov_dir / "openvaf-r"
    tgz = ov_dir / "openvaf-r.tar.gz"
    try:
        req = urllib.request.Request(ov_cfg["url"], headers={"User-Agent": "osb4-guest"})
        with urllib.request.urlopen(req, timeout=120) as resp, tgz.open("wb") as out_fh:
            shutil.copyfileobj(resp, out_fh, length=1 << 20)
        got_sha = _sha256_file(tgz)
        require(got_sha == ov_sha, f"OpenVAF-Reloaded SHA mismatch: {got_sha} != {ov_sha}")
        with tarfile.open(tgz, "r:gz") as tf:
            for member in tf.getmembers():
                if member.issym() or member.islnk() or member.isdev() or member.isfifo():
                    raise ValueError(f"unsafe non-regular entry in openvaf-r archive: {member.name!r}")
                rel = Path(member.name)
                if rel.is_absolute() or ".." in rel.parts:
                    raise ValueError(f"path traversal entry in openvaf-r archive: {member.name!r}")
                if member.isfile() and rel.name == "openvaf-r":
                    src = tf.extractfile(member)
                    require(src is not None, "failed extracting openvaf-r")
                    ov_bin.write_bytes(src.read())
                    os.chmod(ov_bin, 0o755)
                    break
        require(ov_bin.is_file(), "openvaf-r binary missing in archive")
    finally:
        tgz.unlink(missing_ok=True)

    for rel in va_rels:
        va = pdk_dir / rel
        require(va.is_file(), f"IHP Verilog-A source missing after clone: {va}")
        out_osdi = osdi_dir / f"{va.stem}.osdi"
        subprocess.run([str(ov_bin), *flags, "-o", str(out_osdi), str(va)], check=True)
        require(out_osdi.is_file(), f"OpenVAF failed to emit {out_osdi}")

    osdi_hashes: dict[str, str] = {}
    for mod in expected_osdi_mods:
        mp = osdi_dir / mod
        require(mp.is_file(), f"expected compiled OSDI module missing: {mp}")
        lib = ctypes.CDLL(str(mp))
        abi_maj = int(ctypes.c_uint32.in_dll(lib, "OSDI_VERSION_MAJOR").value)
        abi_min = int(ctypes.c_uint32.in_dll(lib, "OSDI_VERSION_MINOR").value)
        require(
            (abi_maj, abi_min) == (0, 4),
            f"compiled OSDI module {mod} has unsupported ABI {abi_maj}.{abi_min} (expected 0.4 for equal multi-engine support)",
        )
        osdi_hashes[mod] = _sha256_file(mp)

    marker_obj = {
        "schema_version": "osb4-ihp-stage/1",
        "commit": commit,
        "openvaf_sha256": ov_sha,
        "compile_flags": flags,
        "verilog_a_sources": va_rels,
        "osdi_sha256": osdi_hashes,
    }
    _atomic_write_bytes(marker_path, (canonical_json(marker_obj) + "\n").encode("utf-8"))
    return pdk_dir, osdi_dir


def stage_decks_from_manifest(
    manifest: dict[str, Any],
    work_dir: Path,
    *,
    pdk_layout: dict[str, str],
    deck_ids: list[str] | None = None,
    deck_cache_dir: Path | None = None,
) -> list[dict[str, Any]]:
    """Fetch & SHA-256 verify frozen manifest decks, run canonical Zero-All static audit, and render wrappers."""
    pdk_id = str(manifest["pdk_id"]).strip().lower()
    wanted = set(deck_ids) if deck_ids else None
    staged: list[dict[str, Any]] = []
    for d in manifest["decks"]:
        did = str(d["deck_id"])
        if wanted is not None and did not in wanted:
            continue
        ddir = work_dir / "decks" / did
        ddir.mkdir(parents=True, exist_ok=True)
        asset_p = ddir / "asset.spice"
        if not asset_p.is_file():
            cached = (deck_cache_dir / f"{did}.spice") if deck_cache_dir else None
            if cached is not None and cached.is_file():
                shutil.copyfile(cached, asset_p)
            else:
                req = urllib.request.Request(str(d["raw_url"]), headers={"User-Agent": "osb4-guest"})
                asset_p.write_bytes(urllib.request.urlopen(req, timeout=120).read())
        got_sha = _sha256_file(asset_p)
        require(got_sha == d["deck_sha256"], f"deck {did} SHA-256 mismatch: {got_sha} != {d['deck_sha256']}")

        bench_p = ddir / "bench.sp"
        bench_sc_p = ddir / "bench_tmax2.sp"
        bench_p.write_text(render_deck_spice(d, pdk_id=pdk_id, pdk_layout=pdk_layout, tmax_scale=1.0), encoding="utf-8")
        bench_sc_p.write_text(render_deck_spice(d, pdk_id=pdk_id, pdk_layout=pdk_layout, tmax_scale=0.5), encoding="utf-8")

        # Run live canonical Zero-All static audit so `audit_version` and every schema invariant are fresh & exact
        live_sa = audit_spice_deck(
            asset_p,
            pdk=pdk_id,
            top_subckt=d.get("top_subckt"),
            probe_nodes=_resolve_subckt_audit_probe_nodes(d),
            declared_high_z=bool(d.get("declared_high_z", False)),
            deck_id=did,
        )
        require(
            live_sa["deck_sha256"] == d["deck_sha256"],
            f"live static_audit SHA mismatch on {did}: {live_sa['deck_sha256']} != {d['deck_sha256']}",
        )
        manifest_disp = d.get("static_audit", {}).get("disposition")
        if manifest_disp is not None:
            require(
                live_sa["disposition"] == manifest_disp,
                f"live static_audit disposition {live_sa['disposition']!r} != manifest {manifest_disp!r} on {did}",
            )

        staged.append({
            "deck_id": did,
            "pdk": pdk_id,
            "deck_path": str(asset_p),
            "bench_path": str(bench_p),
            "bench_tmax2_path": str(bench_sc_p),
            "top_subckt": d["top_subckt"],
            "probe_nodes": list(d["probe_nodes"]),
            "stop_s": float(d["stop_s"]),
            "tmax_s": float(d["tmax_s"]),
            "v_gate_abs": float(d.get("v_gate_abs", 0.05)),
            "static_audit": live_sa,
        })
    if wanted is not None:
        got_ids = {s["deck_id"] for s in staged}
        missing = sorted(wanted - got_ids)
        require(not missing, f"requested deck_ids not found in manifest: {missing}")
    require(len(staged) > 0, "zero decks staged from manifest")
    return staged


def evaluate_highz_canary_waveform(
    wf: dict[str, Any],
    *,
    wall_s: float | None = None,
) -> dict[str, Any]:
    """Uniform physical High-Z Charge-Hold Canary evaluator (zero engine-specific exceptions).

    Evaluates strictly positive time samples (`t > 0`) so both SPICE3 UIC conventions
    (first point at `t = 10 ps`) and Xyce (`t = 0, v = 0` pre-UIC placeholder followed by
    `t = 0.5 ns, v = 1.0 V`) are judged identically on `[t_init, t_end]`:
      - Strict monotonicity across ALL samples (`t >= 0`, no duplicates) and finite samples.
      - At least 2 positive-time samples (`t > 0`).
      - `0 < t_init <= 1 ns` (`.tran` TMAX) and `t_end >= 99 ns`.
      - Diagnostic IC gate: `0.990 <= v_init <= 1.010` (`FAIL_INIT_IC`).
      - Inclusive hold bound across ALL positive-time samples: `0.997 <= v(t) <= 1.003` (`FAIL_DROOP`).
    """
    time_vec = wf.get("time")
    vals = wf.get("v(n1)") if "v(n1)" in wf else wf.get("n1")
    if not isinstance(time_vec, list) or not isinstance(vals, list) or len(time_vec) != len(vals) or len(time_vec) < 2:
        return {"passed": False, "status": "MISSING_PROBE", "keys": sorted(wf.keys())[:10]}
    try:
        t = [float(x) for x in time_vec]
        v = [float(x) for x in vals]
    except (TypeError, ValueError):
        return {"passed": False, "status": "FAIL_NONFINITE", "wall_s": wall_s}
    if not all(math.isfinite(x) for x in t) or not all(math.isfinite(x) for x in v):
        return {"passed": False, "status": "FAIL_NONFINITE", "wall_s": wall_s}
    if t[0] < 0.0 or any(b <= a for a, b in zip(t, t[1:])):
        return {
            "passed": False,
            "status": "FAIL_NON_STRICT_TIME",
            "raw_t0": t[0],
            "t_end": t[-1],
            "wall_s": wall_s,
        }

    i_init = 1 if t[0] == 0.0 else 0
    if len(t) - i_init < 2:
        return {
            "passed": False,
            "status": "FAIL_INSUFFICIENT_SAMPLES",
            "raw_t0": t[0],
            "raw_v0": v[0],
            "init_index": i_init,
            "wall_s": wall_s,
        }

    t_init = t[i_init]
    v_init = v[i_init]
    t_end = t[-1]
    v_end = v[-1]
    pos_t = t[i_init:]
    pos_v = v[i_init:]
    max_idx = max(range(len(pos_v)), key=lambda k: abs(1.0 - pos_v[k]))
    max_droop = abs(1.0 - pos_v[max_idx])
    max_droop_t = pos_t[max_idx]

    base = {
        "raw_t0": t[0],
        "raw_v0": v[0],
        "init_index": i_init,
        "t_init": t_init,
        "t_end": t_end,
        "v_init": v_init,
        "v_end": v_end,
        "droop_v": max_droop,
        "max_droop_t": max_droop_t,
        "wall_s": wall_s,
    }
    if not (0.0 < t_init <= HIGHZ_CANARY_MAX_T_INIT_S and t_end >= HIGHZ_CANARY_MIN_STOP_S):
        return {"passed": False, "status": "FAIL_HORIZON", **base}
    if not (HIGHZ_CANARY_INIT_MIN_V <= v_init <= HIGHZ_CANARY_INIT_MAX_V):
        return {"passed": False, "status": "FAIL_INIT_IC", **base}
    if not all(HIGHZ_CANARY_HOLD_MIN_V <= x <= HIGHZ_CANARY_HOLD_MAX_V for x in pos_v):
        return {"passed": False, "status": "FAIL_DROOP", **base}
    return {"passed": True, "status": "PASS", **base}


def run_highz_canary(
    *,
    engine_id: str,
    runtime: str,
    run_id: str,
    image: str,
    canary_deck_path: Path,
    threads: int,
    cpus: int,
    memory_gb: int,
    exec_wrapper: Path | None,
    tmp_parent: Path | None,
) -> dict[str, Any]:
    """Execute uniform High-Z Charge-Hold Canary for one engine."""
    exec_fn = make_container_exec_fn(
        runtime=runtime,
        run_id=f"{run_id}_canary",
        engine_images={engine_id: image},
        engine_settings={engine_id: {"CANARY": "default"}},
        deck_path=canary_deck_path,
        raw_parser_fn=parse_raw_to_waveform,
        threads=threads,
        cpus=cpus,
        memory_gb=memory_gb,
        timeout_s=60,
        exec_wrapper=exec_wrapper,
        # Canary is the first container invocation per freshly built image on cold EBS
        # and is an untimed physical correctness gate; allow 15s cold mount overhead.
        startup_overhead_s=5.0,
        tmp_parent=tmp_parent,
    )
    res = exec_fn(engine_id, "CANARY", 0)
    if res.get("status") == "INFRA_INVALID":
        # One bounded warm retry strictly for cold container startup overhead; never retry physical/solver failures.
        res = exec_fn(engine_id, "CANARY", 1)
    if res.get("status") != "OK" or not isinstance(res.get("waveform"), dict):
        return {"passed": False, "status": res.get("status"), "error": res.get("error") or res.get("stderr_tail")}
    return evaluate_highz_canary_waveform(res["waveform"], wall_s=res.get("wall_s"))


def run_osb4_guest_vm(
    *,
    repo_root: Path,
    manifest_path: Path,
    campaign_id: str,
    vm_id: str,
    out_dir: Path,
    work_dir: Path,
    runtime: str,
    engine_images: dict[str, str],
    pdk_dir: Path | None = None,
    osdi_dir: Path | None = None,
    pdk_stage_dir: Path | None = None,
    deck_ids: list[str] | None = None,
    roster_override: list[str] | None = None,
    deck_cache_dir: Path | None = None,
    phase_role: str = "ALL_PHASES_INTERLEAVED",
    prior_ref_waveforms_path: Path | None = None,
    exec_wrapper: Path | None = None,
    calib_bin: Path | None = None,
    calib_quick: bool = False,
    threads: int = 8,
    cpus: int = 8,
    memory_gb: int = 24,
    timeout_s: int | None = None,
    mandatory_self_conv_decks: list[str] | None = None,
) -> dict[str, Any]:
    """Execute one complete osb/4 Core or Large-phase VM job end-to-end."""
    manifest = strict_json_loads(manifest_path.read_text(encoding="utf-8"))
    suite_id = str(manifest["suite_id"])
    track = str(manifest["track"]).strip().lower()
    pdk_id = str(manifest["pdk_id"]).strip().lower()
    assert_osb4_suite_allowed(suite_id)
    require(phase_role in ALLOWED_PHASE_ROLES, f"unknown phase_role: {phase_role!r}")
    if track == "core":
        require(
            phase_role == "ALL_PHASES_INTERLEAVED",
            f"core track requires phase_role='ALL_PHASES_INTERLEAVED', got {phase_role!r}",
        )
    elif track == "large":
        require(
            phase_role in LARGE_ONLY_PHASE_ROLES,
            f"large track forbids phase_role={phase_role!r}; expected one of {sorted(LARGE_ONLY_PHASE_ROLES)}",
        )
        if phase_role in LARGE_FOLLOWUP_PHASE_ROLES:
            require(
                prior_ref_waveforms_path is not None and prior_ref_waveforms_path.is_file(),
                f"{phase_role} requires an existing prior_ref_waveforms_path",
            )
    else:
        raise ValueError(f"unsupported manifest track: {track!r}")

    roster = list(roster_override) if roster_override else list(manifest["roster"])
    for eid in roster:
        require(eid in engine_images, f"missing container image for roster engine {eid!r}")

    work_dir.mkdir(parents=True, exist_ok=True)
    out_dir.mkdir(parents=True, exist_ok=True)
    tmp_parent = work_dir / "tmp"
    tmp_parent.mkdir(parents=True, exist_ok=True)
    stage_root = pdk_stage_dir if pdk_stage_dir is not None else (work_dir / "pdk_stage")

    # 1. Resolve or stage PDK (+ OSDI for IHP) outside tmpfs when pdk_stage_dir is provided
    if pdk_dir is None:
        if pdk_id == "ihp-sg13g2":
            pdk_dir, osdi_dir = stage_ihp_pdk_and_osdi(manifest, stage_root)
        elif pdk_id == "sky130":
            pdk_dir = stage_sky130_pdk(manifest, stage_root)
        else:
            raise ValueError(f"unsupported pdk_id for auto-staging: {pdk_id!r}")
    elif pdk_id == "ihp-sg13g2" and any(e in OSDI_ENGINES for e in roster):
        require(osdi_dir is not None, "IHP SG13G2 with OSDI engines requires --osdi-dir when --pdk-dir is given")

    pdk_layout = resolve_pdk_layout(pdk_id, pdk_dir)
    ro_mounts: list[tuple[Path, str]] = [(pdk_dir, "/pdk")]
    if osdi_dir is not None:
        ro_mounts.append((osdi_dir, "/osdi"))

    # Validate adapter extra args BEFORE deck staging so incomplete OSDI/VA fails immediately
    engine_settings = load_adapter_settings(repo_root, roster, track)
    engine_extra_args = build_engine_extra_args(
        pdk_id=pdk_id, roster=roster, manifest=manifest, pdk_layout=pdk_layout, osdi_dir=osdi_dir
    )

    # 2. Stage decks + verify SHA-256 + live canonical static audit + render SPICE wrappers
    decks_root = stage_root if pdk_stage_dir is not None else work_dir
    staged_decks = stage_decks_from_manifest(
        manifest, decks_root, pdk_layout=pdk_layout, deck_ids=deck_ids, deck_cache_dir=deck_cache_dir
    )
    sc_set = set(mandatory_self_conv_decks or [])
    for sd in staged_decks:
        sd["mandatory_self_conv"] = sd["deck_id"] in sc_set
    print(f"[osb4] staged {len(staged_decks)} deck(s) for suite={suite_id} vm={vm_id} role={phase_role}", flush=True)

    run_cap = int(timeout_s) if timeout_s is not None else (LARGE_RUN_CAP_S if track == "large" else CORE_RUN_CAP_S)

    # 3. High-Z Canary deck + calib_fn
    canary_dir = work_dir / "canary"
    canary_dir.mkdir(parents=True, exist_ok=True)
    canary_deck = canary_dir / "canary.sp"
    canary_deck.write_text(HIGHZ_CANARY_SPICE, encoding="utf-8")

    def _canary_fn(eid: str) -> dict[str, Any]:
        res = run_highz_canary(
            engine_id=eid,
            runtime=runtime,
            run_id=vm_id,
            image=engine_images[eid],
            canary_deck_path=canary_deck,
            threads=min(2, threads),
            cpus=min(2, cpus),
            memory_gb=min(4, memory_gb),
            exec_wrapper=exec_wrapper,
            tmp_parent=tmp_parent,
        )
        print(f"[osb4] canary engine={eid} status={res.get('status')} droop={res.get('droop_v')}", flush=True)
        return res

    def _calib_fn() -> dict[str, Any] | None:
        if calib_bin is None:
            raise ValueError("calib_bin is required for osb/4 execution")
        probe = run_host_calib_probe_v3(calib_bin, quick=calib_quick)
        if isinstance(probe, dict):
            print(
                f"[osb4] calib v3 cpu={probe.get('pinned_cpu')} "
                f"cpu_ns={probe.get('cpu_compute_ns')} triad_gbs={probe.get('stream_triad_gbs')} "
                f"dram_ns={probe.get('dram_chase_ns')} anon_hp_kb={probe.get('anon_hugepages_kb')}",
                flush=True,
            )
        else:
            print("[osb4] calib v3 probe=None", flush=True)
        return probe

    def _exec_factory(dspec: dict[str, Any]):
        base_exec = make_container_exec_fn(
            runtime=runtime,
            run_id=f"{vm_id}_{dspec['deck_id']}",
            engine_images=engine_images,
            engine_settings=engine_settings,
            deck_path=Path(dspec["bench_path"]),
            self_conv_deck_path=Path(dspec["bench_tmax2_path"]),
            raw_parser_fn=parse_raw_to_waveform,
            engine_extra_args=engine_extra_args,
            ro_mounts=ro_mounts,
            threads=threads,
            cpus=cpus,
            memory_gb=memory_gb,
            timeout_s=run_cap,
            exec_wrapper=exec_wrapper,
            tmp_parent=tmp_parent,
        )

        def _logged_exec(eid: str, phase: str, round_idx: int) -> dict[str, Any]:
            r = base_exec(eid, phase, round_idx)
            print(
                f"[osb4] deck={dspec['deck_id']} engine={eid} phase={phase} r={round_idx} "
                f"status={r.get('status')} wall={r.get('wall_s')}",
                flush=True,
            )
            return r

        return _logged_exec

    def _cmp_factory(dspec: dict[str, Any]):
        return make_raw_waveform_compare_fn(
            dspec["probe_nodes"],
            v_gate_abs=float(dspec["v_gate_abs"]),
            expected_stop_s=float(dspec["stop_s"]),
        )

    lineage_path = repo_root / "LINEAGE.toml"
    if track == "core":
        res = run_osb4_vm_job(
            campaign_id=campaign_id,
            suite_id=suite_id,
            vm_id=vm_id,
            track="core",
            roster=roster,
            decks=staged_decks,
            lineage_path=lineage_path,
            out_dir=out_dir,
            canary_fn=_canary_fn,
            exec_fn_factory=_exec_factory,
            compare_fn_factory=_cmp_factory,
            calib_fn=_calib_fn,
        )
        done_obj = {
            "schema_version": "osb/4",
            "campaign_id": campaign_id,
            "suite_id": suite_id,
            "vm_id": vm_id,
            "track": "core",
            "phase_role": phase_role,
            "vm_manifest_sha256": res["manifest_sha256"],
        }
        _atomic_write_bytes(out_dir / "complete.done", (canonical_json(done_obj) + "\n").encode("utf-8"))
        return res

    # Large split-phase VM (1 deck per phase VM)
    require(len(staged_decks) == 1, f"large split-phase VM requires exactly 1 deck, got {len(staged_decks)}")
    dspec = staged_decks[0]
    prior_wf = None
    if prior_ref_waveforms_path is not None:
        prior_wf = strict_json_loads(prior_ref_waveforms_path.read_text(encoding="utf-8"))
    phase_out = out_dir / f"{vm_id}_{phase_role.lower()}.json"
    res = run_osb4_large_phase_vm(
        campaign_id=campaign_id,
        suite_id=suite_id,
        vm_id=vm_id,
        phase_role=phase_role,
        deck_spec=dspec,
        roster=roster,
        lineage_path=lineage_path,
        out_path=phase_out,
        canary_fn=_canary_fn,
        exec_fn=_exec_factory(dspec),
        compare_fn=_cmp_factory(dspec),
        calib_fn=_calib_fn,
        prior_ref_waveforms=prior_wf,
    )
    done_obj: dict[str, Any] = {
        "schema_version": "osb/4",
        "campaign_id": campaign_id,
        "suite_id": suite_id,
        "vm_id": vm_id,
        "track": "large",
        "phase_role": phase_role,
        "deck_id": dspec["deck_id"],
        "phase_bundle_file": phase_out.name,
        "phase_bundle_sha256": _sha256_file(phase_out),
    }
    if phase_role == "PHASE_A_REFERENCE":
        wf_obj = res.get("waveforms")
        require(isinstance(wf_obj, dict), "PHASE_A_REFERENCE missing waveforms dict for handoff")
        wf_out = out_dir / f"{vm_id}_prior_ref_waveforms.json"
        wf_bytes = (canonical_json(wf_obj) + "\n").encode("utf-8")
        wf_file_sha = _atomic_write_bytes(wf_out, wf_bytes)
        # Verify exact round-trip canonical hash matches Phase A bundle payload BEFORE emitting complete.done!
        reloaded_wf = strict_json_loads(wf_out.read_text(encoding="utf-8"))
        reloaded_canon = compute_waveforms_sha256(reloaded_wf)
        expected_canon = res["bundle"]["payload"]["ref_waveforms_sha256"]
        require(
            reloaded_canon == expected_canon,
            f"PHASE_A_REFERENCE waveform handoff round-trip SHA mismatch: {reloaded_canon} != {expected_canon}",
        )
        done_obj["ref_waveforms_file"] = wf_out.name
        done_obj["ref_waveforms_sha256"] = wf_file_sha
        done_obj["ref_waveforms_canonical_sha256"] = reloaded_canon["aggregate"]
        res["ref_waveforms_path"] = str(wf_out)

    _atomic_write_bytes(out_dir / "complete.done", (canonical_json(done_obj) + "\n").encode("utf-8"))
    return res
