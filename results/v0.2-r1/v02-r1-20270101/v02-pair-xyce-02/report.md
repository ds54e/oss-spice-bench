# oss-spice-bench v0.2 — Best on 8-vCPU `c8a.2xlarge`

> The same author maintains Zams and oss-spice-bench. All engines compete under identical published rules.
> Reference: ngspice-47 (KLU, TMAX/2, ref-a/ref-b <= 20% gate). Direct same-VM `ngspice-47 / contestant` ratios ONLY (zero transitive rankings).
> Geomean speedups across different PASS sets are non-comparable and serve as reference only; Coverage is the primary sort key.

## Page 1 — Table 1: Core Leaderboard (Sorted by UNSEEN Coverage -> KNOWN Coverage -> Alphabetical)

| Engine | Adopted Slot & CLI | Approx & max_dt/TMAX | Parallelism & Util | Peak RSS | Core Default Gate | UNSEEN Core (Cov / Geomean) | KNOWN Core (Cov / Geomean) | Accuracy (% of Gate, Med / Worst) |
| :--- | :--- | :--- | :--- | :---: | :---: | :--- | :--- | :--- |
| `xyce` (v0.2.0-xyce-mpi-sky130) | `reltol-1e-4-np1` (`--setting reltol-1e-4-np1`) | none (1.00×) | 1 MPI / 0.99c `LOW_UTIL` | 656 MiB | `3/5` PASS | `1/2` (`1/2` paired, N/A (<2; see matrix)) | `3/3` (`3/3` paired, 0.292×) | med 20.1% / max 84.1% |

## Page 1 — Table 2: Per-Deck Core Status & Speedup Matrix (UNSEEN Core First, Zero Blank Cells)

| Deck | Cohort | Dual-Oracle | `xyce` |
| :--- | :---: | :---: | :---: |
| `analog-compute-rc-pex` | `UNSEEN` | `SINGLE_ORACLE_NGSPICE` | CRASH |
| `automx-cim-rc-pex` | `UNSEEN` | `SINGLE_ORACLE_NGSPICE` | N/A |
| `fdda-cmfb-rc-pex` | `UNSEEN` | `SINGLE_ORACLE_NGSPICE` | N/A |
| `tt06-555-timer-rc-pex` | `UNSEEN` | `DUAL_ORACLE_VERIFIED` | PASS (0.58×) |
| `jku-cdac-12b-pex` | `KNOWN` | `DUAL_ORACLE_VERIFIED` | PASS (0.18×) |
| `og-ldo-c-pex` | `KNOWN` | `DUAL_ORACLE_VERIFIED` | PASS (0.69×) |
| `tt09-tdc-rc-pex` | `KNOWN` | `DUAL_ORACLE_VERIFIED` | PASS (0.20×) |

## Page 1 — Table 3: Stress & Compatibility Track (Decoupled from Core Selection & Geomean)

| Deck | Category | `xyce` |
| :--- | :---: | :---: |
| `jku-adc-bridge` | `COMPAT` | TIMEOUT |
| `openram-1k-sram` | `STRESS` | N/A |

> **Selection provenance**: author-selected (local KNOWN, no external RFC; open PR window) (`slots_sha256=3b7a49e0e389c2c2…`)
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
