# `sky130-large-v0.4` — Equal-Simulator Benchmark Summary (`osb/4`)

- **Admitted decks**: `2` (`STRONG_CONSENSUS`: 0 [timing-stable: 0, `HOST_UNSTABLE`: 0], `PROVISIONAL_CONSENSUS`: 1, `UNSCORED`: 1)
- **Equal-Simulator Guarantees**: Zero privileged 3-oracle club, zero privileged 1.0x timing anchor, Per-Deck Multi-Engine Interleaved VMs, primary timing in absolute wall-clock seconds, no mixed-PASS-set composite ranking, `HOST_UNSTABLE` blocks excluded from Headline timing.

## 1. Coverage & Accuracy (`STRONG_CONSENSUS` Headline Decks)

| Engine | Strong PASS (`RECOMMENDED`) | Strong PASS (`DEFAULT`) | `WRONG_ANSWER` | Disqualified / Unsupported |
| :--- | ---: | ---: | ---: | ---: |
| `neospice` | 0/0 | 0/0 | 0 | 0 |
| `ngspice-47` | 0/0 | 0/0 | 0 | 0 |
| `ohmic` | 0/0 | 0/0 | 0 | 0 |
| `sansho` | 0/0 | 0/0 | 0 | 0 |
| `sumac` | 0/0 | 0/0 | 0 | 0 |
| `xyce` | 0/0 | 0/0 | 0 | 0 |
| `zams` | 0/0 | 0/0 | 0 | 0 |

## 2. Per-Deck Wall-Clock Seconds (`STRONG_CONSENSUS`, Timing-Stable Only)

*(No timing-stable `STRONG_CONSENSUS` decks in this campaign.)*

## 3. Dedicated Provisional Table (`PROVISIONAL_CONSENSUS` — Excluded from Headline Aggregates)

| Deck | Founding Lineages | `neospice` (lolo) | `ngspice-47` (lolo) | `ohmic` (lolo) | `sansho` (lolo) | `sumac` (lolo) | `xyce` (lolo) | `zams` (lolo) |
| :--- | :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `sky-ook-rx-rc-pex` | `ohmic, ucb-spice3-c` | `CRASH` | 90.72s (L=1) | 66.15s (L=1) | `CRASH` | `CRASH` | 757.44s (L=2) | `CRASH` |

## 4. Unscored Diagnostic Decks (`CONTESTED_ORACLE` / `SINGLE_SOLVER` / `NO_CONVERGENCE`)

| Deck | Quorum Tier | `neospice` | `ngspice-47` | `ohmic` | `sansho` | `sumac` | `xyce` | `zams` |
| :--- | :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `sky-vga-core-12t-rc-pex` | `CONTESTED_ORACLE` | `UNSCORED_NO_CONSENSUS` (49.5s) | `UNSCORED_NO_CONSENSUS` (37.4s) | `UNSCORED_NO_CONSENSUS` (10.4s) | `CRASH` (0.1s) | `CRASH` (0.0s) | `UNSCORED_NO_CONSENSUS` (64.8s) | `CRASH` (15.7s) |

## 5. Identical-PASS-Set Pairwise Speedup Matrix (Timing-Stable `STRONG_CONSENSUS` Only)

| Row / Col | `neospice` | `ngspice-47` | `ohmic` | `sansho` | `sumac` | `xyce` | `zams` |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `neospice` | 1.00x | n/a (0/0) | n/a (0/0) | n/a (0/0) | n/a (0/0) | n/a (0/0) | n/a (0/0) |
| `ngspice-47` | n/a (0/0) | 1.00x | n/a (0/0) | n/a (0/0) | n/a (0/0) | n/a (0/0) | n/a (0/0) |
| `ohmic` | n/a (0/0) | n/a (0/0) | 1.00x | n/a (0/0) | n/a (0/0) | n/a (0/0) | n/a (0/0) |
| `sansho` | n/a (0/0) | n/a (0/0) | n/a (0/0) | 1.00x | n/a (0/0) | n/a (0/0) | n/a (0/0) |
| `sumac` | n/a (0/0) | n/a (0/0) | n/a (0/0) | n/a (0/0) | 1.00x | n/a (0/0) | n/a (0/0) |
| `xyce` | n/a (0/0) | n/a (0/0) | n/a (0/0) | n/a (0/0) | n/a (0/0) | 1.00x | n/a (0/0) |
| `zams` | n/a (0/0) | n/a (0/0) | n/a (0/0) | n/a (0/0) | n/a (0/0) | n/a (0/0) | 1.00x |
