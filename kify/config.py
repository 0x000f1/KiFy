from dataclasses import asdict, dataclass, field
import json
from pathlib import Path
from typing import Dict

PCB_SUBSTRATES: Dict[str, Dict[str, float | str]] = {
    "FR-4 Standard (Tg140)": {"er": 4.5, "k_th": 0.35, "tan_d": 0.020, "max_temp_c": 130.0},
    "FR-4 High-Tg (Tg170)": {"er": 4.3, "k_th": 0.40, "tan_d": 0.016, "max_temp_c": 150.0},
    "Semi-Flex / Flex-Rigid (PI)": {"er": 3.4, "k_th": 0.20, "tan_d": 0.008, "max_temp_c": 160.0},
    "Rogers RO4350B (RF)": {"er": 3.48, "k_th": 0.69, "tan_d": 0.0037, "max_temp_c": 200.0},
    "Aluminum IMS (MCPCB)": {"er": 4.2, "k_th": 2.00, "tan_d": 0.015, "max_temp_c": 150.0},
}

NET_CLASSES = ["AUTO", "POWER_FLAG", "GND", "I2C", "UART", "CAN", "PWM", "TACHO", "USB", "WATCHDOG", "SIGNAL"]


@dataclass
class KifyConfig:
    theme: str = "KiCad Dark"
    solder_mask_color: str = "#0d3b26"
    grid_mm: float = 1.0
    show_grid: bool = True
    show_silkscreen: bool = True
    show_pads: bool = True
    show_vias: bool = True
    show_zones: bool = True
    show_3d_bodies: bool = True
    show_labels: bool = True
    track_opacity: float = 0.90
    zone_opacity: float = 0.28
    heatmap_opacity: float = 0.68

    substrate: str = "FR-4 Standard (Tg140)"
    custom_er: float = 4.5
    custom_k_th: float = 0.35

    formula_z0_microstrip: str = "(87.0 / sqrt(er + 1.41)) * log((5.98 * h) / (0.8 * w + t))"
    formula_ipc_ampacity: str = "k * (dT ** 0.44) * (area_sqmil ** 0.725)"
    formula_fb_vout: str = "vref * (1.0 + r_top / r_bot)"

    cap_derating_pass: float = 2.0
    cap_derating_warn: float = 1.5
    fb_tolerance_pass_pct: float = 2.0
    fb_tolerance_warn_pct: float = 5.0
    decoupling_default_max_mm: float = 6.0
    i2c_pullup_min_ohm: float = 1500.0
    i2c_pullup_max_ohm: float = 10000.0
    i2c_bus_capacitance_pf: float = 30.0
    i2c_max_rise_time_ns: float = 1000.0
    can_max_length_skew_mm: float = 5.0
    ampacity_delta_t_c: float = 10.0
    min_signal_ampacity_a: float = 0.30
    target_impedance_ohm: float = 50.0
    diff_impedance_tol_pct: float = 15.0
    max_ir_drop_pct: float = 3.0
    via_max_temp_rise_c: float = 15.0
    enforce_ipc_clearance: bool = True
    thermal_warn_c: float = 65.0
    thermal_fail_c: float = 85.0

    # Configurable & Simulation-Adaptive Legend Scales
    legend_thermal_mode: str = "auto"        # "auto" | "limits" | "manual"
    legend_thermal_min_c: float = 25.0
    legend_thermal_max_c: float = 55.0
    legend_current_mode: str = "auto"        # "auto" | "manual"
    legend_current_min_a_mm2: float = 0.0
    legend_current_max_a_mm2: float = 20.0
    legend_impedance_mode: str = "target"    # "target" | "auto" | "manual"
    legend_impedance_min_ohm: float = 30.0
    legend_impedance_max_ohm: float = 75.0
    legend_impedance_tol_pct: float = 15.0
    legend_flow_min_a: float = 0.10

    # Live Operating Point & Runtime (1..100V, 0.1..15A, 1..600 min / 10h)
    sim_vin_v: float = 24.0
    sim_iload_a: float = 5.0
    sim_duration_min: float = 600.0
    ambient_temp_c: float = 25.0
    copper_spreading_factor: float = 1.0
    thermal_grid_res: int = 56
    anim_speed: float = 1.0
    net_classes: Dict[str, str] = field(default_factory=dict)
    rail_currents_a: Dict[str, float] = field(default_factory=lambda: {
        "+V_IN_MAIN": 5.0,
        "/Power Input/V_PROTECTED": 5.0,
        "+5V": 1.2,
        "+3.3V": 0.4,
        "GND": 5.0,
    })

    layer_colors: Dict[str, str] = field(default_factory=lambda: {
        "F.Cu": "#c83434",
        "In1.Cu": "#c2a83e",
        "In2.Cu": "#389c6b",
        "B.Cu": "#3b78d8",
        "F.SilkS": "#d9e2ec",
        "B.SilkS": "#8fb3d9",
        "Edge.Cuts": "#e6d84c",
        "Via": "#c8d1dc",
    })

    @property
    def default_input_voltage_v(self) -> float:
        return self.sim_vin_v

    @default_input_voltage_v.setter
    def default_input_voltage_v(self, val: float) -> None:
        self.sim_vin_v = val

    def effective_er(self) -> float:
        sub = PCB_SUBSTRATES.get(self.substrate)
        return float(sub["er"]) if sub else self.custom_er

    def effective_k_th(self) -> float:
        sub = PCB_SUBSTRATES.get(self.substrate)
        return float(sub["k_th"]) if sub else self.custom_k_th

    def resolve_thermal_legend_range(self, board=None) -> tuple[float, float]:
        if self.legend_thermal_mode == "manual":
            lo = float(self.legend_thermal_min_c)
            hi = max(lo + 1.0, float(self.legend_thermal_max_c))
            return lo, hi
        if self.legend_thermal_mode == "limits":
            lo = float(self.ambient_temp_c)
            hi = max(lo + 5.0, float(self.thermal_fail_c))
            return lo, hi
        if board is not None and getattr(board, "thermal", None) is not None:
            lo = float(board.thermal.min_temp_c)
            hi = float(board.thermal.max_temp_c)
            if hi - lo < 1.0:
                hi = lo + 1.0
            return lo, hi
        lo = float(self.ambient_temp_c)
        hi = max(lo + 5.0, float(self.legend_thermal_max_c))
        return lo, hi

    def resolve_current_legend_range(self, board=None) -> tuple[float, float]:
        if self.legend_current_mode == "manual":
            lo = max(0.0, float(self.legend_current_min_a_mm2))
            hi = max(lo + 0.5, float(self.legend_current_max_a_mm2))
            return lo, hi
        if board is not None and getattr(board, "tracks", None):
            densities = [float(t.current_density_a_mm2) for t in board.tracks]
            hi = max(densities) if densities else 1.0
            return 0.0, max(0.5, hi)
        return 0.0, max(0.5, float(self.legend_current_max_a_mm2))

    def resolve_impedance_legend_range(self, board=None) -> tuple[float, float]:
        if self.legend_impedance_mode == "manual":
            lo = max(1.0, float(self.legend_impedance_min_ohm))
            hi = max(lo + 1.0, float(self.legend_impedance_max_ohm))
            return lo, hi
        if self.legend_impedance_mode == "auto" and board is not None and getattr(board, "tracks", None):
            vals = [float(t.impedance_ohm) for t in board.tracks]
            if vals:
                lo, hi = min(vals), max(vals)
                if hi - lo < 1.0:
                    lo = max(1.0, lo - 2.5)
                    hi = hi + 2.5
                return lo, hi
        target = max(5.0, float(self.target_impedance_ohm))
        tol = max(1.0, float(self.legend_impedance_tol_pct)) / 100.0
        return target * max(0.2, 1.0 - 2.5 * tol), target * (1.0 + 2.5 * tol)

    def to_dict(self) -> dict:
        return asdict(self)

    def update_from_dict(self, data: dict) -> None:
        for k, v in data.items():
            if hasattr(self, k):
                setattr(self, k, v)

    def save(self, path: Path) -> None:
        path.write_text(json.dumps(self.to_dict(), indent=2), encoding="utf-8")

    @classmethod
    def load(cls, path: Path) -> "KifyConfig":
        cfg = cls()
        if path.exists():
            try:
                cfg.update_from_dict(json.loads(path.read_text(encoding="utf-8")))
            except Exception:
                pass
        return cfg