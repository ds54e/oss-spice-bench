# oss-spice-bench v0.2 — Best on 8-vCPU `c8a.2xlarge`

> The same author maintains Zams and oss-spice-bench. All engines compete under identical published rules.
> Reference: ngspice-47 (KLU, TMAX/2, ref-a/ref-b <= 20% gate). Direct same-VM `ngspice-47 / contestant` ratios ONLY (zero transitive rankings).
> Geomean speedups across different PASS sets are non-comparable and serve as reference only; Coverage is the primary sort key.

## Page 1 — Table 1: Core Leaderboard (Sorted by UNSEEN Coverage -> KNOWN Coverage -> Alphabetical)

| Engine | Adopted Slot & CLI | Approx & max_dt/TMAX | Parallelism & Util | Peak RSS | Core Default Gate | UNSEEN Core (Cov / Geomean) | KNOWN Core (Cov / Geomean) | Accuracy (% of Gate, Med / Worst) |
| :--- | :--- | :--- | :--- | :---: | :---: | :--- | :--- | :--- |
| `ohmic` (v0.3.1-ohmic) | `gear-1e-4` (`--setting gear-1e-4`) | none (1.00×) | 8T / 1.14c | 884 MiB | `0/5` PASS | `1/2` (`1/2` paired, N/A (<2; see matrix)) | `2/3` (`2/3` paired, 0.923×) | med 33.5% / max 35.5% |

## Page 1 — Table 2: Per-Deck Core Status & Speedup Matrix (UNSEEN Core First, Zero Blank Cells)

| Deck | Cohort | Dual-Oracle | `ohmic` |
| :--- | :---: | :---: | :---: |
| `analog-compute-rc-pex` | `UNSEEN` | `N/A` | CRASH |
| `automx-cim-rc-pex` | `UNSEEN` | `N/A` | N/A |
| `fdda-cmfb-rc-pex` | `UNSEEN` | `N/A` | N/A |
| `tt06-555-timer-rc-pex` | `UNSEEN` | `N/A` | PASS (1.23×) |
| `jku-cdac-12b-pex` | `KNOWN` | `DUAL_ORACLE_VERIFIED` | PASS (1.19×) |
| `og-ldo-c-pex` | `KNOWN` | `DUAL_ORACLE_VERIFIED` | CRASH |
| `tt09-tdc-rc-pex` | `KNOWN` | `DUAL_ORACLE_VERIFIED` | PASS (0.72×) |

## Page 1 — Table 3: Stress & Compatibility Track (Decoupled from Core Selection & Geomean)

| Deck | Category | `ohmic` |
| :--- | :---: | :---: |
| `jku-adc-bridge` | `COMPAT` | QUARANTINED_STEP0 |
| `openram-1k-sram` | `STRESS` | N/A |

> **Selection provenance**: author-selected (local KNOWN, no external RFC; open PR window) (`slots_sha256=d9c717c5a1bacf86…`)
> **Anchor & Dual-Oracle disclosure**: `v0.2` Core uses `ngspice-47` (`klu-1e-4` / `ref-a` vs `ref-b`) as the speed denominator and pre-freeze `UNSEEN` gatekeeper, paired with `Xyce 7.10` tight-tolerance Dual-Oracle verification (pre-freeze on `KNOWN Core`; uniform post-freeze on all `UNSEEN Core` decks with zero post-hoc substitution). Excluded candidates (e.g. `caravel-ring-osc`, `embelon-opamp-pex`, `openfasoc-pmu-6stage`) are disclosed in `rejected_candidates`; a pre-frozen `ngspice`-failed track is scheduled for `v0.3`.
