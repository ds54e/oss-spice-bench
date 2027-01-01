# SPDX-License-Identifier: Apache-2.0
"""Unit tests & tamper probes for osb/4 deterministic replay verifier (osb/v04_replay.py)."""
from __future__ import annotations

import json
from pathlib import Path
import tempfile
import unittest

from osb.consensus import load_lineage_registry
from osb.v04_replay import replay_osb4_campaign, replay_osb4_from_files

REPO_ROOT = Path(__file__).resolve().parents[1]
LINEAGE_PATH = REPO_ROOT / "LINEAGE.toml"


class TestOsb4Replay(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.reg, cls.reg_sha = load_lineage_registry(LINEAGE_PATH)

    def _sample_inputs(self) -> dict:
        return {
            "schema_version": "osb/4",
            "suite_id": "sky130-replay-test-v0.4",
            "lineage_registry_sha256": self.reg_sha,
            "roster": ["ngspice-47", "xyce", "ohmic", "sumac", "zams"],
            "default_same_as_recommended": {"ohmic": True},
            "static_audit_records": [
                {
                    "deck_id": "clean-deck",
                    "pdk": "sky130",
                    "disposition": "CORE",
                    "zero_simulator_runs": True,
                    "zero_netlist_edits": True,
                    "node_count": 1200,
                    "dead_cap_island_count": 0,
                    "floating_active_gate_count": 0,
                    "deck_sha256": "a" * 64,
                },
                {
                    "deck_id": "bad-island-deck",
                    "pdk": "sky130",
                    "disposition": "QUARANTINE_DEAD_CAP_ISLAND",
                    "zero_simulator_runs": True,
                    "zero_netlist_edits": True,
                    "node_count": 5000,
                    "dead_cap_island_count": 4,
                    "floating_active_gate_count": 0,
                    "deck_sha256": "b" * 64,
                },
            ],
            "decks": [
                {
                    "deck_id": "clean-deck",
                    "pdk": "sky130",
                    "calib_blocks": [{"before": 1.00, "after": 1.01}],
                    "ref_runs": {
                        "ngspice-47": {"ref_status": "OK", "ref_wall_s": 20.0},
                        "xyce": {"ref_status": "OK", "ref_wall_s": 30.0},
                        "ohmic": {"ref_status": "OK", "ref_wall_s": 10.0},
                        "sumac": {"ref_status": "OK", "ref_wall_s": 8.0},
                        "zams": {"ref_status": "DC_FAIL", "ref_wall_s": 1.0},
                    },
                    "pairwise_q": {
                        "ngspice-47|xyce": 0.03,
                        "ngspice-47|ohmic": 0.02,
                        "ngspice-47|sumac": 0.04,
                        "xyce|ohmic": 0.04,
                        "xyce|sumac": 0.05,
                        "ohmic|sumac": 0.02,
                    },
                    "phase_c_runs": {
                        "ngspice-47": {"status": "OK", "wall_s": 20.0, "max_q_vs_consensus": 0.05},
                        "xyce": {"status": "OK", "wall_s": 30.0, "max_q_vs_consensus": 0.10},
                        "ohmic": {"status": "OK", "wall_s": 10.0, "max_q_vs_consensus": 0.04},
                        "sumac": {"status": "OK", "wall_s": 8.0, "max_q_vs_consensus": 0.06},
                        "zams": {"status": "DC_FAIL", "wall_s": 1.0},
                    },
                    "default_runs": {
                        "ngspice-47": {"status": "OK", "wall_s": 22.0, "max_q_vs_consensus": 0.06},
                        "xyce": {"status": "OK", "wall_s": 31.0, "max_q_vs_consensus": 0.12},
                        "ohmic": {"deduplicated": True},
                        "sumac": {"status": "OK", "wall_s": 9.0, "max_q_vs_consensus": 0.08},
                        "zams": {"status": "DC_FAIL", "wall_s": 1.0},
                    },
                }
            ],
        }

    def test_byte_identical_replay_and_all_tamper_probes(self) -> None:
        inputs = self._sample_inputs()
        res = replay_osb4_campaign(inputs, lineage_path=LINEAGE_PATH)
        with tempfile.TemporaryDirectory() as td:
            pdir = Path(td)
            inp_p = pdir / "replay_inputs.json"
            inp_p.write_text(json.dumps(inputs, indent=2), encoding="utf-8")
            (pdir / "SUMMARY.md").write_bytes(res["summary_md"].encode("utf-8"))
            (pdir / "STATIC_AUDIT.md").write_bytes(res["static_audit_md"].encode("utf-8"))
            (pdir / "consensus_report.json").write_bytes(res["report_json"].encode("utf-8"))

            verified = replay_osb4_from_files(inp_p, lineage_path=LINEAGE_PATH, published_dir=pdir)
            self.assertEqual(verified["report_sha256"], res["report_sha256"])

            # Probe 1: LF -> CRLF tamper in SUMMARY.md MUST FAIL (raw-bytes check!)
            (pdir / "SUMMARY.md").write_bytes(res["summary_md"].replace("\n", "\r\n").encode("utf-8"))
            with self.assertRaisesRegex(ValueError, "SUMMARY.md byte-identity"):
                replay_osb4_from_files(inp_p, lineage_path=LINEAGE_PATH, published_dir=pdir)
            (pdir / "SUMMARY.md").write_bytes(res["summary_md"].encode("utf-8"))

            # Probe 2: Omitting static_audit_records MUST FAIL!
            no_sa = self._sample_inputs()
            del no_sa["static_audit_records"]
            with self.assertRaisesRegex(ValueError, "static_audit_records"):
                replay_osb4_campaign(no_sa, lineage_path=LINEAGE_PATH)

            # Probe 3: Frozen v0.3 suite_id MUST BE REFUSED!
            bad_suite = self._sample_inputs()
            bad_suite["suite_id"] = "sky130-core-v0.3"
            with self.assertRaisesRegex(ValueError, "forbidden"):
                replay_osb4_campaign(bad_suite, lineage_path=LINEAGE_PATH)

            # Probe 4: Forged host_unstable=False when calib_blocks drifted >5% MUST FAIL!
            bad_cal = self._sample_inputs()
            bad_cal["decks"][0]["calib_blocks"] = [{"before": 1.00, "after": 1.15}]
            bad_cal["decks"][0]["host_unstable"] = False
            with self.assertRaisesRegex(ValueError, "host_unstable flag"):
                replay_osb4_campaign(bad_cal, lineage_path=LINEAGE_PATH)

            # Probe 5: Quarantined deck sneaks into scored decks -> MUST FAIL!
            sneak = self._sample_inputs()
            sneak_deck = dict(sneak["decks"][0])
            sneak_deck["deck_id"] = "bad-island-deck"
            sneak["decks"].append(sneak_deck)
            with self.assertRaisesRegex(ValueError, "quarantined/rejected deck"):
                replay_osb4_campaign(sneak, lineage_path=LINEAGE_PATH)

            # Probe 6: Recomputed DEFAULT verdicts reject disqualified engine even if default_runs claims OK!
            disq_def = self._sample_inputs()
            disq_def["decks"][0]["ref_runs"]["ngspice-47"]["gate_status"] = "CANARY_DISQUALIFIED"
            del disq_def["decks"][0]["pairwise_q"]["ngspice-47|xyce"]
            del disq_def["decks"][0]["pairwise_q"]["ngspice-47|ohmic"]
            del disq_def["decks"][0]["pairwise_q"]["ngspice-47|sumac"]
            re_disq = replay_osb4_campaign(disq_def, lineage_path=LINEAGE_PATH)
            rep_obj = json.loads(re_disq["report_json"])
            self.assertEqual(rep_obj["decks"][0]["default_rows"]["ngspice-47"]["verdict"], "CANARY_DISQUALIFIED")

            # Probe 7: Empty calib_blocks MUST fail closed (cannot masquerade as STABLE)!
            empty_cal = self._sample_inputs()
            empty_cal["decks"][0]["calib_blocks"] = []
            with self.assertRaisesRegex(ValueError, "calib_blocks"):
                replay_osb4_campaign(empty_cal, lineage_path=LINEAGE_PATH)

            # Probe 8: Unauthorized deduplicated=True MUST fail closed!
            bad_dedup = self._sample_inputs()
            bad_dedup["decks"][0]["default_runs"]["sumac"] = {"deduplicated": True}
            with self.assertRaisesRegex(ValueError, "default_same_as_recommended"):
                replay_osb4_campaign(bad_dedup, lineage_path=LINEAGE_PATH)


if __name__ == "__main__":
    unittest.main()
