import shutil
import tempfile
import unittest
from pathlib import Path

from kify.spice import _add_operating_point_if_missing, run_ngspice_simulation


class SpiceTests(unittest.TestCase):
    def test_default_operating_point_is_added_before_end(self):
        source = ".title simple\nV1 in 0 5\nR1 in 0 1k\n.end\n"

        result = _add_operating_point_if_missing(source)

        self.assertLess(result.index(".control"), result.index(".end"))
        self.assertIn("op\nprint all\nquit", result)

    def test_existing_analysis_is_not_overwritten(self):
        source = ".title simple\n.op\n.end\n"

        self.assertEqual(_add_operating_point_if_missing(source), source)

    @unittest.skipUnless(shutil.which("ngspice"), "ngspice is not installed")
    def test_ngspice_reports_operating_point_values(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "divider.cir"
            path.write_text(
                ".title voltage divider\n"
                "V1 in 0 DC 5\n"
                "R1 in out 1k\n"
                "R2 out 0 1k\n"
                ".end\n",
                encoding="utf-8",
            )

            result = run_ngspice_simulation(path)

        self.assertAlmostEqual(result.node_voltages_v["out"], 2.5, places=5)
        self.assertAlmostEqual(result.node_voltages_v["in"], 5.0, places=5)
        self.assertAlmostEqual(result.device_currents_a["v1"], -0.0025, places=6)


if __name__ == "__main__":
    unittest.main()
