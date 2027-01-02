# SPDX-License-Identifier: Apache-2.0
"""osb/3 opt-in container image cache (local daemon + private S3, strictly forbidden on sky130-core-v0.3).

Implements all 4-party locked invariants:
- Pure /proc/cpuinfo homogeneous CPU signature (identical pre-apt and post-apt).
- Content-addressed cache key: (schema_version, environment_id, engine_build_id, cpu_sig_sha256).
- Tagless immutable image_id save/load with dual legacy manifest.json + Docker 25+ OCI index.json
  pre-load validation (rejects tag annotations, multi-image archives, symlinks/traversal, digest drift).
- Daemon-scoped global flock + kernel-auto-released active-image lease FDs acquired atomically
  inside the global lock (fail-closed prune refusal if Docker shared daemon lock is unavailable).
- Domain-separated canonical HMAC-SHA256 S3 index signing with key rotation, 4-flag BlockPublicAccess
  check, separate tamper-alert (HMAC_INVALID -> never auto-overwrite) vs authenticated-repair
  (ETag CAS --if-match) recovery paths.
"""
from __future__ import annotations

import contextlib
import fcntl
import hashlib
import hmac
import json
import os
import platform
import posixpath
import re
import shutil
import subprocess
import tarfile
import time
import uuid
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any, Iterator

from .build import build_engine_image, compute_engine_build_id
from .schema import canonical_json, require, sha256_canonical, strict_json_loads

CACHE_SCHEMA_VERSION = "osb-image-cache/1"
HMAC_DOMAIN_PREFIX = b"osb-cache-meta-v1\n"
DEFAULT_CACHE_TTL_DAYS = 30
DEFAULT_MIN_FREE_BYTES = 10 * (1024 ** 3)  # 10 GiB
DEFAULT_DOCKER_SHARED_LOCK_DIR = Path("/var/lock/osb-image-cache-docker")
FORBIDDEN_CACHE_SUITES = frozenset({"sky130-core-v0.3"})
VALID_CACHE_MODES = frozenset({"off", "local", "s3-read", "s3-rw"})

_HEX64_RE = re.compile(r"^[0-9a-f]{64}$")
_SHA256_REF_RE = re.compile(r"^sha256:([0-9a-f]{64})$")
_LEGACY_CFG_RE = re.compile(r"^([0-9a-f]{64})\.json$")
_LEGACY_LAYER_JSON_RE = re.compile(r"^[0-9a-f]{64}/json$")
_OCI_CFG_RE = re.compile(r"^blobs/sha256/([0-9a-f]{64})$")
_LAYER_LINK_NAME_RE = re.compile(r"^[0-9a-f]{64}/layer\.tar$")
_LAYER_SYMLINK_TARGET_RE = re.compile(r"^\.\./([0-9a-f]{64}\.tar|blobs/sha256/[0-9a-f]{64})$")
_LAYER_HARDLINK_TARGET_RE = re.compile(r"^([0-9a-f]{64}/layer\.tar|[0-9a-f]{64}\.tar)$")
_ZSTD_MAGIC = b"\x28\xb5\x2f\xfd"
_FORBIDDEN_OCI_ANNOTATIONS = frozenset({
    "org.opencontainers.image.ref.name",
    "io.containerd.image.name",
})


def assert_cache_allowed(suite_id: str | None, cache_mode: str) -> None:
    """Fail closed on invalid cache_mode or any attempt to enable cache on frozen sky130-core-v0.3."""
    require(cache_mode in VALID_CACHE_MODES, f"invalid cache_mode {cache_mode!r}; expected one of {sorted(VALID_CACHE_MODES)}")
    if cache_mode != "off" and suite_id in FORBIDDEN_CACHE_SUITES:
        raise ValueError(
            f"container image cache (cache_mode={cache_mode!r}) is strictly forbidden for frozen suite {suite_id!r}"
        )


def parse_cpuinfo_signature(cpuinfo_text: str, *, arch: str | None = None) -> dict[str, Any]:
    """Pure /proc/cpuinfo parser producing a deterministic homogeneous host CPU signature."""
    arch_val = arch or platform.machine()
    fields: dict[str, str] = {}
    flags: set[str] = set()
    first_block_done = False
    for raw_ln in cpuinfo_text.splitlines():
        ln = raw_ln.strip()
        if not ln:
            if fields:
                first_block_done = True
            continue
        if ":" not in ln:
            continue
        k, v = (part.strip() for part in ln.split(":", 1))
        kl = k.lower()
        if not first_block_done and kl in ("vendor_id", "cpu family", "model", "stepping", "model name"):
            fields[kl] = v
        if kl in ("flags", "features"):
            for tok in v.split():
                flags.add(tok)
    sig_body = {
        "arch": arch_val,
        "vendor_id": fields.get("vendor_id", "unknown"),
        "cpu_family": fields.get("cpu family", "unknown"),
        "model": fields.get("model", "unknown"),
        "stepping": fields.get("stepping", "unknown"),
        "model_name": fields.get("model name", "unknown"),
        "flags": sorted(flags),
    }
    return {**sig_body, "cpu_sig_sha256": sha256_canonical(sig_body)}


def probe_host_cpu_signature(cpuinfo_path: Path = Path("/proc/cpuinfo")) -> dict[str, Any]:
    """Probe live host /proc/cpuinfo without depending on any post-apt packages."""
    txt = cpuinfo_path.read_text(encoding="utf-8", errors="replace")
    return parse_cpuinfo_signature(txt)


def compute_image_cache_key(
    *,
    environment_id: str,
    engine_build_id: str,
    cpu_sig_sha256: str,
    schema_version: str = CACHE_SCHEMA_VERSION,
) -> str:
    """Content-addressed cache key binding environment, engine build tree, and host CPU ISA."""
    require(bool(environment_id), "environment_id required")
    require(bool(_HEX64_RE.fullmatch(engine_build_id)), f"invalid engine_build_id: {engine_build_id!r}")
    require(bool(_HEX64_RE.fullmatch(cpu_sig_sha256)), f"invalid cpu_sig_sha256: {cpu_sig_sha256!r}")
    return sha256_canonical({
        "schema_version": schema_version,
        "environment_id": environment_id,
        "engine_build_id": engine_build_id,
        "cpu_sig_sha256": cpu_sig_sha256,
    })


def normalize_image_id(raw_id: str) -> str:
    """Normalize docker/podman image ID to canonical 'sha256:<64hex>'."""
    s = (raw_id or "").strip().lower()
    if _SHA256_REF_RE.fullmatch(s):
        return s
    if _HEX64_RE.fullmatch(s):
        return f"sha256:{s}"
    raise ValueError(f"invalid immutable image_id: {raw_id!r}")


def _extract_config_digest(config_path: str) -> str:
    norm = (config_path or "").lstrip("./")
    m = _LEGACY_CFG_RE.fullmatch(norm) or _OCI_CFG_RE.fullmatch(norm)
    require(m is not None, f"unrecognized image archive Config path: {config_path!r}")
    return f"sha256:{m.group(1)}"


_METADATA_TAR_PATHS = frozenset({
    "manifest.json",
    "index.json",
    "oci-layout",
    "repositories",
})


def _is_forbidden_oci_annotation(key: str) -> bool:
    kl = key.strip().lower()
    return kl in _FORBIDDEN_OCI_ANNOTATIONS or kl.endswith(".name") or kl.endswith(".ref.name")


def _is_metadata_tar_path(clean_path: str) -> bool:
    return (
        clean_path in _METADATA_TAR_PATHS
        or clean_path.startswith("blobs/")
        or bool(_LEGACY_CFG_RE.fullmatch(clean_path))
        or bool(_LEGACY_LAYER_JSON_RE.fullmatch(clean_path))
    )


def _is_zstd_archive(archive_path: Path) -> bool:
    if str(archive_path).endswith(".zst"):
        return True
    try:
        with archive_path.open("rb") as fh:
            return fh.read(4) == _ZSTD_MAGIC
    except OSError:
        return False


def _normalize_safe_tar_path(
    raw: str,
    *,
    allow_dot: bool = False,
    label: str = "archive member path",
) -> str:
    require(
        bool(raw)
        and not raw.startswith("/")
        and "\\" not in raw
        and "\x00" not in raw
        and ".." not in PurePosixPath(raw).parts,
        f"unsafe {label}: {raw!r}",
    )
    norm = posixpath.normpath(raw)
    if allow_dot and norm == ".":
        return norm
    require(
        norm not in ("", ".", "..")
        and not norm.startswith("/")
        and not norm.startswith("../"),
        f"unsafe {label}: {raw!r}",
    )
    return norm


def inspect_and_validate_image_archive(
    archive_path: Path,
    *,
    expected_image_id: str | None = None,
) -> dict[str, Any]:
    """Fail-closed inspection of .tar.zst (or .tar) BEFORE docker/podman load.

    Enforces:
    - Zero FIFOs/devices, absolute paths, or '..' traversal.
    - Rejects arbitrary symlinks and hardlinks; permits ONLY the canonical Docker/Podman
      layer-compat link layout (`<64hex>/layer.tar` -> `../<64hex>.tar` or
      `../blobs/sha256/<64hex>` for symlinks, or in-archive non-metadata regular files
      for hardlinks) whose resolved target exists as a regular file inside the archive.
    - Rejects duplicate metadata paths (`manifest.json`, `index.json`, `oci-layout`,
      `repositories`, `blobs/*`) and non-empty legacy `repositories` tag maps.
    - Valid manifest.json with exactly 1 image entry, empty RepoTags, and legacy/OCI Config digest.
    - If index.json (OCI layout, preferred by containerd) is present: exactly 1 manifest descriptor,
      zero tag/name annotations, and OCI manifest config.digest == manifest.json Config digest.
    - Optional match against expected_image_id.
    """
    require(archive_path.is_file(), f"archive missing: {archive_path}")
    want_id = normalize_image_id(expected_image_id) if expected_image_id else None

    proc: subprocess.Popen[bytes] | None = None
    manifest_bytes: bytes | None = None
    index_bytes: bytes | None = None
    repositories_bytes: bytes | None = None
    oci_blobs: dict[str, bytes] = {}
    oci_blob_digests: dict[str, str] = {}
    member_count = 0
    layer_link_count = 0

    def _scan_tar(tf: tarfile.TarFile) -> None:
        nonlocal manifest_bytes, index_bytes, repositories_bytes, member_count, layer_link_count
        regular_files: set[str] = set()
        dir_paths: set[str] = set()
        link_sources: set[str] = set()
        layer_symlinks: list[tuple[str, str]] = []

        for member in tf:
            member_count += 1
            raw_name = member.name
            if not member.isdir():
                require(
                    not raw_name.endswith("/"),
                    f"non-directory archive member has trailing slash: {raw_name!r}",
                )
            clean = _normalize_safe_tar_path(
                raw_name,
                allow_dot=member.isdir(),
                label="archive member path",
            )
            if member.isdir():
                if clean != ".":
                    require(
                        clean not in regular_files and clean not in link_sources,
                        f"directory collides with existing file/link path: {raw_name!r}",
                    )
                    dir_paths.add(clean)
                continue
            require(
                clean not in dir_paths,
                f"archive member collides with directory path: {raw_name!r}",
            )
            if member.issym():
                # Only allow canonical Docker/Podman `<64hex>/layer.tar` -> `../<64hex>.tar`
                # or `../blobs/sha256/<64hex>` symlinks pointing to a regular blob inside the archive.
                require(
                    bool(_LAYER_LINK_NAME_RE.fullmatch(clean)),
                    f"disallowed archive member type (link/device) for {raw_name!r}",
                )
                sym_m = _LAYER_SYMLINK_TARGET_RE.fullmatch(member.linkname or "")
                require(
                    sym_m is not None,
                    f"unsafe layer symlink target in archive: {raw_name!r} -> {member.linkname!r}",
                )
                resolved = sym_m.group(1)
                require(
                    clean not in regular_files and clean not in link_sources,
                    f"duplicate archive path for link: {raw_name!r}",
                )
                link_sources.add(clean)
                layer_symlinks.append((clean, resolved))
                layer_link_count += 1
                continue
            if member.islnk():
                require(
                    not _is_metadata_tar_path(clean),
                    f"hardlink not permitted on metadata path: {raw_name!r}",
                )
                require(
                    bool(_LAYER_LINK_NAME_RE.fullmatch(clean)),
                    f"disallowed hardlink path in archive: {raw_name!r}",
                )
                target = _normalize_safe_tar_path(
                    member.linkname,
                    allow_dot=False,
                    label="archive hardlink target",
                )
                require(
                    not _is_metadata_tar_path(target),
                    f"hardlink target not permitted on metadata path: {member.linkname!r}",
                )
                require(
                    bool(_LAYER_HARDLINK_TARGET_RE.fullmatch(target)),
                    f"disallowed hardlink target path in archive: {member.linkname!r}",
                )
                require(target != clean, f"self-referential hardlink in archive: {raw_name!r}")
                require(
                    clean not in regular_files and clean not in link_sources,
                    f"duplicate archive path for hardlink: {raw_name!r}",
                )
                # POSIX tar requires hardlink target to already exist as an earlier regular file.
                require(
                    target in regular_files,
                    f"dangling or forward hardlink target in archive: {clean!r} -> {target!r}",
                )
                link_sources.add(clean)
                layer_link_count += 1
                continue
            require(
                member.isfile(),
                f"disallowed archive member type (link/device) for {raw_name!r}",
            )
            require(
                clean not in link_sources,
                f"duplicate archive path shadowing link: {raw_name!r}",
            )
            require(
                clean not in regular_files,
                f"duplicate archive member path: {raw_name!r}",
            )
            regular_files.add(clean)
            if clean == "manifest.json":
                fh = tf.extractfile(member)
                require(fh is not None, "failed reading manifest.json from archive")
                manifest_bytes = fh.read()
            elif clean == "index.json":
                fh = tf.extractfile(member)
                require(fh is not None, "failed reading index.json from archive")
                index_bytes = fh.read()
            elif clean == "repositories":
                fh = tf.extractfile(member)
                require(fh is not None, "failed reading repositories from archive")
                repositories_bytes = fh.read()
            elif clean.startswith("blobs/sha256/"):
                fh = tf.extractfile(member)
                require(fh is not None, f"failed reading OCI blob from archive: {clean}")
                bh = hashlib.sha256()
                if member.size <= 4 * 1024 * 1024:
                    bdata = fh.read()
                    bh.update(bdata)
                    oci_blobs[clean] = bdata
                else:
                    for chunk in iter(lambda: fh.read(1 << 20), b""):
                        bh.update(chunk)
                oci_blob_digests[clean] = bh.hexdigest()

        for src, dst in layer_symlinks:
            require(
                dst in regular_files,
                f"dangling or non-regular link target in archive: {src!r} -> {dst!r}",
            )

    if _is_zstd_archive(archive_path):
        proc = subprocess.Popen(
            ["zstd", "-dc", "--", str(archive_path)],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
        )
        assert proc.stdout is not None
        scan_failed = False
        rc = -1
        try:
            with tarfile.open(fileobj=proc.stdout, mode="r|") as tf:
                _scan_tar(tf)
            while proc.stdout.read(1 << 20):
                pass
        except BaseException:
            scan_failed = True
            raise
        finally:
            try:
                proc.stdout.close()
            except OSError:
                pass
            if scan_failed and proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait()
            else:
                rc = proc.wait()
        require(rc == 0, f"zstd decompression failed (rc={rc}) for {archive_path}")
    else:
        with tarfile.open(archive_path, mode="r:*") as tf:
            _scan_tar(tf)

    require(manifest_bytes is not None, "image archive missing manifest.json")
    if repositories_bytes is not None:
        repos_data = strict_json_loads(repositories_bytes.decode("utf-8"))
        require(
            isinstance(repos_data, dict) and repos_data == {},
            f"tagless archive required; found non-empty legacy repositories={repos_data!r}",
        )
    manifest_data = strict_json_loads(manifest_bytes.decode("utf-8"))
    require(isinstance(manifest_data, list) and len(manifest_data) == 1,
            f"image archive must contain exactly 1 image entry in manifest.json, got {type(manifest_data).__name__} len={len(manifest_data) if isinstance(manifest_data, list) else 'n/a'}")
    entry = manifest_data[0]
    require(isinstance(entry, dict), "manifest.json entry must be an object")
    repo_tags = entry.get("RepoTags")
    require(repo_tags is None or repo_tags == [],
            f"tagless archive required; found non-empty RepoTags={repo_tags!r}")
    cfg_digest = _extract_config_digest(str(entry.get("Config", "")))
    cfg_hex = cfg_digest.split(":", 1)[1]
    cfg_blob_rel = f"blobs/sha256/{cfg_hex}"

    has_oci_index = False
    oci_manifest_digest: str | None = None
    if index_bytes is not None:
        has_oci_index = True
        idx = strict_json_loads(index_bytes.decode("utf-8"))
        require(isinstance(idx, dict), "index.json must be an object")
        manifests = idx.get("manifests")
        require(isinstance(manifests, list) and len(manifests) == 1,
                f"OCI index.json must reference exactly 1 manifest, got {len(manifests) if isinstance(manifests, list) else 'n/a'}")
        desc = manifests[0]
        require(isinstance(desc, dict), "OCI index.json descriptor must be an object")
        ann = desc.get("annotations") or {}
        require(isinstance(ann, dict), "OCI descriptor annotations must be a dict")
        for ak in ann:
            require(not _is_forbidden_oci_annotation(str(ak)),
                    f"OCI index.json carries forbidden tag/name annotation {ak!r}")
        mdig = str(desc.get("digest", ""))
        mm = _SHA256_REF_RE.fullmatch(mdig)
        require(mm is not None, f"OCI index.json descriptor has invalid digest: {mdig!r}")
        blob_rel = f"blobs/sha256/{mm.group(1)}"
        require(blob_rel in oci_blobs, f"OCI manifest blob missing from archive: {blob_rel}")
        require(hashlib.sha256(oci_blobs[blob_rel]).hexdigest() == mm.group(1),
                f"OCI manifest blob digest mismatch: {blob_rel}")
        oci_man = strict_json_loads(oci_blobs[blob_rel].decode("utf-8"))
        oci_cfg = (oci_man.get("config") or {}).get("digest")
        require(oci_cfg == cfg_digest,
                f"OCI index.json config digest {oci_cfg!r} != manifest.json config digest {cfg_digest!r}")
        require(cfg_blob_rel in oci_blob_digests, f"OCI config blob missing from archive: {cfg_blob_rel}")
        require(
            oci_blob_digests[cfg_blob_rel] == cfg_hex,
            f"OCI config blob digest mismatch: {cfg_blob_rel}",
        )
        oci_manifest_digest = mdig
    elif cfg_blob_rel in oci_blob_digests:
        require(
            oci_blob_digests[cfg_blob_rel] == cfg_hex,
            f"OCI config blob digest mismatch: {cfg_blob_rel}",
        )

    valid_ids = {cfg_digest}
    if oci_manifest_digest is not None:
        valid_ids.add(oci_manifest_digest)
    if want_id is not None:
        require(
            want_id in valid_ids,
            f"archive digest mismatch: expected {want_id}, got config={cfg_digest} oci_manifest={oci_manifest_digest}",
        )

    return {
        "config_digest": cfg_digest,
        "oci_manifest_digest": oci_manifest_digest,
        "has_oci_index": has_oci_index,
        "member_count": member_count,
        "layer_link_count": layer_link_count,
    }


def validate_compiler_probe(probe: dict[str, Any] | None, *, require_rust: bool = False) -> bool:
    """Reject empty or incomplete compiler probes so broken cached images fall back to MISS."""
    if not isinstance(probe, dict):
        return False
    gcc = probe.get("gcc_14")
    if not isinstance(gcc, str) or not gcc.strip():
        return False
    if require_rust:
        rc = probe.get("rustc")
        if not isinstance(rc, str) or not rc.strip():
            return False
    return True


def resolve_lock_and_lease_paths(
    runtime: str,
    cache_root: Path,
    *,
    shared_lock_dir: Path | None = None,
) -> tuple[Path, Path, bool]:
    """Resolve daemon-scoped lockfile and leases directory.

    For Docker, BOTH cache.lock and leases/ live in the shared daemon directory so
    multi-user prune never misses another user's active lease. If that shared directory
    cannot be created/written, returns shared_ok=False (prune MUST fail closed).
    For Podman (rootless per-UID storage), cache_root IS the daemon scope (shared_ok=True).
    """
    cache_root = Path(cache_root)
    if runtime == "docker":
        sdir = Path(shared_lock_dir) if shared_lock_dir is not None else DEFAULT_DOCKER_SHARED_LOCK_DIR
        try:
            sdir.mkdir(parents=True, exist_ok=True)
            leases_dir = sdir / "leases"
            leases_dir.mkdir(parents=True, exist_ok=True)
            probe = sdir / f".write_test.{os.getpid()}"
            probe.write_text("", encoding="utf-8")
            probe.unlink(missing_ok=True)
            return sdir / "cache.lock", leases_dir, True
        except OSError:
            cache_root.mkdir(parents=True, exist_ok=True)
            leases_dir = cache_root / "leases"
            leases_dir.mkdir(parents=True, exist_ok=True)
            return cache_root / "cache.lock", leases_dir, False

    cache_root.mkdir(parents=True, exist_ok=True)
    leases_dir = cache_root / "leases"
    leases_dir.mkdir(parents=True, exist_ok=True)
    return cache_root / "cache.lock", leases_dir, True


@contextlib.contextmanager
def _global_cache_lock(lock_path: Path) -> Iterator[None]:
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with lock_path.open("a+", encoding="utf-8") as fh:
        fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(fh.fileno(), fcntl.LOCK_UN)


@dataclass
class ImageLease:
    """Process-scoped kernel flock protecting an active image_id from concurrent prune."""
    image_id: str
    lease_path: Path
    _fh: Any

    def release(self) -> None:
        if self._fh is not None:
            try:
                fcntl.flock(self._fh.fileno(), fcntl.LOCK_UN)
            except OSError:
                pass
            try:
                self._fh.close()
            except OSError:
                pass
            self._fh = None
            try:
                self.lease_path.unlink(missing_ok=True)
            except OSError:
                pass

    def __enter__(self) -> "ImageLease":
        return self

    def __exit__(self, *_exc: Any) -> None:
        self.release()


def acquire_image_lease(leases_dir: Path, image_id: str) -> ImageLease:
    """Acquire non-blocking LOCK_EX lease for image_id (MUST be called while holding global cache lock)."""
    norm = normalize_image_id(image_id)
    hex_id = norm.split(":", 1)[1]
    leases_dir.mkdir(parents=True, exist_ok=True)
    lpath = leases_dir / f"{hex_id}.{os.getpid()}.{uuid.uuid4().hex[:8]}.lease"
    fh = lpath.open("a+", encoding="utf-8")
    try:
        fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        fh.write(f"pid={os.getpid()} image_id={norm}\n")
        fh.flush()
    except Exception:
        fh.close()
        raise
    return ImageLease(image_id=norm, lease_path=lpath, _fh=fh)


def is_image_leased(leases_dir: Path, image_id: str, *, cleanup_stale: bool = True) -> bool:
    """Return True if any live process holds a lease flock on image_id; unlink unlocked stale files."""
    if not leases_dir.is_dir():
        return False
    hex_id = normalize_image_id(image_id).split(":", 1)[1]
    active = False
    for lp in sorted(leases_dir.glob(f"{hex_id}.*.lease")):
        try:
            with lp.open("r+", encoding="utf-8") as fh:
                try:
                    fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    active = True
                    continue
                try:
                    if cleanup_stale:
                        lp.unlink(missing_ok=True)
                finally:
                    fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
        except FileNotFoundError:
            continue
        except OSError:
            active = True
    return active


def _inspect_local_image_id(runtime: str, ref: str) -> str | None:
    proc = subprocess.run(
        [runtime, "image", "inspect", "--format", "{{.Id}}", ref],
        capture_output=True, text=True,
    )
    if proc.returncode != 0:
        return None
    raw = proc.stdout.strip()
    if not raw:
        return None
    try:
        return normalize_image_id(raw)
    except ValueError:
        return None


def _local_meta_path(cache_root: Path, cache_key: str) -> Path:
    return cache_root / "meta" / f"{cache_key}.json"


def save_image_archive(
    runtime: str,
    image_id: str,
    out_path: Path,
    *,
    min_free_bytes: int = DEFAULT_MIN_FREE_BYTES,
) -> dict[str, Any]:
    """Taglessly save an immutable image_id to .tar.zst, verify archive safety, and return SHA-256."""
    norm_id = normalize_image_id(image_id)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    free_b = shutil.disk_usage(out_path.parent).free
    require(free_b >= min_free_bytes,
            f"insufficient free disk space for image archive export: {free_b} < {min_free_bytes}")

    tmp_path = out_path.with_name(f".{out_path.name}.{os.getpid()}.tmp.zst")
    try:
        p_save = subprocess.Popen([runtime, "save", norm_id], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        assert p_save.stdout is not None
        p_zstd = subprocess.Popen(
            ["zstd", "-T0", "-3", "-q", "-f", "-o", str(tmp_path)],
            stdin=p_save.stdout, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        )
        p_save.stdout.close()
        _, z_err = p_zstd.communicate()
        _, s_err = p_save.communicate()
        require(p_save.returncode == 0, f"{runtime} save failed: {s_err.decode('utf-8', 'replace')[-400:]}")
        require(p_zstd.returncode == 0, f"zstd compress failed: {z_err.decode('utf-8', 'replace')[-400:]}")

        info = inspect_and_validate_image_archive(tmp_path, expected_image_id=norm_id)
        h = hashlib.sha256()
        with tmp_path.open("rb") as fh:
            for chunk in iter(lambda: fh.read(1 << 20), b""):
                h.update(chunk)
        digest = h.hexdigest()
        size_b = tmp_path.stat().st_size
        os.replace(tmp_path, out_path)
        return {
            "path": str(out_path),
            "tar_zst_sha256": digest,
            "size_bytes": size_b,
            "image_id": norm_id,
            "archive_check": info,
        }
    finally:
        tmp_path.unlink(missing_ok=True)


def load_image_archive(
    runtime: str,
    archive_path: Path,
    *,
    expected_image_id: str,
    expected_tar_zst_sha256: str | None = None,
) -> dict[str, Any]:
    """Fail-closed verify archive SHA-256 + manifest/OCI layout BEFORE loading into daemon."""
    norm_id = normalize_image_id(expected_image_id)
    if expected_tar_zst_sha256 is not None:
        h = hashlib.sha256()
        with archive_path.open("rb") as fh:
            for chunk in iter(lambda: fh.read(1 << 20), b""):
                h.update(chunk)
        got_sha = h.hexdigest()
        require(got_sha == expected_tar_zst_sha256,
                f"archive SHA-256 mismatch: {got_sha} != {expected_tar_zst_sha256}")

    check = inspect_and_validate_image_archive(archive_path, expected_image_id=norm_id)

    p_zstd = subprocess.Popen(["zstd", "-dc", "--", str(archive_path)], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    assert p_zstd.stdout is not None
    p_load = subprocess.Popen([runtime, "load"], stdin=p_zstd.stdout, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    p_zstd.stdout.close()
    _, l_err = p_load.communicate()
    _, z_err = p_zstd.communicate()
    require(p_zstd.returncode == 0, f"zstd decompress during load failed: {z_err.decode('utf-8', 'replace')[-400:]}")
    require(p_load.returncode == 0, f"{runtime} load failed: {l_err.decode('utf-8', 'replace')[-400:]}")

    actual = _inspect_local_image_id(runtime, norm_id)
    verified_ids = [norm_id]
    for cid in (check.get("config_digest"), check.get("oci_manifest_digest")):
        if cid and cid not in verified_ids:
            verified_ids.append(cid)
    if actual not in verified_ids:
        for cand in verified_ids[1:]:
            got = _inspect_local_image_id(runtime, cand)
            if got in verified_ids:
                actual = got
                break
    require(actual in verified_ids, f"loaded image_id mismatch after load: got {actual!r}, expected one of {verified_ids!r}")
    return {"image_id": actual, "archive_check": check}


def ensure_engine_image(
    adapter_dir: Path,
    adapter_cfg: dict[str, Any],
    *,
    environment_id: str,
    suite_id: str | None = None,
    runtime: str = "docker",
    cache_mode: str = "off",
    cache_root: Path | None = None,
    shared_lock_dir: Path | None = None,
    cpu_sig: dict[str, Any] | None = None,
    s3_archive_path: Path | None = None,
    s3_meta: dict[str, Any] | None = None,
    no_cache: bool = False,
) -> dict[str, Any]:
    """Build or reuse a verified cached engine image with atomic active-image lease acquisition.

    - When cache_mode == 'off', behaves identically to build_engine_image() (zero cache touches).
    - Explicitly refuses cache_mode != 'off' on frozen suite_id == 'sky130-core-v0.3'.
    - On local HIT or S3 archive HIT, validates compiler_probe and acquires ImageLease INSIDE the
      global cache lock before releasing it (closing Codex R4 P1-2 prune race).
    """
    assert_cache_allowed(suite_id, cache_mode)
    if cache_mode == "off":
        res = build_engine_image(adapter_dir, adapter_cfg, runtime=runtime, no_cache=no_cache)
        res["cache_status"] = "OFF"
        res["lease"] = None
        return res

    croot = Path(cache_root) if cache_root is not None else (Path.home() / ".cache" / "osb-images")
    prov = compute_engine_build_id(adapter_dir, adapter_cfg)
    sig = cpu_sig if cpu_sig is not None else probe_host_cpu_signature()
    cache_key = compute_image_cache_key(
        environment_id=environment_id,
        engine_build_id=prov["engine_build_id"],
        cpu_sig_sha256=sig["cpu_sig_sha256"],
    )
    require_rust = adapter_cfg.get("engine_id") in ("zams", "ohmic", "sumac", "sansho", "electronsim")
    lock_path, leases_dir, _ = resolve_lock_and_lease_paths(runtime, croot, shared_lock_dir=shared_lock_dir)
    meta_path = _local_meta_path(croot, cache_key)

    with _global_cache_lock(lock_path):
        # 1. Local daemon cache check
        if meta_path.is_file():
            try:
                meta = strict_json_loads(meta_path.read_text(encoding="utf-8"))
                if (
                    meta.get("schema_version") == CACHE_SCHEMA_VERSION
                    and meta.get("cache_key") == cache_key
                    and meta.get("engine_build_id") == prov["engine_build_id"]
                    and meta.get("environment_id") == environment_id
                    and meta.get("cpu_sig_sha256") == sig["cpu_sig_sha256"]
                    and validate_compiler_probe(meta.get("compiler_probe"), require_rust=require_rust)
                ):
                    img_id = normalize_image_id(str(meta.get("image_id", "")))
                    if _inspect_local_image_id(runtime, img_id) == img_id:
                        lease = acquire_image_lease(leases_dir, img_id)
                        prov["image_id"] = img_id
                        prov["compiler_probe"] = meta["compiler_probe"]
                        prov["cache_key"] = cache_key
                        prov["cpu_sig_sha256"] = sig["cpu_sig_sha256"]
                        return {
                            "status": "BUILT",
                            "cache_status": "LOCAL_HIT",
                            "cache_key": cache_key,
                            "image_tag": img_id,
                            "provenance": prov,
                            "lease": lease,
                        }
            except Exception:
                pass  # Corrupt local meta -> fall through cleanly to S3/rebuild

        # 2. Optional pre-downloaded S3 archive load (for s3-read / s3-rw)
        if cache_mode in ("s3-read", "s3-rw") and s3_archive_path is not None and s3_meta is not None:
            try:
                if (
                    s3_meta.get("cache_key") == cache_key
                    and s3_meta.get("engine_build_id") == prov["engine_build_id"]
                    and s3_meta.get("environment_id") == environment_id
                    and s3_meta.get("cpu_sig_sha256") == sig["cpu_sig_sha256"]
                    and isinstance(s3_meta.get("tar_zst_sha256"), str)
                    and bool(_HEX64_RE.fullmatch(s3_meta["tar_zst_sha256"]))
                    and validate_compiler_probe(s3_meta.get("compiler_probe"), require_rust=require_rust)
                ):
                    want_id = normalize_image_id(str(s3_meta["image_id"]))
                    loaded = load_image_archive(
                        runtime,
                        s3_archive_path,
                        expected_image_id=want_id,
                        expected_tar_zst_sha256=s3_meta.get("tar_zst_sha256"),
                    )
                    loaded_id = normalize_image_id(str(loaded["image_id"]))
                    meta_path.parent.mkdir(parents=True, exist_ok=True)
                    local_rec = {
                        "schema_version": CACHE_SCHEMA_VERSION,
                        "cache_key": cache_key,
                        "engine_id": adapter_cfg["engine_id"],
                        "environment_id": environment_id,
                        "engine_build_id": prov["engine_build_id"],
                        "cpu_sig_sha256": sig["cpu_sig_sha256"],
                        "image_id": loaded_id,
                        "compiler_probe": s3_meta["compiler_probe"],
                        "created_at": int(time.time()),
                    }
                    tmp_m = meta_path.with_name(f".{meta_path.name}.{os.getpid()}.tmp")
                    tmp_m.write_text(canonical_json(local_rec) + "\n", encoding="utf-8")
                    os.replace(tmp_m, meta_path)
                    lease = acquire_image_lease(leases_dir, loaded_id)
                    prov["image_id"] = loaded_id
                    prov["config_digest"] = loaded["archive_check"]["config_digest"]
                    prov["compiler_probe"] = s3_meta["compiler_probe"]
                    prov["cache_key"] = cache_key
                    prov["cpu_sig_sha256"] = sig["cpu_sig_sha256"]
                    return {
                        "status": "BUILT",
                        "cache_status": "S3_HIT",
                        "cache_key": cache_key,
                        "image_tag": loaded_id,
                        "provenance": prov,
                        "lease": lease,
                    }
            except Exception:
                pass  # Corrupt S3 blob -> fail closed back to clean source build

        # 3. Cache MISS -> build natively from source, persist metadata, acquire lease atomically
        built = build_engine_image(adapter_dir, adapter_cfg, runtime=runtime, no_cache=no_cache)
        if built.get("status") != "BUILT":
            built["cache_status"] = "MISS_BUILD_FAILED"
            built["cache_key"] = cache_key
            built["lease"] = None
            return built

        img_id = normalize_image_id(str(built["provenance"]["image_id"]))
        built["provenance"]["image_id"] = img_id
        built["provenance"]["cache_key"] = cache_key
        built["provenance"]["cpu_sig_sha256"] = sig["cpu_sig_sha256"]

        if validate_compiler_probe(built["provenance"].get("compiler_probe"), require_rust=require_rust):
            meta_path.parent.mkdir(parents=True, exist_ok=True)
            local_rec = {
                "schema_version": CACHE_SCHEMA_VERSION,
                "cache_key": cache_key,
                "engine_id": adapter_cfg["engine_id"],
                "environment_id": environment_id,
                "engine_build_id": prov["engine_build_id"],
                "cpu_sig_sha256": sig["cpu_sig_sha256"],
                "image_id": img_id,
                "compiler_probe": built["provenance"]["compiler_probe"],
                "created_at": int(time.time()),
            }
            tmp_m = meta_path.with_name(f".{meta_path.name}.{os.getpid()}.tmp")
            tmp_m.write_text(canonical_json(local_rec) + "\n", encoding="utf-8")
            os.replace(tmp_m, meta_path)

        lease = acquire_image_lease(leases_dir, img_id)
        built["cache_status"] = "MISS_BUILT"
        built["cache_key"] = cache_key
        built["image_tag"] = img_id
        built["lease"] = lease
        return built


def _active_containers_for_image(runtime: str, image_id: str) -> list[str]:
    proc = subprocess.run(
        [runtime, "ps", "-aq", "--filter", f"ancestor={image_id}"],
        capture_output=True, text=True,
    )
    if proc.returncode != 0:
        return ["unknown-ps-error"]
    return [ln.strip() for ln in proc.stdout.splitlines() if ln.strip()]


def prune_local_cache(
    *,
    runtime: str = "docker",
    cache_root: Path | None = None,
    keep_per_engine: int = 2,
    shared_lock_dir: Path | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Safely prune stale cached engine images while NEVER touching active containers or live leases.

    Fail-closed: refuses to prune Docker when daemon-scoped shared lock/leases dir is unavailable.
    """
    require(keep_per_engine >= 1, "keep_per_engine must be >= 1")
    croot = Path(cache_root) if cache_root is not None else (Path.home() / ".cache" / "osb-images")
    lock_path, leases_dir, shared_ok = resolve_lock_and_lease_paths(
        runtime, croot, shared_lock_dir=shared_lock_dir,
    )
    if runtime == "docker" and not shared_ok:
        raise PermissionError(
            f"refusing Docker cache prune without shared daemon lock/lease dir ({lock_path.parent})"
        )

    kept: list[str] = []
    removed: list[str] = []
    skipped_active: list[str] = []

    with _global_cache_lock(lock_path):
        meta_dir = croot / "meta"
        if not meta_dir.is_dir():
            return {"kept": [], "removed": [], "skipped_active": [], "dry_run": dry_run}
        by_engine: dict[str, list[tuple[int, Path, dict[str, Any]]]] = {}
        for mp in sorted(meta_dir.glob("*.json")):
            try:
                rec = strict_json_loads(mp.read_text(encoding="utf-8"))
                eid = str(rec.get("engine_id") or "")
                ts = int(rec.get("created_at") or 0)
                if eid:
                    by_engine.setdefault(eid, []).append((ts, mp, rec))
            except Exception:
                continue

        for eid, items in sorted(by_engine.items()):
            items.sort(key=lambda x: (x[0], x[1].name), reverse=True)
            for idx, (_ts, mp, rec) in enumerate(items):
                img_id = str(rec.get("image_id") or "")
                if idx < keep_per_engine:
                    kept.append(img_id or mp.stem)
                    continue
                if not img_id:
                    if not dry_run:
                        mp.unlink(missing_ok=True)
                    removed.append(mp.stem)
                    continue
                if is_image_leased(leases_dir, img_id, cleanup_stale=not dry_run):
                    skipped_active.append(img_id)
                    continue
                if _active_containers_for_image(runtime, img_id):
                    skipped_active.append(img_id)
                    continue
                if not dry_run:
                    subprocess.run([runtime, "rmi", img_id], capture_output=True, text=True)
                    mp.unlink(missing_ok=True)
                removed.append(img_id)

    return {
        "kept": kept,
        "removed": removed,
        "skipped_active": skipped_active,
        "dry_run": dry_run,
    }


# ---------------------------------------------------------------------------
# Private S3 Cache Signing, Verification & Recovery Classification
# ---------------------------------------------------------------------------

def load_hmac_keyring(keyring_path: Path) -> dict[str, Any]:
    """Load chmod-600 HMAC keyring JSON ({active_key_id, keys: {key_id: hex_secret}})."""
    require(keyring_path.is_file(), f"HMAC keyring missing: {keyring_path}")
    mode = keyring_path.stat().st_mode & 0o777
    require((mode & 0o077) == 0, f"HMAC keyring {keyring_path} has overly permissive mode {oct(mode)}; require 0600")
    data = strict_json_loads(keyring_path.read_text(encoding="utf-8"))
    require(isinstance(data, dict), "keyring must be a JSON object")
    active_id = data.get("active_key_id")
    keys = data.get("keys")
    require(isinstance(active_id, str) and bool(active_id), "keyring missing active_key_id")
    require(isinstance(keys, dict) and active_id in keys, "keyring missing active_key_id in keys")
    for kid, hex_val in keys.items():
        require(isinstance(kid, str) and bool(kid), "invalid key_id")
        raw = bytes.fromhex(str(hex_val))
        require(len(raw) >= 32, f"HMAC key {kid!r} must be >= 32 bytes")
    return data


def sign_cache_meta(meta_body: dict[str, Any], keyring: dict[str, Any]) -> dict[str, Any]:
    """Sign canonical S3 index metadata with domain-separated HMAC-SHA256 + key_id."""
    active_id = keyring["active_key_id"]
    secret = bytes.fromhex(keyring["keys"][active_id])
    body = {k: v for k, v in meta_body.items() if k not in ("hmac_sha256", "hmac_key_id")}
    body["hmac_key_id"] = active_id
    msg = HMAC_DOMAIN_PREFIX + canonical_json(body).encode("utf-8")
    sig = hmac.new(secret, msg, hashlib.sha256).hexdigest()
    return {**body, "hmac_sha256": sig}


def verify_cache_meta(signed_meta: dict[str, Any], keyring: dict[str, Any]) -> bool:
    """Verify domain-separated canonical HMAC-SHA256 using active or retired key_id."""
    if not isinstance(signed_meta, dict):
        return False
    kid = signed_meta.get("hmac_key_id")
    got_sig = signed_meta.get("hmac_sha256")
    if not isinstance(kid, str) or not isinstance(got_sig, str):
        return False
    hex_secret = (keyring.get("keys") or {}).get(kid)
    if not isinstance(hex_secret, str):
        return False
    try:
        secret = bytes.fromhex(hex_secret)
    except ValueError:
        return False
    body = {k: v for k, v in signed_meta.items() if k != "hmac_sha256"}
    msg = HMAC_DOMAIN_PREFIX + canonical_json(body).encode("utf-8")
    expected = hmac.new(secret, msg, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, got_sig)


def classify_s3_cache_state(
    signed_meta: dict[str, Any] | None,
    *,
    keyring: dict[str, Any],
    blob_exists_and_valid: bool,
    now_ts: int | None = None,
    ttl_days: int = DEFAULT_CACHE_TTL_DAYS,
) -> str:
    """Explicit state machine separating tampered index vs authenticated repair vs clean miss."""
    if signed_meta is None:
        return "MISS_PUT_IF_NONE_MATCH"
    if not verify_cache_meta(signed_meta, keyring):
        return "HMAC_INVALID"
    if not blob_exists_and_valid:
        return "REPAIR_WITH_ETAG"
    now = int(time.time()) if now_ts is None else int(now_ts)
    created = int(signed_meta.get("created_at", 0))
    if created <= 0 or (now - created) > ttl_days * 86400:
        return "REFRESH_WITH_ETAG"
    return "HIT"


def verify_s3_bucket_private(aws_profile: str, bucket: str) -> dict[str, bool]:
    """Fail-closed check that all 4 S3 BlockPublicAccess flags are enabled on the cache bucket."""
    raw = subprocess.check_output(
        ["aws", "--profile", aws_profile, "s3api", "get-public-access-block",
         "--bucket", bucket, "--output", "json"],
        text=True, timeout=30,
    )
    cfg = strict_json_loads(raw).get("PublicAccessBlockConfiguration") or {}
    flags = {
        k: bool(cfg.get(k))
        for k in ("BlockPublicAcls", "IgnorePublicAcls", "BlockPublicPolicy", "RestrictPublicBuckets")
    }
    require(all(flags.values()), f"S3 cache bucket {bucket!r} is not fully private: {flags}")
    return flags


def write_s3_cache_plan(plan_path: Path, plan_obj: dict[str, Any]) -> None:
    """Atomically write guest cache plan (presigned URLs) with mode 0600 (never argv/logs)."""
    plan_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_p = plan_path.with_name(f".{plan_path.name}.{os.getpid()}.tmp")
    fd = os.open(str(tmp_p), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(canonical_json(plan_obj) + "\n")
    except Exception:
        tmp_p.unlink(missing_ok=True)
        raise
    os.chmod(tmp_p, 0o600)
    os.replace(tmp_p, plan_path)
