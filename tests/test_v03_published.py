# SPDX-License-Identifier: Apache-2.0
"""Deterministic publication integrity tests for frozen results/v0.3."""

from __future__ import annotations

import json
import subprocess
import sys
import unittest
from pathlib import Path

from osb.schema import assert_clean_public_text, canonical_json
from osb.score import dolan_more_profile, pairwise_identical_pass_matrix

REPO_ROOT = Path(__file__).resolve().parent.parent
PUB_DIR = REPO_ROOT / "results" / "v0.3"
FROZEN_AUDIT = REPO_ROOT / "suites" / "sky130-core-v0.3" / "ADMISSION_AUDIT.md"


class TestPublishedV03Results(unittest.TestCase):
    def test_osb_replay_byte_identical(self) -> None:
        inputs_path = PUB_DIR / "replay_inputs.json"
        self.assertTrue(inputs_path.is_file(), "missing results/v0.3/replay_inputs.json")
        proc = subprocess.run(
            [
                sys.executable,
                "-m",
                "osb",
                "replay",
                "--inputs",
                str(inputs_path),
                "--repo-root",
                str(REPO_ROOT),
                "--published-dir",
                str(PUB_DIR),
                "--audit-path",
                str(PUB_DIR / "ADMISSION_AUDIT.md"),
            ],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
        )
        self.assertEqual(proc.returncode, 0, f"osb replay failed: {proc.stdout}\n{proc.stderr}")
        self.assertIn("OSB_REPLAY_OK", proc.stdout)
        self.assertEqual(
            (PUB_DIR / "ADMISSION_AUDIT.md").read_bytes(),
            FROZEN_AUDIT.read_bytes(),
            "published ADMISSION_AUDIT.md drifted from frozen suite audit",
        )

    def test_lodo_sensitivity_byte_identical_recomputation(self) -> None:
        norm = json.loads((PUB_DIR / "normalization.json").read_text(encoding="utf-8"))
        ri = json.loads((PUB_DIR / "replay_inputs.json").read_text(encoding="utf-8"))
        lodo_path = PUB_DIR / "lodo_sensitivity.json"
        self.assertTrue(lodo_path.is_file(), "missing results/v0.3/lodo_sensitivity.json")

        engines = sorted(norm["normalized_times_s"].keys())
        decks = sorted(norm["deck_anchor"].keys())
        pass_by_engine = {e: set(norm["normalized_times_s"][e].keys()) for e in engines}

        dropped = {}
        for d_out in decks:
            sub_decks = [d for d in decks if d != d_out]
            sub_norm = {
                e: {d: t for d, t in times.items() if d != d_out}
                for e, times in norm["normalized_times_s"].items()
            }
            sub_pass = {e: {d for d in ds if d != d_out} for e, ds in pass_by_engine.items()}
            dm = dolan_more_profile(sub_norm, sub_decks, sub_pass)
            pw = pairwise_identical_pass_matrix(sub_norm, sub_pass, sub_decks)
            dropped[d_out] = {
                "remaining_decks": sub_decks,
                "dolan_more": dm,
                "pairwise_vs_ngspice_47": {
                    e: pw["matrix"][e]["ngspice-47"] for e in engines
                },
            }

        expected = {
            "schema": "osb-lodo-sensitivity/1",
            "derived_from": "results/v0.3/normalization.json",
            "suite_id": ri["meta"]["suite_id"],
            "campaign_id": ri["meta"]["campaign_id"],
            "baseline_decks": decks,
            "dropped": dropped,
        }
        expected_bytes = (canonical_json(expected) + "\n").encode("utf-8")
        self.assertEqual(
            lodo_path.read_bytes(),
            expected_bytes,
            "results/v0.3/lodo_sensitivity.json does not match deterministic recomputation",
        )

    def test_public_privacy_hygiene(self) -> None:
        files = sorted(PUB_DIR.iterdir()) + [REPO_ROOT / "README.md", REPO_ROOT / "ROADMAP.md"]
        for path in files:
            if path.is_file():
                assert_clean_public_text(path.read_text(encoding="utf-8"), context=str(path.relative_to(REPO_ROOT)))


if __name__ == "__main__":
    unittest.main()
