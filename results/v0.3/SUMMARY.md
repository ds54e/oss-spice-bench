# `oss-spice-bench` `sky130-core-v0.3` — `v03-sky130-core`

- **Schema / Protocol**: `osb/3` / `osb-allopen-v0.3`
- **Environment**: `aws-m8a.2xlarge-zen5-gcc14-rust1.101.0-ubuntu24.04` | **Oracle ID**: `657f5bc35ab8`
- **Deck Denominator**: **Core `6/15` | Anchored `6` | Unanchored `0`**
- **`SHORT_RUNTIME` Annotations** (`< 10s` during scored run, never demoted): `fdda-cmfb-rc-pex`

## View 1 — Dolan-Moré Accuracy-Gated Performance Profile (`RECOMMENDED` Global Profiles)

Strict global intersection denominator `|D_common| = 6`: `csdac255-rc-pex`, `fdda-cmfb-rc-pex`, `guitar-pedal-rc-pex`, `og-ldo-c-pex`, `tt06-555-timer-rc-pex`, `tt09-tdc-rc-pex`

| Engine | `tau <= 1.05x` | `tau <= 1.25x` | `tau <= 1.5x` | `tau <= 2x` | `tau <= 4x` | `tau <= 8x` | `tau <= 16x` | `tau <= inf` |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| `neospice` | 0.0% (0/6) | 0.0% (0/6) | 16.7% (1/6) | 33.3% (2/6) | 50.0% (3/6) | 66.7% (4/6) | 66.7% (4/6) | 66.7% (4/6) |
| `ngspice-47` | 16.7% (1/6) | 16.7% (1/6) | 16.7% (1/6) | 33.3% (2/6) | 50.0% (3/6) | 100.0% (6/6) | 100.0% (6/6) | 100.0% (6/6) |
| `ohmic` | 0.0% (0/6) | 0.0% (0/6) | 33.3% (2/6) | 66.7% (4/6) | 83.3% (5/6) | 83.3% (5/6) | 83.3% (5/6) | 83.3% (5/6) |
| `sansho` | 0.0% (0/6) | 0.0% (0/6) | 0.0% (0/6) | 0.0% (0/6) | 16.7% (1/6) | 33.3% (2/6) | 33.3% (2/6) | 33.3% (2/6) |
| `sumac` | 83.3% (5/6) | 83.3% (5/6) | 83.3% (5/6) | 83.3% (5/6) | 100.0% (6/6) | 100.0% (6/6) | 100.0% (6/6) | 100.0% (6/6) |
| `xyce` | 0.0% (0/6) | 0.0% (0/6) | 0.0% (0/6) | 0.0% (0/6) | 0.0% (0/6) | 66.7% (4/6) | 66.7% (4/6) | 66.7% (4/6) |
| `zams` | 0.0% (0/6) | 0.0% (0/6) | 0.0% (0/6) | 0.0% (0/6) | 16.7% (1/6) | 16.7% (1/6) | 16.7% (1/6) | 16.7% (1/6) |

## View 2 — Coverage & Failure Taxonomy (`RECOMMENDED` vs Mandatory Zero-Flag `DEFAULT`)

| Engine | `RECOMMENDED` PASS | `RECOMMENDED` `WRONG_ANSWER` | `RECOMMENDED` `ORACLE_INELIGIBLE` | `DEFAULT` (1-shot) PASS | `DEFAULT` `WRONG_ANSWER` |
| :--- | :---: | :---: | :---: | :---: | :---: |
| `neospice` | `4/6` | 0 | `0` | `2/6` | **2** |
| `ngspice-47` | `6/6` | 0 | `0` | `4/6` | **2** |
| `ohmic` | `5/6` | 0 | `0` | `3/6` | **2** |
| `sansho` | `2/6` | 0 | `0` | `2/6` | 0 |
| `sumac` | `6/6` | 0 | `0` | `6/6` | 0 |
| `xyce` | `4/6` | 0 | `0` | `3/6` | **1** |
| `zams` | `1/6` | **1** | `0` | `2/6` | 0 |

## View 3 — Identical-PASS-Set Pairwise Speedup Matrix (`S_{row / col}` over `D_{row,col}`)

| Row vs Col | `neospice` | `ngspice-47` | `ohmic` | `sansho` | `sumac` | `xyce` | `zams` |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| `neospice` | `1.00x` | `0.91x` (4/6, `6d2cccd3`) | `0.73x` (4/6, `6d2cccd3`) | `1.20x` (2/6, `ecf76f19`) | `0.54x` (4/6, `6d2cccd3`) | `2.88x` (2/6, `9c77a164`) | `1.66x` (1/6, `97a24e7b`) |
| `ngspice-47` | `1.09x` (4/6, `6d2cccd3`) | `1.00x` | `0.67x` (5/6, `7c294add`) | `1.30x` (2/6, `ecf76f19`) | `0.39x` (6/6, `efe1b8cd`) | `2.00x` (4/6, `58f2bf4e`) | `2.26x` (1/6, `97a24e7b`) |
| `ohmic` | `1.37x` (4/6, `6d2cccd3`) | `1.49x` (5/6, `7c294add`) | `1.00x` | `1.84x` (2/6, `ecf76f19`) | `0.67x` (5/6, `7c294add`) | `2.86x` (3/6, `be810472`) | `1.60x` (1/6, `97a24e7b`) |
| `sansho` | `0.83x` (2/6, `ecf76f19`) | `0.77x` (2/6, `ecf76f19`) | `0.54x` (2/6, `ecf76f19`) | `1.00x` | `0.49x` (2/6, `ecf76f19`) | `2.50x` (1/6, `97a24e7b`) | `1.12x` (1/6, `97a24e7b`) |
| `sumac` | `1.86x` (4/6, `6d2cccd3`) | `2.54x` (6/6, `efe1b8cd`) | `1.49x` (5/6, `7c294add`) | `2.02x` (2/6, `ecf76f19`) | `1.00x` | `4.66x` (4/6, `58f2bf4e`) | `0.99x` (1/6, `97a24e7b`) |
| `xyce` | `0.35x` (2/6, `9c77a164`) | `0.50x` (4/6, `58f2bf4e`) | `0.35x` (3/6, `be810472`) | `0.40x` (1/6, `97a24e7b`) | `0.21x` (4/6, `58f2bf4e`) | `1.00x` | `0.45x` (1/6, `97a24e7b`) |
| `zams` | `0.60x` (1/6, `97a24e7b`) | `0.44x` (1/6, `97a24e7b`) | `0.62x` (1/6, `97a24e7b`) | `0.89x` (1/6, `97a24e7b`) | `1.01x` (1/6, `97a24e7b`) | `2.22x` (1/6, `97a24e7b`) | `1.00x` |

## View 4 — Worst-Case Normalized Accuracy Margin (`q_{e,d}` vs All Agreeing Non-Self Oracles)

| Engine | Scored Decks | Median `q` | P95 `q` | Max `q` |
| :--- | :---: | :---: | :---: | :---: |
| `neospice` | `4` | `20.17%` | `32.94%` | `32.94%` |
| `ngspice-47` | `6` | `12.91%` | `32.94%` | `32.94%` |
| `ohmic` | `5` | `20.13%` | `33.46%` | `33.46%` |
| `sansho` | `2` | `6.15%` | `11.19%` | `11.19%` |
| `sumac` | `6` | `5.58%` | `17.39%` | `17.39%` |
| `xyce` | `4` | `7.61%` | `93.80%` | `93.80%` |
| `zams` | `1` | `17.25%` | `17.25%` | `17.25%` |

## Candidate Disposition — All 15 Locked Candidates (Excluded Rows Are NOT Scored)

> **Full Admission Transparency**: Every candidate frozen at `v0.3-ledger-lock` (`3587353`) is listed below in ledger order. Excluded and deferred rows are `NOT_SCORED` and strictly excluded from all Page-1 denominators, rankings, and speedups.

| # | Candidate | Bucket | Disposition | Agreeing Oracles | Phase 1 Summary | Audit |
| :---: | :--- | :--- | :--- | :--- | :--- | :---: |
| 1 | `jku-cdac-12b-pex` | `DATA_CONVERTER` | `ORACLE_DISPUTED` | — | `NOT_SCORED` (`max_q=29.77%`) | [Audit](../../suites/sky130-core-v0.3/ADMISSION_AUDIT.md#jku-cdac-12b-pex) |
| 2 | `tt09-tdc-rc-pex` | `MIXED_SIGNAL_TIMING` | `ADMITTED_CORE` | `ngspice-47`, `ohmic` | `max_q=13.30%` | [Audit](../../suites/sky130-core-v0.3/ADMISSION_AUDIT.md#tt09-tdc-rc-pex) |
| 3 | `og-ldo-c-pex` | `ANALOG_POWER` | `ADMITTED_CORE` | `ngspice-47`, `xyce` | `max_q=3.46%` | [Audit](../../suites/sky130-core-v0.3/ADMISSION_AUDIT.md#og-ldo-c-pex) |
| 4 | `fdda-cmfb-rc-pex` | `ANALOG_POWER` | `ADMITTED_CORE` | `ngspice-47`, `ohmic` | `max_q=0.39%` | [Audit](../../suites/sky130-core-v0.3/ADMISSION_AUDIT.md#fdda-cmfb-rc-pex) |
| 5 | `tt06-555-timer-rc-pex` | `MIXED_SIGNAL_TIMING` | `ADMITTED_CORE` | `ngspice-47`, `ohmic`, `xyce` | `max_q=1.04%` | [Audit](../../suites/sky130-core-v0.3/ADMISSION_AUDIT.md#tt06-555-timer-rc-pex) |
| 6 | `analog-compute-rc-pex` | `ANALOG_POWER` | `SINGLE_ORACLE` | `ngspice-47` | `NOT_SCORED` | [Audit](../../suites/sky130-core-v0.3/ADMISSION_AUDIT.md#analog-compute-rc-pex) |
| 7 | `automx-cim-rc-pex` | `DIGITAL_MEMORY_MUX` | `SINGLE_ORACLE` | `ngspice-47` | `NOT_SCORED` | [Audit](../../suites/sky130-core-v0.3/ADMISSION_AUDIT.md#automx-cim-rc-pex) |
| 8 | `serdes-rx-5g-c-pex` | `RF_BICMOS_PLL` | `SINGLE_ORACLE` | `ohmic` | `NOT_SCORED` | [Audit](../../suites/sky130-core-v0.3/ADMISSION_AUDIT.md#serdes-rx-5g-c-pex) |
| 9 | `csdac255-rc-pex` | `DATA_CONVERTER` | `ADMITTED_CORE` | `ngspice-47`, `ohmic` | `max_q=10.67%` | [Audit](../../suites/sky130-core-v0.3/ADMISSION_AUDIT.md#csdac255-rc-pex) |
| 10 | `its-10b-tadc-c-pex` | `DATA_CONVERTER` | `NO_ORACLE` | — | `NOT_SCORED` | [Audit](../../suites/sky130-core-v0.3/ADMISSION_AUDIT.md#its-10b-tadc-c-pex) |
| 11 | `sensor-decoder-rc-pex` | `MIXED_SIGNAL_TIMING` | `ORACLE_DISPUTED` | — | `NOT_SCORED` (`max_q=27.96%`) | [Audit](../../suites/sky130-core-v0.3/ADMISSION_AUDIT.md#sensor-decoder-rc-pex) |
| 12 | `r2rvc-hv-rc-pex` | `ANALOG_POWER` | `SINGLE_ORACLE` | `ngspice-47` | `NOT_SCORED` | [Audit](../../suites/sky130-core-v0.3/ADMISSION_AUDIT.md#r2rvc-hv-rc-pex) |
| 13 | `guitar-pedal-rc-pex` | `ANALOG_POWER` | `ADMITTED_CORE` | `ngspice-47`, `ohmic`, `xyce` | `max_q=0.96%` | [Audit](../../suites/sky130-core-v0.3/ADMISSION_AUDIT.md#guitar-pedal-rc-pex) |
| 14 | `vco-adc-c-pex` | `DATA_CONVERTER` | `STATIC_REJECTED` | — | `NOT_SCORED` (static gate) | [Audit](../../suites/sky130-core-v0.3/ADMISSION_AUDIT.md#vco-adc-c-pex) |
| 15 | `yatsuhashi-classe-rc-pex` | `RF_BICMOS_PLL` | `STATIC_REJECTED` | — | `NOT_SCORED` (static gate) | [Audit](../../suites/sky130-core-v0.3/ADMISSION_AUDIT.md#yatsuhashi-classe-rc-pex) |
