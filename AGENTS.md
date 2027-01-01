# Working on oss-spice-bench

- Start with `README.md`, `ROADMAP.md`, and `python3 -m osb --help`.
- Read `CONTRIBUTING.md` for local test, C helper build, and adapter conventions.
- Run `./scripts/pre_aws_gate.sh` before any commit or AWS launch; never launch AWS before all roster engines pass High-Z Canary (`--live-canary` on a worker host).
- Never edit sealed `results/v0.*/` files or their `CHECKSUMS.sha256` manifests.
- Tag policy (SemVer only from `v0.4.0`): never create `manifest-freeze-*`, `results-*`, or `*-ledger-lock` tags. AWS VMs fetch and verify exact 40-char commit SHAs directly; cut a single `v0.x.0` tag only when publishing verified results.
- Equal-Simulator Governance (`osb/4`): zero privileged oracle club, zero privileged 1.0x anchor, Zero-All static deck admission (`osb audit`), Zero-Edit netlists, and 1 independent `solver_lineage` = 1 consensus vote (`LINEAGE.toml`).
