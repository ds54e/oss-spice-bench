The Zams author maintains this benchmark with AI assistance and uses public releases. The author reruns reproducible configuration proposals on AWS `m8a.2xlarge` and publishes the results regardless of which simulator is faster.

# oss-spice-bench

> Reproducible end-to-end wall-clock and accuracy benchmarks for open-source SPICE simulators on real OpenPDK circuits (`osb/4` Equal-Simulator Architecture).

- **Latest published results (`v0.4.0`, `osb/4` Equal-Simulator Architecture on AWS `m8a.2xlarge`, common 8-engine cutoff `2027-01-02T06:28:12Z`)**:
  - **Release Notes & Sealed Checksums**: [results/v0.4/RELEASE_NOTES.md](results/v0.4/RELEASE_NOTES.md) | [results/v0.4/PROVENANCE.json](results/v0.4/PROVENANCE.json) | [results/v0.4/CHECKSUMS.sha256](results/v0.4/CHECKSUMS.sha256)
  - **IHP SG13G2 Core (`ihp-core-v0.4`)**: [results/v0.4/ihp-core/SUMMARY.md](results/v0.4/ihp-core/SUMMARY.md) (8 org-disjoint Clean-DC real-PEX decks across 4 independent solver lineages: `ngspice-47`, `ohmic v0.5.0`, `electronsim v0.1.3`, `zams v0.82.0`; 5 `STRONG_CONSENSUS`, 1 `PROVISIONAL_CONSENSUS`, 2 `UNSCORED`, `0` `HOST_UNSTABLE`, `0` `RECOMMENDED` / `2` `DEFAULT` `WRONG_ANSWER`)
  - **SKY130 Large v1 (`sky130-large-v0.4`)**: [results/v0.4/sky130-large/SUMMARY.md](results/v0.4/sky130-large/SUMMARY.md) (2 real RC-PEX Large circuits [23.4k–38.5k nodes] across 7 SKY130 engines: `ngspice-47`, `neospice v0.3.1`, `xyce 7.10.0`, `ohmic v0.5.0`, `sumac v0.1.1`, `sansho v0.1.0`, `zams v0.82.0`; 1 `PROVISIONAL_CONSENSUS`, 1 `CONTESTED_ORACLE`, `0` `HOST_UNSTABLE`, `0` `RECOMMENDED` / `0` `DEFAULT` `WRONG_ANSWER`)
- **Prior published SKY130 Core (`v0.3`, 7 engines, 6/6 ANCHORED on AWS `m8a.2xlarge`)**: [results/v0.3/SUMMARY.md](results/v0.3/SUMMARY.md) ([Release Notes & Provenance](results/v0.3/RELEASE_NOTES.md) | [Admission Audit](results/v0.3/ADMISSION_AUDIT.md) | [Sealed Checksums](results/v0.3/CHECKSUMS.sha256))
- **Archived historical results (`v0.1`, `v0.2`, `v0.2-r1`, `v0.3`) & lossless legacy tag archive**: [results/INDEX.json](results/INDEX.json) | [CHANGELOG.md](CHANGELOG.md)
- **Methodology & roadmap**: [ROADMAP.md](ROADMAP.md) | [LINEAGE.toml](LINEAGE.toml) | [docs/COMPATIBILITY_NOTES.md](docs/COMPATIBILITY_NOTES.md)

## Scope: Open-Source Simulators Only

`oss-spice-bench` runs identical OpenPDK circuits across open-source SPICE simulators and records convergence status, end-to-end wall-clock time, memory, and waveform consensus—not a single-winner leaderboard, and results apply strictly to the listed decks, versions, and hardware. Every simulator must be released under an **OSI-approved open-source license** and built reproducibly from pinned public source commits (`gcc-14`, native ISA parity). Proprietary simulators, proprietary-derived reference waveforms, and NDA/confidential PDK files are strictly out of scope.

The harness, schemas, and original stimuli use [Apache-2.0](LICENSE). Published result tables use CC-BY-4.0. Upstream assets retain their own licenses. Never commit third-party decks, PDK files, binaries, or GPL container images; publish Dockerfiles and reproducible staging recipes only.

## Equal-Simulator Governance (`osb/4`)

- **Zero privileged oracle club**: Every simulator is an equal peer; `1 independent solver_lineage = 1 consensus vote` ([LINEAGE.toml](LINEAGE.toml)). Consensus requires `>= 3` independent lineages agreeing within `q <= 0.20` (`STRONG_CONSENSUS`); 2-lineage agreement is reported separately (`PROVISIONAL_CONSENSUS`).
- **Zero privileged `1.0x` timing anchor**: All engines run head-to-head on ONE identical physical VM boot per deck (Per-Deck Multi-Engine Interleaved VMs, primary timing in absolute wall-clock seconds, identical-PASS-set pairwise speedup matrix, host stability guarded by full-DRAM `calib` probes).
- **Zero-All & Zero-Edit admission**: Candidate decks are classified solely by static topology & DC-path auditing (`python3 -m osb audit`) with zero simulator runs and zero netlist edits.
- **Uniform High-Z Charge-Hold Canary**: Every engine must hold `1.0 V` on an isolated `1 pF` capacitor across `t in [t_init, 100 ns]` (`0 < t_init <= 1 ns`, `0.997 V <= v(t) <= 1.003 V`) before running benchmark decks.

## Offline Quickstart & Verification Gate

Requires Python 3.12+, GCC (`gcc-14` recommended), and `zstd` on Linux. The `osb` package uses only the Python standard library.

```bash
# Run the complete fail-closed local & CI verification gate:
# compiles osb_exec.c & calib.c, checks sealed CHECKSUMS.sha256,
# runs all unit/suite/provenance tests, and bash -n verifies AWS guest scripts
./scripts/pre_aws_gate.sh --ci

# Inspect CLI subcommands
python3 -m osb --help

# Zero-All static audit on a candidate SPICE deck
python3 -m osb audit --deck path/to/circuit.spice --pdk ihp-sg13g2

# Byte-identical deterministic replay verification of a published osb/4 bundle
python3 -m osb replay --inputs results/<release>/replay_inputs.json --published-dir results/<release>
```

## Repository Layout

```text
oss-spice-bench/
├── VERSION                # Current SemVer version (0.4.0-dev -> 0.4.0 on release)
├── LINEAGE.toml           # Versioned solver & compact-model lineage registry
├── osb_exec.c / calib.c   # Static host execution/timing wrapper & DRAM stability probe
├── osb/                   # Flat versionless stdlib Python package (13 modules + CLI)
├── simulators/            # Uniform gcc-14 source-build Dockerfiles, adapter.toml, run, MODEL_LICENSES.toml
├── suites/                # Frozen Zero-All suite manifests, static audits, VM plans & candidate ledgers
├── results/               # Immutable published results + INDEX.json + per-release CHECKSUMS.sha256
├── scripts/               # Fail-closed local & CI verification gates (pre_aws_gate.sh)
├── tests/                 # Unit, integration, suite, Canary, and sealed-provenance tests
└── docs/                  # Compatibility notes and methodology references
```

## Provenance & Release Tag Policy

- **Pre-registration without tag spam**: AWS VMs fetch and verify exact **40-character Git commit SHAs** directly (`git fetch --no-tags --depth=1 origin <sha>`) — zero `manifest-freeze-*` tags needed.
- **SemVer release tags only**: Starting with `v0.4.0`, a single SemVer release tag (`v0.4.0`, `v0.5.0`, ...) is created only when verified results are committed and sealed with `CHECKSUMS.sha256` on `main`.
- **Archived legacy tags**: All 15 pre-SemVer annotated tag objects (`v0.1`–`v0.3` and draft `v0.4` freezes) are preserved bit-identically in [results/INDEX.json](results/INDEX.json).
