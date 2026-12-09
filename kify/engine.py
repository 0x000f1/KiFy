import csv
import math
from pathlib import Path
from typing import Dict, List

from .config import KifyConfig
from .datasheet_db import DatasheetDB
from .models import BoardModel, CheckResult, Component
from .netlist import compare_board_netlist
from .physics import _point_in_polygon, safe_eval_formula
from .signal_sim import classify_net, uart_net_directions
from .spice import _spice_node


class VerificationEngine:
    def __init__(self, board: BoardModel, db: DatasheetDB, cfg: KifyConfig):
        self.board, self.db, self.cfg = board, db, cfg

    def run_all(self) -> List[CheckResult]:
        res: List[CheckResult] = []
        res.extend(self.check_feedback_dividers())
        res.extend(self.check_capacitor_derating())
        res.extend(self.check_tvs_vs_abs_max())
        res.extend(self.check_decoupling_distance())
        res.extend(self.check_i2c_pullups())
        res.extend(self.check_uart_connectors())
        res.extend(self.check_can_routing())
        res.extend(self.check_differential_pairs())
        res.extend(self.check_trace_ampacity())
        res.extend(self.check_via_ampacity())
        res.extend(self.check_dc_ir_drop())
        res.extend(self.check_copper_clearance())
        res.extend(self.check_keepout_zones())
        res.extend(self.check_fab_annular_rings())
        res.extend(self.check_critical_unconnected_pins())
        res.extend(self.check_bom_readiness())
        res.extend(self.check_spice_operating_point())
        res.extend(self.check_thermal_hotspots())
        res.extend(self.check_component_junction_limits())
        res.extend(self.check_measured_deviations())
        res.extend(self.check_schematic_netlist())
        res.extend(self.check_project_design_rules())
        return res

    def check_fab_annular_rings(self) -> List[CheckResult]:
        """Checks plated via annular ring width against standard PCB fab minimum (0.125 mm)."""
        if not self.board.vias:
            return []
        min_ring_req = 0.125
        worst_ring = None
        worst_via = None
        for via in self.board.vias:
            ring = 0.5 * (via.size_mm - via.drill_mm)
            if worst_ring is None or ring < worst_ring:
                worst_ring = ring
                worst_via = via
        if worst_ring is None or worst_via is None:
            return []
        sev = "PASS" if worst_ring + 1e-4 >= min_ring_req else ("WARN" if worst_ring >= 0.09 else "FAIL")
        return [CheckResult(
            "PCB-FAB-01",
            sev,
            f"Via ({worst_via.net or 'unassigned'})",
            "Minimum via annular ring width (fab house)",
            f"{max(0.0, worst_ring):.3f} mm",
            f">= {min_ring_req:.3f} mm",
            f"Via size={worst_via.size_mm:.2f} mm, drill={worst_via.drill_mm:.2f} mm across {len(self.board.vias)} vias.",
        )]

    def check_keepout_zones(self) -> List[CheckResult]:
        if not self.board.keepouts:
            return []
        out: List[CheckResult] = []
        for idx, ko in enumerate(self.board.keepouts, start=1):
            violations: List[str] = []
            if ko.no_tracks:
                for tr in self.board.tracks:
                    if tr.layer != ko.layer:
                        continue
                    mx, my = 0.5 * (tr.start[0] + tr.end[0]), 0.5 * (tr.start[1] + tr.end[1])
                    if (
                        _point_in_polygon(tr.start[0], tr.start[1], ko.points)
                        or _point_in_polygon(tr.end[0], tr.end[1], ko.points)
                        or _point_in_polygon(mx, my, ko.points)
                    ):
                        violations.append(f"Track {tr.net or 'unassigned'}")
            if ko.no_vias:
                for via in self.board.vias:
                    if _point_in_polygon(via.x, via.y, ko.points):
                        violations.append(f"Via {via.net or 'unassigned'}")
            if ko.no_pour:
                for zn in self.board.zones:
                    if zn.layer != ko.layer or not zn.points:
                        continue
                    if any(_point_in_polygon(px, py, ko.points) for px, py in zn.points[::max(1, len(zn.points) // 16)]):
                        violations.append(f"Zone {zn.net or 'unassigned'}")
            if ko.no_footprints:
                for comp in self.board.components.values():
                    if comp.layer != ko.layer:
                        continue
                    if _point_in_polygon(comp.center_x, comp.center_y, ko.points):
                        violations.append(f"Component {comp.ref}")

            unique_viol = sorted(set(violations))
            if unique_viol:
                out.append(CheckResult(
                    "PCB-KO-01",
                    "FAIL",
                    f"Keepout #{idx} ({ko.layer})",
                    "Keepout / Antenna zone intrusion check",
                    f"{len(unique_viol)} intrusion(s)",
                    "0 copper/component intrusions",
                    f"Intruding items: {', '.join(unique_viol[:6])}.",
                ))
            else:
                out.append(CheckResult(
                    "PCB-KO-01",
                    "PASS",
                    f"Keepout #{idx} ({ko.layer})",
                    "Keepout / Antenna zone intrusion check",
                    "Clear (0 intrusions)",
                    "0 copper/component intrusions",
                    "No tracks, vias, pours, or footprints violate keepout rules.",
                ))
        return out

    def check_critical_unconnected_pins(self) -> List[CheckResult]:
        out: List[CheckResult] = []
        critical_roles = {"vin", "vcc", "gnd", "fb", "sw", "boot"}
        for comp in sorted(self.board.components.values(), key=lambda c: c.ref):
            if comp.category in ("resistor", "shunt_resistor", "capacitor", "inductor", "connector", "led", "diode", "schottky_diode", "zener_diode", "tvs_diode", "fuse"):
                continue
            unconnected = [
                p for p in comp.pins
                if p.role in critical_roles and (not p.net or p.net.lower().startswith("unconnected-("))
            ]
            if unconnected:
                pins_desc = ", ".join(f"{p.number}({p.name or p.role})" for p in unconnected)
                out.append(CheckResult(
                    "SCH-PIN-01",
                    "FAIL",
                    comp.ref,
                    f"Unconnected critical IC pin(s) ({comp.value})",
                    pins_desc,
                    "All power/FB/SW/BOOT pins connected",
                    "Verify schematic symbol pins are wired before ordering PCB.",
                ))
        return out

    def check_bom_readiness(self) -> List[CheckResult]:
        out: List[CheckResult] = []
        missing_vals = [
            c.ref for c in sorted(self.board.components.values(), key=lambda x: x.ref)
            if not c.value.strip() or c.value.strip() in ("~", "?")
        ]
        if missing_vals:
            out.append(CheckResult(
                "BOM-01",
                "WARN",
                ", ".join(missing_vals[:8]),
                "Missing component values for assembly/BOM",
                f"{len(missing_vals)} component(s)",
                "All components have valid part values",
                "Populate component values before generating BOM / ordering.",
            ))
        return out

    def check_spice_operating_point(self) -> List[CheckResult]:
        spice = self.board.spice_result
        if spice is None or not getattr(spice, "node_voltages_v", None):
            return []
        out: List[CheckResult] = []
        for rail_net, expected_v in sorted(self.board.rail_voltages.items()):
            if expected_v <= 0.1 or rail_net.upper() in ("GND", "PGND", "AGND"):
                continue
            snode = _spice_node(rail_net)
            sim_v = spice.node_voltages_v.get(snode)
            if sim_v is None:
                continue
            err_pct = abs(sim_v - expected_v) / max(0.1, expected_v) * 100.0
            sev = "PASS" if err_pct <= 5.0 else ("WARN" if err_pct <= 12.0 else "FAIL")
            out.append(CheckResult(
                "SPICE-01",
                sev,
                rail_net,
                f"ngspice DC operating point ({snode})",
                f"{sim_v:.3f} V ({err_pct:.1f}%)",
                f"{expected_v:.2f} V (±5%)",
                "Verified automatically via behavioral ngspice operating-point simulation.",
            ))
        return out

    def check_differential_pairs(self) -> List[CheckResult]:
        out: List[CheckResult] = []
        tol = self.cfg.diff_impedance_tol_pct
        for dp in self.board.diff_pair_results:
            err_pct = abs(dp.z_diff_ohm - dp.target_ohm) / max(1.0, dp.target_ohm) * 100.0
            sev = "PASS" if err_pct <= tol else ("WARN" if err_pct <= tol * 1.6 else "FAIL")
            out.append(CheckResult(
                "BUS-DIFF-01",
                sev,
                f"{dp.pos_net} / {dp.neg_net}",
                f"Differential impedance Zdiff ({dp.layer})",
                f"{dp.z_diff_ohm:.1f} Ω",
                f"{dp.target_ohm:.1f} Ω (±{tol:.0f}%)",
                f"w={dp.width_mm:.2f} mm, edge gap s={dp.spacing_mm:.2f} mm (err={err_pct:.1f}%).",
            ))
        return out

    def check_via_ampacity(self) -> List[CheckResult]:
        if not self.board.vias:
            return []
        power_vias = [v for v in self.board.vias if v.sim_current_a > 0.05]
        if not power_vias:
            return []
        worst = max(power_vias, key=lambda v: v.sim_current_a / max(0.05, v.max_current_a))
        ratio = worst.sim_current_a / max(0.05, worst.max_current_a)
        sev = "PASS" if ratio <= 1.0 else ("WARN" if ratio <= 1.35 else "FAIL")
        return [CheckResult(
            "PCB-VIA-01",
            sev,
            f"Via ({worst.net})",
            f"Power via ampacity (drill={worst.drill_mm:.2f}mm)",
            f"{worst.sim_current_a:.2f} A ({ratio*100:.0f}%)",
            f"<= {worst.max_current_a:.2f} A",
            f"Checked {len(power_vias)} power vias at ({worst.x:.1f}, {worst.y:.1f}) mm.",
        )]

    def check_dc_ir_drop(self) -> List[CheckResult]:
        out: List[CheckResult] = []
        for net, drop_v in sorted(self.board.rail_ir_drop_v.items()):
            v_nom = self.board.rail_voltages.get(net, 0.0)
            if v_nom <= 0.0:
                continue
            drop_pct = (drop_v / v_nom) * 100.0
            sev = "PASS" if drop_pct <= self.cfg.max_ir_drop_pct else ("WARN" if drop_pct <= self.cfg.max_ir_drop_pct * 2.0 else "FAIL")
            out.append(CheckResult(
                "PWR-IR-01",
                sev,
                net,
                f"DC rail IR-drop ({v_nom:.1f}V nominal)",
                f"{drop_v * 1000.0:.1f} mV ({drop_pct:.2f}%)",
                f"<= {self.cfg.max_ir_drop_pct:.1f}% ({v_nom * self.cfg.max_ir_drop_pct * 10.0:.0f} mV)",
                "Branched copper resistance nodal drop to farthest load.",
            ))
        return out

    def check_copper_clearance(self) -> List[CheckResult]:
        if not self.board.clearance_violations:
            return []
        out: List[CheckResult] = []
        for viol in self.board.clearance_violations[:10]:
            sev = "FAIL" if viol.voltage_diff_v >= 20.0 or viol.measured_mm < viol.required_mm * 0.7 else "WARN"
            out.append(CheckResult(
                "SAF-CLR-01",
                sev,
                f"{viol.net_a} / {viol.net_b}",
                f"Copper clearance on {viol.layer} (ΔV={viol.voltage_diff_v:.1f}V)",
                f"{viol.measured_mm:.3f} mm",
                f">= {viol.required_mm:.3f} mm",
                f"{viol.details} near ({viol.xy[0]:.1f}, {viol.xy[1]:.1f}) mm.",
            ))
        return out

    def check_measured_deviations(self) -> List[CheckResult]:
        out: List[CheckResult] = []
        thermal = self.board.thermal
        for ref, comp in sorted(self.board.components.items()):
            if comp.measured_temp_c is not None and thermal and ref in thermal.comp_temps:
                sim_t = thermal.comp_temps[ref]
                diff_t = abs(comp.measured_temp_c - sim_t)
                sev = "PASS" if diff_t <= 8.0 else ("WARN" if diff_t <= 15.0 else "FAIL")
                out.append(CheckResult(
                    "MEAS-01",
                    sev,
                    ref,
                    f"Measured vs. simulated temperature ({comp.value})",
                    f"Lab {comp.measured_temp_c:.1f} °C (Δ={diff_t:.1f}°C)",
                    f"Sim {sim_t:.1f} °C (±8°C)",
                    "Imported lab thermal measurement comparison.",
                ))
            if comp.measured_voltage_v is not None:
                nets = [p.net for p in comp.pins if p.net in self.board.rail_voltages]
                if nets:
                    expected_v = max(self.board.rail_voltages[n] for n in nets)
                    err_pct = abs(comp.measured_voltage_v - expected_v) / max(0.1, expected_v) * 100.0
                    sev = "PASS" if err_pct <= 5.0 else ("WARN" if err_pct <= 10.0 else "FAIL")
                    out.append(CheckResult(
                        "MEAS-02",
                        sev,
                        ref,
                        f"Measured vs. nominal rail voltage ({comp.value})",
                        f"Lab {comp.measured_voltage_v:.2f} V ({err_pct:.1f}%)",
                        f"{expected_v:.2f} V (±5%)",
                        f"Measured against rail {', '.join(nets)}.",
                    ))
        return out

    def check_project_design_rules(self) -> List[CheckResult]:
        rules = self.board.project_design_rules
        out: List[CheckResult] = []
        proj_name = Path(self.board.project_file_path).name if self.board.project_file_path else ".kicad_pro"

        if rules:
            min_w = rules.get("min_track_width")
            if min_w and self.board.tracks:
                narrowest = min(self.board.tracks, key=lambda t: t.width_mm)
                sev = "PASS" if narrowest.width_mm + 1e-6 >= min_w else "FAIL"
                out.append(CheckResult(
                    "PCB-DRC-01",
                    sev,
                    f"{narrowest.layer} ({narrowest.net or 'unassigned'})",
                    "Project min track width (.kicad_pro)",
                    f"{narrowest.width_mm:.3f} mm",
                    f">= {min_w:.3f} mm",
                    f"Checked against {proj_name} board.design_settings.rules.",
                ))

            min_vd = rules.get("min_via_diameter")
            min_drill = rules.get("min_via_drill")
            if (min_vd or min_drill) and self.board.vias:
                smallest_v = min(self.board.vias, key=lambda v: (v.size_mm, v.drill_mm))
                ok_d = (not min_vd) or (smallest_v.size_mm + 1e-6 >= min_vd)
                ok_dr = (not min_drill) or (smallest_v.drill_mm + 1e-6 >= min_drill)
                out.append(CheckResult(
                    "PCB-DRC-02",
                    "PASS" if (ok_d and ok_dr) else "FAIL",
                    f"Via ({smallest_v.net or 'unassigned'})",
                    "Project min via size / drill (.kicad_pro)",
                    f"{smallest_v.size_mm:.3f} / {smallest_v.drill_mm:.3f} mm",
                    f">= {min_vd or 0.0:.3f} / {min_drill or 0.0:.3f} mm",
                    f"Checked against {proj_name} board.design_settings.rules.",
                ))

            min_edge = rules.get("min_copper_edge_clearance")
            if min_edge and min_edge > 0 and self.board.tracks:
                bd = self.board.outline
                worst_edge = None
                worst_target = ""
                for tr in self.board.tracks:
                    half_w = 0.5 * tr.width_mm
                    for px, py in (tr.start, tr.end):
                        d_edge = min(
                            px - bd.min_x,
                            bd.max_x - px,
                            py - bd.min_y,
                            bd.max_y - py,
                        ) - half_w
                        if worst_edge is None or d_edge < worst_edge:
                            worst_edge = d_edge
                            worst_target = f"{tr.layer} ({tr.net or 'unassigned'})"
                if worst_edge is not None:
                    out.append(CheckResult(
                        "PCB-DRC-04",
                        "PASS" if worst_edge + 1e-4 >= min_edge else "FAIL",
                        worst_target,
                        "Board edge copper clearance (.kicad_pro)",
                        f"{max(0.0, worst_edge):.3f} mm",
                        f">= {min_edge:.3f} mm",
                        f"Minimum copper-to-Edge.Cuts margin from {proj_name}.",
                    ))

        if self.board.project_netclasses and self.board.project_netclass_assignments and self.board.tracks:
            for net_name, nc_name in sorted(self.board.project_netclass_assignments.items()):
                nc_props = self.board.project_netclasses.get(nc_name, {})
                req_w = nc_props.get("track_width")
                if not req_w or req_w <= 0:
                    continue
                net_tracks = [t for t in self.board.tracks if t.net == net_name]
                if not net_tracks:
                    continue
                narrowest = min(net_tracks, key=lambda t: t.width_mm)
                if narrowest.width_mm + 1e-6 < req_w:
                    out.append(CheckResult(
                        "PCB-DRC-03",
                        "WARN",
                        f"{net_name} [{nc_name}]",
                        "Netclass track width (.kicad_pro)",
                        f"{narrowest.width_mm:.3f} mm ({narrowest.layer})",
                        f">= {req_w:.3f} mm",
                        f"Net assigned to KiCad netclass '{nc_name}' in {proj_name}.",
                    ))
        return out

    def check_schematic_netlist(self) -> List[CheckResult]:
        out: List[CheckResult] = []
        for diff in compare_board_netlist(self.board):
            severity = "FAIL" if diff.status == "MISMATCH" else "WARN"
            out.append(CheckResult(
                "NET-001",
                severity,
                f"{diff.ref}.{diff.pin}",
                f"Schematic / PCB connectivity ({diff.status})",
                diff.pcb_net or "Not connected",
                diff.schematic_net or "Not connected",
                f"Imported from {Path(self.board.schematic_netlist_source).name}.",
            ))
        return out

    def _on_net(self, net: str) -> List[Component]:
        return [c for c in self.board.components.values() if any(p.net == net for p in c.pins)]

    def check_feedback_dividers(self) -> List[CheckResult]:
        out: List[CheckResult] = []
        for comp in self.board.components.values():
            if comp.category != "buck_regulator":
                continue
            spec = self.db.specs.get(comp.datasheet_part, {}) if comp.datasheet_part else {}
            v_ref = comp.v_ref_override or spec.get("v_ref")
            fb_net = comp.net_for_role("fb")
            if not v_ref or not fb_net:
                continue
            r_top = r_bot = out_net = None
            for res in self._on_net(fb_net):
                if res.category != "resistor" or res.resistance_ohm is None:
                    continue
                others = [p.net for p in res.pins if p.net != fb_net]
                if not others:
                    continue
                if others[0] == "GND":
                    r_bot = res
                elif others[0] in self.board.rail_voltages:
                    r_top, out_net = res, others[0]
            if r_top and r_bot and out_net:
                v_def = v_ref * (1.0 + r_top.resistance_ohm / r_bot.resistance_ohm)
                v_calc = safe_eval_formula(self.cfg.formula_fb_vout, {"vref": v_ref, "r_top": r_top.resistance_ohm, "r_bot": r_bot.resistance_ohm}, v_def)
                v_tgt = self.board.rail_voltages[out_net]
                err = abs(v_calc - v_tgt) / v_tgt * 100.0
                sev = "PASS" if err <= self.cfg.fb_tolerance_pass_pct else ("WARN" if err <= self.cfg.fb_tolerance_warn_pct else "FAIL")
                out.append(CheckResult("PWR-FB-01", sev, comp.ref, f"Feedback divider ({comp.value} -> {out_net})",
                    f"{v_calc:.3f} V", f"{v_tgt:.2f} V (±{self.cfg.fb_tolerance_pass_pct:.0f}%)",
                    f"Vref={v_ref}V, Rtop={r_top.ref}({r_top.value}), Rbot={r_bot.ref}({r_bot.value}), err={err:.2f}%"))
        return out

    def check_capacitor_derating(self) -> List[CheckResult]:
        out: List[CheckResult] = []
        for comp in self.board.components.values():
            if comp.category != "capacitor":
                continue
            nets = [p.net for p in comp.pins if p.net]
            v_rail = max((self.board.rail_voltages.get(n, 0.0) for n in nets), default=0.0)
            if v_rail <= 0.0:
                continue
            if comp.voltage_rating_v is None:
                out.append(CheckResult("CAP-DER-01", "WARN", comp.ref, "Capacitor voltage rating missing",
                    "Unknown", f">= {v_rail * self.cfg.cap_derating_pass:.1f} V", f"On {v_rail:.1f}V rail ({', '.join(nets)})."))
                continue
            ratio = comp.voltage_rating_v / v_rail
            sev = "PASS" if ratio >= self.cfg.cap_derating_pass else ("WARN" if ratio >= self.cfg.cap_derating_warn else "FAIL")
            out.append(CheckResult("CAP-DER-01", sev, comp.ref, f"Capacitor derating on {v_rail:.1f}V rail",
                f"{comp.voltage_rating_v:.0f} V ({ratio:.2f}x)", f">= {self.cfg.cap_derating_pass:.1f}x rail", f"{comp.value} across {', '.join(nets)}"))
        return out

    def check_tvs_vs_abs_max(self) -> List[CheckResult]:
        out: List[CheckResult] = []
        for tvs in [c for c in self.board.components.values() if c.category == "tvs_diode"]:
            tspec = self.db.specs.get(tvs.datasheet_part, {}) if tvs.datasheet_part else {}
            v_clamp = tspec.get("v_clamp_max")
            if not v_clamp:
                continue
            prot = {p.net for p in tvs.pins if p.net and p.net != "GND"}
            for ic in self.board.components.values():
                if ic.ref == tvs.ref:
                    continue
                ispec = self.db.specs.get(ic.datasheet_part, {}) if ic.datasheet_part else {}
                v_abs = ic.v_abs_max_override or ispec.get("v_bus_abs_max") or ispec.get("v_in_max")
                if v_abs and ({p.net for p in ic.pins} & (prot | {"+V_IN_MAIN"})):
                    sev = "PASS" if v_clamp < v_abs else "WARN"
                    out.append(CheckResult("PROT-TVS-01", sev, f"{tvs.ref} / {ic.ref}", f"TVS clamp vs. {ic.value} Abs Max",
                        f"Vclamp={v_clamp:.1f} V", f"< {v_abs:.1f} V", f"{tvs.value} ({v_clamp}V) vs {ic.ref} abs max ({v_abs}V)."))
        return out

    def check_decoupling_distance(self) -> List[CheckResult]:
        out: List[CheckResult] = []
        caps = [c for c in self.board.components.values() if c.category == "capacitor"]
        for ic in self.board.components.values():
            if ic.category not in ("buck_regulator", "sensor_ic", "mcu", "gate_driver", "watchdog", "ic"):
                continue
            spec = self.db.specs.get(ic.datasheet_part, {}) if ic.datasheet_part else {}
            max_mm = spec.get("decoupling_max_mm", self.cfg.decoupling_default_max_mm)
            for pp in [p for p in ic.pins if p.role in ("vin", "vcc", "power_in") and p.net in self.board.rail_voltages]:
                same = [c for c in caps if any(cp.net == pp.net for cp in c.pins) and any(cp.net == "GND" for cp in c.pins)]
                if not same:
                    out.append(CheckResult("PCB-DEC-01", "FAIL", ic.ref, f"Missing decoupling cap on {pp.net}", "None", f"<= {max_mm:.1f} mm", "No cap to GND."))
                    continue
                near = min(same, key=lambda c: math.hypot(c.center_x - pp.x, c.center_y - pp.y))
                dist = math.hypot(near.center_x - pp.x, near.center_y - pp.y)
                sev = "PASS" if dist <= max_mm else ("WARN" if dist <= max_mm * 1.5 else "FAIL")
                out.append(CheckResult("PCB-DEC-01", sev, f"{ic.ref} ({near.ref})", f"Decoupling distance on {pp.net}",
                    f"{dist:.2f} mm", f"<= {max_mm:.1f} mm", f"Nearest {near.ref} ({near.value}) to {ic.ref}.{pp.number}."))
        return out

    def check_i2c_pullups(self) -> List[CheckResult]:
        out: List[CheckResult] = []
        i2c_nets = {
            p.net for c in self.board.components.values() for p in c.pins
            if p.net and classify_net(p.net, self.board, self.cfg) == "I2C"
        }
        for net in sorted(i2c_nets):
            pu = [r for r in self._on_net(net) if r.category == "resistor" and r.resistance_ohm is not None and any(p.net in self.board.rail_voltages for p in r.pins)]
            if not pu:
                out.append(CheckResult("BUS-I2C-01", "FAIL", net, f"I2C pull-up on {net}", "Missing", "1.5k..10k", "No pull-up resistor found."))
            else:
                valid = [
                    r for r in pu
                    if self.cfg.i2c_pullup_min_ohm <= r.resistance_ohm <= self.cfg.i2c_pullup_max_ohm
                ]
                if not valid:
                    out.append(CheckResult(
                        "BUS-I2C-01", "WARN", net, f"I2C pull-up on {net}",
                        ", ".join(f"{r.resistance_ohm / 1000:.2f} kΩ" for r in pu),
                        f"{self.cfg.i2c_pullup_min_ohm/1000:.1f}..{self.cfg.i2c_pullup_max_ohm/1000:.1f} kΩ",
                        "Pull-up resistor values are outside the configured range.",
                    ))
                    continue
                r_eq = 1.0 / sum(1.0 / r.resistance_ohm for r in valid)
                tr_ns = 2.2 * r_eq * self.cfg.i2c_bus_capacitance_pf * 1e-3
                rise_severity = "PASS" if tr_ns <= self.cfg.i2c_max_rise_time_ns else "WARN"
                out.append(CheckResult(
                    "BUS-I2C-01", "PASS", f"{net} ({', '.join(r.ref for r in valid)})",
                    f"I2C pull-up on {net}", f"{r_eq / 1000:.2f} kΩ",
                    f"{self.cfg.i2c_pullup_min_ohm/1000:.1f}..{self.cfg.i2c_pullup_max_ohm/1000:.1f} kΩ",
                    "Equivalent resistance of in-range pull-ups.",
                ))
                out.append(CheckResult(
                    "BUS-I2C-02", rise_severity, net, f"I2C estimated rise time on {net}",
                    f"{tr_ns:.0f} ns", f"<= {self.cfg.i2c_max_rise_time_ns:.0f} ns",
                    f"RC estimate at {self.cfg.i2c_bus_capacitance_pf:.0f} pF bus capacitance.",
                ))
        return out

    def check_uart_connectors(self) -> List[CheckResult]:
        nets = {
            pin.net for comp in self.board.components.values() for pin in comp.pins
            if pin.net and classify_net(pin.net, self.board, self.cfg) == "UART"
        }
        out = []
        if not nets:
            return out
        for connector in (c for c in self.board.components.values() if c.category == "connector"):
            connector_nets = {p.net for p in connector.pins if p.net in nets}
            if not connector_nets:
                continue
            directions_by_net = {net: uart_net_directions(net) for net in connector_nets}
            directions = set().union(*directions_by_net.values())
            has_tx = "TX" in directions
            has_rx = "RX" in directions
            shorted = any(len(net_directions) > 1 for net_directions in directions_by_net.values())
            severity = "FAIL" if shorted else ("PASS" if has_tx and has_rx else "WARN")
            out.append(CheckResult(
                "BUS-UART-01", severity, connector.ref,
                "UART connector TX/RX availability",
                "TX and RX shorted" if shorted else f"{'TX' if has_tx else '-'} / {'RX' if has_rx else '-'}",
                "TX and RX",
                "Check the external TX-to-RX crossover at the peer.",
            ))
        return out

    def check_can_routing(self) -> List[CheckResult]:
        can_nets = {
            pin.net for comp in self.board.components.values() for pin in comp.pins
            if pin.net and classify_net(pin.net, self.board, self.cfg) == "CAN"
        }
        tokens = {net: set(net.upper().replace("-", "_").split("_")) for net in can_nets}
        high = sorted(net for net, parts in tokens.items() if "H" in parts or "CANH" in parts)
        low = sorted(net for net, parts in tokens.items() if "L" in parts or "CANL" in parts)
        if not high or not low:
            return []
        lengths = {
            net: sum(track.length_mm for track in self.board.tracks if track.net == net)
            for net in (high[0], low[0])
        }
        if not all(lengths.values()):
            return [CheckResult(
                "BUS-CAN-02", "WARN", f"{high[0]} / {low[0]}",
                "CAN differential route length skew", "Unavailable",
                "Routed lengths required",
                "One or both CAN nets have no routed track segments.",
            )]
        skew = abs(lengths[high[0]] - lengths[low[0]])
        return [CheckResult(
            "BUS-CAN-02", "PASS" if skew <= self.cfg.can_max_length_skew_mm else "WARN",
            f"{high[0]} / {low[0]}", "CAN differential route length skew",
            f"{skew:.2f} mm", f"<= {self.cfg.can_max_length_skew_mm:.2f} mm",
            f"Approximate net lengths: {lengths[high[0]]:.1f} mm and {lengths[low[0]]:.1f} mm.",
        )]

    def check_trace_ampacity(self) -> List[CheckResult]:
        out: List[CheckResult] = []
        worst_by_layer: Dict[str, tuple[float, float, float, str]] = {}
        for tr in self.board.tracks:
            ratio = tr.sim_current_a / max(0.05, tr.max_current_a)
            prev = worst_by_layer.get(tr.layer)
            if prev is None or ratio > prev[0]:
                worst_by_layer[tr.layer] = (ratio, tr.sim_current_a, tr.max_current_a, f"{tr.net or 'unassigned'} (w={tr.width_mm:.2f}mm)")
        for layer, (ratio, i_sim, i_max, desc) in sorted(worst_by_layer.items()):
            th_mm = self.board.copper_thickness_mm.get(layer, 0.035)
            sev = "PASS" if ratio <= 1.0 else ("WARN" if ratio <= 1.35 else "FAIL")
            out.append(CheckResult(
                "PCB-AMP-01",
                sev,
                layer,
                f"Peak trace current load on {layer} (ΔT={self.cfg.ampacity_delta_t_c:.0f}°C)",
                f"{i_sim:.2f} A ({ratio*100:.0f}%)",
                f"<= {i_max:.2f} A",
                f"Copper={th_mm*1000:.1f} µm, highest load on {desc}.",
            ))
        return out

    def check_thermal_hotspots(self) -> List[CheckResult]:
        if not self.board.thermal:
            return []
        th = self.board.thermal
        sev = "PASS" if th.max_temp_c < self.cfg.thermal_warn_c else ("WARN" if th.max_temp_c < self.cfg.thermal_fail_c else "FAIL")
        hot = max(th.comp_temps, key=th.comp_temps.get) if th.comp_temps else "Board"
        return [CheckResult("THM-01", sev, hot, f"Peak thermal hotspot ({self.cfg.substrate}, Tamb={self.cfg.ambient_temp_c:.0f}°C)",
            f"{th.max_temp_c:.1f} °C", f"< {self.cfg.thermal_warn_c:.0f} °C",
            f"Hottest: {hot} ({th.comp_temps.get(hot, th.max_temp_c):.1f} °C) @ Vin={self.cfg.sim_vin_v:.1f}V, Iload={self.cfg.sim_iload_a:.1f}A.")]

    def check_component_junction_limits(self) -> List[CheckResult]:
        if not self.board.thermal:
            return []
        out = []
        thermal = self.board.thermal
        for ref, comp in self.board.components.items():
            limit = comp.max_junction_temp_c
            junction_temp = thermal.comp_junction_temps_c.get(ref)
            if limit is None or junction_temp is None:
                continue
            uncertainty = thermal.comp_temp_uncertainty_c.get(ref, 0.0)
            low, high = junction_temp - uncertainty, junction_temp + uncertainty
            severity = "FAIL" if low >= limit else ("WARN" if high >= limit else "PASS")
            out.append(CheckResult(
                "THM-JCT-01",
                severity,
                ref,
                f"Estimated junction temperature ({comp.value})",
                f"{junction_temp:.1f} ± {uncertainty:.1f} °C",
                f"< {limit:.1f} °C",
                f"Effective thermal resistance={comp.thermal_resistance_c_per_w:.1f} °C/W.",
            ))
        return out


def export_report_markdown(path: Path, board: BoardModel, cfg: KifyConfig, results: List[CheckResult]) -> None:
    lines = [
        f"# KiFy Engineering Verification Report — {board.title or Path(board.file_path).name}", "",
        f"- **Substrate:** {cfg.substrate} (εr={cfg.effective_er():.2f}, k_th={cfg.effective_k_th():.2f} W/m·K)",
        f"- **Operating Point:** Vin = {cfg.sim_vin_v:.1f} V | I_load = {cfg.sim_iload_a:.1f} A | T_amb = {cfg.ambient_temp_c:.1f} °C",
        f"- **Board:** {board.outline.width:.1f} × {board.outline.height:.1f} mm | Layers: {', '.join(board.copper_layers)}", "",
        "## Physics & Engineering Proofs",
    ]
    for title, formula, subst in board.proofs:
        lines.extend([f"### {title}", f"- **Formula:** `{formula}`", f"- **Board Evaluation:** {subst}", ""])
    lines.append("## Verification Results")
    lines.append("| Status | Rule | Target | Check | Measured | Expected | Details |")
    lines.append("| :---: | :--- | :--- | :--- | :--- | :--- | :--- |")
    for r in results:
        lines.append(f"| **{r.severity}** | {r.rule_id} | {r.target} | {r.title} | {r.measured} | {r.expected} | {r.details} |")
    path.write_text("\n".join(lines), encoding="utf-8")


def export_report_csv(path: Path, results: List[CheckResult]) -> None:
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["Status", "Rule", "Target", "Check", "Measured", "Expected", "Details"])
        for r in results:
            w.writerow([r.severity, r.rule_id, r.target, r.title, r.measured, r.expected, r.details])