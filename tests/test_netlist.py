import tempfile
import unittest
from pathlib import Path

from kify.config import KifyConfig
from kify.engine import VerificationEngine
from kify.models import BoardModel, Component, Pin
from kify.netlist import apply_schematic_netlist, compare_board_netlist, load_schematic_netlist


class NetlistTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.netlist_path = Path(self.temp_dir.name) / "design.xml"
        self.netlist_path.write_text(
            """<?xml version="1.0"?>
<export version="E">
  <nets>
    <net code="1" name="+5V">
      <node ref="U1" pin="1" pintype="power_in"/>
      <node ref="C1" pin="1" pintype="passive"/>
    </net>
  </nets>
</export>
""",
            encoding="utf-8",
        )

    def test_import_reads_power_type_and_maps_pins(self):
        netlist = load_schematic_netlist(self.netlist_path)
        board = BoardModel(file_path="")

        apply_schematic_netlist(board, netlist, KifyConfig())

        self.assertIn("+5V", board.power_nets)
        self.assertEqual(board.rail_voltages["+5V"], 5.0)
        self.assertEqual(board.schematic_net_by_pin["U1.1"], "+5V")

    def test_comparison_reports_mismatched_pin_and_engine_check(self):
        board = BoardModel(
            file_path="",
            components={
                "U1": Component(
                    ref="U1",
                    value="IC",
                    footprint="Package",
                    layer="F.Cu",
                    x=0.0,
                    y=0.0,
                    pins=[Pin("1", "VIN", "power_in", "Net-(U1-VIN)")],
                )
            },
        )
        netlist = load_schematic_netlist(self.netlist_path)
        apply_schematic_netlist(board, netlist, KifyConfig())

        differences = compare_board_netlist(board)
        results = VerificationEngine(board, object(), KifyConfig()).check_schematic_netlist()

        mismatch = next(diff for diff in differences if diff.ref == "U1")
        self.assertEqual(mismatch.status, "MISMATCH")
        self.assertEqual(len(results), 2)
        self.assertEqual(
            {result.severity for result in results},
            {"FAIL", "WARN"},
        )

    def test_invalid_non_xml_netlist_is_rejected(self):
        self.netlist_path.write_text("(export (nets))", encoding="utf-8")

        with self.assertRaises(ValueError):
            load_schematic_netlist(self.netlist_path)


if __name__ == "__main__":
    unittest.main()
