from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from kify.config import KifyConfig
from kify.engine import VerificationEngine
from kify.models import (
    BoardModel,
    Component,
    CopperZone,
    Pin,
    TrackSegment,
    Via,
    import_measured_csv,
)
from kify.netlist import apply_schematic_netlist, compare_board_netlist, load_schematic_netlist
from kify.physics import run_physics_simulation
from kify.schematic_parser import parse_kicad_schematic_hierarchy


class AdvancedFeaturesTests(unittest.TestCase):
    def test_hierarchical_schematic_parser_works_without_kicad_cli_and_normalizes_slash(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            root_sch = root / "top.kicad_sch"
            sub_sch = root / "mcu_core.kicad_sch"

            root_sch.write_text(
                """(kicad_sch (version 20231120) (generator eeschema)
                  (lib_symbols
                    (symbol "Device:R"
                      (symbol "R_1_1"
                        (pin passive line (at 0 0 0) (length 2.54) (name "~") (number "1"))
                        (pin passive line (at 0 -5.08 0) (length 2.54) (name "~") (number "2"))
                      )
                    )
                    (symbol "power:+3.3V" (power)
                      (symbol "+3.3V_0_1"
                        (pin power_in line (at 0 0 90) (length 0) (name "+3.3V") (number "1"))
                      )
                    )
                  )
                  (symbol (lib_id "power:+3.3V") (at 10 10 0) (unit 1)
                    (property "Reference" "#PWR01")
                    (property "Value" "+3.3V")
                  )
                  (wire (pts (xy 10 10) (xy 20 10)))
                  (symbol (lib_id "Device:R") (at 20 10 0) (unit 1)
                    (property "Reference" "R1")
                    (property "Value" "10k")
                  )
                  (wire (pts (xy 20 15.08) (xy 30 15.08)))
                  (sheet (at 40 10) (size 20 20)
                    (property "Sheetname" "MCU Core")
                    (property "Sheetfile" "mcu_core.kicad_sch")
                    (pin "GPIO_SIG" input (at 40 15.08 180))
                  )
                  (wire (pts (xy 30 15.08) (xy 40 15.08)))
                )""",
                encoding="utf-8",
            )

            sub_sch.write_text(
                """(kicad_sch (version 20231120) (generator eeschema)
                  (lib_symbols
                    (symbol "MCU:ESP32"
                      (symbol "ESP32_1_1"
                        (pin bidirectional line (at 0 0 0) (length 2.54) (name "GPIO2/ADC1") (number "5"))
                      )
                    )
                  )
                  (hierarchical_label "GPIO_SIG" (shape input) (at 10 20 0))
                  (wire (pts (xy 10 20) (xy 25 20)))
                  (symbol (lib_id "MCU:ESP32") (at 25 20 0) (unit 1)
                    (property "Reference" "U4")
                    (property "Value" "ESP32")
                  )
                )""",
                encoding="utf-8",
            )

            # Force CLI-free S-expression parser path
            with patch("kify.netlist.shutil.which", return_value=None):
                netlist = load_schematic_netlist(root_sch)

            self.assertEqual(len(netlist.hierarchical_sheets), 2)
            self.assertIn("/MCU Core/", netlist.hierarchical_sheets)
            self.assertEqual(netlist.net_by_pin["R1.1"], "+3.3V")
            self.assertEqual(netlist.net_by_pin["R1.2"], netlist.net_by_pin["U4.5"])

            # Verify {slash} in PCB net name matches '/' in schematic net name without false MISMATCH
            board = BoardModel(
                file_path="",
                components={
                    "U2": Component(
                        ref="U2",
                        value="TPS54360",
                        footprint="SOIC-8",
                        layer="F.Cu",
                        x=0.0,
                        y=0.0,
                        pins=[Pin("4", "RT/CLK", "input", "Net-(U2-RT{slash}CLK)")],
                    )
                },
            )
            board.schematic_netlist_source = str(root_sch)
            board.schematic_net_by_pin = {"U2.4": "Net-(U2-RT/CLK)"}
            self.assertEqual(compare_board_netlist(board), [])

    def test_zone_stitched_dc_ir_drop_via_ampacity_diff_pair_and_clearance(self):
        cfg = KifyConfig(
            sim_vin_v=48.0,
            sim_iload_a=4.0,
            rail_currents_a={"+3.3V": 1.0, "+48V": 4.0},
            enforce_ipc_clearance=True,
        )
        board = BoardModel(
            file_path="",
            copper_layers=["F.Cu", "B.Cu"],
            copper_thickness_mm={"F.Cu": 0.035, "B.Cu": 0.035},
            rail_voltages={"+3.3V": 3.3, "+48V": 48.0},
            power_nets={"+3.3V", "+48V"},
            components={
                "L2": Component(
                    ref="L2",
                    value="4.7uH",
                    footprint="IND",
                    layer="F.Cu",
                    x=0.0,
                    y=0.0,
                    category="inductor",
                    pins=[Pin("1", "1", "passive", "+3.3V", x=0.0, y=0.0, layer="F.Cu")],
                ),
                "U4": Component(
                    ref="U4",
                    value="MCU",
                    footprint="QFN",
                    layer="F.Cu",
                    x=20.0,
                    y=0.0,
                    category="mcu",
                    pins=[Pin("3", "3V3", "power_in", "+3.3V", role="vcc", x=20.0, y=0.0, layer="F.Cu")],
                ),
            },
            tracks=[
                # +3.3V segment near U4 bridged to L2 via copper zone pour
                TrackSegment("+3.3V", "F.Cu", 0.25, (15.0, 0.0), (20.0, 0.0), length_mm=5.0),
                # USB differential pair on F.Cu
                TrackSegment("USB_D+", "F.Cu", 0.20, (0.0, 5.0), (25.0, 5.0), length_mm=25.0),
                TrackSegment("USB_D-", "F.Cu", 0.20, (0.0, 5.35), (25.0, 5.35), length_mm=25.0),
                # High-voltage +48V track too close (0.08 mm gap) to GND track
                TrackSegment("+48V", "F.Cu", 0.30, (0.0, 10.0), (15.0, 10.0), length_mm=15.0),
                TrackSegment("GND", "F.Cu", 0.30, (0.0, 10.38), (15.0, 10.38), length_mm=15.0),
            ],
            vias=[
                Via(x=10.0, y=0.0, size_mm=0.5, drill_mm=0.2, layers=("F.Cu", "B.Cu"), net="+48V"),
            ],
            zones=[
                CopperZone(
                    net="+3.3V",
                    layer="F.Cu",
                    points=[(-2.0, -2.0), (22.0, -2.0), (22.0, 2.0), (-2.0, 2.0)],
                )
            ],
        )

        run_physics_simulation(board, cfg)

        # Zone-stitched IR drop on +3.3V must be a small realistic millivolt drop, never gigavolts
        self.assertIn("+3.3V", board.rail_ir_drop_v)
        self.assertLess(board.rail_ir_drop_v["+3.3V"], 0.2)

        # Differential pair detected and calculated
        self.assertEqual(len(board.diff_pair_results), 1)
        self.assertAlmostEqual(board.diff_pair_results[0].spacing_mm, 0.15, places=2)

        # High-voltage clearance violation detected
        self.assertEqual(len(board.clearance_violations), 1)
        self.assertEqual(board.clearance_violations[0].net_a, "+48V")

        # Lab measurement CSV import & deviation check
        with TemporaryDirectory() as tmp:
            csv_path = Path(tmp) / "lab.csv"
            csv_path.write_text("ref,voltage_v,temp_c\nU4,3.28,31.0\n", encoding="utf-8")
            updated = import_measured_csv(board, csv_path)
            self.assertEqual(updated, 1)
            self.assertAlmostEqual(board.components["U4"].measured_voltage_v, 3.28)
            self.assertAlmostEqual(board.components["U4"].measured_temp_c, 31.0)

        results = VerificationEngine(board, object(), cfg).run_all()
        rule_ids = {r.rule_id for r in results}
        self.assertIn("PWR-IR-01", rule_ids)
        self.assertIn("BUS-DIFF-01", rule_ids)
        self.assertIn("PCB-VIA-01", rule_ids)
        self.assertIn("SAF-CLR-01", rule_ids)
        self.assertIn("MEAS-01", rule_ids)
        self.assertIn("MEAS-02", rule_ids)


if __name__ == "__main__":
    unittest.main()