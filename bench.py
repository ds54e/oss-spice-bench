"""Two-stage SKY130 benchmark. All headline times come from external processes."""
# SPDX-License-Identifier: Apache-2.0
import argparse
from collections import defaultdict
from datetime import datetime, timezone
import gzip
import hashlib
import json
import math
import os
from pathlib import Path
import re
import select
import shutil
import signal
import statistics
import subprocess
import tempfile
import time
from urllib.request import urlopen

import fetch
import verify

OSDI = "/usr/local/lib/bsim4_ecl.osdi"
SIMS = ("ngspice", "zams")
CHECKPOINT_FIELDS = {
    "ngspice": ("source_sha256", "dockerfile_sha256"),
    "zams": ("binary_sha256", "version", "dockerfile_sha256"),
}
ROLES = ("default", "global_qualified")
DEFAULTS = {"ngspice": "klu-1e-3", "zams": "default"}
METRICS = ("pointer_chase_ns", "stream_triad_gbs")
TRACKS = (1, 4, 8)
REFERENCE_TIMEOUT = 3600
DIAGNOSTIC_RELTOL = "3e-5"
SCORED_TIMEOUT = {1: 1800, 4: 1200, 8: 1200}
DEFAULT_MEMORY = 24 * 1024**3
DEFAULT_BUDGET_S = 21600
ADAPTER_VERSION = "v0.1.1-builtin"
BOOT_ID_PATH = Path("/proc/sys/kernel/random/boot_id")


def _valid_id(value):
    return isinstance(value, str) and bool(value.strip())


def read_boot_id(path=BOOT_ID_PATH):
    value = Path(path).read_text().strip()
    if not _valid_id(value):
        raise RuntimeError("empty kernel boot_id")
    return value


def assert_swap_zero(meminfo="/proc/meminfo"):
    for line in Path(meminfo).read_text().splitlines():
        if line.startswith("SwapTotal:"):
            kib = int(line.split()[1])
            if kib != 0:
                raise RuntimeError(f"SwapTotal must be 0, found {kib} kB")
            return
    raise RuntimeError("SwapTotal missing from /proc/meminfo")


def ref_cache_key(deck_sha256, pdk_commit, ngspice_sha256, tmax_s, stop_s, *, model_sha256=""):
    payload = "|".join([
        deck_sha256, pdk_commit, ngspice_sha256, model_sha256,
        verify.REF_A, verify.REF_B, repr(tmax_s), repr(stop_s),
    ])
    return hashlib.sha256(payload.encode()).hexdigest()


def check_paired_group(group, *, allow_legacy_v01=False):
    """Fail closed on null/mismatched instance.id, boot_id, or pair_id.

    Returns True if strict v0.1.1+ pairing (boot_id + pair_id) is verified (timing ratios allowed),
    or False if legacy bench.result/1 rows are present (status-only unless allow_legacy_v01=True).
    """
    if not group:
        return True
    inst_ids = set()
    for r in group:
        inst = r.get("instance")
        iid = inst.get("id") if isinstance(inst, dict) else None
        if not _valid_id(iid):
            raise ValueError("unpaired hosts: missing or null instance.id")
        inst_ids.add(iid)
    if len(inst_ids) > 1:
        raise ValueError("unpaired hosts")

    versions = {r.get("schema_version", "bench.result/1") for r in group}
    if len(versions) > 1:
        raise ValueError("unpaired hosts: mixed schema_version in paired group")
    schema_v = next(iter(versions))

    has_v2_fields = any(
        (isinstance(r.get("instance"), dict) and "boot_id" in r["instance"])
        or "pair_id" in r
        or "campaign_mode" in r
        for r in group
    )
    if schema_v == "bench.result/2" or has_v2_fields:
        boot_ids = set()
        for r in group:
            bid = r.get("instance", {}).get("boot_id")
            if not _valid_id(bid):
                raise ValueError("unpaired hosts: missing or null boot_id")
            boot_ids.add(bid)
        if len(boot_ids) > 1:
            raise ValueError("unpaired hosts: mismatched boot_id")

        pair_ids = set()
        for r in group:
            pid = r.get("pair_id")
            if not _valid_id(pid):
                raise ValueError("unpaired hosts: missing or null pair_id")
            pair_ids.add(pid)
        if len(pair_ids) > 1:
            raise ValueError("unpaired hosts: mismatched pair_id")
        return True

    return bool(allow_legacy_v01)


def memory_bytes(value):
    if not re.fullmatch(r"[1-9][0-9]*G", value):
        raise argparse.ArgumentTypeError("expected a positive GiB limit such as 12G")
    return int(value[:-1]) * 1024**3


def check_threads(n):
    if type(n) is not int or n not in TRACKS:
        raise ValueError("threads must be 1, 4 or 8")


def write_spiceinit(directory, threads, solver="klu"):
    check_threads(threads)
    if solver not in ("klu", "sparse"):
        raise ValueError("unknown solver")
    path = Path(directory)/".spiceinit"
    path.write_text(f"set ngbehavior=hsa\nset ng_nomodcheck\nset num_threads={threads}\n"
                    + ("option klu\n" if solver == "klu" else ""))
    return path


def build_ngspice_command(deck, raw, threads, *, home, solver="klu"):
    write_spiceinit(home, threads, solver)
    return ["ngspice", "-b", "-r", str(raw), str(deck)]


def assert_ngspice_klu_log(log_text):
    if "Using KLU as Direct Linear Solver" not in log_text:
        raise RuntimeError("missing Using KLU as Direct Linear Solver")


def check_openmp():
    libraries = subprocess.check_output(["ldd", shutil.which("ngspice")], text=True, timeout=20)
    if not re.search(r"\blibgomp\.so[\d.]*\s+=>\s+/", libraries):
        raise RuntimeError("ngspice must link libgomp")


def wait_for_exit(fd, pid, start, timeout, sample_threads):
    """Only Step 0 polls procfs. Timed runs still use a single blocking select."""
    peak = 0
    while True:
        if sample_threads:
            try:
                status = Path(f"/proc/{pid}/status").read_text()
            except (FileNotFoundError, ProcessLookupError):
                status = ""
            count = re.search(r"(?m)^Threads:\s+(\d+)", status)
            if count:
                peak = max(peak, int(count[1]))
        remaining = max(0, timeout-(time.monotonic_ns()-start)/1e9)
        interval = min(.002, remaining) if sample_threads else remaining
        if select.select([fd], [], [], interval)[0]:
            return False, peak
        if interval == remaining:
            return True, peak


def build_zams_command(deck, raw, threads, *, subcommand="sim", preset=None,
                       role="default", home=None, diagnostic=False, osdi=OSDI, binary="zams"):
    check_threads(threads)
    if subcommand not in ("sim", "dc", "ac", "op"):
        raise ValueError("unknown Zams subcommand")
    if preset not in (None, "default", "cx", "ax", "mx") or (preset == "mx" and role in ROLES):
        raise ValueError("invalid preset for role")
    if home is not None and any(Path(home).iterdir()):
        raise ValueError("Zams requires empty HOME")
    argv = [str(binary), subcommand, "--netlist", str(deck), "--threads", str(threads),
            "--osdi", str(osdi), "--raw-out", str(raw)]
    if subcommand == "sim":
        argv.extend(["--wave-grid", "accepted"])
    if preset not in (None, "default"):
        if diagnostic or subcommand != "sim":
            raise ValueError("presets are transient only and forbidden in diagnostics")
        argv.extend(["--preset", preset])
    if diagnostic and subcommand == "sim":
        argv.extend(["--reltol", DIAGNOSTIC_RELTOL, "--tral", "off", "--reduced-newton", "off"])
    return argv


def can_start_run(remaining_deadline_s, timeout_s, upload_margin_s=120):
    return (timeout_s > 0 and upload_margin_s >= 0 and
            remaining_deadline_s >= timeout_s + upload_margin_s)


def admission(solve_s):
    if not math.isfinite(solve_s) or solve_s < 0:
        raise ValueError("missing 8T admission time")
    if solve_s < 10:
        return "SMOKE"
    if solve_s > 600:
        return "INELIGIBLE"
    return "heavy" if solve_s >= 60 else "medium"


def measured_repeats(solve_s, threads):
    check_threads(threads)
    size = admission(solve_s)
    if size not in ("medium", "heavy"):
        return 0
    return 3 if threads == 1 or size == "heavy" else 5


def qualification_settings(sim, deck, klu_failed=False):
    r = deck["recipe"]
    if sim == "zams":
        return ["default", "cx", "ax"] if r["analysis"] == "sim" else ["default"]
    solvers = ["klu"]
    if r["nodes"] < 5000 or klu_failed:
        solvers.append("sparse")
    return [f"{s}-{tol}" for s in solvers for tol in ("1e-3", "1e-4", "1e-5")]


def select_global_config(stage1_results, cohort_a_decks):
    """One simulator and thread track per call. Pair over common successes only."""
    ids = {d if isinstance(d, str) else d["id"] for d in cohort_a_decks}
    rows = [r for r in stage1_results if r["deck_id"] in ids and
            r.get("cohort", "KNOWN") == "KNOWN" and r.get("stage", 1) == 1]
    if len({(r.get("simulator"), r.get("threads")) for r in rows}) > 1:
        raise ValueError("mixed qualification tracks")
    ids -= {r["deck_id"] for r in rows if r["status"] == "DISPUTED"}
    scores = defaultdict(dict)
    for r in rows:
        if r["deck_id"] not in ids:
            continue
        times = scores[r["setting"]]
        if r["status"] == "PASS":
            if r["wall_s"] <= 0 or not math.isfinite(r["wall_s"]):
                raise ValueError("invalid wall time")
            times[r["deck_id"]] = r["wall_s"]
    if not scores:
        raise ValueError("no eligible qualification rows")
    best = max(map(len, scores.values()))
    tied = [k for k in scores if len(scores[k]) == best]
    paired = sorted(set.intersection(*(set(scores[k]) for k in tied)))
    return min(tied, key=lambda k: (statistics.geometric_mean(scores[k][d] for d in paired)
                                    if paired else 0, k))


def stage2_plan(deck_hash, defaults, chosen, repeats, only_role=None):
    """Repeat zero is warmup. Share one observation when two roles coincide."""
    seed = int(deck_hash, 16) & 1
    pairs = {}
    for role, settings in zip(ROLES, (defaults, chosen)):
        if only_role is None or role == only_role:
            for sim in SIMS:
                pairs.setdefault((sim, settings[sim]), role)
    block = [(sim, setting, role) for (sim, setting), role in pairs.items()]
    for repeat in range(repeats+1):
        yield repeat, block[::-1] if (seed+repeat) % 2 else block.copy()


def track_roles(threads, chosen, repeats):
    # A whole pair (including warmup) must stay on one VM. Reserve an hour
    # for setup and probes when deciding whether the roles can share a track.
    count = len(SIMS)+sum(chosen[s] != DEFAULTS[s] for s in SIMS)
    worst = (1+repeats)*SCORED_TIMEOUT[threads]
    if not can_start_run(18000, 2*worst):
        raise ValueError("paired track exceeds one VM window")
    return (None,) if can_start_run(18000, count*worst) else ROLES


def resume_key(row):
    return (row["deck_id"], row.get("engine_id") or row["simulator"], row["setting"], row["threads"],
            row.get("role") if row.get("stage") == 2 else None, row["repeat"])


def noise_flags(walls, steal_pct=0, before=None, after=None, baseline=None):
    flags = []
    if len(walls) in (3, 5):
        vals = sorted(walls)
        med = statistics.median(vals)
        if med <= 0:
            raise ValueError("invalid median")
        if len(vals) == 5:
            # Inclusive quartiles for five observations are order statistics 2 and 4.
            if not verify._within(vals[3]-vals[1], .05*med):
                flags.append("IQR")
        elif not verify._within(vals[-1]-vals[0], .08*med):
            flags.append("RANGE")
    if not 0 <= steal_pct <= 100:
        raise ValueError("invalid steal")
    if steal_pct > 1:
        flags.append("STEAL")
    if before is not None:
        for metric in METRICS:
            first, last = before[metric], after[metric]
            base = baseline[metric] if baseline else first
            if not all(math.isfinite(x) and x > 0 for x in (first, last, base)):
                raise ValueError("invalid calibration")
            if any(not verify._within(abs(x-y), .1*y) for x, y in ((last, first), (first, base), (last, base))):
                flags.append(metric)
    return flags


def cpu_ticks(threads, stat="/proc/stat"):
    cpus = {"cpu"+str(i) for i in range(threads)}
    total = steal = 0
    for line in Path(stat).read_text().splitlines():
        cpu, *fields = line.split()
        if cpu in cpus:
            v = list(map(int, fields[:8]))
            total += sum(v)  # guest and guest_nice are already counted
            steal += v[7]
            cpus.remove(cpu)
    if cpus:
        raise RuntimeError("pinned CPUs missing")
    return total, steal


def steal_delta(first, last):
    total = last[0]-first[0]
    return 100*(last[1]-first[1])/total if total else 0.


def calibrate():
    sample = json.loads(subprocess.check_output(["taskset", "-c", "0", "calib"]))
    if sample["quick"] or any(not math.isfinite(sample[k]) or sample[k] <= 0 for k in METRICS):
        raise RuntimeError("invalid boot calibration")
    return sample


def classify_exit(exit_code, timed_out, simulator):
    if timed_out:
        return "TIMEOUT", "external deadline"
    if simulator == "zams" and exit_code == 5:
        return "INCONCLUSIVE", "explicit non-convergence (exit 5)"
    if exit_code:
        return "CRASH", f"process exit {exit_code}"
    return None, None  # still needs verification


def solve_time(output):
    match = re.search(r"Total analysis time .*?=\s*(\S+)", output)
    if match:
        try:
            seconds = float(match[1])
        except ValueError:
            return None
        if math.isfinite(seconds) and seconds >= 0:
            return seconds
    return None


def remove_group(group):
    # Cgroup v2 can still be releasing the child immediately after wait4.
    for attempt in range(21):
        try:
            group.rmdir()
            return
        except OSError:
            if attempt == 20:
                raise
            time.sleep(.025)


def timed_process(argv, home, threads, timeout, cgroup_root, *, sample_threads=False,
                  memory_max=DEFAULT_MEMORY):
    """Linux pidfd wait + wait4 gives each child its own maxrss in KiB."""
    check_threads(threads)
    cpus = "0" if threads == 1 else f"0-{threads-1}"
    argv = ["taskset", "-c", cpus, *argv]
    env = {**os.environ, "HOME": str(home), "OMP_NUM_THREADS": str(threads)}
    group = Path(cgroup_root)/("osb-"+home.parent.name)
    group.mkdir()
    try:
        (group/"memory.max").write_text(str(memory_max))

        def join_group():
            (group/"cgroup.procs").write_text("0")

        # Keep the log outside HOME, which must start empty for Zams.
        with tempfile.TemporaryFile(dir=home.parent) as log:
            ticks = cpu_ticks(threads)
            start = time.monotonic_ns()
            proc = subprocess.Popen(argv, stdout=log, stderr=subprocess.STDOUT, env=env,
                                    cwd=home, start_new_session=True, preexec_fn=join_group)
            try:
                fd = os.pidfd_open(proc.pid)
                try:
                    expired, peak = wait_for_exit(fd, proc.pid, start, timeout, sample_threads)
                    if expired:
                        os.killpg(proc.pid, signal.SIGKILL)
                    _, code, usage = os.wait4(proc.pid, 0)
                    proc.returncode = os.waitstatus_to_exitcode(code)
                    wall = (time.monotonic_ns()-start)/1e9
                finally:
                    os.close(fd)
            finally:
                if proc.returncode is None:
                    proc.kill()
                    proc.wait()
            steal = steal_delta(ticks, cpu_ticks(threads))
            log.seek(0)
            output = log.read().decode(errors="replace")
        result = dict(argv=argv, wall_s=wall, exit_code=proc.returncode, timed_out=expired,
                      memory_peak_bytes=int((group/"memory.peak").read_text()),
                      maxrss_bytes=usage.ru_maxrss*1024, steal_pct=steal,
                      solve_s=solve_time(output))
        if sample_threads:
            result["peak_threads"] = peak
        return result, output
    finally:
        remove_group(group)


def upload(path, prefix):
    subprocess.run(["aws", "s3", "cp", str(path), prefix.rstrip("/")+"/"+path.name,
                    "--only-show-errors"], check=True, timeout=110)


def publish(row, directory, prefix=None):
    fields = ["stage", "deck_id", "simulator", "setting", "threads", "repeat"]
    if row["stage"] == 2 and "role" in row:
        fields.append("role")
    parts = [str(row[k]) for k in fields]
    eng = row.get("engine_id")
    if eng and eng not in (row["simulator"], "ngspice-47"):
        parts.insert(2, re.sub(r"[^a-zA-Z0-9_.-]+", "_", str(eng)))
    target = Path(directory)/("-".join(parts)+".json")
    temp = target.with_suffix(".part")
    temp.write_text(json.dumps(row, allow_nan=False, sort_keys=True)+"\n")
    temp.replace(target)
    if prefix:
        upload(target, prefix)


def _summary(rows):
    if not rows:
        return "MISSING", None
    for r in rows:
        if r["status"] not in ("PASS", "TIMEOUT"):
            return r["status"], None
    n = rows[0].get("reference", {}).get("measured_repeats")
    timeouts = [r for r in rows if r["status"] == "TIMEOUT"]
    if timeouts:
        # Only an early stop without a pass or a strict majority bounds the median.
        if len(timeouts) == len(rows) or len(timeouts) > (n or len(rows)) // 2:
            return "TIMEOUT", min(r.get("reference", {}).get("timeout_s", r.get("wall_s"))
                                  for r in timeouts)
        return "TIMEOUT", None
    if n and sorted(r["repeat"] for r in rows) != list(range(1, n+1)):
        return "INCOMPLETE", None
    return "PASS", statistics.median(r["wall_s"] for r in rows)


def observation_files(directory):
    return (p for p in directory.glob("*.json")
            if p.name not in ("parity.json", "resume-index.json", "quarantine.json",
                              "preflight_ngspice.json"))


def report_rows(directory, *, rerun=False):
    """One attempt, or the committed tracks of a resumed multi-VM campaign."""
    original = sorted(p for p in directory.glob("vm-*") if p.is_dir())
    repeat = sorted(p for p in directory.glob("rerun-*") if p.is_dir())
    if rerun and not repeat:
        raise ValueError("no rerun attempts")
    attempts = original+repeat if rerun else original or repeat
    owners = {}
    rows = []
    for attempt in attempts or [directory]:
        quarantine = attempt/"quarantine.json"
        if quarantine.exists():
            rows.extend(json.loads(quarantine.read_bytes()))
        for path in observation_files(attempt):
            r = json.loads(path.read_bytes())
            if attempts and r["stage"] == 2:
                if rerun and attempt in original:
                    continue  # Only preparation data is shared with the rerun.
                track = f"{r['deck_id']}-{r['threads']}"
                if r.get("reference", {}).get("split_track"):
                    track += "-"+r["role"]
                marker = attempt/(track+".done")
                if not marker.exists():
                    continue
                if marker.read_text().strip() != r["manifest_sha256"]:
                    raise ValueError("checkpoint manifest mismatch")
                if owners.setdefault(track, attempt) != attempt:
                    raise ValueError("multiple completed attempts for one track")
            rows.append(r)
    return rows


def render_report_markdown(results, *, expected=None, allow_legacy_v01=False):
    """Report one run at a time. A shared default may cover both roles."""
    rows = list(results)
    if any(r.get("role", "default") in ROLES and
           (r.get("setting") == "mx" or "mx" in r.get("argv", [])) for r in rows):
        raise ValueError("mx on Page 1")
    if len({(r.get("run_id"), r.get("manifest_sha256")) for r in rows}) > 1:
        raise ValueError("publish reruns separately")
    lines = ["# SKY130 decks where ngspice takes >= 10s", "", "Page 1 · external wall time"]
    timed = [r for r in rows if r.get("stage", 2) == 2 and r.get("role", "default") in ROLES
             and (r.get("repeat", 1) > 0 or r["status"] == "TIMEOUT")]
    exclusions = {}
    for r in rows:
        state = r.get("reference", {}).get("status")
        if r.get("parity_status") == "QUARANTINED":
            state = "QUARANTINED"
        elif r["status"] == "DISPUTED":
            state = "DISPUTED"
        if state in ("DISPUTED", "QUARANTINED", "UNAVAILABLE"):
            exclusions[r["deck_id"]] = (r["cohort"], state)
    for threads in sorted({r.get("threads", 8) for r in timed} or ({8, 1} if exclusions else set())):
        for role in ROLES:
            track = [r for r in timed if r.get("threads", 8) == threads and
                     (r.get("role", "default") == role or
                      role in r.get("reference", {}).get("shared_roles", []))]
            if not track and timed:
                continue
            lines += ["", f"## {threads}T {role}", "", "|Cohort|Deck|ngspice|Zams|ngspice / Zams|",
                      "|---|---|---|---|---|"]
            summaries = {}
            for cohort in ("KNOWN", "UNSEEN"):
                subset = [r for r in track if r["cohort"] == cohort]
                decks = {r["deck_id"] for r in subset}
                decks.update(d for d, (c, _) in exclusions.items() if c == cohort)
                decks.update(r["deck_id"] for r in rows if r.get("cohort") == cohort and
                             r.get("reference", {}).get("admission") in ("medium", "heavy"))
                if expected:
                    decks.update(expected.get(cohort, []))
                ratios, excluded = [], []
                for deck in sorted(decks):
                    group = [r for r in subset if r["deck_id"] == deck]
                    paired_ok = check_paired_group(group, allow_legacy_v01=allow_legacy_v01)
                    (sa, a), (sb, b) = [_summary([r for r in group if r["simulator"] == sim])
                                         for sim in SIMS]
                    if deck in exclusions:
                        sa = sb = exclusions[deck][1]
                    ratio = "—"
                    if sa == sb == "PASS":
                        if paired_ok:
                            ratios.append(a/b)
                            ratio = f"{a/b:.2f}×"
                        else:
                            ratio = "N/A (legacy v0.1)"
                    else:
                        excluded.append(f"- {deck} · ngspice {sa}, Zams {sb}")
                        if paired_ok and sa == "TIMEOUT" and sb == "PASS" and a is not None:
                            ratio = f">= {a/b:.2f}×"
                        if paired_ok and sb == "TIMEOUT" and sa == "PASS" and b is not None:
                            ratio = f"Zams slower by >= {b/a:.2f}×"
                    lines.append(f"|{cohort}|{deck}|{sa}|{sb}|{ratio}|")
                summaries[cohort] = ratios, len(decks), excluded
            means = {}
            for cohort, (ratios, total, excluded) in summaries.items():
                lines += ["", f"### {cohort}"] + excluded
                result = "n/a"
                if ratios:
                    means[cohort] = statistics.geometric_mean(ratios)
                    result = f"{means[cohort]:.3f}×"
                lines.append(f"Geomean {result} · N_pass/N_total {len(ratios)}/{total}")
            gap = f"{means['KNOWN']/means['UNSEEN']:.3f}×" if len(means) == 2 else "n/a"
            lines.append("Cohort A/B gap "+gap)
    for status in ("DISPUTED", "ZAMS_REF_MISMATCH"):
        ids = sorted({r["deck_id"] for r in rows if r["status"] == status or r.get("reference", {}).get("status") == status or
                      r.get("reference", {}).get("diagnostic") == status})
        lines.append(f"{status} {len(ids)} "+", ".join(ids))
    lines += ["", "## Smoke tests (unscored)"]
    lines.extend(sorted({r["deck_id"] for r in rows if r.get("cohort") == "SMOKE"}))
    lines += ["", "## Quarantined and unavailable references"]
    lines.extend(sorted({f"- {r['deck_id']} {r['status']} · {r['reason']}" for r in rows
                         if r.get("parity_status") == "QUARANTINED" or
                         r.get("reference", {}).get("status") == "UNAVAILABLE"}))
    lines += ["", "## INELIGIBLE"]
    lines.extend(sorted({f"- {r['deck_id']} {r['status']} · {r['reason']}" for r in rows
                         if r.get("reference", {}).get("admission") == "INELIGIBLE"}))
    lines += ["", "## Page 2 · ngspice 8T solve-only admission"]
    for r in rows:
        if r.get("stage") == 1 and "admission" in r.get("reference", {}):
            solve = "unavailable" if r["solve_s"] is None else f"{r['solve_s']} s"
            lines.append(f"- {r['deck_id']} {solve} ({r['reference']['admission']})")
    ulp_groups = defaultdict(list)
    for r in rows:
        if r.get("determinism_0ulp"):
            ulp_groups[(r["deck_id"], r.get("engine_id", r.get("simulator")))].append(r)
    if ulp_groups:
        lines += ["", "## Page 2 · 0-ULP thread determinism (informational, non-gating)"]
        for (deck_id, eng), grp in sorted(ulp_groups.items()):
            status, max_ulp = _aggregate_0ulp_status(grp)
            detail = f" (max_ulp={max_ulp})" if max_ulp is not None else ""
            lines.append(f"- {deck_id} {eng}: {status}{detail}")
    lines += ["", "## Appendix · ORACLE — EXCLUDES SEARCH COST"]
    lines.extend(f"- {r['deck_id']} {r['simulator']} {r['wall_s']} s" for r in rows if r.get("role") == "oracle")
    return "\n".join(lines)+"\n"


def _aggregate_0ulp_status(rows):
    """Aggregate 0-ULP statuses across all rows: DIFF dominates PASS dominates NOT_RUN."""
    statuses = []
    max_ulp = None
    for r in rows:
        info = r.get("determinism_0ulp")
        if not info:
            continue
        st = info.get("status") if isinstance(info, dict) else str(info)
        if st:
            statuses.append(st)
        if isinstance(info, dict) and info.get("max_ulp_diff") is not None:
            u = info["max_ulp_diff"]
            max_ulp = u if max_ulp is None else max(max_ulp, u)
    if "DIFF" in statuses:
        return "DIFF", max_ulp
    if "PASS" in statuses:
        return "PASS", max_ulp
    return "NOT_RUN", None


def render_minor_refresh_markdown(results, prev_engine, new_engine, *,
                                  setting="default", anchor_ref=None, expected=None):
    """MINOR_REFRESH Page-1: same-VM paired 8T Zams vPrev vs vNew ONLY (Core decks only)."""
    if not _valid_id(prev_engine) or not _valid_id(new_engine) or prev_engine == new_engine:
        raise ValueError("MINOR_REFRESH requires two distinct engine IDs")
    rows = list(results)
    if len({(r.get("run_id"), r.get("manifest_sha256")) for r in rows}) > 1:
        raise ValueError("publish reruns separately")
    if any(r.get("cohort") not in ("KNOWN", "UNSEEN", "SMOKE") for r in rows):
        raise ValueError("MINOR_REFRESH is Core cohorts only (KNOWN/UNSEEN/SMOKE)")

    exclusions = {}
    for r in rows:
        state = r.get("reference", {}).get("status")
        if r.get("parity_status") == "QUARANTINED":
            state = "QUARANTINED"
        elif r.get("status") == "DISPUTED":
            state = "DISPUTED"
        if state in ("DISPUTED", "QUARANTINED", "UNAVAILABLE"):
            exclusions[r["deck_id"]] = (r["cohort"], state)

    # Strictly filter to 8T, role=default, requested setting, keeping repeat-0 TIMEOUTs
    timed = [
        r for r in rows
        if r.get("stage", 2) == 2
        and r.get("threads") == 8
        and r.get("role", "default") == "default"
        and r.get("setting") == setting
        and r.get("engine_id") in (prev_engine, new_engine)
        and (r.get("repeat", 0) > 0 or r.get("status") == "TIMEOUT")
    ]
    lines = [
        f"# MINOR_REFRESH · {prev_engine} vs {new_engine} (same-VM paired 8T, setting={setting})",
        "",
        "Page 1 · external wall time (same-VM paired; zero cross-VM ngspice timing ratios)",
    ]
    if anchor_ref:
        lines.append(f"Historical CANONICAL_PAIRED ngspice-47 anchor (non-paired context only): {anchor_ref}")
    lines += ["", f"|Cohort|Deck|{prev_engine}|{new_engine}|{prev_engine} / {new_engine}|0-ULP (info)|",
              "|---|---|---|---|---|---|"]
    for cohort in ("KNOWN", "UNSEEN"):
        subset = [r for r in timed if r.get("cohort") == cohort]
        decks = {r["deck_id"] for r in subset}
        decks.update(d for d, (c, _) in exclusions.items() if c == cohort)
        if expected:
            decks.update(expected.get(cohort, []))
        ratios = []
        for deck in sorted(decks):
            group = [r for r in subset if r["deck_id"] == deck]
            paired_ok = check_paired_group(group, allow_legacy_v01=False) if group else False
            ga = [r for r in group if r.get("engine_id") == prev_engine]
            gb = [r for r in group if r.get("engine_id") == new_engine]
            if deck in exclusions:
                sa = sb = exclusions[deck][1]
                a = b = None
            else:
                sa, a = _summary(ga)
                sb, b = _summary(gb)
            ratio = "—"
            if sa == sb == "PASS" and paired_ok:
                ratios.append(a / b)
                ratio = f"{a / b:.3f}×"
            ulp_label, _ = _aggregate_0ulp_status(gb)
            lines.append(f"|{cohort}|{deck}|{sa}|{sb}|{ratio}|{ulp_label}|")
        gm = f"{statistics.geometric_mean(ratios):.3f}×" if ratios else "n/a"
        lines.append(f"Geomean {cohort} {gm} · N_pass/N_total {len(ratios)}/{len(decks)}")
    return "\n".join(lines) + "\n"


class Deadline(Exception):
    """All completed runs are durable. Continue with another VM."""


def deck_input(d, setting, root):
    recipe = d["recipe"]
    asset = (root/(d["id"]+".sp")).read_text()
    stimulus = fetch.render_stimulus(d, root, asset)
    lines = [d["id"], '.lib "$PDK_ROOT/$PDK/libs.tech/ngspice/sky130.lib.spice" tt',
             ".param mc_mm_switch=0 mc_pr_switch=0", f".temp {d.get('temperature_c', 27)}",
             stimulus, ".save "+" ".join(recipe["score"]["vectors"])]
    if setting in ("ref-a", "ref-b"):
        lines.append(".options "+(verify.REF_A if setting == "ref-a" else verify.REF_B))
    elif setting == "diagnostic":
        lines.append(".options reltol="+DIAGNOSTIC_RELTOL)
    elif setting.startswith(("klu-", "sparse-")) and setting != DEFAULTS["ngspice"]:
        lines.append(".options reltol="+setting.split("-", 1)[1])
    if recipe["analysis"] == "sim":
        step = recipe["tmax_s"]
        limit = step/2 if setting in ("ref-a", "ref-b") else step
        uic = " uic" if recipe.get("uic") else ""
        lines.append(f".tran {step} {recipe['stop_s']} 0 {limit}{uic}")
    lines.append(".end")
    text = "\n".join(lines)+"\n"
    fetch.check_mc(text)
    return text.replace("$PDK_ROOT/$PDK", str(root/"sky130A"))


def score_options(d):
    r = d["recipe"]
    opts = dict(r["score"])
    if r["analysis"] != "sim":
        opts["dc"] = True
    else:
        opts["final_time_s"] = r["stop_s"]
        if d["domain"] == "analog":
            n = r["intervals"]
            # UIC trajectories can have different first accepted times above zero.
            start_s = r["tmax_s"] if r.get("uic") else 0.0
            opts["grid"] = [start_s + (r["stop_s"] - start_s) * i / n for i in range(n+1)]
    return opts


def ngspice_deck(text, solver):
    title, _, body = text.partition("\n")
    return title+"\n.options klu\n"+body if solver == "klu" else text


def run_analysis(text, sim, analysis, threads, setting, role, directory, guard, cgroup,
                 memory_max=DEFAULT_MEMORY, *, sample_threads=False, binary=None):
    """Inputs are outside the simulator HOME. No process shares an init file."""
    timeout = REFERENCE_TIMEOUT if setting in ("ref-a", "ref-b") else SCORED_TIMEOUT[threads]
    solver = "sparse" if setting.startswith("sparse-") else "klu"
    with tempfile.TemporaryDirectory(dir=directory) as tmp:
        base = Path(tmp).resolve()
        home, raw, deck = base/"home", base/"out.raw", base/"deck.sp"
        home.mkdir()
        deck.write_text(ngspice_deck(text, solver) if sim == "ngspice" else text)
        if sim == "ngspice":
            argv = build_ngspice_command(deck, raw, threads, home=home, solver=solver)
        else:
            preset = setting if setting in ("cx", "ax", "mx") else None
            argv = build_zams_command(deck, raw, threads, subcommand=analysis, preset=preset,
                                      home=home, role=role, diagnostic=setting == "diagnostic",
                                      binary=binary or "zams")
        guard(timeout)
        started = datetime.now(timezone.utc).isoformat()
        result, log = timed_process(argv, home, threads, timeout, cgroup,
                                    sample_threads=sample_threads, memory_max=memory_max)
        if role == "preflight" and sim == "ngspice":
            result["log_tail"] = [line for line in log.splitlines() if line.strip()][-15:]
        status, reason = classify_exit(result["exit_code"], result["timed_out"], sim)
        plot = None
        if status is None:
            try:
                if sim == "ngspice" and solver == "klu":
                    assert_ngspice_klu_log(log)
                plot = verify.read_raw(raw)
                verify._valid(plot)
            except RuntimeError as exc:
                if role != "preflight":
                    raise
                status, reason = "WRONG", str(exc)
            except (OSError, ValueError, KeyError) as exc:
                plot = None
                status, reason = "WRONG", str(exc)
        result.update(status=status, reason=reason, started_at=started,
                      solver=solver if sim == "ngspice" else "zams",
                      reference={"timeout_s": timeout})
        return result, plot


def run_parity(manifest, directory, guard, cgroup, work, prefix=None,
               memory_max=DEFAULT_MEMORY, *, ngspice_only=False):
    check_openmp()
    sims = ("ngspice",) if ngspice_only else SIMS
    role = "preflight" if ngspice_only else "reference"
    measurements = [{} for _ in sims]
    evidence = []
    pdk = str(directory/"sky130A")
    probe, waveform = run_analysis(verify.thread_probe_deck().replace("$PDK_ROOT/$PDK", pdk),
                                   "ngspice", "sim", 8, "default", role, work, guard, cgroup,
                                   memory_max, sample_threads=True)
    peak = probe["peak_threads"]
    probe_error = probe.get("reason")
    try:
        if not waveform or "i(vd)" not in waveform or not math.isclose(
                verify._times(waveform)[-1], verify.PROBE_STOP_S, rel_tol=1e-12):
            raise ValueError("incomplete thread probe")
    except (KeyError, TypeError, ValueError) as exc:
        probe_error = probe_error or str(exc)
    for key, text in verify.parity_benches(manifest["passives"]).items():
        analysis = "dc" if ".dc " in text else ("op" if ".op\n" in text else "ac")
        text = text.replace("$PDK_ROOT/$PDK", pdk)
        for sim, values in zip(sims, measurements):
            result, plot = run_analysis(text, sim, analysis, 8, "default", role, work,
                                        guard, cgroup, memory_max, sample_threads=False)
            item = dict(family=key[0], test=key[1], simulator=sim,
                        reason=result.get("reason"), values=None)
            evidence.append(item)
            if plot:
                try:
                    data = verify.parity_values(key[1], plot)
                    if len(data) != (121 if key[1] == "iv" else 1) or not all(
                            math.isfinite(x) for x in data):
                        raise ValueError("invalid measurement")
                    if ngspice_only and (not any(data) or (key[1] != "iv" and data[0] <= 0)):
                        raise ValueError("inactive device")
                    item["values"] = values[key] = data
                except (ValueError, KeyError, ArithmeticError, TypeError) as exc:
                    item["reason"] = str(exc)
    if ngspice_only:
        bad = sorted({item["family"] for item in evidence if item["values"] is None})
    else:
        bad = verify.evaluate_parity(*measurements, manifest["passives"])
    path = work/"parity.json"
    path.write_text(json.dumps(dict(bad=bad, measurements=evidence, peak_threads=peak,
                                    probe_error=probe_error, probe_wall_s=probe.get("wall_s")),
                               allow_nan=False)+"\n")
    if prefix:
        upload(path, prefix)
    if peak < 8:
        raise RuntimeError(f"ngspice thread mismatch: expected at least 8, observed {peak}")
    if probe_error:
        raise RuntimeError("ngspice thread probe failed: "+probe_error)
    return bad


def version_info(sim, directory):
    with tempfile.TemporaryDirectory(dir=directory) as home:
        output = subprocess.check_output([sim, "--version"], env={**os.environ, "HOME": home},
                                         cwd=home, text=True, timeout=20).strip()
    expected = "ngspice-47" if sim == "ngspice" else "0.61.0"
    if expected not in output:
        raise RuntimeError(f"wrong {sim} version")
    return dict(version=output, binary_sha256=fetch.sha256(shutil.which(sim)),
                osdi_sha256=fetch.sha256(OSDI) if sim == "zams" else None)


def read_checkpoint(url, compressed=False):
    if not fetch.https(url):
        raise ValueError("invalid checkpoint URL")
    with urlopen(url, timeout=120) as response:
        if not fetch.https(response.geturl()):
            raise ValueError("insecure checkpoint redirect")
        if compressed:
            with gzip.GzipFile(fileobj=response) as stream:
                return json.load(stream)
        return json.load(response)


def preflight_row(deck, result, plot, memory_max=DEFAULT_MEMORY):
    row = {k: result[k] for k in ("solve_s", "wall_s", "maxrss_bytes", "memory_peak_bytes")}
    solve = row["solve_s"]
    size = admission(solve) if solve is not None else "INELIGIBLE"
    row.update(deck_id=deck["id"], parse_status=result["status"] or "PASS",
               admission=size, in_window=size in ("medium", "heavy"),
               rss_ok=row["maxrss_bytes"] <= memory_max,
               vectors=deck["recipe"]["score"]["vectors"], vectors_ok=False,
               reason=result["reason"])
    if result["status"] is None:
        try:
            row["activity"] = verify.check_activity(deck, plot)
            score = verify.SCORERS[deck["domain"]](plot, plot, **score_options(deck))
            row["vectors_ok"] = score["status"] == "PASS"
            if not row["vectors_ok"]:
                row["reason"] = "self-score failed: "+score["reason"]
        except (ValueError, KeyError, TypeError, ArithmeticError) as exc:
            row["reason"] = str(exc)
    if row["parse_status"] != "PASS" or not row["vectors_ok"]:
        row["log_tail"] = result.get("log_tail", [])
    if not row["in_window"] and not row["reason"]:
        row["reason"] = "missing solve time" if solve is None else "outside 10–600 s"
    if not row["rss_ok"] and not row["reason"]:
        row["reason"] = "RSS exceeds memory limit"
    return row


def print_preflight(report):
    def seconds(value):
        return "—" if value is None else f"{value:.3f}"

    def line(cells):
        print("|"+"|".join(cells)+"|")

    print(f"## ngspice 8T default preflight — {report['status']}\n")
    print("Step 0", report["step0_error"] or "PASS", "\n")
    refs = report.get("preflight_refs")
    columns = ["Deck", "Parse", "Solve s", "Wall s", "RSS MiB", "Peak MiB", "10–600 s", "Signals"]
    if refs:
        columns += ["ref-a wall s", "ref-a solve s", "ref-b wall s", "ref-b solve s", "Agreement"]
    line(columns+["Reason"])
    line(["---"]*(len(columns)+1))
    for row in report["decks"]:
        cells = [row["deck_id"], row["parse_status"], seconds(row["solve_s"]), seconds(row["wall_s"]),
                 f"{row['maxrss_bytes']/2**20:.1f}", f"{row['memory_peak_bytes']/2**20:.1f}",
                 "yes" if row["in_window"] else "no", "PASS" if row["vectors_ok"] else "FAIL"]
        if refs:
            for setting in ("ref-a", "ref-b"):
                ref = row.get(setting, {})
                cells += [seconds(ref.get("wall_s")), seconds(ref.get("solve_s"))]
            cells.append(row["ref_status"])
        line(cells+[row["reason"] or ""])


class Runner:
    def __init__(self, args, manifest):
        self.args, self.m = args, manifest
        self.root = args.inputs.resolve()
        self.out = args.output.resolve()/args.run_id
        self.out.mkdir(parents=True, exist_ok=True)
        self.digest = fetch.sha256(args.manifest)
        self.boot_id = getattr(args, "boot_id", None) or read_boot_id()
        self.campaign_mode = getattr(args, "campaign_mode", "CANONICAL_PAIRED")
        self.image_digest = getattr(args, "image_digest", None) or os.environ.get("OSB_IMAGE_DIGEST")
        self.memory_max = getattr(args, "memory_max", DEFAULT_MEMORY)
        self.instance_type = getattr(args, "instance_type", "m8a.2xlarge")
        budget = getattr(args, "budget_s", DEFAULT_BUDGET_S)
        self.end = time.monotonic()+min(budget, args.deadline-time.time())
        self.rows = []
        self.done = {}
        self.stopped = set()
        self.decks = []
        self.refs = {}
        self.solves = {}
        self.meta = {}
        self.cache = self.out/"refs"/self.digest
        self.cache.mkdir(parents=True, exist_ok=True)
        for path in sorted(observation_files(self.out)):
            r = json.loads(path.read_bytes())
            stored_inst = r.get("instance") if isinstance(r.get("instance"), dict) else {}
            if (not args.resume or r["manifest_sha256"] != self.digest
                    or not _valid_id(args.instance)
                    or not _valid_id(stored_inst.get("id"))
                    or stored_inst.get("id") != args.instance):
                raise ValueError("resume requires matching manifest and host")
            if not _valid_id(stored_inst.get("boot_id")) or stored_inst.get("boot_id") != self.boot_id:
                raise ValueError("resume requires matching kernel boot_id")
            if r["run_id"] != args.run_id:
                raise ValueError("wrong resume run ID")
            if r["stage"] == 0 and not self.cache_path(r).exists():
                continue
            self.remember(r)
            if args.s3_prefix:
                upload(path, args.s3_prefix)

    def cache_path(self, r):
        return self.cache/(r["deck_sha256"]+"-"+r["setting"]+".json.gz")

    def save_reference(self, r, plot, *, publish_cache=True):
        path = self.cache_path(r)
        temp = path.with_suffix(".part")
        with gzip.open(temp, "wt", compresslevel=1) as stream:
            json.dump(dict(row=r, plot=plot), stream, allow_nan=False)
        temp.replace(path)
        if publish_cache and self.args.s3_prefix:
            upload(path, self.args.s3_prefix+"/refs/"+self.digest)

    def restore(self, url_file, decks):
        """Import only preparation data. No measured block can cross hosts."""
        index = read_checkpoint(url_file.read_text().strip())
        hashes = {d["id"]: d["hash"] for d in decks}
        for name, url in index.items():
            self.guard(120)
            cached = name.startswith("refs/")
            entry = read_checkpoint(url, cached)
            r = entry["row"] if cached else entry
            sim = r["simulator"]
            meta = self.meta.get(sim, {})
            if (r["stage"] != (0 if cached else 1) or r["run_id"] != self.args.run_id
                    or r["manifest_sha256"] != self.digest or r["deck_sha256"] != hashes.get(r["deck_id"])
                    or sim not in CHECKPOINT_FIELDS
                    or any(not meta.get(k) or r.get(k) != meta[k] for k in CHECKPOINT_FIELDS[sim])):
                raise ValueError("checkpoint does not match campaign or simulator")
            if (r["stage"], resume_key(r)) in self.done:
                continue
            if cached:
                if r["setting"] not in ("ref-a", "ref-b", "diagnostic") or name != str(
                        self.cache_path(r).relative_to(self.out)):
                    raise ValueError("invalid reference checkpoint")
                self.save_reference(r, entry["plot"], publish_cache=False)
            self.remember(r)

    def remember(self, r):
        self.rows.append(r)
        key = r["stage"], resume_key(r)
        self.done[key] = r
        if r["stage"] == 2 and r["timed_out"]:
            self.stopped.add(key[1][:-1])

    def guard(self, timeout):
        if not can_start_run(self.end-time.monotonic(), timeout):
            raise Deadline

    def one(self, d, sim, setting, threads, stage, role, repeat=0, block=0, order=0,
            shared=False, split=False, pair_id=None, engine_id=None, binary=None):
        eng = engine_id or ("ngspice-47" if sim == "ngspice" else sim)
        key = d["id"], eng, setting, threads, role if stage == 2 else None, repeat
        old = self.done.get((stage, key))
        if old:
            if old["deck_sha256"] != d["hash"]:
                raise ValueError("deck changed during resume")
            if stage == 2 and (old.get("pair_id") != pair_id
                               or old.get("block") != block or old.get("order") != order):
                raise ValueError("Stage-2 pairing metadata changed during resume")
            plot = None
            if stage == 0:
                with gzip.open(self.cache_path(old), "rt") as stream:
                    plot = json.load(stream)["plot"]
            return old, plot
        if stage == 2 and key[:-1] in self.stopped:
            return None, None
        extra = {"binary": binary} if binary is not None else {}
        result, plot = run_analysis(deck_input(d, setting, self.root), sim, d["recipe"]["analysis"],
                                    threads, setting, role, self.out, self.guard, self.args.cgroup,
                                    self.memory_max, **extra)
        meta_entry = self.meta.get(eng) or self.meta[sim]
        result.update(schema_version="bench.result/2", run_id=self.args.run_id,
                      manifest_sha256=self.digest, deck_id=d["id"], deck_sha256=d["hash"],
                      license=d["spdx_license"], cohort=d["cohort"], simulator=sim,
                      engine_id=eng, image_digest=self.image_digest,
                      adapter_version=ADAPTER_VERSION, campaign_mode=self.campaign_mode,
                      pair_id=pair_id, determinism_0ulp=None,
                      threads=threads, stage=stage, role=role, setting=setting, repeat=repeat,
                      block=block, order=order, accuracy={}, parity_status="PASS",
                      instance={"id": self.args.instance, "type": self.instance_type,
                                "boot_id": self.boot_id, "baseline": self.baseline},
                      **meta_entry)
        if stage == 2:
            result["reference"]["measured_repeats"] = measured_repeats(self.solves[d["id"]], threads)
        if shared:
            result["reference"]["shared_roles"] = list(ROLES)
        if split:
            result["reference"]["split_track"] = True
        if stage:
            ref, info = self.refs[d["id"]]
            result["reference"].update(info)
            if result["status"] is None:
                score = verify.SCORERS[d["domain"]](ref, plot, **score_options(d))
                result.update(accuracy=score, status=score["status"], reason=score.get("reason"))
                if sim == "zams" and info["diagnostic"] == "ZAMS_REF_MISMATCH":
                    result.update(status="ZAMS_REF_MISMATCH", reason="tightened diagnostic failed")
        return result, plot

    def finish(self, r, before, after, *, close_block=False, plot=None):
        if r is None or (not close_block and (r["stage"], resume_key(r)) in self.done):
            return
        walls = []
        if r["stage"] == 2 and r["repeat"] and r["status"] == "PASS":
            peers = [v for v in self.rows if v["stage"] == 2 and v["repeat"] and
                     v is not r and resume_key(v)[:-1] == resume_key(r)[:-1]]
            if len(peers)+1 == measured_repeats(self.solves[r["deck_id"]], r["threads"]):
                walls = [v["wall_s"] for v in peers]+[r["wall_s"]]
        flags = noise_flags(walls, r["steal_pct"], before, after, self.baseline)
        if close_block:
            flags = sorted(set(flags + r["noise_flags"]))
        r.update(calib_before=before, calib_after=after, noise_flags=flags)
        noisy = bool(flags and r["stage"] == 2 and r["repeat"])
        if r["stage"] == 2 and r["repeat"]:
            r["timing_status"] = "NOISY" if noisy else "OK"
        if noisy and r["status"] == "PASS":
            r.update(status="NOISY", reason=", ".join(flags))
        publish(r, self.out, self.args.s3_prefix)
        if noisy and not (self.out/"noisy.done").exists():
            self.marker("noisy")
        if r["stage"] == 0:
            self.save_reference(r, plot)
        if not close_block:
            self.remember(r)

    def reference(self, d):
        plots = []
        for setting, sim in [("ref-a", "ngspice"), ("ref-b", "ngspice"), ("diagnostic", "zams")]:
            before = calibrate()
            r, plot = self.one(d, sim, setting, 8, 0, "reference")
            if sim == "ngspice" and (not plot or r["status"] in ("TIMEOUT", "CRASH", "INCONCLUSIVE")):
                r["reference"]["status"] = "UNAVAILABLE"
                r["status"] = r["status"] or "INCONCLUSIVE"
                if not (r["reason"] or "").startswith("reference unavailable"):
                    r["reason"] = f"reference unavailable ({setting}): "+(r["reason"] or "missing plot")
                self.finish(r, before, calibrate())
                return
            plots.append(plot or {})
            if len(plots) == 1:
                score = verify.SCORERS[d["domain"]](plots[0], plots[0], **score_options(d))
                if not r["status"]:
                    r.update(status=score["status"], accuracy=score, reason=score.get("reason"))
            else:
                info = verify.check_reference(d["domain"], *plots, **score_options(d))
                r["reference"].update(info)
                if not r["status"]:
                    status = info["status"] if sim == "ngspice" else info["diagnostic"]
                    r["status"] = "PASS" if status in ("MATCH", "VALID") else status
            self.finish(r, before, calibrate(), plot=plot)
        if info["status"] == "DISPUTED":
            return
        self.refs[d["id"]] = (plots[0], info)
        before = calibrate()
        r, _ = self.one(d, "ngspice", DEFAULTS["ngspice"], 8, 1, "stage1")
        solve = r["solve_s"]
        if solve is None or r["status"] in ("TIMEOUT", "CRASH", "INCONCLUSIVE"):
            size = "INELIGIBLE"
            if solve is None and r["status"] == "PASS":
                r["status"] = "INCONCLUSIVE"
            r["reason"] = r["reason"] or ("missing 8T solve time" if solve is None else "8T run failed")
        else:
            size = admission(solve)
            if size == "INELIGIBLE":
                r["reason"] = r["reason"] or "8T solve time exceeds 600 s"
        if size == "SMOKE":
            r["cohort"] = "SMOKE"
        r["reference"]["admission"] = size
        self.finish(r, before, calibrate())
        if size in ("medium", "heavy"):
            self.solves[d["id"]] = solve
            self.decks.append(d)

    def qualify(self, threads):
        known = [d for d in self.decks if d["cohort"] == "KNOWN"]
        if not known:
            raise RuntimeError("no eligible cohort A decks")
        chosen = {}
        for sim in SIMS:
            rows = []
            for d in known:
                settings = qualification_settings(sim, d)
                for setting in settings:
                    before = calibrate()
                    r, _ = self.one(d, sim, setting, threads, 1, "stage1")
                    self.finish(r, before, calibrate())
                    rows.append(r)
                if sim == "ngspice" and len(settings) == 3 and not any(
                        r["status"] == "PASS" for r in rows if r["deck_id"] == d["id"]):
                    for setting in qualification_settings(sim, d, True)[3:]:
                        before = calibrate()
                        r, _ = self.one(d, sim, setting, threads, 1, "stage1")
                        self.finish(r, before, calibrate())
                        rows.append(r)
            # A global setting must also be executable without exceptions on holdouts.
            if sim == "ngspice" and any(d["recipe"]["nodes"] >= 5000 and
                    (d["cohort"] == "UNSEEN" or any(r["deck_id"] == d["id"] and r["solver"] == "klu"
                    and r["status"] == "PASS" for r in rows)) for d in self.decks):
                rows = [r for r in rows if r["solver"] == "klu"]
            if sim == "zams":
                # Presets apply only to the sim track. DC and op have one fixed configuration.
                transient = {d["id"] for d in known if d["recipe"]["analysis"] == "sim"}
                if transient:
                    rows = [r for r in rows if r["deck_id"] in transient]
            chosen[sim] = select_global_config(rows, known)
        return chosen

    def timed(self, d, threads, chosen, only_role=None):
        repeats = measured_repeats(self.solves[d["id"]], threads)
        if d["recipe"]["analysis"] != "sim":
            chosen = dict(chosen, zams="default")
        plan = stage2_plan(d["hash"], DEFAULTS, chosen, repeats, only_role)
        role_scope = only_role or "both"
        chosen_key = ",".join(f"{k}={v}" for k, v in sorted(chosen.items()))
        pair_id = hashlib.sha256(
            f"{self.args.run_id}|{self.boot_id}|{d['id']}|{threads}|{role_scope}|{chosen_key}".encode()
        ).hexdigest()[:16]
        for block, (repeat, commands) in enumerate(plan):
            before = calibrate()
            completed = []
            for order, (sim, setting, role) in enumerate(commands):
                r, _ = self.one(d, sim, setting, threads, 2, role, repeat, block, order,
                                only_role is None and DEFAULTS[sim] == chosen[sim],
                                only_role is not None, pair_id=pair_id)
                if r is None or (2, resume_key(r)) in self.done:
                    continue
                # Persist immediately, even if the other process never starts.
                after = calibrate()
                self.finish(r, before, after)
                completed.append(r)
            # Upsert the first observation with the common end-of-block probe.
            for r in completed[:-1]:
                self.finish(r, before, after, close_block=True)

    def preflight_analysis(self, deck, setting):
        return run_analysis(deck_input(deck, setting, self.root), "ngspice",
                            deck["recipe"]["analysis"], 8, setting, "preflight",
                            self.out, self.guard, self.args.cgroup, self.memory_max)

    def preflight_references(self, deck, row):
        # Keep partial timings if the watchdog stops us between references.
        row["ref_status"] = "INCOMPLETE"
        plots = []
        for setting in ("ref-a", "ref-b"):
            result, plot = self.preflight_analysis(deck, setting)
            ref = dict(wall_s=result["wall_s"], solve_s=result["solve_s"],
                       status=result["status"] or "PASS", reason=result["reason"])
            if ref["status"] == "PASS" and ref["solve_s"] is None:
                ref.update(status="FAIL", reason="missing solve time")
            if ref["status"] == "PASS" and result["maxrss_bytes"] > self.memory_max:
                ref.update(status="FAIL", reason="RSS exceeds memory limit")
            if ref["status"] != "PASS":
                ref["log_tail"] = result.get("log_tail", [])
                row["reason"] = row["reason"] or f"{setting}: {ref['reason'] or ref['status']}"
                plot = None
            row[setting] = ref
            plots.append(plot)
        info = verify.check_reference(deck["domain"], *plots, **score_options(deck))
        row["ref_status"] = "PASS" if info["status"] == "VALID" else info["status"]
        if row["ref_status"] != "PASS" and not row["reason"]:
            row["reason"] = info.get("reason") or info["agreement"]["reason"]

    def ngspice_preflight(self):
        report = dict(run_id=self.args.run_id, manifest_sha256=self.digest,
                      instance=dict(id=self.args.instance, type=self.instance_type),
                      memory_max_bytes=self.memory_max, threads=8, setting=DEFAULTS["ngspice"],
                      ngspice=version_info("ngspice", self.out), step0_error=None, decks=[],
                      preflight_refs=getattr(self.args, "preflight_refs", False), status="INCOMPLETE")
        path = self.out/"preflight_ngspice.json"
        try:
            try:
                bad = run_parity(self.m, self.root, self.guard, self.args.cgroup, self.out,
                                 memory_max=self.memory_max, ngspice_only=True)
                if bad:
                    report["step0_error"] = "failed devices: "+", ".join(bad)
            except RuntimeError as exc:
                report["step0_error"] = str(exc)
            for group in fetch.GROUPS:
                for deck in self.m["cohorts"][group]:
                    row = preflight_row(deck, *self.preflight_analysis(deck, report["setting"]),
                                        self.memory_max)
                    report["decks"].append(row)
                    if report["preflight_refs"]:
                        self.preflight_references(deck, row)
            ok = not report["step0_error"] and all(
                r["vectors_ok"] and r["in_window"] and r["rss_ok"]
                and (not report["preflight_refs"] or r["ref_status"] == "PASS")
                for r in report["decks"])
            report["status"] = "PASS" if ok else "FAIL"
            return ok
        finally:
            path.write_text(json.dumps(report, indent=2, allow_nan=False)+"\n")
            print_preflight(report)

    def run(self):
        self.guard(1200)
        fetch.verify_staged(self.m, self.root, OSDI)
        if getattr(self.args, "ngspice_only_preflight", False):
            return self.ngspice_preflight()
        assert_swap_zero()
        probes = [calibrate() for _ in range(5)]
        self.baseline = {k: statistics.median(x[k] for x in probes) for k in METRICS}
        # Native ngspice and OSDI binaries may differ across VMs. Record both builds.
        dockerfile = fetch.sha256(Path(__file__).with_name("Dockerfile"))
        self.meta = {s: dict(version_info(s, self.out), dockerfile_sha256=dockerfile) for s in SIMS}
        self.meta["ngspice"]["source_sha256"] = self.m["simulators"]["ngspice-47"]["sha256"]
        for row in self.rows:
            if any(k not in row or row[k] != value for k, value in self.meta[row["simulator"]].items()):
                raise ValueError("binary changed during resume")
        bad = set(run_parity(self.m, self.root, self.guard, self.args.cgroup, self.out,
                             self.args.s3_prefix, self.memory_max))
        failed_mos = bad.intersection(verify.STEP0_PARITY["mos"])
        if failed_mos:
            raise RuntimeError("MOS parity failed: "+", ".join(sorted(failed_mos)))
        decks, quarantine = [], []
        for group, label in fetch.GROUPS.items():
            for d in self.m["cohorts"][group]:
                text = deck_input(d, "default", self.root)
                deck = dict(d, cohort=label, hash=hashlib.sha256(text.encode()).hexdigest())
                decks.append(deck)
                failed = sorted(bad.intersection(fetch.passive_families(text)))
                if failed:
                    quarantine.append(dict(deck_id=d["id"], deck_sha256=deck["hash"], cohort=label,
                                           manifest_sha256=self.digest, run_id=self.args.run_id,
                                           stage=0, status="INCONCLUSIVE", parity_status="QUARANTINED",
                                           reason="passive parity failed: "+", ".join(failed)))
        if quarantine:
            path = self.out/"quarantine.json"
            path.write_text(json.dumps(quarantine)+"\n")
            if self.args.s3_prefix:
                upload(path, self.args.s3_prefix)
        if getattr(self.args, "cache_url_file", None):
            self.restore(self.args.cache_url_file, decks)
        self.rows.extend(quarantine)
        excluded = {q["deck_id"] for q in quarantine}
        for d in decks:
            if d["id"] not in excluded:
                self.reference(d)
        have_known = any(d["cohort"] == "KNOWN" for d in self.decks)
        for threads in (8, 4, 1):
            if not self.decks:
                break
            saved = [x.split("_", 2) for x in self.args.selections if x.startswith(str(threads)+"_")]
            if saved:
                if len(saved) != 1:
                    raise ValueError("conflicting global settings")
                selected = dict(zip(SIMS, saved[0][1:]))
            elif not have_known:
                selected = DEFAULTS
            else:
                selected = self.qualify(threads)
                self.marker(f"config-{threads}_{selected['ngspice']}_{selected['zams']}")
            if threads == 4:
                continue
            for deck in self.decks:
                track = f"{deck['id']}-{threads}"
                if track in self.args.completed:
                    continue
                chosen = selected if deck["recipe"]["analysis"] == "sim" else dict(selected, zams="default")
                repeats = measured_repeats(self.solves[deck["id"]], threads)
                roles = track_roles(threads, chosen, repeats) if have_known else ("default",)
                for role in roles:
                    name = track if role is None else track+"-"+role
                    if name not in self.args.completed:
                        self.timed(deck, threads, chosen, role)
                        self.marker(name)
        self.marker("complete")

    def check_0ulp_for_deck(self, d, engine_id, plot_8t, *, binary=None):
        """Informational 1T == 4T == 8T 0-ULP check (never gates Page-1 pass/fail)."""
        if plot_8t is None:
            return {"status": "NOT_RUN", "max_ulp_diff": None, "vector": None}
        vectors = d["recipe"]["score"]["vectors"]
        worst_status = "PASS"
        max_ulp = 0
        worst_vec = None
        for thr in (1, 4):
            extra = {"binary": binary} if binary is not None else {}
            res, plot_t = run_analysis(
                deck_input(d, "default", self.root), "zams", d["recipe"]["analysis"],
                thr, "default", "stage1", self.out, self.guard, self.args.cgroup,
                self.memory_max, **extra,
            )
            if res["status"] is not None or plot_t is None:
                return {"status": "DIFF", "max_ulp_diff": None, "vector": None,
                        "reason": f"{thr}T run failed: {res.get('reason') or res.get('status')}"}
            cmp_res = verify.compare_0ulp(plot_8t, plot_t, vectors)
            if cmp_res["status"] != "PASS":
                worst_status = "DIFF"
                if cmp_res.get("max_ulp_diff") is not None:
                    max_ulp = max(max_ulp, cmp_res["max_ulp_diff"])
                worst_vec = cmp_res.get("vector") or worst_vec
        return {"status": worst_status, "max_ulp_diff": max_ulp, "vector": worst_vec}

    def load_external_ref_cache(self, d):
        """Load SHA-keyed Stage-0 ref-a/ref-b from --ref-cache-dir; returns (plot_a, info) or None."""
        cache_dir = getattr(self.args, "ref_cache_dir", None)
        if not cache_dir:
            return None
        r = d["recipe"]
        pdk_commit = str(self.m.get("pdk", {}).get("commit", self.digest))
        ng_sha = str(self.m["simulators"]["ngspice-47"]["sha256"])
        key = ref_cache_key(
            d["hash"], pdk_commit, ng_sha, r.get("tmax_s", 0.0), r.get("stop_s", 0.0),
            model_sha256=str(self.meta.get("zams", {}).get("osdi_sha256") or ""),
        )
        path = Path(cache_dir) / f"{key}.json.gz"
        if not path.is_file():
            return None
        with gzip.open(path, "rt") as stream:
            blob = json.load(stream)
        if blob.get("cache_key") != key or blob.get("deck_sha256") != d["hash"]:
            return None
        return blob["plot_a"], blob["info"], blob.get("solve_s", 60.0)

    def run_minor_refresh(self, decks, prev_label, prev_bin, new_label, new_bin):
        """Same-VM paired 8T AB/BA between two Zams versions; missing ref cache promotes to FULL."""
        if not _valid_id(prev_label) or not _valid_id(new_label) or prev_label == new_label:
            raise ValueError("MINOR_REFRESH requires two distinct Zams version labels")
        promoted_full = False
        for d in decks:
            cached = self.load_external_ref_cache(d)
            if cached is not None:
                plot_a, info, solve_s = cached
                self.refs[d["id"]] = (plot_a, info)
                self.solves[d["id"]] = solve_s
                self.decks.append(d)
            else:
                promoted_full = True
                self.reference(d)
        if promoted_full:
            self.marker("promoted-full-ref-cache-miss")

        pair_specs = [(prev_label, prev_bin), (new_label, new_bin)]
        for d in self.decks:
            repeats = measured_repeats(self.solves[d["id"]], 8)
            seed = int(d["hash"], 16) & 1
            pair_id = hashlib.sha256(
                f"{self.args.run_id}|{self.boot_id}|{d['id']}|8|minor|{prev_label}|{new_label}".encode()
            ).hexdigest()[:16]
            new_plot_8t = None
            new_rows = []
            for block in range(repeats + 1):
                ordered = pair_specs[::-1] if (seed + block) % 2 else list(pair_specs)
                before = calibrate()
                completed = []
                for order, (eng, bin_path) in enumerate(ordered):
                    r, plot = self.one(
                        d, "zams", "default", 8, 2, "default", block, block, order,
                        pair_id=pair_id, engine_id=eng, binary=bin_path,
                    )
                    if r is None or (2, resume_key(r)) in self.done:
                        continue
                    if eng == new_label and block == 1 and r["status"] == "PASS":
                        new_plot_8t = plot
                    after = calibrate()
                    self.finish(r, before, after)
                    completed.append(r)
                    if eng == new_label:
                        new_rows.append(r)
                for r in completed[:-1]:
                    self.finish(r, before, after, close_block=True)
            if getattr(self.args, "check_0ulp", False) and new_rows:
                ulp_res = self.check_0ulp_for_deck(d, new_label, new_plot_8t, binary=new_bin)
                for r in new_rows:
                    r["determinism_0ulp"] = ulp_res
                    publish(r, self.out, self.args.s3_prefix)
            self.marker(f"{d['id']}-8-minor")
        self.marker("complete")
        return promoted_full

    def marker(self, name):
        path = self.out/(name+".done")
        path.write_text(self.digest)
        if self.args.s3_prefix:
            upload(path, self.args.s3_prefix)


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--manifest", type=Path, default=Path("manifest.json"))
    p.add_argument("--inputs", type=Path, default=Path("/pdk"))
    p.add_argument("--output", type=Path, default=Path("work"))
    p.add_argument("--cgroup", type=Path, default=Path("/sys/fs/cgroup/osb"))
    p.add_argument("--memory-max", type=memory_bytes, metavar="SIZE",
                   help="per-process cgroup limit (default 24G, 12G on c8a.2xlarge)")
    p.add_argument("--instance-type", default="m8a.2xlarge")
    p.add_argument("--ngspice-only-preflight", action="store_true")
    p.add_argument("--preflight-refs", action="store_true",
                   help="also check both ngspice references during preflight")
    p.add_argument("--budget-s", type=int, default=DEFAULT_BUDGET_S,
                   help="maximum runtime in seconds, subject to --deadline (default 21600)")
    p.add_argument("--deadline", type=float)
    p.add_argument("--run-id")
    p.add_argument("--instance")
    p.add_argument("--s3-prefix")
    p.add_argument("--resume", action="store_true")
    p.add_argument("--cache-url-file", type=Path)
    p.add_argument("--selections", nargs="*", default=[])
    p.add_argument("--completed", nargs="*", default=[])
    p.add_argument("--report", type=Path)
    p.add_argument("--rerun", action="store_true", help="report only the noisy campaign's paired rerun")
    p.add_argument("--protocol", choices=("v0.1", "v0.2"), default="v0.1",
                   help="benchmark protocol epoch (v0.2 uses 8-vCPU zero-trust container runner)")
    p.add_argument("--engines", nargs="*", default=["ngspice-47", "zams"],
                   help="engine adapter IDs under simulators/ for --protocol v0.2")
    p.add_argument("--runtime", default="podman", choices=("podman", "docker"))
    p.add_argument("--exec-wrapper", type=Path, default=None,
                   help="path to host-owned static osb-exec binary for --protocol v0.2")
    p.add_argument("--allow-unwrapped-dev", action="store_true",
                   help="dev-only opt-in to run --protocol v0.2 without --exec-wrapper")
    p.add_argument("--slots-json", type=Path, default=None,
                   help="optional JSON file specifying {slots_by_engine, slot_metadata} for --protocol v0.2")
    p.add_argument("--ref-state", type=Path, default=None,
                   help="optional shared Reference VM state JSON(.gz) for --protocol v0.2 Pair VMs")
    p.add_argument("--ref-only", action="store_true",
                   help="Shared Reference VM mode for --protocol v0.2 (Step-0 + refs + admission + ref_state.json.gz)")
    args = p.parse_args()
    if args.budget_s <= 0:
        p.error("--budget-s must be positive")
    if args.preflight_refs and not args.ngspice_only_preflight:
        p.error("--preflight-refs requires --ngspice-only-preflight")
    if args.memory_max is None:
        args.memory_max = memory_bytes("12G") if (args.instance_type == "c8a.2xlarge" or args.protocol == "v0.2") else DEFAULT_MEMORY
    if args.ngspice_only_preflight and (args.resume or args.report or args.s3_prefix):
        p.error("ngspice preflight requires a separate local run")
    if args.report:
        if args.protocol == "v0.2":
            import v02_runner
            rdir = args.report
            state_path = rdir / "v02_state.json"
            state = json.loads(state_path.read_bytes()) if state_path.is_file() else {}
            v2_rows = [json.loads(fp.read_bytes()) for fp in sorted(rdir.glob("s*.json"))]
            print(v02_runner.render_v02_report_from_rows(v2_rows, state))
        else:
            print(render_report_markdown(report_rows(args.report, rerun=args.rerun)))
        return
    if args.rerun:
        p.error("--rerun requires --report")
    m = json.loads(args.manifest.read_bytes())
    if fetch.validate_manifest(m, protocol=args.protocol) != "FROZEN_READY":
        p.error(f"frozen public manifest required for {args.protocol}")
    if not (args.deadline and _valid_id(args.instance) and re.fullmatch("[a-zA-Z0-9_-]+", args.run_id or "")):
        p.error("provide --deadline (Unix epoch), non-empty --instance and --run-id")
    if (args.completed or args.selections or args.cache_url_file) and not args.resume:
        p.error("completed tracks require --resume")
    for setting in args.selections:
        if not re.fullmatch(r"[148]_(klu|sparse)-1e-[345]_(default|cx|ax)", setting):
            p.error("invalid selection")

    # CRITICAL: --ngspice-only-preflight ALWAYS takes precedence so contestants NEVER touch UNSEEN pre-freeze!
    if args.ngspice_only_preflight and args.protocol != "v0.2":
        runner = Runner(args, m)
        try:
            if not runner.run():
                raise SystemExit("ngspice preflight failed")
        except Deadline:
            raise SystemExit("ngspice preflight incomplete at watchdog margin")
        return

    if args.protocol == "v0.2":
        import host_runner
        import v02_runner

        out_run_dir = Path(args.output).resolve() / args.run_id
        out_run_dir.mkdir(parents=True, exist_ok=True)
        # Restore presigned v0.2 resume state / ref_state / completed rows on fresh S3 VM
        if args.resume and args.cache_url_file and args.cache_url_file.is_file():
            idx_url = args.cache_url_file.read_text().strip()
            with urlopen(idx_url, timeout=60) as resp:
                urls = json.loads(resp.read().decode("utf-8"))
            for rel_name, signed_url in urls.items():
                safe_name = Path(rel_name).name
                if safe_name != rel_name or safe_name.startswith("."):
                    continue
                dest = out_run_dir / safe_name
                if not dest.exists():
                    with urlopen(signed_url, timeout=120) as src, dest.open("wb") as dst:
                        shutil.copyfileobj(src, dst)

        sims_root = Path(__file__).resolve().parent / "simulators"
        eng_list = ["ngspice-47"] if args.ngspice_only_preflight else list(args.engines)
        specs = {eng: host_runner.load_adapter(sims_root / eng) for eng in eng_list}
        slots_by_engine = None
        slot_metadata = None
        if args.slots_json:
            sdata = json.loads(args.slots_json.read_bytes())
            slots_by_engine = sdata.get("slots_by_engine")
            slot_metadata = sdata.get("slot_metadata")
        mem_gb = max(1, args.memory_max // (1024**3))
        v2r = v02_runner.V02Runner(
            m, manifest_path=args.manifest, inputs_dir=args.inputs, output_dir=args.output,
            run_id=args.run_id, instance_id=args.instance, instance_type=args.instance_type,
            deadline_epoch=args.deadline, budget_s=args.budget_s, runtime=args.runtime,
            exec_wrapper_path=args.exec_wrapper, allow_unwrapped_dev=args.allow_unwrapped_dev,
            specs=specs, slots_by_engine=slots_by_engine, slot_metadata=slot_metadata,
            memory_limit=f"{mem_gb}g", resume=args.resume, s3_prefix=args.s3_prefix,
            ref_state_path=args.ref_state, ref_only=args.ref_only,
            preflight_mode=args.ngspice_only_preflight,
            calibrate_fn=calibrate if shutil.which("calib") else None,
        )
        try:
            v2r.run()
        except v02_runner.V02Deadline as exc:
            print(f"v0.2 watchdog margin reached ({exc}). Resume whole block on a fresh VM.")
            raise SystemExit(2)
        except v02_runner.V02InfraError as exc:
            print(f"v0.2 persistent infrastructure failure ({exc}).")
            raise SystemExit(3)
        except RuntimeError as exc:
            if args.ngspice_only_preflight:
                raise SystemExit(str(exc))
            raise
        return

    runner = Runner(args, m)
    try:
        runner.run()
    except Deadline:
        print("Watchdog margin reached. Resume on a fresh VM.")
    finally:
        path = runner.out/"report.md"
        path.write_text(render_report_markdown(runner.rows))
        if args.s3_prefix:
            upload(path, args.s3_prefix)


if __name__ == "__main__":
    main()
