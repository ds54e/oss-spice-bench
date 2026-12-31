# SPDX-License-Identifier: Apache-2.0
"""osb/3 CLI entrypoint: python3 -m osb {admit,diff,replay}."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .diff import diff_campaigns, render_diff_markdown
from .replay import assert_replay_matches_published, replay_campaign
from .schema import load_ledger
from .score import leave_one_oracle_out_sensitivity, select_verified_core_decks


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="osb", description="osb/3 Clean-Slate All-Open OSS SPICE Benchmark CLI")
    sub = p.add_subparsers(dest="cmd", required=True)

    p_admit = sub.add_parser("admit", help="Deterministically select VERIFIED_CORE decks from candidate_ledger.jsonl")
    p_admit.add_argument("--ledger", type=Path, required=True)
    p_admit.add_argument("--n-target", type=int, default=8)
    p_admit.add_argument("--min-full-suite", type=int, default=6)
    p_admit.add_argument("--out", type=Path)

    p_diff = sub.add_parser("diff", help="Compare two osb/3 derived campaign bundles with strict comparability gating")
    p_diff.add_argument("base", type=Path)
    p_diff.add_argument("new", type=Path)
    p_diff.add_argument("--markdown", action="store_true")

    p_rep = sub.add_parser("replay", help="CI gate: deterministically replay derived outputs and verify bit-identity")
    p_rep.add_argument("--inputs", type=Path, required=True, help="JSON bundle of replay inputs")
    p_rep.add_argument("--published-dir", type=Path)

    args = p.parse_args(argv)

    if args.cmd == "admit":
        entries = load_ledger(args.ledger)
        sel = select_verified_core_decks(entries, n_target=args.n_target, min_full_suite=args.min_full_suite)
        sel["looo_sensitivity"] = leave_one_oracle_out_sensitivity(entries, n_target=args.n_target)
        txt = json.dumps(sel, indent=2, sort_keys=True) + "\n"
        if args.out:
            args.out.write_text(txt, encoding="utf-8")
        else:
            sys.stdout.write(txt)
        return 0

    if args.cmd == "diff":
        b = json.loads(args.base.read_text(encoding="utf-8"))
        n = json.loads(args.new.read_text(encoding="utf-8"))
        d = diff_campaigns(b, n)
        sys.stdout.write(render_diff_markdown(d) if args.markdown else json.dumps(d, indent=2, sort_keys=True) + "\n")
        return 0

    if args.cmd == "replay":
        inp = json.loads(args.inputs.read_text(encoding="utf-8"))
        rep = replay_campaign(
            meta=inp["meta"],
            ledger_path=Path(inp["ledger_path"]),
            adapters=inp["adapters"],
            adapter_commit_ts=inp["adapter_commit_ts"],
            ledger_lock_ts=int(inp["ledger_lock_ts"]),
            raw_pair_blocks=inp["raw_pair_blocks"],
            raw_verdicts_rec=inp["raw_verdicts_rec"],
            raw_verdicts_default=inp["raw_verdicts_default"],
            n_target=int(inp.get("n_target", 8)),
            min_full_suite=int(inp.get("min_full_suite", 6)),
        )
        if args.published_dir:
            assert_replay_matches_published(rep, args.published_dir)
            print("OSB_REPLAY_OK: bit-identical match with published artifacts")
        else:
            sys.stdout.write(rep["summary_md"])
        return 0

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
