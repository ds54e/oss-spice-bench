<!-- SPDX-License-Identifier: Apache-2.0 -->

# `oss-spice-bench v0.4.0` — Release Notes & Provenance

- **Release Tag**: `v0.4.0` (first clean SemVer release under the `osb/4` Equal-Simulator Architecture)
- **Frozen Execution Commit SHA**: `3a5df745943f4496329c99b77483238a9fb794f7`
- **Common 8-Engine Public Cutoff**: `2027-01-02T06:28:12Z` (every simulator pinned to its latest public release/commit at that single timestamp; published verbatim regardless of outcome)
- **Platform & Uniform Toolchain**: AWS `m8a.2xlarge` (`ap-northeast-1`, AMD EPYC 9R45 Zen 5, 8 vCPU, 32 GiB RAM, `SwapTotal == 0`, `6 GiB` tmpfs scratch), Ubuntu 24.04 (`ubuntu:24.04@sha256:2cdbdced2e493da98397988c0b9d4da21e8d4e4294a9bda51ee17d2df95e246a`), `gcc-14`/`g++-14`/`gfortran-14` (`-O3 -g0 -march=native`), `Rust 1.101.0` (`-C target-cpu=native`), `OpenVAF-Reloaded v24.0.2mob` OSDI 0.4.
- **Host Stability & Verification**: `0/10` `HOST_UNSTABLE` across all 12 AWS `m8a.2xlarge` VMs (`calib v3` CPU-pinned `MADV_NOHUGEPAGE` probe; `anon_hugepages_kb = 0` on every VM), `0` `RECOMMENDED` `WRONG_ANSWER` across both suites (`2` `DEFAULT` `WRONG_ANSWER` in `ihp-core-v0.4`; `0` in `sky130-large-v0.4`), and 100% byte-identical deterministic replay via `python3 -m osb replay`:
  - `results/v0.4/ihp-core/`: `OSB4_REPLAY_OK: byte-identical match (8 decks, sha=a1078feef2fe)`
  - `results/v0.4/sky130-large/`: `OSB4_REPLAY_OK: byte-identical match (2 decks, sha=399ea81a7dc3)`

---

## 1. Suite 1 — IHP SG13G2 Core (`ihp-core-v0.4`)

- **Report**: [`ihp-core/SUMMARY.md`](ihp-core/SUMMARY.md) | [`ihp-core/STATIC_AUDIT.md`](ihp-core/STATIC_AUDIT.md) | [`ihp-core/consensus_report.json`](ihp-core/consensus_report.json)
- **Decks**: `8` org-disjoint Clean-DC real-PEX IHP SG13G2 circuits (`Zero-All` admitted, `4` interleaved AWS VMs).
- **Roster (`4` independent solver lineages, `2` compact-model backends)**: `ngspice-47` (`openvaf-r-osdi`), `ohmic v0.5.0` (`ohmic-native-hdl`), `electronsim v0.1.3` (`openvaf-r-osdi`), `zams v0.82.0` (`openvaf-r-osdi`).
- **Consensus Breakdown (`5` `STRONG_CONSENSUS`, `1` `PROVISIONAL_CONSENSUS`, `2` `UNSCORED`)**:
  - **Headline (`5/5` `STRONG_CONSENSUS`, all `4s/2m`, Phase-A `REFERENCE` pairwise `max_q = 0.00037–0.04428 <= 0.20`)**:
    - Coverage & Accuracy: `electronsim v0.1.3` (`5/5` `RECOMMENDED`, `5/5` `DEFAULT`, `0` `WRONG_ANSWER`), `zams v0.82.0` (`5/5` `RECOMMENDED`, `5/5` `DEFAULT`, `0` `WRONG_ANSWER`), `ngspice-47` (`5/5` `RECOMMENDED`, `4/5` `DEFAULT`, `0` `RECOMMENDED` / `1` `DEFAULT` `WRONG_ANSWER` on `ihp-ttihp-delay-rc-pex` [`q = 2.612`]), `ohmic v0.5.0` (`5/5` `RECOMMENDED`, `4/5` `DEFAULT`, `0` `RECOMMENDED` / `1` `DEFAULT` `WRONG_ANSWER` on `ihp-rfid-clk-ext-rc-pex` [`q = 1.323`]).
    - Symmetric Identical-PASS-Set Pairwise Speedups (`5/5` common `STRONG_CONSENSUS` decks; zero privileged `1.0x` anchor; §2 parenthetical ratios are relative to each deck's neutral median `neutral_baseline_s`):
      - `ngspice-47`: `1.36x` vs `electronsim`, `1.70x` vs `ohmic`, `3.36x` vs `zams`
      - `electronsim`: `0.73x` vs `ngspice-47`, `1.25x` vs `ohmic`, `2.46x` vs `zams`
      - `ohmic`: `0.59x` vs `ngspice-47`, `0.80x` vs `electronsim`, `1.97x` vs `zams`
      - `zams`: `0.30x` vs `ngspice-47`, `0.41x` vs `electronsim`, `0.51x` vs `ohmic`
  - **Provisional (`1` deck, `2` lineages)**: `ihp-radar-vco-rc-pex` (`ohmic` `2.42s`, `ngspice-47` `2.70s`, Phase-A pairwise `q = 0.0165`; `electronsim` and `zams` crashed).
  - **Unscored Diagnostics (`2` decks)**:
    - `ihp-analog-ring-c-pex` (`SINGLE_SOLVER`): Phase-A disagreement triggered `tmax/2` self-convergence; `electronsim` passed (`VOTED`), while both `ngspice-47` and `ohmic` failed `tmax/2` self-convergence (`SELF_UNSTABLE`, despite pre-filter `q = 0.178`) and `zams` crashed, leaving only one self-converged lineage.
    - `ihp-oa-gnss-lna-rc-pex` (`NO_CONVERGENCE`): In Phase A (`reltol-3e-5`), `electronsim`, `ngspice-47`, and `ohmic` crashed and `zams` timed out (`300.1s`); in Phase C (`RECOMMENDED`), `ngspice-47` finished (`4.5s`, `UNSCORED_NO_CONSENSUS`), `electronsim` and `ohmic` crashed, and `zams` timed out (`300.1s`).

## 2. Suite 2 — SKY130 Large v1 (`sky130-large-v0.4`)

- **Report**: [`sky130-large/SUMMARY.md`](sky130-large/SUMMARY.md) | [`sky130-large/STATIC_AUDIT.md`](sky130-large/STATIC_AUDIT.md) | [`sky130-large/consensus_report.json`](sky130-large/consensus_report.json)
- **Decks**: `2` org-disjoint real RC-PEX SKY130 Large circuits (`23.4k`–`38.5k` nodes, `Zero-All` admitted, split-phase `8` AWS VMs merged via `osb merge-large`; `0` `RECOMMENDED` and `0` `DEFAULT` `WRONG_ANSWER`).
- **Roster (`7` engines, `6` independent solver lineages)**: `ngspice-47`, `neospice v0.3.1` (shares `ucb-spice3-c` lineage with `ngspice-47`), `xyce 7.10.0`, `ohmic v0.5.0`, `sumac v0.1.1`, `sansho v0.1.0`, `zams v0.82.0`.
- **Consensus Breakdown (`0` `STRONG_CONSENSUS`, `1` `PROVISIONAL_CONSENSUS`, `1` `UNSCORED`)**:
  - **Provisional (`sky-ook-rx-rc-pex`, 23.4k nodes, 433.92 MHz OOK RX)**: `ohmic v0.5.0` **`66.15s`** and `ngspice-47` **`90.72s`** formed 2-lineage `PROVISIONAL_CONSENSUS` (Phase-A pairwise `q = 0.0260`, `L=1`), and `xyce 7.10.0` passed at **`757.44s`** (`L=2`). `neospice`, `sansho`, `sumac`, and `zams` crashed in `RECOMMENDED` mode. In `DEFAULT` mode (`consensus_report.json`), `ohmic` (`31.92s`), `sumac` (`48.93s`), `ngspice-47` (`75.44s`), and `xyce` (`1394.95s`) achieved `PASS_PROVISIONAL`, while `neospice`, `sansho`, and `zams` crashed.
  - **Unscored Diagnostic (`sky-vga-core-12t-rc-pex`, 38.5k nodes, ISSCC27 subthreshold VGA)**: Classified `CONTESTED_ORACLE` under `osb/4` equal-simulator rules. Two self-converged camps disagreed by `q = 8.72 > 0.20` — `{ohmic, ucb-spice3-c}` (`ohmic` `10.4s`, `ngspice-47` `37.4s`, `neospice` `49.5s`, internal pairwise `q <= 0.0036`) vs `sandia-xyce` (`xyce` `64.8s`) — so neither camp is privileged as ground truth. `sansho`, `sumac`, and `zams` crashed in `RECOMMENDED` mode (`sansho` and `sumac` finished `UNSCORED_NO_CONSENSUS` in `DEFAULT` mode; `zams` crashed).

## 3. Pinned 8-Engine Cutoff Inventory (`2027-01-02T06:28:12Z`)

| Engine | Version / Tag | Pinned Commit / Tarball SHA | SPDX License | Solver Lineage |
| :--- | :--- | :--- | :--- | :--- |
| `ngspice-47` | `47` | `894e649651f1838a` (tarball SHA-256) | `BSD-3-Clause` | `ucb-spice3-c` |
| `neospice` | `v0.3.1` | `4d0ebe625890` | `MIT` | `ucb-spice3-c` |
| `xyce` | `Release-7.10.0` | `a592a42ae747` | `GPL-3.0-only` | `sandia-xyce` |
| `ohmic` | `v0.5.0` | `b8fb2060ec61` | `Apache-2.0` | `ohmic` |
| `sumac` | `v0.1.1` | `6195b1ab88ca` | `MPL-2.0` | `sumac` |
| `sansho` | `v0.1.0` | `6a93cecef9ce` | `Apache-2.0` | `sansho` |
| `zams` | `v0.82.0` | `f413b8932e3c` | `Apache-2.0` | `zams` |
| `electronsim` | `v0.1.3` | `de37b344b82c` | `MIT` | `electronsim` |

## 4. Reproducing Verification Offline

```bash
# Verify sealed SHA-256 inventory
(cd results/v0.4 && sha256sum -c CHECKSUMS.sha256)

# Byte-identical deterministic replay of both published suites
python3 -m osb replay --inputs results/v0.4/ihp-core/replay_inputs.json --published-dir results/v0.4/ihp-core
python3 -m osb replay --inputs results/v0.4/sky130-large/replay_inputs.json --published-dir results/v0.4/sky130-large
```
