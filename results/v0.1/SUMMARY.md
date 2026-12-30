<!-- SPDX-License-Identifier: CC-BY-4.0 -->

# oss-spice-bench v0.1 Canonical Results (`v01-canonical-01`)

> Maintained by the Zams author with AI assistance. All results below are published verbatim as measured on AWS `c8a.2xlarge`, regardless of outcome (passes, crashes, accuracy failures, quarantines, and noise flags).

## Provenance

- **Freeze tag / commit**: `manifest-freeze-v0.1` (`ec1fca77d879165c35d2d032157735963b14047c`)
- **Manifest SHA-256**: `4e579d82858d99d787ca07f96cb2788a01ef75bf04810a3175ecb7af293bc58b`
- **AWS instance**: `c8a.2xlarge` (`i-09601dfcb2b7fa78a`, `ap-northeast-1`, AMI `ami-07fdaa95eb85dd108`, `MemoryMax=12G`, `SwapTotal=0`)
- **Simulators**: `ngspice-47` (`KLU + OpenMP`) vs `Zams v0.61.0` (`bsim4_ecl.osdi`)
- **Raw observations**: [v01-canonical-01/](v01-canonical-01/) (190 JSON rows, `parity.json`, `quarantine.json`, [report.md](v01-canonical-01/report.md))

## Key Findings (Honest Summary)

1. **Step-0 Parity (`parity.json`)**:
   - `nfet_01v8`, `pfet_01v8`, `res_high_po_0p35`, `res_high_po`, `cap_mim_m3_1`, `cap_var_lvt`: **PASS**.
   - `res_generic_po`: **FAILED** on `Zams v0.61.0` (`process exit 3`). Per v0.1 protocol, the two decks referencing `res_generic_po` (`jku-adc-bridge` [KNOWN], `caravel-ring-osc` [UNSEEN]) were **`QUARANTINED`** (`INCONCLUSIVE`) prior to scoring.
   - *Note*: Separate post-freeze investigation identified an upstream `ngspice-47` `.ac` real-part discrepancy on nonlinear `res_high_po_0p35` (`KNOWN_REF_BUG`, unaffected in v0.1 because none of the six decks directly instantiate `res_high_po_0p35`; v0.2 adopts DC central finite-difference `dI/dV`).
2. **Default Settings (`ngspice klu-1e-3` vs `Zams v0.61.0 default`)**:
   - `ngspice-47` (`klu-1e-3`) scored **`WRONG`** on 3 of 4 runnable decks (`jku-cdac-12b-pex`, `openram-1k-sram`, `tt09-tdc-rc-pex`), passing only `embelon-opamp-pex`.
   - `Zams v0.61.0` (`default`) **`PASS`**ed `jku-cdac-12b-pex` (1T `688.2 s`, 8T `409.2 s`) and **`CRASH`**ed on `embelon-opamp-pex` (`exit 4`, `0.8 s`), `openram-1k-sram` (`exit 3`, `26.6 s`), and `tt09-tdc-rc-pex` (`exit 4`, `146–215 s`).
3. **Global Qualified (`ngspice klu-1e-4` vs `Zams v0.61.0 ax`)**:
   - `jku-cdac-12b-pex`: Both **`PASS`**. `ngspice / Zams` = **`0.213×`** at 1T (`135.4 s` vs `634.7 s`) and **`0.181×`** at 8T (`67.7 s` vs `374.1 s`) — i.e., `Zams v0.61.0` was 4.7×–5.5× slower than `ngspice-47` on this deck.
   - `embelon-opamp-pex`, `openram-1k-sram`, `tt09-tdc-rc-pex`: `ngspice-47` (`klu-1e-4`) **`PASS`**ed all three at 1T (`49.3 s`, `1192.8 s`, `94.5 s`); at 8T `openram-1k-sram` (`703.0 s`) and `tt09-tdc-rc-pex` (`68.9 s`) were flagged **`NOISY`** (`stream_triad_gbs` calibration drift >10%). `Zams v0.61.0` (`ax`) **`CRASH`**ed on all three (`exit 3`/`4`).
4. **Page 2 — `ngspice-47` 8T Solve-Only Admission**:
   - `openram-1k-sram`: `265.591 s` (heavy)
   - `jku-cdac-12b-pex`: `48.6375 s` (medium)
   - `tt09-tdc-rc-pex`: `31.9579 s` (medium)
   - `embelon-opamp-pex`: `24.8596 s` (medium)

## Next Steps

- Apply `v0.1.1` harness updates (reference caching, `MINOR_REFRESH`, `1T == 4T == 8T` 0-ULP badge, `bench.result/2`) and run an official refresh for newer `Zams` releases (latest published: `v0.66.0`).
