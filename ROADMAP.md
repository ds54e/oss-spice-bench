<!-- SPDX-License-Identifier: Apache-2.0 -->

# oss-spice-bench roadmap

All four parties unanimously approved this sequence (`4/4 LOCK`). Each milestone
lists the work and evidence required for release. The [v0.1 specification](SPEC_V01.md)
defines the base protocol; canonical v0.1 results (`ngspice-47` vs `Zams v0.61.0`)
are published under [`results-v0.1`](results/v0.1/SUMMARY.md).

## Permanent scope

**Pure OSS, Linux x86_64, CPU only.** The official public, reproducible scoreboard
runs on AWS `c8a.2xlarge` with 8 vCPUs, 16 GiB RAM and `MemoryMax=12G`. Assert
`SwapTotal == 0` before running `calib.c` and before timed runs.

[ds54e/zams](https://github.com/ds54e/zams) handles heavy local stress tests on
a GPU desktop under WSL2. These include SKY130_SAR-ADC1 (18.78 MB RC-PEX and
3 µs C-PEX), GPU tests, `GF180MCU`, `d_cosim` AMS co-sim and private stress decks.
Keep local timings out of both oss-spice-bench and the sealed `zams/docs/timings.json`.

Permanent exclusions cover proprietary EDA tools, closed freeware (LTspice,
QSPICE, SPICE OPUS, PAN), non-commercial or source-available engines (RSpice,
VAJAX), repositories with `NOASSERTION`, GPU or macOS proprietary-runtime forks
(ngspice-cuda, ngspice-accel, zyce-accel), dialect-converted netlist tracks
(`VACASK`), and out-of-scope engines/PDKs (`Gnucap`, `WRspice`, `Cadnip.jl`,
`GF180MCU`).

### Evaluated & Watchlist OSS Engines (Status as of `2026-12-31`)

To prevent silent omissions, external OSS SPICE engines not yet in the `v0.2`
6-engine roster (`ngspice-47`, `Xyce 7.10`, `Zams`, `Sumac`, `Ohmic`, `Sansho`)
are tracked transparently below (adapter PRs remain welcome anytime via
event-driven `results-v0.2-rN` once Step 0 passes):

| Engine | License | Current Status | Rationale / Next Path |
| :--- | :--- | :--- | :--- |
| **`neospice`** (`v0.3.0`) | `MIT` | **Tier-1 Smoke PASSED Basics (`v0.2-r1`)** | Verified `2026-12-31` on unmodified SKY130A `.lib tt`: `nfet_01v8` `.op` (`-0.501 mA`), inverter `.tran`, and `res_high_po_0p35` (`-85.8 µA`) match `ngspice-47`; `og-ldo-c-pex` hit B-source parse error (`missing ')' in V()`). Top `#7` candidate for `results-v0.2-r1`. |
| **`kirimaspice`** (`v0.0.6`) | `Apache-2.0` | **Tier-1 Watch (`v0.2-rN`)** | C++23 + KLU + BSIM4 + OSDI 0.5 (Dec 31); docs state `.INCLUDE` inside `.LIB` is unsupported (blocks unmodified SKY130A `.lib`). |
| **`FastSpice`** (`v1.2.0`) | `MIT-0` | **Blocked on SKY130A `.lib` Dialect** | Verified `2026-12-31`: LTspice dialect rejects `.lib "<file>" tt` (`lt:lib:open`, treats section name as filename). Re-check once HSPICE/ngspice `.lib <file> <section>` lands. |
| **`spice-ts`** | `MIT` | **Tier-1 Watch (`v0.2-rN`)** | TypeScript/WASM (`@spice-ts/core`); sync `simulate()` fails on unmodified SKY130A `.lib` (needs custom async `.lib` resolver + PEX 12 GiB / 600 s check). |
| **`SpiceSharp` + `SpiceSharpBSIM`** | `MIT` | **Deferred (`v0.2-rN` / PR)** | External `SpiceSharpBSIM` supports BSIM4.5 + binning; needs standalone CLI/parser harness integration. |
| **`ElectronSim`** (`v0.1.3`) | `MIT` | **Tier-2 (`v0.3` IHP / OSDI)** | Built-in MOS Level 1–3 + OSDI IHP PSP103 proven; target for `v0.3` IHP SG13G2 track. |
| **`RustSpice`** | `Apache-2.0` | **Tier-2 (`v0.3` IHP / OSDI)** | Current SKY130A flow uses `CC-BY-NC` `bsim4.va` (ineligible under OSI-only model rule); VBIC/OSDI fits `v0.3` IHP. |
| **`Splice`** | `Apache-2.0` | **Watchlist (Pending BSIM4)** | Active Rust solver focusing on linear/diode/BJT models; re-evaluate once BSIM4 lands. |
| **`capsaicin`** (`2AMLogic/capsaicin`) | `MIT` | **Watchlist (Pre-Alpha / Pending BSIM4 `.tran`)** | Clean-room Rust BSIM4 + SoA SIMD + batched corner/MC solver ("no deck simulated yet"; BSIM4 DC core only). Trigger SKY130A Step-0 once unmodified `.lib`, binning, BSIM4 charge/cap model, and inverter `.tran` waveform output work (post-#16); `psp103.va` (post-#24) for `v0.3` IHP. |
| **`VACASK`** (`_0.4`) | `AGPL-3.0` | **Out of Scope (`v0.2`)** | Native VACASK dialect + OSDI 0.5 requires `ng2vc` translation outside neutral-netlist `v0.2`. |
| **`Gnucap`** | `GPL` | **Out of Scope (`v0.2`)** | Lacks out-of-the-box SKY130A `.lib`/BSIM4.5/behavioral poly-R flow. |
| **`RSpice`** | `RSpice License 2.0` | **Disqualified (`N/A_LICENSE`)** | Non-OSI source-available license restricting redistribution, embedding, and automated use. |

### License policy

**OSI engines, purpose-unrestricted public compact models.** Evaluate the rights
for each layer separately.

1. **Engines** require an explicit SPDX identifier for an OSI-approved license.
2. **Compact models** require public sources that anyone can run, modify and
   redistribute for any purpose. Audit each file in `MODEL_LICENSES.toml` and
   record `may_run`, `may_redistribute` and `may_publish`. Reject `CC-BY-NC*`,
   academic-only, NDA and `NOASSERTION` inputs as `N/A_LICENSE`.
3. **PDKs and netlists** must permit commercial use under an OSS license,
   CERN-OHL-2.0 or CC-BY (verified against license text at the pinned commit SHA).

### Builds, memory and storage

- Cap C++ and Rust container builds on `c8a.2xlarge` (16 GiB RAM, `SwapTotal == 0`)
  at `-j4` and `-g0` (`CARGO_BUILD_JOBS=4`), build simulator images sequentially,
  and never distribute GPL binary images.
- Keep per-engine private, non-redistributed SHA-keyed build and `.raw.zst`
  reference caches on gp3 EBS (never on the 2 GiB tmpfs). Missing reference
  caches auto-promote a run to `FULL` rather than failing inside 60 minutes.
  Event-driven engine refreshes reuse `ref_state.json.gz` via `ref_basis_sha256`
  symmetrically for **any** tracked engine with a new release or setting PR (never
  Zams-only). One broken contestant is marked `STALE` without blocking healthy
  engines.
- Use explicit `.save <scored vectors>` and delete each `.raw` immediately after
  scoring and any required zstd archiving.
- Set the admission ceiling for peak RSS in the 8–10 GiB range to leave room
  under the 12 GiB cgroup limit. Classify `ENOSPC` as `INFRA_INVALID` and
  `oom_kill` as `RESOURCE_LIMIT`.

## Release milestones

### v0.1 — Freeze six SKY130 decks (Published: `manifest-freeze-v0.1` / `results-v0.1`)

Frozen six-deck SKY130 manifest and canonical AWS `c8a.2xlarge` campaign
(`ngspice-47` vs `Zams v0.61.0`), published verbatim under `results-v0.1`.

### v0.1.1 — Refresh harness primitives (Landed: `c5d2199`, standalone AWS run skipped per S2)

- Landed Stage-0 `.raw.zst` reference caching, `bench.result/2` (`boot_id`, `pair_id`, `engine_id`, `image_digest`, `adapter_version`), `assert_swap_zero()`, `MINOR_REFRESH`, and informational 0-ULP determinism checks. Standalone `v0.1.1` AWS run was skipped after local `Zams v0.66.0` verification on the 6 published `KNOWN` decks showed 4/6 failures and 2/6 `>180s` timeouts; `results-v0.1` remains permanently frozen untouched.

### v0.1.2 — Separate containers and adapters (Tagged: `v0.1.2`)

Pure container-boundary refactor adding zero new engines (`host_runner.py` + `simulators/{_canary,ngspice-47,zams}/{Dockerfile, adapter.toml, run, MODEL_LICENSES.toml}`). Host controls timing, cgroup lifecycle, `/proc/stat` steal deltas, safe `O_NOFOLLOW` raw I/O, startup-overhead bounding (`osb_exec.c` host-owned static exec timer when container launch overhead `> 100 ms`), and timeout enforcement outside the container trust boundary. Container adapters use `os.execvp()` so POSIX signal exits (`137`/`139`) are preserved; deferred container removal inspects real `OOMKilled` / cgroup `memory.events` / `memory.peak` / `cpu.stat` before cleanup.

### v0.2 — No-handcuffs multi-engine SKY130 scoreboard (`Best on 8-vCPU c8a.2xlarge`)

> **Implementation status**: Core `v0.2` verifier (`verify_v02.py`, measure-then-judge), protocol/selection/ledger/Page-1 renderer (`v02_protocol.py`), hardened container runner (`v02_runner.py` + `host_runner.py` + `osb_exec.c`), `calib.c` v2, `aws_run.py` `$40` ledger, `docs/COMPATIBILITY_NOTES.md`, and all 6 container adapters are landed and 3-party approved.

Defer all IHP work, including a pilot. Compare **5–6 SKY130 engines** (`ngspice-47` anchor + `Xyce 7.10`, `Sansho`, `Ohmic`, `Sumac`, `Zams`) on the identical full **8-vCPU `c8a.2xlarge`** machine (`--cpuset-cpus=0-7`, `MemoryMax=12G`, `SwapTotal == 0`).

- **Pre-v1 Contract & Pure Event-Driven Operations (Zero Calendar Schedules)**: `v0.x` is explicitly Pre-v1 — corpus and referee evolve toward `v1.0` purely on technical triggers, with every tagged release (`manifest-freeze-vX.Y` -> `results-vX.Y`) permanently immutable and append-only. Three zero-calendar guardrails enforce fairness:
  1. *Symmetric Upstream-Check & Escalation*: Every suite revision (`v0.x`) pins ALL tracked engines to their latest public release/commit at `T_freeze`. Any single-engine refresh (`results-v0.x-rN`) checks all other tracked engines and automatically re-runs any competitor that also released since the previous sweep, stamping exact version & test date on Page 1.
  2. *Anti-Noise-Fishing*: A new results tag requires a real input delta (new public release, eligible setting PR, new `UNSEEN` batch, or referee/protocol fix); re-tagging identical inputs is forbidden.
  3. *Mechanical `UNSEEN` Wave Trigger*: Cut a new `UNSEEN` wave whenever `>= 3–4` new org-disjoint clean PEX decks pass the deterministic admission queue (or a new PDK lands); once published, `UNSEEN` decks fold permanently into `KNOWN`.
- **Clean-Sheet `Core` vs `Stress/Compat` Split & `v0.2` Dual-Oracle**: `Core` contains ONLY clean, well-posed real PEX circuits (`KNOWN Core` target 4 decks verified pre-freeze by **both `ngspice-47` AND `Xyce 7.10` tight-tol `reltol=3e-5, tmax/2, np1`** with zero tolerance loosening and zero Zams/Rust runs during deck selection; `UNSEEN Core` = 4 untouched org-disjoint RC-PEX decks screened `ngspice-47`-only pre-freeze, then **uniformly verified post-freeze on AWS** by untimed tight `Xyce` -> `DUAL_ORACLE_VERIFIED` / `ORACLE_DISPUTED` / `SINGLE_ORACLE_NGSPICE` with zero post-hoc substitution). `jku-adc-bridge` (`Compat`: SKY130A line-134 `res_generic_po`) and `openram-1k-sram` (`Stress`: 703s macro capacity) move to a separate **Page-1 Table 3 (`Stress/Compat`)** strictly excluded from Stage-1 setting selection, Core Default Gate, and Core Geomean. `embelon-opamp-pex` (broken Magic floating node) is cleanly retired to `rejected_candidates`.
- **Single 8-vCPU Main Track**: Drops mandatory `1T` Stage-2 timing (~60–63% Stage-2 wall savings). Admission and timeouts standardize on `ngspice-47 8T klu-1e-4`: `10–600s` -> Timed Core (`T_core = min(3600, max(600, ceil(8 * A_8T)))`, guard `5*(A_8T + T_core)`), `600–1800s` -> `Gate-only` (`openram-1k-sram` at `703s` 8T, `T_gate = min(5400, ceil(4 * A_8T)) = 2,812s`, guard `A_8T + T_gate`, single run, counts in coverage only). Optional `1T == 8T` 0-ULP badge is deferred from AWS `v0.2`.
- **No-Handcuffs Local KNOWN Core Selection + Decoupled Always-ABBA (`8B`)**: Equal-effort local pre-selection audits up to `K = 4` publicly documented official global settings per engine strictly on public **Timed `KNOWN Core`** decks (zero `UNSEEN` exposure before `T_freeze`, full trial logs published in `local_known_selection.json`). Zero per-deck bench tuning, zero netlist mutation / bench-injected `rshunt`, zero deck-fingerprinting. Selection strictly keeps **`p_max >= 2` PASS required** for non-default adoption (`p_max < 2` falls back to `ENGINE_DEFAULT_SLOT`, labeled `DEFAULT_FALLBACK`). **Setting adoption is decoupled from Stage-2 timing**: EVERY Timed Core deck (KNOWN or UNSEEN) where the adopted/fallback setting passes Gate runs full paired ABBA (`1 warmup + 4 measured`, `AB/BA/BA/AB`, symmetric early-stop, max 1 `NOISY` retry). Aggregate cohort Geomean is displayed iff `paired >= max(2, ceil(N_timed / 2))` (`2/4` on 4-deck cohorts; else `N/A (<req; see matrix)`), footnoting that Geomeans across different PASS sets are non-comparable. AWS Stage-1 freezes `K = 1` per engine by default (conditional `K = 2` tie-break). Whenever the adopted slot differs from the engine's out-of-the-box default, an untimed 1-shot `Default Gate` runs across all active `Core` decks. External setting PRs remain welcome anytime.
- **Hardened `verify_v02.py` Measure-then-Judge Referee**: Kills 2000-pt fixed grid in favor of **union accepted timestamps** + exact time-weighted L2 RMSE (`<= max(2.5 mV, 0.25% swing)`), peak (`<= max(10 mV, 1.0% swing)`), per-window & full-span signed supply-charge conservation (`<= max(2%, 1 uA * T_win)`), switching sample-point rail gate (`<= max(20 mV, 2% VDD)`), oscillator `<= 0.1%` (1,000 ppm) freq / `<= 0.5 pp` duty, and Step-0 **High-Z Charge-Hold Canary** (`1 pF @ 1.8 V, 1 ms, droop <= 3 mV` enforcing permanent global shunt `<= 1e-12 S/node`). Always computes and persists ALL continuous accuracy metrics on both `PASS` and `WRONG` rows (zero discarded numbers). Deletes Zams-only `ZAMS_REF_MISMATCH`; adds uniform post-freeze tight-`Xyce` Dual-Oracle verification + Page-2 cross-check table, per-engine `(engine, deck) -> QUARANTINED_STEP0` quarantine, and DC central-FD `dI/dV` for nonlinear resistors.
- **Pure-OSS `Xyce 7.10` MPI Attempt (`X1` Slots)**: `trilinos-MPI-base.cmake` + `OpenMPI` + built-in `Zoltan` PHG + `SuiteSparse/AMD` with **zero `ParMETIS`** (verified via `ldd`/`nm`/CMake), `OMP/OPENBLAS_NUM_THREADS=1` per rank, single-card `.options timeint` deduplication, `X1` K=4 slots (`default-np1`, `reltol-1e-4-np1`, `reltol-1e-4-np4`, `reltol-1e-5`), and pre-freeze native `Xyce` A/B adapter integrity proof.
- **6-VM AWS Layout & 3-Table Page-1 Transparency**: Run 1 shared Reference VM (`ngspice-47`, `--hours 4`) + 5 dedicated `c8a.2xlarge` Pair VMs (`--hours 6–7` each; ledger cap `~$26` inside `$40` hard cap, `$10/VM` default) merged deterministically via `merge_v02_run_dirs` (`ref_state.json.gz` keyed by `ref_basis_sha256`). Page 1 renders: Table 1 (`Core` Leaderboard, UNSEEN primary), Table 2 (Per-Deck `Core` Matrix grouped `UNSEEN` above `KNOWN` with Dual-Oracle badges), and Table 3 (`Stress/Compat` status/wall/RSS only, no Geomean). Page 2 includes the `Xyce` cross-check & tight-tol appendix, flat unranked KNOWN per-deck best setting diagnostic, and cross-VM anchor spread check. `docs/COMPATIBILITY_NOTES.md` documents unmodified SKY130A compatibility notes before freeze.

### v0.3 — Add IHP SG13G2 and open adapter contributions

Admit IHP SG13G2 only after PSP103 Step 0 parity, a per-file `.va` license audit
(`LicenseRef-Si2-CMC-PSP103` under `MODEL_LICENSES.toml`), and at least three
disjoint real-PEX IHP holdouts verified by the flattened signal-net coverage
pre-gate (`DEFER` -> `LVS_ONLY` / `RAIL_ONLY` / `RC_PEX` / `C_PEX` / `SPARSE`,
requiring `>= 1 RC_PEX` and `>= 5×` parasitic sensitivity). Classify ATBS-ADC
as KNOWN. Retire two redundant older SKY130 KNOWN decks. Cap active decks at
12 overall and eight per PDK.

- **Dual-Oracle Neutrality & Pre-Frozen `ngspice`-Failed Track**: Eliminate
  single-engine admission monopoly by running timestep-halving self-convergence
  on both `ngspice-47` and `Xyce 7.10` (`ngspice` OR `Xyce` + 2nd independent
  engine agreement admits a deck; unresolved disagreements are reported as
  `DISPUTED`). Pre-freeze the candidate pool and publish all `ngspice`-failed
  or `ngspice`-self-disagreeing circuits (including `caravel-ring-osc` and
  `openfasoc-pmu-6stage`) in a dedicated non-anchor track scored on coverage,
  accuracy, and wall time (`speedup = N/A` where `ngspice` fails).
- **Engine #5 candidate: `CyberdyneCorp/ohmic` (`MIT OR Apache-2.0`)** (speed
  plays zero role in selection). Requires full SKY130 + IHP SG13G2 Step 0
  (including `npn13G2`/`npn13G2v` DC Gummel + low-freq AC anchored against DC
  finite-difference `dIc/dIb`, `reltol`/`tmax`/method option-honoring, `>= 2`
  KNOWN deck passes, and JSON disclosure of `model_backend: "native_va_hdl"`,
  `.va` SHA-256s, licenses and Verilog-A compile time). `Sumac` (`MPL-2.0`)
  remains Tier-2 SKY130-only (#6 if desired).
- **Xyce 7.10 on IHP**: Add `admsXml` (`GPL-3.0-or-later`, built before Xyce
  CMake) + `-DXyce_PLUGIN_SUPPORT=ON` only in `v0.3`, treated as a new image
  digest that re-runs all `v0.2` gates and proves official `ihp-sg13g2` plugin
  loading. Mark individual unsupported IHP decks `UNSUPPORTED` rather than
  modifying PDK `.va` files.
- Add `CONTRIBUTING_SIMULATOR.md` and `simulators/_template/`. Gate PRs with
  free GitHub Actions static checks, SPDX validation and a Step 0 smoke test.
  Record `.osdi`/`.va`/plugin SHA-256s and ABI/backend metadata in result JSONs;
  hash core corpus/protocol separately from engine versions and holdout manifests.
- Cap maintainer-owned engines at 4–6. Mark an engine dormant after two broken
  releases.

### v0.4 — Hardening and mechanical diff (final Core feature release)

Core feature expansion ends at `v0.4` (no `v0.5`).

- **`bench.py --diff`**: Canonical run summary JSONs; hard-fail (`exit 2`, no
  override) on mismatched core corpus/protocol, deck, PDK, `verify.py`,
  tolerance or schema hashes (still listing missing/extra decks first). Emits
  per-deck `PASS <-> non-PASS` transitions and 0-ULP `"changed"` flips. Emits
  wall-time ratios and RSS deltas only via `--diff <run.json> --a <simA> --b <simB>`
  with non-null `instance.id`, `boot_id`, matched `pair_id`, complete Stage-2
  AB/BA repeats, identical threads (and identical setting for same-engine
  version diffs), both `PASS` and non-`NOISY`; cross-file/cross-boot diffs print
  `N/A (cross-VM)` and forbid transitive anchor division.
- **End-to-end Gate Canaries**: Tiny `simulators/_canary/Dockerfile` exercising
  `container -> harness -> load_waveforms() -> verify.py -> JSON` before
  publication, plus per-adapter CI fixtures.
- **Invalid-input sanity pairs**: Three malformed decks (missing model, missing
  `.include`, undefined `.subckt`) each paired with a valid `.tran` control
  twin. Separate **harness survival** (`PASS`: control `PASS`, invalid finishes
  within timeout without host/cgroup OOM, row written, `status != PASS`) from
  **simulator health** (`CRASH` / `KNOWN_UPSTREAM_BUG`, e.g., `ngspice-47`
  teardown `SIGSEGV` on `undef_subckt.sp`).

### v1.0 — Permanent Core freeze and LTS operations

- **Promotion bar**: Two consecutive, independent, fully executed, timed
  multi-engine runs on the final `v0.4` schema with zero spec/schema changes
  (event-driven; zero arbitrary calendar wait).
- **Anchor freeze**: `ngspice-47` stays frozen as the `v1.x` anchor;
  `ngspice-48+` enters as an ordinary contestant.
- **Bit-rot mitigation**: Archive license-permitted decks/PDK subsets off-Git
  by SHA-256; record APT/AMI/kernel metadata; `fetch.py --check-urls` flags dead
  upstreams `RETIRED_404` without mutating frozen manifests.
- **Holdout honesty**: Published UNSEEN decks become `KNOWN`; never claim
  generalization without fresh org-disjoint holdouts triggered when `>= 3–4`
  clean PEX decks clear admission.
- **Steady-state operations (event-driven)**: Symmetric engine refreshes on new
  public releases or eligible setting PRs (with automatic escalation for any
  other engine that released since the prior sweep) plus full rebuild
  verification on every suite/protocol tag.
- **Epoch boundary (`v1.x -> v2.0`)**: Scoring/schema/analysis-scope changes,
  hardware retirement (`c8a`), OS major upgrade or anchor replacement starts
  `v2.0` with one overlap run where feasible; cross-series ratio conversion is
  forbidden.

### Post-v0.4 Extended Companion Suite (`extended_manifest.json` + `extended_verify.py`)

Strictly isolated from `Core` (never pooled into Core geomeans or `MINOR_REFRESH`).
Maximum 6 slots, starting with 2 empirically validated provisional `KNOWN` decks
(Slots 3–6 carry zero obligation to fill; hash manifest, verifier and references
before any Zams run on either deck):

1. **`ihp_hbt_lna_rc`** (`Arcadia-1/oa-gnss-lna@7c050db1e4`, `Apache-2.0`,
   `Vcc=1.2 V`, `50 ns`, `tmax=10 ps`): weighted sin/cos + DC + linear-drift
   least-squares fundamental amplitude at `1.57542 GHz` over last 32 cycles
   (`<= 1%`) + signed time-averaged `i(vcc)` (`<= 0.5%`).
2. **`sky130_ook_23k_rc`** (`mattvenn/ook-asic-radio@70033c5f4d`, `Apache-2.0`,
   23,429 nodes, `500 ns`, `tmax=0.5 ns`, `scale_m: 1e-6`, linear-solve bound
   54–63%): weighted sin/cos + DC + drift fundamental amplitude at `100 MHz`
   over last 20 cycles (`<= 2%`) + time-averaged `v(det)` (`<= 5 mV`), with
   `ref-a`/`ref-b` at `tmax=0.125 ns` (verified `0.0625 ns` convergence `+0.0111%`).
