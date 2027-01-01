# Admission & Phase 1 Oracle Audit — `sky130-core-v0.3`

- **Locked Ledger Ref**: `v0.3-ledger-lock` (`358735320b7f19a98a00c7a00062f34e602f872f`)
- **Accredited Non-Zams Oracles (`oracle_id=657f5bc35ab8`)**: `ngspice-47`, `ohmic`, `xyce`
- **Candidate Pool / Admitted Core**: **`15` locked candidates -> `6` `VERIFIED_CORE` admitted**
- **Agreement Gate**: All-pairs `max(q_ab, q_ba) <= 20%` of every accuracy gate; zero majority vote; zero post-lock edits.

## Governance, Scope & Attribution Policy

- **Pre-Registration Proof vs Limitations**: The Git tag proves immutable pre-registration of the locked candidate ledger and non-Zams oracle registry before Phase 1. Execution compliance is audited via the machine-readable `phase1_evidence.jsonl` sidecar. Candidate-pool discovery coverage remains a documented corpus limitation.
- **Strict Neutral Attribution**: Every non-convergence, parse failure, or inter-oracle divergence documented below is a pipeline observation under OSB's pinned adapter and environment. Root cause remains unassigned unless independently reproduced upstream; no upstream simulator defect is asserted.
- **Excluded Candidates Are `NOT_SCORED`**: Excluded (`ORACLE_DISPUTED`, `SINGLE_ORACLE`, `NO_ORACLE`, `STATIC_REJECTED`) and capacity-deferred (`DEFERRED_CAP`, `DEFERRED_LINEAGE_CAP`) rows never enter scored leaderboard denominators, Dolan-Moré profiles, or pairwise speedups.

## `phase1_evidence.jsonl` Allowlist Schema

- **Top-level keys**: `deck_sha256`, `id`, `oracles`, `pairwise_max_q`, `peak_detail`, `status`
- **Record `status` values**: `EVALUATED`, `STATIC_REJECTED`
- **Oracle entry keys**: `backend`, `diagnostic_code`, `error_summary`, `self_pass`, `self_q`, `status`, `wall_a_s`, `wall_b_s`
- **Oracle `status` values**: `FAILED`, `QUARANTINED_STEP0`, `SELF_CONVERGED`, `SELF_DIVERGED`, `TIMEOUT`
- **`peak_detail` flat keys**: `node`, `pair`, `peak_pct`, `rmse_pct`, `supply_pct`, `t_peak_s`

## Candidate Summary (All Locked Candidates in Ledger Order)

| # | Candidate | Bucket | Origin | Disposition | Agreeing Oracles | Worst Pairwise `q` |
| :---: | :--- | :--- | :--- | :--- | :--- | :---: |
| 1 | [`jku-cdac-12b-pex`](#jku-cdac-12b-pex) | `DATA_CONVERTER` | `REAL_C_PEX` | `ORACLE_DISPUTED` | — | `NOT_SCORED` (29.77%) |
| 2 | [`tt09-tdc-rc-pex`](#tt09-tdc-rc-pex) | `MIXED_SIGNAL_TIMING` | `REAL_RC_PEX` | `ADMITTED_CORE` | `ngspice-47`, `ohmic` | 13.30% |
| 3 | [`og-ldo-c-pex`](#og-ldo-c-pex) | `ANALOG_POWER` | `REAL_C_PEX` | `ADMITTED_CORE` | `ngspice-47`, `xyce` | 3.46% |
| 4 | [`fdda-cmfb-rc-pex`](#fdda-cmfb-rc-pex) | `ANALOG_POWER` | `REAL_RC_PEX` | `ADMITTED_CORE` | `ngspice-47`, `ohmic` | 0.39% |
| 5 | [`tt06-555-timer-rc-pex`](#tt06-555-timer-rc-pex) | `MIXED_SIGNAL_TIMING` | `REAL_RC_PEX` | `ADMITTED_CORE` | `ngspice-47`, `ohmic`, `xyce` | 1.04% |
| 6 | [`analog-compute-rc-pex`](#analog-compute-rc-pex) | `ANALOG_POWER` | `REAL_RC_PEX` | `SINGLE_ORACLE` | `ngspice-47` | `NOT_SCORED` |
| 7 | [`automx-cim-rc-pex`](#automx-cim-rc-pex) | `DIGITAL_MEMORY_MUX` | `REAL_RC_PEX` | `SINGLE_ORACLE` | `ngspice-47` | `NOT_SCORED` |
| 8 | [`serdes-rx-5g-c-pex`](#serdes-rx-5g-c-pex) | `RF_BICMOS_PLL` | `REAL_C_PEX` | `SINGLE_ORACLE` | `ohmic` | `NOT_SCORED` |
| 9 | [`csdac255-rc-pex`](#csdac255-rc-pex) | `DATA_CONVERTER` | `REAL_RC_PEX` | `ADMITTED_CORE` | `ngspice-47`, `ohmic` | 10.67% |
| 10 | [`its-10b-tadc-c-pex`](#its-10b-tadc-c-pex) | `DATA_CONVERTER` | `REAL_C_PEX` | `NO_ORACLE` | — | `NOT_SCORED` |
| 11 | [`sensor-decoder-rc-pex`](#sensor-decoder-rc-pex) | `MIXED_SIGNAL_TIMING` | `REAL_RC_PEX` | `ORACLE_DISPUTED` | — | `NOT_SCORED` (27.96%) |
| 12 | [`r2rvc-hv-rc-pex`](#r2rvc-hv-rc-pex) | `ANALOG_POWER` | `REAL_RC_PEX` | `SINGLE_ORACLE` | `ngspice-47` | `NOT_SCORED` |
| 13 | [`guitar-pedal-rc-pex`](#guitar-pedal-rc-pex) | `ANALOG_POWER` | `REAL_RC_PEX` | `ADMITTED_CORE` | `ngspice-47`, `ohmic`, `xyce` | 0.96% |
| 14 | [`vco-adc-c-pex`](#vco-adc-c-pex) | `DATA_CONVERTER` | `REAL_C_PEX` | `STATIC_REJECTED` | — | `NOT_SCORED` |
| 15 | [`yatsuhashi-classe-rc-pex`](#yatsuhashi-classe-rc-pex) | `RF_BICMOS_PLL` | `REAL_RC_PEX` | `STATIC_REJECTED` | — | `NOT_SCORED` |

## Per-Candidate Evidence & Standalone Reproducers

<a id="jku-cdac-12b-pex"></a>
### `jku-cdac-12b-pex` — `ORACLE_DISPUTED`

- **Upstream**: `https://github.com/iic-jku/SKY130_SAR-ADC1` @ `3cec5823e64cf1ea5c625615ad71f2a505cf27bc` (`spice/adc_array_matrix_12bit.mag.C.postlayout.spice`)
- **License / Origin / Bucket**: `Apache-2.0` / `REAL_C_PEX` / `DATA_CONVERTER` | **Org / Lineage**: `iic-jku` / `iic-jku/jku-cdac-12b-pex`
- **Locked `deck_sha256`**: `32718d51cb61c9a342616d3a0dd0262a7629ca2250429c10069e14571e839787`

| Oracle | Backend | Phase 1 Status | Self-Conv `q` | Wall A (diag) | Wall B (diag) | Diagnostic |
| :--- | :--- | :---: | :---: | :---: | :---: | :--- |
| `ngspice-47` | `builtin_c_bsim4_plus_osdi` | `SELF_CONVERGED` | 15.93% | 0.00s | 0.00s | — |
| `ohmic` | `native_va_hdl` | `SELF_CONVERGED` | 14.07% | 0.00s | 88.29s | — |
| `xyce` | `builtin_cpp_bsim4` | `SELF_CONVERGED` | 4.86% | 0.00s | 0.00s | — |

**Bidirectional Pairwise Worst-Case `max(q_ab, q_ba)`**: `ngspice-47|ohmic` = `16.15%`, `ngspice-47|xyce` = `29.77%`, `ohmic|xyce` = `28.14%`

| Pair | Node | `t_peak` | RMSE % Gate | Peak % Gate | Supply % Gate |
| :--- | :--- | :---: | :---: | :---: | :---: |
| `ngspice-47 vs ohmic` | `v(ctop)` | `5.02187e-07s` | `1.70%` | `16.15%` | `0.63%` |
| `ngspice-47 vs xyce` | `v(ctop)` | `1.10163e-06s` | `6.13%` | `29.77%` | `8.22%` |
| `ohmic vs xyce` | `v(ctop)` | `1.01663e-07s` | `5.74%` | `28.14%` | `7.68%` |

> **Neutral Attribution**: Observed with OSB's pinned adapters and container environment. Root cause remains unassigned; no upstream simulator defect is asserted.

**Standalone Container Reproducers** (using locked `deck_sha256` netlist + recipe):
```bash
python3 simulators/ngspice-47/run --deck jku-cdac-12b-pex_ref.sp --raw out.raw --threads 8 --setting ref-a (tmax/2=2.5e-10s)
python3 simulators/ohmic/run --deck jku-cdac-12b-pex_ref.sp --raw out.raw --threads 8 --setting default (tmax/2=2.5e-10s)
python3 simulators/xyce/run --deck jku-cdac-12b-pex_ref.sp --raw out.raw --threads 1 --setting reltol-3e-5 (tmax/2=2.5e-10s)
```

<a id="tt09-tdc-rc-pex"></a>
### `tt09-tdc-rc-pex` — `ADMITTED_CORE`

- **Upstream**: `https://github.com/13hihi31/tt09-analog-tdc` @ `2745ca9466a5e1534607b49472c43050cfd46035` (`mag/tdc.sim.spice`)
- **License / Origin / Bucket**: `Apache-2.0` / `REAL_RC_PEX` / `MIXED_SIGNAL_TIMING` | **Org / Lineage**: `13hihi31` / `13hihi31/tt09-tdc-rc-pex`
- **Locked `deck_sha256`**: `a0375ba77815f818d7375578834db4232c1ceccd6256fbe3a82d84ef271b6ad7`

| Oracle | Backend | Phase 1 Status | Self-Conv `q` | Wall A (diag) | Wall B (diag) | Diagnostic |
| :--- | :--- | :---: | :---: | :---: | :---: | :--- |
| `ngspice-47` | `builtin_c_bsim4_plus_osdi` | `SELF_CONVERGED` | 12.20% | 138.37s | 169.80s | — |
| `ohmic` | `native_va_hdl` | `SELF_CONVERGED` | 9.82% | 157.00s | 136.93s | — |
| `xyce` | `builtin_cpp_bsim4` | `TIMEOUT` | — | 600.00s | — | `TIMEOUT` (exceeded 600s Phase 1 tight-tol timeout) |

**Bidirectional Pairwise Worst-Case `max(q_ab, q_ba)`**: `ngspice-47|ohmic` = `13.30%`

> **Neutral Attribution**: Observed with OSB's pinned adapters and container environment. Root cause remains unassigned; no upstream simulator defect is asserted.

**Standalone Container Reproducers** (using locked `deck_sha256` netlist + recipe):
```bash
python3 simulators/ngspice-47/run --deck tt09-tdc-rc-pex_ref.sp --raw out.raw --threads 8 --setting ref-a (tmax/2=2.5e-11s)
python3 simulators/ohmic/run --deck tt09-tdc-rc-pex_ref.sp --raw out.raw --threads 8 --setting default (tmax/2=2.5e-11s)
python3 simulators/xyce/run --deck tt09-tdc-rc-pex_ref.sp --raw out.raw --threads 1 --setting reltol-3e-5 (tmax/2=2.5e-11s)
```

<a id="og-ldo-c-pex"></a>
### `og-ldo-c-pex` — `ADMITTED_CORE`

- **Upstream**: `https://github.com/OGggggish/tt-ota-sky130` @ `553d1035c2bbfdd57c65163b1a749cda6f365e4c` (`sim/ldo_pex_closed.spice`)
- **License / Origin / Bucket**: `Apache-2.0` / `REAL_C_PEX` / `ANALOG_POWER` | **Org / Lineage**: `OGggggish` / `ogggggish/og-ldo-c-pex`
- **Locked `deck_sha256`**: `61ebc51b3149bd048340af75d7f6af7880dd4619893163e5b1d2092669643e12`

| Oracle | Backend | Phase 1 Status | Self-Conv `q` | Wall A (diag) | Wall B (diag) | Diagnostic |
| :--- | :--- | :---: | :---: | :---: | :---: | :--- |
| `ngspice-47` | `builtin_c_bsim4_plus_osdi` | `SELF_CONVERGED` | 7.83% | 68.02s | 70.89s | — |
| `ohmic` | `native_va_hdl` | `FAILED` | — | 1.17s | — | `SINGULAR_MATRIX_FLOATING_NODE` (no unique DC/tran solution at xldo.rst_n) |
| `xyce` | `builtin_cpp_bsim4` | `SELF_CONVERGED` | 8.05% | 81.70s | 82.69s | — |

**Bidirectional Pairwise Worst-Case `max(q_ab, q_ba)`**: `ngspice-47|xyce` = `3.46%`

> **Neutral Attribution**: Observed with OSB's pinned adapters and container environment. Root cause remains unassigned; no upstream simulator defect is asserted.

**Standalone Container Reproducers** (using locked `deck_sha256` netlist + recipe):
```bash
python3 simulators/ngspice-47/run --deck og-ldo-c-pex_ref.sp --raw out.raw --threads 8 --setting ref-a (tmax/2=1.25e-08s)
python3 simulators/ohmic/run --deck og-ldo-c-pex_ref.sp --raw out.raw --threads 8 --setting default (tmax/2=1.25e-08s)
python3 simulators/xyce/run --deck og-ldo-c-pex_ref.sp --raw out.raw --threads 1 --setting reltol-3e-5 (tmax/2=1.25e-08s)
```

<a id="fdda-cmfb-rc-pex"></a>
### `fdda-cmfb-rc-pex` — `ADMITTED_CORE`

- **Upstream**: `https://github.com/SkillSurf/os-ina-pso-smacd_2026` @ `3fa03c06c9364d66a3ef970bc5d78547d71fb412` (`SMACD%20Results/Simulations/pex.spice`)
- **License / Origin / Bucket**: `MIT` / `REAL_RC_PEX` / `ANALOG_POWER` | **Org / Lineage**: `SkillSurf` / `skillsurf/fdda-cmfb-rc-pex`
- **Locked `deck_sha256`**: `bd634bdc9453e54102a531c5d0e76f8f438e7658ed3d60c884d3c5dd006c006a`

| Oracle | Backend | Phase 1 Status | Self-Conv `q` | Wall A (diag) | Wall B (diag) | Diagnostic |
| :--- | :--- | :---: | :---: | :---: | :---: | :--- |
| `ngspice-47` | `builtin_c_bsim4_plus_osdi` | `SELF_CONVERGED` | 0.39% | 12.91s | 12.62s | — |
| `ohmic` | `native_va_hdl` | `SELF_CONVERGED` | 0.39% | 5.78s | 5.75s | — |
| `xyce` | `builtin_cpp_bsim4` | `FAILED` | — | 0.95s | — | `PARSE_UNRECOGNIZED_DEVICE_FIELD` (unrecognized inline comment token on capacitor line) |

**Bidirectional Pairwise Worst-Case `max(q_ab, q_ba)`**: `ngspice-47|ohmic` = `0.39%`

> **Neutral Attribution**: Observed with OSB's pinned adapters and container environment. Root cause remains unassigned; no upstream simulator defect is asserted.

**Standalone Container Reproducers** (using locked `deck_sha256` netlist + recipe):
```bash
python3 simulators/ngspice-47/run --deck fdda-cmfb-rc-pex_ref.sp --raw out.raw --threads 8 --setting ref-a (tmax/2=2.5e-08s)
python3 simulators/ohmic/run --deck fdda-cmfb-rc-pex_ref.sp --raw out.raw --threads 8 --setting default (tmax/2=2.5e-08s)
python3 simulators/xyce/run --deck fdda-cmfb-rc-pex_ref.sp --raw out.raw --threads 1 --setting reltol-3e-5 (tmax/2=2.5e-08s)
```

<a id="tt06-555-timer-rc-pex"></a>
### `tt06-555-timer-rc-pex` — `ADMITTED_CORE`

- **Upstream**: `https://github.com/vincentfusco/tt06_555` @ `80375f2c9988d4023712823f59fb9b666537b22a` (`xsch/ip/top/tt_um_vaf_555_timer/tt_um_vaf_555_timer_pex.spice`)
- **License / Origin / Bucket**: `Apache-2.0` / `REAL_RC_PEX` / `MIXED_SIGNAL_TIMING` | **Org / Lineage**: `vincentfusco` / `vincentfusco/tt06-555-timer-rc-pex`
- **Locked `deck_sha256`**: `2d51da68a5491b8567aaee53c0d45f0d42a86a29c7c8c461c52b8db186826088`

| Oracle | Backend | Phase 1 Status | Self-Conv `q` | Wall A (diag) | Wall B (diag) | Diagnostic |
| :--- | :--- | :---: | :---: | :---: | :---: | :--- |
| `ngspice-47` | `builtin_c_bsim4_plus_osdi` | `SELF_CONVERGED` | 6.33% | 35.04s | 42.09s | — |
| `ohmic` | `native_va_hdl` | `SELF_CONVERGED` | 5.39% | 33.82s | 28.78s | — |
| `xyce` | `builtin_cpp_bsim4` | `SELF_CONVERGED` | 6.28% | 87.60s | 70.56s | — |

**Bidirectional Pairwise Worst-Case `max(q_ab, q_ba)`**: `ngspice-47|ohmic` = `0.82%`, `ngspice-47|xyce` = `0.22%`, `ohmic|xyce` = `1.04%`

<a id="analog-compute-rc-pex"></a>
### `analog-compute-rc-pex` — `SINGLE_ORACLE`

- **Upstream**: `https://github.com/Low-Power-Circuits-IoT-Systems-Group/ttsky26d_analog_compute` @ `b7fb0a915687cccad01b7087bbe94b4d5e12023c` (`layout/top/pex/tt_um_pex_rc.spice`)
- **License / Origin / Bucket**: `Apache-2.0` / `REAL_RC_PEX` / `ANALOG_POWER` | **Org / Lineage**: `Low-Power-Circuits-IoT-Systems-Group` / `low-power-circuits-iot-systems-group/analog-compute-rc-pex`
- **Locked `deck_sha256`**: `a2d0177ab54ad2ded99f9ae236bf800065e78773046b8b6126e6f218e8255374`

| Oracle | Backend | Phase 1 Status | Self-Conv `q` | Wall A (diag) | Wall B (diag) | Diagnostic |
| :--- | :--- | :---: | :---: | :---: | :---: | :--- |
| `ngspice-47` | `builtin_c_bsim4_plus_osdi` | `SELF_CONVERGED` | 10.64% | 29.52s | 33.67s | — |
| `ohmic` | `native_va_hdl` | `FAILED` | — | 20.10s | — | `SINGULAR_MATRIX_FLOATING_NODE` (no unique DC/tran solution at xdut.a_23750_31147#) |
| `xyce` | `builtin_cpp_bsim4` | `FAILED` | — | 1.65s | — | `PARSE_UNRECOGNIZED_DEVICE_FIELD` (unrecognized inline comment token on capacitor line) |

> **Neutral Attribution**: Observed with OSB's pinned adapters and container environment. Root cause remains unassigned; no upstream simulator defect is asserted.

**Standalone Container Reproducers** (using locked `deck_sha256` netlist + recipe):
```bash
python3 simulators/ngspice-47/run --deck analog-compute-rc-pex_ref.sp --raw out.raw --threads 8 --setting ref-a (tmax/2=1e-06s)
python3 simulators/ohmic/run --deck analog-compute-rc-pex_ref.sp --raw out.raw --threads 8 --setting default (tmax/2=1e-06s)
python3 simulators/xyce/run --deck analog-compute-rc-pex_ref.sp --raw out.raw --threads 1 --setting reltol-3e-5 (tmax/2=1e-06s)
```

<a id="automx-cim-rc-pex"></a>
### `automx-cim-rc-pex` — `SINGLE_ORACLE`

- **Upstream**: `https://github.com/sscs-ose/sscs-ose-code-a-chip.github.io` @ `b19245437cc2435e1bb9a007f7e02c090e7f9088` (`ISSCC27/submitted_notebooks/AutoMX_CIM/physical/sky130/macro/automx_ternary_cim_4x4_core.pex.spice`)
- **License / Origin / Bucket**: `Apache-2.0` / `REAL_RC_PEX` / `DIGITAL_MEMORY_MUX` | **Org / Lineage**: `sscs-ose` / `sscs-ose/automx-cim-rc-pex`
- **Locked `deck_sha256`**: `3d4425cdc7dbf590f9ef99e57ddaa1725f6c17f54354fa5145ff7e36070827e1`

| Oracle | Backend | Phase 1 Status | Self-Conv `q` | Wall A (diag) | Wall B (diag) | Diagnostic |
| :--- | :--- | :---: | :---: | :---: | :---: | :--- |
| `ngspice-47` | `builtin_c_bsim4_plus_osdi` | `SELF_CONVERGED` | 9.19% | 34.95s | 31.10s | — |
| `ohmic` | `native_va_hdl` | `FAILED` | — | 0.50s | — | `SINGULAR_MATRIX_FLOATING_NODE` (no unique DC/tran solution at xdut.xpex_raw.r0) |
| `xyce` | `builtin_cpp_bsim4` | `FAILED` | — | 0.96s | — | `MATRIX_SETUP_ABORT` (aborted during matrix setup) |

> **Neutral Attribution**: Observed with OSB's pinned adapters and container environment. Root cause remains unassigned; no upstream simulator defect is asserted.

**Standalone Container Reproducers** (using locked `deck_sha256` netlist + recipe):
```bash
python3 simulators/ngspice-47/run --deck automx-cim-rc-pex_ref.sp --raw out.raw --threads 8 --setting ref-a (tmax/2=1e-11s)
python3 simulators/ohmic/run --deck automx-cim-rc-pex_ref.sp --raw out.raw --threads 8 --setting default (tmax/2=1e-11s)
python3 simulators/xyce/run --deck automx-cim-rc-pex_ref.sp --raw out.raw --threads 1 --setting reltol-3e-5 (tmax/2=1e-11s)
```

<a id="serdes-rx-5g-c-pex"></a>
### `serdes-rx-5g-c-pex` — `SINGLE_ORACLE`

- **Upstream**: `https://github.com/whitedeerpro-arch/serdes_sky130` @ `6b55602d6bdc8d7dd6eb177af5ca24cd5ce87e57` (`analog/rx/cmos_rx/layout/variants/rx_top_5g_pdk/serdes_rx_cmos_top_5g_pdk_pex.spice`)
- **License / Origin / Bucket**: `MIT` / `REAL_C_PEX` / `RF_BICMOS_PLL` | **Org / Lineage**: `whitedeerpro-arch` / `whitedeerpro-arch/serdes_sky130`
- **Locked `deck_sha256`**: `b859fd9de74af6781f63a98cd7a4b09d18576b5b1783a21ae3d4fa1661044ce2`

| Oracle | Backend | Phase 1 Status | Self-Conv `q` | Wall A (diag) | Wall B (diag) | Diagnostic |
| :--- | :--- | :---: | :---: | :---: | :---: | :--- |
| `ngspice-47` | `builtin_c_bsim4_plus_osdi` | `SELF_DIVERGED` | 22.74% | 120.78s | 182.03s | — |
| `ohmic` | `native_va_hdl` | `SELF_CONVERGED` | 10.73% | 176.98s | 138.61s | — |
| `xyce` | `builtin_cpp_bsim4` | `SELF_DIVERGED` | 21.80% | 486.91s | 450.23s | — |

| Pair | Node | `t_peak` | RMSE % Gate | Peak % Gate | Supply % Gate |
| :--- | :--- | :---: | :---: | :---: | :---: |
| `ngspice-47 vs ohmic` | `v(ctle_n)` | `5.0856e-09s` | `2.61%` | `5.73%` | `0.36%` |
| `ngspice-47 vs ohmic` | `v(ctle_p)` | `3.30574e-09s` | `2.64%` | `6.08%` | `0.36%` |
| `ngspice-47 vs ohmic` | `v(wclk)` | `1.6705e-08s` | `0.73%` | `4.39%` | `0.36%` |
| `ngspice-47 vs xyce` | `v(ctle_n)` | `3.15969e-09s` | `232.53%` | `214.82%` | `22.23%` |
| `ngspice-47 vs xyce` | `v(ctle_p)` | `3.30764e-09s` | `234.07%` | `233.25%` | `22.23%` |
| `ngspice-47 vs xyce` | `v(wclk)` | `1.27415e-08s` | `617.91%` | `1111.34%` | `22.23%` |
| `ohmic vs xyce` | `v(ctle_n)` | `3.16029e-09s` | `232.92%` | `216.68%` | `21.91%` |
| `ohmic vs xyce` | `v(ctle_p)` | `3.30574e-09s` | `234.41%` | `238.18%` | `21.91%` |
| `ohmic vs xyce` | `v(wclk)` | `1.27408e-08s` | `617.87%` | `1111.98%` | `21.91%` |

> **Neutral Attribution**: Observed with OSB's pinned adapters and container environment. Root cause remains unassigned; no upstream simulator defect is asserted.

**Standalone Container Reproducers** (using locked `deck_sha256` netlist + recipe):
```bash
python3 simulators/ngspice-47/run --deck serdes-rx-5g-c-pex_ref.sp --raw out.raw --threads 8 --setting ref-a (tmax/2=5e-12s)
python3 simulators/ohmic/run --deck serdes-rx-5g-c-pex_ref.sp --raw out.raw --threads 8 --setting default (tmax/2=5e-12s)
python3 simulators/xyce/run --deck serdes-rx-5g-c-pex_ref.sp --raw out.raw --threads 1 --setting reltol-3e-5 (tmax/2=5e-12s)
```

<a id="csdac255-rc-pex"></a>
### `csdac255-rc-pex` — `ADMITTED_CORE`

- **Upstream**: `https://github.com/algofoogle/ttsky25a-vga-matrix-dac` @ `db67d34b2c69c0b4fad627fb4d4716329097122d` (`mag/csdac255.sim.spice`)
- **License / Origin / Bucket**: `Apache-2.0` / `REAL_RC_PEX` / `DATA_CONVERTER` | **Org / Lineage**: `algofoogle` / `algofoogle/ttsky25a-vga-matrix-dac`
- **Locked `deck_sha256`**: `be341889591ecb173c62c9d532230cecfc933d738104c1694dc7be25456ed244`

| Oracle | Backend | Phase 1 Status | Self-Conv `q` | Wall A (diag) | Wall B (diag) | Diagnostic |
| :--- | :--- | :---: | :---: | :---: | :---: | :--- |
| `ngspice-47` | `builtin_c_bsim4_plus_osdi` | `SELF_CONVERGED` | 8.31% | 157.85s | 186.74s | — |
| `ohmic` | `native_va_hdl` | `SELF_CONVERGED` | 7.96% | 126.52s | 112.92s | — |
| `xyce` | `builtin_cpp_bsim4` | `TIMEOUT` | — | 600.10s | — | `TIMEOUT` (exceeded 600s Phase 1 tight-tol timeout) |

**Bidirectional Pairwise Worst-Case `max(q_ab, q_ba)`**: `ngspice-47|ohmic` = `10.67%`

> **Neutral Attribution**: Observed with OSB's pinned adapters and container environment. Root cause remains unassigned; no upstream simulator defect is asserted.

**Standalone Container Reproducers** (using locked `deck_sha256` netlist + recipe):
```bash
python3 simulators/ngspice-47/run --deck csdac255-rc-pex_ref.sp --raw out.raw --threads 8 --setting ref-a (tmax/2=1e-09s)
python3 simulators/ohmic/run --deck csdac255-rc-pex_ref.sp --raw out.raw --threads 8 --setting default (tmax/2=1e-09s)
python3 simulators/xyce/run --deck csdac255-rc-pex_ref.sp --raw out.raw --threads 1 --setting reltol-3e-5 (tmax/2=1e-09s)
```

<a id="its-10b-tadc-c-pex"></a>
### `its-10b-tadc-c-pex` — `NO_ORACLE`

- **Upstream**: `https://github.com/mthudaa/its_10b_tadc` @ `fb91c758ed92b6401689c4372a3635bffbd424ec` (`mag/tt_um_tsar_adc.pex.spice`)
- **License / Origin / Bucket**: `Apache-2.0` / `REAL_C_PEX` / `DATA_CONVERTER` | **Org / Lineage**: `mthudaa` / `mthudaa/its_10b_tadc`
- **Locked `deck_sha256`**: `1e0aadd95eee2d13a344cb146b8172bbbd4357704bbb7bb8704238d1e7917f2f`

| Oracle | Backend | Phase 1 Status | Self-Conv `q` | Wall A (diag) | Wall B (diag) | Diagnostic |
| :--- | :--- | :---: | :---: | :---: | :---: | :--- |
| `ngspice-47` | `builtin_c_bsim4_plus_osdi` | `SELF_DIVERGED` | 120.58% | 192.57s | 265.54s | — |
| `ohmic` | `native_va_hdl` | `SELF_DIVERGED` | 117.70% | 188.59s | 171.43s | — |
| `xyce` | `builtin_cpp_bsim4` | `FAILED` | — | 4.25s | — | `PARSE_UNRECOGNIZED_DEVICE_FIELD` (unrecognized inline comment token on capacitor line) |

> **Neutral Attribution**: Observed with OSB's pinned adapters and container environment. Root cause remains unassigned; no upstream simulator defect is asserted.

**Standalone Container Reproducers** (using locked `deck_sha256` netlist + recipe):
```bash
python3 simulators/ngspice-47/run --deck its-10b-tadc-c-pex_ref.sp --raw out.raw --threads 8 --setting ref-a (tmax/2=2.5e-10s)
python3 simulators/ohmic/run --deck its-10b-tadc-c-pex_ref.sp --raw out.raw --threads 8 --setting default (tmax/2=2.5e-10s)
python3 simulators/xyce/run --deck its-10b-tadc-c-pex_ref.sp --raw out.raw --threads 1 --setting reltol-3e-5 (tmax/2=2.5e-10s)
```

<a id="sensor-decoder-rc-pex"></a>
### `sensor-decoder-rc-pex` — `ORACLE_DISPUTED`

- **Upstream**: `https://github.com/Elettronica-UnivAQ/tt10-Programmable-threshold-voltage-sensor` @ `7099c726dada05830b3cd844ff6833df582aaded` (`mag/decoder_p.sim.spice`)
- **License / Origin / Bucket**: `Apache-2.0` / `REAL_RC_PEX` / `MIXED_SIGNAL_TIMING` | **Org / Lineage**: `Elettronica-UnivAQ` / `elettronica-univaq/tt10-sensor-decoder`
- **Locked `deck_sha256`**: `b02d70c3a1f7fbabac5e3a6135af95b63e3754309dd6711868b2820d000300df`

| Oracle | Backend | Phase 1 Status | Self-Conv `q` | Wall A (diag) | Wall B (diag) | Diagnostic |
| :--- | :--- | :---: | :---: | :---: | :---: | :--- |
| `ngspice-47` | `builtin_c_bsim4_plus_osdi` | `SELF_CONVERGED` | 7.48% | 59.84s | 58.50s | — |
| `ohmic` | `native_va_hdl` | `SELF_CONVERGED` | 4.42% | 44.62s | 41.04s | — |
| `xyce` | `builtin_cpp_bsim4` | `SELF_CONVERGED` | 1.49% | 142.36s | 107.90s | — |

**Bidirectional Pairwise Worst-Case `max(q_ab, q_ba)`**: `ngspice-47|ohmic` = `6.90%`, `ngspice-47|xyce` = `27.96%`, `ohmic|xyce` = `27.72%`

> **Neutral Attribution**: Observed with OSB's pinned adapters and container environment. Root cause remains unassigned; no upstream simulator defect is asserted.

**Standalone Container Reproducers** (using locked `deck_sha256` netlist + recipe):
```bash
python3 simulators/ngspice-47/run --deck sensor-decoder-rc-pex_ref.sp --raw out.raw --threads 8 --setting ref-a (tmax/2=2.5e-11s)
python3 simulators/ohmic/run --deck sensor-decoder-rc-pex_ref.sp --raw out.raw --threads 8 --setting default (tmax/2=2.5e-11s)
python3 simulators/xyce/run --deck sensor-decoder-rc-pex_ref.sp --raw out.raw --threads 1 --setting reltol-3e-5 (tmax/2=2.5e-11s)
```

<a id="r2rvc-hv-rc-pex"></a>
### `r2rvc-hv-rc-pex` — `SINGLE_ORACLE`

- **Upstream**: `https://github.com/Ahmed-Reda-SILO/tt_um_armohamed_r2rvc` @ `78ee435648fa43445906787f7a055de83f1d2844` (`spice/tt_um_armohamed_r2rvc_rc_pex.spice`)
- **License / Origin / Bucket**: `Apache-2.0` / `REAL_RC_PEX` / `ANALOG_POWER` | **Org / Lineage**: `Ahmed-Reda-SILO` / `ahmed-reda-silo/tt_um_armohamed_r2rvc`
- **Locked `deck_sha256`**: `02fca29cc64fc79df8333aa82e8e87ec458af8fd10781f5a3e18142a3bae3bef`

| Oracle | Backend | Phase 1 Status | Self-Conv `q` | Wall A (diag) | Wall B (diag) | Diagnostic |
| :--- | :--- | :---: | :---: | :---: | :---: | :--- |
| `ngspice-47` | `builtin_c_bsim4_plus_osdi` | `SELF_CONVERGED` | 0.30% | 25.04s | 25.31s | — |
| `ohmic` | `native_va_hdl` | `FAILED` | — | 0.57s | — | `SINGULAR_MATRIX_FLOATING_NODE` (no unique DC/tran solution at xdut.r1a) |
| `xyce` | `builtin_cpp_bsim4` | `FAILED` | — | 1.06s | — | `MATRIX_SETUP_ABORT` (aborted during matrix setup) |

> **Neutral Attribution**: Observed with OSB's pinned adapters and container environment. Root cause remains unassigned; no upstream simulator defect is asserted.

**Standalone Container Reproducers** (using locked `deck_sha256` netlist + recipe):
```bash
python3 simulators/ngspice-47/run --deck r2rvc-hv-rc-pex_ref.sp --raw out.raw --threads 8 --setting ref-a (tmax/2=1e-08s)
python3 simulators/ohmic/run --deck r2rvc-hv-rc-pex_ref.sp --raw out.raw --threads 8 --setting default (tmax/2=1e-08s)
python3 simulators/xyce/run --deck r2rvc-hv-rc-pex_ref.sp --raw out.raw --threads 1 --setting reltol-3e-5 (tmax/2=1e-08s)
```

<a id="guitar-pedal-rc-pex"></a>
### `guitar-pedal-rc-pex` — `ADMITTED_CORE`

- **Upstream**: `https://github.com/nanikgeorge/IntegratedGuitarPedal` @ `e67678f8421e0f0976a94ae9b18da3b47a0e492f` (`mag/guitpedal_flat.spice`)
- **License / Origin / Bucket**: `Apache-2.0` / `REAL_RC_PEX` / `ANALOG_POWER` | **Org / Lineage**: `nanikgeorge` / `nanikgeorge/integratedguitarpedal`
- **Locked `deck_sha256`**: `ede9f10785700604c521491d23d970db6bb0b0fabfb61f2625598880faaab468`

| Oracle | Backend | Phase 1 Status | Self-Conv `q` | Wall A (diag) | Wall B (diag) | Diagnostic |
| :--- | :--- | :---: | :---: | :---: | :---: | :--- |
| `ngspice-47` | `builtin_c_bsim4_plus_osdi` | `SELF_CONVERGED` | 0.14% | 33.20s | 33.27s | — |
| `ohmic` | `native_va_hdl` | `SELF_CONVERGED` | 0.14% | 12.42s | 23.04s | — |
| `xyce` | `builtin_cpp_bsim4` | `SELF_CONVERGED` | 0.12% | 33.83s | 33.94s | — |

**Bidirectional Pairwise Worst-Case `max(q_ab, q_ba)`**: `ngspice-47|ohmic` = `0.14%`, `ngspice-47|xyce` = `0.89%`, `ohmic|xyce` = `0.96%`

<a id="vco-adc-c-pex"></a>
### `vco-adc-c-pex` — `STATIC_REJECTED`

- **Upstream**: `https://github.com/Arcadia-1/tt-vco-adc` @ `238a0b2859ed79e4d715a2f8213fe9b6c357bdf5` (`design/verify/tt_um_arcadia1_vco_adc_pex.spice`)
- **License / Origin / Bucket**: `Apache-2.0` / `REAL_C_PEX` / `DATA_CONVERTER` | **Org / Lineage**: `Arcadia-1` / `arcadia-1/tt-vco-adc`
- **Locked `deck_sha256`**: `e65b85a9ad74ef66e133c8fa55c939ddb33a5eaf15eebc1adb9a96ae178dfa3c`
- **Static Rejection Reason**: Requires sky130_fd_pr__special_nfet_01v8 (not included in standard sky130.lib.spice Core PDK subset).

<a id="yatsuhashi-classe-rc-pex"></a>
### `yatsuhashi-classe-rc-pex` — `STATIC_REJECTED`

- **Upstream**: `https://github.com/AL-255/Project-Yatsuhashi-Chip1` @ `c713c008103c06271b7669e6ba5518a8a21bae57` (`mag/CLASSE/cascode_complete_3_flat.spice`)
- **License / Origin / Bucket**: `Apache-2.0` / `REAL_RC_PEX` / `RF_BICMOS_PLL` | **Org / Lineage**: `AL-255` / `al-255/project-yatsuhashi-chip1`
- **Locked `deck_sha256`**: `e3fc8e8d945dc961ba8842a0e6897accdf633dec46cf4d28abee07343b4c7657`
- **Static Rejection Reason**: Upstream Magic ext2spice scale mismatch (w=3e+07u l=500000u = 30m FETs) and flat non-subckt netlist.
