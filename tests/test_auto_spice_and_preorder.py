from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
import unittest

from kify.config import KifyConfig
from kify.datasheet_db import DatasheetDB
from kify.engine import VerificationEngine
from kify.kicad_parser import parse_kicad_pcb
from kify.models import BoardModel, BoardOutline, Component, KeepoutZone, Pin, TrackSegment
from kify.simulation import run_board_simulation
from kify.spice import (
    _sanitize_kicad_spice_netlist,
    build_behavioral_spice_netlist,
    run_automatic_board_spice,
)


class AutoSpiceAndPreOrderTests(unittest.TestCase):
    def test_sanitize_kicad_spice_netlist_handles_mounting_holes_and_unmodeled_parts(self):
        raw_kicad_spice = """* EESchema Netlist Version 1.1
V1 +24V 0 DC 24
R1 +24V out 10m 3W 1%
R2 out 0 10k 1%
D4 out 0 LED_Small
H3 _h3
U2 out 0 TPS54360DDA
J1 +24V 0 Conn_01x02
.end
"""
        cleaned = _sanitize_kicad_spice_netlist(raw_kicad_spice)
        self.assertIn("R1 +24V out 10m", cleaned)
        self.assertIn("D4 out 0 __kify_d_led", cleaned)
        self.assertNotIn("\nh3 _h3", cleaned.lower())
        self.assertIn("* [KiFy skipped mechanical/non-SPICE symbol] H3 _h3", cleaned)

    def test_keepout_floating_pin_bom_and_edge_clearance_checks(self):
        with TemporaryDirectory() as tmp:
            pcb_path = Path(tmp) / "antenna_board.kicad_pcb"
            pcb_path.write_text(
                """(kicad_pcb (version 20231014) (generator pcbnew)
                  (gr_rect (start 0 0) (end 40 40) (layer "Edge.Cuts"))
                  (net 0 "")
                  (net 1 "+3.3V")
                  (zone (net 0) (net_name "") (layer "F.Cu")
                    (keepout (tracks not_allowed) (vias not_allowed) (pads not_allowed) (copperpour not_allowed) (footprints not_allowed))
                    (polygon (pts (xy 10 10) (xy 20 10) (xy 20 20) (xy 10 20)))
                  )
                  (segment (start 12 12) (end 18 18) (width 0.2) (layer "F.Cu") (net 1))
                  (segment (start 0.1 5) (end 10 5) (width 0.2) (layer "F.Cu") (net 1))
                )""",
                encoding="utf-8",
            )

            cfg = KifyConfig()
            db = DatasheetDB(Path(tmp) / "datasheets")
            board = parse_kicad_pcb(pcb_path, db, cfg)
            board.project_design_rules["min_copper_edge_clearance"] = 0.5
            board.components["U1"] = Component(
                ref="U1",
                value="",
                footprint="SOIC-8",
                layer="F.Cu",
                x=30.0,
                y=30.0,
                category="mcu",
                pins=[Pin("1", "VDD", "power_in", "", role="vcc")],
            )

            results = VerificationEngine(board, db, cfg).run_all()
            by_rule = {r.rule_id: r for r in results}

            self.assertEqual(by_rule["PCB-KO-01"].severity, "FAIL")
            self.assertEqual(by_rule["PCB-DRC-04"].severity, "FAIL")
            self.assertEqual(by_rule["SCH-PIN-01"].severity, "FAIL")
            self.assertEqual(by_rule["BOM-01"].severity, "WARN")

    @unittest.skipUnless(shutil.which("ngspice"), "ngspice is not installed")
    def test_automatic_board_spice_synthesizes_and_verifies_rails(self):
        cfg = KifyConfig(sim_vin_v=24.0, sim_iload_a=2.0, rail_currents_a={"+5V": 0.5})
        board = BoardModel(
            file_path="demo.kicad_pcb",
            outline=BoardOutline(0.0, 0.0, 30.0, 30.0),
            rail_voltages={"+V_IN_MAIN": 24.0, "+5V": 5.0},
            power_nets={"+V_IN_MAIN", "+5V"},
            components={
                "U2": Component(
                    ref="U2",
                    value="TPS54360",
                    footprint="SOIC-8",
                    layer="F.Cu",
                    x=10.0,
                    y=10.0,
                    category="buck_regulator",
                    v_ref_override=0.8,
                    pins=[
                        Pin("2", "VIN", "power_in", "+V_IN_MAIN", role="vin"),
                        Pin("5", "FB", "input", "FB_5V", role="fb"),
                        Pin("7", "GND", "power_in", "GND", role="gnd"),
                    ],
                ),
                "R_TOP": Component(
                    ref="R_TOP",
                    value="52.3k",
                    footprint="0603",
                    layer="F.Cu",
                    x=12.0,
                    y=10.0,
                    category="resistor",
                    resistance_ohm=52300.0,
                    pins=[Pin("1", "", "passive", "+5V"), Pin("2", "", "passive", "FB_5V")],
                ),
                "R_BOT": Component(
                    ref="R_BOT",
                    value="10k",
                    footprint="0603",
                    layer="F.Cu",
                    x=14.0,
                    y=10.0,
                    category="resistor",
                    resistance_ohm=10000.0,
                    pins=[Pin("1", "", "passive", "FB_5V"), Pin("2", "", "passive", "GND")],
                ),
            },
        )

        netlist = build_behavioral_spice_netlist(board, cfg)
        self.assertIn("V_BUCK_u2", netlist)

        spice_res = run_automatic_board_spice(board, cfg)
        self.assertIsNotNone(spice_res)
        assert spice_res is not None
        self.assertAlmostEqual(spice_res.node_voltages_v["5v"], 4.98, places=1)

        snap = run_board_simulation(board, DatasheetDB(Path("nonexistent")), cfg)
        spice_checks = [r for r in snap.results if r.rule_id == "SPICE-01"]
        self.assertTrue(any(r.severity == "PASS" for r in spice_checks))


if __name__ == "__main__":
    unittest.main()