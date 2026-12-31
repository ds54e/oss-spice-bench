"""Comprehensive end-to-end integration tests for v02_runner.py & bench.py --protocol v0.2.

Covers all 3-party code review approval gates:
- Full JSON Schema validation of EVERY emitted row against result.schema.json
- Single 8-vCPU main track + serial engine (supports_threads=(1,)) support
- Per-(engine, slot) High-Z Charge-Hold Canary + Step-0 + signed DC central-FD dI/dV resistor oracle
- Transient & persistent INFRA_INVALID injection (retry once, then V02InfraError; NEVER disqualifies/quarantines!)
- Interrupt (V02Deadline) -> Resume (resume=True) -> complete.done & Page-1/Page-2 report.md
- UNSEEN independent Gate + KNOWN failed-deck non-resurrection + COVERAGE_ONLY UNSEEN/GATE_ONLY runs
- CLI bench.py --protocol v0.2 & --ngspice-only-preflight precedence
"""
# SPDX-License-Identifier: Apache-2.0
import io
import json
from pathlib import Path
import re
import tempfile
import unittest
from unittest.mock import patch

import bench
import fetch
import host_runner as hr
from test_fetch import fixture
import v02_runner as v2r
import verify_v02 as v2

ROOT = Path(__file__).resolve().parent.parent


def _match_subschema(row, sub):
    for k, cond in (sub.get("properties") or {}).items():
        if k not in row:
            return False
        v = row[k]
        if "const" in cond and v != cond["const"]:
            return False
        if "enum" in cond and v not in cond["enum"]:
            return False
        if "not" in cond and "const" in cond["not"] and v == cond["not"]["const"]:
            return False
        if "minimum" in cond and not (isinstance(v, (int, float)) and v >= cond["minimum"]):
            return False
    return True


def _validate_row_against_schema(row, schema):
    """Strict validator covering required, additionalProperties=false, enums, patterns, and ALL allOf if/then rules."""
    try:
        import jsonschema  # type: ignore
        jsonschema.validate(instance=row, schema=schema)
    except ImportError:
        pass
    props = schema["properties"]
    missing = set(schema["required"]) - set(row.keys())
    if missing:
        raise AssertionError(f"missing required schema keys: {sorted(missing)}")
    if schema.get("additionalProperties") is False:
        extra = set(row.keys()) - set(props.keys())
        if extra:
            raise AssertionError(f"unexpected additionalProperties keys: {sorted(extra)}")
    for k, val in row.items():
        spec = props[k]
        if "enum" in spec and val not in spec["enum"]:
            raise AssertionError(f"{k}={val!r} not in enum {spec['enum']}")
        if "pattern" in spec and isinstance(val, str) and not re.fullmatch(spec["pattern"], val):
            raise AssertionError(f"{k}={val!r} fails pattern {spec['pattern']}")
    for branch in schema.get("allOf", []):
        if "if" in branch and _match_subschema(row, branch["if"]):
            then = branch.get("then") or {}
            for req_k in then.get("required", []):
                if req_k not in row:
                    raise AssertionError(f"allOf required key {req_k!r} missing")
            for tk, tspec in (then.get("properties") or {}).items():
                if tk not in row:
                    continue
                tv = row[tk]
                if "const" in tspec and tv != tspec["const"]:
                    raise AssertionError(f"allOf {tk}={tv!r} != {tspec['const']!r}")
                if "enum" in tspec and tv not in tspec["enum"]:
                    raise AssertionError(f"allOf {tk}={tv!r} not in {tspec['enum']}")
                if tspec.get("type") == "string":
                    if not isinstance(tv, str):
                        raise AssertionError(f"allOf {tk}={tv!r} is not string")
                    if "pattern" in tspec and not re.fullmatch(tspec["pattern"], tv):
                        raise AssertionError(f"allOf {tk}={tv!r} fails pattern {tspec['pattern']}")
                    if "minLength" in tspec and len(tv) < tspec["minLength"]:
                        raise AssertionError(f"allOf {tk}={tv!r} shorter than minLength")
                if tspec.get("type") == "number":
                    if not isinstance(tv, (int, float)) or isinstance(tv, bool):
                        raise AssertionError(f"allOf {tk}={tv!r} is not number")
                    if "exclusiveMinimum" in tspec and not (tv > tspec["exclusiveMinimum"]):
                        raise AssertionError(f"allOf {tk}={tv!r} <= {tspec['exclusiveMinimum']}")


def _sine_plot(offset=0.0, stop=1.0):
    t = [stop * i / 100.0 for i in range(101)]
    return {
        "time": t,
        "v(x)": [0.9 + offset + 0.5 * (i / 100.0) for i in range(101)],
        "i(vdd)": [-1e-3 for _ in range(101)],
    }


def _step0_plot(deck_text, *, buggy_ng_res_ac=False):
    if "High-Z Charge-Hold Canary" in deck_text:
        return {"time": [0.0, 1e-3], "v(hold)": [1.8, 1.799]}
    if ".dc " in deck_text:
        grid = [i * 0.18 for i in range(11)] * 11
        return {"v-sweep": grid, "i(vd)": [-1e-4 * (i + 1) for i in range(121)]}
    if ".op\n" in deck_text:
        # Linear G = 1.803e-4 S -> I(V) = -1.803e-4 * V
        m_v = re.search(r"Vx p 0 ([0-9.]+)", deck_text)
        vb = float(m_v.group(1)) if m_v else 1.0
        return {"i(vx)": [-1.803e-4 * vb]}
    hz = 1e6 if "1meg" in deck_text.lower() else 1e3
    if "i(vg)" in deck_text:
        return {"frequency": [hz], "i(vg)": [-1e-4 - 1e-5j]}
    if buggy_ng_res_ac and "res_high_po_0p35" in deck_text:
        # Reproduce real ngspice-47 +55% .ac bug!
        return {"frequency": [hz], "i(vx)": [-2.795e-4 - 0.0j]}
    if "res_high_po" in deck_text:
        return {"frequency": [hz], "i(vx)": [-1.803e-4 - 0.0j]}
    return {"frequency": [hz], "i(vx)": [-1e-4 - 1e-5j]}


class V02RunnerIntegrationTests(unittest.TestCase):
    def _make_manifest(self, root):
        m = fixture()
        m["schema_version"] = "oss-spice-bench.manifest/2"
        m["manifest_tag"] = "manifest-freeze-v0.2"
        m["accuracy_gates"] = dict(v2.ACCURACY_GATES_V02)
        osdi_cfg = json.loads((ROOT / "manifest_v02.json").read_bytes())["simulators"]["zams"]["osdi"]
        zdf = (ROOT / "simulators/zams/Dockerfile").read_text()
        m_rev = re.search(r"(?:rev=|ZAMS_COMMIT=)([0-9a-f]{40})", zdf)
        if m_rev and m_rev.group(1) != osdi_cfg["commit"]:
            old_rev = osdi_cfg["commit"]
            osdi_cfg["commit"] = m_rev.group(1)
            for inp in osdi_cfg["inputs"]:
                inp["url"] = inp["url"].replace(old_rev, m_rev.group(1))
        m["simulators"]["zams"]["osdi"] = osdi_cfg
        for i, d in enumerate(m["cohorts"]["cohort_b_unseen"]):
            d["id"] = f"v02-unseen-{i}"
            d["repository"] = f"https://github.com/v02org{i}/unseen-repo-{i}"
            d["commit"] = f"{i:040x}"
            d["source"] = f"pex/u{i}.spice"
            d["url"] = f"https://raw.githubusercontent.com/v02org{i}/unseen-repo-{i}/{i:040x}/pex/u{i}.spice"
            d["sha256"] = f"{i + 1:064x}"
            d["extra_includes"] = []
        for d in m["cohorts"]["cohort_a_known"] + m["cohorts"]["cohort_b_unseen"]:
            d["domain"] = "analog"
            d["supply_sources"] = ["i(vdd)"]
            d["recipe"]["analysis"] = "sim"
            d["recipe"]["stop_s"] = 1.0
            d["recipe"]["tmax_s"] = 0.01
            d["recipe"]["uic"] = False
            d["recipe"]["score"] = {"vectors": ["v(x)"]}
            (root / (d["id"] + ".sp")).write_text("* dummy device\n")
        (root / "Dockerfile").write_text("FROM scratch\n")
        return m

    def test_v02_full_pipeline_schema_fd_oracle_per_slot_canary_and_noisy_retry(self):
        schema = json.loads((ROOT / "result.schema.json").read_text())
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "in"
            out = Path(tmp) / "out"
            root.mkdir()
            out.mkdir()
            m = self._make_manifest(root)
            known_ids = [d["id"] for d in m["cohorts"]["cohort_a_known"]]
            unseen_ids = [d["id"] for d in m["cohorts"]["cohort_b_unseen"]]
            gate_deck = known_ids[-1]
            disputed_deck = unseen_ids[-1]
            # Put res_high_po_0p35 into known_ids[0] to prove signed DC FD oracle passes healthy engines!
            (root / (known_ids[0] + ".sp")).write_text("Xr1 a 0 0 sky130_fd_pr__res_high_po_0p35 w=0.35 l=10\n")

            specs = {
                eng: hr.AdapterSpec(
                    engine_id=eng, adapter_version="v0.2", license_engine="Apache-2.0",
                    model_backend="test",
                    supports_threads=(1,) if eng == "sumac" else (1, 4, 8),
                    supports_pdks=("sky130A",), directory=root,
                    image_ref=f"osb-{eng}:test", image_digest="sha256:test",
                )
                for eng in ("ngspice-47", "xyce", "ohmic", "zams", "sumac")
            }

            noisy_counter = {"zams": 0}
            flaky_seen = {"ohmic": False}
            infra_once = {"xyce": False}

            def fake_run(spec, deck_path, *, threads=8, setting="default", timeout_s=600, **kw):
                expected_t = 1 if spec.engine_id == "sumac" else 8
                self.assertEqual(threads, expected_t)
                txt = Path(deck_path).read_text()
                title = txt.splitlines()[0].strip()

                # Inject 1 transient INFRA_INVALID on xyce Stage-1 -> must retry transparently (NOT disqualify!)
                if spec.engine_id == "xyce" and title == known_ids[0] and ".options method=" not in txt and not infra_once["xyce"]:
                    infra_once["xyce"] = True
                    return {"status": "INFRA_INVALID", "reason": "podman 125", "wall_s": None, "exit_code": 125, "timed_out": False, "steal_pct": 0.0}, None

                # Per-slot High-Z Canary: zams 'vx' passes, but 'badslot' fails -> only badslot quarantined!
                if "High-Z Charge-Hold Canary" in txt:
                    if spec.engine_id == "zams" and setting == "badslot":
                        return {"status": None, "reason": None, "wall_s": 0.1, "exit_code": 0, "timed_out": False, "steal_pct": 0.0}, {"time": [0.0, 1e-3], "v(hold)": [1.8, 0.66]}
                    return {"status": None, "reason": None, "wall_s": 0.1, "exit_code": 0, "timed_out": False, "steal_pct": 0.0}, _step0_plot(txt)

                # Step-0 parity benches: ngspice-47 has +55% .ac bug on res_high_po_0p35, others return true -1.803e-4!
                if title.startswith("parity") or ".dc " in txt or ".op\n" in txt or ".ac " in txt:
                    return {"status": None, "reason": None, "wall_s": 0.1, "exit_code": 0, "timed_out": False, "steal_pct": 0.0}, _step0_plot(
                        txt, buggy_ng_res_ac=(spec.engine_id == "ngspice-47")
                    )

                # Reference cross-check: disputed_deck rejected by BOTH xyce & ohmic
                if title == disputed_deck and ".options method=" in txt:
                    off = 0.05 if spec.engine_id in ("xyce", "ohmic") else 0.0
                    return {"status": None, "reason": None, "wall_s": 5.0, "exit_code": 0, "timed_out": False, "steal_pct": 0.0}, _sine_plot(offset=off)

                wall = 703.0 if (spec.engine_id == "ngspice-47" and title == gate_deck) else 50.0
                if spec.engine_id == "zams":
                    wall = 20.0 if setting == "vx" else 35.0
                    if title == known_ids[0] and setting == "vx":
                        noisy_counter["zams"] += 1
                        if noisy_counter["zams"] == 6:
                            wall = 25.0  # >8% spread on attempt 1
                elif spec.engine_id == "ohmic":
                    if title == known_ids[0] and setting == "default" and ".options method=" not in txt and not flaky_seen["ohmic"]:
                        flaky_seen["ohmic"] = True
                        return {"status": "CRASH", "reason": "segfault", "wall_s": 2.0, "exit_code": 139, "timed_out": False, "steal_pct": 0.0}, None
                    wall = 40.0
                elif spec.engine_id == "sumac":
                    # Only passes 1 KNOWN deck -> COVERAGE_ONLY, must still run UNSEEN & GATE_ONLY gates!
                    if title == known_ids[1]:
                        return {"status": "WRONG", "reason": "bad waveform", "wall_s": 10.0, "exit_code": 0, "timed_out": False, "steal_pct": 0.0}, _sine_plot(offset=0.5)
                    wall = 45.0
                elif spec.engine_id == "xyce":
                    wall = 30.0

                return {
                    "status": None, "reason": None, "wall_s": wall, "outer_wall_s": wall + 0.1,
                    "cpu_s": wall * 4.0, "effective_cores": 4.0, "peak_rss_bytes": 100 * 1024 * 1024,
                    "steal_pct": 0.0, "exit_code": 0, "timed_out": False,
                }, _sine_plot(offset=0.0)

            probe = {"pointer_chase_ns": 10.0, "l3_chase_ns": 10.0, "dram_chase_ns": 80.0, "stream_triad_gbs": 47.0, "quick": False}
            wrapper = Path(tmp) / "osb-exec"
            wrapper.write_bytes(b"ELF")
            runner = v2r.V02Runner(
                m, inputs_dir=root, output_dir=out, run_id="v02-full", instance_id="i-test",
                boot_id="boot-test", deadline_epoch=None, budget_s=200000,
                exec_wrapper_path=wrapper, verify_inputs=False, specs=specs,
                slots_by_engine={
                    "ngspice-47": ["klu-1e-4"],
                    "zams": ["default", "vx", "badslot"],
                    "xyce": ["default-np1"],
                    "ohmic": ["default", "reltol-1e-4"],
                    "sumac": ["default"],
                },
                slot_metadata={("zams", "vx"): {"tmax_relax_factor": 4.0}},
                enforce_swap_zero=False,
                calibrate_fn=lambda: dict(probe),
                run_container_fn=fake_run,
            )
            rows = runner.run()

            # 1. EVERY SINGLE emitted row MUST validate strictly against result.schema.json!
            self.assertGreater(len(rows), 40)
            for r in rows:
                _validate_row_against_schema(r, schema)

            # 2. Per-slot High-Z Canary quarantined ONLY ('zams', 'badslot'), NOT ('zams', 'vx')!
            self.assertIn(("zams", "badslot"), runner.engine_highz_failed)
            self.assertNotIn(("zams", "vx"), runner.engine_highz_failed)

            # 3. Signed DC FD oracle cleared xyce/ohmic/zams on res_high_po_0p35 despite ngspice +55% .ac bug!
            self.assertNotIn(("xyce", "default-np1", known_ids[0]), runner.step0_quarantined)
            self.assertEqual(runner.selections["xyce"]["status"], "QUALIFIED")

            # 4. 8B decoupled p_max < 2: 'sumac' stays unqualified (default fallback) yet STILL runs
            # paired ABBA on passing Timed Core UNSEEN decks AND runs GATE_ONLY coverage!
            self.assertFalse(runner.selections["sumac"]["qualified"])
            self.assertTrue(any(
                r["engine_id"] == "sumac" and r["cohort"] == "UNSEEN" and r["stage"] == 2 and r["repeat"] > 0
                for r in rows
            ))
            self.assertTrue(any(r["engine_id"] == "sumac" and r["role"] == "gate_only" for r in rows))

            # 5. complete.done and report.md exist & render Page-1 scoreboard + Page-2 Mx TMAX diagnostic!
            self.assertTrue((runner.out / "complete.done").is_file())
            rep_md = (runner.out / "report.md").read_text()
            self.assertIn("Best on 8-vCPU `c8a.2xlarge`", rep_md)
            self.assertIn("Unranked M× TMAX Anchor Diagnostic", rep_md)

    def test_persistent_infra_invalid_aborts_and_resume_finishes_cleanly(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "in"
            out = Path(tmp) / "out"
            root.mkdir()
            out.mkdir()
            m = self._make_manifest(root)
            wrapper = Path(tmp) / "osb-exec"
            wrapper.write_bytes(b"ELF")
            specs = {
                eng: hr.AdapterSpec(
                    engine_id=eng, adapter_version="v0.2", license_engine="Apache-2.0",
                    model_backend="test", supports_threads=(8,), supports_pdks=("sky130A",),
                    directory=root, image_ref=f"osb-{eng}:test", image_digest="sha256:test",
                )
                for eng in ("ngspice-47", "zams")
            }

            # Persistent INFRA_INVALID raises V02InfraError (NEVER quarantines engine!)
            def always_infra(spec, deck_path, **kw):
                return {"status": "INFRA_INVALID", "reason": "daemon down", "wall_s": None, "exit_code": 125, "timed_out": False, "steal_pct": 0.0}, None

            r_bad = v2r.V02Runner(
                m, inputs_dir=root, output_dir=out, run_id="infra-fail", instance_id="i1", boot_id="b1",
                exec_wrapper_path=wrapper, verify_inputs=False, enforce_swap_zero=False,
                specs=specs, slots_by_engine={"ngspice-47": ["klu-1e-4"], "zams": ["default"]},
                run_container_fn=always_infra,
            )
            with self.assertRaises(v2r.V02InfraError):
                r_bad.run()

            # Interrupt after Stage-1 (tight budget) -> NO complete.done -> resume=True completes without redoing Stage-1!
            s1_count = {"zams": 0}
            def good_run(spec, deck_path, *, setting="default", **kw):
                txt = Path(deck_path).read_text()
                title = txt.splitlines()[0].strip()
                if "High-Z Charge-Hold Canary" in txt or title.startswith("parity") or ".dc " in txt or ".op\n" in txt or ".ac " in txt:
                    return {"status": None, "reason": None, "wall_s": 0.1, "exit_code": 0, "timed_out": False, "steal_pct": 0.0}, _step0_plot(txt)
                if spec.engine_id == "zams":
                    s1_count["zams"] += 1
                return {"status": None, "reason": None, "wall_s": 25.0, "outer_wall_s": 25.1, "cpu_s": 100.0, "effective_cores": 4.0, "peak_rss_bytes": 50 * 1024 * 1024, "steal_pct": 0.0, "exit_code": 0, "timed_out": False}, _sine_plot()

            # First run: interrupt right at Stage-2 via guard patch
            r1 = v2r.V02Runner(
                m, inputs_dir=root, output_dir=out, run_id="res-run", instance_id="i1", boot_id="b1",
                exec_wrapper_path=wrapper, verify_inputs=False, enforce_swap_zero=False,
                specs=specs, slots_by_engine={"ngspice-47": ["klu-1e-4"], "zams": ["default"]},
                run_container_fn=good_run,
            )
            with patch.object(r1, "run_paired_stage2", side_effect=v2r.V02Deadline("budget")):
                with self.assertRaises(v2r.V02Deadline):
                    r1.run()
            self.assertFalse((r1.out / "complete.done").exists())
            count_after_r1 = s1_count["zams"]

            # Resume run: Stage-1 selections already frozen in v02_state.json -> completes Stage-2 & writes complete.done!
            r2 = v2r.V02Runner(
                m, inputs_dir=root, output_dir=out, run_id="res-run", instance_id="i1", boot_id="b1",
                exec_wrapper_path=wrapper, verify_inputs=False, enforce_swap_zero=False,
                resume=True, specs=specs, slots_by_engine={"ngspice-47": ["klu-1e-4"], "zams": ["default"]},
                run_container_fn=good_run,
            )
            r2.run()
            self.assertTrue((r2.out / "complete.done").is_file())
            self.assertEqual(r2.selections["zams"]["setting"], "default")
            self.assertGreater(s1_count["zams"], count_after_r1)

    def test_cli_protocol_v02_preflight_precedence_and_manifest_v02(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp)
            m = self._make_manifest(p)
            # v0.2 manifest validates strictly under protocol="v0.2" & protocol="auto"
            self.assertEqual(fetch.validate_manifest(m, protocol="v0.2"), "FROZEN_READY")
            self.assertEqual(fetch.validate_manifest(m, protocol="auto"), "FROZEN_READY")
            # Rejects v0.1 published deck reused in v0.2 UNSEEN by ID, SHA-256, OR repo (even if renamed)!
            m_bad_unseen = json.loads(json.dumps(m))
            m_bad_unseen["cohorts"]["cohort_b_unseen"][0]["id"] = "openram-1k-sram"
            with self.assertRaisesRegex(ValueError, "v0.1 published"):
                fetch.validate_manifest(m_bad_unseen, protocol="v0.2")
            m_bad_sha = json.loads(json.dumps(m))
            m_bad_sha["cohorts"]["cohort_b_unseen"][0]["sha256"] = next(iter(fetch.V01_PUBLISHED_DECK_SHAS))
            with self.assertRaisesRegex(ValueError, "SHA-256"):
                fetch.validate_manifest(m_bad_sha, protocol="v0.2")
            m_bad_repo = json.loads(json.dumps(m))
            u0 = m_bad_repo["cohorts"]["cohort_b_unseen"][0]
            u0["repository"] = "https://github.com/VLSIDA/sky130_sram_macros"
            u0["url"] = f"https://raw.githubusercontent.com/VLSIDA/sky130_sram_macros/{u0['commit']}/{u0['source']}"
            with self.assertRaisesRegex(ValueError, "repositories"):
                fetch.validate_manifest(m_bad_repo, protocol="v0.2")
            # Rejects missing or non-canonical #branch supply_sources on transient v0.2 deck!
            m_bad_sup = json.loads(json.dumps(m))
            del m_bad_sup["cohorts"]["cohort_a_known"][0]["supply_sources"]
            with self.assertRaisesRegex(ValueError, "supply_sources"):
                fetch.validate_manifest(m_bad_sup, protocol="v0.2")
            m_bad_br = json.loads(json.dumps(m))
            m_bad_br["cohorts"]["cohort_a_known"][0]["supply_sources"] = ["vdd#branch"]
            with self.assertRaisesRegex(ValueError, "canonical i"):
                fetch.validate_manifest(m_bad_br, protocol="v0.2")

            mf = p / "manifest_v02.json"
            mf.write_text(json.dumps(m))
            # --protocol v0.2 --ngspice-only-preflight runs container-based anchor-only V02Runner(preflight_mode=True)!
            argv = [
                "bench.py", "--manifest", str(mf), "--inputs", str(p), "--output", str(p),
                "--run-id", "pf", "--instance", "vm1", "--deadline", "9999999999",
                "--protocol", "v0.2", "--ngspice-only-preflight", "--allow-unwrapped-dev",
                "--engines", "ngspice-47", "zams",
            ]
            with patch("sys.argv", argv), \
                 patch.object(bench.Runner, "run") as v1_pref, \
                 patch("v02_runner.V02Runner") as v2_cls:
                bench.main()
                v1_pref.assert_not_called()
                v2_cls.assert_called_once()
                kw = v2_cls.call_args.kwargs
                self.assertTrue(kw["preflight_mode"])
                self.assertEqual(list(kw["specs"].keys()), ["ngspice-47"])

    def test_ref_only_export_import_scale_m_and_fd_oracle_disputed_global(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "in"
            out_ref = Path(tmp) / "out_ref"
            out_pair = Path(tmp) / "out_pair"
            root.mkdir()
            out_ref.mkdir()
            out_pair.mkdir()
            m = self._make_manifest(root)
            k0 = m["cohorts"]["cohort_a_known"][0]["id"]
            m["cohorts"]["cohort_a_known"][0]["recipe"]["scale_m"] = "1e-6"
            (root / (k0 + ".sp")).write_text("Xr1 a 0 0 sky130_fd_pr__res_high_po_0p35 w=0.35 l=10\n")
            wrapper = Path(tmp) / "osb-exec"
            wrapper.write_bytes(b"ELF")
            specs = {
                eng: hr.AdapterSpec(
                    engine_id=eng, adapter_version="v0.2", license_engine="Apache-2.0",
                    model_backend="test", supports_threads=(8,), supports_pdks=("sky130A",),
                    directory=root, image_ref=f"osb-{eng}:test", image_digest="sha256:test",
                )
                for eng in ("ngspice-47", "xyce")
            }

            adm_saw_scale = {"ok": False}
            ref_calls = {"count": 0}

            def run_fn(spec, deck_path, *, setting="default", **kw):
                txt = Path(deck_path).read_text()
                title = txt.splitlines()[0].strip()
                if "High-Z Charge-Hold Canary" in txt or title.startswith("parity") or ".dc " in txt or ".op\n" in txt or ".ac " in txt:
                    return {"status": None, "reason": None, "wall_s": 0.1, "exit_code": 0, "timed_out": False, "steal_pct": 0.0}, _step0_plot(txt)
                if spec.engine_id == "ngspice-47" and setting in ("ref-a", "ref-b"):
                    ref_calls["count"] += 1
                if spec.engine_id == "ngspice-47" and title == k0 and setting == "klu-1e-4":
                    adm_saw_scale["ok"] = (".option scale=1e-6" in txt)
                return {"status": None, "reason": None, "wall_s": 25.0, "outer_wall_s": 25.1, "cpu_s": 100.0, "effective_cores": 4.0, "peak_rss_bytes": 50 * 1024 * 1024, "steal_pct": 0.0, "exit_code": 0, "timed_out": False}, _sine_plot()

            # 1. Shared Reference VM (--ref-only) exports ref_state.json.gz + checks anchor admission got .option scale=1e-6!
            r_ref = v2r.V02Runner(
                m, inputs_dir=root, output_dir=out_ref, run_id="ref-vm", instance_id="i-ref", boot_id="b-ref",
                exec_wrapper_path=wrapper, verify_inputs=False, enforce_swap_zero=False,
                specs=specs, slots_by_engine={"ngspice-47": ["klu-1e-4"], "xyce": ["default-np1", "reltol-1e-4-np4"]},
                ref_only=True, run_container_fn=run_fn,
            )
            r_ref.run()
            self.assertTrue(adm_saw_scale["ok"])
            ref_gz = r_ref.out / "ref_state.json.gz"
            self.assertTrue(ref_gz.is_file())
            self.assertTrue((r_ref.out / "complete.done").is_file())
            refs_after_ref_vm = ref_calls["count"]
            self.assertGreater(refs_after_ref_vm, 0)

            # 2. Pair VM imports --ref-state -> ZERO redundant ngspice ref-a/ref-b runs, Xyce default-np1/4 MPI reported accurately!
            r_pair = v2r.V02Runner(
                m, inputs_dir=root, output_dir=out_pair, run_id="pair-xyce", instance_id="i-p1", boot_id="b-p1",
                exec_wrapper_path=wrapper, verify_inputs=False, enforce_swap_zero=False,
                specs=specs, slots_by_engine={"ngspice-47": ["klu-1e-4"], "xyce": ["default-np1", "reltol-1e-4-np4"]},
                ref_state_path=ref_gz, run_container_fn=run_fn,
            )
            r_pair.run()
            self.assertEqual(ref_calls["count"], refs_after_ref_vm)
            rep = (r_pair.out / "report.md").read_text()
            self.assertIn("`default-np1`", rep)
            self.assertIn("| 1 MPI / 4.00c |", rep)
            self.assertIn("| `6/6` PASS |", rep)
            self.assertIn("med ", rep)

            # 3. Anchor FD oracle divergence MUST mark deck DISPUTED_REF globally (NEVER blame contestant!)
            def bad_fd_run(spec, deck_path, **kw):
                txt = Path(deck_path).read_text()
                if " fd_1." in txt and "res_high_po_0p35" in txt:
                    return {"status": "CRASH", "reason": "op failed", "wall_s": 0.1, "exit_code": 1, "timed_out": False, "steal_pct": 0.0}, None
                return run_fn(spec, deck_path, **kw)

            r_fd = v2r.V02Runner(
                m, inputs_dir=root, output_dir=out_pair, run_id="fd-disp", instance_id="i-fd", boot_id="b-fd",
                exec_wrapper_path=wrapper, verify_inputs=False, enforce_swap_zero=False,
                specs=specs, slots_by_engine={"ngspice-47": ["klu-1e-4"], "xyce": ["default-np1"]},
                ref_state_path=ref_gz, ref_only=True, run_container_fn=bad_fd_run,
            )
            r_fd.run()
            # Even after importing shared ref_state (where k0 was TIMED_CORE), Pair VM FD dispute stays DISPUTED/INELIGIBLE!
            self.assertIn(k0, r_fd.disputed_decks)
            self.assertEqual(r_fd.admissions[k0], "INELIGIBLE")
            self.assertNotIn(("xyce", "default-np1", k0), r_fd.step0_quarantined)

            # Unresolved image digest MUST fail closed for real scored runs!
            unres_spec = {
                "ngspice-47": hr.AdapterSpec(
                    engine_id="ngspice-47", adapter_version="v0.2", license_engine="BSD-3-Clause",
                    model_backend="test", supports_threads=(8,), supports_pdks=("sky130A",),
                    directory=root, image_ref="osb-ngspice-47:missing", image_digest=None,
                )
            }
            with patch("host_runner.resolve_image_digest", return_value=None):
                with self.assertRaisesRegex(RuntimeError, "immutable image digest"):
                    v2r.V02Runner(
                        m, inputs_dir=root, output_dir=out_pair, run_id="unres", instance_id="i-u", boot_id="b-u",
                        exec_wrapper_path=wrapper, verify_inputs=False, enforce_swap_zero=False,
                        specs=unres_spec, run_container_fn=None,
                    )

    def test_resume_preserves_flaky_and_purges_partial_interrupted_block(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "in"
            out = Path(tmp) / "out"
            root.mkdir()
            out.mkdir()
            m = self._make_manifest(root)
            k0 = m["cohorts"]["cohort_a_known"][0]["id"]
            k1 = m["cohorts"]["cohort_a_known"][1]["id"]
            wrapper = Path(tmp) / "osb-exec"
            wrapper.write_bytes(b"ELF")
            specs = {
                eng: hr.AdapterSpec(
                    engine_id=eng, adapter_version="v0.2", license_engine="Apache-2.0",
                    model_backend="test", supports_threads=(8,), supports_pdks=("sky130A",),
                    directory=root, image_ref=f"osb-{eng}:test", image_digest="sha256:test",
                )
                for eng in ("ngspice-47", "zams")
            }

            stage2_hits = {k0: 0, k1: 0}
            crash_once = {"k1_mid": False}

            def run_fn(spec, deck_path, *, setting="default", **kw):
                txt = Path(deck_path).read_text()
                title = txt.splitlines()[0].strip()
                if "High-Z Charge-Hold Canary" in txt or title.startswith("parity") or ".dc " in txt or ".op\n" in txt or ".ac " in txt:
                    return {"status": None, "reason": None, "wall_s": 0.1, "exit_code": 0, "timed_out": False, "steal_pct": 0.0}, _step0_plot(txt)
                if spec.engine_id == "zams" and title == k0:
                    stage2_hits[k0] += 1
                    # Pass Stage-1 (hit 1), then fail Stage-2 repeat 1 (hit 3) -> FLAKY!
                    if stage2_hits[k0] == 3:
                        return {"status": "CRASH", "reason": "mid-block crash", "wall_s": 1.0, "exit_code": 139, "timed_out": False, "steal_pct": 0.0}, None
                if spec.engine_id == "zams" and title == k1:
                    stage2_hits[k1] += 1
                    # Pass Stage-1 (hit 1), pass warmup + rep 1 (hits 2-3), simulate VM deadline on rep 2 (hit 4)!
                    if stage2_hits[k1] == 4 and not crash_once["k1_mid"]:
                        crash_once["k1_mid"] = True
                        raise v2r.V02Deadline("mid-block vm stop")
                return {"status": None, "reason": None, "wall_s": 20.0, "outer_wall_s": 20.1, "cpu_s": 80.0, "effective_cores": 4.0, "peak_rss_bytes": 50 * 1024 * 1024, "steal_pct": 0.0, "exit_code": 0, "timed_out": False}, _sine_plot()

            r1 = v2r.V02Runner(
                m, inputs_dir=root, output_dir=out, run_id="flaky-res", instance_id="i-vm1", boot_id="b-vm1",
                exec_wrapper_path=wrapper, verify_inputs=False, enforce_swap_zero=False,
                specs=specs, slots_by_engine={"ngspice-47": ["klu-1e-4"], "zams": ["default"]},
                run_container_fn=run_fn,
            )
            with self.assertRaises(v2r.V02Deadline):
                r1.run()
            hits_k0_before = stage2_hits[k0]

            # Fresh VM resume (DIFFERENT instance_id/boot_id!):
            # 1) k0 FLAKY MUST NOT be re-run or overwritten!
            # 2) k1 partial block MUST be purged & re-run cleanly (4 exact measured rows, NO duplicates, disk==memory report!)
            r2 = v2r.V02Runner(
                m, inputs_dir=root, output_dir=out, run_id="flaky-res", instance_id="i-vm2", boot_id="b-vm2",
                exec_wrapper_path=wrapper, verify_inputs=False, enforce_swap_zero=False,
                resume=True, specs=specs, slots_by_engine={"ngspice-47": ["klu-1e-4"], "zams": ["default"]},
                run_container_fn=run_fn,
            )
            r2.run()
            self.assertEqual(stage2_hits[k0], hits_k0_before)  # FLAKY preserved, NEVER re-run!
            k1_meas = [r for r in r2.rows if r["deck_id"] == k1 and r["engine_id"] == "zams" and r["stage"] == 2 and r["repeat"] > 0]
            self.assertEqual(len(k1_meas), 4)
            self.assertEqual({r["repeat"] for r in k1_meas}, {1, 2, 3, 4})
            self.assertTrue(all(r["timing_status"] == "OK" and r["instance"]["id"] == "i-vm2" for r in k1_meas))

            disk_rows = [json.loads(fp.read_bytes()) for fp in sorted(r2.out.glob("s*.json"))]
            disk_state = json.loads((r2.out / "v02_state.json").read_bytes())
            self.assertEqual(v2r.render_v02_report_from_rows(disk_rows, disk_state), (r2.out / "report.md").read_text())
            self.assertIn("FLAKY", (r2.out / "report.md").read_text())
            self.assertIn("PASS (1.00×)", (r2.out / "report.md").read_text())

            # 3-VM S3 resume simulation: stale vm-1 orphaned partial rows merged alongside completed vm-2 block!
            orphan = dict(k1_meas[0], pair_id="orphan-vm1-pair", timing_status="INVALID",
                          instance={"id": "i-vm1", "type": "c8a.2xlarge", "boot_id": "b-vm1", "baseline": None})
            (r2.out / "s2-orphan-vm1.json").write_text(json.dumps(orphan) + "\n")
            clean_rep = (r2.out / "report.md").read_text()
            rep_3vm = v2r.render_v02_report_from_rows([*disk_rows, orphan], disk_state)
            self.assertEqual(rep_3vm, clean_rep)
            self.assertIn("PASS (1.00×)", rep_3vm)
            self.assertNotIn("INCOMPLETE", rep_3vm)

            # Anchor-first abort consistency: report MUST be byte-identical with or without an orphaned vm-1 row!
            ab_state = {
                "selections": {"zams": {"qualified": True, "setting": "default"}},
                "admissions": {"d-ab": "TIMED_CORE"},
                "slots_by_engine": {"zams": ["default"]},
                "deck_cohorts": {"d-ab": "KNOWN"},
                "completed_blocks": {"d-ab|zams|1": {"pair_id": "p-ab", "outcome": "ABORTED"}},
            }
            ab_base_rows = [
                {"deck_id": "d-ab", "cohort": "KNOWN", "engine_id": "zams", "stage": 1, "setting": "default",
                 "repeat": 0, "attempt": 1, "status": "PASS", "wall_s": 10.0, "version": "v0.2"},
                {"deck_id": "d-ab", "cohort": "KNOWN", "engine_id": "ngspice-47", "stage": 2, "setting": "klu-1e-4",
                 "repeat": 0, "attempt": 1, "pair_id": "p-ab", "status": "FLAKY", "wall_s": 10.0},
            ]
            ab_orphan = {"deck_id": "d-ab", "cohort": "KNOWN", "engine_id": "zams", "stage": 2, "setting": "default",
                         "repeat": 1, "attempt": 1, "pair_id": "p-old-vm1", "status": "PASS", "timing_status": "INVALID", "wall_s": 10.0}
            rep_ab_clean = v2r.render_v02_report_from_rows(ab_base_rows, ab_state)
            rep_ab_orphan = v2r.render_v02_report_from_rows([*ab_base_rows, ab_orphan], ab_state)
            self.assertEqual(rep_ab_clean, rep_ab_orphan)
            self.assertIn("| `0/1` PASS |", rep_ab_clean)
            self.assertIn("| FLAKY |", rep_ab_clean)

            # Attempt-1 NOISY -> Attempt-2 anchor-first ABORTED MUST report latest ABORTED (never attempt-1 PASS!)
            ab2_state = {
                "selections": {"zams": {"qualified": True, "setting": "default"}},
                "admissions": {"d-ab2": "TIMED_CORE"},
                "slots_by_engine": {"zams": ["default"]},
                "deck_cohorts": {"d-ab2": "KNOWN"},
                "completed_blocks": {
                    "d-ab2|zams|1": {"pair_id": "p-a1", "outcome": "NOISY"},
                    "d-ab2|zams|2": {"pair_id": "p-a2", "outcome": "ABORTED"},
                },
            }
            ab2_rows = [
                {"deck_id": "d-ab2", "cohort": "KNOWN", "engine_id": "zams", "stage": 2, "setting": "default",
                 "repeat": rep, "attempt": 1, "pair_id": "p-a1", "status": "PASS", "timing_status": "NOISY",
                 "wall_s": 10.0, "version": "v0.2", "instance": {"id": "i1", "boot_id": "b1"}}
                for rep in (1, 2, 3, 4)
            ] + [
                {"deck_id": "d-ab2", "cohort": "KNOWN", "engine_id": "ngspice-47", "stage": 2, "setting": "klu-1e-4",
                 "repeat": 0, "attempt": 2, "pair_id": "p-a2", "status": "FLAKY", "wall_s": 10.0},
            ]
            rep_ab2 = v2r.render_v02_report_from_rows(ab2_rows, ab2_state)
            self.assertIn("| `0/1` PASS |", rep_ab2)
            self.assertIn("| FLAKY |", rep_ab2)
            self.assertNotIn("PASS (NOISY)", rep_ab2)

    def test_k1_tuned_slot_decoupled_default_gate_slots_sha_resume_and_local_wrapper_passives(self):
        # 1. fetch.passive_families ignores Magic local .subckt wrappers (including hyphenated names) while preserving real PDK models
        sample = (
            ".subckt sky130_fd_pr__res_xhigh_po_0p35_6yx8z4_0 a b sub\n"
            "Xr1 a b sub sky130_fd_pr__res_xhigh_po_0p35 w=0.35 l=10\n"
            ".ends\n"
            ".subckt sky130_fd_pr__res_high_po-wrap_0 a b sub\n"
            "Xr2 a b sub sky130_fd_pr__res_high_po w=0.35 l=10\n"
            ".ends\n"
            "X1 n1 n2 0 sky130_fd_pr__res_xhigh_po_0p35_6yx8z4_0\n"
            "X2 n2 n3 0 sky130_fd_pr__res_high_po-wrap_0\n"
        )
        self.assertEqual(fetch.passive_families(sample), {"res_xhigh_po_0p35", "res_high_po"})

        # 2. K=1 tuned-only ('vx') MUST run independent Default Gate on KNOWN+UNSEEN+GATE_ONLY and NEVER credit 'vx' as default!
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "in"
            out = Path(tmp) / "out"
            root.mkdir()
            out.mkdir()
            m = self._make_manifest(root)
            wrapper = Path(tmp) / "osb-exec"
            wrapper.write_bytes(b"ELF")
            specs = {
                eng: hr.AdapterSpec(
                    engine_id=eng, adapter_version="v0.2", license_engine="Apache-2.0",
                    model_backend="test", supports_threads=(8,), supports_pdks=("sky130A",),
                    directory=root, image_ref=f"osb-{eng}:test", image_digest="sha256:test",
                )
                for eng in ("ngspice-47", "zams")
            }

            def run_fn(spec, deck_path, *, setting="default", **kw):
                txt = Path(deck_path).read_text()
                title = txt.splitlines()[0].strip()
                if "High-Z Charge-Hold Canary" in txt or title.startswith("parity") or ".dc " in txt or ".op\n" in txt or ".ac " in txt:
                    return {"status": None, "reason": None, "wall_s": 0.1, "exit_code": 0, "timed_out": False, "steal_pct": 0.0}, _step0_plot(txt)
                # Make Zams 'default' CRASH on every circuit while 'vx' PASSes!
                if spec.engine_id == "zams" and setting == "default":
                    return {"status": "CRASH", "reason": "default fails", "wall_s": 1.0, "exit_code": 1, "timed_out": False, "steal_pct": 0.0}, None
                return {"status": None, "reason": None, "wall_s": 20.0, "outer_wall_s": 20.1, "cpu_s": 80.0, "effective_cores": 4.0, "peak_rss_bytes": 50 * 1024 * 1024, "steal_pct": 0.0, "exit_code": 0, "timed_out": False}, _sine_plot()

            r_k1 = v2r.V02Runner(
                m, inputs_dir=root, output_dir=out, run_id="k1-only", instance_id="i1", boot_id="b1",
                exec_wrapper_path=wrapper, verify_inputs=False, enforce_swap_zero=False,
                specs=specs, slots_by_engine={"ngspice-47": ["klu-1e-4"], "zams": ["vx"]},
                run_container_fn=run_fn,
            )
            r_k1.run()
            rep = (r_k1.out / "report.md").read_text()
            self.assertIn("`vx`", rep)
            # Default Gate MUST be 0/6 PASS (never falsely credited from 'vx'!)
            self.assertIn("| `0/6` PASS |", rep)
            self.assertIn("author-selected (local KNOWN, no external RFC; open PR window)", rep)
            # All 6 decks received default_gate rows!
            dg_decks = {r["deck_id"] for r in r_k1.rows if r["engine_id"] == "zams" and r["role"] == "default_gate"}
            self.assertEqual(len(dg_decks), 6)

            # 3. Resume with changed slots_by_engine or changed slot_metadata MUST fail closed!
            with self.assertRaisesRegex(ValueError, "slots_sha256"):
                v2r.V02Runner(
                    m, inputs_dir=root, output_dir=out, run_id="k1-only", instance_id="i2", boot_id="b2",
                    exec_wrapper_path=wrapper, verify_inputs=False, enforce_swap_zero=False,
                    resume=True, specs=specs, slots_by_engine={"ngspice-47": ["klu-1e-4"], "zams": ["ax"]},
                    run_container_fn=run_fn,
                )
            with self.assertRaisesRegex(ValueError, "slots_sha256"):
                v2r.V02Runner(
                    m, inputs_dir=root, output_dir=out, run_id="k1-only", instance_id="i2", boot_id="b2",
                    exec_wrapper_path=wrapper, verify_inputs=False, enforce_swap_zero=False,
                    resume=True, specs=specs, slots_by_engine={"ngspice-47": ["klu-1e-4"], "zams": ["vx"]},
                    slot_metadata={"zams:vx": {"cli": "--tampered"}},
                    run_container_fn=run_fn,
                )
            # Resume MUST fail closed if existing row files exist without v02_state.json!
            out_nostate = Path(tmp) / "out_nostate"
            (out_nostate / "k1-nostate").mkdir(parents=True)
            (out_nostate / "k1-nostate" / "s1-dummy.json").write_text(json.dumps({"run_id": "k1-nostate"}))
            with self.assertRaisesRegex(ValueError, "v02_state.json"):
                v2r.V02Runner(
                    m, inputs_dir=root, output_dir=out_nostate, run_id="k1-nostate", instance_id="i2", boot_id="b2",
                    exec_wrapper_path=wrapper, verify_inputs=False, enforce_swap_zero=False,
                    resume=True, specs=specs, slots_by_engine={"ngspice-47": ["klu-1e-4"], "zams": ["vx"]},
                    run_container_fn=run_fn,
                )

            # 4. COVERAGE_ONLY with K=1 non-default slot ('vx' crashes on KNOWN, 'default' passes!)
            # MUST still run 'default' on Timed KNOWN decks (no N/A gaps!)
            def run_cov(spec, deck_path, *, setting="default", **kw):
                txt = Path(deck_path).read_text()
                title = txt.splitlines()[0].strip()
                if "High-Z Charge-Hold Canary" in txt or title.startswith("parity") or ".dc " in txt or ".op\n" in txt or ".ac " in txt:
                    return {"status": None, "reason": None, "wall_s": 0.1, "exit_code": 0, "timed_out": False, "steal_pct": 0.0}, _step0_plot(txt)
                if spec.engine_id == "zams" and setting == "vx":
                    return {"status": "CRASH", "reason": "vx fails", "wall_s": 1.0, "exit_code": 1, "timed_out": False, "steal_pct": 0.0}, None
                return {"status": None, "reason": None, "wall_s": 20.0, "outer_wall_s": 20.1, "cpu_s": 80.0, "effective_cores": 4.0, "peak_rss_bytes": 50 * 1024 * 1024, "steal_pct": 0.0, "exit_code": 0, "timed_out": False}, _sine_plot()

            r_cov = v2r.V02Runner(
                m, inputs_dir=root, output_dir=out, run_id="k1-cov", instance_id="i3", boot_id="b3",
                exec_wrapper_path=wrapper, verify_inputs=False, enforce_swap_zero=False,
                specs=specs, slots_by_engine={"ngspice-47": ["klu-1e-4"], "zams": ["vx"]},
                run_container_fn=run_cov,
            )
            r_cov.run()
            rep_cov = (r_cov.out / "report.md").read_text()
            self.assertIn("`default (DEFAULT_FALLBACK)`", rep_cov)
            self.assertIn("| `6/6` PASS |", rep_cov)
            self.assertIn("1.000×", rep_cov)
            cov_def_decks = {r["deck_id"] for r in r_cov.rows if r["engine_id"] == "zams" and r["setting"] == "default"}
            self.assertEqual(len(cov_def_decks), 6)
            # 8B: default fallback STILL ran full paired ABBA repeats on passing Timed Core decks!
            self.assertEqual(
                len([r for r in r_cov.rows if r["engine_id"] == "zams" and r["stage"] == 2 and r["repeat"] > 0]),
                6 * 4,
            )

            # 5. Step-0 quarantine on default MUST override any stale PASS row in Default Gate!
            k_deck = dict(m["cohorts"]["cohort_a_known"][0], cohort="KNOWN", hash="a" * 64)
            kid = k_deck["id"]
            r_k1.step0_quarantined[("zams", "default", kid)] = "new step0 fail"
            r_k1.rows.append({
                "deck_id": kid, "cohort": "KNOWN", "engine_id": "zams", "stage": 1,
                "role": "default_gate", "setting": "default", "repeat": 0, "attempt": 1,
                "status": "PASS", "wall_s": 10.0,
            })
            r_k1._run_independent_default_gates([k_deck])
            self.assertTrue(any(
                r["deck_id"] == kid and r["setting"] == "default" and r["status"] == "QUARANTINED_STEP0"
                for r in r_k1.rows
            ))

            # 6. Page-1 survivorship disclosure + Page-2 Xyce cross-check appendix (adopted-only, waveform-WRONG vs missing-raw, disputed reason)
            xy_rows = [
                {"deck_id": "d-ok", "cohort": "KNOWN", "engine_id": "xyce", "stage": 1, "setting": "reltol-1e-4-np4",
                 "repeat": 0, "attempt": 1, "status": "PASS", "wall_s": 25.0, "version": "7.10"},
                # Stale non-adopted PASS row MUST NOT mask adopted setting's waveform WRONG!
                {"deck_id": "d-diff", "cohort": "UNSEEN", "engine_id": "xyce", "stage": 1, "setting": "default-np1",
                 "repeat": 0, "attempt": 1, "status": "PASS", "wall_s": 20.0, "version": "7.10"},
                {"deck_id": "d-diff", "cohort": "UNSEEN", "engine_id": "xyce", "stage": 1, "setting": "reltol-1e-4-np4",
                 "repeat": 0, "attempt": 1, "status": "WRONG", "reason": "v(out) peak",
                 "accuracy": {"status": "WRONG", "reason": "v(out) peak"}, "wall_s": 30.0, "version": "7.10"},
                # Missing out.raw (no accuracy evaluation) MUST report UNAVAILABLE, NOT XYCE_NGSPICE_DISCREPANCY!
                {"deck_id": "d-noraw", "cohort": "UNSEEN", "engine_id": "xyce", "stage": 1, "setting": "reltol-1e-4-np4",
                 "repeat": 0, "attempt": 1, "status": "WRONG", "reason": "missing out.raw",
                 "accuracy": {}, "wall_s": 5.0, "version": "7.10"},
                {"deck_id": "d-fd", "cohort": "KNOWN", "engine_id": "ngspice-47", "stage": 0, "role": "reference",
                 "setting": "default", "repeat": 0, "attempt": 1, "status": "DISPUTED", "reason": "FD oracle failed"},
            ]
            xy_state = {
                "admissions": {"d-ok": "TIMED_CORE", "d-diff": "TIMED_CORE", "d-noraw": "TIMED_CORE", "d-fd": "INELIGIBLE"},
                "deck_cohorts": {"d-ok": "KNOWN", "d-diff": "UNSEEN", "d-noraw": "UNSEEN", "d-fd": "KNOWN"},
                "disputed_decks": ["d-fd"],
                "selections": {"xyce": {"qualified": True, "setting": "reltol-1e-4-np4"}},
            }
            rep_xy = v2r.render_v02_report_from_rows(xy_rows, xy_state)
            self.assertIn("Anchor & Dual-Oracle disclosure", rep_xy)
            self.assertIn("| `d-ok` | `KNOWN` | `XYCE_AGREES` |", rep_xy)
            self.assertIn("| `d-diff` | `UNSEEN` | `XYCE_NGSPICE_DISCREPANCY` |", rep_xy)
            self.assertIn("| `d-noraw` | `UNSEEN` | `UNAVAILABLE` |", rep_xy)
            self.assertIn("| `d-fd` | `KNOWN` | `DISPUTED_REF` | FD oracle failed |", rep_xy)

            # Missing explicit --ref-state MUST raise FileNotFoundError (never silently skip!)
            r_miss = v2r.V02Runner(
                m, inputs_dir=root, output_dir=out, run_id="miss-ref", instance_id="i-m", boot_id="b-m",
                exec_wrapper_path=wrapper, verify_inputs=False, enforce_swap_zero=False,
                specs=specs, slots_by_engine={"ngspice-47": ["klu-1e-4"], "zams": ["default"]},
                ref_state_path=Path(tmp) / "does_not_exist.json.gz", run_container_fn=run_fn,
            )
            with self.assertRaises(FileNotFoundError):
                r_miss.run()

    def test_aborted_precedence_with_partial_pass_xyce_tight_tiebreaker_adapter_dedup_and_merge(self):
        # 1. Partial PASS rows in an ABORTED latest Stage-2 attempt MUST NEVER render as PASS or XYCE_AGREES!
        rows_ab = [
            {"deck_id": "d1", "cohort": "KNOWN", "engine_id": "xyce", "stage": 2, "setting": "default-np1",
             "repeat": 1, "attempt": 1, "pair_id": "p-ab", "status": "PASS", "wall_s": 20.0, "version": "7.10"},
            {"deck_id": "d1", "cohort": "KNOWN", "engine_id": "ngspice-47", "stage": 2, "setting": "klu-1e-4",
             "repeat": 2, "attempt": 1, "pair_id": "p-ab", "status": "TIMEOUT", "wall_s": 600.0},
        ]
        state_ab = {
            "admissions": {"d1": "TIMED_CORE"},
            "deck_cohorts": {"d1": "KNOWN"},
            "selections": {"xyce": {"qualified": False, "setting": None}},
            "default_slots": {"xyce": "default-np1"},
            "completed_blocks": {"d1|xyce|1": {"pair_id": "p-ab", "outcome": "ABORTED"}},
        }
        rep_ab = v2r.render_v02_report_from_rows(rows_ab, state_ab)
        self.assertIn("| `d1` | `KNOWN` | `SINGLE_ORACLE_NGSPICE` | TIMEOUT |", rep_ab)
        self.assertIn("| `d1` | `KNOWN` | `UNAVAILABLE` | `default-np1`: latest attempt `1` aborted |", rep_ab)
        self.assertNotIn("XYCE_AGREES", rep_ab)

        # 2. DEFAULT_SLOTS_V02["xyce"] matches ratified X1 + simulators/xyce/run deduplicates .options timeint!
        self.assertEqual(
            v2r.DEFAULT_SLOTS_V02["xyce"],
            ["default-np1", "reltol-1e-4-np1", "reltol-1e-4-np4", "reltol-1e-5"],
        )
        import importlib.machinery, importlib.util
        xy_loader = importlib.machinery.SourceFileLoader("xyce_run_mod", str(Path(__file__).resolve().parents[1] / "simulators/xyce/run"))
        xy_spec = importlib.util.spec_from_loader("xyce_run_mod", xy_loader)
        xy_mod = importlib.util.module_from_spec(xy_spec)
        xy_loader.exec_module(xy_mod)
        self.assertEqual(xy_mod.parse_xyce_setting("reltol-3e-5"), ("3e-5", None, 1))
        src_deck = "Test\n.option reltol=1e-3 abstol=1e-12\n.options timeint reltol=5e-4 maxord=2\n.tran 1n 10n\n.save v(out)\n.end\n"
        adapted = xy_mod.adapt_deck_for_xyce(src_deck, reltol="3e-5")
        timeint_lines = [ln for ln in adapted.splitlines() if ln.lower().startswith(".options timeint")]
        self.assertEqual(len(timeint_lines), 1)
        self.assertEqual(timeint_lines[0].lower().count("reltol="), 1)
        self.assertIn("reltol=3e-5", timeint_lines[0])
        self.assertIn("abstol=1e-12", timeint_lines[0])
        self.assertIn("maxord=2", timeint_lines[0])

        # 3. Page-2 tight-tol Xyce tie-breaker runs ONLY on waveform-WRONG decks & stays isolated from self.rows!
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "in"
            out = Path(tmp) / "out"
            root.mkdir()
            out.mkdir()
            m = self._make_manifest(root)
            wrapper = Path(tmp) / "osb-exec"
            wrapper.write_bytes(b"ELF")
            specs = {
                eng: hr.AdapterSpec(
                    engine_id=eng, adapter_version="v0.2", license_engine="Apache-2.0",
                    model_backend="test", supports_threads=(1, 4, 8),
                    supports_pdks=("sky130A",), directory=root,
                    image_ref=f"osb-{eng}:test", image_digest="sha256:test",
                )
                for eng in ("ngspice-47", "xyce", "zams")
            }
            tight_calls = []

            def run_xy_tight(spec, deck_path, *, setting="default", **kw):
                txt = Path(deck_path).read_text()
                title = txt.splitlines()[0].strip()
                if "High-Z Charge-Hold Canary" in txt or title.startswith("parity") or ".dc " in txt or ".op\n" in txt or ".ac " in txt:
                    return {"status": None, "reason": None, "wall_s": 0.1, "exit_code": 0, "timed_out": False, "steal_pct": 0.0}, _step0_plot(txt)
                if spec.engine_id == "xyce" and setting == "reltol-3e-5":
                    tight_calls.append(title)
                    if title in ("jku-cdac-12b-pex", "v02-unseen-0"):
                        return {"status": None, "reason": None, "wall_s": 40.0, "exit_code": 0, "timed_out": False, "steal_pct": 0.0}, _sine_plot()
                    return {"status": None, "reason": None, "wall_s": 40.0, "exit_code": 0, "timed_out": False, "steal_pct": 0.0}, _sine_plot(offset=0.25)
                if spec.engine_id == "xyce" and title in ("jku-cdac-12b-pex", "embelon-opamp-pex"):
                    return {"status": None, "reason": None, "wall_s": 25.0, "outer_wall_s": 25.1, "cpu_s": 25.0, "effective_cores": 1.0, "peak_rss_bytes": 40 * 1024 * 1024, "steal_pct": 0.0, "exit_code": 0, "timed_out": False}, _sine_plot(offset=0.25)
                return {"status": None, "reason": None, "wall_s": 20.0, "outer_wall_s": 20.1, "cpu_s": 80.0, "effective_cores": 4.0, "peak_rss_bytes": 50 * 1024 * 1024, "steal_pct": 0.0, "exit_code": 0, "timed_out": False}, _sine_plot()

            r_xy = v2r.V02Runner(
                m, inputs_dir=root, output_dir=out, run_id="pair-xyce", instance_id="i-xy", boot_id="b-xy",
                exec_wrapper_path=wrapper, verify_inputs=False, enforce_swap_zero=False,
                specs={"ngspice-47": specs["ngspice-47"], "xyce": specs["xyce"]},
                slots_by_engine={"ngspice-47": ["klu-1e-4"], "xyce": ["default-np1"]},
                run_container_fn=run_xy_tight,
            )
            r_xy.run()
            # Uniform UNSEEN Dual-Oracle check runs on ALL 3 UNSEEN Core decks + the 2 KNOWN WRONG decks!
            self.assertEqual(
                sorted(tight_calls),
                ["embelon-opamp-pex", "jku-cdac-12b-pex", "v02-unseen-0", "v02-unseen-1", "v02-unseen-2"],
            )
            self.assertEqual(r_xy.page2_xyce_tight_diag["jku-cdac-12b-pex"]["verdict"], "TIGHT_XYCE_AGREES")
            self.assertEqual(r_xy.page2_xyce_tight_diag["embelon-opamp-pex"]["verdict"], "TIGHT_XYCE_DISAGREES")
            self.assertEqual(r_xy.page2_xyce_tight_diag["v02-unseen-0"]["verdict"], "DUAL_ORACLE_VERIFIED")
            self.assertEqual(r_xy.page2_xyce_tight_diag["v02-unseen-1"]["verdict"], "ORACLE_DISPUTED")
            self.assertFalse(any(r.get("setting") == "reltol-3e-5" for r in r_xy.rows))
            rep_xy_t = (r_xy.out / "report.md").read_text()
            self.assertIn("TIGHT_XYCE_AGREES", rep_xy_t)
            self.assertIn("TIGHT_XYCE_DISAGREES", rep_xy_t)
            self.assertIn("`DUAL_ORACLE_VERIFIED`", rep_xy_t)
            # Table 2 groups UNSEEN Core above KNOWN Core!
            t2_start = rep_xy_t.index("Table 2: Per-Deck Core Status")
            self.assertLess(rep_xy_t.index("`v02-unseen-0`", t2_start), rep_xy_t.index("`jku-cdac-12b-pex`", t2_start))

            # 3b. ref_basis_sha256 allows event-driven contestant version bump to reuse ref_state.json.gz,
            # while failing closed if a deck/PDK/anchor changes!
            m_bumped = json.loads(json.dumps(m))
            m_bumped["simulators"]["zams"]["version"] = "v0.99.0"
            self.assertEqual(v2r.compute_ref_basis_sha256(m), v2r.compute_ref_basis_sha256(m_bumped))
            r_bump = v2r.V02Runner(
                m_bumped, inputs_dir=root, output_dir=out, run_id="pair-bump", instance_id="i-b", boot_id="b-b",
                exec_wrapper_path=wrapper, verify_inputs=False, enforce_swap_zero=False,
                specs={"ngspice-47": specs["ngspice-47"], "zams": specs["zams"]},
                slots_by_engine={"ngspice-47": ["klu-1e-4"], "zams": ["default"]},
                ref_state_path=r_xy.out / "ref_state.json.gz", run_container_fn=run_xy_tight,
            )
            self.assertTrue(r_bump._load_ref_state(r_xy.out / "ref_state.json.gz"))
            m_changed = json.loads(json.dumps(m))
            m_changed["pdk"]["temperature_c"] = 85
            r_bad = v2r.V02Runner(
                m_changed, inputs_dir=root, output_dir=out, run_id="pair-badref", instance_id="i-x", boot_id="b-x",
                exec_wrapper_path=wrapper, verify_inputs=False, enforce_swap_zero=False,
                specs={"ngspice-47": specs["ngspice-47"], "zams": specs["zams"]},
                slots_by_engine={"ngspice-47": ["klu-1e-4"], "zams": ["default"]},
                ref_state_path=r_xy.out / "ref_state.json.gz", run_container_fn=run_xy_tight,
            )
            with self.assertRaisesRegex(ValueError, "ref_basis_sha256 mismatch"):
                r_bad._load_ref_state(r_xy.out / "ref_state.json.gz")

            # 3c. track="stress_compat" deck is excluded from Stage-1 selection, Core Default Gate, AND Core RSS!
            m_sc = json.loads(json.dumps(m))
            m_sc["cohorts"]["cohort_a_known"][0]["track"] = "stress_compat"
            m_sc["cohorts"]["cohort_a_known"][0]["category"] = "COMPAT"
            sc_did = m_sc["cohorts"]["cohort_a_known"][0]["id"]

            def run_sc_heavy(spec, deck_path, *, setting="default", **kw):
                res, plot = run_xy_tight(spec, deck_path, setting=setting, **kw)
                if Path(deck_path).read_text().splitlines()[0].strip() == sc_did and spec.engine_id == "zams":
                    res = dict(res, peak_rss_bytes=900 * 1024 * 1024)
                return res, plot

            r_sc = v2r.V02Runner(
                m_sc, inputs_dir=root, output_dir=out, run_id="pair-sc", instance_id="i-sc", boot_id="b-sc",
                exec_wrapper_path=wrapper, verify_inputs=False, enforce_swap_zero=False,
                specs={"ngspice-47": specs["ngspice-47"], "zams": specs["zams"]},
                slots_by_engine={"ngspice-47": ["klu-1e-4"], "zams": ["default"]},
                run_container_fn=run_sc_heavy,
            )
            r_sc.run()
            self.assertNotIn(sc_did, r_sc.selections["zams"].get("pass_decks") or [])
            self.assertFalse(any(r["deck_id"] == sc_did and r["stage"] == 2 and r["repeat"] > 0 for r in r_sc.rows))
            rep_sc = (r_sc.out / "report.md").read_text()
            self.assertIn("Table 3: Stress & Compatibility Track", rep_sc)
            self.assertIn(f"| `{sc_did}` | `COMPAT` | PASS (20.0s, 900 MiB) |", rep_sc)
            self.assertIn("| 50 MiB | `5/5` PASS |", rep_sc)  # 900 MiB from stress_compat MUST NOT leak into Core Table 1!

            # 3d. _load_ref_state rejects anchor_setting mismatch and incomplete deck ref_state!
            r_bad_as = v2r.V02Runner(
                m, inputs_dir=root, output_dir=out, run_id="pair-badas", instance_id="i-as", boot_id="b-as",
                exec_wrapper_path=wrapper, verify_inputs=False, enforce_swap_zero=False,
                anchor_setting="klu-1e-3",
                specs={"ngspice-47": specs["ngspice-47"], "zams": specs["zams"]},
                slots_by_engine={"ngspice-47": ["klu-1e-3"], "zams": ["default"]},
                run_container_fn=run_xy_tight,
            )
            with self.assertRaisesRegex(ValueError, "anchor_setting mismatch"):
                r_bad_as._load_ref_state(r_xy.out / "ref_state.json.gz")
            with self.assertRaisesRegex(ValueError, "missing admission"):
                r_bump._load_ref_state(r_xy.out / "ref_state.json.gz", expected_deck_ids=["nonexistent-deck"])

            # 3e. Page-2 Xyce cross-check NEVER prints XYCE_AGREES when tight-tol says ORACLE_DISPUTED!
            self.assertIn("| `v02-unseen-1` | `UNSEEN` | `XYCE_NGSPICE_DISCREPANCY` |", rep_xy_t)
            self.assertIn("ORACLE_DISPUTED", rep_xy_t)

            # 4. Multi-VM merge_v02_run_dirs merges 2 Pair VMs + flat Page-2 KNOWN diagnostic table!
            r_za = v2r.V02Runner(
                m, inputs_dir=root, output_dir=out, run_id="pair-zams", instance_id="i-za", boot_id="b-za",
                exec_wrapper_path=wrapper, verify_inputs=False, enforce_swap_zero=False,
                specs={"ngspice-47": specs["ngspice-47"], "zams": specs["zams"]},
                slots_by_engine={"ngspice-47": ["klu-1e-4"], "zams": ["default"]},
                run_container_fn=run_xy_tight,
            )
            r_za.run()
            lks_path = Path(tmp) / "local_known_selection.json"
            lks_path.write_text(json.dumps({
                "engines": {
                    "zams": {
                        "default_slot": "default",
                        "stage1_rows": [
                            {"deck_id": "jku-cdac-12b-pex", "setting": "default", "status": "TIMEOUT", "wall_s": 600.0},
                            {"deck_id": "jku-cdac-12b-pex", "setting": "ax", "status": "PASS", "wall_s": 436.7},
                        ],
                    }
                }
            }))
            m_rows, m_state, m_md = v2r.merge_v02_run_dirs([r_xy.out, r_za.out], local_known_selection_path=lks_path)
            self.assertIn("`xyce`", m_md)
            self.assertIn("`zams`", m_md)
            self.assertIn("Unranked KNOWN Per-Deck Best Setting Diagnostic", m_md)
            self.assertIn("436.70", m_md)
            self.assertIn("Cross-VM Anchor Host Spread Diagnostic", m_md)
            with self.assertRaisesRegex(ValueError, "duplicate contestant"):
                v2r.merge_v02_run_dirs([r_xy.out, r_xy.out])
            # Missing complete.done MUST fail closed in merge_v02_run_dirs!
            (r_za.out / "complete.done").unlink()
            with self.assertRaisesRegex(ValueError, "missing complete.done"):
                v2r.merge_v02_run_dirs([r_xy.out, r_za.out])

            # Failed v0.2 preflight MUST raise nonzero!
            def smoke_run(spec, deck_path, **kw):
                txt = Path(deck_path).read_text()
                title = txt.splitlines()[0].strip()
                if "High-Z Charge-Hold Canary" in txt or title.startswith("parity") or ".dc " in txt or ".op\n" in txt or ".ac " in txt:
                    return {"status": None, "reason": None, "wall_s": 0.1, "exit_code": 0, "timed_out": False, "steal_pct": 0.0}, _step0_plot(txt)
                return {"status": None, "reason": None, "wall_s": 2.0, "outer_wall_s": 2.1, "cpu_s": 4.0, "effective_cores": 2.0, "peak_rss_bytes": 50 * 1024 * 1024, "steal_pct": 0.0, "exit_code": 0, "timed_out": False}, _sine_plot()

            r_pf = v2r.V02Runner(
                m, inputs_dir=root, output_dir=out, run_id="pf-fail", instance_id="i-pf", boot_id="b-pf",
                exec_wrapper_path=wrapper, verify_inputs=False, enforce_swap_zero=False,
                specs={"ngspice-47": specs["ngspice-47"]}, slots_by_engine={"ngspice-47": ["klu-1e-4"]},
                preflight_mode=True, run_container_fn=smoke_run,
            )
            with self.assertRaisesRegex(RuntimeError, "preflight failed"):
                r_pf.run()
            self.assertFalse(json.loads((r_pf.out / "preflight_ngspice.json").read_text())["ok"])

    def test_r2_codex_hardening_invariants(self):
        """Regression tests for all 6 Codex R2 micro-P1 invariants:
        1. Anchor-first repeat=0 crash before contestant row or completed_blocks -> active_pair_ids prevents rerun on resume.
        2. Fresh TIGHT_XYCE_DISAGREES overrides pre-freeze deck_oracle_status AND surfaces on QUARANTINED_STEP0 / ABORTED Page 2 rows.
        3. _load_ref_state requires both ref_basis_sha256 & anchor_dockerfile_sha256 and rejects empty plot_a {}.
        4. _run_xyce_tight_tiebreakers checks step0_quarantined for reltol-3e-5 BEFORE cached page2_xyce_tight_diag.
        5. merge_v02_run_dirs rejects conflicting anchor selection AND missing ref_basis_sha256.
        """
        import gzip
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "in"
            out = Path(tmp) / "out"
            root.mkdir()
            out.mkdir()
            m = self._make_manifest(root)
            wrapper = Path(tmp) / "exec_wrapper.py"
            wrapper.write_text("#!/usr/bin/env python3\n")
            specs = {
                eng: hr.AdapterSpec(
                    engine_id=eng, adapter_version="v0.2", license_engine="Apache-2.0",
                    model_backend="test", supports_threads=(1, 4, 8), supports_pdks=("sky130A",),
                    directory=root, image_ref=f"osb-{eng}:test", image_digest="sha256:test",
                )
                for eng in ("ngspice-47", "xyce", "zams")
            }

            def ok_run(spec, deck_path, *, setting="default", **kw):
                txt = Path(deck_path).read_text()
                title = txt.splitlines()[0].strip()
                if "High-Z Charge-Hold Canary" in txt or title.startswith("parity") or ".dc " in txt or ".op\n" in txt or ".ac " in txt:
                    return {"status": None, "reason": None, "wall_s": 0.1, "exit_code": 0, "timed_out": False, "steal_pct": 0.0}, _step0_plot(txt)
                return {"status": None, "reason": None, "wall_s": 20.0, "outer_wall_s": 20.1, "cpu_s": 80.0, "effective_cores": 4.0, "peak_rss_bytes": 50 * 1024 * 1024, "steal_pct": 0.0, "exit_code": 0, "timed_out": False}, _sine_plot()

            # 1. Produce valid ref_state, then test strict _load_ref_state checks
            r_ref = v2r.V02Runner(
                m, inputs_dir=root, output_dir=out, run_id="r2-ref", instance_id="i-r", boot_id="b-r",
                exec_wrapper_path=wrapper, verify_inputs=False, enforce_swap_zero=False,
                specs={"ngspice-47": specs["ngspice-47"]}, slots_by_engine={"ngspice-47": ["klu-1e-4"]},
                ref_only=True, run_container_fn=ok_run,
            )
            r_ref.run()
            ref_gz = r_ref.out / "ref_state.json.gz"
            base_blob = json.loads(gzip.decompress(ref_gz.read_bytes()).decode("utf-8"))

            for bad_name, mut, pat in [
                ("no_basis", lambda b: b.pop("ref_basis_sha256", None), "missing ref_basis_sha256"),
                ("no_df", lambda b: b.pop("anchor_dockerfile_sha256", None), "missing anchor_dockerfile_sha256"),
                ("empty_plot", lambda b: b["refs"][next(iter(b["refs"]))].__setitem__("plot_a", {}), "invalid or empty waveform"),
                ("no_time_transient", lambda b: b["refs"][next(iter(b["refs"]))].__setitem__("plot_a", {"v(a)": [0.0, 1.0], "v(b)": [1.0, 0.0]}), "missing time axis"),
            ]:
                b2 = json.loads(json.dumps(base_blob))
                mut(b2)
                p_bad = Path(tmp) / f"bad_{bad_name}.json.gz"
                p_bad.write_bytes(gzip.compress(json.dumps(b2).encode("utf-8")))
                with self.assertRaisesRegex(ValueError, pat):
                    r_ref._load_ref_state(p_bad)

            # 2. Anchor-first repeat=0 crash right after anchor row written (before completed_blocks & before contestant row)
            k0 = m["cohorts"]["cohort_a_known"][0]["id"]
            s2_anchor_calls = []
            crashed_once = {"done": False}

            def crash_after_anchor_fail(spec, deck_path, *, setting="default", **kw):
                txt = Path(deck_path).read_text()
                title = txt.splitlines()[0].strip()
                if "High-Z Charge-Hold Canary" in txt or title.startswith("parity") or ".dc " in txt or ".op\n" in txt or ".ac " in txt:
                    return {"status": None, "reason": None, "wall_s": 0.1, "exit_code": 0, "timed_out": False, "steal_pct": 0.0}, _step0_plot(txt)
                # Once Stage-2 starts for k0 (only after ref_state loaded -> stage2 calls ngspice without .options method=!)
                if spec.engine_id == "ngspice-47" and title == k0 and ".options method=" not in txt:
                    s2_anchor_calls.append(1)
                    return {"status": "CRASH", "reason": "anchor segfault", "wall_s": 1.0, "exit_code": 139, "timed_out": False, "steal_pct": 0.0}, None
                return {"status": None, "reason": None, "wall_s": 20.0, "outer_wall_s": 20.1, "cpu_s": 80.0, "effective_cores": 4.0, "peak_rss_bytes": 50 * 1024 * 1024, "steal_pct": 0.0, "exit_code": 0, "timed_out": False}, _sine_plot()

            r_c1 = v2r.V02Runner(
                m, inputs_dir=root, output_dir=out, run_id="r2-crash", instance_id="i-c", boot_id="b-c",
                exec_wrapper_path=wrapper, verify_inputs=False, enforce_swap_zero=False,
                specs={"ngspice-47": specs["ngspice-47"], "zams": specs["zams"]},
                slots_by_engine={"ngspice-47": ["klu-1e-4"], "zams": ["default"]},
                ref_state_path=ref_gz, run_container_fn=crash_after_anchor_fail,
            )
            orig_save = r_c1._save_state
            def crash_before_comp_save(decks=None):
                if (k0, "zams", 1) in r_c1.completed_blocks and not crashed_once["done"]:
                    crashed_once["done"] = True
                    raise RuntimeError("simulated crash before completed_blocks save")
                return orig_save(decks)
            r_c1._save_state = crash_before_comp_save
            # Force anchor-first order on repeat=0 by patching pairwise_anchor_schedule
            orig_sched = hr.pairwise_anchor_schedule
            def anchor_first_sched(*a, **kw):
                res = orig_sched(*a, **kw)
                res[0]["blocks"][0]["order"] = ["ngspice-47", "zams"]
                return res
            with patch("host_runner.pairwise_anchor_schedule", side_effect=anchor_first_sched):
                with self.assertRaisesRegex(RuntimeError, "simulated crash"):
                    r_c1.run()
            self.assertEqual(len(s2_anchor_calls), 1)
            # On resume, active_pair_ids MUST link the persisted anchor FLAKY row so k0 is NOT rerun!
            r_c2 = v2r.V02Runner(
                m, inputs_dir=root, output_dir=out, run_id="r2-crash", instance_id="i-c", boot_id="b-c",
                exec_wrapper_path=wrapper, verify_inputs=False, enforce_swap_zero=False,
                specs={"ngspice-47": specs["ngspice-47"], "zams": specs["zams"]},
                slots_by_engine={"ngspice-47": ["klu-1e-4"], "zams": ["default"]},
                ref_state_path=ref_gz, resume=True, run_container_fn=crash_after_anchor_fail,
            )
            r_c2.run()
            self.assertEqual(len(s2_anchor_calls), 1)
            self.assertEqual(r_c2.completed_blocks[(k0, "zams", 1)]["outcome"], "ABORTED")

            # 3. Table 2 & Page 2 fresh TIGHT_XYCE_DISAGREES precedence over pre-freeze DUAL_ORACLE_VERIFIED + QUARANTINED/ABORTED
            st_rep = {
                "run_id": "rep-check",
                "admissions": {"d1": "TIMED_CORE", "d2": "TIMED_CORE"},
                "deck_cohorts": {"d1": "KNOWN", "d2": "UNSEEN"},
                "deck_tracks": {"d1": "core", "d2": "core"},
                "deck_oracle_status": {"d1": "DUAL_ORACLE_VERIFIED"},
                "selections": {"ngspice-47": {"setting": "klu-1e-4"}, "xyce": {"setting": "default-np1", "qualified": True}},
                "default_slots": {"ngspice-47": "klu-1e-4", "xyce": "default-np1"},
                "step0_quarantined": {"xyce|default-np1|d1": "step0 fail"},
                "completed_blocks": {"d2|xyce|1": {"pair_id": "p2", "outcome": "ABORTED"}},
                "page2_xyce_tight_diag": {
                    "d1": {"verdict": "TIGHT_XYCE_DISAGREES", "reason": "v(out) RMSE"},
                    "d2": {"verdict": "ORACLE_DISPUTED", "reason": "v(out) peak"},
                },
            }
            fake_rows = [{"deck_id": "d1", "engine_id": "xyce", "setting": "default-np1", "stage": 1, "status": "QUARANTINED_STEP0"}]
            md_rep = v2r.render_v02_report_from_rows(fake_rows, st_rep)
            self.assertIn("| `d1` | `KNOWN` | `ORACLE_DISPUTED` |", md_rep)
            self.assertIn("| `d1` | `KNOWN` | `XYCE_NGSPICE_DISCREPANCY` | `default-np1`: `QUARANTINED_STEP0`; tight-tol", md_rep)
            self.assertIn("| `d2` | `UNSEEN` | `XYCE_NGSPICE_DISCREPANCY` | `default-np1`: latest attempt `1` aborted; tight-tol", md_rep)

            # 4. _run_xyce_tight_tiebreakers: step0_quarantined overrides stale DUAL_ORACLE_VERIFIED on resume!
            r_tq = v2r.V02Runner(
                m, inputs_dir=root, output_dir=out, run_id="r2-tq", instance_id="i-q", boot_id="b-q",
                exec_wrapper_path=wrapper, verify_inputs=False, enforce_swap_zero=False,
                specs={"ngspice-47": specs["ngspice-47"], "xyce": specs["xyce"]},
                slots_by_engine={"ngspice-47": ["klu-1e-4"], "xyce": ["default-np1"]},
                run_container_fn=ok_run,
            )
            u0 = dict(m["cohorts"]["cohort_b_unseen"][0], cohort="UNSEEN")
            r_tq.page2_xyce_tight_diag[u0["id"]] = {"verdict": "DUAL_ORACLE_VERIFIED", "status": "PASS"}
            r_tq.step0_quarantined[("xyce", "reltol-3e-5", u0["id"])] = "newly quarantined"
            r_tq._run_xyce_tight_tiebreakers([u0])
            self.assertEqual(r_tq.page2_xyce_tight_diag[u0["id"]]["verdict"], "SINGLE_ORACLE_NGSPICE")
            self.assertEqual(r_tq.page2_xyce_tight_diag[u0["id"]]["status"], "QUARANTINED_STEP0")

            # 5. merge_v02_run_dirs rejects conflicting anchor selection AND missing ref_basis_sha256!
            d_a = Path(tmp) / "m_a"
            d_b = Path(tmp) / "m_b"
            d_a.mkdir()
            d_b.mkdir()
            st_a = {
                "run_id": "vm-a", "manifest_sha256": "aa" * 32, "ref_basis_sha256": "bb" * 32,
                "admissions": {}, "selections": {"ngspice-47": {"setting": "klu-1e-4"}, "xyce": {"setting": "default-np1"}},
            }
            st_b = {
                "run_id": "vm-b", "manifest_sha256": "aa" * 32, "ref_basis_sha256": "bb" * 32,
                "admissions": {}, "selections": {"ngspice-47": {"setting": "sparse-1e-4"}, "zams": {"setting": "default"}},
            }
            (d_a / "v02_state.json").write_text(json.dumps(st_a))
            (d_b / "v02_state.json").write_text(json.dumps(st_b))
            with self.assertRaisesRegex(ValueError, "conflicting anchor selection"):
                v2r.merge_v02_run_dirs([d_a, d_b], require_complete=False)
            st_b["selections"]["ngspice-47"] = {"setting": "klu-1e-4"}
            st_b.pop("ref_basis_sha256")
            (d_b / "v02_state.json").write_text(json.dumps(st_b))
            with self.assertRaisesRegex(ValueError, "missing ref_basis_sha256"):
                v2r.merge_v02_run_dirs([d_a, d_b], require_complete=False)
            st_b["ref_basis_sha256"] = "bb" * 32
            st_b["selections"].pop("ngspice-47")
            (d_b / "v02_state.json").write_text(json.dumps(st_b))
            with self.assertRaisesRegex(ValueError, "missing anchor selection"):
                v2r.merge_v02_run_dirs([d_a, d_b], require_complete=False)

            # 6. allow_manifest_refresh=True merges distinct manifest_sha256 dirs sharing ref_basis_sha256,
            # while still failing closed on ref_basis_sha256 mismatch or per-dir row manifest mismatch.
            st_b["selections"]["ngspice-47"] = {"setting": "klu-1e-4"}
            st_b["manifest_sha256"] = "cc" * 32
            (d_a / "complete.done").write_text("aa" * 32 + "\n")
            (d_b / "complete.done").write_text("cc" * 32 + "\n")
            (d_b / "v02_state.json").write_text(json.dumps(st_b))
            (d_a / "s2_a.json").write_text(json.dumps({"run_id": "vm-a", "manifest_sha256": "aa" * 32, "stage": 2, "engine_id": "xyce", "deck_id": "d1", "setting": "default-np1", "status": "PASS"}))
            (d_b / "s2_b.json").write_text(json.dumps({"run_id": "vm-b", "manifest_sha256": "cc" * 32, "stage": 2, "engine_id": "zams", "deck_id": "d1", "setting": "default", "status": "PASS"}))
            with self.assertRaisesRegex(ValueError, "manifest_sha256 mismatch"):
                v2r.merge_v02_run_dirs([d_a, d_b], require_complete=True, allow_manifest_refresh=False)
            mr, mst, _ = v2r.merge_v02_run_dirs([d_a, d_b], require_complete=True, allow_manifest_refresh=True)
            self.assertEqual(len(mr), 2)
            self.assertEqual(mst["manifest_sha256"], "MIXED_MINOR_REFRESH")
            self.assertEqual(mst["manifest_sha256_by_run_id"], {"vm-a": "aa" * 32, "vm-b": "cc" * 32})
            (d_b / "s2_b.json").write_text(json.dumps({"run_id": "vm-b", "manifest_sha256": "aa" * 32, "stage": 2, "engine_id": "zams", "deck_id": "d1", "setting": "default", "status": "PASS"}))
            with self.assertRaisesRegex(ValueError, "row manifest_sha256 mismatch"):
                v2r.merge_v02_run_dirs([d_a, d_b], require_complete=True, allow_manifest_refresh=True)
            (d_b / "s2_b.json").write_text(json.dumps({"run_id": "vm-b", "manifest_sha256": "cc" * 32, "stage": 2, "engine_id": "zams", "deck_id": "d1", "setting": "default", "status": "PASS"}))
            st_b["ref_basis_sha256"] = "dd" * 32
            (d_b / "v02_state.json").write_text(json.dumps(st_b))
            with self.assertRaisesRegex(ValueError, "ref_basis_sha256 mismatch"):
                v2r.merge_v02_run_dirs([d_a, d_b], require_complete=True, allow_manifest_refresh=True)


if __name__ == "__main__":
    unittest.main()
