# Contributing to oss-spice-bench

## Local Development & Verification

This repository uses pure Python 3.12 standard library code under `osb/` plus two standalone C helpers (`osb_exec.c`, `calib.c`).

```bash
# Run full unit, integration, suite, and sealed-results test suite
python3 -m unittest discover -s tests -v

# Run full pre-AWS static gate (compiles C helpers, tests, checksums, bash -n)
./scripts/pre_aws_gate.sh --ci

# Inspect CLI subcommands
python3 -m osb --help
```

## Architecture (`osb/4`)

- `osb/`: Flat, versionless package (`aws`, `build`, `cache`, `campaign`, `consensus`, `exec`, `guest`, `large_split`, `raw`, `replay`, `schema`, `static_audit`, `vm_driver`, `__main__`).
- `LINEAGE.toml`: Versioned solver & compact-model lineage registry (`1 independent solver_lineage = 1 vote`).
- `simulators/<engine>/`: Uniform source-built Dockerfiles (`gcc-14`, `-march=native` / `-C target-cpu=native`), `adapter.toml`, `run`, and `MODEL_LICENSES.toml`.
- `suites/<suite>/`: Frozen Zero-All / Zero-Edit suite manifests (`manifest.json`, `STATIC_AUDIT.md`, `vm_plan.json`, `candidate_ledger.jsonl`).
- `results/`: Immutable published results indexed by `results/INDEX.json` and sealed with per-release `CHECKSUMS.sha256`.

## Adding a Simulator or Benchmark Deck

1. **Simulator**: Add `simulators/<id>/{Dockerfile,adapter.toml,run,MODEL_LICENSES.toml}` and register its independent `solver_lineage` and `model_backends` in `LINEAGE.toml`. Must pass uniform High-Z Charge-Hold Canary (`0.997 V <= v(t) <= 1.003 V` for `t in [t_init, 100 ns]`).
2. **Deck**: Run `python3 -m osb audit --deck <file> --pdk <pdk>` (Zero-All static audit, zero simulator runs, zero netlist edits). Record all evaluated candidates in `candidate_ledger.jsonl`.

## Release & Provenance Policy

- Pre-registration is anchored by pushing an immutable 40-char commit SHA to `main` (verified directly by AWS VMs via `git fetch --no-tags --depth=1 origin <sha>`).
- Release tags follow strict SemVer (`v0.4.0`, `v0.5.0`, ...) cut once per published milestone.
