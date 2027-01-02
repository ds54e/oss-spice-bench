# Changelog

All notable benchmark methodology, suite, harness, and result releases are documented here.
Historical pre-SemVer milestones (`v0.1`, `v0.2`, `v0.2-r1`, `v0.3`) and their exact archived commit/tag provenance live in [`results/INDEX.json`](results/INDEX.json).

## [0.4.0] — 2027-01-02

### Added
- **Published `v0.4.0` (`osb/4` Equal-Simulator) AWS `m8a.2xlarge` Results** (common 8-engine public cutoff `2027-01-02T06:28:12Z`, frozen commit `3a5df745943f`, `0/10` `HOST_UNSTABLE`, `0` `RECOMMENDED` `WRONG_ANSWER` [`2` `DEFAULT` `WRONG_ANSWER` in `ihp-core-v0.4`: `ngspice-47`, `ohmic`], 100% byte-identical `osb replay`):
  - **IHP SG13G2 Core (`ihp-core-v0.4`)**: [`results/v0.4/ihp-core/SUMMARY.md`](results/v0.4/ihp-core/SUMMARY.md) (8 org-disjoint Clean-DC real-PEX decks across 4 independent solver lineages: `ngspice-47`, `ohmic v0.5.0`, `electronsim v0.1.3`, `zams v0.82.0`; 5 `STRONG_CONSENSUS` [all 4s/2m], 1 `PROVISIONAL_CONSENSUS`, 2 `UNSCORED`).
  - **SKY130 Large v1 (`sky130-large-v0.4`)**: [`results/v0.4/sky130-large/SUMMARY.md`](results/v0.4/sky130-large/SUMMARY.md) (2 real RC-PEX Large circuits [23.4k–38.5k nodes] across 7 SKY130 engines; 1 `PROVISIONAL_CONSENSUS`, 1 `CONTESTED_ORACLE`).
  - **Release Notes, Provenance & Sealed Checksums**: [`results/v0.4/RELEASE_NOTES.md`](results/v0.4/RELEASE_NOTES.md) | [`results/v0.4/PROVENANCE.json`](results/v0.4/PROVENANCE.json) | [`results/v0.4/CHECKSUMS.sha256`](results/v0.4/CHECKSUMS.sha256).

### Changed
- **Repository & Architecture Consolidation**: Removed legacy v0.1–v0.3 runtime scripts, modules, and tests from `HEAD` (preserved verbatim in Git history and sealed under `results/v0.*/CHECKSUMS.sha256`).
- **Flat Versionless `osb/` Package & CLI**: Consolidated active `osb/4` modules into flat versionless `osb/{aws,build,cache,campaign,consensus,exec,guest,large_split,raw,replay,schema,static_audit,vm_driver,__main__}.py` and unified CLI subcommands (`audit`, `plan`, `run-vm`, `merge-core`, `merge-large`, `replay`, `cache`).
- **SemVer-Only Tag Policy & Direct Commit-SHA Pinning**: Retired legacy `manifest-freeze-*`, `results-*`, and `*-ledger-lock` tags (all 15 annotated tag objects losslessly archived in `results/INDEX.json`). AWS guest scripts now fetch and verify exact 40-char commit SHAs directly with zero tag dependency.
- **High-Z Charge-Hold Canary**: Standardized on uniform positive-time evaluation (`t_init = first t > 0 <= 1 ns`, `t_end >= 99 ns`, inclusive `0.997 V <= v(t) <= 1.003 V`) handling both SPICE3 (`t = 10 ps`) and Xyce (`t = 0, v = 0` pre-UIC placeholder) conventions without engine-specific exceptions.
- **Simulators & Suites**: Locked 8-engine `v0.4.0` common cutoff (`2027-01-02T06:28:12Z`: `zams` `v0.82.0` [`f413b8932e3c`], `ohmic` `v0.5.0` [`b8fb2060ec61`], `neospice` `v0.3.1` [`4d0ebe625890`], `electronsim` `v0.1.3`, `ngspice-47`, `xyce` `7.10.0`, `sumac` `v0.1.1`, `sansho` `v0.1.0`), added uniform `[profiles.reference]` across all 8 adapters, and published `ihp-core-v0.4` and `sky130-large-v0.4`.

## Archived Pre-SemVer Releases

| Version | Protocol | Suite | Results Directory | Checksums |
| :--- | :--- | :--- | :--- | :--- |
| `v0.3` | `osb/3` | `sky130-core-v0.3` (7 engines, 6/6 anchored) | [`results/v0.3/`](results/v0.3/) | [`CHECKSUMS.sha256`](results/v0.3/CHECKSUMS.sha256) |
| `v0.2-r1` | `osb/2` | `v0.2` All-Native refresh (6 engines) | [`results/v0.2-r1/`](results/v0.2-r1/) | [`CHECKSUMS.sha256`](results/v0.2-r1/CHECKSUMS.sha256) |
| `v0.2` | `osb/2` | `v0.2` multi-simulator AWS c8a.2xlarge | [`results/v0.2/`](results/v0.2/) | [`CHECKSUMS.sha256`](results/v0.2/CHECKSUMS.sha256) |
| `v0.1` | `osb/1` | `v0.1` initial ngspice-47 vs Zams | [`results/v0.1/`](results/v0.1/) | [`CHECKSUMS.sha256`](results/v0.1/CHECKSUMS.sha256) |
