<!-- SPDX-License-Identifier: Apache-2.0 -->

# `results-v0.3` Release Notes & Provenance (`sky130-core-v0.3`)

- **Published Tag**: `results-v0.3` | **Frozen Manifest Tag**: `manifest-freeze-v0.3` (`de5e669731984716acf17b9d60039bb851c684c9`)
- **Ledger Lock Tag**: `v0.3-ledger-lock` (`358735320b7f19a98a00c7a00062f34e602f872f`)
- **Schema / Protocol**: `osb/3` / `osb-allopen-v0.3`
- **Uniform Platform**: AWS `m8a.2xlarge` (AMD EPYC 9R45 Zen 5, 8 physical vCPUs, 32 GiB RAM, `MemoryMax=24G`, `SwapTotal=0`, Ubuntu 24.04, uniform `gcc-14` / `g++-14` / `gfortran-14` + pinned `Rust 1.101.0`, 7/7 Source-First All-Native builds; container image cache strictly OFF)
- **Cryptographic Provenance Pins**:
  - `manifest_sha256`: `3fc301e99abab0a25f265ff30d5bb74b4375806f65f1f93428c4b997b1d25d5b`
  - `oracle_id`: `657f5bc35ab85aa6115306b13a7299711aa52afa5070b56d9cdee95c21373146`
  - `ref_state_sha256`: `c27692f14c705b3ec08a8df8654a8a879e6f010e91298ed9c6268d5682dccbeb`
  - `engine_build_id`: `ff22f4bcc60d8426d907a54bfc017f8639923622834b402b90a121ddca1a5887`
- **Primary Scoreboard**: [`SUMMARY.md`](SUMMARY.md) (byte-locked to `osb replay`; never hand-edited) | **Frozen Admission Audit**: [`ADMISSION_AUDIT.md`](ADMISSION_AUDIT.md) (byte-identical to [`suites/sky130-core-v0.3/ADMISSION_AUDIT.md`](../../suites/sky130-core-v0.3/ADMISSION_AUDIT.md))

## 1. Mandatory Methodology & Fairness Disclosures

- **Maintainer Affiliation**: The Zams author maintains `oss-spice-bench` with AI assistance and publishes every frozen AWS campaign verbatim regardless of which simulator wins. In `results-v0.3`, `Zams v0.76.0` records `1/6` `RECOMMENDED` PASS (`1` `WRONG_ANSWER` on `fdda-cmfb-rc-pex`, `4` crashes) vs `2/6` `DEFAULT` PASS (`0` `WRONG_ANSWER`), while third-party `Sumac v0.1.1` (`MPL-2.0`) leads with `6/6` `RECOMMENDED` PASS (`5/6` within `tau <= 1.05x`, `2.54x` vs `ngspice-47` over all `6/6` common PASS decks).
- **100% Open-Corpus Non-Holdout Scope**: `v0.3` uses an open, pre-vetted SKY130A real-PEX corpus (`6/15` locked candidates admitted as `VERIFIED_CORE`, meeting the `>= 6` full-suite floor against the `8`-deck target ceiling). Results apply strictly to the listed decks, pinned versions, and hardware and do not claim unseen-holdout generalization.
- **Strict Ban on Cross-PASS-Set Ranking**: Never compare pairwise speedup ratios across unequal PASS sets (`n_common / 6`). For example, `zams` `1.01x` vs `sumac` applies solely to the single shared passing deck (`1/6`, `tt09-tdc-rc-pex`, set hash `97a24e7b`), whereas `sumac` `2.54x` vs `ngspice-47` spans all `6/6` decks (`efe1b8cd`).
- **`SHORT_RUNTIME` Annotation**: `fdda-cmfb-rc-pex` exceeded the `>= 15s` Phase 0 floor (`22.85s`) but ran at `6.72s` median anchor wall time during scored execution; per `ROADMAP.md` §3 it is annotated `SHORT_RUNTIME` and never post-hoc demoted or replaced.

## 2. Pre-Registered Single Outlier-VM Replacement Disclosure (`ROADMAP.md` §4)

Under the pre-registered cross-VM anchor stability rule (`ROADMAP.md` §4: spread `S_d <= 5% -> ANCHORED`; if `S_d > 5%`, allow at most 1 replacement launch of the single farthest-outlier Pair VM `v*` within the `$48.00` hard cap):

1. **Initial 7-VM Campaign (`1` Ref VM + `6` Pair VMs)**: All 7 VMs completed cleanly (`$22.09` reserved), but two decks exceeded the `5.0%` cross-VM anchor spread gate solely because `v03-pair-xyce` ran systematically ~4–5% slower than the other 5 Pair VMs on the `ngspice-47` anchor:
   - `tt06-555-timer-rc-pex`: **`5.06%`** (`HOST_UNSTABLE`; `v03-pair-xyce` anchor median `23.04s` vs `21.93s–22.05s` across the other 3 VMs).
   - `tt09-tdc-rc-pex`: **`5.13%`** (`HOST_UNSTABLE`; `v03-pair-xyce` anchor median `70.36s` vs `66.93s–67.63s` across the other 5 VMs).
2. **Single Pre-Registered Replacement (`v03-pair-xyce` -> `v03-pair-xyce-r1`)**: Launched exactly **1** fresh `m8a.2xlarge` Pair VM (`v03-pair-xyce-r1`, `+$3.57` reserved) from identical frozen `manifest-freeze-v0.3` inputs (`engine_build_id`, `manifest_sha256`, and `ref_state_sha256` byte-identical).
   - **Outcome**: All `6/6` admitted decks became **`ANCHORED`** with cross-VM spreads collapsing to **`0.10%–1.25%`** (`csdac255-rc-pex` `0.41%`, `fdda-cmfb-rc-pex` `1.25%`, `guitar-pedal-rc-pex` `0.74%`, `og-ldo-c-pex` `0.10%`, `tt06-555-timer-rc-pex` `0.70%`, `tt09-tdc-rc-pex` `1.04%`).
   - **Non-Cherry-Picking Evidence**: `xyce` PASS/FAIL outcomes (`4/6` `RECOMMENDED`, `3/6` `DEFAULT`) and paired `xyce/ngspice-47` speed ratios were unchanged within normal run noise (`guitar-pedal` `1.04x -> 1.05x`, `og-ldo` `1.54x -> 1.56x`, `tt06-555` `1.91x -> 1.93x`, `tt09-tdc` `4.94x -> 5.04x`). Original `v03-pair-xyce` artifacts are preserved untouched outside the published replay inputs.
3. **Campaign Budget & Cleanup**: Total reserved across all 8 VMs (`v03-ref-01`, 6 initial Pair VMs, and `v03-pair-xyce-r1`) was **`$25.66`** (`3 × $3.57 + 5 × $2.99`), well inside both the **`$38.00` planned cap** and **`$48.00` hard cap**. Note that `v03-pair-xyce-r1` was recorded with `is_retry: false` in the operator budget ledger, which enforced the stricter `$38.00` planned cap rather than tapping the `$10.00` retry buffer. Post-campaign AWS leftover verification returned zero running instances and zero lingering EBS volumes.

## 3. Frozen 7-Engine Provenance & Profile Table (`manifest-freeze-v0.3`)

| Engine | Pinned Version / Commit | License | `RECOMMENDED` Profile | `profile_origin` | `REC` PASS (`WA`) | `DEF` PASS (`WA`) | Median / Max `q` (`REC` PASS) |
| :--- | :--- | :--- | :--- | :--- | :---: | :---: | :---: |
| **`ngspice-47`** (anchor) | `47` (SourceForge release tarball) | `BSD-3-Clause` | `--setting klu-1e-4` | `standard_engineering_default` | `6/6` (`0`) | `4/6` (`2`) | `12.91%` / `32.94%` |
| **`sumac`** | `v0.1.1` (`6195b1ab`) | `MPL-2.0` | `--setting gear-1e-4` | `standard_engineering_default` | `6/6` (`0`) | `6/6` (`0`) | `5.58%` / `17.39%` |
| **`ohmic`** | `0.3.0-head` (`fe440b65`) | `MIT OR Apache-2.0` | `--setting gear-1e-4` | `standard_engineering_default` | `5/6` (`0`) | `3/6` (`2`) | `20.13%` / `33.46%` |
| **`neospice`** *(debut)* | `v0.3.0` (`9b306f54`) | `MIT` | `--setting reltol-1e-4` | `standard_engineering_default` | `4/6` (`0`) | `2/6` (`2`) | `20.17%` / `32.94%` |
| **`xyce`** | `Release-7.10.0` (`a592a42a`, Trilinos `97530743`) | `GPL-3.0-only` | `--setting reltol-1e-4-np1` | `standard_engineering_default` | `4/6` (`0`) | `3/6` (`1`) | `7.61%` / `93.80%` |
| **`sansho`** | `v0.1.0` (`6a93cece`) | `MIT OR Apache-2.0` | `--setting reltol-1e-4` | `standard_engineering_default` | `2/6` (`0`) | `2/6` (`0`) | `6.15%` / `11.19%` |
| **`zams`** | `v0.76.0` (`091d430a`) | `Apache-2.0` | `--setting vx` | `upstream_documented` | `1/6` (`1`) | `2/6` (`0`) | `17.25%` / `17.25%` |

## 4. Sensitivity Analyses (LOOO & LODO)

### Leave-One-Oracle-Out (LOOO — [`looo_sensitivity.json`](looo_sensitivity.json))
Baseline admitted set: `6` decks (`csdac255-rc-pex`, `fdda-cmfb-rc-pex`, `guitar-pedal-rc-pex`, `og-ldo-c-pex`, `tt06-555-timer-rc-pex`, `tt09-tdc-rc-pex`).
- Drop `ngspice-47`: `2` decks remain (`guitar-pedal-rc-pex`, `tt06-555-timer-rc-pex`; `-4` decks).
- Drop `ohmic`: `3` decks remain (`guitar-pedal-rc-pex`, `og-ldo-c-pex`, `tt06-555-timer-rc-pex`; `-3` decks).
- Drop `xyce`: `7` decks admitted (`-og-ldo-c-pex`, `+jku-cdac-12b-pex`, `+sensor-decoder-rc-pex` which were `ORACLE_DISPUTED` solely on `xyce`).

### Leave-One-Deck-Out (LODO — [`lodo_sensitivity.json`](lodo_sensitivity.json))
Deterministically recomputed from [`normalization.json`](normalization.json) using frozen `osb.score` (`dolan_more_profile` and `pairwise_identical_pass_matrix`; CI-verified byte-for-byte in `tests/test_v03_published.py`):

| Dropped Deck (`5` remaining) | `sumac` vs `ngspice-47` | `ohmic` vs `ngspice-47` | `neospice` vs `ngspice-47` | `xyce` vs `ngspice-47` | `sansho` vs `ngspice-47` | `zams` vs `ngspice-47` | `tau <= 1.05x` (`sumac` / `ngspice-47`) |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| `csdac255-rc-pex` | `2.78x` (`5/5`) | `1.60x` (`4/5`) | `1.00x` (`3/5`) | `0.50x` (`4/5`) | `0.77x` (`2/5`) | `0.44x` (`1/5`) | `4/5` / `1/5` |
| `fdda-cmfb-rc-pex` | `2.17x` (`5/5`) | `1.27x` (`4/5`) | `0.84x` (`3/5`) | `0.50x` (`4/5`) | `0.50x` (`1/5`) | `0.44x` (`1/5`) | `4/5` / `1/5` |
| `guitar-pedal-rc-pex` | `2.11x` (`5/5`) | `1.25x` (`4/5`) | `0.91x` (`4/5`) | `0.40x` (`3/5`) | `0.77x` (`2/5`) | `0.44x` (`1/5`) | `4/5` / `1/5` |
| `og-ldo-c-pex` | `2.22x` (`5/5`) | `1.49x` (`5/5`) | `0.91x` (`4/5`) | `0.46x` (`3/5`) | `0.77x` (`2/5`) | `0.44x` (`1/5`) | `4/5` / `1/5` |
| `tt06-555-timer-rc-pex` | `2.64x` (`5/5`) | `1.62x` (`4/5`) | `0.84x` (`3/5`) | `0.49x` (`3/5`) | `0.77x` (`2/5`) | `0.44x` (`1/5`) | `4/5` / `1/5` |
| `tt09-tdc-rc-pex` | `3.62x` (`5/5`) | `1.80x` (`4/5`) | `0.98x` (`3/5`) | `0.68x` (`3/5`) | `1.20x` (`1/5`) | `N/A` (`0/5`) | `5/5` / `0/5` |

## 5. Independent Deterministic Verification

```sh
python3 -m osb replay \
  --inputs results/v0.3/replay_inputs.json \
  --repo-root . \
  --published-dir results/v0.3 \
  --audit-path results/v0.3/ADMISSION_AUDIT.md
cmp results/v0.3/ADMISSION_AUDIT.md suites/sky130-core-v0.3/ADMISSION_AUDIT.md
python3 -m unittest tests/test_v03_published.py -v
```
