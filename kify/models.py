import csv
from dataclasses import dataclass, field
import json
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple


@dataclass
class StackupLayer:
    name: str
    layer_type: str
    thickness_mm: float
    epsilon_r: float = 4.5
    z_mm: float = 0.0


@dataclass
class Pin:
    number: str
    name: str
    pintype: str
    net: str
    role: str = "signal"
    x: float = 0.0
    y: float = 0.0
    size_x: float = 0.8
    size_y: float = 0.8
    rotation: float = 0.0
    is_tht: bool = False
    layer: str = "F.Cu"


@dataclass
class Component:
    ref: str
    value: str
    footprint: str
    layer: str
    x: float
    y: float
    rotation: float = 0.0
    description: str = ""
    category: str = "other"
    resistance_ohm: Optional[float] = None
    capacitance_f: Optional[float] = None
    inductance_h: Optional[float] = None
    voltage_rating_v: Optional[float] = None
    current_rating_a: Optional[float] = None
    power_dissipation_w: float = 0.0
    thermal_resistance_c_per_w: Optional[float] = None
    max_junction_temp_c: Optional[float] = None
    thermal_uncertainty_pct: float = 0.0
    v_ref_override: Optional[float] = None
    v_abs_max_override: Optional[float] = None
    measured_voltage_v: Optional[float] = None
    measured_temp_c: Optional[float] = None
    visible: bool = True
    datasheet_part: Optional[str] = None
    pins: List[Pin] = field(default_factory=list)
    min_x: float = 0.0
    min_y: float = 0.0
    max_x: float = 0.0
    max_y: float = 0.0

    @property
    def center_x(self) -> float:
        return 0.5 * (self.min_x + self.max_x)

    @property
    def center_y(self) -> float:
        return 0.5 * (self.min_y + self.max_y)

    @property
    def bbox_w(self) -> float:
        return max(1.0, self.max_x - self.min_x)

    @property
    def bbox_h(self) -> float:
        return max(1.0, self.max_y - self.min_y)

    def net_for_role(self, role: str) -> Optional[str]:
        for p in self.pins:
            if p.role == role and p.net:
                return p.net
        return None


@dataclass
class TrackSegment:
    net: str
    layer: str
    width_mm: float
    start: Tuple[float, float]
    end: Tuple[float, float]
    length_mm: float = 0.0
    impedance_ohm: float = 50.0
    resistance_mohm: float = 0.0
    max_current_a: float = 1.0
    sim_current_a: float = 0.0
    current_density_a_mm2: float = 0.0
    temp_rise_c: float = 0.0


@dataclass
class Via:
    x: float
    y: float
    size_mm: float
    drill_mm: float
    layers: Tuple[str, str]
    net: str
    max_current_a: float = 1.5
    sim_current_a: float = 0.0
    is_thermal: bool = False


@dataclass
class CopperZone:
    net: str
    layer: str
    points: List[Tuple[float, float]] = field(default_factory=list)


@dataclass
class KeepoutZone:
    layer: str
    points: List[Tuple[float, float]] = field(default_factory=list)
    no_tracks: bool = True
    no_vias: bool = True
    no_pour: bool = True
    no_footprints: bool = True


@dataclass
class BoardOutline:
    min_x: float = 0.0
    min_y: float = 0.0
    max_x: float = 50.0
    max_y: float = 50.0
    corner_radius: float = 0.0

    @property
    def width(self) -> float:
        return max(1.0, self.max_x - self.min_x)

    @property
    def height(self) -> float:
        return max(1.0, self.max_y - self.min_y)


@dataclass
class ThermalResult:
    grid: List[List[float]]
    min_temp_c: float
    max_temp_c: float
    hotspot_xy: Tuple[float, float]
    comp_temps: Dict[str, float] = field(default_factory=dict)
    comp_junction_temps_c: Dict[str, float] = field(default_factory=dict)
    comp_temp_uncertainty_c: Dict[str, float] = field(default_factory=dict)


@dataclass
class DiffPairResult:
    pair_name: str
    pos_net: str
    neg_net: str
    layer: str
    z_diff_ohm: float
    target_ohm: float
    spacing_mm: float
    width_mm: float


@dataclass
class ClearanceViolation:
    net_a: str
    net_b: str
    layer: str
    measured_mm: float
    required_mm: float
    voltage_diff_v: float
    xy: Tuple[float, float]
    details: str


@dataclass
class BoardModel:
    file_path: str
    title: str = ""
    copper_layers: List[str] = field(default_factory=lambda: ["F.Cu", "B.Cu"])
    stackup: List[StackupLayer] = field(default_factory=list)
    copper_thickness_mm: Dict[str, float] = field(default_factory=dict)
    outline: BoardOutline = field(default_factory=BoardOutline)
    components: Dict[str, Component] = field(default_factory=dict)
    tracks: List[TrackSegment] = field(default_factory=list)
    vias: List[Via] = field(default_factory=list)
    zones: List[CopperZone] = field(default_factory=list)
    keepouts: List[KeepoutZone] = field(default_factory=list)
    power_nets: set[str] = field(default_factory=set)
    rail_voltages: Dict[str, float] = field(default_factory=dict)
    schematic_netlist_source: str = ""
    schematic_net_by_pin: Dict[str, str] = field(default_factory=dict)
    schematic_net_pintypes: Dict[str, str] = field(default_factory=dict)
    hierarchical_sheets: List[str] = field(default_factory=list)
    thermal: Optional[ThermalResult] = None
    proofs: List[Tuple[str, str, str]] = field(default_factory=list)
    project_file_path: str = ""
    board_thickness_mm: float = 1.6
    project_design_rules: Dict[str, float] = field(default_factory=dict)
    project_netclasses: Dict[str, Dict[str, float]] = field(default_factory=dict)
    project_netclass_assignments: Dict[str, str] = field(default_factory=dict)
    text_variables: Dict[str, str] = field(default_factory=dict)
    rail_ir_drop_v: Dict[str, float] = field(default_factory=dict)
    comp_supply_voltage_v: Dict[str, float] = field(default_factory=dict)
    diff_pair_results: List[DiffPairResult] = field(default_factory=list)
    clearance_violations: List[ClearanceViolation] = field(default_factory=list)
    spice_result: Optional[Any] = None


@dataclass
class CheckResult:
    rule_id: str
    severity: str
    target: str
    title: str
    measured: str
    expected: str
    details: str


def import_measured_csv(board: BoardModel, csv_path: Path) -> int:
    """Imports lab measurements (columns: ref, voltage_v, temp_c) onto matching components."""
    updated = 0
    with open(csv_path, "r", encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        for row in reader:
            norm = {k.strip().lower(): (v.strip() if v is not None else "") for k, v in row.items() if k}
            ref = norm.get("ref") or norm.get("reference") or norm.get("designator")
            if not ref or ref not in board.components:
                continue
            comp = board.components[ref]
            v_str = norm.get("voltage_v") or norm.get("measured_voltage_v") or norm.get("voltage")
            t_str = norm.get("temp_c") or norm.get("measured_temp_c") or norm.get("temperature_c") or norm.get("temp")
            changed = False
            if v_str:
                try:
                    comp.measured_voltage_v = float(v_str)
                    changed = True
                except ValueError:
                    pass
            if t_str:
                try:
                    comp.measured_temp_c = float(t_str)
                    changed = True
                except ValueError:
                    pass
            if changed:
                updated += 1
    return updated


def sidecar_db_path(pcb_path: str | Path) -> Path:
    return Path(pcb_path).resolve().parent / "KiFy.json"


def save_project_db(board: BoardModel, cfg, results: List[CheckResult]) -> Path:
    path = sidecar_db_path(board.file_path)
    comp_overrides = {}
    for ref, c in board.components.items():
        comp_overrides[ref] = {
            "category": c.category,
            "voltage_rating_v": c.voltage_rating_v,
            "power_dissipation_w": c.power_dissipation_w,
            "thermal_resistance_c_per_w": c.thermal_resistance_c_per_w,
            "max_junction_temp_c": c.max_junction_temp_c,
            "thermal_uncertainty_pct": c.thermal_uncertainty_pct,
            "v_ref_override": c.v_ref_override,
            "v_abs_max_override": c.v_abs_max_override,
            "measured_voltage_v": c.measured_voltage_v,
            "measured_temp_c": c.measured_temp_c,
            "visible": c.visible,
            "pin_roles": {p.number: p.role for p in c.pins},
        }
    payload = {
        "kify_version": "0.3",
        "pcb_file": Path(board.file_path).name,
        "project_file": Path(board.project_file_path).name if board.project_file_path else "",
        "config": cfg.to_dict(),
        "project_design_rules": dict(board.project_design_rules),
        "project_netclasses": dict(board.project_netclasses),
        "project_netclass_assignments": dict(board.project_netclass_assignments),
        "text_variables": dict(board.text_variables),
        "components": comp_overrides,
        "last_summary": {
            "pass": sum(1 for r in results if r.severity == "PASS"),
            "warn": sum(1 for r in results if r.severity == "WARN"),
            "fail": sum(1 for r in results if r.severity == "FAIL"),
            "max_temp_c": round(board.thermal.max_temp_c, 2) if board.thermal else None,
        },
    }
    path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    return path


def load_project_db(board: BoardModel, cfg) -> bool:
    path = sidecar_db_path(board.file_path)
    if not path.exists():
        return False
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
        if "config" in payload:
            cfg.update_from_dict(payload["config"])
        if "project_design_rules" in payload and not board.project_design_rules:
            board.project_design_rules = dict(payload["project_design_rules"])
        if "project_netclasses" in payload and not board.project_netclasses:
            board.project_netclasses = dict(payload["project_netclasses"])
        if "project_netclass_assignments" in payload and not board.project_netclass_assignments:
            board.project_netclass_assignments = dict(payload["project_netclass_assignments"])
        if "text_variables" in payload and not board.text_variables:
            board.text_variables = dict(payload["text_variables"])
        comp_map = payload.get("components", {})
        for ref, ov in comp_map.items():
            c = board.components.get(ref)
            if not c:
                continue
            c.category = ov.get("category", c.category)
            c.voltage_rating_v = ov.get("voltage_rating_v", c.voltage_rating_v)
            c.power_dissipation_w = float(ov.get("power_dissipation_w", c.power_dissipation_w))
            c.thermal_resistance_c_per_w = ov.get("thermal_resistance_c_per_w", c.thermal_resistance_c_per_w)
            c.max_junction_temp_c = ov.get("max_junction_temp_c", c.max_junction_temp_c)
            c.thermal_uncertainty_pct = float(ov.get("thermal_uncertainty_pct", c.thermal_uncertainty_pct))
            c.v_ref_override = ov.get("v_ref_override", c.v_ref_override)
            c.v_abs_max_override = ov.get("v_abs_max_override", c.v_abs_max_override)
            c.measured_voltage_v = ov.get("measured_voltage_v", c.measured_voltage_v)
            c.measured_temp_c = ov.get("measured_temp_c", c.measured_temp_c)
            c.visible = bool(ov.get("visible", True))
            proles = ov.get("pin_roles", {})
            for p in c.pins:
                if p.number in proles:
                    p.role = proles[p.number]
        return True
    except Exception:
        return False