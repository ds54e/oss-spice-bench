<!-- SPDX-License-Identifier: CC-BY-4.0 -->

# oss-spice-bench v0.2-r1 Canonical Results (`v02-r1-20270101`)

> Maintained by the Zams author with AI assistance. All scored results below are published verbatim as measured on AWS `c8a.2xlarge` (AMD EPYC Zen 5, 8 vCPU, 16 GiB RAM, `MemoryMax=12G`, `SwapTotal=0`), regardless of outcome (passes, crashes, accuracy failures, timeouts, and Step-0 quarantines). The final appendix reports an explicitly segregated, unscored local same-tag A/B check.

## Minor Refresh Scope & 6/6 All-Native ISA Parity

`results-v0.2-r1` (`manifest-freeze-v0.2.2`) is the final `v0.2`-era refresh on the identical `c8a.2xlarge` / `ngspice-47` anchor epoch (`ref_basis_sha256 = 02a7d6449ae8a8a79ebc5480c86a25944be6fffe86cb47d81ef61bd18883baa5`). A symmetric upstream check across all six engines found new public commits only for **`Zams`** (`v0.70.0` -> `v0.75.0`) and **`Ohmic`** (`v0.2.0+96` -> `0.3.0`); the remaining three contestant Pair VMs (`Xyce 7.10.0`, `Sumac v0.1.1`, `Sansho v0.1.0`) and the canonical reference checkpoint (`v02-ref-01/ref_state.json.gz`) are reused verbatim with bit-identical `ref_basis_sha256`.

All **6/6 engines** are now compiled from immutable pinned open-source code with native Zen 5 ISA flags (`-march=native` / `-C target-cpu=native` / `--march native`):

| Engine | Version / Pinned Ref | License | Refresh Status | Build Origin | Target ISA / Compiler |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **`ngspice-47`** *(anchor)* | `47` (tarball `894e6496...`) | `BSD-3-Clause` / `ECL-2.0` / `LGPL-2.1+` | Reused (`v0.2`) | Pinned source | `native` (`gcc-13`, `-O3 -g0 -march=native`) |
| **`Xyce`** | `7.10.0` (`Trilinos` + `OpenMPI` + `Zoltan`) | `GPL-3.0-only` | Reused (`v0.2.1`) | Pinned source | `native` (`gcc-14.2.0`, `-O3 -g0 -march=native`) |
| **`Sumac`** | `v0.1.1` (`6195b1ab...`) | `MPL-2.0` | Reused (`v0.2.1`) | Pinned source | `native` (`rustc 1.101.0`, `-C target-cpu=native`) |
| **`Ohmic`** | **`0.3.0`** (`f6d1496e...`) | `MIT OR Apache-2.0` | **Refreshed (`v0.2.2`)** | Pinned source | `native` (`rustc 1.101.0`, `-C target-cpu=native`) |
| **`Zams`** | **`v0.75.0`** (`659f8fa2...`) + `bsim4_ecl.osdi` | `Apache-2.0` / `ECL-2.0` | **Refreshed (`v0.2.2`)** | **Pinned source + source OSDI** | **`native`** (`rustc 1.101.0 -C target-cpu=native` + `--march native -fno-fast-math -ffp-contract=off` OSDI) |
| **`Sansho`** | `v0.1.0` (`6a93cece...`) | `MIT OR Apache-2.0` | Reused (`v0.2.1`) | Pinned source | `native` (`rustc 1.101.0`, `-C target-cpu=native`) |

> [!NOTE]
> **Attribution Disclosure (`Zams v0.2 -> v0.2-r1`)**: `Zams`'s improvement from `v0.2` (`1/3 KNOWN Core`, `0.17×` on `jku-cdac-12b-pex`) to `v0.2-r1` (`2/3 KNOWN Core`, `0.479×` Geomean: `0.50×` on `jku-cdac-12b-pex` and `0.46×` on `tt09-tdc-rc-pex`) reflects **three combined changes**: (1) upstream `v0.70.0 -> v0.75.0` solver, UIC Markowitz fast-path, and `.model` parser improvements, (2) escaping `DEFAULT_FALLBACK` to official `--preset vx`, and (3) moving from portable `x86-64-v2` CLI / `x86-64-v3` OSDI to an All-Native Zen 5 source build. These factors are not separable from the AWS scoreboard alone; see the segregated local A/B appendix below for same-tag portable-vs-native isolation.

## Pre-`r1` Verification Gates (4/4 Passed Prior to AWS Launch)

1. **`1T == 4T == 8T` 0-ULP Determinism (`Zams v0.75.0` All-Native)**: Verified bit-identical (`max_ulp == 0`) across `1T`, `4T`, and `8T` on both `jku-cdac-12b-pex:ax` (`6,265` waveform points) and `tt09-tdc-rc-pex:vx` (`33,718` waveform points).
2. **High-Z Charge-Hold Canary (`1 pF @ 1.8 V, 1 ms, droop <= 3 mV`)**: `4/4` K=4 slots PASS on both `Zams v0.75.0` All-Native (`default`, `ax`, `mx`, `vx`) and `Ohmic 0.3.0` (`default`, `reltol-1e-4`, `reltol-1e-5`, `gear-1e-4`).
3. **SKY130A Step-0 Parity**: `Zams v0.75.0` All-Native completed `24/24` benches (`0` MOS / `0` Core passive failures; `res_generic_po` faithfully evaluated `dw=28n`, quarantining `jku-adc-bridge` only); `Ohmic 0.3.0` completed `22/24` (`0` Core passive failures; `res_generic_po` only).
4. **Clean Build Memory Gate (`<= 14 GiB`, `0 swap`)**: Two consecutive `--no-cache` clean builds of `Zams v0.75.0` All-Native (`RUST_VERSION=1.101.0`, `CARGO_BUILD_JOBS=4`, `CARGO_PROFILE_RELEASE_DEBUG=0`) peaked at **`4.85 GiB` RSS** (`5,085,160 KiB` / `5,085,404 KiB`, `Swaps: 0`); on AWS `c8a.2xlarge`, `osb-zams:latest` compiled cleanly in `7m 22s` and `osb-ohmic:latest` in `2m 40s`.

## Provenance

- **Freeze tag / commit**: `manifest-freeze-v0.2.2` (`056974d5f742ad89228cbe39c43259a5921f8f13`, `manifest_sha256 = 19df5c599a2be13ed25966763ad7ae8cf109aa9cb1dc9fd3073793b3fbac86de`)
- **Reused Pair VMs (`v0.2.1`)**: `v02-pair-xyce-02`, `v02-pair-sumac`, `v02-pair-sansho` (`manifest-freeze-v0.2.1`, `manifest_sha256 = c47d003a3e08be88c1a1ade4fc02fa379ed61cfe2c27b043356c9a4bed8081c3`)
- **Shared Reference Checkpoint (`v02-ref-01`)**: Identical `ref_basis_sha256` (`02a7d6449ae8a8a79ebc5480c86a25944be6fffe86cb47d81ef61bd18883baa5`) across all 6 VMs; `ref_state.json.gz` SHA-256 verified unchanged before and after all runs (`7210b3b407a4a1f0d120ae6eff324ab4f270b27ff28bd000d9a02d1f55c1a1f8`, excluded from Git).
- **AWS environment & budget**: `c8a.2xlarge` (`ap-northeast-1`, AMI `ami-07fdaa95eb85dd108`, `MemoryMax=12G`, `SwapTotal=0`). Incremental `r1` ledger reserved total: **`708 cents` (`$7.08 <= $15.00` cap)** across 2 refreshed Pair VMs (plus `$26.16` original `v0.2` base campaign); post-campaign `--check-leftovers` verified `[]`.
- **Merged report & raw observations**: [report.md](v02-r1-20270101/report.md) *(unmodified deterministic output of `v02_runner.merge_v02_run_dirs(..., allow_manifest_refresh=True)`: parenthetical labels in `report.md` Table 1 are container adapter version tags rather than upstream simulator versions; `report.md` Page 2 "Unranked KNOWN Per-Deck Best Setting Diagnostic" reflects local `KNOWN` K=4 timings from `local_known_selection.json`, not AWS `c8a.2xlarge` Stage-2 timings)*, [merged_state.json](v02-r1-20270101/merged_state.json), [ledger_r1.json](v02-r1-20270101/ledger_r1.json), and **198 Pair-VM + 9 Reference-VM** `bench.result/2` JSON rows across the 6 VM subdirectories below:

| VM Directory | Role / Contestant | Manifest Tag | EC2 Instance ID | Boot ID (prefix) | Rows | `slots_sha256` (prefix) | Contestant Image Digest (prefix) |
| :--- | :--- | :---: | :--- | :--- | :---: | :--- | :--- |
| [v02-ref-01/](v02-r1-20270101/v02-ref-01/) | Reference (`ngspice-47`) | `v0.2` | `i-0958cdfeedf4018df` | `6716b75f-40c` | 9 | — | `osb-ngspice-47` (`ref_basis=02a7d6449ae8...`) |
| [v02-pair-xyce-02/](v02-r1-20270101/v02-pair-xyce-02/) | Pair (`xyce`) | `v0.2.1` | `i-01d88296095532440` | `73654cae-a61` | 52 | `3b7a49e0e389c2c2` | `sha256:b89303be40cb...` |
| [v02-pair-sumac/](v02-r1-20270101/v02-pair-sumac/) | Pair (`sumac`) | `v0.2.1` | `i-0760bc8068f17dc27` | `341dc044-e92` | 51 | `4a5442f2b4ffc006` | `sha256:46a9a669450f...` |
| [v02-r1-pair-ohmic/](v02-r1-20270101/v02-r1-pair-ohmic/) | Pair (`ohmic` **refreshed**) | **`v0.2.2`** | `i-0ef449afbe8d0c755` | `e07bb04c-17a` | 43 | `d9c717c5a1bacf86` | `sha256:6598097d6f73...` |
| [v02-r1-pair-zams/](v02-r1-20270101/v02-r1-pair-zams/) | Pair (`zams` **refreshed**) | **`v0.2.2`** | `i-007cbe42575aa3494` | `25eaad76-11c` | 34 | `1c8b6bff2f351ec8` | `sha256:7064fb077e5d...` |
| [v02-pair-sansho/](v02-r1-20270101/v02-pair-sansho/) | Pair (`sansho`) | `v0.2.1` | `i-0c08c97ec27a2f1f0` | `d2a0ef51-043` | 18 | `9ec474ca581bdf5e` | `sha256:d5bb4b5d2867...` |

## Page 1 — Table 1: Core Leaderboard (`ngspice-47 8T klu-1e-4` = `1.00×`, All-Native 6/6)

| Engine | Adopted Slot & CLI | Approx & `max_dt/TMAX` | Parallelism & Util | Peak RSS | Core Default Gate | UNSEEN Core (Cov / Geomean) | KNOWN Core (Cov / Geomean) | Accuracy (% of Gate, Med / Worst) |
| :--- | :--- | :--- | :--- | :---: | :---: | :--- | :--- | :--- |
| **`sumac`** (`v0.1.1`) | `gear-1e-4` (`--setting gear-1e-4`) | none (1.00×) | 8T / 7.39c | 189 MiB | `4/5` PASS | `1/2` (`1/2` paired, N/A (<2; see matrix)) | `3/3` (`3/3` paired, **2.553×**) | med 12.7% / max 26.2% |
| **`xyce`** (`7.10.0`) | `reltol-1e-4-np1` (`--setting reltol-1e-4-np1`) | none (1.00×) | 1 MPI / 0.99c `LOW_UTIL` | 656 MiB | `3/5` PASS | `1/2` (`1/2` paired, N/A (<2; see matrix)) | `3/3` (`3/3` paired, **0.292×**) | med 20.1% / max 84.1% |
| **`ohmic`** (`0.3.0`) | `gear-1e-4` (`--setting gear-1e-4`) | none (1.00×) | 8T / 1.19c | 884 MiB | `0/5` PASS | `1/2` (`1/2` paired, N/A (<2; see matrix)) | `2/3` (`2/3` paired, **0.916×**) | med 33.5% / max 35.5% |
| **`zams`** (`v0.75.0`) | **`vx`** (`--setting vx`) | none (1.00×) | 8T / 2.45c | 1097 MiB | **`2/5` PASS** | `0/2` (`0/2` paired, N/A (<2; see matrix)) | **`2/3`** (`2/3` paired, **0.479×**) | med 17.0% / max 25.2% |
| **`sansho`** (`v0.1.0`) | `default (DEFAULT_FALLBACK)` (`--setting default`) | none (1.00×) | 8T / 1.41c | 8868 MiB | `1/5` PASS | `0/2` (`0/2` paired, N/A (<2; see matrix)) | `1/3` (`1/3` paired, N/A (<2; see matrix)) | med 30.8% / max 30.8% |

*Aggregate Geomean speedups across different PASS sets are non-comparable and serve as reference only; Coverage (`UNSEEN Core` -> `KNOWN Core`) is the primary sort key.*

## Page 1 — Table 2: Per-Deck Core Status & Speedup Matrix

| Deck | Cohort | Dual-Oracle | `sumac` | `xyce` | `ohmic` | `zams` | `sansho` |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| `analog-compute-rc-pex` | `UNSEEN` | `SINGLE_ORACLE_NGSPICE` | WRONG | CRASH | CRASH | CRASH (`exit 3`) | QUARANTINED_STEP0 |
| `automx-cim-rc-pex` | `UNSEEN` | `SINGLE_ORACLE_NGSPICE` *(SMOKE `5.67 s`)* | N/A | N/A | N/A | N/A | N/A |
| `fdda-cmfb-rc-pex` | `UNSEEN` | `SINGLE_ORACLE_NGSPICE` *(SMOKE `4.57 s`)* | N/A | N/A | N/A | N/A | N/A |
| `tt06-555-timer-rc-pex` | `UNSEEN` | `DUAL_ORACLE_VERIFIED` | **PASS (1.76×)** | PASS (0.58×) | **PASS (1.24×)** | CRASH (`exit 4`) | QUARANTINED_STEP0 |
| `jku-cdac-12b-pex` | `KNOWN` | `DUAL_ORACLE_VERIFIED` | **PASS (6.98×)** | PASS (0.18×) | **PASS (1.19×)** | **PASS (0.50×)** | QUARANTINED_STEP0 |
| `og-ldo-c-pex` | `KNOWN` | `DUAL_ORACLE_VERIFIED` | **PASS (5.46×)** | PASS (0.69×) | CRASH (`exit 1`) | CRASH (`exit 4`) | QUARANTINED_STEP0 |
| `tt09-tdc-rc-pex` | `KNOWN` | `DUAL_ORACLE_VERIFIED` | PASS (0.44×) | PASS (0.20×) | PASS (0.71×) | **PASS (0.46×)** | PASS (0.84×) |

## Page 1 — Table 3: Stress & Compatibility Track (Decoupled from Core Geomean)

| Deck | Category | `sumac` | `xyce` | `ohmic` | `zams` | `sansho` |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: |
| `jku-adc-bridge` | `COMPAT` | QUARANTINED_STEP0 | TIMEOUT (`892 s`) | QUARANTINED_STEP0 | QUARANTINED_STEP0 | QUARANTINED_STEP0 |
| `openram-1k-sram` | `STRESS` | N/A (`DISPUTED_REF`) | N/A (`DISPUTED_REF`) | N/A (`DISPUTED_REF`) | N/A (`DISPUTED_REF`) | N/A (`DISPUTED_REF`) |

## Cross-VM Anchor Host Spread (`ngspice-47 8T klu-1e-4`)

| Deck | Spread Across Paired VMs | Paired VMs (`N`) | Status |
| :--- | :---: | :---: | :---: |
| `jku-cdac-12b-pex` | `1.14%` | `4` (`xyce`, `sumac`, `ohmic`, `zams`) | `OK` |
| `og-ldo-c-pex` | `0.11%` | `2` (`xyce`, `sumac`) | `OK` |
| `tt06-555-timer-rc-pex` | `1.09%` | `3` (`xyce`, `sumac`, `ohmic`) | `OK` |
| `tt09-tdc-rc-pex` | `1.47%` | `5` (`xyce`, `sumac`, `ohmic`, `zams`, `sansho`) | `OK` |

## Key Delta Findings (`v0.2` -> `v0.2-r1`)

1. **`Zams v0.75.0` All-Native (`vx`)**: Escaped `DEFAULT_FALLBACK` to `QUALIFIED` (`KNOWN Core` **`2/3` PASS**, **`0.479×`** Geomean vs `1/3` in `v0.2`; Core Default Gate improved `1/5 -> 2/5` PASS). On `jku-cdac-12b-pex`, Stage-2 median wall dropped from `397.2 s` (`0.17×`) to **`134.66 s` (`0.50×`)**; on `tt09-tdc-rc-pex`, Zams newly passed in **`149.45 s` (`0.46×`)**, faster than `Xyce` (`0.20×`) and `Sumac` (`0.44×`) on this heavy RC-PEX circuit, with tight accuracy (med `17.0%` / max `25.2%` of gate, `2.45c` util, `1,097 MiB` Peak RSS). Remaining failures are transparent: `og-ldo-c-pex` (`exit 4`, `18.6 s` — unused floating pin `xldo.ui_in[2]` singular DC), `tt06-555-timer-rc-pex` (`exit 4`, `0.20 s`), and `analog-compute-rc-pex` (`exit 3`, `0.72 s`).
2. **`Ohmic 0.3.0` (`f6d1496e`, `gear-1e-4`)**: Stable performance and coverage across all 5 active Core decks (`3/5` PASS: `tt06-555-timer-rc-pex` `1.24×` [`10.33 s`], `jku-cdac-12b-pex` `1.19×` [`56.91 s`], `tt09-tdc-rc-pex` `0.71×` [`96.98 s`]; `KNOWN Core` `0.916×` vs `0.923×` in `v0.2`, `1.19c` util, `884 MiB` Peak RSS, med `33.5%` / max `35.5%`). Still crashes (`exit 1`) on `og-ldo-c-pex` and `analog-compute-rc-pex`, and fails `default` gate (`0/5`).
3. **Unchanged Engines (`Sumac v0.1.1`, `Xyce 7.10.0`, `Sansho v0.1.0`)**: Reused verbatim from `manifest-freeze-v0.2.1` on the same `ref_basis_sha256`; all 4 cross-VM anchor spreads remained tight (`0.11%–1.47%` `OK`).

## Appendix — Unscored Local Same-Tag Portable-vs-Native A/B (`Zams v0.75.0`)

> [!NOTE]
> Measured on a non-AWS local AMD EPYC worker (non-AVX-512) strictly to isolate portable vs native ISA impact on the identical `Zams v0.75.0` (`659f8fa2...`) tag. **Unscored and non-comparable with AWS Zen 5 `c8a.2xlarge` timings** (`jku-cdac-12b-pex` All-Native timing experienced brief host contention during concurrent build checks; accuracy matched to 16 significant digits).

| Deck & Slot (`Zams v0.75.0`) | Portable Release Binary (`x86-64-v2` CLI + `v3` OSDI) | All-Native Source (`-C target-cpu=native` + `--march native` OSDI) | Accuracy (`max_pct_of_gate`, Portable vs Native) |
| :--- | :---: | :---: | :---: |
| `jku-cdac-12b-pex` (`vx`) | `389.68 s` (`PASS`) | `425.17 s` (`PASS`) | `25.243289059182892%` == `25.243289059182892%` |
| `tt09-tdc-rc-pex` (`vx`) | `632.92 s` (`PASS`) | `584.15 s` (`PASS`, `1.08×`) | `1.7458449557550209%` == `1.7458449557550209%` |

## Next Milestone: `v0.3` Clean-Slate All-Open Architecture

`results-v0.2-r1` closes the `v0.2` era. Next work moves directly to **`v0.3`** per [ROADMAP.md](../../ROADMAP.md): uniform `m8a.2xlarge` (`24 GiB` cgroup) + `gcc-14` + pinned Rust, clean-slate `osb/3` core with `osb diff` & mandatory `osb replay` CI gate, 100% open pre-vetted SKY130 Core (8 decks, Zero-Zams Two-Phase Admission), Option 1 `RECOMMENDED` + `DEFAULT` profiles, Multi-Oracle + 4-View Dolan–Moré / Pairwise / Accuracy Margin scoring, formal `neospice v0.3.0` (`MIT`) adapter, and decoupled SKY130 `Large & Specialty v1`.
