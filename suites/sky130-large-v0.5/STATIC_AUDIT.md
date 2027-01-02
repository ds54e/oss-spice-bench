<!-- SPDX-License-Identifier: Apache-2.0 -->

# `sky130-large-v0.5` — Zero-All Static Admission Audit

Audited strictly under `osb/4` Zero-All rules (`zero_netlist_edits: true`, `zero_simulator_runs: true`) via `python3 -m osb audit` (`osb4-static-audit/2`).

| Deck ID | Upstream Repo & Pinned SHA | License | Disposition | Nodes | Devices | `dead_cap_island` | `negative_cap` | `floating_gate` | Stimulus Origin |
| :--- | :--- | :--- | :--- | ---: | :--- | ---: | ---: | ---: | :--- |
| `sky-sram22-256x32` | `ucb-substrate/sram22_sky130_macros` (`8f3f2e6544aa`) | `BSD-3-Clause` | `CORE` | 19,572 | 99,149 MOS | 0 | 0 | 0 | `minimal_standard_tb` (1.8 V 25 MHz Write-then-Read) |
| `sky-lpopamp-rc-pex` | `lhrodovalho/sky130_rodovalho_ip__lpopamp` (`a5ed3a89545e`) | `GPL-3.0-only` (fetch-only by SHA) | `CORE` | 92,946 | 145,311 R, 8,548 C, 4,160 MOS, 26 Cprim | 0 | 0 | 0 | `minimal_standard_tb` (newly authored Apache-2.0 unity-gain step wrapper from README specs) |

- **Org diversity**: 2/2 distinct orgs (`ucb-substrate`, `lhrodovalho`), 0 overlap with `sky130-large-v0.4` (`sscs-ose`, `mattvenn`).
- **Topology balance**: 1 device-evaluation-dominant 99k-MOS SRAM (`MACRO_SCHEMATIC`) + 1 interconnect-RC-dominant 92.9k-node rail-to-rail opamp (`REAL_RC_PEX`, `negative_cap_count = 0`).
- **AWS `m8a.2xlarge` budget check**: 7 VMs planned (`$29.05` planned / `$33.20` worst-case with conditional self-conv <= `$38.00` planned cap).
- **Roster (`Option A`)**: 7-engine Primary Roster (`ngspice-47`, `sumac`, `ohmic`, `neospice`, `xyce`, `sansho`, `zams`; `ucb-spice3-c` count = 2 `<= 2` cap); `ngspice-aug` (`s179`) holds Primary #2 on IHP and `Supported` tier on SKY130 (pending `>= 2` SKY130 Core PASS for `Supported-Queued`).
