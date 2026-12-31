<!-- SPDX-License-Identifier: CC-BY-4.0 -->

# oss-spice-bench v0.2 Canonical Results (`v02-prod-20261231`)

> Maintained by the Zams author with AI assistance. All results below are published verbatim as measured on AWS `c8a.2xlarge` (AMD EPYC Zen 5, 8 vCPU, 16 GiB RAM, `MemoryMax=12G`, `SwapTotal=0`), regardless of outcome (passes, crashes, accuracy failures, timeouts, and Step-0 quarantines).

## Build & ISA Parity Disclosure

> [!WARNING]
> In `v0.2` (`manifest-freeze-v0.2.1`), `Zams v0.70.0` was evaluated using its portable GitHub Releases binary (`x86-64-v2` baseline) and default `bsim4_ecl.osdi` build (`-O2 -march=x86-64-v3`, AVX2-only), whereas the other five engines were compiled from pinned source with native Zen 5 flags (`-march=native` / `-C target-cpu=native`). These results are an exact, valid record of `manifest-freeze-v0.2.1` but do **not** establish ISA-normalized performance rankings. Uniform All-Native source builds across all engines are scheduled for the immediate `results-v0.2-r1` refresh.

| Engine | Version / Pinned Ref | License | Build Origin | Target ISA / Compiler | Notes |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **`ngspice-47`** *(anchor)* | `47` (tarball SHA-256 `894e6496...`) | `BSD-3-Clause` / `ECL-2.0` / `LGPL-2.1+` | Pinned source | `native` (`gcc-13`, `-O3 -g0 -march=native`) | KLU + OpenMP (`klu-1e-4` anchor) |
| **`Xyce`** | `7.10.0` (`Trilinos` + `OpenMPI` + `Zoltan`) | `GPL-3.0-only` | Pinned source | `native` (`gcc-14.2.0`, `-O3 -g0 -march=native`) | `gcc-14` used to resolve a reproducible `gcc-13` Zen 5 AVX-512 ICE in Kokkos (`manifest-freeze-v0.2.1`) |
| **`Sumac`** | `v0.1.1` (`6195b1ab...`) | `MPL-2.0` | Pinned source | `native` (`rustc 1.101.0`, `-C target-cpu=native`) | Native Rust BSIM4 + multi-threaded solver |
| **`Ohmic`** | `v0.2.0+96` (`ca8567ad...`) | `MIT OR Apache-2.0` | Pinned source | `native` (`rustc 1.101.0`, `-C target-cpu=native`) | `-d ngspice-hs` SKY130 dialect |
| **`Sansho`** | `v0.1.0` (`6a93cece...`) | `MIT OR Apache-2.0` | Pinned source | `native` (`rustc 1.101.0`, `-C target-cpu=native`) | Clean-room Rust BSIM4 4.8.2 |
| **`Zams`** | `v0.70.0` (`a0d0561e...`) + `bsim4_ecl.osdi` (`c91780dc...`) | `Apache-2.0` / `ECL-2.0` | Release binary + source OSDI | `x86-64-v2` CLI + `x86-64-v3` (`-O2 -fno-fast-math -ffp-contract=off`, AVX2-only) OSDI | Portable CI binary; `v0.73–v0.75` parser/UIC/convergence fixes and All-Native source build land in `results-v0.2-r1` |

## Scope & Methodology Disclosures

- **Single-Node 8-vCPU Medium-PEX Scope**: `v0.2` Core evaluates single-node 8-vCPU (`c8a.2xlarge`, `MemoryMax=12G`) medium-scale SKY130 real-PEX circuits (`10–600 s` on `ngspice-47 8T`). Parallel distributed/iterative solvers such as `Xyce 7.10` switch from KLU (`< 10,000` unknowns) to AztecOO (`>= 10,000` unknowns); on medium Core decks, `Xyce`'s local K=4 selection chose `reltol-1e-4-np1` (1 MPI rank, `0.99c`). Large-scale (`>= 10k` unknowns / `>= 15k` MOS) and `1/4/8` strong-scaling workloads move to the decoupled `m8a.2xlarge` Large & Specialty track in `v0.3`.
- **UNSEEN Cohort `SMOKE` Attrition**: Of four pre-freeze `UNSEEN Core` candidates, two (`fdda-cmfb-rc-pex` at `4.57 s` and `automx-cim-rc-pex` at `5.67 s` on `ngspice-47 8T`) finished below the `10 s` `TIMED_CORE` floor on AWS Zen 5 and were classified `SMOKE` (excluded from Stage-2 timing without post-hoc substitution), leaving **two** active `UNSEEN Core` decks (`tt06-555-timer-rc-pex` [`DUAL_ORACLE_VERIFIED`] and `analog-compute-rc-pex` [`SINGLE_ORACLE_NGSPICE`]). Consequently, no contestant reached the `>= 2` paired-PASS threshold for an aggregate `UNSEEN Core` Geomean (`N/A (<2; see matrix)`).
- **Non-Comparability Across Unequal PASS Sets**: Aggregate Geomeans across different PASS sets are non-comparable and serve as reference only. Coverage (`UNSEEN Core` -> `KNOWN Core`) is the primary sort key; see Table 2 for exact per-deck direct paired `ngspice-47 / contestant` ratios.
- **`openram-1k-sram` (`STRESS`)**: Marked `DISPUTED_REF` during Stage-0 (`v02-ref-01`) due to `ref-a` vs `ref-b` supply-charge (`i(vdd)`) divergence during the `[0, 20 ns]` startup transient (digital output `v(dout0_0)` agreed to `0.655 ps`). Planned for rescue with `start_s = 20 ns` (subject to G1–G6 Dual-Oracle verification) in the `v0.3` Large track.

## Provenance

- **Freeze tag / commit**: `manifest-freeze-v0.2.1` (`4fb95db96e59147a8ca0cb92b9d305d5a825793b`)
- **Manifest SHA-256 (`v0.2.1`)**: `c47d003a3e08be88c1a1ade4fc02fa379ed61cfe2c27b043356c9a4bed8081c3`
- **Reference checkpoint reuse (`v02-ref-01`)**: Built under `manifest-freeze-v0.2` (`7fde702eab4ed7f75409341c86717306d0bd0227`, manifest SHA-256 `15494cac2f6f5b2c22f8ddb739edfe52a3ed8026144670f10d48f91bd8340652`) with identical `ref_basis_sha256` (`02a7d6449ae8a8a79ebc5480c86a25944be6fffe86cb47d81ef61bd18883baa5`) and unmodified `simulators/ngspice-47/Dockerfile`. `ref_state.json.gz` SHA-256 verified unchanged before and after all 5 Pair VMs: `7210b3b407a4a1f0d120ae6eff324ab4f270b27ff28bd000d9a02d1f55c1a1f8` (compressed waveform blob excluded from Git).
- **AWS environment**: `c8a.2xlarge` (`ap-northeast-1`, AMI `ami-07fdaa95eb85dd108`, `MemoryMax=12G`, `SwapTotal=0`). Campaign ledger reserved total: `2,616 cents` (`$26.16 <= $32.00` campaign cap, including initial `v02-pair-xyce` `gcc-13` ICE attempt); post-campaign `--check-leftovers` verified `[]`.
- **Merged report & raw observations**: [report.md](v02-prod-20261231/report.md) *(unmodified deterministic output of `v02_runner.merge_v02_run_dirs`: parenthetical labels in `report.md` Table 1 are container adapter version tags rather than upstream simulator versions; post-freeze tight-tolerance `Xyce` ran on the 2 active `UNSEEN Core` decks; `report.md` Page 2 "Unranked KNOWN Per-Deck Best Setting Diagnostic" reflects pre-freeze local timings from `local_known_selection.json`, not AWS `c8a.2xlarge` Stage-2 timings; see Build & ISA Parity Disclosure above before interpreting speed ratios)*, [merged_state.json](v02-prod-20261231/merged_state.json), [ledger.json](v02-prod-20261231/ledger.json), and 183 Pair-VM + 9 Reference-VM `bench.result/2` JSON rows across the 6 VM subdirectories below:

| VM Directory | Role / Contestant | EC2 Instance ID | Boot ID (prefix) | Rows | `slots_sha256` (prefix) | Contestant Image Digest (prefix) |
| :--- | :--- | :--- | :--- | :---: | :--- | :--- |
| [v02-ref-01/](v02-prod-20261231/v02-ref-01/) | Reference (`ngspice-47`) | `i-0958cdfeedf4018df` | `6716b75f-40c` | 9 | — | `osb-ngspice-47` (`ref_basis=02a7d6449ae8...`) |
| [v02-pair-xyce-02/](v02-prod-20261231/v02-pair-xyce-02/) | Pair (`xyce`) | `i-01d88296095532440` | `73654cae-a61` | 52 | `3b7a49e0e389c2c2` | `sha256:b89303be40cb...` |
| [v02-pair-sumac/](v02-prod-20261231/v02-pair-sumac/) | Pair (`sumac`) | `i-0760bc8068f17dc27` | `341dc044-e92` | 51 | `4a5442f2b4ffc006` | `sha256:46a9a669450f...` |
| [v02-pair-ohmic/](v02-prod-20261231/v02-pair-ohmic/) | Pair (`ohmic`) | `i-040daa78b5133aa01` | `eaf6b80f-cd6` | 43 | `d9c717c5a1bacf86` | `sha256:62e994a1bde3...` |
| [v02-pair-zams/](v02-prod-20261231/v02-pair-zams/) | Pair (`zams`) | `i-036406ee774c805b8` | `39e1f73e-d0e` | 19 | `b85bd87fc5b05c6f` | `sha256:378b9fdc1203...` |
| [v02-pair-sansho/](v02-prod-20261231/v02-pair-sansho/) | Pair (`sansho`) | `i-0c08c97ec27a2f1f0` | `d2a0ef51-043` | 18 | `9ec474ca581bdf5e` | `sha256:d5bb4b5d2867...` |

## Page 1 — Table 1: Core Leaderboard (`ngspice-47 8T klu-1e-4` = `1.00×`)

| Engine | Adopted Slot & CLI | Approx & `max_dt/TMAX` | Parallelism & Util | Peak RSS | Core Default Gate | UNSEEN Core (Cov / Geomean) | KNOWN Core (Cov / Geomean) | Accuracy (% of Gate, Med / Worst) |
| :--- | :--- | :--- | :--- | :---: | :---: | :--- | :--- | :--- |
| **`sumac`** (`v0.1.1`) | `gear-1e-4` (`--setting gear-1e-4`) | none (1.00×) | 8T / 7.39c | 189 MiB | `4/5` PASS | `1/2` (`1/2` paired, N/A (<2; see matrix)) | `3/3` (`3/3` paired, **2.553×**) | med 12.7% / max 26.2% |
| **`xyce`** (`7.10.0`) | `reltol-1e-4-np1` (`--setting reltol-1e-4-np1`) | none (1.00×) | 1 MPI / 0.99c `LOW_UTIL` | 656 MiB | `3/5` PASS | `1/2` (`1/2` paired, N/A (<2; see matrix)) | `3/3` (`3/3` paired, **0.292×**) | med 20.1% / max 84.1% |
| **`ohmic`** (`v0.2.0+96`) | `gear-1e-4` (`--setting gear-1e-4`) | none (1.00×) | 8T / 1.14c | 884 MiB | `0/5` PASS | `1/2` (`1/2` paired, N/A (<2; see matrix)) | `2/3` (`2/3` paired, **0.923×**) | med 33.5% / max 35.5% |
| **`sansho`** (`v0.1.0`) | `default (DEFAULT_FALLBACK)` (`--setting default`) | none (1.00×) | 8T / 1.41c | 8868 MiB | `1/5` PASS | `0/2` (`0/2` paired, N/A (<2; see matrix)) | `1/3` (`1/3` paired, N/A (<2; see matrix)) | med 30.8% / max 30.8% |
| **`zams`** (`v0.70.0`) | `default (DEFAULT_FALLBACK)` (`--setting default`) | none (1.00×) | 8T / 1.98c | 700 MiB | `1/5` PASS | `0/2` (`0/2` paired, N/A (<2; see matrix)) | `1/3` (`1/3` paired, N/A (<2; see matrix)) | med 27.3% / max 27.3% |

## Page 1 — Table 2: Per-Deck Core Status & Speedup Matrix

| Deck | Cohort | Dual-Oracle | `sumac` | `xyce` | `ohmic` | `sansho` | `zams` |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| `analog-compute-rc-pex` | `UNSEEN` | `SINGLE_ORACLE_NGSPICE` | WRONG | CRASH | CRASH | QUARANTINED_STEP0 | CRASH |
| `automx-cim-rc-pex` | `UNSEEN` | `SINGLE_ORACLE_NGSPICE` *(SMOKE `5.67 s`)* | N/A | N/A | N/A | N/A | N/A |
| `fdda-cmfb-rc-pex` | `UNSEEN` | `SINGLE_ORACLE_NGSPICE` *(SMOKE `4.57 s`)* | N/A | N/A | N/A | N/A | N/A |
| `tt06-555-timer-rc-pex` | `UNSEEN` | `DUAL_ORACLE_VERIFIED` | **PASS (1.76×)** | PASS (0.58×) | **PASS (1.23×)** | QUARANTINED_STEP0 | CRASH |
| `jku-cdac-12b-pex` | `KNOWN` | `DUAL_ORACLE_VERIFIED` | **PASS (6.98×)** | PASS (0.18×) | **PASS (1.19×)** | QUARANTINED_STEP0 | PASS (0.17×) |
| `og-ldo-c-pex` | `KNOWN` | `DUAL_ORACLE_VERIFIED` | **PASS (5.46×)** | PASS (0.69×) | CRASH | QUARANTINED_STEP0 | CRASH |
| `tt09-tdc-rc-pex` | `KNOWN` | `DUAL_ORACLE_VERIFIED` | PASS (0.44×) | PASS (0.20×) | PASS (0.72×) | PASS (0.84×) | CRASH |

## Page 1 — Table 3: Stress & Compatibility Track (Decoupled from Core Geomean)

| Deck | Category | `sumac` | `xyce` | `ohmic` | `sansho` | `zams` |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: |
| `jku-adc-bridge` | `COMPAT` | QUARANTINED_STEP0 | TIMEOUT (`892 s`) | QUARANTINED_STEP0 | QUARANTINED_STEP0 | QUARANTINED_STEP0 |
| `openram-1k-sram` | `STRESS` | N/A (`DISPUTED_REF`) | N/A (`DISPUTED_REF`) | N/A (`DISPUTED_REF`) | N/A (`DISPUTED_REF`) | N/A (`DISPUTED_REF`) |

## Cross-VM Anchor Host Spread (`ngspice-47 8T klu-1e-4`)

| Deck | Spread Across Paired VMs | Paired VMs (`N`) | Status |
| :--- | :---: | :---: | :---: |
| `jku-cdac-12b-pex` | `2.10%` | `4` (`xyce`, `sumac`, `ohmic`, `zams`) | `OK` |
| `og-ldo-c-pex` | `0.11%` | `2` (`xyce`, `sumac`) | `OK` |
| `tt06-555-timer-rc-pex` | `1.07%` | `3` (`xyce`, `sumac`, `ohmic`) | `OK` |
| `tt09-tdc-rc-pex` | `0.92%` | `4` (`xyce`, `sumac`, `ohmic`, `sansho`) | `OK` |

## Key Findings (Honest Summary)

1. **`Sumac v0.1.1` (`gear-1e-4`)** achieved `4/5` active Core PASS (`2.553×` `KNOWN Core` Geomean with `6.98×` on `jku-cdac-12b-pex`, `5.46×` on `og-ldo-c-pex`, `1.76×` on `UNSEEN` `tt06-555-timer-rc-pex`, `7.39c` median CPU utilization, `189 MiB` Peak RSS, and median `12.7%` / max `26.2%` of gate across its 4 passing Core decks), while slowing to `0.44×` on heavy RC-PEX (`tt09-tdc-rc-pex`) and scoring `WRONG` (`v(vout)` RMSE) on `analog-compute-rc-pex`.
2. **`Xyce 7.10.0` (`reltol-1e-4-np1`)** tied for highest Core coverage (`4/5` PASS) and confirmed `tt06-555-timer-rc-pex` as `DUAL_ORACLE_VERIFIED` under tight tolerance (`reltol=3e-5, tmax/2`), while running single-rank (`0.18×–0.69×`, `0.292×` `KNOWN Core` Geomean) and exiting `1` on `analog-compute-rc-pex` (`1.34 s`) and timing out on `jku-adc-bridge` (`892 s`).
3. **`Ohmic v0.2.0+96` (`gear-1e-4`)** passed `3/5` active Core decks (`1.19×` on `jku-cdac-12b-pex`, `1.23×` on `tt06-555-timer-rc-pex`, `0.72×` on `tt09-tdc-rc-pex`; `0.923×` `KNOWN Core` Geomean), demonstrating the value of global `gear-1e-4` over its `0/5` `default` gate, while crashing (`exit 1`) on `og-ldo-c-pex` and `analog-compute-rc-pex`.
4. **`Sansho v0.1.0` (`default`)** passed `tt09-tdc-rc-pex` at **`0.84×`** (measured median `80.3 s` vs `ngspice-47` `67.5 s` — fastest contestant on `tt09-tdc-rc-pex`, though using `8,868 MiB` Peak RSS) while its remaining four active Core decks were `QUARANTINED_STEP0` (`cap_var_lvt`, `res_xhigh_po_0p35`, `res_xhigh_po_1p41`).
5. **`Zams v0.70.0` (`default`, portable `x86-64-v2` CLI)** passed `1/5` active Core decks (`jku-cdac-12b-pex` at `0.17×`, `397.2 s`), crashing with `exit 4` on `tt09-tdc-rc-pex`, `og-ldo-c-pex`, and `tt06-555-timer-rc-pex`, and `exit 3` on `analog-compute-rc-pex`. `v0.70.0` predates Zams's `v0.73–v0.75` `.model` string-expression parser fix, UIC Markowitz fast-path, transient convergence fixes, official K=4 slots (`default/ax/mx/vx`), and All-Native source build.
6. **High-Z Charge-Hold Canary & Step-0 Parity**: All 5 contestants passed the High-Z Charge-Hold Canary (`1 pF @ 1.8 V, 1 ms, droop <= 3 mV`). `jku-adc-bridge` was `QUARANTINED_STEP0` on `sumac`, `ohmic`, `sansho`, and `zams` due to unmodified SKY130A `res_generic_po` line-134 compatibility.

## Next Steps

1. **`results-v0.2-r1` (Immediate Event-Driven Refresh, `c8a.2xlarge` `v0.2` Epoch)**: Symmetric upstream check across all 6 engines, re-running updated engines under our newly locked **All-Native Source Build Policy** (`Zams v0.75.0+` with `-C target-cpu=native` + `prepare_bsim4_ecl.py --march native` + official K=4 `default/ax/mx/vx`; latest `Ohmic`), reusing `v02-ref-01/ref_state.json.gz` and unchanged Pair VMs (`Xyce`/`Sumac`/`Sansho`).
2. **`v0.3+` Clean-Slate All-Open Architecture**: See updated [ROADMAP.md](../../ROADMAP.md) for the `4/4` unanimously approved `v0.3+` overhaul (`m8a.2xlarge` + `gcc-14` uniform platform, 100% open pre-vetted corpus with Zero-Zams Two-Phase Admission, `RECOMMENDED` + `DEFAULT` Option 1 settings, Multi-Oracle + Dolan-Moré / Pairwise / Accuracy Margin scoring, `osb replay` CI gate, Large/Scaling track, IHP SG13G2 in `v0.4`, Multi-Analysis `.op`/`.ac`/`.noise` in `v0.5`, deterministic PVT/MC in `v0.6`, `v1.0 = TBD`).
