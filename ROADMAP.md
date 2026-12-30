<!-- SPDX-License-Identifier: Apache-2.0 -->

# oss-spice-bench roadmap

All four parties unanimously approved this sequence (`4/4 LOCK`). Each milestone
lists the work and evidence required for release. The [v0.1 specification](SPEC_V01.md)
defines the base protocol; canonical v0.1 results (`ngspice-47` vs `Zams v0.61.0`)
are published under [`results-v0.1`](results/v0.1/SUMMARY.md).

## Permanent scope

**Pure OSS, Linux x86_64, CPU only.** The official public, reproducible scoreboard
runs on AWS `c8a.2xlarge` with 8 vCPUs, 16 GiB RAM and `MemoryMax=12G`. Assert
`SwapTotal == 0` before running `calib.c` and before timed runs.

[ds54e/zams](https://github.com/ds54e/zams) handles heavy local stress tests on
a GPU desktop under WSL2. These include SKY130_SAR-ADC1 (18.78 MB RC-PEX and
3 µs C-PEX), GPU tests, `GF180MCU`, `d_cosim` AMS co-sim and private stress decks.
Keep local timings out of both oss-spice-bench and the sealed `zams/docs/timings.json`.

Permanent exclusions cover proprietary EDA tools, closed freeware (LTspice,
QSPICE, SPICE OPUS, PAN), non-commercial or source-available engines (RSpice,
VAJAX), repositories with `NOASSERTION`, GPU or macOS proprietary-runtime forks
(ngspice-cuda, ngspice-accel, zyce-accel), dialect-converted netlist tracks
(`VACASK`), and out-of-scope engines/PDKs (`Gnucap`, `WRspice`, `Cadnip.jl`,
`GF180MCU`).

### License policy

**OSI engines, purpose-unrestricted public compact models.** Evaluate the rights
for each layer separately.

1. **Engines** require an explicit SPDX identifier for an OSI-approved license.
2. **Compact models** require public sources that anyone can run, modify and
   redistribute for any purpose. Audit each file in `MODEL_LICENSES.toml` and
   record `may_run`, `may_redistribute` and `may_publish`. Reject `CC-BY-NC*`,
   academic-only, NDA and `NOASSERTION` inputs as `N/A_LICENSE`.
3. **PDKs and netlists** must permit commercial use under an OSS license,
   CERN-OHL-2.0 or CC-BY (verified against license text at the pinned commit SHA).

### Builds, memory and storage

- Cap C++ and Rust container builds on `c8a.2xlarge` (16 GiB RAM, `SwapTotal == 0`)
  at `-j4` and `-g0` (`CARGO_BUILD_JOBS=4`), build simulator images sequentially,
  and never distribute GPL binary images.
- Keep per-engine private, non-redistributed SHA-keyed build and `.raw.zst`
  reference caches on gp3 EBS (never on the 2 GiB tmpfs). Missing reference
  caches auto-promote a run to `FULL` rather than failing inside 60 minutes.
  `MINOR_REFRESH` builds/pulls only `simulators/zams/Dockerfile`. One broken
  contestant is marked `STALE` without blocking healthy engines.
- Use explicit `.save <scored vectors>` and delete each `.raw` immediately after
  scoring and any required zstd archiving.
- Set the admission ceiling for peak RSS in the 8–10 GiB range to leave room
  under the 12 GiB cgroup limit. Classify `ENOSPC` as `INFRA_INVALID` and
  `oom_kill` as `RESOURCE_LIMIT`.

## Release milestones

### v0.1 — Freeze six SKY130 decks (Published: `manifest-freeze-v0.1` / `results-v0.1`)

Frozen six-deck SKY130 manifest and canonical AWS `c8a.2xlarge` campaign
(`ngspice-47` vs `Zams v0.61.0`), published verbatim under `results-v0.1`.

### v0.1.1 — Refresh results on the existing harness

- Keep all six decks. Validate `MINOR_REFRESH` (≤60 minutes) on newer Zams
  releases (e.g., `v0.63.0` / `v0.66.0`). Run live paired AB/BA measurements of
  `Zams vPrev` and `vNew` on the same VM; official speedups never combine
  cached timings across different VMs.
- Cache Stage 0 reference waveforms as `.raw.zst` keyed by the SHA hashes of
  the deck, PDK, `ngspice` and `ref_opts` (auto-promoting to `FULL` on miss).
- Record `boot_id` and `pair_id` in `bench.result/2` JSONs, enforce them on
  `--resume`, fail closed on null/missing `instance.id`/`boot_id`/`pair_id`,
  and wire `assert_swap_zero()` in `Runner.run()`.
- Show 0-ULP determinism (`1T == 4T == 8T`) as an informational Page 2 badge
  (never gating Page 1). Add forward-compatible schema fields `engine_id`,
  `image_digest` and `adapter_version`.

### v0.1.2 — Separate containers and adapters

Add zero engines. Give each simulator a
`simulators/<id>/{Dockerfile, adapter.toml, run, MODEL_LICENSES.toml}` layout.
The host controls timing, cgroup lifecycle, `/proc/stat` steal deltas, safe
`O_NOFOLLOW` raw I/O, startup-overhead bounding and timeout enforcement entirely
outside the container trust boundary. Container adapters use `os.execvp()` so
POSIX signal exits (`137`/`139`) are preserved; deferred container removal
inspects real `OOMKilled` / cgroup `memory.events` and `memory.peak` before
cleanup. Reproduce `v0.1.1` within the A/A noise floor.

Pair each engine with the frozen `ngspice-47` anchor in AB/BA order (`O(E)` for
`E` engines, keyed by `pair_id`). Publish only direct engine-versus-ngspice
ratios; never infer contestant-versus-contestant rankings transitively across
separate anchor blocks.

### v0.2 — Compare multiple engines on SKY130 only

Defer all IHP work, including a pilot. Fill Engine #3 and Engine #4 only after
license clearance, SKY130 parsing, Step 0 MOS/R/C parity (adopting engine-neutral
DC central finite-difference `dI/dV` for nonlinear resistors due to `ngspice-47`
`KNOWN_REF_BUG` on `res_high_po_0p35` `.ac`) and accuracy within the RSS cap on
at least two KNOWN decks. Publish failed gates. Speed plays no part in selection.

- Keep `simulators/xyce/Dockerfile` minimal (pure SKY130, Trilinos 14.4.0 +
  OpenBLAS + SuiteSparse, zero ADMS/ParMETIS/NICSLU/MKL) and evaluate
  `Sansho` (Rust, `MIT OR Apache-2.0`). Assign `Xyce` to #3 and `Sansho` to #4
  (Engine #4 or optional `v0.2.1` SKY130 prep for `CyberdyneCorp/ohmic` may
  follow without delaying `v0.2`).
- Promote v0.1 UNSEEN decks to KNOWN and add TinyWhisper RF PEX as KNOWN.
  After freezing the engines, select at least three fresh, disjoint SKY130
  holdouts via a public randomness beacon (or admit all qualifying pool members
  with an exhaustive rejection log).
- Run a public ngspice Baseline Challenge and a 7–14 day Pre-Freeze RFC.
  Record silence as `NO UPSTREAM REVIEW`. Publish `CANONICAL_PAIRED` results.

### v0.3 — Add IHP SG13G2 and open adapter contributions

Admit IHP SG13G2 only after PSP103 Step 0 parity, a per-file `.va` license audit
(`LicenseRef-Si2-CMC-PSP103` under `MODEL_LICENSES.toml`), and at least three
disjoint real-PEX IHP holdouts verified by the flattened signal-net coverage
pre-gate (`DEFER` -> `LVS_ONLY` / `RAIL_ONLY` / `RC_PEX` / `C_PEX` / `SPARSE`,
requiring `>= 1 RC_PEX` and `>= 5×` parasitic sensitivity). Classify ATBS-ADC
as KNOWN. Retire two redundant older SKY130 KNOWN decks. Cap active decks at
12 overall and eight per PDK.

- **Engine #5 candidate: `CyberdyneCorp/ohmic` (`MIT OR Apache-2.0`)** (speed
  plays zero role in selection). Requires full SKY130 + IHP SG13G2 Step 0
  (including `npn13G2`/`npn13G2v` DC Gummel + low-freq AC anchored against DC
  finite-difference `dIc/dIb`, `reltol`/`tmax`/method option-honoring, `>= 2`
  KNOWN deck passes, and JSON disclosure of `model_backend: "native_va_hdl"`,
  `.va` SHA-256s, licenses and Verilog-A compile time). `Sumac` (`MPL-2.0`)
  remains Tier-2 SKY130-only (#6 if desired).
- **Xyce 7.10 on IHP**: Add `admsXml` (`GPL-3.0-or-later`, built before Xyce
  CMake) + `-DXyce_PLUGIN_SUPPORT=ON` only in `v0.3`, treated as a new image
  digest that re-runs all `v0.2` gates and proves official `ihp-sg13g2` plugin
  loading. Mark individual unsupported IHP decks `UNSUPPORTED` rather than
  modifying PDK `.va` files.
- Add `CONTRIBUTING_SIMULATOR.md` and `simulators/_template/`. Gate PRs with
  free GitHub Actions static checks, SPDX validation and a Step 0 smoke test.
  Record `.osdi`/`.va`/plugin SHA-256s and ABI/backend metadata in result JSONs;
  hash core corpus/protocol separately from engine versions and holdout manifests.
- Cap maintainer-owned engines at 4–6. Mark an engine dormant after two broken
  releases.

### v0.4 — Hardening and mechanical diff (final Core feature release)

Core feature expansion ends at `v0.4` (no `v0.5`).

- **`bench.py --diff`**: Canonical run summary JSONs; hard-fail (`exit 2`, no
  override) on mismatched core corpus/protocol, deck, PDK, `verify.py`,
  tolerance or schema hashes (still listing missing/extra decks first). Emits
  per-deck `PASS <-> non-PASS` transitions and 0-ULP `"changed"` flips. Emits
  wall-time ratios and RSS deltas only via `--diff <run.json> --a <simA> --b <simB>`
  with non-null `instance.id`, `boot_id`, matched `pair_id`, complete Stage-2
  AB/BA repeats, identical threads (and identical setting for same-engine
  version diffs), both `PASS` and non-`NOISY`; cross-file/cross-boot diffs print
  `N/A (cross-VM)` and forbid transitive anchor division.
- **End-to-end Gate Canaries**: Tiny `simulators/_canary/Dockerfile` exercising
  `container -> harness -> load_waveforms() -> verify.py -> JSON` before
  publication, plus per-adapter CI fixtures.
- **Invalid-input sanity pairs**: Three malformed decks (missing model, missing
  `.include`, undefined `.subckt`) each paired with a valid `.tran` control
  twin. Separate **harness survival** (`PASS`: control `PASS`, invalid finishes
  within timeout without host/cgroup OOM, row written, `status != PASS`) from
  **simulator health** (`CRASH` / `KNOWN_UPSTREAM_BUG`, e.g., `ngspice-47`
  teardown `SIGSEGV` on `undef_subckt.sp`).

### v1.0 — Permanent Core freeze and LTS operations

- **Promotion bar**: Two consecutive, fully executed, timed semi-annual
  multi-engine runs on final `v0.4` schema (`>= 5` months apart, zero
  spec/schema changes; no skipping prior to `v1.0`).
- **Anchor freeze**: `ngspice-47` stays frozen as the `v1.x` anchor;
  `ngspice-48+` enters as an ordinary contestant.
- **Bit-rot mitigation**: Archive license-permitted decks/PDK subsets off-Git
  by SHA-256; record APT/AMI/kernel metadata; `fetch.py --check-urls` flags dead
  upstreams `RETIRED_404` without mutating frozen manifests.
- **Holdout honesty**: Published UNSEEN decks become `KNOWN`; never claim
  generalization without fresh disjoint holdouts via public randomness beacon.
- **Steady-state cadence**: Zams `MINOR_REFRESH` (`<= 60 min`) per release plus
  semi-annual rebuild verification (never skipped) and multi-engine snapshot.
- **Epoch boundary (`v1.x -> v2.0`)**: Scoring/schema/analysis-scope changes,
  hardware retirement (`c8a`), OS major upgrade or anchor replacement starts
  `v2.0` with one overlap run where feasible; cross-series ratio conversion is
  forbidden.

### Post-v0.4 Extended Companion Suite (`extended_manifest.json` + `extended_verify.py`)

Strictly isolated from `Core` (never pooled into Core geomeans or `MINOR_REFRESH`).
Maximum 6 slots, starting with 2 empirically validated provisional `KNOWN` decks
(Slots 3–6 carry zero obligation to fill; hash manifest, verifier and references
before any Zams run on either deck):

1. **`ihp_hbt_lna_rc`** (`Arcadia-1/oa-gnss-lna@7c050db1e4`, `Apache-2.0`,
   `Vcc=1.2 V`, `50 ns`, `tmax=10 ps`): weighted sin/cos + DC + linear-drift
   least-squares fundamental amplitude at `1.57542 GHz` over last 32 cycles
   (`<= 1%`) + signed time-averaged `i(vcc)` (`<= 0.5%`).
2. **`sky130_ook_23k_rc`** (`mattvenn/ook-asic-radio@70033c5f4d`, `Apache-2.0`,
   23,429 nodes, `500 ns`, `tmax=0.5 ns`, `scale_m: 1e-6`, linear-solve bound
   54–63%): weighted sin/cos + DC + drift fundamental amplitude at `100 MHz`
   over last 20 cycles (`<= 2%`) + time-averaged `v(det)` (`<= 5 mV`), with
   `ref-a`/`ref-b` at `tmax=0.125 ns` (verified `0.0625 ns` convergence `+0.0111%`).
