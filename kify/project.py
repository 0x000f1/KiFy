from dataclasses import dataclass, field
import json
from pathlib import Path
import re
from typing import Any, Dict, List, Optional

from .config import KifyConfig, NET_CLASSES
from .kicad_parser import (
    estimate_power_w,
    infer_category,
    parse_capacitance,
    parse_current,
    parse_inductance,
    parse_resistance,
    parse_voltage,
)
from .models import BoardModel

_VAR_RE = re.compile(r"\$\{([A-Za-z0-9_.-]+)\}")

_KICAD_NETCLASS_MAP = {
    "POWER": "POWER_FLAG",
    "PWR": "POWER_FLAG",
    "HV": "POWER_FLAG",
    "HIGH_CURRENT": "POWER_FLAG",
    "GND": "GND",
    "GROUND": "GND",
    "I2C": "I2C",
    "UART": "UART",
    "CAN": "CAN",
    "PWM": "PWM",
    "TACHO": "TACHO",
    "USB": "USB",
    "WATCHDOG": "WATCHDOG",
}


@dataclass
class KicadProjectData:
    project_path: Path
    project_name: str
    pcb_path: Path
    schematic_path: Optional[Path] = None
    fallback_netlist_path: Optional[Path] = None
    board_thickness_mm: float = 1.6
    design_rules: Dict[str, float] = field(default_factory=dict)
    netclasses: Dict[str, Dict[str, float]] = field(default_factory=dict)
    netclass_assignments: Dict[str, str] = field(default_factory=dict)
    text_variables: Dict[str, str] = field(default_factory=dict)


def resolve_kicad_variables(text: str, variables: Dict[str, str]) -> str:
    if not text or "${" not in text or not variables:
        return text
    return _VAR_RE.sub(lambda m: variables.get(m.group(1), m.group(0)), text)


def find_companion_project(pcb_path: Path) -> Optional[Path]:
    candidate = pcb_path.with_suffix(".kicad_pro")
    if candidate.is_file():
        return candidate
    projects = sorted(pcb_path.parent.glob("*.kicad_pro"))
    return projects[0] if len(projects) == 1 else None


def _map_kicad_netclass_to_kify(nc_name: str) -> Optional[str]:
    upper = nc_name.strip().upper().replace("-", "_")
    if upper in NET_CLASSES and upper != "AUTO":
        return upper
    for token, mapped in _KICAD_NETCLASS_MAP.items():
        if token in upper:
            return mapped
    return None


def load_kicad_project(pro_path: Path) -> KicadProjectData:
    pro_path = pro_path.resolve()
    if not pro_path.is_file():
        raise FileNotFoundError(f"KiCad project file not found: {pro_path}")

    try:
        raw: Dict[str, Any] = json.loads(pro_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"Invalid KiCad project file ({pro_path.name}): {exc}") from exc

    if not isinstance(raw, dict):
        raise ValueError(f"Invalid KiCad project structure in {pro_path.name}")

    stem = pro_path.stem
    folder = pro_path.parent

    pcb_path = folder / f"{stem}.kicad_pcb"
    if not pcb_path.is_file():
        pcbs = sorted(folder.glob("*.kicad_pcb"))
        if not pcbs:
            raise FileNotFoundError(f"No .kicad_pcb file found alongside {pro_path.name}")
        pcb_path = pcbs[0]

    sch_path: Optional[Path] = folder / f"{stem}.kicad_sch"
    if not sch_path.is_file():
        schs = sorted(folder.glob("*.kicad_sch"))
        sch_path = schs[0] if schs else None

    fallback_netlist: Optional[Path] = None
    for ext in (".xml", ".net"):
        cand = folder / f"{stem}{ext}"
        if cand.is_file():
            fallback_netlist = cand
            break

    board_sec = raw.get("board") if isinstance(raw.get("board"), dict) else {}
    ds_sec = board_sec.get("design_settings") if isinstance(board_sec.get("design_settings"), dict) else {}
    defaults_sec = ds_sec.get("defaults") if isinstance(ds_sec.get("defaults"), dict) else {}
    rules_sec = ds_sec.get("rules") if isinstance(ds_sec.get("rules"), dict) else {}

    board_thickness = float(defaults_sec.get("board_thickness", 1.6) or 1.6)
    design_rules: Dict[str, float] = {}
    for key in (
        "min_track_width",
        "min_via_diameter",
        "min_via_drill",
        "min_clearance",
        "min_copper_edge_clearance",
        "solder_mask_min_width",
    ):
        val = rules_sec.get(key)
        if isinstance(val, (int, float)) and val > 0:
            design_rules[key] = float(val)

    net_sec = raw.get("net_settings") if isinstance(raw.get("net_settings"), dict) else {}
    netclasses: Dict[str, Dict[str, float]] = {}
    netclass_assignments: Dict[str, str] = {}

    for nc in net_sec.get("classes", []) if isinstance(net_sec.get("classes"), list) else []:
        if not isinstance(nc, dict) or not nc.get("name"):
            continue
        nc_name = str(nc["name"])
        nc_props: Dict[str, float] = {}
        for prop in ("clearance", "track_width", "via_diameter", "via_drill", "diff_pair_width", "diff_pair_gap"):
            if isinstance(nc.get(prop), (int, float)):
                nc_props[prop] = float(nc[prop])
        netclasses[nc_name] = nc_props
        if isinstance(nc.get("nets"), list):
            for net_item in nc["nets"]:
                if net_item:
                    netclass_assignments[str(net_item)] = nc_name

    raw_assign = net_sec.get("netclass_assignments")
    if isinstance(raw_assign, dict):
        for net_name, nc_name in raw_assign.items():
            if net_name and nc_name:
                netclass_assignments[str(net_name)] = str(nc_name)

    text_vars: Dict[str, str] = {}
    raw_vars = raw.get("text_variables")
    if isinstance(raw_vars, dict):
        for k, v in raw_vars.items():
            if v is not None:
                text_vars[str(k)] = str(v)

    return KicadProjectData(
        project_path=pro_path,
        project_name=stem,
        pcb_path=pcb_path,
        schematic_path=sch_path,
        fallback_netlist_path=fallback_netlist,
        board_thickness_mm=board_thickness,
        design_rules=design_rules,
        netclasses=netclasses,
        netclass_assignments=netclass_assignments,
        text_variables=text_vars,
    )


def apply_kicad_project(
    board: BoardModel,
    project: KicadProjectData,
    cfg: KifyConfig,
    db=None,
) -> List[str]:
    """Applies .kicad_pro rules, netclasses, and text variables onto BoardModel and KifyConfig."""
    notes: List[str] = []
    board.project_file_path = str(project.project_path)
    board.board_thickness_mm = project.board_thickness_mm
    board.project_design_rules = dict(project.design_rules)
    board.project_netclasses = {k: dict(v) for k, v in project.netclasses.items()}
    board.project_netclass_assignments = dict(project.netclass_assignments)
    board.text_variables = dict(project.text_variables)

    if project.text_variables:
        if board.title:
            board.title = resolve_kicad_variables(board.title, project.text_variables)
        for comp in board.components.values():
            old_val = comp.value
            old_desc = comp.description
            comp.value = resolve_kicad_variables(comp.value, project.text_variables)
            comp.description = resolve_kicad_variables(comp.description, project.text_variables)
            if comp.value != old_val or comp.description != old_desc:
                spec = db.match(comp.value) if db is not None else None
                if spec:
                    comp.datasheet_part = spec["part"]
                    comp.category = spec.get("category", comp.category)
                else:
                    comp.category = infer_category(comp.ref, comp.value, comp.description)
                if comp.category in ("resistor", "shunt_resistor") and comp.resistance_ohm is None:
                    comp.resistance_ohm = parse_resistance(comp.value)
                if comp.category == "capacitor" and comp.capacitance_f is None:
                    comp.capacitance_f = parse_capacitance(comp.value)
                if comp.category == "inductor" and comp.inductance_h is None:
                    comp.inductance_h = parse_inductance(comp.value)
                if comp.voltage_rating_v is None:
                    comp.voltage_rating_v = parse_voltage(comp.value) or parse_voltage(comp.description)
                if comp.current_rating_a is None:
                    comp.current_rating_a = parse_current(comp.value) or parse_current(comp.description)
                comp.power_dissipation_w = estimate_power_w(comp, spec)
        notes.append(f"Resolved {len(project.text_variables)} KiCad text variables")

    mapped_count = 0
    for net_name, kicad_nc in project.netclass_assignments.items():
        kify_cls = _map_kicad_netclass_to_kify(kicad_nc)
        if kify_cls and net_name not in cfg.net_classes:
            cfg.net_classes[net_name] = kify_cls
            mapped_count += 1
        if kify_cls == "POWER_FLAG":
            board.power_nets.add(net_name)

    if mapped_count:
        notes.append(f"Mapped {mapped_count} project netclass assignments")
    if project.design_rules:
        notes.append(f"Loaded {len(project.design_rules)} board design rules")
    return notes