<!-- SPDX-License-Identifier: Apache-2.0 -->

# Adding a Simulator Adapter (`osb/3`)

Every benchmarked engine lives under `simulators/<engine_id>/` with exactly four files:

1. **`Dockerfile`**:
   - Must start from the pinned uniform base image (`ubuntu:24.04@sha256:2cdbdced...`).
   - Must compile unmodified pinned OSI-licensed upstream source using uniform `gcc-14` / `g++-14` / `gfortran-14` (`-march=native`) and/or pinned stable Rust (`1.101.0`, `-C target-cpu=native`).
   - **Hard bans**: zero source patches, zero `-ffast-math` / `-Ofast`, zero proprietary libraries or non-commercial compact models.
2. **`run`**:
   - Executable adapter accepting `--deck`, `--raw`, `--threads`, `--setting` and invoking the simulator via `os.execvp()` so POSIX signals (`SIGSEGV=139`, `SIGKILL=137`) are preserved verbatim.
   - Must NOT apply per-deck flags or inspect deck filenames/node names.
3. **`adapter.toml`** (copy from `_template/adapter.toml`):
   - Declares `engine_id`, `spdx_license`, `upstream_repo`, `pinned_tag`, `pinned_commit` (40-char Git SHA or 64-char release archive SHA-256), `build_mode`, zero-flag `profiles.default`, and optional global `profiles.core_recommended` / `profiles.large_recommended`.
   - Every flag in `core_recommended` / `large_recommended` MUST appear in public `--help` or upstream documentation at `pinned_tag` and MUST be committed **before** `candidate_ledger.jsonl` Ledger Lock (`Temporal Lock`, CI-enforced by `osb replay`).
4. **`MODEL_LICENSES.toml`**:
   - Audits every bundled or compiled compact-model source (Layer 2) with explicit `may_run = true`, `may_redistribute = true`, and `may_publish = true` (zero `CC-BY-NC*`, academic-only, NDA, or `NOASSERTION` inputs).

## Qualification & Lifecycle (Uniform Qualification Gate)
Adapter PRs are welcome but **not required** for consideration; evidence-backed Issue nominations and minor suite revision triage are evaluated against the exact same Conditions 1–4.

- **Supported**: Passes Conditions 1–3 in [`ROADMAP.md`](../ROADMAP.md) — Two-Layer Licensing, Uniform Source Build, static schema/license CI (`python3 -m unittest tests/test_osb3.py`), High-Z Charge-Hold Canary (effective global shunt `<= 1e-12 S/node`, `droop <= 3 mV`), and unmodified target PDK Step-0 parity.
- **Active Primary Roster**: Up to `6` contestants + `1` anchor (`7` seats) per PDK campaign (speed-agnostic seating); qualifies upon passing Condition 4 (`>= 2` distinct `VERIFIED_CORE` decks on that PDK).
- **Supported-Queued**: Qualified engines beyond the 6-contestant cap (eligible for up to `2` optional unranked add-on Pair VMs within the owning campaign's hard budget cap).
- **Dormant / Not Pursued**: Engines recording `0` Core PASS across `2` consecutive valid campaigns (excluding bright-line infra faults) move to `Dormant`; untracked external engines are listed under `Not Pursued`. Re-entry from either tier uses the same Conditions 1–3 (`Supported`) and Condition 4 (`Active Primary Roster`).
