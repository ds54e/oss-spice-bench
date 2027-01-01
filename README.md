The Zams author maintains this benchmark with AI assistance and uses public releases. The author reruns reproducible configuration proposals on AWS `c8a.2xlarge` / `m8a.2xlarge` and publishes the results regardless of which simulator is faster.

# oss-spice-bench

> Reproducible end-to-end wall-clock and accuracy benchmarks for open-source SPICE simulators on real OpenPDK circuits.

- **Latest published results (`v0.3`, 7 SKY130 engines, 6/15 admitted `VERIFIED_CORE`, 6/6 ANCHORED on AWS `m8a.2xlarge`, `osb/3` Source-First All-Native)**: [results/v0.3/SUMMARY.md](results/v0.3/SUMMARY.md) ([Release Notes & Provenance](results/v0.3/RELEASE_NOTES.md) | [Admission Audit](suites/sky130-core-v0.3/ADMISSION_AUDIT.md), frozen tag `manifest-freeze-v0.3` / `results-v0.3`).
- **Archived `v0.2-r1` results (6 SKY130 engines, 6/6 All-Native on AWS `c8a.2xlarge`)**: [results/v0.2-r1/SUMMARY.md](results/v0.2-r1/SUMMARY.md) (frozen tag `manifest-freeze-v0.2.2` / `results-v0.2-r1`).
- **Archived baseline `v0.2` results (`results-v0.2`)**: [results/v0.2/SUMMARY.md](results/v0.2/SUMMARY.md) (`manifest-freeze-v0.2.1` / `results-v0.2`).
- **Historical `v0.1` results (`ngspice-47` vs `Zams v0.61.0`)**: [results/v0.1/SUMMARY.md](results/v0.1/SUMMARY.md) (`results-v0.1`).
- The [roadmap](ROADMAP.md) covers licensing policy, published `v0.3` (`osb/3`) results, and the ratified `osb/4` Equal-Simulator Architecture for `Wave 2` (`SKY130 Large`) and `v0.4+` (`IHP SG13G2`, Multi-Analysis, PVT/MC). See [docs/COMPATIBILITY_NOTES.md](docs/COMPATIBILITY_NOTES.md) for unmodified SKY130A PDK compatibility notes and pre-freeze methodology disclosures.

## Scope: Open-Source Simulators Only

`oss-spice-bench` runs identical OpenPDK circuits across installed open-source SPICE simulators and records status, end-to-end wall-clock time, memory, and accuracy against a stated reference—not a single-winner leaderboard, and results apply only to the listed decks, versions, and hardware. Every benchmarked simulator must be released under an **OSI-approved open-source license** and be reproducibly fetchable or buildable in a clean public container. Proprietary simulators—including commercial EDA tools and closed-source freeware—are intentionally out of scope, and their license terms may restrict publishing benchmarks. Contributions containing proprietary simulator timings (named or anonymized), proprietary-derived reference waveforms, or NDA/confidential PDK or model files will not be accepted.

**SKY130 decks where ngspice takes >= 10s.** This repository contains the benchmark harness, frozen manifests (`manifest.json` for `v0.1`, `manifest_v02.json` for `v0.2`), and verbatim AWS publication results under `results/`. [SPEC_V01.md](SPEC_V01.md) defines the v0.1 base protocol. The harness, schemas and original stimuli use [Apache-2.0](LICENSE). Published result tables use CC-BY-4.0. Upstream assets retain their own licenses. Never commit third-party decks, PDK files, binaries or generated images. Publish the Dockerfile only. Never distribute a prebuilt container containing GPL tools.

## Offline quickstart

Use Python 3.10 or newer, GCC and the zstd CLI on Linux. The Python harness uses the standard library. No installer, simulator, cloud credentials or network access is needed for these checks.

```sh
mkdir -p tmp
TMPDIR="$PWD/tmp" gcc -O2 -Wall -Wextra -Werror calib.c -o tmp/calib -lm
./tmp/calib --quick --iters 1
python3 fetch.py --check-only
python3 aws_run.py --dry-run --run-id smoke-001 --s3-bucket example-bucket
python3 -m unittest discover -s tests -v
```

Expect `FROZEN_READY` from the offline metadata check. The dry run prints the launch request and shell script without contacting AWS. Quick calibration uses 1 MiB for the pointer cycle and 16 MiB total for three arrays. Production uses 16 MiB and 256 MiB, respectively. STREAM reports decimal GB/s for two reads and one write per element.

## Frozen inputs and staging

[manifest.json](manifest.json) records six Apache-2.0 designs, their stimuli and scoring rules, and the reasons for rejecting eight other candidates. Each cohort contains three real SKY130 circuits. The cohorts have disjoint upstream repositories.

| Cohort | Deck ID | Circuit | Scored output |
| --- | --- | --- | --- |
| A (KNOWN) | `jku-cdac-12b-pex` | JKU 12-bit C-extracted post-layout CDAC array | `v(ctop)` |
| A (KNOWN) | `jku-adc-bridge` | JKU 1,600-cell digital SPI bridge | `v(dat_o)` |
| A (KNOWN) | `embelon-opamp-pex` | Embelon post-layout cascode op-amp | `v(out)` |
| B (UNSEEN) | `openram-1k-sram` | OpenRAM 1 KiB SRAM | `v(dout0_0)`, `v(dout0_1)` |
| B (UNSEEN) | `tt09-tdc-rc-pex` | Taped-out TT09 Vernier TDC with full RC extraction | `v(term_0)` through `v(term_7)` |
| B (UNSEEN) | `caravel-ring-osc` | Caravel ring oscillator | `v(clockp0)` |

The CDAC transient spans 1.5 µs. The bridge runs for 300 ns with 16 samples from 35 to 185 ns at 10 ns intervals. The TDC runs for 400 ns. All eight outputs are sampled 40 times each, from 9.5 to 399.5 ns at 10 ns intervals.

Run `python3 fetch.py --fetch --dest work/inputs` with network access and a clean destination. This checks the downloaded bytes against all 14 SHA-256 pins. The offline check alone cannot establish upstream availability, licensing or publication of the Git tag.

- The fetcher streams the two Ciel archives through `zstd -dc`, rejects traversal and links, and checks for `sky130A/libs.tech/ngspice/sky130.lib.spice` after merging the regular files.
- The runner inserts verified deck text at `{asset}` and indexed extra includes at `{extra_0}`, etc. The Caravel deck uses the OpenFASOC copy of the HD library. Staging removes its final `.end` from the ring netlist so the runner can append stimulus and analysis cards. The JKU CDAC and bridge declarations expand to 125 and 60 ports, respectively. OpenRAM absolute PDK paths are rewritten deterministically. Original downloads remain intact.
- The Dockerfile pins the amd64 Ubuntu and AWS CLI stages. It downloads the Zams release and builds ngspice and the BSIM4 OSDI library from the same verified ngspice-47 archive. The pinned Zams Git checkout supplies the adapter C source, headers and ISA checker alongside the SHA-256-checked builder, BSIM4 checksum list and OSDI header. The builder verifies the individual Berkeley ECL-2.0 sources.
- The runner checks both MOS families and five passive families before scoring. Actual admission to the heavy table depends on ngspice 8T solve time.

Publish the reviewed manifest, recipes, rejection log, gates and harness under the immutable tag **before collecting Zams performance numbers**. Commit `results-v0.1` separately after the runs.

```sh
git tag -a manifest-freeze-v0.1 -m "Freeze v0.1 cohorts, rejected candidates and accuracy gates"
git push origin manifest-freeze-v0.1
```

A transient recipe has this shape. Replace the illustrative subcircuit name, connections, timings and node count with the reviewed design.

```json
{
  "analysis": "sim",
  "nodes": 6400,
  "pex": true,
  "stimulus": "{asset}\nVdd vdd 0 1.8\nVin in 0 pulse(0 1.8 1n 10p 10p 4n 10n)\nX1 in out vdd 0 example",
  "stop_s": 1e-6,
  "tmax_s": 1e-10,
  "intervals": 10000,
  "score": {"vectors": ["v(out)"]}
}
```

For transient runs, `zams sim --wave-grid accepted` writes accepted internal timesteps to `--raw-out` so a coarse print grid cannot shift switching edges. Analog scoring uses `intervals + 1` uniformly spaced points through `stop_s`. The grid starts at `tmax_s` for `uic: true` because the first accepted time can be positive. Other analog transients start at zero.

Transient current vectors have no defined accuracy gate and are rejected. For `op` or `dc`, put the analysis card in the stimulus, use the analog domain and specify any additional current names in `score.currents`. DC sweeps require `score.sweep` naming the raw axis. Switching uses `score.sample_times` in seconds and `score.tclk_s`. List numerical codes under `score.codes`. Each sample must be within 0.001 of an integer. Rounded codes must agree exactly. Voltage crossing checks apply only to bit vectors. Oscillators may set `score.settle_time_s`. Only frequency, RMS-equivalent amplitude (`2*sqrt(2)*RMS_AC`) and duty over 20 settled cycles are compared. Absolute phase is irrelevant.

## AWS via SSH

Use an Ubuntu 24.04 AMI with one EBS root at `/dev/sda1`, a public subnet, outbound HTTPS and SSH ingress restricted to the operator. The launcher uses the local AWS CLI profile and the AMI's `ubuntu` account. It tags both the instance and the 30 GiB gp3 volume. The guest needs no instance profile, S3 access or checkout credentials. SSH trusts the first host key and pins it for the run.

```sh
AWS_REGION=ap-northeast-1 python3 aws_run.py --dry-run --transport ssh \
  --aws-profile zams-bench --project-tag zams-bench --instance-type c8a.2xlarge \
  --run-id preflight-001 --ami "$AMI" --subnet "$SUBNET" --security-group "$SG" \
  --key-name zams-bench-tokyo --ssh-key ~/.ssh/id_ed25519_aws_zams_bench \
  --out-dir work/preflight-001 --ngspice-only-preflight
```

Remove `--dry-run` for a billable run. The launcher copies the local build inputs over SCP, builds natively, stages the pinned assets and retrieves results into an empty `--out-dir` (default `work/RUN_ID`) before termination. The 16 GiB `c8a.2xlarge` uses 2 GiB tmpfs and `--memory-max 12G`. Use it only if peak RSS stays at or below 12 GiB. The default `m8a.2xlarge` uses 6 GiB tmpfs and `--memory-max 24G`.

Before publishing the freeze tag, use `--ngspice-only-preflight` with the pinned manifest. The launcher verifies staged inputs, exercises the Step 0 decks and checks each ngspice 8T default waveform against itself using the campaign scoring rules. It never executes Zams. Inspect `parity.json`, `preflight_ngspice.json` and the printed table. A failed check or solve time outside 10–600 seconds returns a nonzero exit. Signals must be finite and reach the stop time. Each switching voltage must cross half supply, analog outputs must vary, and the oscillator must complete 20 settled cycles.

Add `--preflight-refs` to `--ngspice-only-preflight` to compare both Stage 0 ngspice references on every deck without invoking Zams. The JSON and table show wall and solve times for `ref-a` and `ref-b` and their agreement. Only `PASS` succeeds. A `DISPUTED` or unavailable reference fails preflight.

Set `--hours` to an integer from 1 to 24. Defaults are 2 hours for preflight, 4 with references, 12 for a full SSH campaign and 6 for S3. The launcher sets the VM watchdog, SSH timeout and `bench.py --budget-s` together. The boot deadline includes setup time.

After the public freeze, omit both preflight flags and pass `--repo "$PUBLIC_HTTPS_GIT_URL"` for a full SSH campaign on one VM. Use a clean set of tracked build inputs at the same commit as the local and public freeze tags. SSH retrieves partial results on benchmark failure and reports a missing completion marker. The S3 transport below supports cross-VM resume and automatic noisy reruns.

## AWS via S3 and an instance profile

- Use a single public Ubuntu 24.04 x86-64 AMI with one EBS root at `/dev/sda1`, a public subnet with outbound HTTPS, an empty-ingress security group and quota for one 8-vCPU, 32 GiB `m8a.2xlarge`. Check current prices, account limits and S3 retention before use. Set the AWS CLI region and use a same-region bucket. Use a dedicated operator identity with EC2 lifecycle, PassRole, IAM inspection and bucket list/write access plus GetObject access for signing resume downloads.
- Install AWS CLI v2 on the operator machine. Generate the inline policy below for each run ID. Attach exactly that inline policy to the dedicated EC2 role with an EC2 trust policy. No managed policies or EC2 permissions on the guest. The operator signs one-hour GET URLs for individual reference checkpoints, qualification rows and their index. Keep the index and EC2 user data private. The VM role can only put objects under its run prefix.
- Check `--check-leftovers` before and after. Run the live `--kill-test` with a unique run ID first. It launches a billable VM with no instance profile and verifies shutdown and volume cleanup. The example commands below the policy use real AWS resources. Supply your own values for all shell variables.
- The launcher reserves $0.46 per hour plus $1.24 per attempt ($4 at the six-hour default) against a maximum $25 per run ID, including retries. It records each attempt’s hours in S3 reservation metadata. It cannot cap the AWS invoice. Verify that the reservation covers local compute, storage, IP and transfer prices. Never clear reservation objects to resume.
- EC2 receives a Bash interpreter directive followed immediately by the watchdog command (default `shutdown -h +360`). The VM masks and stops background apt services and timers, waits up to 300 seconds for the dpkg lock, disables swap, mounts a 6 GiB tmpfs, enables cgroup v2 memory accounting, checks the manifest against the public tag and builds natively. **Never cross-build on a laptop.** The OSDI build needs no external build arguments. IMDSv2 is required. Guest shutdown terminates the VM and deletes its EBS root. The operator reuses one client token for launch retries, recovers lost responses by token and requests termination in a `finally` block. Cleanup allows time for volume deletion to propagate.

```sh
python3 aws_run.py --print-iam-policy --s3-bucket "$BUCKET" --run-id "$RUN"
python3 aws_run.py --check-leftovers
python3 aws_run.py --kill-test --s3-bucket "$BUCKET" --run-id "$RUN-kill" \
  --ami "$AMI" --security-group "$SG" --subnet "$SUBNET"
python3 aws_run.py --s3-bucket "$BUCKET" --run-id "$RUN" --ami "$AMI" \
  --security-group "$SG" --subnet "$SUBNET" --profile "$INSTANCE_PROFILE" \
  --repo "$PUBLIC_HTTPS_GIT_URL" --max-budget-usd 25.0
```

Add `--resume` to the last command to continue. Every process needs its entire timeout plus 120 seconds of upload margin. Each VM runs parity and calibrates independently. The runner uploads compressed reference plots and their observations under `refs/<manifest hash>/`. A fresh VM verifies the run, manifest, deck and simulator identities before reusing those checkpoints and Stage 1 rows. Both simulators require the same Dockerfile hash. ngspice also requires the same source hash, and Zams requires the same release binary hash and version. Rows retain the actual binary and OSDI hashes from their original hosts. The runner restores the selected settings and skips completed tracks. Measured pairs stay on one host. Incomplete tracks restart in a new attempt prefix.

The runner budgets five hours for a track, leaving an hour for setup and probes. If all distinct configurations at their timeout limits would exceed that budget, the default and global roles get separate checkpoints. Each role gets its own complete paired warmup and measurements, even when one simulator has the same setting in both roles. A noisy measured row immediately creates `noisy.done`. After the original campaign completes, the operator starts at most one fresh paired rerun within the remaining budget. Use the same `--resume` command if that rerun is interrupted. Preserve all attempts.

## Reading the results (`v0.1` Protocol; see `results/v0.3/SUMMARY.md` for `v0.3`)

> Note: The bulleted runner notes below describe the archived `v0.1` (`manifest.json`) two-engine protocol. For the latest 7-engine `v0.3` (`osb/3`, `m8a.2xlarge`, Multi-Oracle + Dolan–Moré + Pairwise Identical-PASS Matrix) protocol—covering `ngspice-47`, `Sumac v0.1.1`, `Ohmic 0.3.0-head`, `neospice v0.3.0`, `Xyce 7.10.0`, `Sansho v0.1.0`, and `Zams v0.76.0`—see [results/v0.3/SUMMARY.md](results/v0.3/SUMMARY.md), [results/v0.3/RELEASE_NOTES.md](results/v0.3/RELEASE_NOTES.md), and [ROADMAP.md](ROADMAP.md). For archived `v0.2` / `v0.2-r1` (`c8a.2xlarge`), see [results/v0.2-r1/SUMMARY.md](results/v0.2-r1/SUMMARY.md).

Each `v0.1` simulator observation follows [result.schema.json](result.schema.json). For one attempt, run `python3 bench.py --report work/attempt`. For the campaign report, pass the parent directory containing the downloaded `vm-*` and `rerun-*` folders and their `.done` files. This combines only complete timing tracks from the original campaign. Add `--rerun` to report the rerun separately with the original preparation data. Keep both raw observations and reports. Exclude `resume-index.json` from publication.

- Step 0 checks both MOS polarities, gate capacitance, resistor DC and AC, and both capacitor frequencies. It checks ngspice linkage to `libgomp` and requires at least eight observed threads on a separate 64-NFET transient. `parity.json` records the measurements. MOS failures stop scoring. A passive failure quarantines only decks using that family in the asset or stimulus. `quarantine.json` lists those exclusions, which stay in the denominator.
- Ref A and B each have a 3600-second timeout. Missing references are reported as unavailable with the underlying failure. Only disagreement between the two ngspice trajectories yields `DISPUTED`. Tightened Zams disagreement stays in coverage as `ZAMS_REF_MISMATCH`. Explicit Zams non-convergence is `INCONCLUSIVE`. Failed admission runs appear under `INELIGIBLE` with a reason. If no KNOWN deck qualifies, only default pairs run on eligible holdouts.
- Stage 1 selects global settings from KNOWN. The 4T check is diagnostic. The untouched ngspice KLU baseline has default reltol 1e-3. KLU is selected in both the generated deck and `.spiceinit` and checked in the log. Sparse is eligible only below 5k nodes or on KLU failure. Zams presets apply to the transient track. DC and OP have a single default track with explicit threads. Page 1 excludes `mx`.
- Stage 2 uses CPU 0 at 1T and CPUs 0–7 at 8T, a fresh cgroup per process (24 GiB by default), one warmup and three or five measurements. Within each track, each repeat runs all unique simulator and setting pairs in one block. The whole order reverses on alternate repeats. Exactly 60 seconds enters the heavy tier. Times are external wall medians through process exit. Solve-only times are for admission and diagnostics. Publish all samples, including failures and `NOISY` observations. Five-sample IQR uses inclusive quartiles.
- Page 1 gives ngspice wall time divided by Zams wall time. Larger than one favors Zams. Show one-sided timeout bounds, exclusions and coverage. KNOWN and UNSEEN always have separate paired-PASS geomeans. The A/B gap is their quotient. Per-deck optimizations belong only under **ORACLE — EXCLUDES SEARCH COST**.

## Reproducible simulator PRs

`Xyce` was **NOT_TESTED** in archived `v0.1` and is fully benchmarked (`Xyce 7.10.0`) from `v0.2` onward alongside `Sumac`, `Ohmic`, `Sansho`, `Zams`, and (from `v0.3`) `neospice` (see `simulators/`). Additional pure-OSS simulator adapter PRs are welcome; do not call any simulator unsupported without a published incompatibility log.

Fork the frozen tag and submit one reproducible PR. Include the simulator release, immutable public URL, license, source and binary SHA-256, native build flags, exact argv, init file and thread controls. Add adapter tests for solver selection, effective threads and the same saved signals. Include the manifest hash, deck IDs, parity and reference logs, raw-output instructions, all statuses and complete commands to reproduce. Keep the gates and cohorts unchanged. Qualify new ngspice flags or a Xyce adapter on KNOWN only, then apply the selected setting unchanged to UNSEEN. Do not attach proprietary inputs or prebuilt images.
