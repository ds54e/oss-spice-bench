# oss-spice-bench v02-prod-20261231 — Best on 8-vCPU `c8a.2xlarge`

> The same author maintains Zams and oss-spice-bench. All engines compete under identical published rules.
> Reference: ngspice-47 (KLU, TMAX/2, ref-a/ref-b <= 20% gate). Direct same-VM `ngspice-47 / contestant` ratios ONLY (zero transitive rankings).
> Geomean speedups across different PASS sets are non-comparable and serve as reference only; Coverage is the primary sort key.

## Page 1 — Table 1: Core Leaderboard (Sorted by UNSEEN Coverage -> KNOWN Coverage -> Alphabetical)

| Engine | Adopted Slot & CLI | Approx & max_dt/TMAX | Parallelism & Util | Peak RSS | Core Default Gate | UNSEEN Core (Cov / Geomean) | KNOWN Core (Cov / Geomean) | Accuracy (% of Gate, Med / Worst) |
| :--- | :--- | :--- | :--- | :---: | :---: | :--- | :--- | :--- |
| `sumac` (v0.3.0-sumac-tier2) | `gear-1e-4` (`--setting gear-1e-4`) | none (1.00×) | 8T / 7.39c | 189 MiB | `4/5` PASS | `1/2` (`1/2` paired, N/A (<2; see matrix)) | `3/3` (`3/3` paired, 2.553×) | med 12.7% / max 26.2% |
| `xyce` (v0.2.0-xyce-mpi-sky130) | `reltol-1e-4-np1` (`--setting reltol-1e-4-np1`) | none (1.00×) | 1 MPI / 0.99c `LOW_UTIL` | 656 MiB | `3/5` PASS | `1/2` (`1/2` paired, N/A (<2; see matrix)) | `3/3` (`3/3` paired, 0.292×) | med 20.1% / max 84.1% |
| `ohmic` (v0.3.1-ohmic) | `gear-1e-4` (`--setting gear-1e-4`) | none (1.00×) | 8T / 1.14c | 884 MiB | `0/5` PASS | `1/2` (`1/2` paired, N/A (<2; see matrix)) | `2/3` (`2/3` paired, 0.923×) | med 33.5% / max 35.5% |
| `sansho` (v0.2.0-sansho) | `default (DEFAULT_FALLBACK)` (`--setting default`) | none (1.00×) | 8T / 1.41c | 8868 MiB | `1/5` PASS | `0/2` (`0/2` paired, N/A (<2; see matrix)) | `1/3` (`1/3` paired, N/A (<2; see matrix)) | med 30.8% / max 30.8% |
| `zams` (v0.1.2-zams) | `default (DEFAULT_FALLBACK)` (`--setting default`) | none (1.00×) | 8T / 1.98c | 700 MiB | `1/5` PASS | `0/2` (`0/2` paired, N/A (<2; see matrix)) | `1/3` (`1/3` paired, N/A (<2; see matrix)) | med 27.3% / max 27.3% |

## Page 1 — Table 2: Per-Deck Core Status & Speedup Matrix (UNSEEN Core First, Zero Blank Cells)

| Deck | Cohort | Dual-Oracle | `sumac` | `xyce` | `ohmic` | `sansho` | `zams` |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| `analog-compute-rc-pex` | `UNSEEN` | `SINGLE_ORACLE_NGSPICE` | WRONG | CRASH | CRASH | QUARANTINED_STEP0 | CRASH |
| `automx-cim-rc-pex` | `UNSEEN` | `SINGLE_ORACLE_NGSPICE` | N/A | N/A | N/A | N/A | N/A |
| `fdda-cmfb-rc-pex` | `UNSEEN` | `SINGLE_ORACLE_NGSPICE` | N/A | N/A | N/A | N/A | N/A |
| `tt06-555-timer-rc-pex` | `UNSEEN` | `DUAL_ORACLE_VERIFIED` | PASS (1.76×) | PASS (0.58×) | PASS (1.23×) | QUARANTINED_STEP0 | CRASH |
| `jku-cdac-12b-pex` | `KNOWN` | `DUAL_ORACLE_VERIFIED` | PASS (6.98×) | PASS (0.18×) | PASS (1.19×) | QUARANTINED_STEP0 | PASS (0.17×) |
| `og-ldo-c-pex` | `KNOWN` | `DUAL_ORACLE_VERIFIED` | PASS (5.46×) | PASS (0.69×) | CRASH | QUARANTINED_STEP0 | CRASH |
| `tt09-tdc-rc-pex` | `KNOWN` | `DUAL_ORACLE_VERIFIED` | PASS (0.44×) | PASS (0.20×) | PASS (0.72×) | PASS (0.84×) | CRASH |

## Page 1 — Table 3: Stress & Compatibility Track (Decoupled from Core Selection & Geomean)

| Deck | Category | `sumac` | `xyce` | `ohmic` | `sansho` | `zams` |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: |
| `jku-adc-bridge` | `COMPAT` | QUARANTINED_STEP0 | TIMEOUT | QUARANTINED_STEP0 | QUARANTINED_STEP0 | QUARANTINED_STEP0 |
| `openram-1k-sram` | `STRESS` | N/A | N/A | N/A | N/A | N/A |

> **Selection provenance**: author-selected (local KNOWN, no external RFC; open PR window)
> **Anchor & Dual-Oracle disclosure**: `v0.2` Core uses `ngspice-47` (`klu-1e-4` / `ref-a` vs `ref-b`) as the speed denominator and pre-freeze `UNSEEN` gatekeeper, paired with `Xyce 7.10` tight-tolerance Dual-Oracle verification (pre-freeze on `KNOWN Core`; uniform post-freeze on all `UNSEEN Core` decks with zero post-hoc substitution). Excluded candidates (e.g. `caravel-ring-osc`, `embelon-opamp-pex`, `openfasoc-pmu-6stage`) are disclosed in `rejected_candidates`; a pre-frozen `ngspice`-failed track is scheduled for `v0.3`.

## Page 2 — Independent `Xyce` vs `ngspice-47` Reference Cross-Check

| Deck | Cohort | Cross-Check Status | Slot & Detail |
| :--- | :---: | :---: | :--- |
| `analog-compute-rc-pex` | `UNSEEN` | `UNAVAILABLE` | `reltol-1e-4-np1`: `CRASH` (container exit 1); tight-tol (`reltol=3e-5, tmax/2, np1`): `SINGLE_ORACLE_NGSPICE` (container exit 1) |
| `automx-cim-rc-pex` | `UNSEEN` | `UNAVAILABLE` | No `reltol-1e-4-np1` observation |
| `fdda-cmfb-rc-pex` | `UNSEEN` | `UNAVAILABLE` | No `reltol-1e-4-np1` observation |
| `jku-adc-bridge` | `KNOWN` | `UNAVAILABLE` | `reltol-1e-4-np1`: `TIMEOUT` (TIMEOUT (limit 892s, 8.0× anchor)) |
| `jku-cdac-12b-pex` | `KNOWN` | `XYCE_AGREES` | `reltol-1e-4-np1` passed v0.2 accuracy gate vs `ngspice ref-a` |
| `og-ldo-c-pex` | `KNOWN` | `XYCE_AGREES` | `reltol-1e-4-np1` passed v0.2 accuracy gate vs `ngspice ref-a` |
| `openram-1k-sram` | `KNOWN` | `DISPUTED_REF` | reference disputed |
| `tt06-555-timer-rc-pex` | `UNSEEN` | `XYCE_AGREES` | `reltol-1e-4-np1` passed v0.2 accuracy gate vs `ngspice ref-a`; tight-tol (`reltol=3e-5, tmax/2, np1`): `DUAL_ORACLE_VERIFIED` |
| `tt09-tdc-rc-pex` | `KNOWN` | `XYCE_AGREES` | `reltol-1e-4-np1` passed v0.2 accuracy gate vs `ngspice ref-a` |

## Page 2 — Unranked KNOWN Per-Deck Best Setting Diagnostic

| Engine | Deck | Best Passing Slot | Best Wall (s) | Default Status |
| :--- | :--- | :---: | :---: | :---: |
| `ohmic` | `jku-cdac-12b-pex` | `gear-1e-4` | 195.80 | `WRONG` |
| `ohmic` | `og-ldo-c-pex` | `NONE` | N/A | `CRASH` |
| `ohmic` | `tt09-tdc-rc-pex` | `reltol-1e-4` | 293.91 | `WRONG` |
| `sansho` | `jku-cdac-12b-pex` | `NONE` | N/A | `QUARANTINED_STEP0` |
| `sansho` | `og-ldo-c-pex` | `NONE` | N/A | `CRASH` |
| `sansho` | `tt09-tdc-rc-pex` | `reltol-1e-4` | 472.93 | `PASS` |
| `sumac` | `jku-cdac-12b-pex` | `default` | 51.77 | `PASS` |
| `sumac` | `og-ldo-c-pex` | `gear-1e-4` | 10.59 | `PASS` |
| `sumac` | `tt09-tdc-rc-pex` | `default` | 676.11 | `PASS` |
| `xyce` | `jku-cdac-12b-pex` | `default-np1` | 307.24 | `PASS` |
| `xyce` | `og-ldo-c-pex` | `reltol-1e-4-np4` | 36.81 | `PASS` |
| `xyce` | `tt09-tdc-rc-pex` | `reltol-1e-4-np1` | 967.62 | `WRONG` |
| `zams` | `jku-cdac-12b-pex` | `ax` | 948.66 | `TIMEOUT` |
| `zams` | `og-ldo-c-pex` | `NONE` | N/A | `CRASH` |
| `zams` | `tt09-tdc-rc-pex` | `NONE` | N/A | `TIMEOUT` |

## Page 2 — Cross-VM Anchor Host Spread Diagnostic

| Deck | Anchor Spread Across Pair VMs | Status |
| :--- | :---: | :---: |
| `jku-cdac-12b-pex` | `2.10%` | `OK` |
| `og-ldo-c-pex` | `0.11%` | `OK` |
| `tt06-555-timer-rc-pex` | `1.07%` | `OK` |
| `tt09-tdc-rc-pex` | `0.92%` | `OK` |
