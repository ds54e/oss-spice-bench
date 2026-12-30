# `oss-spice-bench` v0.1 — Frozen Specification (5-Round 4-Party Consensus)

> **Status**: Frozen v0.1 implementation blueprint ratified across 5 adversarial rounds (Opus 5.6, Codex/Astra, Carbon, Coordinator).
> **Scope**: Solo developer + AI, 100% clean-room reproducible on a fresh Linux machine or ephemeral AWS 8-vCPU (`c8a.2xlarge`, 16 GiB, or `m8a.2xlarge`, 32 GiB) instance.

---

## 1. Repository, Governance & Licensing

- **Scope (Normative — Open-Source Simulators Only)**: Every benchmarked simulator build MUST be released under an **OSI-approved open-source license** and MUST be reproducibly fetchable or buildable in a clean public Linux container. Proprietary simulators (including commercial EDA tools and closed-source freeware) are strictly out of scope. The repository MUST NOT accept or publish proprietary simulator timings (named or anonymized), proprietary-derived reference waveforms, or NDA/confidential PDK or model files.
- **License**: Harness, scripts, schemas, and original stimuli = **Apache-2.0**. Published result tables = **CC-BY-4.0**.
- **Zero Vendoring**: Never commit PDK files, third-party circuit netlists, or compiled binaries to Git. Pin all external dependencies in `manifest.json` by URL + immutable Git commit/tag + SHA-256 + `SPDX-License-Identifier`. Reject any asset with an ambiguous or non-commercial-only license.
- **Dockerfiles Only**: Publish `Dockerfile` only — NEVER distribute prebuilt binary container images containing GPL tools.
- **Honest README Disclosure (Line 1)**:
  > The Zams author maintains this benchmark with AI assistance and uses public releases. The author reruns reproducible configuration proposals on AWS `c8a.2xlarge` / `m8a.2xlarge` and publishes the results regardless of which simulator is faster.
- **Pre-Freeze Public Proof**: Push a public Git tag **`manifest-freeze-v0.1`** containing frozen Cohort A + Cohort B manifests, numerical accuracy gates, and the rejected-candidate log **before** collecting Zams performance numbers and committing `results-v0.1`.

---

## 2. Simulators & Build Parity

| Simulator | Exact Source & Pinning | Build / Runtime Requirements |
|---|---|---|
| **`ngspice-47`** | Pinned official source tarball + SHA-256 | Built **natively on the target VM** (never cross-built on laptop!) with `./configure --enable-klu --enable-openmp` and **`CFLAGS="-O3 -march=native"`**. Isolated `.spiceinit` per run: `set ngbehavior=hsa`, `set ng_nomodcheck`, `set num_threads=N` (where `N ∈ {1, 4, 8}`; note `num_threads` in `.spiceinit` governs threading, NOT just `OMP_NUM_THREADS`). Log-assert `Using KLU as Direct Linear Solver` when KLU is selected and assert effective thread count. Skip Sparse 1.3 on `>5k-node` PEX unless KLU fails. |
| **`Zams`** | Public GitHub Release (`ds54e/zams` `v0.61.0`: `zams-v0.61.0-linux-x86_64.tar.gz`, SHA-256 `0f04b95c5cb205af9e65a942e43b5d669e171cbc8ede048e9e420278f21540d5`) + matching public OSDI (`bsim4_ecl.osdi` built reproducibly from pinned public upstream sources or fetched by SHA-256). | Run with **empty `$HOME`** (no warm caches or private OSDI). Explicit **`--threads N`** on **EVERY** subcommand (`sim`, `dc`, `ac`, `op` — because `zams dc` defaults to 20 workers!). Only `sim` uses `--wave-grid accepted` to save accepted internal timesteps to `--raw-out` for accurate edge timing. Record `zams --version`, `binary_sha256`, `osdi_sha256`, exact `argv`. **Ban `--preset mx` on Page 1.** |
| **`Xyce`** | Deferred to v0.2 | Explicitly marked **`NOT_TESTED` (Dockerfile PR welcome)** — NEVER mark `UNSUPPORTED` without a published incompatibility log. |

---

## 3. Heavy SKY130 Corpus & Unpooled Cohorts

- **PDK**: Single PDK (**SKY130**, TT corner, 27 °C, 1.8 V unless explicitly declared in `deck.toml`; both Monte Carlo switches `mc_mm_switch` and `mc_pr_switch` disabled).
- **Eligibility Window**: `ngspice-47` 8T solve-only time **`10s–600s`** (`<10s` decks are published separately as unscored smoke tests; `1T` hard timeout `1800s`–`3600s`). Caption claims accurately: *"SKY130 decks where ngspice takes >= 10s."*
- **Two Strictly Unpooled Cohorts (NEVER merge into one geomean)**:
  - **Cohort A (`KNOWN`, 3 decks)** supplies the global tuning set of `jku-cdac-12b-pex`, `jku-adc-bridge` and `embelon-opamp-pex`.
  - **Cohort B (`UNSEEN` / `HOLDOUT`, 3 decks)** contains `openram-1k-sram`, `tt09-tdc-rc-pex` (taped-out SKY130 Vernier TDC with full RC extraction) and `caravel-ring-osc`. Select these designs by documented static criteria before running Zams, with no upstream repository shared with Cohort A. Record every rejected candidate and its reason in `manifest.json`.
  - **Never run OpenRAM or OpenFASoC layout generators inside Docker** — pin pre-generated `.sp`/`.spice` files and rewrite hardcoded absolute PDK paths deterministically in `fetch.py`.
  - Display **per-deck ratios ABOVE separate cohort geomeans** and print the Cohort A vs Cohort B gap.

---

## 4. Step-0 Parity, Reference Generation & Frozen Numerical Accuracy Gates

### 4.1 Step-0 Device & Passive Parity Gate (TT, 27 °C, abort/quarantine failing device family)
Must run and pass between `ngspice-47` and `Zams (+ pinned OSDI)` before any deck is scored:
- `sky130_fd_pr__nfet_01v8` & `sky130_fd_pr__pfet_01v8` I-V (11×11 `Vgs`/`Vds` grid `0–1.8 V`): **`<= 0.5% + 1 pA`** (and `<= 1%` above `1 nA`)
- MOS `Cgg`: **`<= 1%`**
- SKY130 poly/diff resistors used by any deck: **DC resistance AND 1 kHz AC conductance `<= 0.5%`** (specifically catches the documented `res_high_po_0p35` ngspice-47 AC derivative bug!)
- SKY130 MIM/metal capacitors used by any deck: **AC capacitance at 1 kHz & 1 MHz `<= 0.5%`**

### 4.2 Stage-0 Reference Eligibility (Closes Zams Veto Loophole!)
- Reference is generated offline (cached by manifest/deck SHA-256) from **TWO `ngspice-47` trajectories ONLY**:
  - **Ref A** uses KLU with `method=trap reltol=3e-5 vntol=1e-6 abstol=1e-12 chgtol=1e-14`.
  - **Ref B** uses KLU with `method=gear maxord=2 reltol=3e-5 vntol=1e-6 abstol=1e-12 chgtol=1e-14`.
  - Both references halve the maximum internal timestep to **`tmax/2`** while keeping the requested output step at `tmax`. All other settings, including the diagnostic, keep the full `tmax` limit.
- If Ref A and Ref B agree within **`<= 20%` of every frozen pass threshold below** → valid reference. If Ref A and Ref B disagree → deck is **`DISPUTED`**.
- Run unpruned Zams (no stub pruning, bypass or folding) with **`reltol=3e-5`** for diagnostics. This matches Ref A's BSIM4 convergence floor. If Ref A and Ref B agree and Zams deviates, **retain the deck in the denominator as `ZAMS_REF_MISMATCH`**. Zams cannot veto reference eligibility.

### 4.3 Frozen Numerical Domain Acceptance Thresholds (Locked in `manifest-freeze-v0.1`)
Exit code 0 is NEVER sufficient for `PASS` — verify final simulation time, all declared vectors present, and zero `NaN`/`Inf`.
1. **Analog (`domain: "analog"`)**:
   - For transients, linearly interpolate both trajectories onto `intervals + 1` uniform points through `stop_s`. Start at `tmax_s` for `uic: true` and zero otherwise. Both trajectories must cover the grid.
   - Apply **`RMSE <= max(5 mV, 0.5% of reference swing)`**, **`peak abs error <= max(20 mV, 2.0% of reference swing)`**.
   - DC operating point / DC sweep: **`max abs error <= 1 mV`** (voltages) or **`<= 0.5% + 1 nA`** (currents).
2. **Switching / SPI bridge / SRAM / TDC (`domain: "switching"`)**:
   - **100% exact digital bit/code match** at declared sample instants.
   - Ordered `50%-VDD` crossing count exact; edge timing error **`<= max(10 ps, 0.1% of Tclk)`** (permitted crossing windows excluded from raw amplitude scoring).
3. **Oscillators (`domain: "oscillator"`)**:
   - Discard first **10 startup cycles** (or declared `settle_time_s`), evaluate next **20 settled cycles**:
     - Mean frequency error **`<= 0.5%`**
     - RMS-equivalent amplitude (`2*sqrt(2)*RMS_AC` over the 20 settled cycles) error **`<= 1.0%`**. Linearly interpolate the voltage at the two bounding rising crossings of 50% VDD. Use time-weighted trapezoidal integration for the mean and then the squared deviations from that mean. Reject nonpositive duration or variance. This gives the peak-to-peak amplitude of a sinusoid and limits the influence of brief Miller overshoot spikes.
     - Duty cycle error **`<= 1.0 percentage point`**
   - **NEVER compare raw absolute phase pointwise.**

### 4.4 Exact Status Enum
`PASS` | `WRONG` | `ZAMS_REF_MISMATCH` | `INCONCLUSIVE` (explicit fail-closed non-convergence, e.g., Zams exit 5) | `TIMEOUT` | `CRASH` (signal/OOM/nonzero exit with mandatory `reason`) | `DISPUTED` (Ref A != Ref B) | `NOISY` (host noise gate violated; published, never dropped).

---

## 5. Two-Stage Benchmark Protocol, External Stopwatch & Page-1 Rules

- **External Stopwatch Only for Headlines**: ALL Page-1 timings and speedups use **externally measured monotonic process wall time** (`time.monotonic_ns()` from spawn to final `.raw` flush) with identical requested signals and warm filesystem cache. Internal solve-only timing is for `>=10s` admission and Page-2 diagnostics only.
- **Stage 1 (1-shot Qualification, never reused as timed score)**:
  - `ngspice`: test KLU at `{1e-3, 1e-4, 1e-5}` (plus Sparse only if `<5k` nodes or KLU fails; include `4T` check alongside `1T` & `8T`).
  - `Zams`: test `{default, cx, ax}` (`--preset mx` banned on Page 1).
  - **Deterministic Cohort-A Global-Config Selection**: Choose the **single fastest global configuration per simulator/track** that achieves `PASS` on *all* non-`DISPUTED` Cohort A decks (if none passes all, highest pass count tie-broken by Cohort A paired-PASS geomean). Apply that exact config **UNCHANGED** to Cohort B.
- **Stage 2 (Timed Interleaved `AB/BA`, deck-hash seeded)**:
  - Pair `ngspice` and `Zams` inside the same `AB/BA` blocks on the same physical host (**NEVER cache `ngspice` timings across releases or VM launches**).
  - Run ONLY **Untouched Default** and **Frozen Global Config** (deduplicate if identical).
  - Repeats: **`1 warmup + 5 measured`** for medium decks (`10–60s` 8T); **`1 warmup + 3 measured`** for heavy decks (`60–600s` 8T, and all `1T`). Stop repeating a config immediately after its first `TIMEOUT`.
  - Any per-deck best config belongs ONLY in the Appendix labeled **`ORACLE — EXCLUDES SEARCH COST`**.
- **Page-1 Geomean & Coverage Anti-Survivor-Bias Rule**:
  - Print **`N_pass/N_total`** beside EVERY geomean.
  - Compute geomean ONLY over decks where **BOTH simulators `PASS`**.
  - List every excluded deck with its exact status directly above the geomean; show timeouts as one-sided bounds (**`>= X×`**), NEVER as measured ratios.

---

## 6. Lean 8-vCPU AWS Harness, Noise & Safety

- **Host**: Ephemeral **`m8a.2xlarge`** (8 physical Zen 5 cores, no SMT, 32 GiB RAM, ~$0.46/h). 1 VM at a time (8-vCPU quota), sequential per deck.
- **Isolation & Memory**: `swapoff -a`, `tmpfs` `6–8 GiB`, `taskset -c 0` (`1T`) / `0-7` (`8T`), fresh cgroup v2 (`MemoryMax=24G`). Record **BOTH** `memory.peak` AND `ru_maxrss` (because `tmpfs` writes count toward cgroup `memory.peak`).
- **Alternate host** — Use `c8a.2xlarge` (8 physical Zen 5 cores, 16 GiB RAM) with 2 GiB tmpfs and `MemoryMax=12G` only when peak RSS is at most 12 GiB. Keep each campaign on one instance type.
- **SSH transport** — `--transport ssh` uses operator-only SSH ingress, a local source archive and SCP result retrieval on one VM. Full scoring requires two-simulator parity. Before launch, all `BUILD_FILES` must be tracked and clean, and `HEAD` must match the commit of `manifest_tag` both locally and on the public HTTPS `--repo` (peel annotated tags). Only `--ngspice-only-preflight` may run before tagging without `--repo`.
- **Watchdog** — `--hours` accepts 1–24 whole hours. Full SSH campaigns default to 12 hours (`shutdown -h +720`), S3 to 6. Set the SSH timeout and `bench.py --budget-s` to the same duration in seconds. The runner enforces the earlier of its budget (standalone default 21600 s) and the guest deadline.
- **SSH preflight** — `--ngspice-only-preflight` (2 hours by default) checks Step 0 devices, the 64-NFET OpenMP probe (peak ≥8), admission and self-scoring of all six 8T default trajectories. Optional `--preflight-refs` requires this mode and raises the default to 4 hours. Run both ngspice references from §4.2 on every deck. Record each wall and solve time and agreement (`PASS` or `DISPUTED`) in `preflight_ngspice.json` and the summary table. Any failure or dispute returns nonzero. Neither preflight invokes Zams.
- **L3/DRAM Calibration (`calib.c`)**: Run 16 MiB randomized pointer chase (L3 latency) + 256 MiB STREAM triad (DRAM bandwidth) before and after every `AB` block; baseline at boot (median of 5 probes).
- **Noise Gate (`NOISY` published, NEVER drop slow outliers)**:
  - `IQR/median > 5%` (`n=5`), OR `range/median > 8%` (`n=3`), OR pinned-CPU `steal_pct > 1.0%`, OR `calib.c` drift `> 10%`.
  - If a scored block flags `NOISY`, trigger at most 1 fresh paired rerun on the same instance type and publish both runs.
- **S3 Watchdog & Idempotent Resume (NO EventBridge/systemd in v0.1)**:
  1. Upload each completed run JSON to S3 immediately (`s3:PutObject` restricted to `runs/<run_id>/*` only; zero `ec2:*` on instance profile) and support idempotent `--resume` on a fresh VM.
  2. Before starting ANY run, check remaining time until the configured deadline: **only start a run if its full timeout fits before the deadline** (otherwise flush, upload, exit cleanly for next VM!).
  3. Boot-line-1 watchdog (default `shutdown -h +360`) + `InstanceInitiatedShutdownBehavior=terminate` + EBS `DeleteOnTermination=true` + IMDSv2 + zero inbound + local `aws_run.py` `finally:` terminate + hard `$25` cost guard + `--kill-test` verifier.

---

## 7. Required Repo Files

`SPEC_V01.md`, `LICENSE` (Apache-2.0), `README.md`, `Dockerfile`, `calib.c`, `manifest.json`, `result.schema.json`, `fetch.py`, `verify.py`, `bench.py`, `aws_run.py`, `tests/` (comprehensive unit tests covering every mechanical invariant above).
