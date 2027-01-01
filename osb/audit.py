# SPDX-License-Identifier: Apache-2.0
"""osb/3 deterministic manifest builder, pre-launch lock verifier, and ADMISSION_AUDIT.md renderer."""
from __future__ import annotations

from pathlib import Path
from typing import Any

from . import ORACLE_AGREE_MAX_FRACTION, OSB_PROTOCOL_ID, OSB_SCHEMA_VERSION
from .schema import (
    COMMIT40_RE,
    PHASE1_ORACLE_KEYS,
    PHASE1_ORACLE_STATUSES,
    PHASE1_PEAK_DETAIL_KEYS,
    PHASE1_RECORD_KEYS,
    PHASE1_RECORD_STATUSES,
    SHA256_RE,
    assert_clean_public_text,
    is_valid_nonneg_number,
    load_ledger_with_phase1,
    load_oracle_registry_with_raw,
    require,
    sha256_canonical,
)
from .score import evaluate_oracle_consensus, select_verified_core_decks

DECK_IDENTITY_KEYS = ("id", "url", "deck_sha256", "domain", "recipe", "supply_sources", "extra_includes")


def build_suite_manifest(
    ledger_entries: list[dict[str, Any]],
    admission: dict[str, Any],
    oracle_registry_raw: dict[str, Any],
    pdk_cfg: dict[str, Any] | None,
    *,
    suite_id: str,
    lock_ref: str,
    lock_commit: str,
) -> dict[str, Any]:
    """Deterministically build manifest.json from locked ledger + Phase 1 admission."""
    require(admission["n_admitted"] > 0, "cannot freeze suite manifest with 0 VERIFIED_CORE decks")
    require(bool(COMMIT40_RE.match(lock_commit)), f"lock_commit must be 40-char SHA, got {lock_commit!r}")
    if pdk_cfg is not None:
        archives = pdk_cfg.get("archives")
        require(isinstance(archives, list) and len(archives) > 0, "pdk.archives must be non-empty list")
        for arch in archives:
            require(isinstance(arch.get("name"), str) and bool(arch["name"]), "pdk archive missing name")
            require(isinstance(arch.get("url"), str) and arch["url"].startswith("https://"), "pdk archive bad url")
            require(isinstance(arch.get("sha256"), str) and bool(SHA256_RE.match(arch["sha256"])),
                    f"pdk archive {arch.get('name')} invalid sha256")

    oracle_id = sha256_canonical(oracle_registry_raw)
    accredited = sorted(oracle_registry_raw["oracles"].keys())
    require("zams" not in {o.lower() for o in accredited}, "Zams forbidden in accredited_oracles")

    decks: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for d in admission["admitted_decks"]:
        cid = d["id"]
        require(cid not in seen_ids, f"duplicate admitted deck id: {cid!r}")
        seen_ids.add(cid)
        disp = admission["dispositions"][cid]
        deck_obj = {k: v for k, v in d.items() if k != "phase1"}
        deck_obj["agreeing_oracles"] = sorted(disp["agreeing_oracles"])
        deck_obj["distinct_backends"] = int(disp["distinct_backends"])
        deck_obj["tiebreak_hash"] = disp["tiebreak_hash"]
        decks.append(deck_obj)

    return {
        "schema_version": OSB_SCHEMA_VERSION,
        "protocol_id": OSB_PROTOCOL_ID,
        "suite_id": suite_id,
        "lock_ref": lock_ref,
        "lock_commit": lock_commit,
        "oracle_id": oracle_id,
        "accredited_oracles": accredited,
        "locked_candidate_count": len(ledger_entries),
        "admitted_count": len(decks),
        "reduced_size": bool(admission.get("reduced_size")),
        "pdk": pdk_cfg,
        "decks": decks,
    }


def validate_manifest_basic(manifest: dict[str, Any]) -> None:
    """Basic structural gate before any VM/container launch."""
    decks = manifest.get("decks")
    require(isinstance(decks, list) and len(decks) > 0, "manifest must contain >= 1 admitted deck")
    if "admitted_count" in manifest:
        require(manifest["admitted_count"] == len(decks),
                f"manifest admitted_count ({manifest['admitted_count']}) != len(decks) ({len(decks)})")
    ids = [d.get("id") for d in decks]
    require(all(isinstance(x, str) and bool(x) for x in ids), "manifest contains deck with empty id")
    require(len(set(ids)) == len(ids), f"manifest contains duplicate deck ids: {ids}")


def verify_manifest_matches_locked_evidence(
    manifest: dict[str, Any],
    *,
    ledger_path: Path,
    phase1_path: Path,
    oracle_registry_path: Path,
    n_target: int = 8,
    min_full_suite: int = 6,
) -> dict[str, Any]:
    """Fail-closed pre-launch reconstruction check (Codex R3 P0 fix):

    Recomputes admission, oracle_id, agreeing_oracles, and full deck recipe identity from
    locked ledger + phase1_evidence.jsonl + oracle_versions.toml before spending any AWS budget.
    """
    validate_manifest_basic(manifest)
    _, oracle_raw, expected_oracle_id = load_oracle_registry_with_raw(oracle_registry_path)
    require(
        manifest.get("oracle_id") == expected_oracle_id,
        f"manifest oracle_id ({manifest.get('oracle_id')}) != recomputed ({expected_oracle_id})",
    )
    expected_accredited = sorted(oracle_raw["oracles"].keys())
    require(
        sorted(manifest.get("accredited_oracles") or []) == expected_accredited,
        f"manifest accredited_oracles != frozen registry {expected_accredited}",
    )

    entries = load_ledger_with_phase1(ledger_path, phase1_path, oracle_registry_path)
    if "locked_candidate_count" in manifest:
        require(
            manifest["locked_candidate_count"] == len(entries),
            f"manifest locked_candidate_count ({manifest['locked_candidate_count']}) != ledger ({len(entries)})",
        )
    admission = select_verified_core_decks(entries, n_target=n_target, min_full_suite=min_full_suite)
    expected_ids = list(admission["admitted_ids"])
    actual_ids = [d["id"] for d in manifest["decks"]]
    require(actual_ids == expected_ids, f"manifest admitted decks {actual_ids} != deterministic admission {expected_ids}")

    by_id = {e["id"]: e for e in entries}
    for md in manifest["decks"]:
        cid = md["id"]
        le = by_id[cid]
        exp_agree = sorted(admission["dispositions"][cid]["agreeing_oracles"])
        require(
            sorted(md.get("agreeing_oracles") or []) == exp_agree,
            f"manifest agreeing_oracles mismatch for {cid}: {md.get('agreeing_oracles')} != {exp_agree}",
        )
        for k in DECK_IDENTITY_KEYS:
            if k in le:
                require(md.get(k) == le.get(k), f"manifest deck {cid!r} field {k!r} diverges from locked ledger")
    return admission


def _fmt_pct(q: Any) -> str:
    return f"{float(q) * 100.0:.2f}%" if is_valid_nonneg_number(q) else "—"


def _fmt_s(w: Any) -> str:
    return f"{float(w):.2f}s" if is_valid_nonneg_number(w) else "—"


def _deterministic_repro_cmd(cid: str, oracle_id: str, tmax_s: float | None) -> str:
    setting = "ref-a" if oracle_id == "ngspice-47" else ("reltol-3e-5" if oracle_id == "xyce" else "default")
    thr = 1 if oracle_id == "xyce" else 8
    tmax_note = f" (tmax/2={tmax_s / 2.0:.6g}s)" if is_valid_nonneg_number(tmax_s) else ""
    return (
        f"python3 simulators/{oracle_id}/run --deck {cid}_ref.sp "
        f"--raw out.raw --threads {thr} --setting {setting}{tmax_note}"
    )


def render_admission_audit(
    ledger_entries: list[dict[str, Any]],
    admission: dict[str, Any],
    oracle_registry_raw: dict[str, Any],
    *,
    lock_ref: str = "v0.3-ledger-lock",
    lock_commit: str = "unknown",
) -> str:
    """Render 100% byte-deterministic ADMISSION_AUDIT.md covering ALL locked candidates."""
    oracle_id = sha256_canonical(oracle_registry_raw)
    accredited = sorted(oracle_registry_raw["oracles"].keys())
    total = len(ledger_entries)
    n_adm = admission["n_admitted"]

    lines = [
        f"# Admission & Phase 1 Oracle Audit — `{oracle_registry_raw.get('suite_id', 'osb/3')}`",
        "",
        f"- **Locked Ledger Ref**: `{lock_ref}` (`{lock_commit}`)",
        f"- **Accredited Non-Zams Oracles (`oracle_id={oracle_id[:12]}`)**: {', '.join(f'`{o}`' for o in accredited)}",
        f"- **Candidate Pool / Admitted Core**: **`{total}` locked candidates -> `{n_adm}` `VERIFIED_CORE` admitted**"
        + (" *(REDUCED_SIZE)*" if admission.get("reduced_size") else ""),
        f"- **Agreement Gate**: All-pairs `max(q_ab, q_ba) <= {ORACLE_AGREE_MAX_FRACTION * 100.0:.0f}%` of every accuracy gate; zero majority vote; zero post-lock edits.",
        "",
        "## Governance, Scope & Attribution Policy",
        "",
        "- **Pre-Registration Proof vs Limitations**: The Git tag proves immutable pre-registration of the locked candidate ledger and non-Zams oracle registry before Phase 1. Execution compliance is audited via the machine-readable `phase1_evidence.jsonl` sidecar. Candidate-pool discovery coverage remains a documented corpus limitation.",
        "- **Strict Neutral Attribution**: Every non-convergence, parse failure, or inter-oracle divergence documented below is a pipeline observation under OSB's pinned adapter and environment. Root cause remains unassigned unless independently reproduced upstream; no upstream simulator defect is asserted.",
        "- **Excluded Candidates Are `NOT_SCORED`**: Excluded (`ORACLE_DISPUTED`, `SINGLE_ORACLE`, `NO_ORACLE`, `STATIC_REJECTED`) and capacity-deferred (`DEFERRED_CAP`, `DEFERRED_LINEAGE_CAP`) rows never enter scored leaderboard denominators, Dolan-Moré profiles, or pairwise speedups.",
        "",
        "## `phase1_evidence.jsonl` Allowlist Schema",
        "",
        f"- **Top-level keys**: {', '.join(f'`{k}`' for k in sorted(PHASE1_RECORD_KEYS))}",
        f"- **Record `status` values**: {', '.join(f'`{s}`' for s in sorted(PHASE1_RECORD_STATUSES))}",
        f"- **Oracle entry keys**: {', '.join(f'`{k}`' for k in sorted(PHASE1_ORACLE_KEYS))}",
        f"- **Oracle `status` values**: {', '.join(f'`{s}`' for s in sorted(PHASE1_ORACLE_STATUSES))}",
        f"- **`peak_detail` flat keys**: {', '.join(f'`{k}`' for k in sorted(PHASE1_PEAK_DETAIL_KEYS))}",
        "",
        "## Candidate Summary (All Locked Candidates in Ledger Order)",
        "",
        "| # | Candidate | Bucket | Origin | Disposition | Agreeing Oracles | Worst Pairwise `q` |",
        "| :---: | :--- | :--- | :--- | :--- | :--- | :---: |",
    ]

    for idx, e in enumerate(ledger_entries, 1):
        cid = e["id"]
        disp = admission["dispositions"].get(cid, {})
        st = disp.get("status", "UNKNOWN")
        p1 = e.get("phase1") or {}
        pw = p1.get("pairwise_max_q") or {}
        if st == "ADMITTED_CORE":
            agree = ", ".join(f"`{o}`" for o in sorted(disp.get("agreeing_oracles") or []))
            wq = _fmt_pct(max(pw.values())) if pw else "—"
        elif st == "STATIC_REJECTED":
            agree = "—"
            wq = "`NOT_SCORED`"
        else:
            cons = disp.get("consensus") or evaluate_oracle_consensus(p1.get("oracles") or {}, pw)
            ag = sorted(cons.get("agreeing_oracles") or [])
            agree = ", ".join(f"`{o}`" for o in ag) if ag else "—"
            wq = f"`NOT_SCORED` ({_fmt_pct(max(pw.values()))})" if pw else "`NOT_SCORED`"
        lines.append(f"| {idx} | [`{cid}`](#{cid}) | `{e['bucket']}` | `{e['origin']}` | `{st}` | {agree} | {wq} |")

    lines.append("")
    lines.append("## Per-Candidate Evidence & Standalone Reproducers")
    lines.append("")

    for e in ledger_entries:
        cid = e["id"]
        disp = admission["dispositions"].get(cid, {})
        st = disp.get("status", "UNKNOWN")
        p1 = e.get("phase1") or {}
        oracles = p1.get("oracles") or {}
        pw = p1.get("pairwise_max_q") or {}
        tmax_s = (e.get("recipe") or {}).get("tmax_s")

        lines.append(f'<a id="{cid}"></a>')
        lines.append(f"### `{cid}` — `{st}`")
        lines.append("")
        lines.append(f"- **Upstream**: `{e['repository']}` @ `{e['commit']}` (`{e['source']}`)")
        lines.append(f"- **License / Origin / Bucket**: `{e['spdx_license']}` / `{e['origin']}` / `{e['bucket']}` | **Org / Lineage**: `{e['org']}` / `{e['lineage_id']}`")
        lines.append(f"- **Locked `deck_sha256`**: `{e['deck_sha256']}`")

        if st == "STATIC_REJECTED":
            lines.append(f"- **Static Rejection Reason**: {e.get('static_reject_reason') or disp.get('reason') or 'static gate rejection'}")
            lines.append("")
            continue

        lines.append("")
        lines.append("| Oracle | Backend | Phase 1 Status | Self-Conv `q` | Wall A (diag) | Wall B (diag) | Diagnostic |")
        lines.append("| :--- | :--- | :---: | :---: | :---: | :---: | :--- |")
        non_conv_oracles: list[str] = []
        for oid in sorted(oracles.keys()):
            o = oracles[oid]
            ost = o.get("status", "UNKNOWN")
            if ost != "SELF_CONVERGED":
                non_conv_oracles.append(oid)
            diag = o.get("diagnostic_code") or "—"
            if o.get("error_summary"):
                diag = f"`{diag}` ({o['error_summary']})"
            elif diag != "—":
                diag = f"`{diag}`"
            lines.append(
                f"| `{oid}` | `{o.get('backend', oid)}` | `{ost}` | {_fmt_pct(o.get('self_q'))} "
                f"| {_fmt_s(o.get('wall_a_s'))} | {_fmt_s(o.get('wall_b_s'))} | {diag} |"
            )

        if pw:
            lines.append("")
            lines.append("**Bidirectional Pairwise Worst-Case `max(q_ab, q_ba)`**: " + ", ".join(
                f"`{k}` = `{_fmt_pct(pw[k])}`" for k in sorted(pw.keys())
            ))

        peak_detail = p1.get("peak_detail") or []
        if peak_detail:
            lines.append("")
            lines.append("| Pair | Node | `t_peak` | RMSE % Gate | Peak % Gate | Supply % Gate |")
            lines.append("| :--- | :--- | :---: | :---: | :---: | :---: |")
            for pd in peak_detail:
                sp_s = f"{pd['supply_pct']:.2f}%" if pd.get("supply_pct") is not None else "—"
                lines.append(
                    f"| `{pd['pair']}` | `{pd['node']}` | `{pd['t_peak_s']:.6g}s` "
                    f"| `{pd['rmse_pct']:.2f}%` | `{pd['peak_pct']:.2f}%` | `{sp_s}` |"
                )

        if st != "ADMITTED_CORE" or non_conv_oracles:
            lines.append("")
            lines.append(
                "> **Neutral Attribution**: Observed with OSB's pinned adapters and container environment. "
                "Root cause remains unassigned; no upstream simulator defect is asserted."
            )
            lines.append("")
            lines.append("**Standalone Container Reproducers** (using locked `deck_sha256` netlist + recipe):")
            lines.append("```bash")
            for oid in sorted(oracles.keys()):
                lines.append(_deterministic_repro_cmd(cid, oid, tmax_s))
            lines.append("```")
        lines.append("")

    md = "\n".join(lines)
    assert_clean_public_text(md, context="ADMISSION_AUDIT.md")
    return md
