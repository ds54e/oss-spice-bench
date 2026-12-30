import hashlib
import io
import json
from pathlib import Path
import re
import shutil
import subprocess
import tarfile
import tempfile
import unittest
from unittest.mock import patch

import bench
import fetch


def template():
    return json.loads(Path("manifest.json").read_text())


def fixture():
    m = template()
    for decks in m["cohorts"].values():
        for deck in decks:
            deck.pop("extra_includes", None)
            deck["domain"] = "analog"
            deck["recipe"] = dict(analysis="sim", stimulus="{asset}", nodes=20, pex=False,
                                  stop_s=1, tmax_s=.01, intervals=100, score={"vectors": ["v(x)"]})
    return m


def archive_bytes(name, kind=tarfile.REGTYPE):
    stream = io.BytesIO()
    with tarfile.open(fileobj=stream, mode="w") as tar:
        info = tarfile.TarInfo(name)
        info.type = kind
        info.linkname = "../escaped" if kind in (tarfile.SYMTYPE, tarfile.LNKTYPE) else ""
        info.size = 2 if kind == tarfile.REGTYPE else 0
        tar.addfile(info, io.BytesIO(b"TT"))
    return stream.getvalue()


class Fetch(unittest.TestCase):
    def test_ngspice_build_date_pinned_after_configure_before_make(self):
        docker = Path("Dockerfile").read_text()
        build = docker.split("./configure ", 1)[1].split("&& make ", 1)[0]
        header = "src/include/ngspice/config.h"
        guard = "&& grep -q '^#define NGSPICEBUILDDATE ' " + header
        pin = "&& sed -i 's|^#define NGSPICEBUILDDATE .*|#define NGSPICEBUILDDATE \"pinned\"|' " + header
        self.assertLess(build.index(guard), build.index(pin))

    def test_frozen_offline(self):
        m = template()
        with patch("fetch.urlopen", side_effect=AssertionError):
            self.assertEqual(fetch.validate_manifest(m), "FROZEN_READY")
            self.assertEqual(len(list(fetch.assets(m))), 14)
            m["frozen"] = False
            self.assertEqual(fetch.validate_manifest(m), "UNPINNED_TEMPLATE")
            with self.assertRaises(ValueError):
                fetch.fetch(m, ".")

    def test_freeze_requires_both_image_digests(self):
        m = template()
        docker = Path("Dockerfile").read_text()
        digests = re.findall(r"@sha256:[a-f0-9]{64}", docker)
        self.assertEqual(len(digests), 2)
        for digest in digests:
            for change in ("", digest[:-1], digest+"z"):
                with patch.object(Path, "read_text", return_value=docker.replace(digest, change)):
                    with self.assertRaisesRegex(ValueError, "Dockerfile"):
                        fetch.validate_manifest(m)

    def test_native_osdi(self):
        m = template()
        docker = Path("Dockerfile").read_text()
        self.assertNotIn("ZAMS_OSDI_", docker)
        build = docker.index("python3 /build/osdi_build/prepare_bsim4_ecl.py "
                             "/build/osdi_src /usr/local/lib/bsim4_ecl.osdi")
        self.assertIn("ng.tgz /build/osdi_src/tarballs/ngspice-47.tar.gz", docker[:build])
        osdi = m["simulators"]["zams"]["osdi"]
        self.assertIn(osdi["commit"], docker[:build])
        self.assertEqual(len(osdi["inputs"]), 3)
        for item in osdi["inputs"]:
            self.assertIn(item["sha256"], docker[:build])
            with patch.dict(item, sha256=fetch.NG_SHA), self.assertRaisesRegex(ValueError, "OSDI"):
                fetch.validate_manifest(m)
        osdi["inputs"].pop()
        with self.assertRaisesRegex(ValueError, "OSDI"):
            fetch.validate_manifest(m)

    def test_bsim4_license_provenance(self):
        m = template()
        sims = m["simulators"]
        osdi = sims["zams"]["osdi"]
        self.assertTrue(fetch.valid_license("ECL-2.0"))
        self.assertEqual(osdi["spdx_license"], "ECL-2.0")
        for source in (sims["ngspice-47"], osdi):
            self.assertEqual(source["model_licenses"], ["ECL-2.0"])
            self.assertIn("BSIM4 4.8.3", source["license_notes"])
        expected = {"prepare_bsim4_ecl.py": "Apache-2.0", "bsim4_ecl.sha256": "ECL-2.0",
                    "osdi.h": "MPL-2.0"}
        assets = dict(fetch.assets(m))
        for item in osdi["inputs"]:
            name = item["name"]
            self.assertEqual(item["spdx_license"], expected[name])
            self.assertTrue(item["source_note"])
            self.assertEqual(assets[name]["spdx_license"], expected[name])
            self.assertTrue(assets[name]["license_verified"])
            with patch.dict(item, spdx_license="NOASSERTION"), self.assertRaisesRegex(ValueError, "SPDX"):
                fetch.validate_manifest(m)
            with patch.dict(item, license_verified=False), self.assertRaisesRegex(ValueError, "incomplete"):
                fetch.validate_manifest(m)
            del item["spdx_license"]
            self.assertEqual(dict(fetch.assets(m))[name]["spdx_license"], "ECL-2.0")

    def test_frozen_roster(self):
        m = template()
        a, b = (m["cohorts"][key] for key in fetch.GROUPS)
        self.assertEqual([d["id"] for d in a], ["jku-cdac-12b-pex", "jku-adc-bridge", "embelon-opamp-pex"])
        self.assertEqual([d["id"] for d in b], ["openram-1k-sram", "tt09-tdc-rc-pex",
                                                "caravel-ring-osc"])
        self.assertCountEqual([d["id"] for d in m["rejected_candidates"]],
                              ["embelon-cold", "embelon-schematic", "hd-adder32",
                               "comparator-pex", "jku-sar-rc-pex", "jku-sar-c-pex",
                               "openfasoc-pmu-6stage", "tinywhisper-iq-modulator-pex"])
        pmu, iq = m["rejected_candidates"][-2:]
        self.assertEqual(pmu["id"], "openfasoc-pmu-6stage")
        self.assertIn("ngspice-47 Stage-0 reference convergence at reltol <= 1e-4", pmu["reason"])
        self.assertIn("both with and without uic and with series supply resistance", pmu["reason"])
        self.assertEqual(iq["id"], "tinywhisper-iq-modulator-pex")
        self.assertIn("250 MHz post-layout parasitic limit-cycle oscillation", iq["reason"])
        self.assertIn("~240 mV phase-dependent reference divergence between trap and gear2", iq["reason"])
        for d, count in zip(a+b, [125, 60, 8, 123, 12, 31], strict=True):
            text = re.sub(r"\n\+", " ", d["recipe"]["stimulus"])
            instance, = [line.split() for line in text.splitlines() if line.startswith("X")]
            self.assertEqual(len(instance)-2, count)
        for d in a+b:
            self.assertEqual(d["spdx_license"], "Apache-2.0")
            self.assertTrue(d["license_verified"])
        for k in ("repository", "url", "source", "commit", "sha256"):
            b[0][k] = a[0][k]
        with self.assertRaisesRegex(ValueError, "overlap"):
            fetch.validate_manifest(m)

    def test_frozen_cdac_and_bridge(self):
        m = template()
        cdac, bridge, _ = m["cohorts"]["cohort_a_known"]
        recipe = cdac["recipe"]
        self.assertEqual(cdac["domain"], "analog")
        self.assertTrue(recipe["uic"])
        self.assertEqual((recipe["stop_s"], recipe["tmax_s"], recipe["intervals"]),
                         (1.5e-6, 5e-10, 2000))
        self.assertEqual(recipe["score"], {"vectors": ["v(ctop)"]})
        self.assertEqual(bridge["domain"], "switching")
        recipe = bridge["recipe"]
        self.assertFalse(recipe.get("uic", False))
        self.assertEqual((recipe["stop_s"], recipe["tmax_s"]), (3e-7, 1e-10))
        self.assertEqual(recipe["score"], {"vectors": ["v(dat_o)"], "tclk_s": 1e-8,
                                           "sample_times": [ns / 1e9 for ns in range(35, 186, 10)]})

    def test_frozen_tdc_rc_pex(self):
        tdc = template()["cohorts"]["cohort_b_unseen"][1]
        self.assertEqual(tdc["domain"], "switching")
        self.assertEqual(tdc["repository"], "https://github.com/13hihi31/tt09-analog-tdc")
        self.assertEqual(tdc["source"], "mag/tdc.sim.spice")
        self.assertEqual(tdc["commit"], "2745ca9466a5e1534607b49472c43050cfd46035")
        self.assertEqual(tdc["url"], "https://raw.githubusercontent.com/13hihi31/tt09-analog-tdc/"
                         +tdc["commit"]+"/"+tdc["source"])
        self.assertEqual(tdc["sha256"], "a0375ba77815f818d7375578834db4232c1ceccd6256fbe3a82d84ef271b6ad7")
        recipe = tdc["recipe"]
        self.assertEqual((recipe["analysis"], recipe["nodes"], recipe["pex"]), ("sim", 5500, True))
        self.assertNotIn("uic", recipe)
        self.assertNotIn("intervals", recipe)
        self.assertEqual((recipe["stop_s"], recipe["tmax_s"]), (4e-7, 5e-11))
        self.assertEqual(recipe["stimulus"].splitlines(), [
            "{asset}", "Vdd vdd 0 1.8",
            "Vstart start 0 PULSE(0 1.8 2.0n 100p 100p 4.9n 10.0n)",
            "Vstop stop 0 PULSE(0 1.8 0.75n 100p 100p 4.9n 10.5n)",
            "Xtdc term_4 stop term_3 term_5 term_2 term_1 term_6 term_0 term_7 start 0 vdd tdc_parax",
            *[f"C{i} term_{i} 0 20f" for i in range(8)]])
        self.assertEqual(recipe["score"], {
            "vectors": [f"v(term_{i})" for i in range(8)],
            "tclk_s": 1e-8,
            "sample_times": [ps/1e12 for ps in range(9500, 400000, 10000)]})

    def test_extra_includes(self):
        m = template()
        ring = m["cohorts"]["cohort_b_unseen"][2]
        extra, = ring["extra_includes"]
        self.assertIn(extra["name"], dict(fetch.assets(m)))
        for change in (dict(sha256=None), dict(commit="main"), dict(license_verified=False),
                       dict(name="../include")):
            with patch.dict(extra, **change), self.assertRaises(ValueError):
                fetch.validate_manifest(m)
        for prefix in ("", "{extra_1}", "{extra_0}{extra_0}"):
            with patch.dict(ring["recipe"], stimulus=prefix+"{asset}"), self.assertRaises(ValueError):
                fetch.validate_manifest(m)
        with tempfile.TemporaryDirectory(dir=".") as directory:
            root = Path(directory)
            raw = root/ring["id"]
            raw.write_text(".subckt ring_osc2x13\n.ends\n.end\n")
            (root/(ring["id"]+".sp")).write_text(fetch.staged_deck(ring, raw))
            (root/extra["name"]).write_text("* verified library")
            deck = bench.deck_input(ring, "default", root)
            self.assertLess(deck.index("* verified library"), deck.index(".subckt"))
            self.assertNotIn("{extra", deck)
            self.assertEqual(deck.count("\n.end\n"), 1)
            self.assertIn(".save v(clockp0)", deck)
            with patch("fetch.assets", return_value=[(extra["name"], extra)]):
                with self.assertRaisesRegex(ValueError, "stale input"):
                    fetch.verify_staged(m, root, root/"osdi")

    def test_uic_requires_transient_boolean(self):
        d = fixture()["cohorts"]["cohort_a_known"][0]
        for value in (False, True):
            d["recipe"]["uic"] = value
            fetch.validate_recipe(d)
        for analysis, value in (("sim", 1), ("sim", "false"), ("sim", None),
                                ("op", True), ("dc", False)):
            d["recipe"].update(analysis=analysis, uic=value)
            with self.subTest(analysis=analysis, value=value), self.assertRaisesRegex(ValueError, "uic"):
                fetch.validate_recipe(d)

    def test_transient_current_vectors(self):
        d = fixture()["cohorts"]["cohort_a_known"][0]
        for score in ({"vectors": ["i(vdd)"]}, {"vectors": ["vdd#branch"]},
                      {"vectors": ["supply"], "currents": ["supply"]}):
            d["recipe"].update(analysis="sim", score=score)
            with self.assertRaisesRegex(ValueError, "transient current"):
                fetch.validate_recipe(d)
            d["recipe"]["analysis"] = "op"
            fetch.validate_recipe(d)

    def test_spdx(self):
        for value in ("", None, "MIT OR unknown", "BSD", "CC-BY-NC-4.0", "NOASSERTION"):
            m = template()
            m["cohorts"]["cohort_a_known"][0]["spdx_license"] = value
            with self.assertRaises(ValueError):
                fetch.validate_manifest(m)

    def test_missing_and_unpinned(self):
        for change in (dict(commit="main"), dict(commit=None), dict(sha256="z"*64),
                       dict(sha256=None), dict(url="http://localhost"), dict(license_verified=False)):
            m = fixture()
            m["cohorts"]["cohort_b_unseen"][1].update(change)
            with self.assertRaises(ValueError):
                fetch.validate_manifest(m)
        m = template()
        del m["simulators"]["zams"]["sha256"]
        with self.assertRaises((KeyError, ValueError)):
            fetch.validate_manifest(m)

    def test_balance_log_and_numerical_locks(self):
        for mutate in (lambda m: m["cohorts"]["cohort_b_unseen"].clear(),
                       lambda m: m["cohorts"]["cohort_a_known"].pop(),
                       lambda m: m["accuracy_gates"]["analog"].update(peak_v=.2),
                       lambda m: m["step0_parity"].update(grid_points=10),
                       lambda m: m["passives"].pop("cap_var_lvt"),
                       lambda m: m["pdk"].update(mc_mm_switch=1),
                       lambda m: m["rejected_candidates"].append({"id": "x", "reason": ""}),
                       lambda m: m["simulators"]["xyce"].update(status="UNSUPPORTED")):
            m = template()
            mutate(m)
            with self.assertRaises(ValueError):
                fetch.validate_manifest(m)

    def test_download(self):
        data = b"example"
        for ok in (False, True):
            with tempfile.TemporaryDirectory(dir=".") as root:
                f = Path(root)/"data"
                response = io.BytesIO(data)
                response.geturl = lambda: "https://example.org/file"
                asset = dict(url=response.geturl(), sha256=hashlib.sha256(data).hexdigest() if ok else "")
                with patch("fetch.urlopen", return_value=response):
                    if ok:
                        fetch.download(asset, f)
                        self.assertEqual(f.read_bytes(), data)
                    else:
                        with self.assertRaises(ValueError):
                            fetch.download(asset, f)
                        self.assertFalse(list(Path(root).iterdir()))

    def test_mc(self):
        ok = ".param mc_mm_switch=0 MC_PR_SWITCH = 0.0"
        fetch.check_mc(ok+"\n* mc_mm_switch=1")
        for bad in (ok+"\n.param mc_pr_switch=1", ok+"1", "*"+ok, "mc_pr_switch=0"):
            with self.assertRaises(ValueError):
                fetch.check_mc(bad)

    def test_rewrite(self):
        raw = '.lib "/home/me/pdks/sky130A/libs.tech/ng.spice" tt\n.inc /p/sky130B/libs.ref/a.sp'
        clean = '.lib "$PDK_ROOT/$PDK/libs.tech/ng.spice" tt\n.inc $PDK_ROOT/$PDK/libs.ref/a.sp'
        self.assertEqual(fetch.rewrite_openram(raw), clean)
        self.assertEqual(fetch.rewrite_openram(clean), clean)
        volare = '.include "/x/volare/sky130/versions/abc/sky130A/libs.tech/ng/model.sp"'
        self.assertEqual(fetch.rewrite_openram(volare), '.include "$PDK_ROOT/$PDK/libs.tech/ng/model.sp"')

    def test_archive_traversal_and_links(self):
        with tempfile.TemporaryDirectory(dir=".") as directory:
            archive = Path(directory)/"pdk.tar"
            for name, kind in (("sky130A/../escaped", tarfile.REGTYPE),
                               ("sky130A/dir/../file", tarfile.REGTYPE),
                               ("/sky130A/file", tarfile.REGTYPE),
                               ("sky130A/link", tarfile.SYMTYPE), ("sky130A/link", tarfile.LNKTYPE),
                               ("sky130A/fifo", tarfile.FIFOTYPE)):
                archive.write_bytes(archive_bytes(name, kind))
                with self.subTest(name=name, kind=kind), self.assertRaisesRegex(ValueError, "unsafe"):
                    fetch.extract_pdk(archive, "sky130A", Path(directory)/"target")
                self.assertFalse((Path(directory)/"escaped").exists())

    @unittest.skipUnless(shutil.which("zstd"), "requires zstd")
    def test_multi_archive_zstd(self):
        with tempfile.TemporaryDirectory(dir=".") as directory:
            root = Path(directory)
            paths = [root/item["name"] for item in template()["pdk"]["archives"]]
            model = "libs.ref/sky130_fd_pr/spice/model.spice"
            for path, name in zip(paths, (fetch.TT_LIBRARY, model)):
                path.write_bytes(subprocess.check_output(["zstd", "-c"], input=archive_bytes("sky130A/"+name)))
            fetch.extract_pdk(paths[::-1], "sky130A", root/"sky130A")
            for name in (fetch.TT_LIBRARY, model):
                self.assertEqual((root/"sky130A"/name).read_bytes(), b"TT")
            with self.assertRaisesRegex(ValueError, "missing TT library"):
                fetch.extract_pdk(paths[1:], "sky130A", root/"missing")

    def test_archive_pins(self):
        m = template()
        archives = m["pdk"]["archives"]
        for entry in archives:
            with patch.dict(entry, sha256=None), self.assertRaises(ValueError):
                fetch.validate_manifest(m)
        archives.pop()
        with self.assertRaisesRegex(ValueError, "archives"):
            fetch.validate_manifest(m)

    def test_zstd_failure_after_tar_end(self):
        with tempfile.TemporaryDirectory(dir=".") as directory, patch("fetch.subprocess.Popen") as popen:
            proc = popen.return_value.__enter__.return_value
            proc.stdout = io.BytesIO(archive_bytes("sky130A/"+fetch.TT_LIBRARY))
            proc.wait.return_value = 1
            with self.assertRaisesRegex(ValueError, "zstd failed"):
                fetch.extract_pdk(["common.tar.zst"], "sky130A", Path(directory)/"target")

    def test_fetch_checks_extra_include_contents(self):
        def stage(asset, target):
            target.write_text(".control\n" if target.name == "sky130_fd_sc_hd.spice" else "* deck\n")

        with tempfile.TemporaryDirectory(dir=".") as directory, patch("fetch.download", side_effect=stage):
            with self.assertRaisesRegex(ValueError, "model/subcircuit"):
                fetch.fetch(template(), directory)

    def test_no_gate_changes_in_recipes(self):
        for k, value in [("fraction", 2), ("dc", True), ("grid", [0, 1]), ("vdd", 5)]:
            m = fixture()
            m["cohorts"]["cohort_a_known"][0]["recipe"]["score"][k] = value
            with self.assertRaises(ValueError):
                fetch.validate_manifest(m)
