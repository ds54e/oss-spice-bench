<!-- SPDX-License-Identifier: Apache-2.0 -->

# oss-spice-bench roadmap

All four parties unanimously approved this roadmap (`4/4 LOCK`). Published releases (`results-v0.1`, `results-v0.2`, `results-v0.2-r1`, `results-v0.3`) remain permanently immutable Git archives:

- **v0.1 (`results-v0.1`)**: [`results/v0.1/SUMMARY.md`](results/v0.1/SUMMARY.md) (`ngspice-47` vs `Zams v0.61.0`, `manifest-freeze-v0.1`).
- **v0.2 (`results-v0.2`)**: [`results/v0.2/SUMMARY.md`](results/v0.2/SUMMARY.md) (6-engine SKY130 scoreboard: `ngspice-47`, `Sumac v0.1.1`, `Xyce 7.10.0`, `Ohmic v0.2.0+96`, `Sansho v0.1.0`, `Zams v0.70.0`, `manifest-freeze-v0.2.1`).
- **v0.2-r1 (`results-v0.2-r1`)**: [`results/v0.2-r1/SUMMARY.md`](results/v0.2-r1/SUMMARY.md) (6/6 All-Native SKY130 refresh: `Zams v0.75.0` All-Native `vx` + `Ohmic 0.3.0` `gear-1e-4` merged with reused `v0.2.1` Pair VMs on identical `ref_basis_sha256`, `manifest-freeze-v0.2.2`).
- **v0.3 (`results-v0.3`)**: [`results/v0.3/SUMMARY.md`](results/v0.3/SUMMARY.md) ([Release Notes](results/v0.3/RELEASE_NOTES.md) | [Admission Audit](suites/sky130-core-v0.3/ADMISSION_AUDIT.md); 7-engine `osb/3` SKY130 Core scoreboard on AWS `m8a.2xlarge`, `6/15` admitted `VERIFIED_CORE`, `6/6` ANCHORED at `0.10%–1.25%` cross-VM spread, `manifest-freeze-v0.3`).

## Strategic philosophy (`v0.3+`)

**Ideal benchmark design and 100% open transparency take priority over backward compatibility (`v1.0 = TBD`).**

- **Historical preservation vs code freedom**: Published tags (`results-v0.1`, `results-v0.2`, `results-v0.2-r1`) and their manifests, Dockerfiles, and scripts remain archived verbatim forever. Starting at `v0.3`, the codebase carries **zero backward-compatibility shims**, never mixes cross-epoch speed ratios, and evolves cleanly toward the ideal OSS SPICE benchmark.
- **100% open, pre-vetted corpus (`v0.3+`)**: Following open engineering benchmark norms (*SuiteSparse, OpenROAD, EPFL, LLVM test-suite*), `v0.3+` permanently retires hidden `UNSEEN` decks, `UNSEEN_DEFERRED`/`UNSEEN_INSUFFICIENT`, Stage-1 `K=4` corpus sweeps, `local_known_selection.json`, pre-commit candidate hiding, and `drand` beacons. Open-corpus scores never claim "unseen holdout generalization".
- **Pure OSS, Linux x86_64, CPU only**: Criteria-based exclusions apply to proprietary EDA tools, closed freeware (e.g., `LTspice`, `QSPICE`, `SPICE OPUS`, `PAN`), non-OSI or non-commercial licenses (e.g., `RSpice`, `VAJAX`), `NOASSERTION` repositories, GPU or macOS proprietary-runtime forks (e.g., `ngspice-cuda`, `ngspice-accel`, `zyce-accel`), and dialect-translated netlist flows (e.g., `VACASK`); any engine later meeting Conditions 1–4 under an OSI license and unmodified SPICE flow is eligible via milestone triage, Issue nomination, or PR.

[ds54e/zams](https://github.com/ds54e/zams) handles heavy local stress tests on a GPU desktop under WSL2 (including `SKY130_SAR-ADC1`, GPU tests, `d_cosim` AMS co-sim, and private stress decks). Keep local timings out of both `oss-spice-bench` and sealed `zams/docs/timings.json`.

### License policy

**OSI engines, purpose-unrestricted public compact models.** Evaluate the rights for each layer separately.

1. **Engines** require an explicit SPDX identifier for an OSI-approved license.
2. **Compact models** require public sources that anyone can run, modify, and redistribute for any purpose. Audit each file in `MODEL_LICENSES.toml` and record `may_run`, `may_redistribute`, and `may_publish`. Reject `CC-BY-NC*`, PolyForm-NC, academic-only, NDA, and `NOASSERTION` inputs as `N/A_LICENSE`.
3. **PDKs and netlists** must permit commercial use under an OSS license, CERN-OHL-2.0, SHL-2.1 (Apache-2.0 electable), or CC-BY (verified against license text at the pinned 40-char commit SHA).

### Engine Roster, Lifecycle & Uniform Qualification Gate (Snapshot: `2026-12-31`)

We separate **candidate discovery** from **qualification** so maintainers avoid continuous low-yield chasing without relying on external adapter PRs:

- **Discovery (No Ongoing Chasing)**:
  - **Minor Suite Revision Triage (`v0.X -> v0.Y`)**: Once per minor suite revision, maintainers perform a **<= 30-minute time-boxed desk triage** — reviewing upstream release notes / CHANGELOGs for `Not Pursued` entries against their recorded **Re-check Trigger**, plus a brief check for notable new OSS SPICE releases. **Zero source builds are run** unless credible upstream or contributor evidence shows that all recorded blockers for at least one target PDK/model path are resolved; unchanged entries keep their status. Trigger-cleared candidates enter separate lab testing (**<= 30 minutes per candidate**; overflow carries over to the next revision triage in FIFO order, keeping `unchecked` distinct from `failed`).
  - **Community Issues & PRs**: Adapter PRs (via `simulators/_template/` + `simulators/README.md`) are welcome but **not required** for consideration; evidence-backed Issue nominations (e.g., a release URL demonstrating blocker resolution) are equally welcome and enter the same lab-testing / triage queue.
- **Uniform Qualification Gate (Conditions 1–4)**: Every candidate — maintainer-discovered, Issue-nominated, PR-submitted, or re-entering from `Dormant` / `Not Pursued` — is evaluated against the exact same four objective conditions (Conditions 1–3 for `Supported`; Condition 4 for `Active Primary Roster`; zero special cases, zero retroactive mutation of published campaigns):
  1. **Two-Layer Licensing**: Layer-1 OSI-approved SPDX engine license + Layer-2 public, purpose-unrestricted compact models recorded in `MODEL_LICENSES.toml` (`may_run = true`, `may_redistribute = true`, `may_publish = true`; zero `CC-BY-NC*`, academic-only, NDA, or `NOASSERTION` inputs).
  2. **Uniform Source Build**: Unmodified pinned upstream source builds cleanly under the uniform `gcc-14`/`g++-14`/`gfortran-14` or pinned Rust toolchain (zero source patches, zero `-ffast-math`/`-Ofast`, zero custom PGO/LTO). An existing `Supported` engine whose latest pinned release fails uniform source compilation remains `Supported` (deferred from `Active Primary Roster`) until an unmodified upstream release compiles cleanly.
  3. **Static Validation, Canary & PDK Step-0 Parity (`Supported` Tier)**: Passes static schema/license CI (`tests/test_osb3.py`), High-Z Charge-Hold Canary (effective global shunt `<= 1e-12 S/node`, `droop <= 3 mV`), **and** unmodified target PDK (`SKY130A` or `IHP SG13G2`, via any Layer-2-compliant compact-model path: built-in C/Rust, OSDI 0.4, native `.hdl`, or ADMS) Step-0 numerical parity.
  4. **Core Qualification (`Active Primary Roster` & `Supported-Queued`)**: Passing `>= 2` distinct `VERIFIED_CORE` decks on that PDK qualifies a `Supported` engine for the PDK's `Active Primary Roster` (max `6` contestants + `1` anchor = `7` seats per PDK campaign, speed-agnostic seating). Additional qualified engines beyond the 6-contestant cap enter **`Supported-Queued`** (eligible for up to `2` optional unranked add-on Pair VMs within the owning campaign's hard budget cap). Engines recording `0` Core PASS across `2` consecutive valid campaigns transition to **`Dormant`** (excluding bright-line infrastructure faults: AWS boot/network/storage failures or shared-build OOM before first solve attempt; simulation OOM is not excluded).

#### Active & Next-PDK Roster
- **`v0.3` SKY130 Core Active Roster (`6` contestants + `1` anchor = `7` seats)**: `ngspice-47` (anchor), `Zams`, `Ohmic`, `Xyce`, `neospice`, `Sumac`, `Sansho` (seeded from `v0.2` / `v0.3` Gate A pre-verification; uniform `Dormant` lifecycle applies from `v0.3` onward).
- **`v0.4` IHP SG13G2 Next-PDK Candidate (`1` engine — Core qualification pending)**: **`ElectronSim`** (`v0.1.3`, `MIT` — verified `2026-12-31` on unmodified IHP SG13G2 `cornerMOSlv.lib` `mos_tt` + 5 simultaneous `openvaf-r` OSDI 0.4 modules: High-Z Canary PASS, DC OP `9.47e-16` relative difference, inverter `.tran` RMSE `0.334 mV`; real-PEX Core qualification pending `v0.4`).

#### Not Actively Tracked (`Not Pursued` — Objective Snapshot as of `2026-12-31`)
Not monitored between suite revisions. Re-entered into qualification only when **(a)** minor-suite-revision desk triage finds credible upstream evidence that the Re-check Trigger for at least one target PDK/model path is resolved, **or (b)** a community Issue/PR provides equivalent evidence (entering the same lab-testing / triage queue). Both paths are evaluated against Conditions 1–4 above:

| Engine | Checked Version / Snapshot | Engine License | Objective Technical / Layer-2 Status at Check | Re-check Trigger |
| :--- | :--- | :--- | :--- | :--- |
| **`kirimaspice`** | `v0.0.6` (`2026-12-31`) | `Apache-2.0` | Blocked on unmodified SKY130A/IHP by `.INCLUDE` inside `.LIB`, single `--osdi` limit, and missing `.model` OSDI indirection. | `.INCLUDE` inside `.LIB` (SKY130A), or multi-OSDI + `.model` indirection (IHP) |
| **`FastSpice`** | `v1.2.0` (`2026-12-31`) | `MIT-0` | Rejects unmodified `.lib "<file>" tt` section syntax on SKY130A. | Unmodified `.lib <file> <section>` support |
| **`spice-ts`** | `@spice-ts/core` (`2026-12-31`) | `MIT` | Synchronous `simulate()` API fails on unmodified SKY130A `.lib`; TypeScript/WASM runtime currently outside Condition 2 (`gcc-14`/Rust) toolchain. | Unmodified SKY130A `.lib` `.tran` + native build or toolchain-policy update |
| **`SpiceSharp` + `SpiceSharpBSIM`** | `v3.4.0` (`2026-12-31`) | `MIT` | .NET library without a standalone unmodified foundry-PDK CLI; .NET runtime currently outside Condition 2 (`gcc-14`/Rust) toolchain. | Standalone Linux CLI on unmodified SKY130A `.lib` + toolchain-policy update |
| **`Splice`** | default branch (`2026-12-31`) | `Apache-2.0` | No BSIM4 or OSDI/Verilog-A compact-model support. | BSIM4 or OSDI/Verilog-A model support |
| **`RustSpice`** | default branch (`2026-12-31`) | `Apache-2.0` | Engine is `Apache-2.0`, but the only documented SKY130A compact-model flow relies on `CC-BY-NC` `bsim4.va` (fails Layer-2 policy); unmodified IHP SG13G2 transient flow unverified. | Layer-2-compliant SKY130A or unmodified IHP SG13G2 `.tran` |
| **`capsaicin`** | `2AMLogic/capsaicin` default branch (`2026-12-31`) | `MIT` | Pre-alpha DC core only (no `.tran` waveform solver or unmodified `.lib` binning yet). | `.tran` solver + unmodified SKY130A `.lib` binning |
| **`Gnucap`** | upstream release (`2026-12-31`) | `GPL-3.0` | No unmodified out-of-the-box SKY130A/IHP PDK transient flow verified. | Documented unmodified SKY130A/IHP PDK `.tran` flow |
| **`TreeSPICE`** | `1.0-alpha` (`47ff8fb4`, `2027-01-01`) | `Apache-2.0` | Builds cleanly under uniform `gcc-14`, but unmodified SKY130A fails double-quoted `.param` expression parsing (`unexpected '"'`), and unmodified IHP SG13G2 lacks CLI `--osdi` / `.spiceinit` OSDI loading (requires non-standard netlist `.osdi <file>`; diagnostic `.osdi` run executed an IHP inverter transient, but unmodified PDK Step-0 parity and Canary compliance remain unverified). | CLI `--osdi`/`.spiceinit` OSDI loading with unmodified IHP SG13G2 Step-0 parity & Canary PASS, or double-quoted `.param` parsing on unmodified SKY130A |
| **`Mirch`** | `0.4.0` (`268a02c`, `2027-01-01`) | `MIT` | Upstream integration docs cover selected SKY130/IHP flows (including OSDI 0.5), but unmodified SKY130A `.option scale`/empty-continuation parsing and unmodified IHP testbench `.save`/OSDI `uic` support plus benchmark Condition 1–3 qualification (unmodified PDK Step-0 parity, Canary compliance, and Layer-2 `MODEL_LICENSES.toml` verification) remain unverified. | Reproducible unmodified SKY130A (`.option scale`/continuation) or unmodified IHP SG13G2 (`.save`/OSDI `uic`) Step-0 parity + Canary PASS + Layer-2 verification |

- **Out-of-Scope Exclusion Criteria (Criteria-Based, Not Permanent Product Bans)**: Engines or flows that currently fail Layer-1/2 or native-CPU SPICE criteria are excluded while those criteria apply — specifically proprietary EDA tools, closed freeware (e.g., `LTspice`, `QSPICE`, `SPICE OPUS`, `PAN`), non-OSI / non-commercial licenses (e.g., `RSpice`, `VAJAX`), `NOASSERTION` repositories, GPU/macOS proprietary-runtime forks (e.g., `ngspice-cuda`, `ngspice-accel`, `zyce-accel`), and dialect-translated netlist flows (e.g., `VACASK`). Any engine that later meets Conditions 1–4 under an OSI license and unmodified SPICE netlist flow is eligible via milestone triage, Issue nomination, or PR.

---

## Permanent `v0.3+` Platform, Build, Admission & Scoring Architecture

### 1. Uniform Platform & Source-First All-Native Build Policy (`v0.3+`)
- **Single Uniform Host**: AWS **`m8a.2xlarge`** (AMD EPYC 9R45 Zen 5, 8 physical vCPUs, 32 GiB RAM, `MemoryMax=24G`, `MemorySwapMax=0`, `SwapTotal == 0`, `6 GiB` tmpfs, pinned AMI + OCI digest). Permanently retires the `c8a`/`m8a` host split and cross-VM `FALLBACK_BUILD` workarounds (replaced by pre-certified build recipes + honest `BUILD_OOM` classification).
- **Single Uniform Toolchain**: Pinned **`gcc-14` / `g++-14` / `gfortran-14`** across ALL C/C++ engines and OSDI C builders (`ngspice`, `Xyce`, `neospice`, `ElectronSim`, `bsim4_ecl.osdi`), plus ONE shared pinned stable **Rust** toolchain across ALL Rust engines (`Zams`, `Sumac`, `Ohmic`, `Sansho`).
- **Source-First All-Native & Strict Zero-Patch**: Primary engines build from immutable pinned OSI source (`-march=native`, `-C target-cpu=native`, upstream-supported `--march native` for OSDI), honoring upstream release profiles & FP-contraction flags (`-fno-fast-math -ffp-contract=off`). Hard bans: zero source patches, zero `-ffast-math`/`-Ofast`, zero custom PGO or custom LTO injection.
  - If an existing `Supported` engine's latest pinned release fails to compile unmodified under uniform `gcc-14` / pinned Rust, it remains `Supported` (deferred from `Active Primary Roster`) until an unmodified upstream release compiles cleanly.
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

### v0.3 — Clean-Slate All-Open `osb/3`, `m8a`/`gcc-14`, Multi-Oracle & Dolan–Moré + SKY130 Core & Large v1
- **Wave 1 (`SKY130 Core` — Published: `manifest-freeze-v0.3` / `results-v0.3`)**: Lean `osb/3` core + `osb diff` + `osb replay`, uniform AWS `m8a.2xlarge` / `gcc-14` / `Rust 1.101.0` Source-First All-Native builds (7/7 engines; container cache strictly OFF), Option 1 `RECOMMENDED` + `DEFAULT` settings, Zero-Zams Two-Phase Admission across 15 locked candidates (`6/15` admitted `VERIFIED_CORE`, meeting the `>= 6` full-suite floor vs `8`-deck target ceiling; `reduced_size: false`), formal `neospice v0.3.0` debut, and 4 Primary Views (`OSB_REPLAY_OK` byte-identical + CI-verified LOOO & LODO sensitivity).
  - **Pre-Registered Outlier-VM Replacement & Budget**: Original 7-VM campaign had `5.06%`/`5.13%` anchor spread on `tt06-555-timer-rc-pex`/`tt09-tdc-rc-pex` due to outlier host `v03-pair-xyce`; single pre-registered replacement `v03-pair-xyce-r1` (`ROADMAP.md` §4) brought all **`6/6` decks to `ANCHORED` (`0.10%–1.25%` spread)** with unchanged PASS/FAIL verdicts (`8` VMs total, **`$25.66` reserved** vs `$38.00` planned / `$48.00` hard cap, zero AWS leftovers).
  - **Headline Verbatim Results (unequal PASS sets never cross-ranked; see [`results/v0.3/SUMMARY.md`](results/v0.3/SUMMARY.md) & [`results/v0.3/RELEASE_NOTES.md`](results/v0.3/RELEASE_NOTES.md))**: `Sumac v0.1.1` (`6/6` `REC`, `5/6` within `tau <= 1.05x`, `2.54x` vs `ngspice-47` over `6/6`), `ngspice-47` (`6/6` `REC`, `4/6` `DEF`), `Ohmic 0.3.0-head` (`5/6` `REC`, `1.49x` vs `ngspice-47` over `5/6`), `neospice v0.3.0` (`4/6` `REC`, `0.91x` vs `ngspice-47` over `4/6`), `Xyce 7.10.0` (`4/6` `REC`, `0.50x` vs `ngspice-47` over `4/6`), `Sansho v0.1.0` (`2/6` `REC`, `0.77x` vs `ngspice-47` over `2/6`), `Zams v0.76.0` (`1/6` `REC` with `1` `WRONG_ANSWER` on `fdda-cmfb-rc-pex`, `2/6` `DEF` with `0` `WRONG_ANSWER`, `0.44x` vs `ngspice-47` over `1/6`).
- **Ratified `osb/4` Equal-Simulator Architecture (`Wave 2` & `v0.4+` — zero retroactive change to frozen `osb/3` Wave 1)**:
  - Retires the privileged-anchor / fixed-oracle asymmetry of `osb/3` for all future suites (`Wave 2` onward) via symmetric peer governance (`LINEAGE.toml` lineage independence, Zero-All static pre-freeze admission banning ALL simulator runs on candidate decks before freeze, equal all-engine self-convergence & cross-lineage peer consensus, per-deck interleaved all-engine VMs eliminating cross-VM anchor drift, Large split-phase `<= 8h/VM` cryptographic cross-VM merger `osb/v04_large_split.py`, and deterministic `v04-audit`/`v04-plan`/`v04-replay` CLI).
- **Wave 2 (Independent `SKY130 Large & Specialty v1`, running under `osb/4`)**: `manifest_large_sky130_v03.json` (`openram-1k-sram` 120 ns rescue [`start_s=20ns`, `MACRO_SCHEMATIC`, `109,850` MOS] + `sky130_ook_23k_rc` [`REAL_RC_PEX`, `23.4k` nodes], Table L + Table S).
- **Opt-In Container Image Cache (`v0.3 Wave 2` & `v0.4+` — strictly OFF and explicitly refused on frozen `sky130-core-v0.3`)**: Content-addressed local daemon & private S3 image cache keyed by `(schema_version, environment_id, engine_build_id, cpu_sig_sha256)` using pure `/proc/cpuinfo` signatures, tagless immutable `image_id` save/load with dual legacy `manifest.json` + Docker 25+ OCI `index.json` pre-load validation, daemon-scoped lock + kernel-auto-released active-image lease FDs (fail-closed prune refusal when Docker shared lock is unavailable), and domain-separated canonical HMAC-SHA256 S3 index signing (`osb/cache.py`, `python3 -m osb cache`).
- **Parallel non-blocking spikes**: `Xyce admsXml` vs unmodified `IHP` `psp103.va` (**verified NO**: `admsXml 2.3.7` + Xyce 7.10 official templates fatally reject Verilog-AMS `$mfactor`), `Ohmic .hdl` on IHP (**verified YES**: `1 s` clean transient on unmodified `sg13_lv_nmos`), and 4-lineage unmodified IHP SG13G2 Step-0 parity (`ngspice-47`, `Ohmic`, `ElectronSim v0.1.3`, `Zams v0.77.1`/`v0.78.0`).

### v0.4 — Equal-Simulator `osb/4`: IHP SG13G2 Core & SKY130 Large v1
- **Equal-Simulator `osb/4` Architecture**:
  - Retires the privileged-anchor / fixed-oracle asymmetry via symmetric peer governance (`LINEAGE.toml`, `1 independent solver_lineage = 1 vote`, `q <= 0.20` consensus agreement, Zero-All static pre-freeze admission via `python3 -m osb audit`, per-deck interleaved all-engine VMs, `calib v3` CPU-pinned `MADV_NOHUGEPAGE` DRAM stability probe [`cpu_compute_ns <= 5%` AND 16-pass `stream_triad_gbs <= 10%`], uniform High-Z Charge-Hold Canary, and byte-identical `python3 -m osb replay`).
  - **Clean SemVer Release Policy**: AWS VMs fetch exact 40-char commit SHAs (`--no-tags`); legacy pre-SemVer tags (`v0.1`–`v0.3`) are archived losslessly in [`results/INDEX.json`](results/INDEX.json) and only clean SemVer release tags (`v0.4.0`, `v0.5.0`, ...) are created once verified results are sealed with `CHECKSUMS.sha256`.
- **Frozen `v0.4.0` Suites (`10` real OpenPDK decks, uniform AWS `m8a.2xlarge`, `gcc-14`, `Rust 1.101.0`, `OpenVAF-Reloaded v24.0.2mob` OSDI 0.4)**:
  - **IHP SG13G2 Core (`suites/ihp-core-v0.4`)**: `8` org-disjoint Clean-DC RC-PEX/C-PEX decks across `4` independent solver lineages (`ngspice-47`, `ohmic` [native `.hdl`], `electronsim`, `zams`).
  - **SKY130 Large v1 (`suites/sky130-large-v0.4`)**: `2` real RC-PEX Large circuits (`sky-vga-core-12t-rc-pex` [38.5k nodes] + `sky-ook-rx-rc-pex` [23.4k nodes]) across `7` SKY130 engines (`ngspice-47`, `neospice`, `xyce`, `ohmic`, `sumac`, `sansho`, `zams`) using split-phase `<= 8h/VM` cryptographic merging (`osb merge-large`).
- **Disposition of Earlier `v0.4` Pre-Registration Draft Items (Transparent Record)**:
  - *Lexical `$` inline-comment normalization (`simulators/xyce/run`)*: **Implemented** and tested in `tests/test_suites.py` (with strict `0.0 S` global shunt preserved).
  - *IHP graduation criteria (`>= 4` org-disjoint real-PEX decks)*: **Superseded & strengthened** by `osb/4` symmetric `STRONG_CONSENSUS` (`>= 3` independent solver lineages, `q <= 0.20`) across `8` org-disjoint Clean-DC decks (`suites/ihp-core-v0.4`).
  - *`Arcadia-1/oa-gnss-lna`*: **Included in `ihp-core-v0.4`** as `ihp-oa-gnss-lna-rc-pex` (`REAL_RC_PEX`, 7 SiGe HBTs).
  - *`IHP sg13g2_sram 256x32` Large deck*: **Deferred to post-`v0.4` `IHP Large v1`** (paired with `iic-jku/TinyWhisper` under the 2-deck Large budget cap; explicitly using `2AMLogic/sg13g2-sram` `design/macro/macro.spice`).
  - *Universal `analog` Continuous Time-Weighted Triple Gate & `serdes-rx-5g` diagnostic track*: **Deferred** pending post-`v0.4` validation so `v0.4.0` ships cleanly on verified `osb/4` waveform gates without unvalidated metric changes.

### Post-`v0.4` Large Suites & Discovery Pipeline (Budget-Bounded: `<= 2` Large Decks / Campaign)
Under the current `osb/4` AWS planner, **2 Large decks per campaign** fit cleanly inside the `$38` planned / `$48` hard budget cap (`IHP Large` 2-deck estimate `~$21–$24`; `SKY130 Large` 2-deck estimate `~$29–$33`). All future candidates remain strictly subject to **Zero-All static admission** (`python3 -m osb audit`, zero simulator pre-runs before freeze; `negative_cap_count` disclosed alongside `negArea=0`), **Two-Layer OSI License verification**, and **native geometry scaling** (harness-injected `.options scale=1u` violates Zero-Edit and cross-engine portability; Step-0 verifies effective device `W/L` agreement across `>= 3` independent lineages):

- **Priority 1 — Independent `IHP Large v1` (zero new PDK onboarding cost)**:
  - **`iic-jku/TinyWhisper`** (`iqmod_top_pex.spice`, ~33.2k nodes / 595k caps, SHL-2.1 [Apache-2.0 elected], `CORE`, interconnect-RC dominant)
  - **`2AMLogic/sg13g2-sram`** (`design/macro/macro.spice`, ~17.7k nodes / 51.9k LV MOS, Apache-2.0, `CORE`, device-evaluation dominant — explicitly using `design/macro/macro.spice`, NOT `macro-lvs-extracted.spice`)
  - *`IHP Large v2` / backup watchlist* (pending `osb audit = CORE`, stimulus, and 3-lineage HBT Step-0): `simra-tech/IHP__SoC1816` (BiCMOS, 62.9k MOS + 308 SiGe HBT, Apache-2.0) and `IHP-GmbH/TO_Nov2024` (`FlowSpace_SRAMBitCellTest`, 78.5k MOS).
- **Priority 2 — `v0.5` Multi-Analysis Track (`.op` Hard Nonlinear DC + `.ac` + `.noise`) + Hardening**:
  - Re-stimulate existing verified real-PEX analog topologies (OTA, bandgap, LDO, LNA — zero new physical layouts) to benchmark hard nonlinear DC-OP homotopy, AC small-signal response (with FD Jacobian checks), and analog noise.
  - Optional clean additions (explicit scope amendment, `CORE`, `scaleT=0`, Apache-2.0): **`guru-gitrepo/TTSKY26a-analog-bgr`** (2.3k nodes, 34 MOS + 9 BJT, 3-pin BGR; `.op`/`.ac` PSRR/`.noise` gated on startup-ramp `.tran` operating point) and **`b-etz/sky130_be_ip__lsxo`** (3.5k nodes + Q≈31,000 32.768 kHz crystal PEX, strictly `.op` + narrowband `.ac` negative-resistance / resonance; startup `.tran` and unstable-OP `.noise` excluded).
  - Add 3 invalid-input control-twin sanity pairs (separating harness survival vs simulator health) and `fetch --check-urls` bit-rot archival.
- **Priority 3 — `SKY130 Large v2` (2-deck cap)**:
  - **Slot 1 (MOS-dominant)**: **`ucb-substrate/sram22_sky130_macros`** (`sram22_256x32m4w8.spice`, ~19.6k nodes / 99.1k MOS, BSD-3-Clause, new org; alternates: `VLSIDA/sky130_sram_2kbyte_1rw1r_32x512_8` [~210k MOS] and mixed-analog **`efabless/frigate_analog`** [44.3k MOS + 12 BJT / 13.5k nodes, `CORE`, `scaleT=0`, Apache-2.0 — gated on top-level TB, 575-subckt provenance, `negative_cap_count`, and Xyce diode parity])
  - **Slot 2 (RC-PEX-dominant, pre-timing selection after `negative_cap_count` audit + GPL fetch-only policy)**: **`lhrodovalho/sky130_rodovalho_ip__lpopamp`** (`lpopamp.rcc.spice`, 92.9k nodes / 145.3k R / 4.2k MOS, `CORE`, GPL-3.0, new org) vs **`algofoogle/ttsky25b-analog-vga-dacs`** (110.3k nodes / 137.1k R / 98.1k C / 18.9k MOS, `CORE`, Apache-2.0, 85 negative caps & cross-epoch org overlap)
  - *`SKY130 Core v2` & static audit backlog*: `iic-jku/tt03-tempsensor` (`CORE`, `scaleT=0`, Apache-2.0, ngspice+Xyce TBs), `guru-gitrepo/TTSKY26a-analog-bgr` (`CORE`, `scaleT=0`), `tjfreeborn1/tt-cpe-a07a05` (Apache-2.0, 97.8k R / 23.3k nodes), `luyanaa/adpll_gen` (3-PDK, pending upstream-committed netlist verification).
- **Ongoing Minor-Revision Discovery Meta-Catalogs** (subject to 1-deck-per-org cap and Zero-All static audit):
  - `wafer-space/wafer.space-bench`, `IHP-GmbH/Open-Silicon-MPW`, `das-dias/openiclib`, `Li-Yueting/SGAnalog`, `github.com/2AMLogic`

### v0.6 — Deterministic Open PVT Corners & Monte Carlo
- Real foundry signoff corners (`TT/FF/SS × -40/27/125°C × ±10% VDD`) — featuring `iic-jku/tt03-tempsensor` (temperature-corner flagship, `gmin`/`abstol` pinned) and `guru-gitrepo/TTSKY26a-analog-bgr` alongside verified analog decks — plus pre-frozen deterministic `mc_mm_switch=1` Monte Carlo via a shared external parameter generator injecting identical per-trial physical parameters into every engine (throughput `decks/hr`, all failed trials published; zero `drand` beacon).

### v0.7+ — RF Steady-State (`.hb`/`.pss`/Phase Noise) & 3rd PDK (`GF180MCU` / Next-Physics)
- Admit `.hb` / `.pss` / oscillator phase-noise once `>= 3` pure-OSS engines support them (including `b-etz/sky130_be_ip__lsxo` high-Q crystal PEX).
- **3rd PDK (`GF180MCU` — BSIM3v3, gated on `>= 3` independent-lineage unmodified Step-0 parity)**:
  - *Large (2-deck cap)*: `2AMLogic/gf180-sram` (`sram_256x32.spice`, ~54k MOS) + 1 RC-PEX winner from `ZeduloTech/Naxos` (`shrinking_tdc.pex.spice`, ~33k nodes) / `j542yu/ece298a-msk-modulator` (31.2k nodes, `CORE`, Apache-2.0) / `mattvenn/gf-433-fsk-radio` (27.5k nodes, `CORE`, Apache-2.0; reserve: `algofoogle/ttgf0p2-vga-ring-osc`, `CORE`).
  - *Core*: `jonahsaunders` bandgap + `mattvenn/gf-433-fsk-radio` RCX sub-blocks (alongside future open FinFET / BSIM-CMG when public OSI-licensed models mature).

### v1.0 — `TBD`
Declared only when multi-PDK, multi-analysis, and multi-oracle infrastructure reach natural long-term stability.
