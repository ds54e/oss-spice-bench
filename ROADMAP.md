<!-- SPDX-License-Identifier: Apache-2.0 -->

# oss-spice-bench roadmap

All four parties unanimously approved this roadmap (`4/4 LOCK`). Published releases (`results-v0.1`, `results-v0.2`, `results-v0.2-r1`) remain permanently immutable Git archives:

- **v0.1 (`results-v0.1`)**: [`results/v0.1/SUMMARY.md`](results/v0.1/SUMMARY.md) (`ngspice-47` vs `Zams v0.61.0`, `manifest-freeze-v0.1`).
- **v0.2 (`results-v0.2`)**: [`results/v0.2/SUMMARY.md`](results/v0.2/SUMMARY.md) (6-engine SKY130 scoreboard: `ngspice-47`, `Sumac v0.1.1`, `Xyce 7.10.0`, `Ohmic v0.2.0+96`, `Sansho v0.1.0`, `Zams v0.70.0`, `manifest-freeze-v0.2.1`).
- **v0.2-r1 (`results-v0.2-r1`)**: [`results/v0.2-r1/SUMMARY.md`](results/v0.2-r1/SUMMARY.md) (6/6 All-Native SKY130 refresh: `Zams v0.75.0` All-Native `vx` + `Ohmic 0.3.0` `gear-1e-4` merged with reused `v0.2.1` Pair VMs on identical `ref_basis_sha256`, `manifest-freeze-v0.2.2`).

## Strategic philosophy (`v0.3+`)

**Ideal benchmark design and 100% open transparency take priority over backward compatibility (`v1.0 = TBD`).**

- **Historical preservation vs code freedom**: Published tags (`results-v0.1`, `results-v0.2`, `results-v0.2-r1`) and their manifests, Dockerfiles, and scripts remain archived verbatim forever. Starting at `v0.3`, the codebase carries **zero backward-compatibility shims**, never mixes cross-epoch speed ratios, and evolves cleanly toward the ideal OSS SPICE benchmark.
- **100% open, pre-vetted corpus (`v0.3+`)**: Following open engineering benchmark norms (*SuiteSparse, OpenROAD, EPFL, LLVM test-suite*), `v0.3+` permanently retires hidden `UNSEEN` decks, `UNSEEN_DEFERRED`/`UNSEEN_INSUFFICIENT`, Stage-1 `K=4` corpus sweeps, `local_known_selection.json`, pre-commit candidate hiding, and `drand` beacons. Open-corpus scores never claim "unseen holdout generalization".
- **Pure OSS, Linux x86_64, CPU only**: Permanent exclusions cover proprietary EDA tools, closed freeware (`LTspice`, `QSPICE`, `SPICE OPUS`, `PAN`), non-commercial or source-available engines (`RSpice`, `VAJAX`), repositories with `NOASSERTION`, GPU or macOS proprietary-runtime forks (`ngspice-cuda`, `ngspice-accel`, `zyce-accel`), and dialect-converted netlist tracks (`VACASK`).

[ds54e/zams](https://github.com/ds54e/zams) handles heavy local stress tests on a GPU desktop under WSL2 (including `SKY130_SAR-ADC1`, GPU tests, `d_cosim` AMS co-sim, and private stress decks). Keep local timings out of both `oss-spice-bench` and sealed `zams/docs/timings.json`.

### License policy

**OSI engines, purpose-unrestricted public compact models.** Evaluate the rights for each layer separately.

1. **Engines** require an explicit SPDX identifier for an OSI-approved license.
2. **Compact models** require public sources that anyone can run, modify, and redistribute for any purpose. Audit each file in `MODEL_LICENSES.toml` and record `may_run`, `may_redistribute`, and `may_publish`. Reject `CC-BY-NC*`, PolyForm-NC, academic-only, NDA, and `NOASSERTION` inputs as `N/A_LICENSE`.
3. **PDKs and netlists** must permit commercial use under an OSS license, CERN-OHL-2.0, SHL-2.1 (Apache-2.0 electable), or CC-BY (verified against license text at the pinned 40-char commit SHA).

### Evaluated & Watchlist OSS Engines (Status as of `2026-12-31`)

External OSS SPICE engines beyond the `v0.2` 6-engine roster (`ngspice-47`, `Xyce 7.10`, `Sumac`, `Ohmic`, `Sansho`, `Zams`) are tracked transparently below:

| Engine | License | Current Status | Rationale / Next Path |
| :--- | :--- | :--- | :--- |
| **`neospice`** (`v0.3.0`) | `MIT` | **Ready for `v0.3` SKY130 Adapter** | Verified locally: High-Z Canary PASS (`0.0 V` droop), SKY130A `nfet_01v8` PASS, `tt09-tdc-rc-pex` PASS in `97.5 s` (`0.90–2.50 ps` edge error), plus Snowball SKY130 RC-PEX decks (`r2rvc-hv` `5.79 s`, `sensor-decoder` `26.3 s`, `csdac255` `147.1 s`); `og-ldo-c-pex` hit B-source parse error (`missing ')' in V()`). Formal adapter scheduled for `v0.3`. |
| **`ElectronSim`** (`v0.1.3`) | `MIT` | **Ready for `v0.4` IHP SG13G2** | Verified `2026-12-31` on unmodified IHP SG13G2 `cornerMOSlv.lib` `mos_tt` + 5 simultaneous `openvaf-r` OSDI 0.4 modules: High-Z PASS, 15-digit DC OP match (`9.47e-16` rel diff), inverter `.tran` RMSE `0.334 mV` in `31 ms`. Primary IHP contestant in `v0.4`. |
| **`kirimaspice`** (`v0.0.6`) | `Apache-2.0` | **Tier-1 Watch** | C++23 + KLU + BSIM4 + OSDI 0.5; blocked on both SKY130A and IHP SG13G2 by `.INCLUDE` inside `.LIB`, single `--osdi` limit, and missing `.model` OSDI indirection. |
| **`FastSpice`** (`v1.2.0`) | `MIT-0` | **Blocked on `.lib` Dialect** | LTspice dialect rejects `.lib "<file>" tt`. Re-check once HSPICE/ngspice `.lib <file> <section>` lands. |
| **`spice-ts`** | `MIT` | **Tier-1 Watch** | TypeScript/WASM (`@spice-ts/core`); sync `simulate()` fails on unmodified SKY130A `.lib`. |
| **`SpiceSharp` + `SpiceSharpBSIM`** | `MIT` | **Watchlist** | External `SpiceSharpBSIM` supports BSIM4.5 + binning; needs standalone CLI/parser harness. |
| **`RustSpice`** | `Apache-2.0` | **Watchlist (`v0.4` IHP)** | SKY130A flow uses `CC-BY-NC` `bsim4.va` (ineligible); VBIC/OSDI fits IHP once ready. |
| **`Splice`** | `Apache-2.0` | **Watchlist (Pending BSIM4)** | Active Rust solver focusing on linear/diode/BJT; re-evaluate once BSIM4 lands. |
| **`capsaicin`** (`2AMLogic/capsaicin`) | `MIT` | **Watchlist (Pre-Alpha)** | Clean-room Rust BSIM4 + SoA SIMD + batched corner/MC solver (DC core only). Trigger SKY130A Step-0 once unmodified `.lib`, binning, BSIM4 charge/cap model, and `.tran` waveform output land; great fit for `v0.6` PVT/MC. |
| **`VACASK`**, **`Gnucap`**, **`RSpice`** | `AGPL-3.0` / `GPL` / non-OSI | **Out of Scope / Disqualified** | Dialect translation (`VACASK`), missing out-of-the-box SKY130A flow (`Gnucap`), non-OSI license (`RSpice`). |

---

## Permanent `v0.3+` Platform, Build, Admission & Scoring Architecture

### 1. Uniform Platform & Source-First All-Native Build Policy (`v0.3+`)
- **Single Uniform Host**: AWS **`m8a.2xlarge`** (AMD EPYC 9R45 Zen 5, 8 physical vCPUs, 32 GiB RAM, `MemoryMax=24G`, `MemorySwapMax=0`, `SwapTotal == 0`, `6 GiB` tmpfs, pinned AMI + OCI digest). Permanently retires the `c8a`/`m8a` host split and cross-VM `FALLBACK_BUILD` workarounds (replaced by pre-certified build recipes + honest `BUILD_OOM` classification).
- **Single Uniform Toolchain**: Pinned **`gcc-14` / `g++-14` / `gfortran-14`** across ALL C/C++ engines and OSDI C builders (`ngspice`, `Xyce`, `neospice`, `ElectronSim`, `bsim4_ecl.osdi`), plus ONE shared pinned stable **Rust** toolchain across ALL Rust engines (`Zams`, `Sumac`, `Ohmic`, `Sansho`).
- **Source-First All-Native & Strict Zero-Patch**: Primary engines build from immutable pinned OSI source (`-march=native`, `-C target-cpu=native`, upstream-supported `--march native` for OSDI), honoring upstream release profiles & FP-contraction flags (`-fno-fast-math -ffp-contract=off`). Hard bans: zero source patches, zero `-ffast-math`/`-Ofast`, zero custom PGO or custom LTO injection.
  - If a pinned release fails to compile unmodified under uniform `gcc-14` / pinned Rust, defer the engine to `Supported` until an unmodified upstream release compiles cleanly.
  - Binary-only engines are ineligible for `Active Primary Roster` and excluded from Primary Dolan–Moré / Pairwise Speedup (optional unranked `[binary-only]` add-on Pair VMs only).
- **Full Component Provenance Tree**: Record exact version, SHA-256, build flags, and license for every layer (`engine`, `compiler`, `numerical libs`, `compact model source`, `model compiler [openvaf-r, admsXml, native .hdl]`, `model binary`, `runtime config`).

### 2. Clean-Slate Modular `osb/` Core & Mandatory `osb replay`
- **Lean Python Core (`~1,500–2,500` LOC)**: `osb/{schema,build,run,verify,score,report,diff,replay}`, reusing proven `osb_exec.c`, `calib.c`, `verify_v02.py` waveform math, and `aws_run.py` budget/teardown guards. **Pure Markdown + JSON ONLY** (zero HTML/SVG/JS/SQL bloat).
- **Orthogonal Version IDs**: `schema_version`, `protocol_id`, `suite_id`, `oracle_id`, `environment_id`, `engine_build_id`, `campaign_id`.
- **3-Layer Data Pipeline**: `Raw Evidence` -> `Independent Verification` -> `Derived Scoreboards`.
- **Mandatory `osb replay` Publication Gate**: CI MUST mechanically regenerate the exact admitted deck set, denominators, failure taxonomy, Dolan–Moré profiles, Pairwise Matrix, and Accuracy Margin 100% deterministically solely from public inputs + raw logs.

### 3. Zero-Zams Two-Phase Open Admission & All-Oracles Consensus
- **Zero-Zams Invariant**: `Zams` is strictly excluded from EVERY admission step (discovery, static gate, Phase 0 calibration, Phase 1 oracle consensus, reference generation, runtime floor, tie-breaking, and budget sizing).
- **Phase 0 (Pre-Lock Registration & Horizon Calibration — `floor_oracle` only, Zero Zams)**:
  1. Commit discovery query/script, timestamp, static exclusion predicates, URLs, 40-char SHAs, `lineage_id`, static `bucket`, initial `stimulus`/`stop_s`/`tmax_s`/`score.vectors`, `stimulus_origin` (`upstream_tb` preferred over `minimal_standard_tb`), `admission_tiebreak_spec.toml`, and `oracle_versions.toml` (pinning latest public stable release of each accredited non-Zams oracle; zero downgrades, zero post-lock re-pins) into `candidate_ledger.jsonl`.
  2. Lock `floor_oracle` as the first passing accredited oracle in priority order (`ngspice -> Xyce -> Ohmic`); run at most 1 deterministic `stop_s` horizon adjustment strictly to place `floor_oracle` in `[15s, 600s]`, logged verbatim in `candidate_ledger.jsonl`.
  3. Execute **Ledger Lock** (all `RECOMMENDED` engine profiles in `adapter.toml` MUST already be committed strictly BEFORE Ledger Lock — CI enforces commit-order check).
- **Phase 1 (Immutable Formal All-Oracles Consensus — Zero Edits After Ledger Lock)**:
  - Run **ALL** accredited non-Zams tight-tol oracles (`ngspice`, `Xyce`, `Ohmic`, + `ElectronSim` on IHP) not pre-excluded by engine-neutral Step-0 / FD-calculus `QUARANTINED_STEP0` on a device family used by deck `d`.
  - **Binary Mechanical Refutation**: A deck is `VERIFIED_CORE` iff `>= 2` independent accredited solvers each pass `tmax/2` self-convergence AND agree all-pairs within `<= 20%` of every gate, AND zero self-converged accredited oracle disagrees with ANY other on ANY gate metric by `> 20%` (any disagreement or non-transitivity -> automatically `ORACLE_DISPUTED`).
  - `SINGLE_ORACLE` and `ORACLE_DISPUTED` remain strictly in `candidate_ledger.jsonl` / unranked Table 3 diagnostics. Publish zero-cost **Leave-One-Oracle-Out** and **Leave-One-Deck-Out (LODO)** sensitivity.
- **Deterministic 5-Bucket Selection (`admission_tiebreak_spec.toml`)**:
  - Suite targets: `v0.3` SKY130 Core = **`8` decks** (unified equal-footing pool of eligible `v0.2` + 12 Snowball SKY130 real-PEX decks, zero grandfathering); `v0.4` IHP Core = **`6–8` decks** (min `6` for full suite). Pre-freeze cost model verifies `8 -> 7 -> 6` fit inside `$38` planned execution cap BEFORE seeing contestant timings.
  - 5 mutually exclusive topology buckets (frozen priority order): (1) `RF_BICMOS_PLL`, (2) `DATA_CONVERTER`, (3) `ANALOG_POWER`, (4) `MIXED_SIGNAL_TIMING`, (5) `DIGITAL_MEMORY_MUX`.
  - Lexicographic tie-break: `lineage_id` cap **ALWAYS `1`**; org cap `1` (relaxes to `2` only if `< N_target` [`8` SKY130 / `6` IHP] distinct orgs pass) -> 5-bucket round-robin -> `REAL_RC_PEX` > `REAL_C_PEX` -> more agreeing independent model backends (`DUAL_INDEPENDENT_BACKEND` > `DUAL_SHARED_OSDI`) -> immutable upstream `SHA256(repo_url || commit_sha || original_path)`. Excess passing decks logged as `DEFERRED_CAP`.
- **Immutable Post-Preflight Denominator**: If a preflight-admitted (`>= 15s`) deck runs `< 10s` during scored execution, annotate **`SHORT_RUNTIME`** only (zero post-selection demotion or substitution; fast contestants `< 10s` are never penalized).

### 4. Option 1 Settings, 4-View Scoring, Tracks & Unified Budget
- **Option 1 Settings (Zero Corpus `K=4` Sweep)**: Each engine declares `DEFAULT` (factory out-of-the-box) + **1 pre-frozen `RECOMMENDED` global profile per track (`Core` / `Large`; no per-PDK extra slot; public `--help`-verified flags only; committed before Ledger Lock; CI bans per-deck overrides; hash-locked binary/adapter/argv/env + periodic node/filename renaming equivalence checks)**.
  - Explicit `profile_origin`: `upstream_documented` | `upstream_maintainer_pr` | `standard_engineering_default` (maintainer-supplied competitor defaults restricted strictly to canonical switches `klu-1e-4`, `reltol-1e-4`, `gear-1e-4`).
  - `RECOMMENDED` runs full ABBA (`1w+4m`); `DEFAULT` runs mandatory 1-shot Coverage & Accuracy Gate side-by-side on Page 1 (deduplicated when identical; never generates speed ranks from single-shot runs). Multi-preset Pareto lives strictly in Page-2 / Appendix.
- **Per-`(deck, contestant)` Self-Exclusion (Symmetric Including Anchor) & Worst-Case Accuracy**:
  - Exclude the scored engine from the voter pool (`ORACLE_INELIGIBLE` / `ANCHOR_UNVERIFIED` never counted as failure). `ngspice`-failed decks admitted via `>= 2` other oracles enter Coverage & Accuracy Margin (`ngspice = FAIL`), while cross-VM Primary Dolan–Moré / Pairwise Speedup uses the anchored subset (`Core N / Anchored N / Excluded N` displayed on Page 1).
  - Normalized accuracy error `q_{e,d}` = **maximum** normalized error across ALL agreeing accredited oracles.
- **Cross-VM Normalization & 4 Complementary Primary Views (Zero Single-Geomean Ranking)**:
  - Anchored Pair VMs: `R_{e,d} = median_i(t_{e,d,i} / t_{ng,e,d,i})`, `A_d = median_v(median_i t_{ng,v,d,i})`, `T_{e,d} = R_{e,d} * A_d`. Spread `S_d <= 5% -> ANCHORED`; if `> 5%`, max 1 replacement launch of the single farthest-outlier Pair VM `v*` (within `$48` cap), else `HOST_UNSTABLE`.
  - **View 1 — Dolan–Moré Performance Profile (Primary — `Submitted / Standard Global Profiles`)**: Strict global intersection `D_common`, buckets `τ ∈ {1.05×, 1.25×, 1.5×, 2×, 4×, 8×, 16×, ∞}` (`%` + `k/N`).
  - **View 2 — Coverage & Failure Taxonomy**: Side-by-side `RECOMMENDED` and `DEFAULT` (`k / |D_e|` + `ORACLE_INELIGIBLE`), prominently flagging **`WRONG_ANSWER`**.
  - **View 3 — Identical-PASS-Set Pairwise Speedup Matrix**: `S_{A/B}` over common PASS set `D_{A,B}` (`(n_common / N, set=hash)`). Strict ban on ranking claims across unequal PASS sets.
  - **View 4 — Normalized Accuracy Margin & Same-Set Pareto** (Page-2 multi-preset Pareto).
- **Honest `introduced_in` Metadata**: Label `New-in-v0.X` strictly **`Newly Added to Benchmark`**; permit **`Post-Release Public Decks`** ONLY when CI verifies `binary_release_date < lineage_first_public_at` on an unmodified prior frozen binary.
- **2 Tracks, Per-PDK Independent Campaigns & Engine Lifecycle**:
  - `Core` (`SKY130 Core`, `IHP Core`) + `Large & Specialty` (`SKY130 Large`, `IHP Large`: `<= 2` `LARGE_SCALE` [G1–G6: `>= 10k` unknowns OR `>= 15k` MOS; Table L `1800s` cap + Table S `p ∈ {1, 4, 8}` on same `m8a` boot via `--cpuset-cpus` logging `lscpu`/`numactl`, sharing `p=8`, `p=1` cap `1800s`, `p=4` cap `900s`, `STRICT_SCALING` vs `AUTO_SCALING`] + `<= 2` `SPECIALTY_PHYSICS` [Table L only]). CI enforces zero deck duplication across manifests.
  - Unlimited `Supported` (`simulators/_template/` + 1-page `simulators/README.md` + static/Canary CI) vs `Active Primary Roster` (max `6` contestants + `1` anchor per PDK campaign, speed-agnostic seating). Qualification = Canary + Step-0 + `>= 2` distinct `VERIFIED_CORE` PASS. Dormant Demotion = `0` Core PASS across 2 consecutive valid campaigns (bright-line infra exclusion: AWS boot/network/storage fault or shared-build OOM before first solve attempt; simulation OOM not excluded). Healthy `#7+` enters `Supported-Queued` (up to `2` optional unranked add-on Pair VMs inside the owning campaign's hard cap).
- **Unified `m8a.2xlarge` Campaign Budget**: **`$38` planned execution cap + `$10` retry/recovery buffer = `$48` hard cap** per independent campaign (`<= 8h` max watchdog per single VM; `<= 12h` target sequential campaign wall under 8-vCPU quota). Fixed shedding order: `optional add-on Pair VMs -> optional outlier/NOISY retries -> campaign abort` (`CAMPAIGN_INCOMPLETE`: raw evidence only, Primary ranking forbidden).

---

## Release milestones

### v0.1 — Freeze six SKY130 decks (Published: `manifest-freeze-v0.1` / `results-v0.1`)
Frozen six-deck SKY130 manifest and canonical AWS `c8a.2xlarge` campaign (`ngspice-47` vs `Zams v0.61.0`), archived verbatim under [`results/v0.1/SUMMARY.md`](results/v0.1/SUMMARY.md).

### v0.1.1 & v0.1.2 — Refresh primitives & container-adapter separation (Landed / Tagged: `v0.1.2`)
Stage-0 reference caching, `bench.result/2`, `assert_swap_zero()`, host-owned timing/cgroup/timeout boundary (`host_runner.py`, `osb_exec.c`), and `os.execvp()` signal-preserving adapters.

### v0.2 — 6-engine SKY130 scoreboard (Published: `manifest-freeze-v0.2.1` / `results-v0.2`)
Canonical 6-engine SKY130 campaign on AWS `c8a.2xlarge` (`ngspice-47`, `Sumac v0.1.1`, `Xyce 7.10.0`, `Ohmic v0.2.0+96`, `Sansho v0.1.0`, `Zams v0.70.0`), verified by independent `verify_step7.py` (183 merged Pair rows, cross-VM anchor spread `0.11%–2.10%`) and published verbatim under [`results/v0.2/SUMMARY.md`](results/v0.2/SUMMARY.md).

### `results-v0.2-r1` — Final `v0.2`-era All-Native refresh (Published: `manifest-freeze-v0.2.2` / `results-v0.2-r1`)
- Executed on `v0.2`'s `c8a.2xlarge` / `gcc-13` anchor epoch (`ref_basis_sha256 = 02a7d6449ae8...`), achieving 6/6 All-Native ISA parity across all benchmarked engines (`Zams v0.75.0` All-Native `vx` [`KNOWN Core 2/3, 0.479×`] + `Ohmic 0.3.0` `gear-1e-4` [`UNSEEN 1/2, KNOWN 2/3, 0.916×`], reusing `v02-ref-01` and unchanged `Xyce`/`Sumac`/`Sansho` Pair VMs; 198 merged Pair rows, cross-VM anchor spread `0.11%–1.47%` `OK`). Published verbatim under [`results/v0.2-r1/SUMMARY.md`](results/v0.2-r1/SUMMARY.md).
- `neospice v0.3.0` (`MIT`) verified locally (`tt09-tdc-rc-pex` PASS `97.5 s`, plus Snowball SKY130 RC-PEX decks `r2rvc-hv` `5.79 s`, `sensor-decoder` `26.3 s`, `csdac255` `147.1 s`); scheduled for formal adapter onboarding in `v0.3`.

### v0.3 — Clean-Slate All-Open `osb/3`, `m8a`/`gcc-14`, Multi-Oracle & Dolan–Moré + SKY130 Core (8 decks) & Large v1
- **Wave 1 (`SKY130 Core`)**: Lean `osb/` rewrite (`~1.5–2.5k` LOC) + `osb diff` + `osb replay`, uniform `m8a.2xlarge` / `gcc-14` / pinned Rust (pre-verifying `ngspice` + `bsim4_ecl.osdi` on `gcc-14`), Option 1 `RECOMMENDED` + `DEFAULT` settings, Zero-Zams Two-Phase Admission across unified pool (`v0.2` + 12 Snowball SKY130 real-PEX -> 8 decks), 4 Primary Views, formal `neospice` adapter.
- **Wave 2 (Independent `SKY130 Large & Specialty v1`)**: `manifest_large_sky130_v03.json` (`openram-1k-sram` 120 ns rescue [`start_s=20ns`, `MACRO_SCHEMATIC`, `109,850` MOS] + `sky130_ook_23k_rc` [`REAL_RC_PEX`, `23.4k` nodes], Table L + Table S).
- **Opt-In Container Image Cache (`v0.3 Wave 2` & `v0.4+` — strictly OFF and explicitly refused on frozen `sky130-core-v0.3`)**: Content-addressed local daemon & private S3 image cache keyed by `(schema_version, environment_id, engine_build_id, cpu_sig_sha256)` using pure `/proc/cpuinfo` signatures, tagless immutable `image_id` save/load with dual legacy `manifest.json` + Docker 25+ OCI `index.json` pre-load validation, daemon-scoped lock + kernel-auto-released active-image lease FDs (fail-closed prune refusal when Docker shared lock is unavailable), and domain-separated canonical HMAC-SHA256 S3 index signing (`osb/cache.py`, `python3 -m osb cache`).
- **Parallel non-blocking spikes**: `Xyce admsXml` vs unmodified `IHP` `psp103.va` (**verified NO**: `admsXml 2.3.7` + Xyce 7.10 official templates fatally reject Verilog-AMS `$mfactor`), `Ohmic .hdl` on IHP (**verified YES**: `1 s` clean transient on unmodified `sg13_lv_nmos`, unlocking Zero-Zams 2-backend `ngspice-47 OSDI + Ohmic Verilog-A` Dual-Oracle for `v0.4`), Phase 0/1 admission on our 3 `KNOWN` + 8 Snowball IHP real-PEX candidates.

### v0.4 — IHP SG13G2 PDK (`PSP103` + `VBIC`/`r3_cmc`, OSDI 0.4), Pre-Registered Admission/Metric Upgrades & IHP Large/RF
- **Pre-Registered Adapter & Scoring Upgrades (4/4 consensus, locked BEFORE `v0.4` Phase 1 — zero retroactive `v0.3` mutation)**:
  - **Lexical `$` inline-comment normalization (`simulators/xyce/run`)**: Translate Magic `$ **FLOATING` inline comments to `;` across all included files with automated post-parse electrical-equivalence verification, maintaining strict `0.0 S` global shunt (zero `gmin` netlist injection; floating-node convergence remains an honest measured benchmark capability).
  - **Universal `analog` Continuous Time-Weighted Triple Gate (pre-registration proposal — unvalidated pending held-out deck, synthetic-spike, and timestep-convergence validation; no specific circuit rescue guaranteed)**:
    1. Time-weighted RMSE (`<= R`, oracle `<= 0.20 R`),
    2. Piecewise-linear continuous-time `P99.9` abs error (`<= P`, oracle `<= 0.20 P`),
    3. Decoupled unconditional max abs error ceiling (proposed oracle bound `min(15 mV, max(2 mV, 0.005 * S))` for swing `S`, catching `20 mV` short spikes across all swings without rejecting single-instant switched-capacitor transition edges).
  - **Independent `serdes-rx-5g` investigation & optional pre-registered unranked Diagnostic Track**: Separate digital clock (`v(wclk)`) from analog CTLE scoring, investigate the observed `ngspice-47` vs `Xyce` divergence neutrally, and optionally pre-register an unranked compatibility table (`EXIT_0_PLOT` / `CONVERGENCE_FAIL` / `PARSE_ERROR` / `TIMEOUT`, zero PASS/speed ranks) under a separate budget.
- **IHP `Core`**: `6–8` org-disjoint pre-vetted real-PEX IHP decks (per-PDK roster: `ngspice`, `Zams`, `ElectronSim`, `Ohmic` [with explicit `.hdl` OSDI loading verified in `v0.3` spike], plus `Xyce` only if `admsXml` spike passes). Ships cleanly as `Experimental` if per-contestant self-excluded graduation criteria (`>= 2` `DUAL_INDEPENDENT_BACKEND` OR `>= 3` `DUAL_SHARED_OSDI` across `>= 4` org-disjoint real-PEX decks) are not yet met.
- **Independent IHP `Large & Specialty`**: `manifest_large_ihp_v04.json` (`IHP sg13g2_sram 256x32` [`LARGE_SCALE`, `59,106` MOS] + `Arcadia-1/oa-gnss-lna` [`SPECIALTY_PHYSICS`, 7 SiGe HBTs + RC-PEX, Table L only]).

### v0.5 — Multi-Analysis Track (`.op` Hard Nonlinear DC + `.ac` + `.noise`) + Hardening
- Re-stimulate existing verified real-PEX analog topologies (OTA, bandgap, LDO, LNA — zero new physical layouts) to benchmark hard nonlinear DC-OP homotopy, AC small-signal response (with FD Jacobian checks), and analog noise.
- Add 3 invalid-input control-twin sanity pairs (separating harness survival vs simulator health) and `fetch --check-urls` bit-rot archival.

### v0.6 — Deterministic Open PVT Corners & Monte Carlo
- Real foundry signoff corners (`TT/FF/SS × -40/27/125°C × ±10% VDD`) + pre-frozen deterministic `mc_mm_switch=1` Monte Carlo via a shared external parameter generator injecting identical per-trial physical parameters into every engine (throughput `decks/hr`, all failed trials published; zero `drand` beacon).

### v0.7+ — RF Steady-State (`.hb`/`.pss`/Phase Noise) & Next-Physics PDK
- Admit `.hb` / `.pss` / oscillator phase-noise once `>= 3` pure-OSS engines support them; reserve PDK #3 for genuinely new device physics (e.g., open FinFET / BSIM-CMG; `GF180MCU` optional/deferred).

### v1.0 — `TBD`
Declared only when multi-PDK, multi-analysis, and multi-oracle infrastructure reach natural long-term stability.
