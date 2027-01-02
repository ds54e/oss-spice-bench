# SPDX-License-Identifier: Apache-2.0
"""Integrity verification for results/INDEX.json and sealed historical/published result bundles."""
from __future__ import annotations

import hashlib
import json
import re
import subprocess
import tempfile
import unittest
from pathlib import Path

from osb.__main__ import main as cli_main
from osb.schema import assert_clean_public_text

REPO_ROOT = Path(__file__).resolve().parent.parent
SHA40_RE = re.compile(r"^[0-9a-f]{40}$")
SHA64_RE = re.compile(r"^[0-9a-f]{64}$")


class TestPublishedResults(unittest.TestCase):
    def test_results_index_checksums_exact_inventory_and_tag_archive(self) -> None:
        idx_path = REPO_ROOT / "results" / "INDEX.json"
        self.assertTrue(idx_path.is_file(), "missing results/INDEX.json")
        idx = json.loads(idx_path.read_text(encoding="utf-8"))
        self.assertEqual(idx["schema_version"], "osb-results-index/1")

        # 1. Verify ALL 15 archived annotated legacy tags reconstruct bit-identically!
        legacy_tags = idx["archived_legacy_tags"]
        self.assertEqual(len(legacy_tags), 15)
        for t in legacy_tags:
            self.assertRegex(t["tag_object_sha"], SHA40_RE)
            self.assertRegex(t["commit_sha"], SHA40_RE)
            rebuilt = subprocess.check_output(
                ["git", "hash-object", "-t", "tag", "--stdin"],
                input=t["raw_tag_object"].encode("utf-8"),
            ).decode("ascii").strip()
            self.assertEqual(rebuilt, t["tag_object_sha"], f"archived tag SHA mismatch: {t['name']}")

        # 2. Verify EVERY release directory's exact inventory & CHECKSUMS.sha256 (zero added/removed/modified files)
        releases = idx["releases"]
        self.assertGreaterEqual(len(releases), 4)
        for rel in releases:
            rdir = REPO_ROOT / rel["results_dir"]
            cs_path = REPO_ROOT / rel["checksums_file"]
            self.assertTrue(rdir.is_dir(), f"missing results dir {rdir}")
            self.assertTrue(cs_path.is_file(), f"missing checksums {cs_path}")
            self.assertEqual(
                hashlib.sha256(cs_path.read_bytes()).hexdigest(),
                rel["checksums_sha256"],
                f"CHECKSUMS.sha256 hash mismatch for {rel['version']}",
            )
            listed: dict[str, str] = {}
            for raw_ln in cs_path.read_text(encoding="utf-8").splitlines():
                if not raw_ln.strip():
                    continue
                digest, rel_f = raw_ln.split("  ", 1)
                self.assertRegex(digest, SHA64_RE)
                listed[rel_f] = digest

            actual_files = sorted(
                p.relative_to(rdir).as_posix()
                for p in rdir.rglob("*")
                if p.is_file() and p.name != "CHECKSUMS.sha256"
            )
            self.assertEqual(len(actual_files), rel["file_count"], f"file count drift in {rel['version']}")
            self.assertEqual(sorted(listed.keys()), actual_files, f"inventory mismatch in {rel['version']}")
            for rel_f, expected_sha in listed.items():
                got_sha = hashlib.sha256((rdir / rel_f).read_bytes()).hexdigest()
                self.assertEqual(got_sha, expected_sha, f"tampered file {rel['version']}/{rel_f}")

            # Public hygiene on all markdown and JSON files inside the release directory
            for doc in sorted(p for p in rdir.rglob("*") if p.is_file() and p.suffix in (".md", ".json")):
                assert_clean_public_text(doc.read_text(encoding="utf-8"), context=str(doc.relative_to(REPO_ROOT)))

            # Live deterministic replay for current-generation published releases
            if rel.get("replayable_by_current_cli"):
                replay_subdirs = rel.get("replayable_suites") or ["."]
                with tempfile.TemporaryDirectory() as td:
                    lineage_args: list[str] = []
                    fsha = rel.get("freeze_commit_sha")
                    if fsha:
                        lin_bytes = subprocess.check_output(
                            ["git", "-C", str(REPO_ROOT), "show", f"{fsha}:LINEAGE.toml"]
                        )
                        lin_p = Path(td) / "LINEAGE.toml"
                        lin_p.write_bytes(lin_bytes)
                        lineage_args = ["--lineage", str(lin_p)]
                    for sub in replay_subdirs:
                        sdir = rdir if sub == "." else (rdir / sub)
                        ri = sdir / "replay_inputs.json"
                        self.assertTrue(ri.is_file(), f"replayable suite {rel['version']}/{sub} missing replay_inputs.json")
                        rc = cli_main(["replay", "--inputs", str(ri), *lineage_args, "--published-dir", str(sdir)])
                        self.assertEqual(rc, 0)


if __name__ == "__main__":
    unittest.main()
