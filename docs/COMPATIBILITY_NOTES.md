<!-- SPDX-License-Identifier: Apache-2.0 -->

# SKY130A Compatibility & Methodology Notes (`v0.2`)

> **Public-First Parity Policy**: This document is published in `oss-spice-bench` **before** `manifest-freeze-v0.2` so every simulator maintainer and external reviewer sees the exact same compatibility findings on the public `KNOWN` cohort. No engine receives private or advance disclosure; `UNSEEN` holdout decks are never inspected by or disclosed to any contestant prior to freeze.
>
> **Unmodified Official PDK Policy**: `oss-spice-bench` runs the official upstream `ciel` SKY130A release (`sky130-fa87f8f4bbcc7255b6f0c0fb506960f531ae2392`) **without patching PDK model files**. Compatibility workarounds are never injected into the PDK or benchmark decks.

---

## 1. Official SKY130A `res_generic_po` Missing Braces (Line 134)

- **File**: `sky130A/libs.tech/ngspice/corners/tt/../../models/r+c/sky130_fd_pr__model__r+c.model.spice` (line 134)
- **Observed upstream syntax**:
  - Line 134 defines `.model sky130_fd_pr__res_generic_po r ... tc1r=tc1rsgpu tc2r=tc2rsgpu rsh=rp1 dw="-tol_poly/2-poly_dw/2"` using bare parameter identifiers (`tc1rsgpu`, `tc2rsgpu`, `rp1`) and an unbraced quoted expression `dw="-tol_poly/2-poly_dw/2"` without `{...}` (scanning all 182 files under `sky130A/libs.tech/ngspice` confirms this is the sole occurrence).
- **Important semantic divergence (`ngspice-47` silent ignore vs faithful `dw` evaluation)**:
  - In `ngspice-47` (both plain and `set ngbehavior=hsa`, `tt`, 27 °C, `mc_mm_switch=0 mc_pr_switch=0`), line 134 emits `unrecognized parameter (-tol_poly) - ignored` and silently falls back to `dw=0` (`1373.47 Ω` at `w=0.35, l=10`; `4.5067 Ω` at `w=0.48, l=0.045`).
  - Faithful evaluation of `dw=-tol_poly/2-poly_dw/2` (`dw=28n`, equivalent to adding `{...}`) yields `1635.08 Ω` at `w=0.35, l=10` (+19.0%) and `5.1019 Ω` at `w=0.48, l=0.045` (+13.2%).
  - On `jku-adc-bridge` (`sky130_fd_sc_hd_bridge_conb_1`, 2 active + 2 unused stub instances), an `ngspice-47` stock (`dw=0`) vs braced (`dw=28n`) A/B check on `v(dat_o)` (0–300 ns, 22 edges) shifts edges by at most `2.707 ps` (RMS `0.577 ps`, `0.027%` of the 10 ns clock; uniform 10 ps RMSE `0.584 mV`), well inside the switching gate — whereas single-device Step-0 parity at `w=0.35, l=10` diverges by 19% between `ngspice-47`'s silent `dw=0` fallback and faithful `dw=28n` evaluation.
- **Engine behavior observed on public `KNOWN` (`jku-adc-bridge` + Step-0 passive parity)**:
  - `ngspice-47` (`hsa` / standard SKY130 flow): parses with the silent `dw=0` warning above.
  - `Xyce 7.10.0` (`-hspice-ext all`): parses cleanly (Step-0 value checked directly in Step 3).
  - Rust-based SKY130 engines (`Zams v0.67.0`, `Ohmic`, `Sansho`, `Sumac`): fail during Step-0 netlist/model parsing on `res_generic_po`, triggering per-deck `QUARANTINED_STEP0` on `jku-adc-bridge` only (other decks that do not instantiate `res_generic_po` are unaffected).
- **Minimal synthetic reproducer** (no holdout decks referenced):
  ```spice
  * Minimal SKY130A res_generic_po reproducer
  .lib "/pdk/sky130A/libs.tech/ngspice/sky130.lib.spice" tt
  .param mc_mm_switch=0 mc_pr_switch=0
  V1 n1 0 DC 1.0
  X1 n1 0 sky130_fd_pr__res_generic_po w=0.35 l=10
  .op
  .end
  ```
- **Benchmark policy**: We do **not** patch SKY130A line 134, and we do **not** require contestants to emulate `ngspice-47`'s silent `dw=0` fallback. In `v0.2`, `jku-adc-bridge` is isolated in Page-1 Table 3 (`Stress/Compat`, excluded from `Core` setting selection and Geomeans) so this upstream PDK quirk cannot distort the `Core` scoreboard.

---

## 2. `embelon-opamp-pex` Floating Internal Node (`Retired` in `v0.2`)

- **Deck**: `embelon-opamp-pex` (`embelon/SKY130_OpAmp`, `06_ParasiticsSim/opamp_cascode.spice`, Apache-2.0)
- **Observed behavior**: The upstream Magic RC-PEX extraction contains an isolated/floating internal parasitic node with no DC path to ground.
  - `ngspice-47` warns and resolves DC operating point via standard `gmin` stepping.
  - Engines with stricter singular-matrix / DAE checks fail DC operating point or time out.
- **Benchmark policy (Pre-v1 Clean-Sheet `v0.2`)**: Because this ill-posed singular node tests arbitrary `gmin` regularization rather than physical circuit accuracy, `embelon-opamp-pex` is **retired** from `v0.2 Core` and logged in `rejected_candidates` (zero harness-injected `rshunt`, enforced by Step-0 High-Z Charge-Hold Canary `<= 1e-12 S/node`). `jku-adc-bridge` (`Compat`) and `openram-1k-sram` (`Stress`) move to a separate Page-1 Table 3 (`Stress/Compat`) decoupled from `Core` setting selection and Geomeans.

---

## 3. Nonlinear Poly Resistors (`res_high_po*`, `res_xhigh_po*`) Step-0 FD Oracle

- **Scope**: SKY130A voltage-dependent poly resistors (`sky130_fd_pr__res_high_po_0p35`, `sky130_fd_pr__res_high_po`, `sky130_fd_pr__res_xhigh_po_1p41`).
- **Issue**: In `ngspice-47`, small-signal `.ac` on behavioral (`B`-source / voltage-dependent) poly resistor subcircuits can disagree with true DC `dI/dV` by >50% when `ngspice` uses its approximate AC linearization.
- **Benchmark policy**: Step-0 passive parity gates every contestant's small-signal AC conductance `Re(Y(1 kHz))` against a **signed DC central finite-difference `dI/dV` oracle** (`h = 1 mV` / `0.5 mV` with `<= 0.1%` step-halving convergence check) rather than `ngspice`'s `.ac` output.

---

## 4. `v0.2` Pre-Freeze Reference & Cohort Disclosures (`KNOWN` / Rejected Candidates)

All changes below were determined strictly by `ngspice-47` Stage-0 reference self-agreement (`ref-a` vs `ref-b`, `<= 20%` of gate) **prior to `manifest-freeze-v0.2`**:

1. **`jku-cdac-12b-pex` supply rail (`i(vdd)` -> `i(vvcm)`)**: Under `v0.2`'s hardened `2%` per-window supply-charge conservation gate (`0.40%` ref-a/ref-b limit), `ngspice-47`'s own `ref-a` vs `ref-b` disagreed at `0.403%` on `i(vdd)` due to narrow switch-well spikes, whereas the actual C-DAC charge-redistribution rail `i(vvcm)` agreed at `0.012%` (`23.8%` of ref gate).
2. **`caravel-ring-osc` excluded (`rejected_candidates`)**: Under `v0.2`'s tightened `1,000 ppm` oscillator gate (`200 ppm` ref-a/ref-b limit), `ngspice-47` `ref-a` vs `ref-b` disagreed by `> 200 ppm` at `tmax = 20 ps` (while `i(vdd)` passed at `0.040%`). Scheduled for the `v0.3` Dual-Oracle / `ngspice`-failed track alongside `openfasoc-pmu-6stage`.
3. **12 GiB cgroup memory ceiling**: All engines execute under `--memory=12g --memory-swap=12g` with host `SwapTotal == 0`; OOM kills are classified deterministically as `RESOURCE_LIMIT`.
