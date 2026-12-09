from collections import defaultdict
from dataclasses import dataclass
from html import escape
from pathlib import Path
from typing import Dict, Iterable, List

from PySide6.QtCore import QUrl
from PySide6.QtGui import QFont, QImage, QPageLayout, QPdfWriter, QTextDocument

from .config import KifyConfig
from .models import BoardModel, CheckResult
from .netlist import compare_board_netlist
from .physics import scaled_comp_power
from .signal_sim import PacketTraceReport, StressEvent


@dataclass(frozen=True)
class BoardScore:
    value: int
    grade: str
    deductions: Dict[str, int]


def calculate_board_score(
    results: Iterable[CheckResult],
    stress_events: Iterable[StressEvent],
    max_temp_c: float,
    thermal_warn_c: float,
) -> BoardScore:
    """Return a transparent, heuristic screening score; it is not a compliance rating."""
    checks = list(results)
    events = list(stress_events)
    deductions = {
        "Failed checks": min(60, 10 * sum(result.severity == "FAIL" for result in checks)),
        "Warnings": min(20, 3 * sum(result.severity == "WARN" for result in checks)),
        "Critical stress events": min(
            30, 8 * sum(event.severity == "CRITICAL" for event in events)
        ),
        "Other stress events": min(
            12, 2 * sum(event.severity != "CRITICAL" for event in events)
        ),
        "Temperature above warning limit": min(
            20, int(max(0.0, max_temp_c - thermal_warn_c) * 0.5)
        ),
    }
    value = max(0, 100 - sum(deductions.values()))
    grade = "A" if value >= 90 else "B" if value >= 80 else "C" if value >= 70 else "D" if value >= 60 else "F"
    return BoardScore(value, grade, deductions)


def _table(headers: List[str], rows: Iterable[Iterable[object]]) -> str:
    head = "".join(f"<th>{escape(str(value))}</th>" for value in headers)
    body = []
    for row in rows:
        cells = "".join(f"<td>{escape(str(value))}</td>" for value in row)
        body.append(f"<tr>{cells}</tr>")
    return f"<table><thead><tr>{head}</tr></thead><tbody>{''.join(body)}</tbody></table>"


def _compact_pin_summary(comp) -> str:
    connected: List[str] = []
    unconnected_count = 0
    for pin in comp.pins:
        if not pin.net or pin.net.lower().startswith("unconnected-("):
            unconnected_count += 1
            continue
        connected.append(f"{pin.number}:{pin.name or '-'}[{pin.role}]→{pin.net}")
    if len(connected) > 16:
        shown = "; ".join(connected[:16]) + f"; +{len(connected) - 16} more"
    else:
        shown = "; ".join(connected)
    if unconnected_count:
        shown = f"{shown}; ({unconnected_count} NC)" if shown else f"{unconnected_count} NC"
    return shown or "No pin data"


def build_report_html(
    board: BoardModel,
    cfg: KifyConfig,
    results: List[CheckResult],
    stress_events: List[StressEvent],
    images: Dict[str, QImage] | None = None,
    packet_report: PacketTraceReport | None = None,
) -> tuple[str, BoardScore]:
    thermal = board.thermal
    max_temp = thermal.max_temp_c if thermal else cfg.ambient_temp_c
    score = calculate_board_score(results, stress_events, max_temp, cfg.thermal_warn_c)
    checks_by_severity = {
        severity: sum(result.severity == severity for result in results)
        for severity in ("PASS", "WARN", "FAIL")
    }
    hotspot = "Unavailable"
    if thermal and thermal.comp_temps:
        hotspot = max(thermal.comp_temps, key=thermal.comp_temps.__getitem__)
    outline = board.outline

    sheets_text = ", ".join(board.hierarchical_sheets) if board.hierarchical_sheets else "Root only"
    summary_rows = [
        ("Board", board.title or Path(board.file_path).name or "Untitled"),
        ("Project file", Path(board.project_file_path).name if board.project_file_path else "Not loaded"),
        ("Schematic netlist", Path(board.schematic_netlist_source).name if board.schematic_netlist_source else "Not imported"),
        ("Hierarchical sheets", sheets_text),
        ("Outline", f"{outline.width:.2f} × {outline.height:.2f} mm (thickness {board.board_thickness_mm:.2f} mm)"),
        ("Components / tracks / vias / zones / keepouts",
         f"{len(board.components)} / {len(board.tracks)} / {len(board.vias)} / {len(board.zones)} / {len(board.keepouts)}"),
        ("Copper layers", ", ".join(board.copper_layers)),
        ("Simulation point",
         f"{cfg.sim_vin_v:.2f} V, {cfg.sim_iload_a:.2f} A, "
         f"{cfg.sim_duration_min / 60.0:.2f} h, {cfg.ambient_temp_c:.1f} °C"),
        ("Substrate", f"{cfg.substrate}; εr={cfg.effective_er():.3f}, k={cfg.effective_k_th():.3f} W/m·K"),
        ("Thermal peak", f"{max_temp:.2f} °C; hotspot {hotspot}"),
        ("Checks", f"{checks_by_severity['PASS']} PASS / {checks_by_severity['WARN']} WARN / {checks_by_severity['FAIL']} FAIL"),
    ]

    stackup_rows = [
        (layer.name, layer.layer_type, f"{layer.thickness_mm:.4f}", f"{layer.epsilon_r:.3f}", f"{layer.z_mm:.3f}")
        for layer in board.stackup
    ] or [("No stackup data", "", "", "", "")]

    route_groups: dict[tuple[str, str], list] = defaultdict(list)
    for track in board.tracks:
        route_groups[(track.layer, track.net)].append(track)
    route_rows = []
    for (layer, net), tracks in sorted(route_groups.items()):
        route_rows.append((
            layer,
            net or "(unassigned)",
            len(tracks),
            f"{sum(track.length_mm for track in tracks):.2f}",
            f"{min(track.width_mm for track in tracks):.3f}–{max(track.width_mm for track in tracks):.3f}",
            f"{min(track.impedance_ohm for track in tracks):.2f}–{max(track.impedance_ohm for track in tracks):.2f}",
            f"{max(track.current_density_a_mm2 for track in tracks):.2f}",
        ))
    if not route_rows:
        route_rows = [("No track data", "", "", "", "", "", "")]

    component_rows = []
    for comp in sorted(board.components.values(), key=lambda item: item.ref):
        temp = thermal.comp_temps.get(comp.ref) if thermal else None
        junction_temp = thermal.comp_junction_temps_c.get(comp.ref) if thermal else None
        junction_uncertainty = thermal.comp_temp_uncertainty_c.get(comp.ref, 0.0) if thermal else 0.0
        operating_temp = f"{temp:.1f} °C" if temp is not None else "N/A"
        if junction_temp is not None:
            operating_temp += f" (Tj {junction_temp:.1f}±{junction_uncertainty:.1f}°C)"
        ratings = (
            f"{comp.voltage_rating_v:.0f}V" if comp.voltage_rating_v is not None else "-"
        ) + " / " + (
            f"{comp.current_rating_a:.2f}A" if comp.current_rating_a is not None else "-"
        )
        measured_parts = []
        if comp.measured_voltage_v is not None:
            measured_parts.append(f"{comp.measured_voltage_v:.2f}V")
        if comp.measured_temp_c is not None:
            delta_str = f" ({comp.measured_temp_c - temp:+.1f}°C)" if temp is not None else ""
            measured_parts.append(f"{comp.measured_temp_c:.1f}°C{delta_str}")
        measured = " / ".join(measured_parts) if measured_parts else "-"
        short_fp = comp.footprint.split(":", 1)[-1]
        component_rows.append((
            comp.ref,
            f"{comp.value} [{comp.category}]",
            f"{short_fp} ({comp.layer})",
            operating_temp,
            f"{scaled_comp_power(comp, cfg.sim_vin_v, cfg.sim_iload_a):.3f}",
            ratings,
            measured,
            _compact_pin_summary(comp),
        ))
    if not component_rows:
        component_rows = [("No components", "", "", "", "", "", "", "")]

    result_rows = [
        (result.severity, result.rule_id, result.target, result.title, result.measured, result.expected, result.details)
        for result in results
    ] or [("—", "—", "No verification results", "", "", "", "")]
    event_rows = [
        (event.rank, event.ref, event.severity, event.reason)
        for event in stress_events
    ] or [("—", "—", "No events", "")]
    rail_rows = [
        (
            net,
            f"{voltage:.3f}",
            f"{cfg.rail_currents_a.get(net, cfg.sim_iload_a):.3f}",
            f"{board.rail_ir_drop_v[net] * 1000.0:.1f} mV" if net in board.rail_ir_drop_v else "—",
        )
        for net, voltage in sorted(board.rail_voltages.items())
    ] or [
        (net, "Not measured", f"{current:.3f}", "—")
        for net, current in sorted(cfg.rail_currents_a.items())
    ]
    diff_pair_rows = [
        (dp.pair_name, dp.layer, f"{dp.width_mm:.3f}", f"{dp.spacing_mm:.3f}", f"{dp.z_diff_ohm:.1f}", f"{dp.target_ohm:.1f}")
        for dp in board.diff_pair_results
    ] or [("No routed differential pairs detected", "", "", "", "", "")]
    clearance_rows = [
        (v.layer, f"{v.net_a} / {v.net_b}", f"{v.voltage_diff_v:.1f} V", f"{v.measured_mm:.3f} mm", f">= {v.required_mm:.3f} mm", v.details)
        for v in board.clearance_violations
    ] or [("No copper clearance violations detected", "", "", "", "", "")]
    net_class_rows = [
        (net, net_class)
        for net, net_class in sorted(cfg.net_classes.items())
    ] or [("No custom net classes", "")]
    proof_rows = [
        (title, formula, result)
        for title, formula, result in board.proofs
    ] or [("No proof data", "", "")]
    netlist_rows = [
        (diff.ref, diff.pin, diff.schematic_net or "NC", diff.pcb_net or "NC", diff.status)
        for diff in compare_board_netlist(board)
    ] or [("Synchronized / no differences", "", "", "", "")]
    if packet_report:
        signal_rows = [
            ("Protocol", packet_report.protocol),
            ("Sample payload", packet_report.payload),
            ("Receive status", packet_report.rx_status),
            ("Active nets", ", ".join(sorted(packet_report.active_nets)) or "None"),
            ("Visited components", ", ".join(packet_report.visited_components) or "None"),
            ("Pull-ups / pull-downs", " / ".join((
                ", ".join(packet_report.pull_ups) or "None",
                ", ".join(packet_report.pull_downs) or "None",
            ))),
            ("Series resistors", ", ".join(packet_report.series_resistors) or "None"),
            ("ESD protection", ", ".join(packet_report.esd_protections) or "None"),
            ("Diagnostics", "; ".join(packet_report.diagnostics) or packet_report.summary_text),
        ]
    else:
        signal_rows = [("No static signal check has been run", "")]

    deductions = "".join(
        f"<li>{escape(name)}: −{amount}</li>"
        for name, amount in score.deductions.items()
    )
    image_html = ""
    if images:
        for key, title in (("board-view", "Current PCB view"), ("thermal-plot", "Thermal plot")):
            if key in images and not images[key].isNull():
                image_html += (
                    f"<h2>{title}</h2><p class='image'><img src='{key}' "
                    "width='720' /></p>"
                )

    html = f"""<!doctype html>
<html><head><meta charset="utf-8"><style>
body {{ font-family: sans-serif; color: #20252b; font-size: 8.5pt; }}
h1 {{ color: #174a73; font-size: 21pt; margin-bottom: 4px; }}
h2 {{ color: #174a73; border-bottom: 1px solid #8da7ba; padding-bottom: 2px; margin-top: 16px; }}
.subtitle {{ color: #5b6872; }}
.score {{ background: #e8f1f7; border: 1px solid #8da7ba; padding: 8px; font-size: 13pt; }}
table {{ border-collapse: collapse; width: 100%; margin: 4px 0 10px; }}
th {{ background: #dce8f0; color: #18384f; text-align: left; font-size: 8pt; }}
td, th {{ border: 1px solid #c5d0d8; padding: 3px 4px; vertical-align: top; word-wrap: break-word; }}
tr {{ page-break-inside: avoid; }}
.image {{ text-align: center; }}
.small {{ font-size: 7.5pt; color: #59636b; }}
</style></head><body>
<h1>KiFy Board Analysis Report</h1>
<p class="subtitle">Generated by KiFy · {escape(board.file_path or 'unsaved board')}</p>
<p class="score"><b>Board score: {score.value}/100 · Grade {score.grade}</b></p>
<p class="small">Heuristic screening score, not a certification or sign-off. Deductions are capped by category.</p>
<p class="small">Scoring: start at 100; −10 per failed check (max 60), −3 per warning (max 20), −8 per critical stress event (max 30), −2 per other stress event (max 12), and −0.5 per °C above the thermal warning limit (max 20).</p>
<ul>{deductions}</ul>
<h2>Board summary</h2>
{_table(["Item", "Value"], summary_rows)}
<h2>Stackup</h2>
{_table(["Layer", "Type", "Thickness (mm)", "εr", "Z (mm)"], stackup_rows)}
<h2>Power rails & DC IR-Drop</h2>
{_table(["Net", "Voltage (V)", "Configured current (A)", "Worst-case IR drop"], rail_rows)}
<h2>Differential pairs</h2>
{_table(["Pair", "Layer", "Width (mm)", "Edge gap (mm)", "Zdiff (Ω)", "Target (Ω)"], diff_pair_rows)}
<h2>Copper clearance screening (IPC-2221B)</h2>
{_table(["Layer", "Nets", "ΔV", "Measured gap", "Required", "Details"], clearance_rows)}
<h2>Custom net classes</h2>
{_table(["Net", "Class"], net_class_rows)}
<h2>Route summary by layer and net</h2>
{_table(["Layer", "Net", "Segments", "Length (mm)", "Width range (mm)", "Z₀ range (Ω)", "Peak J (A/mm²)"], route_rows)}
<h2>Components</h2>
{_table(["Ref", "Part / category", "Footprint (layer)", "Temp", "Power (W)", "Rating", "Lab V / T", "Connected pins"], component_rows)}
<h2>Schematic / PCB connectivity</h2>
{_table(["Ref", "Pin", "Schematic net", "PCB net", "Comparison"], netlist_rows)}
<h2>Verification results</h2>
{_table(["Severity", "Rule", "Target", "Check", "Measured", "Expected", "Details"], result_rows)}
<h2>Static signal check</h2>
{_table(["Field", "Result"], signal_rows)}
<h2>Stress / failure sequence</h2>
{_table(["Order", "Component", "Severity", "Estimated event"], event_rows)}
<h2>Engineering proofs</h2>
{_table(["Proof", "Formula", "Substituted result"], proof_rows)}
{image_html}
<p class="small">KiFy results are estimates based on imported board geometry, configured operating conditions, and available component data. Validate critical designs with component datasheets and physical measurements.</p>
</body></html>"""
    return html, score


def write_report_pdf(
    path: Path,
    html: str,
    images: Dict[str, QImage] | None = None,
) -> None:
    writer = QPdfWriter(str(path))
    writer.setResolution(96)
    writer.setPageOrientation(QPageLayout.Orientation.Landscape)
    document = QTextDocument()
    document.setDefaultFont(QFont("Sans Serif", 9))
    for name, image in (images or {}).items():
        if not image.isNull():
            document.addResource(QTextDocument.ResourceType.ImageResource, QUrl(name), image)
    document.setHtml(html)
    document.print_(writer)
    if not path.is_file() or path.stat().st_size == 0:
        raise OSError(f"PDF writer did not create an output file: {path}")
    with path.open("rb") as report_file:
        if report_file.read(5) != b"%PDF-":
            raise OSError(f"PDF output is invalid: {path}")