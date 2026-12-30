"""v0.1.2/v0.2 Host-Side Container Runner (zero-trust simulator boundary, hardened).

Host owns ALL lifecycle & measurement invariants (audited across 3-party code review):
- Adapter & Layer-2 MODEL_LICENSES.toml verification (may_run & may_publish required)
- SwapTotal == 0 assertion before calibration and before every timed block
- External time.monotonic_ns() stopwatch + /proc/stat steal_pct delta over exact parsed cpuset
- Optional RO-mounted host static osb-exec wrapper using a SEPARATE /work/meta directory
  (pre-fork O_CREAT|O_EXCL|O_NOFOLLOW|O_CLOEXEC FD; fails closed INFRA_INVALID on missing/tampered
  meta or wall mismatch; ignored on timeout; NEVER silently falls back to outer wall)
- Explicit thread env caps (OMP/RAYON/OPENBLAS/MKL_NUM_THREADS) to forbid oversubscription
- Resource isolation: --network=none, --cpuset-cpus, --memory=12g --memory-swap=12g
- Deferred container removal: inspect State.OOMKilled + cgroup memory.events/memory.peak/cpu.stat
  BEFORE `rm -f` in finally
- Safe raw file opening: O_RDONLY | O_NOFOLLOW | O_NONBLOCK + regular file + max_raw_bytes cap
- Multi-engine resume key includes pair_id
- Broken engine isolation: marks failing contestant STALE without blocking others
- O(E) pairwise AB/BA/BA/AB scheduling against frozen anchor (ngspice-47) ONLY
"""
# SPDX-License-Identifier: Apache-2.0
from dataclasses import dataclass
import errno
import hashlib
import hmac
import json
import math
import os
from pathlib import Path
import re
import secrets
import stat
import statistics
import subprocess
import tempfile
import time
import tomllib

ANCHOR_ENGINE = "ngspice-47"
DEFAULT_MEMORY_LIMIT = "12g"
DEFAULT_MAX_RAW_BYTES = 2 * 1024 * 1024 * 1024  # 2 GiB safety cap
STARTUP_OVERHEAD_MAX_FRAC = 0.05


def _valid_id(value):
    return isinstance(value, str) and bool(value.strip())


def assert_swap_zero(meminfo="/proc/meminfo"):
    for line in Path(meminfo).read_text().splitlines():
        if line.startswith("SwapTotal:"):
            kib = int(line.split()[1])
            if kib != 0:
                raise RuntimeError(f"SwapTotal must be 0, found {kib} kB")
            return
    raise RuntimeError("SwapTotal missing from /proc/meminfo")


def read_boot_id(path="/proc/sys/kernel/random/boot_id"):
    val = Path(path).read_text().strip()
    if not _valid_id(val):
        raise RuntimeError("empty boot_id")
    return val


def parse_cpuset(spec):
    """Parse Linux cpuset specification (e.g. '0', '0-7', '4-7', '0,2,4-5') -> set of 'cpuN'."""
    cpus = set()
    for part in str(spec).split(","):
        part = part.strip()
        if not part:
            continue
        if "-" in part:
            lo_s, hi_s = part.split("-", 1)
            lo, hi = int(lo_s), int(hi_s)
            if lo < 0 or hi < lo:
                raise ValueError(f"invalid cpuset range: {part!r}")
            for i in range(lo, hi + 1):
                cpus.add(f"cpu{i}")
        else:
            idx = int(part)
            if idx < 0:
                raise ValueError(f"invalid cpu index: {part!r}")
            cpus.add(f"cpu{idx}")
    if not cpus:
        raise ValueError(f"empty cpuset: {spec!r}")
    return cpus


def cpu_ticks(threads_or_cpuset, stat_path="/proc/stat"):
    if isinstance(threads_or_cpuset, int):
        cpus = {f"cpu{i}" for i in range(threads_or_cpuset)}
    else:
        cpus = parse_cpuset(threads_or_cpuset)
    total = steal = 0
    for line in Path(stat_path).read_text().splitlines():
        parts = line.split()
        if parts and parts[0] in cpus:
            vals = [int(x) for x in parts[1:9]]
            total += sum(vals)
            steal += vals[7]
            cpus.remove(parts[0])
    if cpus:
        raise RuntimeError(f"pinned CPUs missing from {stat_path}: {sorted(cpus)}")
    return total, steal


def steal_delta_pct(before, after):
    dt = after[0] - before[0]
    return 100.0 * (after[1] - before[1]) / dt if dt > 0 else 0.0


def open_raw_safely(raw_path, *, max_bytes=DEFAULT_MAX_RAW_BYTES):
    """Open out.raw with O_NOFOLLOW|O_NONBLOCK (blocks symlinks & FIFOs), verify regular file & cap."""
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        fd = os.open(str(raw_path), flags)
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            raise ValueError("out.raw is a symlink (forbidden)") from exc
        if exc.errno == errno.ENXIO:
            raise ValueError("out.raw is a FIFO/special file (forbidden)") from exc
        raise
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise ValueError("out.raw is not a regular file")
        if st.st_size > max_bytes:
            raise ValueError(f"out.raw exceeds max_bytes ({st.st_size} > {max_bytes})")
        return os.fdopen(fd, "rb")
    except Exception:
        os.close(fd)
        raise


def parse_cgroup_cpu_stat(text):
    """Parse cgroup v2 cpu.stat usage_usec -> seconds (float) or None."""
    for line in text.splitlines():
        parts = line.split()
        if len(parts) == 2 and parts[0] == "usage_usec":
            return int(parts[1]) / 1e6
    return None


def inspect_container_resources(runtime, cname):
    """Inspect stopped container for OOMKilled + cgroup memory.events/memory.peak/cpu.stat."""
    oom_killed = False
    peak_rss_bytes = None
    cpu_s = None
    exit_code = None
    try:
        p = subprocess.run([runtime, "inspect", cname], capture_output=True, text=True,
                           errors="replace", timeout=15)
        if p.returncode == 0:
            data = json.loads(p.stdout)
            info = data[0] if isinstance(data, list) and data else (data if isinstance(data, dict) else {})
            st = info.get("State") or {}
            oom_killed = bool(st.get("OOMKilled", False))
            if "ExitCode" in st:
                exit_code = int(st["ExitCode"])
            # Strictly inspect THIS container's own CgroupPath ONLY (NEVER fallback to HostConfig.CgroupParent / user.slice!)
            cg_path = st.get("CgroupPath")
            if cg_path:
                cg = Path(cg_path)
                if not cg.is_absolute():
                    cg = Path("/sys/fs/cgroup") / cg_path.lstrip("/")
                if cg.is_dir():
                    ev_file = cg / "memory.events"
                    if ev_file.is_file():
                        for line in ev_file.read_text().splitlines():
                            parts = line.split()
                            if len(parts) == 2 and parts[0] == "oom_kill" and int(parts[1]) > 0:
                                oom_killed = True
                    pk_file = cg / "memory.peak"
                    if pk_file.is_file():
                        peak_rss_bytes = int(pk_file.read_text().strip())
                    cpu_file = cg / "cpu.stat"
                    if cpu_file.is_file():
                        cpu_s = parse_cgroup_cpu_stat(cpu_file.read_text())
    except Exception:
        pass
    return {
        "oom_killed": oom_killed,
        "peak_rss_bytes": peak_rss_bytes,
        "cpu_s": cpu_s,
        "exit_code": exit_code,
    }


def remove_container_best_effort(runtime, cname):
    try:
        subprocess.run([runtime, "rm", "-f", cname], capture_output=True, timeout=15)
    except Exception:
        pass


@dataclass(frozen=True)
class AdapterSpec:
    engine_id: str
    adapter_version: str
    license_engine: str
    model_backend: str
    supports_threads: tuple
    supports_pdks: tuple
    directory: Path
    image_ref: str
    image_digest: str | None = None


def load_adapter(adapter_dir, *, image_ref=None, image_digest=None):
    """Load & audit simulators/<engine>/{adapter.toml, MODEL_LICENSES.toml}."""
    d = Path(adapter_dir)
    meta = tomllib.loads((d / "adapter.toml").read_text())
    for key in ("engine_id", "adapter_version", "license_engine", "model_backend",
                "supports_threads", "supports_pdks"):
        if key not in meta:
            raise ValueError(f"{d}: adapter.toml missing {key}")

    lic_path = d / "MODEL_LICENSES.toml"
    if meta["engine_id"] != "_canary":
        if not lic_path.is_file():
            raise ValueError(f"{d}: missing MODEL_LICENSES.toml")
        lic_data = tomllib.loads(lic_path.read_text())
        models = lic_data.get("models") or []
        if not models:
            raise ValueError(f"{d}: MODEL_LICENSES.toml has zero [[models]] entries")
        for m in models:
            if not m.get("may_run") or not m.get("may_publish"):
                raise ValueError(
                    f"{d}: model {m.get('name')!r} disallowed (may_run={m.get('may_run')}, "
                    f"may_publish={m.get('may_publish')})"
                )

    slug = re.sub(r"[^a-z0-9]+", "-", meta["engine_id"].lower()).strip("-")
    return AdapterSpec(
        engine_id=meta["engine_id"],
        adapter_version=meta["adapter_version"],
        license_engine=meta["license_engine"],
        model_backend=meta["model_backend"],
        supports_threads=tuple(meta["supports_threads"]),
        supports_pdks=tuple(meta["supports_pdks"]),
        directory=d,
        image_ref=image_ref or f"osb-{slug}:latest",
        image_digest=image_digest,
    )


def resolve_image_digest(runtime, image_ref):
    """Resolve immutable image digest/ID via runtime inspect (returns str or None)."""
    try:
        p = subprocess.run(
            [runtime, "image", "inspect", image_ref],
            capture_output=True, text=True, errors="replace", timeout=15,
        )
        if p.returncode == 0:
            data = json.loads(p.stdout)
            info = data[0] if isinstance(data, list) and data else (data if isinstance(data, dict) else {})
            digests = info.get("RepoDigests") or []
            if digests and isinstance(digests[0], str) and digests[0].strip():
                return digests[0].strip()
            img_id = info.get("Id")
            if isinstance(img_id, str) and img_id.strip():
                return img_id.strip() if img_id.startswith("sha256:") else f"sha256:{img_id.strip()}"
    except Exception:
        pass
    return None


def build_container_cmd(runtime, spec, *, deck_path, out_dir, home_dir, pdk_dir=None,
                        threads=1, setting="default", memory_limit=DEFAULT_MEMORY_LIMIT,
                        container_name=None, remove_on_exit=False, cpuset=None,
                        exec_wrapper_path=None, meta_dir=None, exec_nonce=None,
                        subcommand=None, scale_m=None):
    if threads not in spec.supports_threads:
        raise ValueError(f"{spec.engine_id} does not support {threads}T (allowed: {spec.supports_threads})")
    cpus = cpuset if cpuset is not None else ("0" if threads == 1 else f"0-{threads - 1}")
    parse_cpuset(cpus)  # validate syntax early
    t_str = str(threads)
    cmd = [runtime, "run"]
    if remove_on_exit:
        cmd.append("--rm")
    if runtime == "podman":
        cmd.extend(["--security-opt", "label=disable"])
    cmd.extend([
        "--network=none",
        f"--cpuset-cpus={cpus}",
        f"--memory={memory_limit}",
        f"--memory-swap={memory_limit}",
        "-e", "HOME=/work/home",
        "-e", f"OMP_NUM_THREADS={t_str}",
        "-e", f"RAYON_NUM_THREADS={t_str}",
        "-e", f"OPENBLAS_NUM_THREADS={t_str}",
        "-e", f"MKL_NUM_THREADS={t_str}",
        "-v", f"{Path(deck_path).resolve()}:/work/deck.sp:ro",
        "-v", f"{Path(home_dir).resolve()}:/work/home",
        "-v", f"{Path(out_dir).resolve()}:/work/out",
    ])
    if container_name:
        cmd.extend(["--name", container_name])
    if pdk_dir is not None:
        pdk_root = Path(pdk_dir).resolve()
        # Data-isolation: mount ONLY the PDK subdir (e.g. sky130A) when present so containers
        # running KNOWN decks can never read UNSEEN .sp netlists from the parent inputs directory.
        sky_sub = pdk_root / "sky130A"
        if sky_sub.is_dir():
            cmd.extend(["-v", f"{sky_sub}:/pdk/sky130A:ro"])
        else:
            cmd.extend(["-v", f"{pdk_root}:/pdk:ro"])
    if exec_wrapper_path is not None:
        mdir = Path(meta_dir).resolve() if meta_dir is not None else Path(out_dir).resolve()
        if exec_nonce is not None:
            cmd.extend(["-e", f"OSB_EXEC_NONCE={exec_nonce}"])
        cmd.extend([
            "-v", f"{Path(exec_wrapper_path).resolve()}:/usr/local/bin/osb-exec:ro",
            "-v", f"{mdir}:/work/meta",
            "--entrypoint", "/usr/local/bin/osb-exec",
        ])
    run_image = (
        spec.image_digest
        if (spec.image_digest and ("sha256:" in str(spec.image_digest)))
        else spec.image_ref
    )
    cmd.append(run_image)
    if exec_wrapper_path is not None:
        cmd.extend(["--meta", "/work/meta/exec.json", "/usr/local/bin/osb-adapter-run"])
    cmd.extend(["--deck", "/work/deck.sp", "--raw", "/work/out/out.raw", "--threads", t_str])
    if spec.engine_id != "_canary":
        cmd.extend(["--setting", setting])
    if subcommand is not None and spec.engine_id == "zams":
        cmd.extend(["--subcommand", str(subcommand)])
    if scale_m is not None and spec.engine_id == "xyce":
        cmd.extend(["--scale-m", str(scale_m)])
    return cmd


def measure_container_startup_overhead(runtime, spec, *, repeats=3):
    """Measure median container launch/teardown overhead via entrypoint true no-op."""
    run_image = (
        spec.image_digest
        if (spec.image_digest and ("sha256:" in str(spec.image_digest)))
        else spec.image_ref
    )
    samples = []
    for _ in range(repeats):
        t0 = time.monotonic_ns()
        cmd = [runtime, "run", "--rm"]
        if runtime == "podman":
            cmd.extend(["--security-opt", "label=disable"])
        cmd.extend(["--network=none", "--entrypoint", "true", run_image])
        subprocess.run(cmd, capture_output=True, timeout=30)
        samples.append((time.monotonic_ns() - t0) / 1e9)
    return statistics.median(samples) if samples else 0.0


def classify_container_outcome(rc, timed_out, *, oom_killed=False, io_exc=None, work_dir=None):
    """Map container/host outcome to locked status taxonomy (host OS errors only for ENOSPC)."""
    if io_exc is not None:
        if getattr(io_exc, "errno", None) == errno.ENOSPC:
            return "INFRA_INVALID", "disk full (ENOSPC)"
        return "INFRA_INVALID", f"host spawn/io error: {io_exc}"
    if work_dir is not None and rc not in (0, None):
        try:
            sv = os.statvfs(str(work_dir))
            if sv.f_bavail * sv.f_frsize < 4 * 1024 * 1024:
                return "INFRA_INVALID", "disk full (<4 MiB free)"
        except OSError:
            pass
    if oom_killed:
        return "RESOURCE_LIMIT", "cgroup memory limit (OOM kill)"
    if timed_out:
        return "TIMEOUT", "external deadline"
    if rc == 125:
        return "INFRA_INVALID", "container runtime error (exit 125)"
    if rc != 0:
        return "CRASH", f"container exit {rc}"
    return None, None


def resume_key_multi_engine(row):
    """Uniquely identify a run row across multi-engine anchor-paired campaigns (includes pair_id)."""
    return (
        row["deck_id"],
        row["engine_id"],
        row["setting"],
        row["threads"],
        row.get("stage", 2),
        row.get("pair_id") if row.get("stage", 2) == 2 else None,
        row["repeat"],
    )


def validate_exec_meta(meta, *, outer_wall_s, rc, max_overhead_s=2.0, expected_nonce=None):
    """Validate host-owned osb-exec telemetry; fail closed on missing/inconsistent/forged values."""
    if not isinstance(meta, dict):
        return False, "missing or invalid osb-exec metadata"
    if expected_nonce is not None:
        got = meta.get("nonce")
        if (not isinstance(got, str) or not got.isascii()
                or not isinstance(expected_nonce, str) or not expected_nonce.isascii()
                or not hmac.compare_digest(got.encode("ascii"), expected_nonce.encode("ascii"))):
            return False, "osb-exec nonce mismatch (possible tampering)"
    ew = meta.get("exec_wall_s")
    if not isinstance(ew, (int, float)) or isinstance(ew, bool) or not math.isfinite(ew) or ew <= 0:
        return False, "nonfinite or nonpositive exec_wall_s"
    if ew > outer_wall_s + 0.05:
        return False, f"exec_wall_s ({ew:.3f}s) exceeds outer_wall_s ({outer_wall_s:.3f}s)"
    if (outer_wall_s - ew) > max_overhead_s:
        return False, f"excessive outer-vs-exec gap ({outer_wall_s - ew:.3f}s > {max_overhead_s:.3f}s)"
    if isinstance(meta.get("exit_code"), bool) or meta.get("exit_code") != rc:
        return False, f"exec exit_code mismatch ({meta.get('exit_code')} != {rc})"
    cpu_v = meta.get("cpu_s")
    if cpu_v is not None and (isinstance(cpu_v, bool) or not isinstance(cpu_v, (int, float)) or not math.isfinite(cpu_v) or cpu_v < 0):
        return False, "invalid cpu_s in osb-exec meta"
    pk_v = meta.get("peak_rss_bytes")
    if pk_v is not None and (isinstance(pk_v, bool) or not isinstance(pk_v, int) or pk_v <= 0):
        return False, "invalid peak_rss_bytes in osb-exec meta"
    oom_v = meta.get("cgroup_oom_kill")
    if oom_v is not None and (isinstance(oom_v, bool) or not isinstance(oom_v, int) or oom_v < -1):
        return False, "invalid cgroup_oom_kill in osb-exec meta"
    return True, None


def _read_tail_text(file_obj, max_bytes=65536):
    file_obj.flush()
    file_obj.seek(0, os.SEEK_END)
    size = file_obj.tell()
    file_obj.seek(max(0, size - max_bytes))
    return file_obj.read().decode("utf-8", errors="replace")


def run_container_once(spec, deck_path, *, threads=1, setting="default", timeout_s=600,
                       pdk_dir=None, runtime="podman", memory_limit=DEFAULT_MEMORY_LIMIT,
                       work_parent=None, read_raw_fn=None, archive_zst_path=None,
                       enforce_swap_zero=True, max_raw_bytes=DEFAULT_MAX_RAW_BYTES,
                       startup_overhead_s=None, cpuset=None, exec_wrapper_path=None,
                       subcommand=None, scale_m=None):
    """Execute one container invocation under host-owned timing, cgroup inspect, and safe raw I/O."""
    if enforce_swap_zero:
        assert_swap_zero()

    with tempfile.TemporaryDirectory(dir=work_parent) as tmp:
        base = Path(tmp)
        home_dir = base / "home"
        out_dir = base / "out"
        meta_dir = base / "meta"
        home_dir.mkdir()
        out_dir.mkdir()
        meta_dir.mkdir(mode=0o700)
        cpus = cpuset if cpuset is not None else ("0" if threads == 1 else f"0-{threads - 1}")
        slug = re.sub(r"[^a-z0-9]+", "-", spec.engine_id.lower()).strip("-")
        cname = f"osb-{slug}-{time.monotonic_ns()}"
        exec_nonce = secrets.token_hex(16) if exec_wrapper_path is not None else None
        cmd = build_container_cmd(
            runtime, spec, deck_path=deck_path, out_dir=out_dir, home_dir=home_dir,
            pdk_dir=pdk_dir, threads=threads, setting=setting,
            memory_limit=memory_limit, container_name=cname, remove_on_exit=False,
            cpuset=cpus, exec_wrapper_path=exec_wrapper_path, meta_dir=meta_dir,
            exec_nonce=exec_nonce, subcommand=subcommand, scale_m=scale_m,
        )

        ticks_before = None
        try:
            ticks_before = cpu_ticks(cpus)
        except Exception:
            pass

        t0 = time.monotonic_ns()
        timed_out = False
        io_exc = None
        stderr = ""
        rc = None
        inspected = {"oom_killed": False, "peak_rss_bytes": None, "cpu_s": None, "exit_code": None}
        with tempfile.TemporaryFile(dir=base) as err_fh:
            try:
                try:
                    proc = subprocess.run(
                        cmd, stdout=subprocess.DEVNULL, stderr=err_fh, timeout=timeout_s
                    )
                    rc = proc.returncode
                except subprocess.TimeoutExpired:
                    timed_out = True
                    rc = -9
                    subprocess.run([runtime, "kill", cname], capture_output=True, timeout=15)
                except OSError as exc:
                    io_exc = exc
                    rc = -1
                    stderr = str(exc)
                outer_wall_s = (time.monotonic_ns() - t0) / 1e9
                inspected = inspect_container_resources(runtime, cname)
            finally:
                remove_container_best_effort(runtime, cname)
            if not stderr:
                stderr = _read_tail_text(err_fh, max_bytes=65536)

        steal_pct = None
        if ticks_before is not None:
            try:
                steal_pct = steal_delta_pct(ticks_before, cpu_ticks(cpus))
            except Exception:
                pass

        # Read & strictly validate osb-exec metadata BEFORE trusting ANY field (including cgroup_oom_kill!)
        raw_meta = None
        meta_err = None
        ok_meta = False
        v_err = None
        if exec_wrapper_path is not None and not timed_out:
            meta_path = meta_dir / "exec.json"
            try:
                with open_raw_safely(meta_path, max_bytes=65536) as mf:
                    parsed = json.loads(mf.read().decode("utf-8"))
                if not isinstance(parsed, dict):
                    meta_err = "osb-exec meta is not a JSON object"
                else:
                    raw_meta = parsed
            except Exception as exc:
                meta_err = f"osb-exec meta read failed: {exc}"
            max_ov = max(2.0, 3.0 * (startup_overhead_s or 0.5))
            ok_meta, v_err = (False, meta_err) if meta_err else validate_exec_meta(
                raw_meta, outer_wall_s=outer_wall_s, rc=rc,
                max_overhead_s=max_ov, expected_nonce=exec_nonce,
            )

        exec_meta = raw_meta if ok_meta else None

        oom_killed = bool(inspected.get("oom_killed"))
        if exec_meta is not None and isinstance(exec_meta.get("cgroup_oom_kill"), int) and exec_meta["cgroup_oom_kill"] > 0:
            oom_killed = True

        status, reason = classify_container_outcome(
            rc, timed_out, oom_killed=oom_killed, io_exc=io_exc, work_dir=base
        )

        wall_s = outer_wall_s
        if status == "INFRA_INVALID":
            wall_s = None
        elif exec_wrapper_path is not None and not timed_out:
            if ok_meta:
                wall_s = float(exec_meta["exec_wall_s"])
            elif status != "RESOURCE_LIMIT":
                # Missing/tampered/wrapper-failure meta is ALWAYS INFRA_INVALID (never CRASH, never outer wall!)
                status, reason = "INFRA_INVALID", v_err
                wall_s = None

        plot = None
        raw_path = out_dir / "out.raw"
        if status is None:
            try:
                with open_raw_safely(raw_path, max_bytes=max_raw_bytes) as fh:
                    raw_bytes = fh.read()
                if archive_zst_path is not None:
                    subprocess.run(
                        ["zstd", "-q", "-f", "-", "-o", str(archive_zst_path)],
                        input=raw_bytes, check=True,
                    )
                if read_raw_fn is not None:
                    plot = read_raw_fn(raw_path)
            except OSError as exc:
                raw_wrong_errnos = {errno.ENOENT, errno.ELOOP, errno.ENXIO, errno.EISDIR, errno.ENOTDIR}
                if getattr(exc, "errno", None) in raw_wrong_errnos:
                    # Missing/symlink/special out.raw after exit 0 is simulator WRONG
                    status, reason = "WRONG", str(exc)
                else:
                    # Host I/O errors (ENOSPC, EIO, EMFILE, etc.) are INFRA_INVALID
                    status, reason = "INFRA_INVALID", f"host raw I/O error: {exc}"
                    wall_s = None
            except Exception as exc:
                status, reason = "WRONG", str(exc)
            finally:
                if raw_path.is_symlink() or raw_path.exists():
                    raw_path.unlink()

        cpu_s = inspected.get("cpu_s")
        if (cpu_s is None and isinstance(exec_meta, dict)
                and isinstance(exec_meta.get("cpu_s"), (int, float))
                and not isinstance(exec_meta.get("cpu_s"), bool)):
            cpu_s = float(exec_meta["cpu_s"])
        peak_rss_bytes = inspected.get("peak_rss_bytes")
        if (peak_rss_bytes is None and isinstance(exec_meta, dict)
                and isinstance(exec_meta.get("peak_rss_bytes"), int)
                and not isinstance(exec_meta.get("peak_rss_bytes"), bool)
                and exec_meta["peak_rss_bytes"] > 0):
            peak_rss_bytes = int(exec_meta["peak_rss_bytes"])

        flags = []
        if exec_wrapper_path is None and startup_overhead_s is not None and wall_s is not None and wall_s > 0 and startup_overhead_s > STARTUP_OVERHEAD_MAX_FRAC * wall_s:
            flags.append("SHORT_DECK_OVERHEAD")

        effective_cores = (cpu_s / wall_s) if (cpu_s is not None and wall_s is not None and wall_s > 0) else None

        return {
            "engine_id": spec.engine_id,
            "adapter_version": spec.adapter_version,
            "image_digest": spec.image_digest,
            "model_backend": spec.model_backend,
            "threads": threads,
            "setting": setting,
            "wall_s": wall_s,
            "outer_wall_s": outer_wall_s,
            "cpu_s": cpu_s,
            "effective_cores": effective_cores,
            "startup_overhead_s": startup_overhead_s,
            "peak_rss_bytes": peak_rss_bytes,
            "oom_killed": oom_killed,
            "steal_pct": steal_pct,
            "overhead_flags": flags,
            "exit_code": rc,
            "timed_out": timed_out,
            "status": status,
            "reason": reason,
            "stderr_tail": stderr.splitlines()[-5:],
        }, plot


def probe_engines_with_stale_isolation(specs, probe_fn):
    """Run health/build probe per engine. A broken contestant becomes STALE without blocking others."""
    healthy = []
    stale = {}
    for spec in specs:
        try:
            ok, msg = probe_fn(spec)
            if ok:
                healthy.append(spec)
            else:
                if spec.engine_id == ANCHOR_ENGINE:
                    raise RuntimeError(f"frozen anchor {ANCHOR_ENGINE} unhealthy: {msg}")
                stale[spec.engine_id] = msg or "probe failed"
        except Exception as exc:
            if spec.engine_id == ANCHOR_ENGINE:
                raise
            stale[spec.engine_id] = str(exc)
    return healthy, stale


def abba_flipped(seed, repeat):
    """Return True iff the pair order is reversed for exact AB/BA/BA/AB (repeat 0 is warmup)."""
    if repeat <= 0:
        return bool(seed & 1)
    flip = ((repeat - 1) % 4) in (1, 2)
    return flip ^ bool(seed & 1)


def pairwise_anchor_schedule(deck_id, deck_sha256, contestants, repeats=4, *, run_id, boot_id, threads=8):
    """Generate O(E) pairwise AB/BA/BA/AB blocks: each contestant paired directly with ANCHOR_ENGINE."""
    seed = int(deck_sha256, 16) & 1
    plans = []
    for eng in contestants:
        if eng == ANCHOR_ENGINE:
            continue
        pair_id = hashlib.sha256(
            f"{run_id}|{boot_id}|{deck_id}|{threads}|{ANCHOR_ENGINE}|{eng}".encode()
        ).hexdigest()[:16]
        blocks = []
        for rep in range(repeats + 1):
            pair = (ANCHOR_ENGINE, eng)
            ordered = pair[::-1] if abba_flipped(seed, rep) else pair
            blocks.append({"block": rep, "repeat": rep, "order": list(ordered)})
        plans.append({"anchor": ANCHOR_ENGINE, "contestant": eng, "pair_id": pair_id, "blocks": blocks})
    return plans


def render_multi_engine_markdown(rows, stale_engines=None, *, expected_repeats=4):
    """Render direct `engine vs ngspice-47` ratios ONLY; requires complete PASS + OK timing blocks."""
    lines = [
        "# Multi-Engine Paired Scoreboard (v0.1.2+ O(E) Anchor-Paired)",
        "",
        "Direct same-VM `ngspice-47 / contestant` ratios ONLY. "
        "Transitive contestant-vs-contestant comparisons across separate anchor blocks are forbidden.",
    ]
    if stale_engines:
        lines += ["", "## STALE Engines (isolated; did not block healthy engines)"]
        for eng, reason in sorted(stale_engines.items()):
            lines.append(f"- `{eng}`: STALE — {reason}")

    by_pair = {}
    for r in rows:
        if r.get("stage", 2) != 2 or r.get("repeat", 0) <= 0:
            continue
        k = (r["deck_id"], r["threads"], r["pair_id"])
        by_pair.setdefault(k, []).append(r)

    req_reps = list(range(1, expected_repeats + 1))
    lines += [
        "",
        "|Deck|Threads|Contestant|Anchor Status|Contestant Status|ngspice-47 / Contestant|",
        "|---|---|---|---|---|---|",
    ]
    for (deck_id, threads, pair_id), grp in sorted(by_pair.items()):
        insts = {r.get("instance", {}).get("id") for r in grp}
        boots = {r.get("instance", {}).get("boot_id") for r in grp}
        if len(insts) != 1 or not _valid_id(next(iter(insts))) or len(boots) != 1 or not _valid_id(next(iter(boots))):
            raise ValueError(f"unpaired host/boot inside pair {pair_id}")
        engines = sorted({r["engine_id"] for r in grp})
        contestants = [e for e in engines if e != ANCHOR_ENGINE]
        if len(contestants) != 1 or ANCHOR_ENGINE not in engines:
            raise ValueError(f"pair {pair_id} must contain {ANCHOR_ENGINE} + exactly 1 contestant, got {engines}")
        cont = contestants[0]
        ga = [r for r in grp if r["engine_id"] == ANCHOR_ENGINE]
        gb = [r for r in grp if r["engine_id"] == cont]
        sa = "PASS" if all(r["status"] == "PASS" for r in ga) else next(r["status"] for r in ga if r["status"] != "PASS")
        sb = "PASS" if all(r["status"] == "PASS" for r in gb) else next(r["status"] for r in gb if r["status"] != "PASS")
        complete = (sorted(r["repeat"] for r in ga) == req_reps and sorted(r["repeat"] for r in gb) == req_reps)
        t_statuses = {r.get("timing_status") for r in grp}
        timing_ok = (t_statuses == {"OK"})
        ratio = "—"
        if sa == sb == "PASS" and complete and timing_ok:
            wa = statistics.median(r["wall_s"] for r in ga)
            wb = statistics.median(r["wall_s"] for r in gb)
            ratio = f"{wa / wb:.3f}×"
        elif sa == sb == "PASS" and not complete:
            ratio = "INCOMPLETE"
        elif sa == sb == "PASS" and not timing_ok:
            if "INVALID" in t_statuses or None in t_statuses:
                ratio = "INVALID"
            else:
                ratio = "NOISY"
        lines.append(f"|{deck_id}|{threads}T|{cont}|{sa}|{sb}|{ratio}|")
    return "\n".join(lines) + "\n"
