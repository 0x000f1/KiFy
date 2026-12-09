import unittest

from kify.config import KifyConfig
from kify.models import BoardModel, CheckResult, Component, ThermalResult, TrackSegment
from kify.report import build_report_html, calculate_board_score
from kify.signal_sim import StressEvent


class BoardReportTests(unittest.TestCase):
    def test_score_is_stable_and_penalizes_checks_stress_and_temperature(self):
        clean = calculate_board_score([], [], 50.0, 65.0)
        self.assertEqual((clean.value, clean.grade), (100, "A"))

        score = calculate_board_score(
            [CheckResult("X", "FAIL", "R1", "Failure", "bad", "good", "")],
            [StressEvent(1, "Q1", "CRITICAL", None, "overheated")],
            85.0,
            65.0,
        )
        self.assertEqual(score.value, 72)
        self.assertEqual(score.grade, "C")
        self.assertEqual(score.deductions["Failed checks"], 10)

    def test_report_contains_board_components_routes_checks_and_score_explanation(self):
        board = BoardModel(
            file_path="demo.kicad_pcb",
            title="Demo board",
            components={
                "Q1": Component(
                    ref="Q1", value="AO3400A", footprint="SOT-23",
                    layer="F.Cu", x=1.0, y=1.0, category="mosfet",
                    voltage_rating_v=30.0,
                )
            },
            tracks=[
                TrackSegment(
                    net="+5V", layer="F.Cu", width_mm=0.5,
                    start=(0.0, 0.0), end=(2.0, 0.0),
                    length_mm=2.0, impedance_ohm=49.5,
                    current_density_a_mm2=8.0,
                )
            ],
        )
        board.thermal = ThermalResult(
            grid=[[25.0]], min_temp_c=25.0, max_temp_c=27.6,
            hotspot_xy=(1.0, 1.0), comp_temps={"Q1": 27.6},
        )
        results = [CheckResult("PWR-01", "PASS", "+5V", "Rail check", "5 V", "5 V", "Within tolerance")]
        html, score = build_report_html(board, KifyConfig(), results, [])

        self.assertEqual(score.value, 100)
        self.assertIn("AO3400A", html)
        self.assertIn("27.60", html)
        self.assertIn("Route summary by layer and net", html)
        self.assertIn("Verification results", html)
        self.assertIn("not a certification or sign-off", html)


if __name__ == "__main__":
    unittest.main()
