# Changelog

All notable benchmark methodology, suite, harness, and result releases are documented here.
Historical pre-SemVer milestones (`v0.1`, `v0.2`, `v0.2-r1`, `v0.3`) and their exact archived commit/tag provenance live in [`results/INDEX.json`](results/INDEX.json).

## [Unreleased] — `0.4.0-dev`

### Changed
- **Repository & Architecture Consolidation**: Removed legacy v0.1–v0.3 runtime scripts, modules, and tests from `HEAD` (preserved verbatim in Git history and sealed under `results/v0.*/CHECKSUMS.sha256`).
- **Flat Versionless `osb/` Package & CLI**: Consolidated active `osb/4` modules into flat versionless `osb/{aws,build,cache,campaign,consensus,exec,guest,large_split,raw,replay,schema,static_audit,vm_driver,__main__}.py` and unified CLI subcommands (`audit`, `plan`, `run-vm`, `merge-core`, `merge-large`, `replay`, `cache`).
- **SemVer-Only Tag Policy & Direct Commit-SHA Pinning**: Retired legacy `manifest-freeze-*`, `results-*`, and `*-ledger-lock` tags (all 15 annotated tag objects losslessly archived in `results/INDEX.json`). AWS guest scripts now fetch and verify exact 40-char commit SHAs directly with zero tag dependency.
- **High-Z Charge-Hold Canary**: Standardized on uniform positive-time evaluation (`t_init = first t > 0 <= 1 ns`, `t_end >= 99 ns`, inclusive `0.997 V <= v(t) <= 1.003 V`) handling both SPICE3 (`t = 10 ps`) and Xyce (`t = 0, v = 0` pre-UIC placeholder) conventions without engine-specific exceptions.
- **Simulators & Suites**: Locked 8-engine `v0.4.0` common cutoff (`2027-01-02T06:28:12Z`: `zams` `v0.82.0` [`f413b8932e3c`], `ohmic` `v0.5.0` [`b8fb2060ec61`], `neospice` `v0.3.1` [`4d0ebe625890`], `electronsim` `v0.1.3`, `ngspice-47`, `xyce` `7.10.0`, `sumac` `v0.1.1`, `sansho` `v0.1.0`), added uniform `[profiles.reference]` across all 8 adapters, and prepared `ihp-core-v0.4` (8 org-disjoint IHP SG13G2 decks, 4 independent lineages) and `sky130-large-v0.4` (2 real RC-PEX Large decks, 7 engines).

## Archived Pre-SemVer Releases

| Version | Protocol | Suite | Results Directory | Checksums |
| :--- | :--- | :--- | :--- | :--- |
| `v0.3` | `osb/3` | `sky130-core-v0.3` (7 engines, 6/6 anchored) | [`results/v0.3/`](results/v0.3/) | [`CHECKSUMS.sha256`](results/v0.3/CHECKSUMS.sha256) |
| `v0.2-r1` | `osb/2` | `v0.2` All-Native refresh (6 engines) | [`results/v0.2-r1/`](results/v0.2-r1/) | [`CHECKSUMS.sha256`](results/v0.2-r1/CHECKSUMS.sha256) |
| `v0.2` | `osb/2` | `v0.2` multi-simulator AWS c8a.2xlarge | [`results/v0.2/`](results/v0.2/) | [`CHECKSUMS.sha256`](results/v0.2/CHECKSUMS.sha256) |
| `v0.1` | `osb/1` | `v0.1` initial ngspice-47 vs Zams | [`results/v0.1/`](results/v0.1/) | [`CHECKSUMS.sha256`](results/v0.1/CHECKSUMS.sha256) |
