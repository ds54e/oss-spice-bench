<!-- SPDX-License-Identifier: Apache-2.0 -->

# oss-spice-bench roadmap

All four parties unanimously approved this sequence. Each milestone lists the work
and evidence required for release. The [v0.1 specification](SPEC_V01.md) defines
the current protocol.

## Permanent scope

**Pure OSS, Linux x86_64, CPU only.** The official public, reproducible scoreboard
runs on AWS `c8a.2xlarge` with 8 vCPUs, 16 GiB RAM and `MemoryMax=12G`. Assert
`SwapTotal == 0` before running `calib.c` and before timed runs.

[ds54e/zams](https://github.com/ds54e/zams) handles heavy local stress tests on
a GPU desktop under WSL2. These include SKY130_SAR-ADC1 (18.78 MB RC-PEX and
3 µs C-PEX), GPU tests and private stress decks. Keep local timings out of both
oss-spice-bench and the sealed `zams/docs/timings.json`.

Permanent exclusions cover proprietary EDA tools, closed freeware (LTspice,
QSPICE, SPICE OPUS, PAN), non-commercial or source-available engines (RSpice,
VAJAX), repositories with `NOASSERTION` and GPU or macOS proprietary-runtime forks
(ngspice-cuda, ngspice-accel, zyce-accel).

### License policy

**OSI engines, purpose-unrestricted public compact models.** Evaluate the rights
for each layer separately.

1. **Engines** require an explicit SPDX identifier for an OSI-approved license.
2. **Compact models** require public sources that anyone can run, modify and
   redistribute for any purpose. Audit each file in `MODEL_LICENSES.toml` and
   record `may_run`, `may_redistribute` and `may_publish`. Reject `CC-BY-NC*`,
   academic-only, NDA and `NOASSERTION` inputs as `N/A_LICENSE`.
3. **PDKs and netlists** must permit commercial use under an OSS license,
   CERN-OHL-2.0 or CC-BY.

### Builds, memory and storage

- Isolate heavy C++ builds such as Xyce with Trilinos. Use `-j2` or `-j4` with
  `-g0` and remove build-only swap before timing. A private off-VM build on a
  matching Zen 5 CPU is also acceptable. Never distribute GPL binary images.
- Keep read-only PDKs and untimed reference artifacts on gp3 EBS. Never put
  them on the 2 GiB tmpfs. Use explicit `.save <scored vectors>` and delete each
  `.raw` immediately after scoring and any required zstd archiving.
- Set the admission ceiling for peak RSS in the 8–10 GiB range to leave room
  under the cgroup limit. Classify `ENOSPC` as `INFRA_INVALID` and `oom_kill`
  as `RESOURCE_LIMIT`.

## Release milestones

### v0.1 — Freeze six SKY130 decks

Finish the six-deck freeze and publish `manifest-freeze-v0.1` before collecting
Zams timings. Publish ngspice-47 versus Zams v0.61.0 separately as `results-v0.1`.

### v0.1.1 — Refresh results on the existing harness

- Keep all six decks. Validate `MINOR_REFRESH` (≤60 minutes) on Zams v0.63.0.
  Run live paired AB/BA measurements of Zams vPrev and vNew on the same VM.
  Official speedups must never use cached ngspice timings from another VM.
- Cache Stage 0 reference waveforms as `.raw.zst` keyed by the SHA hashes of
  the deck, PDK, ngspice and `ref_opts`.
- Show 0-ULP determinism (`1T == 4T == 8T`) as an informational Page 2 badge.
  It never gates Page 1. Add forward-compatible schema fields `engine_id`,
  `image_digest` and `adapter_version`.

### v0.1.2 — Separate containers and adapters

Add zero engines. Give each simulator a
`simulators/<id>/{Dockerfile, adapter.toml, run, MODEL_LICENSES.toml}` layout.
The host controls timing, cgroup lifecycle and timeout enforcement entirely
outside the container trust boundary. Reproduce v0.1.1 within the A/A noise floor.

Pair each engine with the ngspice-47 anchor in AB/BA order. This costs O(E) for
E engines. Publish only direct engine-versus-ngspice claims. Never infer a
candidate-versus-candidate ranking from two anchor ratios.

### v0.2 — Compare multiple engines on SKY130 only

Defer all IHP work, including a pilot. Fill Engine #3 and Engine #4 only after
license clearance, SKY130 parsing, Step 0 MOS/R/C parity and accuracy within the
RSS cap on at least two KNOWN decks. Publish failed gates. Speed plays no part
in selection.

- Evaluate Xyce (GPL-3.0 source build with OpenBLAS, excluding ParMETIS,
  NICSLU and MKL) and Sansho (Rust, MIT/Apache-2.0). If both pass, assign
  Xyce to #3 and Sansho to #4. Engine #4 may slip to v0.2.1.
- Promote v0.1 UNSEEN decks to KNOWN and add TinyWhisper RF PEX as KNOWN.
  After freezing the engines, use a public randomness beacon to select at
  least three fresh, disjoint SKY130 holdouts.
- Run a public ngspice Baseline Challenge and a 7–14 day Pre-Freeze RFC.
  Record silence as `NO UPSTREAM REVIEW`. Publish `CANONICAL_PAIRED` results.

### v0.3 — Add IHP SG13G2 and open adapter contributions

Admit IHP SG13G2 only after PSP103 Step 0 parity, a per-file `.va` license audit
and at least three disjoint IHP holdouts. Classify ATBS-ADC as KNOWN. Retire
two redundant older SKY130 KNOWN decks. Cap active decks at 12 overall and
eight per PDK.

- Add `CONTRIBUTING_SIMULATOR.md` and `simulators/_template/`. Gate PRs with
  free GitHub Actions static checks, SPDX validation and a Step 0 smoke test.
  Use zero secrets and never use `pull_request_target`. Use disposable AWS
  instances without IAM roles for cloud runs.
- Cap maintainer-owned engines at 4–6. Mark an engine dormant after two broken
  releases.
- Tier 2 PR candidates include Ohmic, Sumac, WRspice, EEspice, FastSpice,
  SpiceSharp+BSIM, RustSpice and ElectronSim without non-commercial models.
  Keep VACASK in a separate converted-netlist track.
