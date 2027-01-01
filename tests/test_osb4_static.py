# SPDX-License-Identifier: Apache-2.0
"""Destructive & real-world unit tests for osb/4 static auditor (osb/static_audit.py)."""
from __future__ import annotations

import hashlib
from pathlib import Path
import tempfile
import unittest

from osb.static_audit import audit_spice_deck, parse_spice_number, render_static_audit_md


class TestOsb4StaticAudit(unittest.TestCase):
    def _write(self, d: Path, name: str, content: str) -> Path:
        p = d / name
        p.write_text(content, encoding="utf-8")
        return p

    def test_parse_spice_number(self) -> None:
        self.assertAlmostEqual(parse_spice_number("1.5u"), 1.5e-6)
        self.assertAlmostEqual(parse_spice_number("2meg"), 2e6)
        self.assertAlmostEqual(parse_spice_number("10m"), 1e-2)
        self.assertAlmostEqual(parse_spice_number("150000u"), 0.15)
        self.assertIsNone(parse_spice_number("{w_param}"))

    def test_clean_sky130_rc_pex_core(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            p = self._write(
                Path(td),
                "inv_rc.spice",
                """* Clean SKY130 RC-PEX inverter
.subckt inv_rc vdd vss in out
R1 in in_g 50
C1 in_g vss 2f
X0 out_d in_g vdd vdd sky130_fd_pr__pfet_01v8 w=1u l=0.15u
X1 out_d in_g vss vss sky130_fd_pr__nfet_01v8 w=0.5u l=0.15u
R2 out_d out 40
C2 out vss 3f
.ends inv_rc
""",
            )
            res = audit_spice_deck(p, pdk="sky130")
            self.assertEqual(res["disposition"], "CORE")
            self.assertEqual(res["dead_cap_island_count"], 0)
            self.assertEqual(res["floating_active_gate_count"], 0)
            self.assertFalse(res["has_floating_active_gate"])
            self.assertEqual(len(res["closure_sha256"]), 64)

    def test_negative_cap_does_not_crash_and_counts_both_pos_and_kv(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            p = self._write(
                Path(td),
                "negcap.sp",
                """* Negative parasitic caps (must not UnboundLocalError!)
Vdd vdd 0 1.8
R1 vdd out 1k
C1 out 0 -0.5f
C2 out 0 c=-1.2f
.end
""",
            )
            res = audit_spice_deck(p, pdk="sky130")
            self.assertEqual(res["disposition"], "CORE")
            self.assertEqual(res["negative_cap_count"], 2)

    def test_kpex_dollar_pipe_escape_not_truncated(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            p = self._write(
                Path(td),
                "kpex_inv.spice",
                """* KPEX escaped hierarchical nodes
.subckt inv vdd vss inp outp
X0 outp $|hier_g vdd vdd sg13_lv_nmos w=1u l=0.13u
R1 inp $|hier_g 25
R2 vdd outp 1k
C1 \\$sub_cap vss 1f
.ends inv
""",
            )
            res = audit_spice_deck(p, pdk="ihp-sg13g2")
            self.assertTrue(res["has_kpex_escapes"])
            # X0 was NOT truncated at `$|hier_g`, AND `\$sub_cap` is properly caught as dead cap island!
            self.assertEqual(res["disposition"], "QUARANTINE_DEAD_CAP_ISLAND")
            self.assertEqual(res["dead_cap_island_count"], 1)
            self.assertEqual(res["syntax_errors"], [])

    def test_magic_dead_cap_island_quarantined_without_editing(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            netlist = """* IHP Magic RC-PEX with unlabelled cap-only AND isolated RC islands
.subckt lna vdd vss inp outp
X0 outp inp vss vss sg13_lv_nmos w=2u l=0.13u
Rload vdd outp 1k
Cdead1 a_10_20# vss 1.2f
Cdead2 a_10_20# outp 0.3f
Riso m2_1# m2_2# 12
Ciso1 m2_1# vss 0.5f
Ciso2 m2_2# vdd 0.4f
.ends lna
"""
            p = self._write(Path(td), "ihp_magic_floating.spice", netlist)
            before_sha = hashlib.sha256(p.read_bytes()).hexdigest()
            res = audit_spice_deck(p, pdk="ihp-sg13g2")
            after_sha = hashlib.sha256(p.read_bytes()).hexdigest()

            self.assertEqual(before_sha, after_sha)
            self.assertEqual(res["disposition"], "QUARANTINE_DEAD_CAP_ISLAND")
            self.assertEqual(res["dead_cap_island_count"], 2)

    def test_og_ldo_floating_active_gate_and_rc_probe_check(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            p = self._write(
                Path(td),
                "og_ldo_tb.sp",
                """* TinyTapeout og-ldo-c-pex style unused MOS gate pin
.subckt tt_ldo vdd vss ui_in_2 vout
Rgate ui_in_2 g_int 50
Xunused mid g_int vss vss sky130_fd_pr__nfet_01v8 w=0.5u l=0.15u
Rpull vdd mid 10k
Cpar ui_in_2 vss 1.5f
Xpass vout vdd vdd vdd sky130_fd_pr__pfet_01v8 w=10u l=0.15u
Rload vout vss 1k
.ends tt_ldo

Vdd vdd 0 1.8
Xldo vdd 0 floating_ui_in_2 vout tt_ldo
.tran 1n 100n
.end
""",
            )
            res = audit_spice_deck(p, pdk="sky130", probe_nodes=["vout"])
            self.assertEqual(res["disposition"], "CORE")
            self.assertTrue(res["has_floating_active_gate"])

            # Probing the RC-connected node on the floating gate component MUST be rejected!
            res_bad = audit_spice_deck(p, pdk="sky130", probe_nodes=["floating_ui_in_2"])
            self.assertEqual(res_bad["disposition"], "REJECTED_SYNTAX")

            # Probing a non-existent node MUST be rejected!
            res_unk = audit_spice_deck(p, pdk="sky130", probe_nodes=["does_not_exist"])
            self.assertEqual(res_unk["disposition"], "REJECTED_SYNTAX")

    def test_high_z_switched_rc_filtered_and_floating_sources_not_grounded(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            p = self._write(
                Path(td),
                "sh_rc.sp",
                """* RC-filtered switched-capacitor sample-and-hold cell
Vdd vdd 0 1.8
Vclk clk 0 PULSE(0 1.8 0 1n 1n 10n 20n)
Vin vin 0 0.9
Xsw vin clk vsw 0 sky130_fd_pr__nfet_01v8 w=1u l=0.15u
Rpar vsw vhold 20
Chold vhold 0 100f
.end
""",
            )
            res = audit_spice_deck(p, pdk="sky130")
            self.assertEqual(res["disposition"], "CORE")
            self.assertTrue(res["has_high_z_switched"])

            # Floating passive R/L island (unconnected to ground 0) is rejected!
            p_rl = self._write(
                Path(td),
                "float_rl.sp",
                """* Disconnected passive resistor network
Vdd vdd 0 1.8
Rmain vdd 0 1k
Rfloat f1 f2 100
.end
""",
            )
            res_rl = audit_spice_deck(p_rl, pdk="sky130")
            self.assertEqual(res_rl["disposition"], "REJECTED_SYNTAX")
            self.assertEqual(res_rl["floating_passive_rl_count"], 1)

    def test_rejects_nested_subckt_dup_subckt_expr_shunt_and_empty_deck(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            p_nest = self._write(
                d,
                "nested.sp",
                """* Nested subckt must be rejected
.subckt outer a b
.subckt inner x y
R1 x y 1k
.ends inner
X1 a b inner
.ends outer
""",
            )
            self.assertEqual(audit_spice_deck(p_nest)["disposition"], "REJECTED_SYNTAX")

            p_shunt = self._write(
                d,
                "expr_shunt.sp",
                """* Unevaluable shunt expression inside subckt fails closed
.subckt foo vdd vss
.options rshunt={R_SHUNT}
R1 vdd vss 1k
.ends foo
""",
            )
            self.assertEqual(audit_spice_deck(p_shunt)["disposition"], "REJECTED_SYNTAX")

            p_empty = self._write(d, "empty.sp", "* Empty deck\n.end\n")
            self.assertEqual(audit_spice_deck(p_empty)["disposition"], "REJECTED_SYNTAX")

            # Legitimate user subckt starting with `__` MUST still be audited (not skipped as placeholder!)
            p_dunder = self._write(
                d,
                "dunder_shunt.sp",
                """* Legitimate __helper subckt containing illegal rshunt must still be caught!
.subckt __helper a b
.options rshunt=1e8
R1 a b 1k
.ends __helper
V1 v 0 1.8
X1 v 0 __helper
.end
""",
            )
            self.assertEqual(audit_spice_deck(p_dunder)["disposition"], "REJECTED_SYNTAX")

            p_3pin = self._write(
                d,
                "ihp_3pin_rhigh.sp",
                """* Valid IHP 3-pin rhigh with cap on substrate pin (must NOT false-positive dead cap!)
.subckt rblk a b sub
Xr1 a b sub rhigh w=0.5u l=5u
Csub sub 0 2f
.ends rblk
V1 in 0 1.2
X0 in 0 0 rblk
.end
""",
            )
            r3 = audit_spice_deck(p_3pin, pdk="ihp-sg13g2")
            self.assertEqual(r3["disposition"], "CORE")
            self.assertEqual(r3["dead_cap_island_count"], 0)

    def test_ihp_nmoscl_esd_and_sky130_bare_micron_dims(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            p_esd = self._write(
                d,
                "esd_lna.spice",
                """* IHP 2-terminal ESD clamp nmoscl_2 must NOT be misclassified as 4-pin MOS
.subckt lna vdd vss inp outp
X0 outp inp vss vss sg13_lv_nmos w=2u l=0.13u
Xesd vdd vss nmoscl_2
Rload vdd outp 1k
.ends lna
""",
            )
            r_esd = audit_spice_deck(p_esd, pdk="ihp-sg13g2")
            self.assertEqual(r_esd["disposition"], "CORE")
            self.assertEqual(r_esd["syntax_errors"], [])

            p_sky = self._write(
                d,
                "sky_bare_um.spice",
                """* SKY130 bare dimensionless microns (valid) vs corrupt explicit l=150000u (rejected)
.subckt inv vdd vss in out
X0 out in vdd vdd sky130_fd_pr__pfet_01v8 w=1.5 l=0.15
X1 out in vss vss sky130_fd_pr__nfet_01v8 w=0.55 l=0.15
.ends inv
""",
            )
            self.assertEqual(audit_spice_deck(p_sky, pdk="sky130")["disposition"], "CORE")

            p_corrupt = self._write(
                d,
                "sky_corrupt.spice",
                """* Magic double-scaled explicit u suffix (l=150000u = 15cm!)
.subckt bad vdd vss in out
X0 out in vss vss sky130_fd_pr__nfet_01v8 w=100000u l=150000u
.ends bad
""",
            )
            self.assertEqual(audit_spice_deck(p_corrupt, pdk="sky130")["disposition"], "REJECTED_SYNTAX")

    def test_render_static_audit_md(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            p1 = self._write(d, "a.sp", "* A\nV1 v 0 1.8\nR1 v 0 1k\n.end\n")
            p2 = self._write(d, "b.sp", "* B\nV1 v 0 1.8\nR1 v 0 1k\nC1 iso 0 1f\n.end\n")
            recs = [audit_spice_deck(p1, deck_id="clean_a"), audit_spice_deck(p2, deck_id="quar_b")]
            md = render_static_audit_md(recs, suite_id="test-osb4")
            self.assertIn("`CORE`", md)
            self.assertIn("`QUARANTINE_DEAD_CAP_ISLAND`", md)


if __name__ == "__main__":
    unittest.main()
