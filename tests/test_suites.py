# SPDX-License-Identifier: Apache-2.0
"""Deterministic CI validation for osb/4 suites (sky130-large-v0.4, ihp-core-v0.4) and v0.4 adapters."""

from __future__ import annotations

import importlib.machinery
import importlib.util
import json
import re
import tempfile
import tomllib
import unittest
from pathlib import Path

from osb.aws import plan_osb4_vm_jobs
from osb.consensus import load_lineage_registry
from osb.schema import assert_clean_public_text

REPO_ROOT = Path(__file__).resolve().parent.parent
SHA40_RE = re.compile(r"^[0-9a-f]{40}$")
SHA64_RE = re.compile(r"^[0-9a-f]{64}$")


def _load_script_module(path: Path, name: str):
    loader = importlib.machinery.SourceFileLoader(name, str(path))
    spec = importlib.util.spec_from_loader(name, loader)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _parse_xdut_and_nodes(stimulus: str) -> tuple[list[str], set[str]]:
    """Extract Xdut tokens and top-level stimulus node names for strict static validation."""
    xdut_tokens: list[str] = []
    nodes: set[str] = set()
    for raw in stimulus.splitlines():
        s = raw.strip()
        if not s or s.startswith("*") or s.startswith("."):
            continue
        toks = s.split()
        inst = toks[0].lower()
        if inst == "xdut":
            xdut_tokens = toks
            nodes.update(t.lower() for t in toks[1:-1])
        elif inst[0] in ("v", "i", "r", "c", "l"):
            if len(toks) >= 3:
                nodes.add(toks[1].lower())
                nodes.add(toks[2].lower())
    return xdut_tokens, nodes


class TestOsb4Suites(unittest.TestCase):
    def _validate_suite(self, suite_dir: Path, expected_campaign_id: str) -> dict:
        manifest = json.loads((suite_dir / "manifest.json").read_text(encoding="utf-8"))
        vm_plan = json.loads((suite_dir / "vm_plan.json").read_text(encoding="utf-8"))
        reg, _ = load_lineage_registry(REPO_ROOT / "LINEAGE.toml")

        self.assertEqual(manifest["schema_version"], "osb/4")
        self.assertTrue(manifest["zero_simulator_runs"])
        self.assertTrue(manifest["zero_netlist_edits"])
        self.assertTrue((suite_dir / "STATIC_AUDIT.md").is_file())
        ledger_path = suite_dir / "candidate_ledger.jsonl"
        self.assertTrue(ledger_path.is_file())
        ledger_rows = [json.loads(ln) for ln in ledger_path.read_text(encoding="utf-8").splitlines() if ln.strip()]
        for row in ledger_rows:
            self.assertRegex(row["deck_sha256"], SHA64_RE, f"invalid ledger deck_sha256 in {suite_dir.name}: {row.get('deck_id')}")
            self.assertRegex(row["commit_sha"], SHA40_RE, f"invalid ledger commit_sha in {suite_dir.name}: {row.get('deck_id')}")
            self.assertNotIn(" ", row["spdx_license"], f"non-SPDX space in ledger spdx_license: {row['spdx_license']!r}")
        ledger_by_mid = {r["manifest_deck_id"]: r for r in ledger_rows if r.get("manifest_deck_id")}

        pdk_id = manifest["pdk_id"]
        self.assertLessEqual(len(manifest["roster"]), 7, f"{suite_dir.name} exceeds 7-seat Primary cap")
        lineage_counts: dict[str, int] = {}
        for eng in manifest["roster"]:
            self.assertIn(eng, reg["engines"], f"{eng} missing from LINEAGE.toml")
            self.assertTrue(
                reg["engines"][eng].get("model_backends", {}).get(pdk_id),
                f"{eng} lacks verified model_backend for PDK {pdk_id} in LINEAGE.toml",
            )
            lin = reg["engines"][eng]["solver_lineage"]
            lineage_counts[lin] = lineage_counts.get(lin, 0) + 1
            self.assertLessEqual(
                lineage_counts[lin], 2,
                f"{suite_dir.name} exceeds <=2 same-lineage Primary seat cap for {lin}: {lineage_counts}",
            )

        owners = []
        deck_ids = []
        for d in manifest["decks"]:
            deck_ids.append(d["deck_id"])
            owners.append(d["owner"].lower())
            self.assertRegex(d["commit_sha"], SHA40_RE)
            self.assertRegex(d["deck_sha256"], SHA64_RE)
            self.assertIn(d["deck_id"], ledger_by_mid, f"{d['deck_id']} unlinked in candidate_ledger.jsonl")
            self.assertEqual(ledger_by_mid[d["deck_id"]]["deck_sha256"], d["deck_sha256"])

            sa = d["static_audit"]
            self.assertEqual(sa["disposition"], "CORE")
            self.assertEqual(sa["dead_cap_island_count"], 0)
            self.assertEqual(sa["floating_active_gate_count"], 0)
            self.assertTrue(sa["zero_simulator_runs"])
            self.assertTrue(sa["zero_netlist_edits"])
            self.assertTrue(d["probe_nodes"])
            self.assertGreater(d["stop_s"], 0.0)
            self.assertGreater(d["tmax_s"], 0.0)
            self.assertLess(d["tmax_s"], d["stop_s"])

            # Strict Xdut port count, subckt match, and probe node existence checks
            xdut_toks, top_nodes = _parse_xdut_and_nodes(d["stimulus"])
            self.assertTrue(xdut_toks, f"{d['deck_id']} stimulus missing Xdut line")
            self.assertEqual(xdut_toks[-1], d["top_subckt"], f"{d['deck_id']} Xdut subckt mismatch")
            self.assertEqual(
                len(xdut_toks) - 2,
                len(d["ports"]),
                f"{d['deck_id']} Xdut port count ({len(xdut_toks) - 2}) != ports ({len(d['ports'])})",
            )
            for pnode in d["probe_nodes"]:
                self.assertIn(pnode.lower(), top_nodes, f"{d['deck_id']} probe {pnode!r} missing from stimulus")

        self.assertEqual(len(owners), len(set(owners)), f"duplicate orgs in {suite_dir.name}: {owners}")
        self.assertEqual(len(deck_ids), len(set(deck_ids)), f"duplicate deck_ids in {suite_dir.name}")

        recomputed_plan = plan_osb4_vm_jobs(
            campaign_id=expected_campaign_id,
            suite_id=manifest["suite_id"],
            track=manifest["track"],
            deck_ids=deck_ids,
            engines=manifest["roster"],
        )
        self.assertEqual(vm_plan, recomputed_plan, f"vm_plan.json drift in {suite_dir.name}")
        self.assertTrue(recomputed_plan["within_planned_budget"])
        self.assertTrue(recomputed_plan["within_hard_budget_worst_case"])

        for p in sorted(suite_dir.iterdir()):
            if p.is_file():
                assert_clean_public_text(p.read_text(encoding="utf-8"), context=str(p.relative_to(REPO_ROOT)))
        return manifest

    def test_sky130_large_v04_suite(self) -> None:
        m = self._validate_suite(REPO_ROOT / "suites" / "sky130-large-v0.4", "v04-sky130-large")
        self.assertEqual(m["track"], "large")
        self.assertEqual(len(m["decks"]), 2)
        for d in m["decks"]:
            self.assertGreaterEqual(d["static_audit"]["node_count"], 10000)
        for arch in m["pdk"]["archives"]:
            self.assertRegex(arch["sha256"], SHA64_RE)

        # Ensure 100% org-disjoint from archived v0.3 SKY130 Core admitted decks (via results/INDEX.json)
        idx = json.loads((REPO_ROOT / "results/INDEX.json").read_text(encoding="utf-8"))
        v03_entry = next(r for r in idx["releases"] if r["version"] == "v0.3")
        v03_orgs = {o.lower() for o in v03_entry["admitted_orgs"]}
        large_orgs = {d["owner"].lower() for d in m["decks"]}
        self.assertTrue(v03_orgs.isdisjoint(large_orgs), f"org overlap with v0.3 Core: {v03_orgs & large_orgs}")

    def test_ihp_core_v04_suite(self) -> None:
        m = self._validate_suite(REPO_ROOT / "suites" / "ihp-core-v0.4", "v04-ihp-core")
        self.assertEqual(m["track"], "core")
        self.assertEqual(len(m["decks"]), 8)
        self.assertEqual(len(m["roster"]), 4)
        self.assertRegex(m["pdk"]["commit"], SHA40_RE)
        self.assertRegex(m["pdk"]["openvaf_compiler"]["sha256"], SHA64_RE)
        self.assertEqual(len(m["pdk"]["openvaf_compiler"]["osdi_modules"]), 5)
        self.assertEqual(len(m["pdk"]["verilog_a_sources"]), 5)

        # Verify ihp-central-bias-rc-pex drives NMOS mirror from avdd (positive polarity regression test)
        cb = next(d for d in m["decks"] if d["deck_id"] == "ihp-central-bias-rc-pex")
        self.assertIn("Iin avdd ib_in PWL(", cb["stimulus"])
        self.assertIn("Ria avdd ib_ia 20k", cb["stimulus"])
        self.assertIn("Rbuf avdd ib_buf 20k", cb["stimulus"])

        # Ensure all 4 roster engines belong to 4 distinct independent solver lineages
        reg, _ = load_lineage_registry(REPO_ROOT / "LINEAGE.toml")
        lineages = {reg["engines"][e]["solver_lineage"] for e in m["roster"]}
        self.assertEqual(len(lineages), 4)

    def test_ihp_large_v05_suite(self) -> None:
        m = self._validate_suite(REPO_ROOT / "suites" / "ihp-large-v0.5", "v05-ihp-large")
        self.assertEqual(m["track"], "large")
        self.assertEqual(len(m["decks"]), 2)
        for d in m["decks"]:
            self.assertGreaterEqual(d["static_audit"]["node_count"], 10000)
            self.assertEqual(d["static_audit"]["negative_cap_count"], 0)
        self.assertRegex(m["pdk"]["commit"], SHA40_RE)
        self.assertRegex(m["pdk"]["openvaf_compiler"]["sha256"], SHA64_RE)
        reg, _ = load_lineage_registry(REPO_ROOT / "LINEAGE.toml")
        # 5 engines across 4 distinct lineages (ngspice-47 + ngspice-aug share ucb-spice3-c <= 2 cap)
        lineages = [reg["engines"][e]["solver_lineage"] for e in m["roster"]]
        self.assertEqual(len(set(lineages)), 4)
        self.assertLessEqual(lineages.count("ucb-spice3-c"), 2)

    def test_sky130_large_v05_suite(self) -> None:
        m = self._validate_suite(REPO_ROOT / "suites" / "sky130-large-v0.5", "v05-sky130-large")
        self.assertEqual(m["track"], "large")
        self.assertEqual(len(m["decks"]), 2)
        for d in m["decks"]:
            self.assertGreaterEqual(d["static_audit"]["node_count"], 10000)
            self.assertEqual(d["static_audit"]["negative_cap_count"], 0)
        # Org-disjoint from sky130-large-v0.4
        v04 = json.loads((REPO_ROOT / "suites/sky130-large-v0.4/manifest.json").read_text(encoding="utf-8"))
        v04_orgs = {d["owner"].lower() for d in v04["decks"]}
        v05_orgs = {d["owner"].lower() for d in m["decks"]}
        self.assertTrue(v04_orgs.isdisjoint(v05_orgs), f"org overlap with v0.4 Large: {v04_orgs & v05_orgs}")


class TestOsb4Adapters(unittest.TestCase):
    def test_all_9_adapters_have_reference_profile_and_reltol_3e5(self) -> None:
        engines = ["ngspice-47", "ngspice-aug", "sumac", "ohmic", "neospice", "xyce", "sansho", "zams", "electronsim"]
        for eng in engines:
            cfg = tomllib.loads((REPO_ROOT / "simulators" / eng / "adapter.toml").read_text(encoding="utf-8"))
            self.assertIn("reference", cfg["profiles"], f"{eng} missing [profiles.reference]")
            self.assertIn("reltol-3e-5", cfg["profiles"]["reference"]["flags"])
            mod = _load_script_module(REPO_ROOT / "simulators" / eng / "run", f"adapter_{eng.replace('-', '_')}")
            self.assertIn("reltol-3e-5", mod.ALLOWED_SETTINGS, f"{eng}/run missing reltol-3e-5")

    def test_zams_and_ngspice_multi_osdi_expansion(self) -> None:
        cfg = tomllib.loads((REPO_ROOT / "simulators/zams/adapter.toml").read_text(encoding="utf-8"))
        self.assertEqual(cfg["pinned_tag"], "v0.84.0")
        self.assertEqual(cfg["pinned_commit"], "3b1ac039d6788c33293f99a156924a9328b50529")
        zmod = _load_script_module(REPO_ROOT / "simulators/zams/run", "adapter_zams_v04")
        self.assertEqual(zmod._expand_osdi_args([]), [zmod.DEFAULT_OSDI])
        self.assertEqual(
            zmod._expand_osdi_args(["/osdi/psp103.osdi,/osdi/r3_cmc.osdi", "/osdi/vbic_1p3.osdi"]),
            ["/osdi/psp103.osdi", "/osdi/r3_cmc.osdi", "/osdi/vbic_1p3.osdi"],
        )
        nmod = _load_script_module(REPO_ROOT / "simulators/ngspice-47/run", "adapter_ng_v04")
        self.assertEqual(
            nmod._expand_osdi_args(["/osdi/psp103.osdi,/osdi/r3_cmc.osdi", "/osdi/mosvar.osdi"]),
            ["/osdi/psp103.osdi", "/osdi/r3_cmc.osdi", "/osdi/mosvar.osdi"],
        )

    def test_ohmic_and_neospice_relative_includes_and_hdl(self) -> None:
        omod = _load_script_module(REPO_ROOT / "simulators/ohmic/run", "adapter_ohmic_v04")
        nmod = _load_script_module(REPO_ROOT / "simulators/neospice/run", "adapter_neo_v04")
        with tempfile.TemporaryDirectory() as tmp:
            tdir = Path(tmp)
            deck = (
                "* test deck\n"
                '.include "sub/dut.spice"\n'
                ".lib my_sec\n"
                ".lib rel/models.lib tt\n"
                "V1 a 0 1.2\n"
                ".tran 1n 10n\n"
                ".end\n"
            )
            out_oh = omod.inject_spice_options(
                deck, "reltol-3e-5", hdl_paths=["/pdk/psp103.va", "/pdk/r3_cmc.va"], base_dir=tdir
            )
            lines = out_oh.splitlines()
            self.assertEqual(lines[0], "* test deck")
            self.assertEqual(lines[1], '.hdl "/pdk/psp103.va"')
            self.assertEqual(lines[2], '.hdl "/pdk/r3_cmc.va"')
            self.assertIn(f'.include "{(tdir / "sub/dut.spice").resolve()}"', out_oh)
            self.assertIn(".lib my_sec", out_oh)
            self.assertIn(f'.lib "{(tdir / "rel/models.lib").resolve()}" tt', out_oh)
            self.assertIn(".options reltol=3e-5", lines)

            out_neo = nmod.inject_spice_options(deck, "reltol-3e-5", base_dir=tdir)
            self.assertIn(f'.include "{(tdir / "sub/dut.spice").resolve()}"', out_neo)
            self.assertIn(".lib my_sec", out_neo)
            self.assertIn(".option reltol=3e-5", out_neo)

    def test_xyce_lexical_dollar_comment_kpex_continuations_and_includes(self) -> None:
        mod = _load_script_module(REPO_ROOT / "simulators/xyce/run", "adapter_xyce_v04")
        with tempfile.TemporaryDirectory() as tmp:
            tdir = Path(tmp)
            inc_file = tdir / "dut.spice"
            inc_file.write_text(
                "R0 n1 0 1k $ line-0 active device comment\n"
                "C1 n1 0 1f $ **FLOATING\n"
                "X2 $|sig $/bus 0 sub2\n",
                encoding="utf-8",
            )
            sample = (
                "* title $ keep title\n"
                '.include "dut.spice"\n'
                "C1 n1 0 1f $ **FLOATING\n"
                "X2 $|sig $/bus a\\$b 0 sub1\n"
                'V1 n1 0 1.0 ; already semicolon $ inside\n'
                '.param msg="keep $ inside quotes"\n'
                '+ extra="also $ kept" $ trailing comment\n'
                ".tran 1n 10n\n"
                ".end\n"
            )
            staging = tdir / "stage"
            out = mod.adapt_deck_for_xyce(
                sample, raw_path="/work/out.raw", reltol="3e-5", base_dir=tdir, include_staging_dir=staging
            )
            self.assertIn("C1 n1 0 1f ; **FLOATING", out)
            self.assertIn("X2 $|sig $/bus a\\$b 0 sub1", out)
            self.assertIn('msg="keep $ inside quotes" extra="also $ kept"', out)
            self.assertNotIn("trailing comment", out)
            self.assertIn(".options timeint reltol=3e-5", out)
            # Included design file was normalized in staging and rewritten
            staged_files = list(staging.glob("inc_*_dut.spice"))
            self.assertEqual(len(staged_files), 1)
            inc_norm = staged_files[0].read_text(encoding="utf-8")
            self.assertIn("R0 n1 0 1k ; line-0 active device comment", inc_norm)
            self.assertIn("C1 n1 0 1f ; **FLOATING", inc_norm)
            self.assertIn("X2 $|sig $/bus 0 sub2", inc_norm)


if __name__ == "__main__":
    unittest.main()
