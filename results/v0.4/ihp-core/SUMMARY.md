# `ihp-core-v0.4` — Equal-Simulator Benchmark Summary (`osb/4`)

- **Admitted decks**: `8` (`STRONG_CONSENSUS`: 5 [timing-stable: 5, `HOST_UNSTABLE`: 0], `PROVISIONAL_CONSENSUS`: 1, `UNSCORED`: 2)
- **Equal-Simulator Guarantees**: Zero privileged 3-oracle club, zero privileged 1.0x timing anchor, Per-Deck Multi-Engine Interleaved VMs, primary timing in absolute wall-clock seconds, no mixed-PASS-set composite ranking, `HOST_UNSTABLE` blocks excluded from Headline timing.

## 1. Coverage & Accuracy (`STRONG_CONSENSUS` Headline Decks)

| Engine | Strong PASS (`RECOMMENDED`) | Strong PASS (`DEFAULT`) | `WRONG_ANSWER` | Disqualified / Unsupported |
| :--- | ---: | ---: | ---: | ---: |
| `electronsim` | 5/5 | 5/5 | 0 | 0 |
| `ngspice-47` | 5/5 | 4/5 | 0 | 0 |
| `ohmic` | 5/5 | 4/5 | 0 | 0 |
| `zams` | 5/5 | 5/5 | 0 | 0 |

## 2. Per-Deck Wall-Clock Seconds (`STRONG_CONSENSUS`, Timing-Stable Only)

| Deck | Lineages (Solvers/Models) | `electronsim` | `ngspice-47` | `ohmic` | `zams` |
| :--- | :--- | ---: | ---: | ---: | ---: |
| `ihp-433-qpsk-dac-rc-pex` | 4s/2m | 1.17s (1.03x) | 1.08s (0.95x) | 1.10s (0.97x) | 2.67s (2.35x) |
| `ihp-central-bias-rc-pex` | 4s/2m | 0.21s (0.91x) | 0.19s (0.80x) | 0.26s (1.09x) | 0.59s (2.51x) |
| `ihp-fpll-charge-pump-rc-pex` | 4s/2m | 0.57s (0.84x) | 0.49s (0.72x) | 0.78s (1.16x) | 0.97s (1.44x) |
| `ihp-rfid-clk-ext-rc-pex` | 4s/2m | 0.74s (0.65x) | 0.43s (0.37x) | 1.54s (1.35x) | 7.04s (6.17x) |
| `ihp-ttihp-delay-rc-pex` | 4s/2m | 15.22s (1.08x) | 8.20s (0.58x) | 14.57s (1.04x) | 13.58s (0.96x) |

## 3. Dedicated Provisional Table (`PROVISIONAL_CONSENSUS` — Excluded from Headline Aggregates)

| Deck | Founding Lineages | `electronsim` (lolo) | `ngspice-47` (lolo) | `ohmic` (lolo) | `zams` (lolo) |
| :--- | :--- | ---: | ---: | ---: | ---: |
| `ihp-radar-vco-rc-pex` | `ohmic, ucb-spice3-c` | `CRASH` | 2.70s (L=1) | 2.42s (L=1) | `CRASH` |

## 4. Unscored Diagnostic Decks (`CONTESTED_ORACLE` / `SINGLE_SOLVER` / `NO_CONVERGENCE`)

| Deck | Quorum Tier | `electronsim` | `ngspice-47` | `ohmic` | `zams` |
| :--- | :--- | ---: | ---: | ---: | ---: |
| `ihp-analog-ring-c-pex` | `SINGLE_SOLVER` | `UNSCORED_NO_CONSENSUS` (2.0s) | `UNSCORED_NO_CONSENSUS` (1.8s) | `UNSCORED_NO_CONSENSUS` (2.2s) | `CRASH` (0.6s) |
| `ihp-oa-gnss-lna-rc-pex` | `NO_CONVERGENCE` | `CRASH` (0.0s) | `UNSCORED_NO_CONSENSUS` (4.5s) | `CRASH` (3.1s) | `TIMEOUT` (300.1s) |

## 5. Identical-PASS-Set Pairwise Speedup Matrix (Timing-Stable `STRONG_CONSENSUS` Only)

| Row / Col | `electronsim` | `ngspice-47` | `ohmic` | `zams` |
| :--- | ---: | ---: | ---: | ---: |
| `electronsim` | 1.00x | 0.73x (5/5) | 1.25x (5/5) | 2.46x (5/5) |
| `ngspice-47` | 1.36x (5/5) | 1.00x | 1.70x (5/5) | 3.36x (5/5) |
| `ohmic` | 0.80x (5/5) | 0.59x (5/5) | 1.00x | 1.97x (5/5) |
| `zams` | 0.41x (5/5) | 0.30x (5/5) | 0.51x (5/5) | 1.00x |
