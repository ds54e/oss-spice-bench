<!-- SPDX-License-Identifier: Apache-2.0 -->

# `ngspice-aug` (`s179`) — Condition 1–4 Qualification Evidence

- **Repository**: `https://github.com/sawmacharles/ngspice_augmentation-src`
- **Pinned Tag / Commit SHA**: `s179` (`4c3642cf5d7412b9893521d1c0646a5d83cbd107`)
- **Upstream Base**: `aaba50ba3f49` (`ngspice pre-master-48`)
- **Solver Lineage**: `ucb-spice3-c` (`designated_lineage_voter = false`; shares 1 consensus vote with `ngspice-47`)
- **Seating (`v0.5+` Option A)**: Primary Roster seat #2 on `IHP SG13G2` (`3/3` frozen `ihp-core-v0.4` decks PASS → Condition 1–4 qualified; `ngspice-47` + `ngspice-aug` = 2 `ucb-spice3-c` seats `<= 2` cap); `Supported` tier on `SKY130A` (Condition 1–3 passed; Condition 4 `>= 2` SKY130 Core PASS pending before `Supported-Queued` promotion, while preserving incumbent `ngspice-47` + `neospice` on Primary).

## Condition 1 — Source-Diff License & Default-Drift Audit
- **+30.9k LOC diff scan (`aaba50ba3f49..4c3642cf5d74`)**: Bundled SuiteSparse (`KLU`/`BTF` `LGPL-2.1-or-later`, `AMD`/`COLAMD`/`SuiteSparse_config` `BSD-3-Clause`), upstream `mos6acld.c`/`mos6pzld.c` (`BSD-3-Clause`), and clean-room C/header additions (`stban.c`, `stbaskq.c`, `stbsetp.c`, `pacshoot.c`, `psseigen.c`, `pssenv.c`, `pssshoot.c`, `klu_compat.c`, `capflat.h`). Zero non-OSI files found.
- **Default parameter audit**:
  - **Tolerance / shunt defaults**: ZERO modifications to `gmin`, `gshunt`, `rshunt`, `cshunt`, `reltol`, `abstol`, `vntol`, `chgtol`, `trtol`, `method`, `maxord`, or `bypass`.
  - **Solver-selection default disclosure**: `s179` enables `autoklu` by default on circuits with `>= 2,000` nodes (disclosed transparently; `osb/4` `RECOMMENDED` and `REFERENCE` profiles already explicitly select `option klu` on both `ngspice-47` and `ngspice-aug`).
- **OSDI compatibility**: Consumes uniform `OpenVAF-Reloaded v24.0.2mob` OSDI 0.4 modules unmodified (mounted at runtime by `osb/guest.py`, identical to `ngspice-47`).

## Condition 2 — Uniform Source Build
- Builds unmodified from pinned 40-char SHA under uniform `gcc-14` (`-O3 -g0 -march=native --enable-klu --enable-openmp --disable-debug --without-x`), zero patches, zero `-ffast-math`/`-Ofast`.

## Condition 3 & 4 — High-Z Canary, ON/OFF Toggle Parity & `>= 2` Frozen Core Decks
- **High-Z Charge-Hold Canary**:
  - `default` (optimizations ON): **PASS** (`droop_v = 8.882e-16 V`)
  - `toggles-OFF` (`NGSPICE_FLATB=0 CAPBASE=0 CAPFLAT=0`): **PASS** (`droop_v = 8.882e-16 V`)
- **IHP SG13G2 (uniform `OpenVAF-Reloaded v24.0.2mob` OSDI 0.4, frozen `ihp-core-v0.4` decks; `osb/4` agreement threshold `q <= 0.20`)**:
  - `ihp-433-qpsk-dac-rc-pex`: `reltol-3e-5` `q_vs_ng47 = 0.000001` (`<= 0.20`); `klu-1e-4` ON vs OFF `q = 2.84e-09` (identical 273 timepoints)
  - `ihp-fpll-charge-pump-rc-pex`: `reltol-3e-5` `q_vs_ng47 = 0.000000` (`<= 0.20`, identical 748 timepoints); `klu-1e-4` `q_vs_ng47ref = 0.001873`
  - `ihp-ttihp-delay-rc-pex`: `reltol-3e-5` `q_vs_ng47 = 0.028708` (`<= 0.20`)
- **SKY130A (frozen `sky-vga-core-12t-rc-pex`, 38.5k nodes)**:
  - `klu-1e-4` ON vs OFF `q = 3.82e-09` (identical 212 timepoints; `q_vs_ng47ref = 0.008655`).
