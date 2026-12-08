import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace

from kify.config import KifyConfig
from kify.engine import VerificationEngine
from kify.models import (
    BoardModel, Component, CopperZone, Pin, TrackSegment, load_project_db,
    save_project_db,
)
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

    def test_datasheet_thermal_model_reports_uncertain_junction_limit(self):
        cfg = KifyConfig(thermal_grid_res=24)
        comp = Component(
            ref="U1",
            value="Thermal test IC",
            footprint="Package_SO:SOIC-8",
            layer="F.Cu",
            x=25.0,
            y=25.0,
            power_dissipation_w=0.1,
            thermal_resistance_c_per_w=100.0,
            thermal_uncertainty_pct=20.0,
        )
        board = BoardModel(file_path="", components={"U1": comp})

        run_physics_simulation(board, cfg)

        self.assertIsNotNone(board.thermal)
        assert board.thermal is not None
        junction_temp = board.thermal.comp_junction_temps_c["U1"]
        uncertainty = board.thermal.comp_temp_uncertainty_c["U1"]
        self.assertGreater(junction_temp, board.thermal.comp_temps["U1"])
        self.assertGreater(uncertainty, 0.0)
        comp.max_junction_temp_c = junction_temp
        checks = VerificationEngine(board, SimpleNamespace(), cfg).check_component_junction_limits()
        self.assertEqual(checks[0].severity, "WARN")
        self.assertEqual(checks[0].rule_id, "THM-JCT-01")

    def test_component_thermal_overrides_survive_sidecar_round_trip(self):
        with TemporaryDirectory() as temp_dir:
            comp = Component(
                ref="U1",
                value="IC",
                footprint="Package_SO:SOIC-8",
                layer="F.Cu",
                x=0.0,
                y=0.0,
                thermal_resistance_c_per_w=83.5,
                max_junction_temp_c=150.0,
                thermal_uncertainty_pct=12.5,
            )
            board = BoardModel(
                file_path=str(Path(temp_dir) / "board.kicad_pcb"),
                components={"U1": comp},
            )
            save_project_db(board, KifyConfig(), [])
            comp.thermal_resistance_c_per_w = None
            comp.max_junction_temp_c = None
            comp.thermal_uncertainty_pct = 0.0

            self.assertTrue(load_project_db(board, KifyConfig()))
            self.assertEqual(comp.thermal_resistance_c_per_w, 83.5)
            self.assertEqual(comp.max_junction_temp_c, 150.0)
            self.assertEqual(comp.thermal_uncertainty_pct, 12.5)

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

    def test_i2c_rise_time_uses_configured_bus_capacitance_and_limit(self):
        cfg = KifyConfig(i2c_bus_capacitance_pf=100.0, i2c_max_rise_time_ns=300.0)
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

        self.assertEqual(report.rx_status, "WARN")
        self.assertTrue(any("Estimated rise time @100pF = 1034 ns" in line for line in report.diagnostics))

    def test_uart_requires_both_directions_at_a_connector(self):
        cfg = KifyConfig()
        board = BoardModel(
            file_path="",
            components={
                "J1": Component(
                    ref="J1",
                    value="UART",
                    footprint="Connector",
                    layer="F.Cu",
                    x=0.0,
                    y=0.0,
                    category="connector",
                    pins=[
                        Pin("1", "TX", "passive", "/UART_TX"),
                        Pin("2", "RX", "passive", "/UART_RX"),
                    ],
                )
            },
        )

        report = simulate_signal_packet(board, cfg, "UART", "test")

        self.assertEqual(report.rx_status, "PASS")
        self.assertTrue(any("Connector exposes both UART directions" in line for line in report.diagnostics))

    def test_can_termination_must_bridge_can_nets(self):
        cfg = KifyConfig()
        resistor = Component(
            ref="R1",
            value="120",
            footprint="Resistor_SMD:R_0603",
            layer="F.Cu",
            x=0.0,
            y=0.0,
            category="resistor",
            resistance_ohm=120.0,
            pins=[
                Pin("1", "", "passive", "CAN_H"),
                Pin("2", "", "passive", "GND"),
            ],
        )
        board = BoardModel(file_path="", components={"R1": resistor})

        report = simulate_signal_packet(board, cfg, "CAN", "test")

        self.assertEqual(report.rx_status, "WARN")
        self.assertTrue(any("across two CAN-class nets" in line for line in report.diagnostics))

    def test_can_route_length_skew_is_checked(self):
        cfg = KifyConfig(can_max_length_skew_mm=5.0)
        board = BoardModel(
            file_path="",
            components={
                "U1": Component(
                    ref="U1",
                    value="CAN",
                    footprint="Package",
                    layer="F.Cu",
                    x=0.0,
                    y=0.0,
                    pins=[
                        Pin("1", "", "passive", "CAN_H"),
                        Pin("2", "", "passive", "CAN_L"),
                    ],
                )
            },
            tracks=[
                TrackSegment("CAN_H", "F.Cu", 0.2, (0.0, 0.0), (20.0, 0.0), length_mm=20.0),
                TrackSegment("CAN_L", "F.Cu", 0.2, (0.0, 1.0), (28.0, 1.0), length_mm=28.0),
            ],
        )

        check = VerificationEngine(board, SimpleNamespace(), cfg).check_can_routing()[0]

        self.assertEqual(check.severity, "WARN")
        self.assertEqual(check.measured, "8.00 mm")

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
