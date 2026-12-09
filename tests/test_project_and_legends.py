import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from kify.config import KifyConfig
from kify.datasheet_db import DatasheetDB
from kify.engine import VerificationEngine
from kify.kicad_parser import parse_kicad_pcb
from kify.models import BoardModel, ThermalResult, TrackSegment, load_project_db, save_project_db
from kify.physics import safe_eval_formula
from kify.project import apply_kicad_project, find_companion_project, load_kicad_project


class ProjectAndLegendTests(unittest.TestCase):
    def test_ast_formula_evaluator_allows_math_and_blocks_builtins(self):
        self.assertAlmostEqual(
            safe_eval_formula(
                "vref * (1.0 + r_top / r_bot)",
                {"vref": 0.8, "r_top": 30000.0, "r_bot": 10000.0},
                -1.0,
            ),
            3.2,
        )
        self.assertEqual(
            safe_eval_formula("__import__('os').system('echo bad')", {}, -1.0),
            -1.0,
        )

    def test_thermal_current_and_impedance_legends_adapt_to_simulation(self):
        cfg = KifyConfig(ambient_temp_c=25.0, thermal_fail_c=85.0, legend_thermal_mode="auto")
        board = BoardModel(
            file_path="",
            tracks=[
                TrackSegment("N1", "F.Cu", 0.2, (0.0, 0.0), (5.0, 0.0), impedance_ohm=46.0, current_density_a_mm2=12.5),
                TrackSegment("N2", "F.Cu", 0.4, (0.0, 1.0), (5.0, 1.0), impedance_ohm=62.0, current_density_a_mm2=4.0),
            ],
        )
        board.thermal = ThermalResult(
            grid=[[25.0, 55.0]],
            min_temp_c=25.0,
            max_temp_c=55.0,
            hotspot_xy=(1.0, 1.0),
        )

        # Thermal auto mode maps peak (55°C) to full scale instead of waiting for 85°C
        self.assertEqual(cfg.resolve_thermal_legend_range(board), (25.0, 55.0))

        cfg.legend_thermal_mode = "limits"
        self.assertEqual(cfg.resolve_thermal_legend_range(board), (25.0, 85.0))

        cfg.legend_thermal_mode = "manual"
        cfg.legend_thermal_min_c = 30.0
        cfg.legend_thermal_max_c = 60.0
        self.assertEqual(cfg.resolve_thermal_legend_range(board), (30.0, 60.0))

        # Current density auto vs manual
        self.assertEqual(cfg.resolve_current_legend_range(board), (0.0, 12.5))
        cfg.legend_current_mode = "manual"
        cfg.legend_current_min_a_mm2 = 1.0
        cfg.legend_current_max_a_mm2 = 25.0
        self.assertEqual(cfg.resolve_current_legend_range(board), (1.0, 25.0))

        # Impedance auto vs manual
        cfg.legend_impedance_mode = "auto"
        self.assertEqual(cfg.resolve_impedance_legend_range(board), (46.0, 62.0))
        cfg.legend_impedance_mode = "manual"
        cfg.legend_impedance_min_ohm = 35.0
        cfg.legend_impedance_max_ohm = 70.0
        self.assertEqual(cfg.resolve_impedance_legend_range(board), (35.0, 70.0))

    def test_complete_kicad_project_loads_rules_netclasses_variables_and_pcb(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            pro_path = root / "sensor_node.kicad_pro"
            pcb_path = root / "sensor_node.kicad_pcb"
            xml_path = root / "sensor_node.xml"

            pro_path.write_text(
                json.dumps({
                    "board": {
                        "design_settings": {
                            "defaults": {"board_thickness": 1.6},
                            "rules": {
                                "min_track_width": 0.25,
                                "min_via_diameter": 0.6,
                                "min_via_drill": 0.3,
                            },
                        }
                    },
                    "net_settings": {
                        "classes": [
                            {"name": "Power", "track_width": 0.6, "clearance": 0.2},
                            {"name": "CAN", "track_width": 0.2, "diff_pair_width": 0.2, "diff_pair_gap": 0.25},
                        ],
                        "netclass_assignments": {
                            "+24V_IN": "Power",
                            "CAN_H": "CAN",
                        },
                    },
                    "text_variables": {
                        "BOARD_TITLE": "Sensor Node RevB",
                        "CAP_SPEC": "10uF 50V",
                    },
                }),
                encoding="utf-8",
            )

            pcb_path.write_text(
                """(kicad_pcb (version 20231014) (generator pcbnew)
                  (title_block (title "${BOARD_TITLE}"))
                  (net 0 "")
                  (net 1 "+24V_IN")
                  (net 2 "CAN_H")
                  (footprint "Capacitor_SMD:C_0805" (layer "F.Cu") (at 5 5)
                    (property "Reference" "C1")
                    (property "Value" "${CAP_SPEC}")
                    (pad "1" smd rect (at -1 0) (size 1 1) (layers "F.Cu") (net 1 "+24V_IN"))
                  )
                  (segment (start 0 0) (end 10 0) (width 0.15) (layer "F.Cu") (net 1))
                )""",
                encoding="utf-8",
            )

            xml_path.write_text(
                """<?xml version="1.0"?>
                <export version="E"><nets>
                  <net code="1" name="+24V_IN"><node ref="C1" pin="1" pintype="passive"/></net>
                </nets></export>""",
                encoding="utf-8",
            )

            self.assertEqual(find_companion_project(pcb_path), pro_path)

            cfg = KifyConfig()
            db = DatasheetDB(root / "datasheets")
            project = load_kicad_project(pro_path)
            board = parse_kicad_pcb(project.pcb_path, db, cfg)
            apply_kicad_project(board, project, cfg, db)

            self.assertEqual(board.title, "Sensor Node RevB")
            self.assertEqual(board.components["C1"].value, "10uF 50V")
            self.assertEqual(board.components["C1"].voltage_rating_v, 50.0)
            self.assertEqual(cfg.net_classes["+24V_IN"], "POWER_FLAG")
            self.assertEqual(cfg.net_classes["CAN_H"], "CAN")
            self.assertEqual(project.fallback_netlist_path, xml_path)

            drc = VerificationEngine(board, db, cfg).check_project_design_rules()
            rule_ids = {r.rule_id: r.severity for r in drc}
            self.assertEqual(rule_ids["PCB-DRC-01"], "FAIL")
            self.assertEqual(rule_ids["PCB-DRC-03"], "WARN")

            # Verify sidecar round-trip preserves project rules & legend settings
            cfg.legend_thermal_mode = "manual"
            cfg.legend_thermal_max_c = 58.0
            save_project_db(board, cfg, drc)

            cfg_reloaded = KifyConfig()
            board_reloaded = BoardModel(file_path=str(pcb_path))
            self.assertTrue(load_project_db(board_reloaded, cfg_reloaded))
            self.assertEqual(cfg_reloaded.legend_thermal_mode, "manual")
            self.assertEqual(cfg_reloaded.legend_thermal_max_c, 58.0)
            self.assertEqual(board_reloaded.project_design_rules["min_track_width"], 0.25)


if __name__ == "__main__":
    unittest.main()