# SPDX-License-Identifier: Apache-2.0
"""osb/4 End-to-End VM Execution Driver (Zero-All Static Gate -> Canary -> Interleaved Pipeline -> Self-Replay).

Connects all verified osb/4 components into one fail-closed Core VM runner:
  1. `assert_osb4_suite_allowed(suite_id)` (strictly refuses frozen `sky130-core-v0.3`).
  2. Rejects `track='large'` in single-VM mode (Large requires split-phase VM execution per Codex E3 8h cap).
  3. Zero-All static admission (`osb/static_audit.py`) — verifies `deck_sha256` on pre-computed audits;
     quarantined decks NEVER execute on any simulator and ALWAYS emit `STATIC_AUDIT.md` even if all decks
     are quarantined.
  4. Uniform pre-flight High-Z Canary gate across all roster engines (irreversible `CANARY_DISQUALIFIED`).
  5. Per-deck multi-engine interleaved execution (`osb/v04_exec.py`) with mandatory host `calib_fn`
     (fail-closed if omitted or drifting > 5%).
  6. Canonical artifact emission (`replay_inputs.json`, `SUMMARY.md`, `STATIC_AUDIT.md`,
     `consensus_report.json`, `vm_manifest.json`) followed by BOTH byte-identical self-replay verification
     AND direct field-by-field live-vs-replay consistency assertions!

Also provides isolated Docker/Podman execution helpers (`make_container_exec_fn`,
`make_raw_waveform_compare_fn`, `parse_calib_probe_output`, `run_host_calib_probe`).
"""
from __future__ import annotations

import hashlib
import hmac
import json
import math
import os
import re
import secrets
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Any, Callable

from .aws import assert_osb4_suite_allowed
from .consensus import load_lineage_registry
from .schema import canonical_json, require
from .static_audit import STATIC_DISPOSITIONS, audit_spice_deck, render_static_audit_md
from .exec import run_osb4_deck_pipeline
from .replay import ADMITTED_STATIC_DISPOSITIONS, OSB4_REPLAY_SCHEMA, replay_osb4_from_files

OSB4_VM_MANIFEST_SCHEMA = "osb4-vm-manifest/1"
_BARE_POS_FLOAT_RE = re.compile(r"^[+]?(?:[0-9]+(?:\.[0-9]+)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?$")
_SAFE_LABEL_RE = re.compile(r"^[A-Za-z0-9._-]+$")
_REQUIRED_STATIC_AUDIT_KEYS = (
    "deck_id",
    "pdk",
    "disposition",
    "zero_simulator_runs",
    "zero_netlist_edits",
    "deck_sha256",
    "node_count",
    "dead_cap_island_count",
    "floating_active_gate_count",
)


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _atomic_write_bytes(path: Path, data: bytes) -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    try:
        tmp.write_bytes(data)
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)
    return _sha256_bytes(data)


def parse_calib_probe_output(stdout_text: str, *, metric: str = "dram_chase_ns") -> float | None:
    """Strictly parse `calib.c` (calib_version=2) JSON or a bare positive float scalar.

    Fail-closed guarantees:
    - In JSON object mode, requires the EXACT requested `metric` key (never silently mixes units
      across `dram_chase_ns` / `l3_chase_ns` / `stream_triad_gbs`!).
    - In non-JSON mode, accepts ONLY a bare positive finite float spanning the entire stripped stdout
      (rejects truncated JSON, error lines containing digits like `'rc=127'`, and negative numbers).
    """
    out = (stdout_text or "").strip()
    if not out:
        return None
    if out.startswith("{") or out.startswith("["):
        try:
            obj = json.loads(out)
        except json.JSONDecodeError:
            return None
        if isinstance(obj, dict):
            if metric not in obj:
                return None
            v = obj[metric]
            if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) and v > 0.0:
                return float(v)
            return None
        return None
    if _BARE_POS_FLOAT_RE.fullmatch(out):
        val = float(out)
        if math.isfinite(val) and val > 0.0:
            return val
    return None


def parse_calib_v3_probe(stdout_text: str) -> dict[str, Any] | None:
    """Strictly parse `calib.c` (calib_version=3) structured JSON probe output."""
    out = (stdout_text or "").strip()
    if not out or not out.startswith("{"):
        return None
    try:
        obj = json.loads(out)
    except json.JSONDecodeError:
        return None
    if not isinstance(obj, dict) or obj.get("calib_version") != 3 or isinstance(obj.get("calib_version"), bool):
        return None
    cpu_id = obj.get("pinned_cpu")
    if not isinstance(cpu_id, int) or isinstance(cpu_id, bool) or cpu_id < 0:
        return None
    if not isinstance(obj.get("quick"), bool):
        return None
    for arr_key in ("cpu_samples_ns", "triad_samples_gbs"):
        arr = obj.get(arr_key)
        if not isinstance(arr, list) or len(arr) == 0:
            return None
        for x in arr:
            if not isinstance(x, (int, float)) or isinstance(x, bool) or not math.isfinite(x) or x <= 0.0:
                return None
    if len(obj["cpu_samples_ns"]) != len(obj["triad_samples_gbs"]):
        return None
    return obj


def run_host_calib_probe_v3(
    calib_bin: Path | str = Path("/usr/local/bin/calib"),
    *,
    quick: bool = False,
    timeout_s: float = 120.0,
) -> dict[str, Any] | None:
    """Invoke independent host `calib` (calib_version=3) binary and return validated probe dict (None on error)."""
    argv = [str(calib_bin)]
    if quick:
        argv.append("--quick")
    try:
        cp = subprocess.run(
            argv,
            capture_output=True,
            text=True,
            timeout=timeout_s,
        )
        if cp.returncode != 0:
            return None
        return parse_calib_v3_probe(cp.stdout)
    except (OSError, subprocess.TimeoutExpired, ValueError):
        return None


def run_host_calib_probe(
    calib_bin: Path | str = Path("/usr/local/bin/calib"),
    *,
    metric: str = "dram_chase_ns",
    quick: bool = False,
    timeout_s: float = 60.0,
) -> float | None:
    """Invoke independent host `calib` binary and return positive finite metric (None on error)."""
    argv = [str(calib_bin)]
    if quick:
        argv.append("--quick")
    try:
        cp = subprocess.run(
            argv,
            capture_output=True,
            text=True,
            timeout=timeout_s,
        )
        if cp.returncode != 0:
            return None
        return parse_calib_probe_output(cp.stdout, metric=metric)
    except (OSError, subprocess.TimeoutExpired, ValueError):
        return None


def make_raw_waveform_compare_fn(
    probe_nodes: list[str],
    *,
    v_gate_abs: float = 0.05,
    n_grid: int = 500,
    expected_stop_s: float | None = None,
    stop_tol_frac: float = 0.01,
) -> Callable[[dict[str, Any], dict[str, Any]], float]:
    """Symmetric pairwise SPICE waveform comparator returning normalized gate fraction q >= 0.0.

    Fail-closed guarantees:
    - Strictly monotonically increasing `time` vectors (`t[i+1] > t[i]` — rejects backward/duplicate timestamps).
    - Horizon completeness check: if `expected_stop_s` is given, BOTH waveforms must reach at least
      `(1 - stop_tol_frac) * expected_stop_s`; otherwise `min(t_a[-1], t_b[-1]) >= (1 - stop_tol_frac) * max(t_a[-1], t_b[-1])`
      so a truncated early-stop simulation can NEVER pass by matching a flat startup prefix!
    - Strictly symmetric: `compare(a, b) == compare(b, a)`.
    """
    clean_nodes = [n.strip().lower() for n in probe_nodes if n.strip()]
    require(len(clean_nodes) > 0, "probe_nodes must be non-empty")
    require(
        isinstance(v_gate_abs, (int, float))
        and not isinstance(v_gate_abs, bool)
        and math.isfinite(v_gate_abs)
        and v_gate_abs > 0.0,
        f"v_gate_abs must be finite positive, got {v_gate_abs!r}",
    )
    require(isinstance(n_grid, int) and n_grid >= 10, f"n_grid must be >= 10, got {n_grid!r}")
    if expected_stop_s is not None:
        require(
            isinstance(expected_stop_s, (int, float))
            and not isinstance(expected_stop_s, bool)
            and math.isfinite(expected_stop_s)
            and expected_stop_s > 0.0,
            f"expected_stop_s must be finite positive, got {expected_stop_s!r}",
        )
    require(0.0 <= stop_tol_frac < 0.5, f"stop_tol_frac must be in [0, 0.5), got {stop_tol_frac!r}")

    def _lookup(wf: dict[str, Any], node: str) -> list[float]:
        lower_map = {str(k).strip().lower(): v for k, v in wf.items()}
        for cand in (node, f"v({node})"):
            if cand in lower_map:
                vals = lower_map[cand]
                require(isinstance(vals, (list, tuple)) and len(vals) >= 2,
                        f"waveform vector {cand!r} must have >= 2 samples")
                out: list[float] = []
                for x in vals:
                    fv = float(x.real if isinstance(x, complex) else x)
                    require(math.isfinite(fv), f"non-finite waveform sample in {cand!r}: {x!r}")
                    out.append(fv)
                return out
        raise ValueError(f"probe node {node!r} missing from waveform vectors: {sorted(lower_map.keys())}")

    def _validate_time(ts: list[float], label: str) -> None:
        require(len(ts) >= 2, f"{label} time vector must have >= 2 samples")
        for i in range(len(ts) - 1):
            require(
                ts[i + 1] > ts[i],
                f"{label} time vector is not strictly monotonic at index {i}: {ts[i]} -> {ts[i + 1]}",
            )

    def _interp(ts: list[float], ys: list[float], grid: list[float]) -> list[float]:
        out: list[float] = []
        j = 0
        m = len(ts)
        for x in grid:
            while j + 1 < m and ts[j + 1] < x:
                j += 1
            if j + 1 >= m or ts[j + 1] == ts[j]:
                out.append(ys[min(j, m - 1)])
            else:
                frac = (x - ts[j]) / (ts[j + 1] - ts[j])
                out.append(ys[j] + frac * (ys[j + 1] - ys[j]))
        return out

    def _compare(wf_a: dict[str, Any], wf_b: dict[str, Any]) -> float:
        require(isinstance(wf_a, dict) and isinstance(wf_b, dict), "waveforms must be dicts")
        t_a = _lookup(wf_a, "time")
        t_b = _lookup(wf_b, "time")
        _validate_time(t_a, "wf_a")
        _validate_time(t_b, "wf_b")

        min_end = min(t_a[-1], t_b[-1])
        max_end = max(t_a[-1], t_b[-1])
        if expected_stop_s is not None:
            min_required = (1.0 - stop_tol_frac) * float(expected_stop_s)
            require(
                min_end >= min_required,
                f"truncated simulation horizon: min_end={min_end:.6g}s < required {min_required:.6g}s",
            )
        else:
            require(
                max_end > 0.0 and min_end >= (1.0 - stop_tol_frac) * max_end,
                f"mismatched/truncated simulation horizon: t_a_end={t_a[-1]:.6g}s vs t_b_end={t_b[-1]:.6g}s",
            )

        t_start = max(t_a[0], t_b[0])
        t_end = min_end
        full_start = min(t_a[0], t_b[0])
        full_span = max_end - full_start
        overlap_span = t_end - t_start
        require(t_end > t_start and full_span > 0.0, f"no positive time overlap: [{t_start}, {t_end}]")
        require(
            overlap_span >= (1.0 - stop_tol_frac) * full_span,
            f"insufficient time-span coverage: overlap={overlap_span:.6g}s < {(1.0 - stop_tol_frac) * full_span:.6g}s "
            f"(t_a=[{t_a[0]:.6g},{t_a[-1]:.6g}], t_b=[{t_b[0]:.6g},{t_b[-1]:.6g}])",
        )
        if expected_stop_s is not None:
            require(
                t_start <= stop_tol_frac * float(expected_stop_s),
                f"late simulation start time: t_start={t_start:.6g}s > {stop_tol_frac * float(expected_stop_s):.6g}s",
            )
        grid = [t_start + (t_end - t_start) * i / (n_grid - 1) for i in range(n_grid)]
        worst_q = 0.0
        for node in clean_nodes:
            y_a = _lookup(wf_a, node)
            y_b = _lookup(wf_b, node)
            require(len(y_a) == len(t_a) and len(y_b) == len(t_b),
                    f"length mismatch between time and {node!r}")
            ia = _interp(t_a, y_a, grid)
            ib = _interp(t_b, y_b, grid)
            mse = sum((xa - xb) ** 2 for xa, xb in zip(ia, ib)) / len(grid)
            rmse = math.sqrt(mse)
            q = rmse / float(v_gate_abs)
            require(math.isfinite(q) and q >= 0.0, f"non-finite comparison metric q={q!r}")
            if q > worst_q:
                worst_q = q
        return worst_q

    return _compare


def _cleanup_containers_by_label(runtime: str, lbl: str, *, cmd_timeout_s: float = 30.0) -> None:
    """Portable Docker + Podman label-scoped container cleanup (verifies rc==0 and zero remnants)."""
    ps = subprocess.run(
        [runtime, "ps", "-aq", "--filter", f"label=osb_run={lbl}"],
        capture_output=True,
        text=True,
        timeout=cmd_timeout_s,
    )
    require(ps.returncode == 0, f"{runtime} ps failed during cleanup (rc={ps.returncode}): {(ps.stderr or '')[-200:]}")
    cids = [c.strip() for c in (ps.stdout or "").split() if c.strip()]
    if cids:
        rm = subprocess.run(
            [runtime, "rm", "-f", *cids],
            capture_output=True,
            text=True,
            timeout=cmd_timeout_s,
        )
        require(rm.returncode == 0, f"{runtime} rm -f failed during cleanup (rc={rm.returncode}): {(rm.stderr or '')[-200:]}")
    ps2 = subprocess.run(
        [runtime, "ps", "-aq", "--filter", f"label=osb_run={lbl}"],
        capture_output=True,
        text=True,
        timeout=cmd_timeout_s,
    )
    require(ps2.returncode == 0, f"{runtime} post-cleanup ps failed (rc={ps2.returncode}): {(ps2.stderr or '')[-200:]}")
    rem = [c.strip() for c in (ps2.stdout or "").split() if c.strip()]
    require(len(rem) == 0, f"failed cleaning up timed-out containers for label osb_run={lbl}: {rem}")


def _validate_osb_exec_meta(
    meta_path: Path,
    *,
    expected_nonce: str,
    outer_wall_s: float,
    rc: int,
    max_overhead_s: float = 2.0,
) -> tuple[dict[str, Any] | None, str | None]:
    """Fail-closed validation of `osb-exec` JSON metadata aligned 1:1 with host_runner.validate_exec_meta."""
    if not meta_path.is_file():
        return None, "osb-exec metadata missing"
    try:
        parsed = json.loads(meta_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        return None, f"osb-exec metadata parse error: {exc}"
    if not isinstance(parsed, dict):
        return None, "osb-exec metadata is not a JSON object"
    got_nonce = parsed.get("nonce")
    if (
        not isinstance(got_nonce, str)
        or not got_nonce.isascii()
        or not expected_nonce.isascii()
        or not hmac.compare_digest(got_nonce.encode("ascii"), expected_nonce.encode("ascii"))
    ):
        return None, "osb-exec nonce mismatch"
    ew = parsed.get("exec_wall_s")
    if not isinstance(ew, (int, float)) or isinstance(ew, bool) or not math.isfinite(ew) or ew <= 0.0:
        return None, f"invalid exec_wall_s: {ew!r}"
    if float(ew) > outer_wall_s + 0.05:
        return None, f"exec_wall_s ({ew:.3f}s) exceeds outer_wall_s ({outer_wall_s:.3f}s)"
    if (outer_wall_s - float(ew)) > max_overhead_s:
        return None, f"excessive outer-vs-exec gap ({outer_wall_s - float(ew):.3f}s > {max_overhead_s:.3f}s)"
    ec = parsed.get("exit_code")
    if isinstance(ec, bool) or ec != rc:
        return None, f"exec exit_code mismatch ({ec!r} != {rc!r})"
    cpu_v = parsed.get("cpu_s")
    if cpu_v is not None and (isinstance(cpu_v, bool) or not isinstance(cpu_v, (int, float)) or not math.isfinite(cpu_v) or cpu_v < 0):
        return None, f"invalid cpu_s in osb-exec meta: {cpu_v!r}"
    pk_v = parsed.get("peak_rss_bytes")
    if pk_v is not None and (isinstance(pk_v, bool) or not isinstance(pk_v, int) or pk_v <= 0):
        return None, f"invalid peak_rss_bytes in osb-exec meta: {pk_v!r}"
    oom_v = parsed.get("cgroup_oom_kill")
    if oom_v is not None and (isinstance(oom_v, bool) or not isinstance(oom_v, int) or oom_v < -1):
        return None, f"invalid cgroup_oom_kill in osb-exec meta: {oom_v!r}"
    return parsed, None


def make_container_exec_fn(
    *,
    runtime: str,
    run_id: str,
    engine_images: dict[str, str],
    engine_settings: dict[str, dict[str, str]],
    deck_path: Path,
    raw_parser_fn: Callable[[Path], dict[str, Any] | None],
    self_conv_deck_path: Path | None = None,
    engine_extra_args: dict[str, list[str]] | None = None,
    ro_mounts: list[tuple[Path, str]] | None = None,
    threads: int = 8,
    cpus: int = 8,
    memory_gb: int = 24,
    timeout_s: int = 300,
    exec_wrapper: Path | None = None,
    startup_overhead_s: float | None = None,
    tmp_parent: Path | None = None,
) -> Callable[[str, str, int], dict[str, Any]]:
    """Build an isolated Docker/Podman `exec_fn(engine_id, phase, round_idx)` for `run_osb4_deck_pipeline`.

    Hardening guarantees:
    - Read-only mounts `deck_path.parent` at `/work/deck:ro` so sibling relative `.include`/`.lib` files
      remain intact and the source deck directory can never be mutated.
    - Explicitly `os.chmod(0o777)` on writable `/work/run`, `/work/home`, `/work/meta` temp dirs (immune to umask).
    - When `exec_wrapper` (`/usr/local/bin/osb-exec`) is provided, actually invokes `--entrypoint /usr/local/bin/osb-exec`
      with unforgeable `OSB_EXEC_NONCE` + `--meta /work/meta/exec.json` and verifies cgroup OOM & `exec_wall_s`
      (never silently ignores wrapper or mixes container startup overhead into `wall_s`!).
    - For `SELF_CONV_TMAX2`, requires a distinct `self_conv_deck_path` whose SHA-256 differs from `deck_path`
      (prevents comparing an unmodified deck against itself for fake `q=0.0`!).
    - Fails closed if `phase` is missing from `engine_settings[engine_id]` (no silent `"default"` fallback).
    - Uses portable `ps -aq --filter` + `rm -f` cleanup (works identically on Docker and Podman).
    - Classifies `OOM` (cgroup `oom_kill > 0` or `rc == 137`), `TIMEOUT` (`124`), `INFRA_INVALID` (`125/126/127`
      or bad `osb-exec` meta), `CORRUPT_WAVEFORM` (parser error), and `CRASH` (other non-zero).
    """
    require(runtime in ("docker", "podman"), f"unsupported container runtime: {runtime!r}")
    require(bool(_SAFE_LABEL_RE.fullmatch(run_id)), f"unsafe run_id label: {run_id!r}")
    deck_p = Path(deck_path).resolve()
    require(deck_p.is_file(), f"deck_path missing: {deck_p}")
    deck_sha = _sha256_bytes(deck_p.read_bytes())

    sc_deck_p: Path | None = None
    if self_conv_deck_path is not None:
        sc_deck_p = Path(self_conv_deck_path).resolve()
        require(sc_deck_p.is_file(), f"self_conv_deck_path missing: {sc_deck_p}")
        sc_sha = _sha256_bytes(sc_deck_p.read_bytes())
        require(
            sc_sha != deck_sha,
            "self_conv_deck_path must differ from deck_path (halved tmax required; identical deck forbidden)",
        )

    require(threads >= 1 and cpus >= 1 and memory_gb >= 1 and timeout_s >= 1, "invalid resource limits")
    if exec_wrapper is not None:
        require(Path(exec_wrapper).is_file(), f"exec_wrapper missing: {exec_wrapper}")

    def _exec(engine_id: str, phase: str, round_idx: int) -> dict[str, Any]:
        require(bool(_SAFE_LABEL_RE.fullmatch(engine_id)), f"unsafe engine_id: {engine_id!r}")
        require(bool(_SAFE_LABEL_RE.fullmatch(phase)), f"unsafe phase: {phase!r}")
        require(engine_id in engine_images, f"no container image configured for engine {engine_id!r}")
        eng_set_map = engine_settings.get(engine_id)
        require(isinstance(eng_set_map, dict) and phase in eng_set_map,
                f"missing explicit setting for engine={engine_id!r} phase={phase!r}")
        setting = str(eng_set_map[phase])

        active_deck = deck_p
        if phase == "SELF_CONV_TMAX2":
            if sc_deck_p is None:
                return {"status": "SELF_CONV_UNSUPPORTED", "wall_s": None, "waveform": None, "rc": None}
            active_deck = sc_deck_p

        img = engine_images[engine_id]
        call_label = f"{run_id}_{engine_id}_{phase}_{round_idx}"
        mount_suffix = ":ro,z" if runtime == "podman" else ":ro"
        rw_suffix = ":rw,z" if runtime == "podman" else ":rw"

        with tempfile.TemporaryDirectory(prefix=f"osb4_{engine_id}_", dir=str(tmp_parent) if tmp_parent else None) as td:
            tdir = Path(td)
            work_dir = tdir / "work"
            home_dir = tdir / "empty_home"
            meta_dir = tdir / "meta"
            for d in (work_dir, home_dir, meta_dir):
                d.mkdir()
                os.chmod(d, 0o777)  # Explicitly override process umask so non-root container UIDs can write
            raw_host = work_dir / "out.raw"

            argv = [
                runtime, "run", "--rm",
                "--label", f"osb_run={call_label}",
                "--network=none",
                f"--cpus={cpus}",
                f"--memory={memory_gb}g",
                # Equal --memory-swap and --memory disables container swap under Docker/Podman cgroup v2
                f"--memory-swap={memory_gb}g",
                "-e", "HOME=/work/home",
                "-v", f"{active_deck.parent}:/work/deck{mount_suffix}",
                "-v", f"{work_dir}:/work/run{rw_suffix}",
                "-v", f"{home_dir}:/work/home{rw_suffix}",
            ]
            for host_p, cont_p in (ro_mounts or []):
                argv.extend(["-v", f"{Path(host_p).resolve()}:{cont_p}{mount_suffix}"])

            exec_nonce: str | None = None
            if exec_wrapper is not None:
                exec_nonce = secrets.token_hex(16)
                argv.extend([
                    "-e", f"OSB_EXEC_NONCE={exec_nonce}",
                    "-v", f"{Path(exec_wrapper).resolve()}:/usr/local/bin/osb-exec{mount_suffix}",
                    "-v", f"{meta_dir}:/work/meta{rw_suffix}",
                    "--entrypoint", "/usr/local/bin/osb-exec",
                ])

            argv.append(img)
            if exec_wrapper is not None:
                argv.extend(["--meta", "/work/meta/exec.json", "/usr/local/bin/osb-adapter-run"])
            argv.extend([
                "--deck", f"/work/deck/{active_deck.name}",
                "--raw", "/work/run/out.raw",
                "--threads", str(threads),
                "--setting", setting,
            ])
            for extra in (engine_extra_args or {}).get(engine_id, []):
                argv.append(str(extra))

            t0 = time.monotonic()
            try:
                cp = subprocess.run(argv, capture_output=True, text=True, timeout=timeout_s)
                outer_wall_s = time.monotonic() - t0
            except subprocess.TimeoutExpired:
                outer_wall_s = time.monotonic() - t0
                _cleanup_containers_by_label(runtime, call_label)
                return {"status": "TIMEOUT", "wall_s": round(outer_wall_s, 6), "waveform": None, "rc": 124}

            wall_s: float | None = round(outer_wall_s, 6)
            oom_killed = (cp.returncode == 137)
            if exec_wrapper is not None and exec_nonce is not None:
                max_ov = max(2.0, 3.0 * (startup_overhead_s or 0.5))
                meta, meta_err = _validate_osb_exec_meta(
                    meta_dir / "exec.json",
                    expected_nonce=exec_nonce,
                    outer_wall_s=outer_wall_s,
                    rc=cp.returncode,
                    max_overhead_s=max_ov,
                )
                if meta is not None:
                    wall_s = round(float(meta["exec_wall_s"]), 6)
                    oom_v = meta.get("cgroup_oom_kill")
                    if isinstance(oom_v, int) and not isinstance(oom_v, bool) and oom_v > 0:
                        oom_killed = True
                elif not oom_killed:
                    return {
                        "status": "INFRA_INVALID",
                        "wall_s": None,
                        "waveform": None,
                        "rc": cp.returncode,
                        "error": meta_err,
                    }

            if oom_killed:
                return {"status": "OOM", "wall_s": wall_s, "waveform": None, "rc": cp.returncode}
            if cp.returncode == 124:
                return {"status": "TIMEOUT", "wall_s": wall_s, "waveform": None, "rc": 124}
            if cp.returncode in (125, 126, 127) or cp.returncode < 0:
                return {
                    "status": "INFRA_INVALID",
                    "wall_s": None,
                    "waveform": None,
                    "rc": cp.returncode,
                    "stderr_tail": (cp.stderr or "")[-400:],
                }
            if cp.returncode != 0:
                return {
                    "status": "CRASH",
                    "wall_s": wall_s,
                    "waveform": None,
                    "rc": cp.returncode,
                    "stderr_tail": (cp.stderr or "")[-400:],
                }
            if not raw_host.is_file() or raw_host.stat().st_size == 0:
                return {"status": "MISSING_WAVEFORM", "wall_s": wall_s, "waveform": None, "rc": 0}
            try:
                wf = raw_parser_fn(raw_host)
            except Exception as exc:
                return {"status": "CORRUPT_WAVEFORM", "wall_s": wall_s, "waveform": None, "rc": 0, "error": str(exc)}
            if wf is None:
                return {"status": "MISSING_WAVEFORM", "wall_s": wall_s, "waveform": None, "rc": 0}
            return {"status": "OK", "wall_s": wall_s, "waveform": wf, "rc": 0}

    return _exec


def run_osb4_vm_job(
    *,
    campaign_id: str,
    suite_id: str,
    vm_id: str,
    track: str,
    roster: list[str],
    decks: list[dict[str, Any]],
    lineage_path: Path | str,
    out_dir: Path | str,
    canary_fn: Callable[[str], dict[str, Any]],
    exec_fn_factory: Callable[[dict[str, Any]], Callable[[str, str, int], dict[str, Any]]],
    compare_fn_factory: Callable[[dict[str, Any]], Callable[[Any, Any], float]],
    calib_fn: Callable[[], float | None],
    default_same_as_recommended: dict[str, bool] | None = None,
    max_calib_retries: int = 1,
) -> dict[str, Any]:
    """Execute one full osb/4 Core VM job end-to-end and verify BOTH live-vs-replay and byte-identity.

    Returns a dict with keys: `manifest`, `manifest_sha256`, `deck_results`, `verified_replay`, `out_dir`.

    Fail-closed guarantees:
      - Refuses `sky130-core-v0.3` and refuses `track='large'` (Large requires split-phase VMs).
      - Requires non-None `calib_fn`.
      - Validates `deck_sha256` on pre-computed `static_audit` when `deck_path` is provided.
      - Always writes `STATIC_AUDIT.md` even if ALL decks are quarantined before raising.
      - Directly compares live `deck_results` against `verified_replay` deck-by-deck and row-by-row.
    """
    assert_osb4_suite_allowed(suite_id, schema_version=OSB4_REPLAY_SCHEMA)
    require(bool(campaign_id.strip()), "campaign_id must be non-empty")
    require(bool(vm_id.strip()), "vm_id must be non-empty")
    t = track.strip().lower()
    require(
        t == "core",
        f"single-VM run_osb4_vm_job supports track='core' only (track={track!r} requires split-phase VM execution)",
    )
    require(calib_fn is not None and callable(calib_fn), "calib_fn is mandatory and must be callable")
    require(callable(canary_fn), "canary_fn must be callable")
    require(callable(exec_fn_factory) and callable(compare_fn_factory), "exec/compare factories must be callable")
    require(isinstance(decks, list) and len(decks) > 0, "decks must be a non-empty list")

    clean_roster = sorted(set(e.strip() for e in roster if isinstance(e, str) and e.strip()))
    require(len(clean_roster) > 0 and len(clean_roster) == len(roster),
            "roster must be non-empty with unique engine IDs")
    for eid in clean_roster:
        require("|" not in eid, f"engine ID must not contain '|': {eid!r}")

    lineage_reg, reg_sha = load_lineage_registry(lineage_path)
    for eid in clean_roster:
        require(eid in lineage_reg["engines"], f"engine {eid!r} missing from LINEAGE.toml")

    dedup_map = dict(default_same_as_recommended or {})
    for k, v in dedup_map.items():
        require(k in clean_roster, f"default_same_as_recommended references unknown engine {k!r}")
        require(isinstance(v, bool), f"default_same_as_recommended[{k!r}] must be bool")

    out_p = Path(out_dir)
    out_p.mkdir(parents=True, exist_ok=True)

    # 1) Zero-All Static Admission Gate (ZERO simulator runs on quarantined/rejected decks!)
    static_audit_records: list[dict[str, Any]] = []
    admitted_decks: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for dspec in decks:
        did = str(dspec.get("deck_id", "")).strip()
        pdk = str(dspec.get("pdk", "")).strip().lower()
        require(bool(did), "deck spec missing deck_id")
        require(bool(pdk), f"deck {did!r} missing pdk")
        require(did not in seen_ids, f"duplicate deck_id in VM job: {did!r}")
        seen_ids.add(did)

        if "static_audit" in dspec and dspec["static_audit"] is not None:
            srec = dict(dspec["static_audit"])
            for rk in _REQUIRED_STATIC_AUDIT_KEYS:
                require(rk in srec, f"pre-computed static_audit for {did!r} missing required key {rk!r}")
            require(srec.get("deck_id") == did, f"static_audit deck_id mismatch for {did!r}")
            require(str(srec.get("pdk", "")).strip().lower() == pdk, f"static_audit pdk mismatch for {did!r}")
            require(srec.get("disposition") in STATIC_DISPOSITIONS, f"invalid static disposition for {did!r}")
            require(srec.get("zero_simulator_runs") is True, f"deck {did!r} violated Zero-All invariant")
            require(srec.get("zero_netlist_edits") is True, f"deck {did!r} violated Zero-Edit invariant")
            if dspec.get("deck_path") is not None:
                dp = Path(dspec["deck_path"])
                require(dp.is_file(), f"deck_path missing for {did!r}: {dp}")
                actual_sha = _sha256_bytes(dp.read_bytes())
                require(
                    actual_sha == srec["deck_sha256"],
                    f"stale static_audit for {did!r}: deck_sha256 {srec['deck_sha256']} != disk {actual_sha}",
                )
        else:
            dpath = dspec.get("deck_path")
            require(dpath is not None, f"deck {did!r} requires either static_audit or deck_path")
            srec = audit_spice_deck(
                Path(dpath),
                pdk=pdk,
                top_subckt=dspec.get("top_subckt"),
                probe_nodes=dspec.get("probe_nodes"),
                declared_high_z=bool(dspec.get("declared_high_z", False)),
                deck_id=did,
            )
        static_audit_records.append(srec)
        if srec["disposition"] in ADMITTED_STATIC_DISPOSITIONS:
            admitted_decks.append({**dspec, "deck_id": did, "pdk": pdk})

    if not admitted_decks:
        # Preserve Zero-All audit evidence on disk even when zero decks are admitted!
        static_md = render_static_audit_md(static_audit_records, suite_id=suite_id)
        _atomic_write_bytes(out_p / "STATIC_AUDIT.md", static_md.encode("utf-8"))
        raise ValueError("VM job has zero admitted CORE/CHALLENGE_HIGH_Z decks after static audit (STATIC_AUDIT.md saved)")

    # 2) Uniform Pre-Flight High-Z Canary Gate across ALL roster engines
    canary_audit: dict[str, dict[str, Any]] = {}
    canary_gate_statuses: dict[str, str] = {}
    for eid in clean_roster:
        cres = canary_fn(eid)
        require(isinstance(cres, dict) and isinstance(cres.get("passed"), bool),
                f"canary_fn({eid!r}) must return dict with boolean 'passed'")
        canary_audit[eid] = dict(cres)
        canary_gate_statuses[eid] = "ELIGIBLE" if cres["passed"] else "CANARY_DISQUALIFIED"

    # 3) Per-Deck Multi-Engine Interleaved Execution
    deck_results: list[dict[str, Any]] = []
    replay_decks: list[dict[str, Any]] = []
    for dspec in admitted_decks:
        did = dspec["deck_id"]
        pdk = dspec["pdk"]
        exec_fn = exec_fn_factory(dspec)
        compare_fn = compare_fn_factory(dspec)
        res = run_osb4_deck_pipeline(
            campaign_id=campaign_id,
            suite_id=suite_id,
            deck_id=did,
            pdk=pdk,
            track=t,
            engines=clean_roster,
            lineage_registry=lineage_reg,
            gate_statuses=canary_gate_statuses,
            exec_fn=exec_fn,
            compare_fn=compare_fn,
            mandatory_self_conv=bool(dspec.get("mandatory_self_conv", False)),
            default_same_as_recommended=dedup_map,
            calib_fn=calib_fn,
            max_calib_retries=max_calib_retries,
        )
        deck_results.append(res)
        replay_decks.append(res["replay_deck_input"])

    # 4) Emit canonical replay_inputs.json + derived artifacts + byte-identical & live-vs-replay verification!
    replay_inputs_obj = {
        "schema_version": OSB4_REPLAY_SCHEMA,
        "campaign_id": campaign_id,
        "suite_id": suite_id,
        "vm_id": vm_id,
        "track": t,
        "lineage_registry_sha256": reg_sha,
        "roster": clean_roster,
        "default_same_as_recommended": dedup_map,
        "static_audit_records": static_audit_records,
        "decks": replay_decks,
    }
    replay_inputs_bytes = (canonical_json(replay_inputs_obj) + "\n").encode("utf-8")
    replay_inputs_path = out_p / "replay_inputs.json"
    replay_inputs_sha = _atomic_write_bytes(replay_inputs_path, replay_inputs_bytes)

    generated = replay_osb4_from_files(replay_inputs_path, lineage_path=lineage_path, published_dir=None)
    summary_sha = _atomic_write_bytes(out_p / "SUMMARY.md", generated["summary_md"].encode("utf-8"))
    static_sha = _atomic_write_bytes(out_p / "STATIC_AUDIT.md", generated["static_audit_md"].encode("utf-8"))
    report_sha = _atomic_write_bytes(out_p / "consensus_report.json", generated["report_json"].encode("utf-8"))

    verified = replay_osb4_from_files(replay_inputs_path, lineage_path=lineage_path, published_dir=out_p)
    require(verified["report_sha256"] == generated["report_sha256"], "self-replay report SHA mismatch")

    # Directly verify live `deck_results` match replayed `consensus_report.json` field-for-field!
    replayed_report = json.loads(verified["report_json"])
    replayed_by_id = {d["deck_id"]: d for d in replayed_report["decks"]}
    for live in deck_results:
        did = live["deck_id"]
        rep_d = replayed_by_id[did]
        require(live["host_unstable"] == rep_d["host_unstable"], f"live vs replay host_unstable drift on {did!r}")
        require(live["calib_blocks"] == rep_d["calib_blocks"], f"live vs replay calib_blocks drift on {did!r}")
        require(live["consensus"] == rep_d["consensus"], f"live vs replay consensus drift on {did!r}")
        require(live["phase_c_scored"] == rep_d["phase_c_scored"], f"live vs replay phase_c_scored drift on {did!r}")
        require(live["default_rows"] == rep_d["default_rows"], f"live vs replay default_rows drift on {did!r}")

    manifest_obj = {
        "schema_version": OSB4_VM_MANIFEST_SCHEMA,
        "osb_schema": OSB4_REPLAY_SCHEMA,
        "campaign_id": campaign_id,
        "suite_id": suite_id,
        "vm_id": vm_id,
        "track": t,
        "lineage_registry_sha256": reg_sha,
        "roster": clean_roster,
        "canary_audit": canary_audit,
        "canary_gate_statuses": canary_gate_statuses,
        "n_static_audited": len(static_audit_records),
        "n_admitted_decks": len(admitted_decks),
        "n_quarantined_or_rejected": len(static_audit_records) - len(admitted_decks),
        "self_replay_verified": True,
        "live_vs_replay_verified": True,
        "artifacts_sha256": {
            "replay_inputs.json": replay_inputs_sha,
            "SUMMARY.md": summary_sha,
            "STATIC_AUDIT.md": static_sha,
            "consensus_report.json": report_sha,
        },
    }
    manifest_bytes = (canonical_json(manifest_obj) + "\n").encode("utf-8")
    manifest_sha = _atomic_write_bytes(out_p / "vm_manifest.json", manifest_bytes)

    return {
        "manifest": manifest_obj,
        "manifest_sha256": manifest_sha,
        "deck_results": deck_results,
        "verified_replay": verified,
        "out_dir": str(out_p),
    }
