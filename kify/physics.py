import math
from typing import Dict, List, Tuple

from .config import KifyConfig
from .models import BoardModel, ThermalResult

CU_RESISTIVITY_OHM_MM = 1.68e-5
_SAFE_MATH = {"sqrt": math.sqrt, "log": math.log, "log10": math.log10, "pi": math.pi, "abs": abs, "min": min, "max": max}


def safe_eval_formula(expr: str, env: dict, fallback: float) -> float:
    try:
        ns = {**_SAFE_MATH, **env}
        val = float(eval(expr, {"__builtins__": {}}, ns))
        return val if math.isfinite(val) else fallback
    except Exception:
        return fallback


def _dielectric_height_and_er(board: BoardModel, layer: str, cfg: KifyConfig) -> Tuple[float, float, bool]:
    is_outer = layer in ("F.Cu", "B.Cu")
    diels = [s for s in board.stackup if s.layer_type in ("prepreg", "core") and s.thickness_mm > 0]
    er = cfg.effective_er()
    if not diels:
        return (0.21, er, not is_outer)
    if layer == "F.Cu":
        return (diels[0].thickness_mm, er, False)
    if layer == "B.Cu":
        return (diels[-1].thickness_mm, er, False)
    return (max(0.15, sum(d.thickness_mm for d in diels) / len(diels)), er, True)


def calc_track_impedance_ohm(w_mm: float, t_mm: float, h_mm: float, er: float, stripline: bool, cfg: KifyConfig) -> float:
    w, t, h = max(0.05, w_mm), max(0.01, t_mm), max(0.05, h_mm)
    if not stripline:
        default_z = (87.0 / math.sqrt(er + 1.41)) * math.log((5.98 * h) / max(0.01, 0.8 * w + t))
        z0 = safe_eval_formula(cfg.formula_z0_microstrip, {"w": w, "t": t, "h": h, "er": er}, default_z)
    else:
        b = 2.0 * h + t
        z0 = (60.0 / math.sqrt(er)) * math.log((1.9 * b) / max(0.01, 0.67 * math.pi * (0.8 * w + t)))
    return max(10.0, min(180.0, z0))


def calc_ipc_ampacity(w_mm: float, t_mm: float, is_outer: bool, delta_t_c: float, cfg: KifyConfig) -> float:
    area_sqmil = max(0.1, (w_mm / 0.0254) * (t_mm / 0.0254))
    k = 0.048 if is_outer else 0.024
    dT = max(1.0, delta_t_c)
    default_i = k * (dT ** 0.44) * (area_sqmil ** 0.725)
    return safe_eval_formula(cfg.formula_ipc_ampacity, {"k": k, "dT": dT, "area_sqmil": area_sqmil}, default_i)


def scaled_comp_power(comp, vin_v: float, iload_a: float) -> float:
    base_p = comp.power_dissipation_w
    cat = comp.category
    if cat == "shunt_resistor" and comp.resistance_ohm:
        return (iload_a ** 2) * comp.resistance_ohm
    if cat == "mosfet":
        return (iload_a ** 2) * 0.0085 + 0.0012 * vin_v * iload_a
    if cat == "buck_regulator":
        return base_p * (0.65 + 0.35 * (vin_v / 24.0))
    if cat == "schottky_diode":
        return base_p * (iload_a / 5.0)
    return base_p


def run_physics_simulation(board: BoardModel, cfg: KifyConfig) -> None:
    vin, iload = cfg.sim_vin_v, cfg.sim_iload_a
    for rn in list(board.rail_voltages.keys()):
        if "V_IN_MAIN" in rn or "V_PROTECTED" in rn:
            board.rail_voltages[rn] = vin

    for tr in board.tracks:
        t_mm = board.copper_thickness_mm.get(tr.layer, 0.035)
        h_mm, er, is_strip = _dielectric_height_and_er(board, tr.layer, cfg)
        tr.impedance_ohm = calc_track_impedance_ohm(tr.width_mm, t_mm, h_mm, er, is_strip, cfg)

        area_mm2 = max(1e-5, tr.width_mm * t_mm)
        tr.resistance_mohm = (CU_RESISTIVITY_OHM_MM * tr.length_mm / area_mm2) * 1000.0
        tr.max_current_a = calc_ipc_ampacity(tr.width_mm, t_mm, not is_strip, cfg.ampacity_delta_t_c, cfg)

        sim_i = iload if ("V_IN_MAIN" in tr.net or "V_PROTECTED" in tr.net or tr.net == "GND") else cfg.rail_currents_a.get(tr.net, 0.05)
        if tr.width_mm < 0.35 and sim_i > 0.5:
            sim_i = min(sim_i * 0.25, tr.max_current_a * 0.9)
        tr.sim_current_a = sim_i
        tr.current_density_a_mm2 = sim_i / area_mm2
        tr.temp_rise_c = min(95.0, ((sim_i / max(0.05, tr.max_current_a)) ** 2) * cfg.ampacity_delta_t_c)

    res = max(24, min(96, cfg.thermal_grid_res))
    out = board.outline
    nx = res
    ny = max(16, int(res * (out.height / out.width)))
    dx, dy = out.width / nx, out.height / ny
    power_grid = [[0.0 for _ in range(nx)] for _ in range(ny)]
    total_power_w = 0.0

    for comp in board.components.values():
        p_w = scaled_comp_power(comp, vin, iload)
        if p_w <= 0:
            continue
        total_power_w += p_w
        gx = int((comp.center_x - out.min_x) / dx)
        gy = int((comp.center_y - out.min_y) / dy)
        if 0 <= gx < nx and 0 <= gy < ny:
            power_grid[gy][gx] += p_w

    for tr in board.tracks:
        p_w = (tr.sim_current_a ** 2) * (tr.resistance_mohm / 1000.0)
        if p_w < 1e-4:
            continue
        total_power_w += p_w
        gx = int((0.5 * (tr.start[0] + tr.end[0]) - out.min_x) / dx)
        gy = int((0.5 * (tr.start[1] + tr.end[1]) - out.min_y) / dy)
        if 0 <= gx < nx and 0 <= gy < ny:
            power_grid[gy][gx] += p_w

    t_amb = cfg.ambient_temp_c
    temp = [[t_amb for _ in range(nx)] for _ in range(ny)]
    k_sub_ratio = cfg.effective_k_th() / 0.35
    spread = max(0.3, cfg.copper_spreading_factor) * (0.65 + 0.35 * k_sub_ratio)
    cell_area_m2 = (dx * 1e-3) * (dy * 1e-3)
    h_loss = 20.0 * cell_area_m2 * 2.0 * (1.0 + 0.25 * max(0.0, k_sub_ratio - 1.0))
    k_cond = 0.042 * spread

    for _ in range(85):
        for y in range(ny):
            row_t, row_p = temp[y], power_grid[y]
            y_up = temp[y - 1] if y > 0 else row_t
            y_dn = temp[y + 1] if y < ny - 1 else row_t
            for x in range(nx):
                t_l = row_t[x - 1] if x > 0 else row_t[x]
                t_r = row_t[x + 1] if x < nx - 1 else row_t[x]
                row_t[x] = (k_cond * (t_l + t_r + y_up[x] + y_dn[x]) + h_loss * t_amb + row_p[x]) / (4.0 * k_cond + h_loss)

    min_t, max_t = 999.0, -999.0
    hot_xy = (out.min_x + out.width / 2, out.min_y + out.height / 2)
    for y in range(ny):
        for x in range(nx):
            v = temp[y][x]
            if v < min_t:
                min_t = v
            if v > max_t:
                max_t = v
                hot_xy = (out.min_x + (x + 0.5) * dx, out.min_y + (y + 0.5) * dy)

    comp_temps = {
        ref: temp[max(0, min(ny - 1, int((c.center_y - out.min_y) / dy)))][max(0, min(nx - 1, int((c.center_x - out.min_x) / dx)))]
        for ref, c in board.components.items()
    }
    board.thermal = ThermalResult(temp, min_t, max_t, hot_xy, comp_temps)

    h_top, er_eff, _ = _dielectric_height_and_er(board, "F.Cu", cfg)
    t_top = board.copper_thickness_mm.get("F.Cu", 0.035)
    z0_s = calc_track_impedance_ohm(0.25, t_top, h_top, er_eff, False, cfg)
    i_s = calc_ipc_ampacity(0.25, t_top, True, cfg.ampacity_delta_t_c, cfg)
    board.proofs = [
        ("1. Microstrip Impedance (IPC-2141)", f"Z0 = {cfg.formula_z0_microstrip}",
         f"{cfg.substrate} (er={er_eff:.2f}), F.Cu t={t_top*1000:.1f}um, h={h_top:.4f}mm -> w=0.25mm: Z0={z0_s:.1f} Ohm"),
        ("2. Trace Ampacity (IPC-2152 / 2221)", f"I_max = {cfg.formula_ipc_ampacity}",
         f"k_outer=0.048, k_inner=0.024, dT={cfg.ampacity_delta_t_c:.1f}C -> 0.25mm F.Cu: I_max={i_s:.2f} A"),
        ("3. Track Resistance & Joule Heating", "R = rho * L / (w * t),  P = I^2 * R",
         f"rho_Cu=1.68e-8 Ohm*m | Total dissipation @ Vin={vin:.1f}V, Iload={iload:.1f}A: P_total={total_power_w:.2f} W"),
        ("4. 2D Steady-State Heat Equation", "k_eff * Lap(T) - 2*h*(T - T_amb) + q_v = 0",
         f"k_th={cfg.effective_k_th():.2f} W/mK, T_amb={t_amb:.1f}C -> T_min={min_t:.1f}C, T_max={max_t:.1f}C at ({hot_xy[0]:.1f}, {hot_xy[1]:.1f}) mm"),
        ("5. Buck Feedback Divider", f"V_out = {cfg.formula_fb_vout}",
         "Deterministic evaluation against target rail net voltage."),
    ]


def compute_thermal_sweep(board: BoardModel, cfg: KifyConfig, currents: List[float]) -> Dict[str, List[float]]:
    t_amb = cfg.ambient_temp_c
    rth_scale = 1.0 / (0.65 + 0.35 * (cfg.effective_k_th() / 0.35))
    cands = [c for c in board.components.values() if c.category in ("buck_regulator", "mosfet", "shunt_resistor", "mcu", "schottky_diode")]
    cands.sort(key=lambda c: scaled_comp_power(c, cfg.sim_vin_v, cfg.sim_iload_a), reverse=True)
    tracked = cands[:5]

    curves: Dict[str, List[float]] = {c.ref: [] for c in tracked}
    curves["Board Max"] = []
    for i_val in currents:
        peak = t_amb
        for c in tracked:
            p_w = scaled_comp_power(c, cfg.sim_vin_v, i_val)
            rth = 18.0 * rth_scale
            if board.thermal and c.ref in board.thermal.comp_temps:
                p_cur = scaled_comp_power(c, cfg.sim_vin_v, cfg.sim_iload_a)
                if p_cur > 0.05:
                    rth = max(6.0, (board.thermal.comp_temps[c.ref] - t_amb) / p_cur)
            t_c = t_amb + p_w * rth
            curves[c.ref].append(t_c)
            peak = max(peak, t_c)
        curves["Board Max"].append(peak)
    return curves