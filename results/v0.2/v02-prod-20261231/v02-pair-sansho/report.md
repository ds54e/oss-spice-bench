# oss-spice-bench v0.2 — Best on 8-vCPU `c8a.2xlarge`

> The same author maintains Zams and oss-spice-bench. All engines compete under identical published rules.
> Reference: ngspice-47 (KLU, TMAX/2, ref-a/ref-b <= 20% gate). Direct same-VM `ngspice-47 / contestant` ratios ONLY (zero transitive rankings).
> Geomean speedups across different PASS sets are non-comparable and serve as reference only; Coverage is the primary sort key.

## Page 1 — Table 1: Core Leaderboard (Sorted by UNSEEN Coverage -> KNOWN Coverage -> Alphabetical)

| Engine | Adopted Slot & CLI | Approx & max_dt/TMAX | Parallelism & Util | Peak RSS | Core Default Gate | UNSEEN Core (Cov / Geomean) | KNOWN Core (Cov / Geomean) | Accuracy (% of Gate, Med / Worst) |
| :--- | :--- | :--- | :--- | :---: | :---: | :--- | :--- | :--- |
| `sansho` (v0.2.0-sansho) | `default (DEFAULT_FALLBACK)` (`--setting default`) | none (1.00×) | 8T / 1.41c | 8868 MiB | `1/5` PASS | `0/2` (`0/2` paired, N/A (<2; see matrix)) | `1/3` (`1/3` paired, N/A (<2; see matrix)) | med 30.8% / max 30.8% |

## Page 1 — Table 2: Per-Deck Core Status & Speedup Matrix (UNSEEN Core First, Zero Blank Cells)

| Deck | Cohort | Dual-Oracle | `sansho` |
| :--- | :---: | :---: | :---: |
| `analog-compute-rc-pex` | `UNSEEN` | `N/A` | QUARANTINED_STEP0 |
| `automx-cim-rc-pex` | `UNSEEN` | `N/A` | N/A |
| `fdda-cmfb-rc-pex` | `UNSEEN` | `N/A` | N/A |
| `tt06-555-timer-rc-pex` | `UNSEEN` | `N/A` | QUARANTINED_STEP0 |
| `jku-cdac-12b-pex` | `KNOWN` | `DUAL_ORACLE_VERIFIED` | QUARANTINED_STEP0 |
| `og-ldo-c-pex` | `KNOWN` | `DUAL_ORACLE_VERIFIED` | QUARANTINED_STEP0 |
| `tt09-tdc-rc-pex` | `KNOWN` | `DUAL_ORACLE_VERIFIED` | PASS (0.84×) |

## Page 1 — Table 3: Stress & Compatibility Track (Decoupled from Core Selection & Geomean)

| Deck | Category | `sansho` |
| :--- | :---: | :---: |
| `jku-adc-bridge` | `COMPAT` | QUARANTINED_STEP0 |
| `openram-1k-sram` | `STRESS` | N/A |

> **Selection provenance**: author-selected (local KNOWN, no external RFC; open PR window) (`slots_sha256=9ec474ca581bdf5e…`)
> **Anchor & Dual-Oracle disclosure**: `v0.2` Core uses `ngspice-47` (`klu-1e-4` / `ref-a` vs `ref-b`) as the speed denominator and pre-freeze `UNSEEN` gatekeeper, paired with `Xyce 7.10` tight-tolerance Dual-Oracle verification (pre-freeze on `KNOWN Core`; uniform post-freeze on all `UNSEEN Core` decks with zero post-hoc substitution). Excluded candidates (e.g. `caravel-ring-osc`, `embelon-opamp-pex`, `openfasoc-pmu-6stage`) are disclosed in `rejected_candidates`; a pre-frozen `ngspice`-failed track is scheduled for `v0.3`.
