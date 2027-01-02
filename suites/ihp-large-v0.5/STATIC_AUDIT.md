<!-- SPDX-License-Identifier: Apache-2.0 -->

# `ihp-large-v0.5` — Zero-All Static Admission Audit

Audited strictly under `osb/4` Zero-All rules (`zero_netlist_edits: true`, `zero_simulator_runs: true`) via `python3 -m osb audit` (`osb4-static-audit/2`).

| Deck ID | Upstream Repo & Pinned SHA | License | Disposition | Nodes | Devices | `dead_cap_island` | `negative_cap` | `floating_gate` | Stimulus Origin |
| :--- | :--- | :--- | :--- | ---: | :--- | ---: | ---: | ---: | :--- |
| `ihp-tinywhisper-iqmod-rc-pex` | `iic-jku/TinyWhisper` (`fef492849a00`) | `SHL-2.1` (Apache-2.0 elected) | `CORE` | 33,249 | 594,843 C, 113,398 R, 3,376 MOS, 272 D, 80 Rprim, 36 Cprim | 0 | 0 | 0 | `upstream_derived` (`iqmod_top_tb_tran.sch`, direct RF sum, 150 ns window) |
| `ihp-sg13g2-sram-256x32` | `2AMLogic/sg13g2-sram` (`d34794fd2791`) | `Apache-2.0` | `CORE` (`--top macro`) | 17,705 | 51,948 LV MOS | 0 | 0 | 0 | `minimal_standard_tb` (2-cycle Write-then-Read, 44 ns window) |

- **Org diversity**: 2/2 distinct orgs (`iic-jku`, `2AMLogic`).
- **Topology balance**: 1 interconnect-RC-dominant RF IQ modulator (`REAL_RC_PEX`) + 1 device-evaluation-dominant 256×32 6T SRAM macro (`MACRO_SCHEMATIC`, explicitly `design/macro/macro.spice`, NOT `macro-lvs-extracted.spice`).
- **AWS `m8a.2xlarge` budget check**: 7 VMs planned (`$24.99` planned / `$28.56` worst-case with conditional self-conv <= `$38.00` planned cap).
