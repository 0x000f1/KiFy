import unittest
from types import SimpleNamespace

from kify.config import KifyConfig
from kify.models import BoardModel, Component, CopperZone, Pin
from kify.physics import run_physics_simulation
from kify.signal_sim import (
    analyze_stress_failures,
    classify_net,
    simulated_net_current_a,
    simulate_signal_packet,
)


class SimulationTests(unittest.TestCase):
    def test_power_net_class_and_current_use_configured_rail(self):
        cfg = KifyConfig(rail_currents_a={"PWR_FLAG_NET": 1.0})
        board = BoardModel(file_path="", power_nets={"PWR_FLAG_NET"})

        self.assertEqual(classify_net("PWR_FLAG_NET", board, cfg), "POWER_FLAG")
        self.assertEqual(simulated_net_current_a("PWR_FLAG_NET", board, cfg), 1.0)

        cfg.net_classes["PWR_FLAG_NET"] = "SIGNAL"
        self.assertEqual(classify_net("PWR_FLAG_NET", board, cfg), "SIGNAL")
        self.assertEqual(simulated_net_current_a("PWR_FLAG_NET", board, cfg), 0.02)

    def test_power_zone_contributes_to_thermal_solution(self):
        cfg = KifyConfig(
            sim_iload_a=5.0,
            rail_currents_a={"PWR_FLAG_NET": 5.0},
            thermal_grid_res=24,
        )
        board = BoardModel(
            file_path="",
            copper_layers=["F.Cu", "In2.Cu"],
            copper_thickness_mm={"F.Cu": 0.035, "In2.Cu": 0.035},
            zones=[
                CopperZone(
                    net="PWR_FLAG_NET",
                    layer="In2.Cu",
                    points=[(2.0, 2.0), (18.0, 2.0), (18.0, 18.0), (2.0, 18.0)],
                )
            ],
            power_nets={"PWR_FLAG_NET"},
        )

        run_physics_simulation(board, cfg)

        self.assertIsNotNone(board.thermal)
        assert board.thermal is not None
        self.assertGreater(board.thermal.max_temp_c, cfg.ambient_temp_c)
        self.assertIn("In2.Cu", board.proofs[2][2])

    def test_i2c_static_check_finds_pullup(self):
        cfg = KifyConfig()
        board = BoardModel(
            file_path="",
            rail_voltages={"+3.3V": 3.3},
            components={
                "R1": Component(
                    ref="R1",
                    value="4k7",
                    footprint="Resistor_SMD:R_0603",
                    layer="F.Cu",
                    x=0.0,
                    y=0.0,
                    category="resistor",
                    resistance_ohm=4700.0,
                    pins=[
                        Pin("1", "", "passive", "/I2C_SDA"),
                        Pin("2", "", "passive", "+3.3V"),
                    ],
                )
            },
        )

        report = simulate_signal_packet(board, cfg, "I2C", "test")

        self.assertEqual(report.rx_status, "PASS")
        self.assertTrue(report.pull_ups)

    def test_i2c_static_check_rejects_out_of_range_pullup(self):
        cfg = KifyConfig()
        board = BoardModel(
            file_path="",
            rail_voltages={"+3.3V": 3.3},
            components={
                "R1": Component(
                    ref="R1",
                    value="100k",
                    footprint="Resistor_SMD:R_0603",
                    layer="F.Cu",
                    x=0.0,
                    y=0.0,
                    category="resistor",
                    resistance_ohm=100_000.0,
                    pins=[
                        Pin("1", "", "passive", "/I2C_SDA"),
                        Pin("2", "", "passive", "+3.3V"),
                    ],
                )
            },
        )

        report = simulate_signal_packet(board, cfg, "I2C", "test")

        self.assertEqual(report.rx_status, "FAIL")
        self.assertIn("outside", report.diagnostics[0])

    def test_overvoltage_screens_capacitor_breakdown(self):
        cfg = KifyConfig(sim_vin_v=100.0, sim_iload_a=10.0)
        capacitor = Component(
            ref="C1",
            value="10uF 50V",
            footprint="Capacitor_SMD:C_0805",
            layer="F.Cu",
            x=0.0,
            y=0.0,
            category="capacitor",
            voltage_rating_v=50.0,
            pins=[Pin("1", "", "passive", "+V_IN_MAIN")],
        )
        fuse = Component(
            ref="F1",
            value="5A",
            footprint="Fuse_SMD",
            layer="F.Cu",
            x=0.0,
            y=0.0,
            category="fuse",
            current_rating_a=5.0,
        )
        board = BoardModel(
            file_path="",
            components={"C1": capacitor, "F1": fuse},
            rail_voltages={"+V_IN_MAIN": 100.0},
        )

        events = analyze_stress_failures(board, SimpleNamespace(specs={}), cfg)

        self.assertEqual(len(events), 2)
        self.assertEqual(events[0].ref, "C1")
        self.assertIn("CAP BREAKDOWN", events[0].reason)
        self.assertEqual(events[1].ref, "F1")
        self.assertIsNone(events[1].threshold_v)


if __name__ == "__main__":
    unittest.main()
