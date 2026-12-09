import unittest

from kify.config import KifyConfig
from kify.models import BoardModel, Component
from kify.physics import compute_thermal_sweep


class ThermalPlotDataTests(unittest.TestCase):
    def test_sweep_keeps_all_supported_component_series(self):
        board = BoardModel(file_path="")
        for index in range(6):
            ref = f"Q{index + 1}"
            board.components[ref] = Component(
                ref=ref,
                value="MOSFET",
                footprint="SOT-23",
                layer="F.Cu",
                x=float(index),
                y=0.0,
                category="mosfet",
            )

        currents = [0.1, 3.0, 15.0]
        curves = compute_thermal_sweep(board, KifyConfig(), currents)

        self.assertEqual(set(curves), {f"Q{i}" for i in range(1, 7)} | {"Board Max"})
        self.assertTrue(all(len(values) == len(currents) for values in curves.values()))
        self.assertLess(curves["Q1"][0], curves["Q1"][1])
        self.assertLess(curves["Q1"][1], curves["Q1"][2])


if __name__ == "__main__":
    unittest.main()
