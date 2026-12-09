import ast
from collections import defaultdict, deque
import math
import operator
import re
from typing import Dict, List, Optional, Tuple

from .clearance import analyze_copper_clearance
from .config import KifyConfig
from .models import BoardModel, DiffPairResult, ThermalResult
from .signal_sim import classify_net, simulated_net_current_a

CU_RESISTIVITY_OHM_MM = 1.68e-5
_SAFE_MATH = {
    "sqrt": math.sqrt,
    "log": math.log,
    "log10": math.log10,
    "exp": math.exp,
    "sin": math.sin,
    "cos": math.cos,
    "tan": math.tan,
    "pi": math.pi,
    "e": math.e,
    "abs": abs,
    "min": min,
    "max": max,
    "pow": pow,
}
_BIN_OPS = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.FloorDiv: operator.floordiv,
    ast.Mod: operator.mod,
    ast.Pow: operator.pow,
}
_UNARY_OPS = {
    ast.UAdd: operator.pos,
    ast.USub: operator.neg,
}


def _eval_ast_node(node: ast.AST, ns: Dict[str, object]) -> float:
    if isinstance(node, ast.Expression):
        return _eval_ast_node(node.body, ns)
    if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)):
        return float(node.value)
    if isinstance(node, ast.Name):
        if node.id in ns and isinstance(ns[node.id], (int, float)):
            return float(ns[node.id])
        raise ValueError(f"Unknown symbol: {node.id}")
    if isinstance(node, ast.UnaryOp) and type(node.op) in _UNARY_OPS:
        return float(_UNARY_OPS[type(node.op)](_eval_ast_node(node.operand, ns)))
    if isinstance(node, ast.BinOp) and type(node.op) in _BIN_OPS:
        left = _eval_ast_node(node.left, ns)
        right = _eval_ast_node(node.right, ns)
        return float(_BIN_OPS[type(node.op)](left, right))
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and not node.keywords:
        fn = ns.get(node.func.id)
        if callable(fn):
            args = [_eval_ast_node(arg, ns) for arg in node.args]
            return float(fn(*args))
    raise ValueError("Unsupported formula construct")


def _point_in_polygon(x: float, y: float, points: List[Tuple[float, float]]) -> bool:
    inside = False
    j = len(points) - 1
    for i, (xi, yi) in enumerate(points):
        xj, yj = points[j]
        if (yi > y) != (yj > y) and x < (xj - xi) * (y - yi) / (yj - yi) + xi:
            inside = not inside
        j = i
    return inside


def safe_eval_formula(expr: str, env: dict, fallback: float) -> float:
    try:
        ns = {**_SAFE_MATH, **env}
        tree = ast.parse(expr.strip(), mode="eval")
        val = _eval_ast_node(tree, ns)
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


def calc_differential_impedance_ohm(
    w_mm: float, s_mm: float, t_mm: float, h_mm: float, er: float, stripline: bool, cfg: KifyConfig
) -> float:
    """Edge-coupled microstrip / stripline differential impedance Zdiff (Wadell / IPC-2141)."""
    z0 = calc_track_impedance_ohm(w_mm, t_mm, h_mm, er, stripline, cfg)
    s = max(0.05, s_mm)
    h = max(0.05, h_mm)
    if not stripline:
        coupling = 1.0 - 0.48 * math.exp(-0.96 * (s / h))
    else:
        b = 2.0 * h + max(0.01, t_mm)
        coupling = 1.0 - 0.347 * math.exp(-2.9 * (s / max(0.05, b)))
    z_diff = 2.0 * z0 * max(0.35, min(1.0, coupling))
    return max(20.0, min(260.0, z_diff))


def calc_ipc_ampacity(w_mm: float, t_mm: float, is_outer: bool, delta_t_c: float, cfg: KifyConfig) -> float:
    area_sqmil = max(0.1, (w_mm / 0.0254) * (t_mm / 0.0254))
    k = 0.048 if is_outer else 0.024
    dT = max(1.0, delta_t_c)
    default_i = k * (dT ** 0.44) * (area_sqmil ** 0.725)
    return safe_eval_formula(cfg.formula_ipc_ampacity, {"k": k, "dT": dT, "area_sqmil": area_sqmil}, default_i)


def calc_via_ampacity_a(drill_mm: float, delta_t_c: float, cfg: KifyConfig, plating_mm: float = 0.025) -> float:
    """IPC-2221 copper barrel cross-section ampacity for plated through-hole vias."""
    d_in = max(0.05, drill_mm) / 0.0254
    p_in = max(0.01, plating_mm) / 0.0254
    area_sqmil = max(0.5, math.pi * d_in * p_in)
    dT = max(1.0, delta_t_c)
    default_i = 0.048 * (dT ** 0.44) * (area_sqmil ** 0.725)
    return safe_eval_formula(cfg.formula_ipc_ampacity, {"k": 0.048, "dT": dT, "area_sqmil": area_sqmil}, default_i)


def transient_thermal_factor(duration_min: float) -> float:
    """First-order thermal rise (tau ~ 6 min) + mild long-term enclosure soak up to 10 h."""
    t = max(0.5, duration_min)
    rise = 1.0 - math.exp(-t / 6.0)
    soak = 1.0 + 0.08 * min(1.0, max(0.0, (t - 30.0) / 570.0))
    return rise * soak


def scaled_comp_power(comp, vin_v: float, iload_a: float) -> float:
    base_p = comp.power_dissipation_w
    cat = comp.category
    if cat == "shunt_resistor" and comp.resistance_ohm:
        return (iload_a ** 2) * comp.resistance_ohm
    if cat == "mosfet":
        return (iload_a ** 2) * 0.0085 + 0.0012 * vin_v * iload_a
    if cat == "buck_regulator":
        return base_p * (0.35 + 0.65 * (vin_v / 24.0)) * (0.5 + 0.5 * (iload_a / 5.0))
    if cat == "schottky_diode":
        return base_p * (iload_a / 5.0)
    if cat == "tvs_diode" and vin_v >= 28.9:
        return min(35.0, (vin_v - 28.5) * 1.8)
    if cat == "resistor" and comp.resistance_ohm and comp.resistance_ohm >= 100.0:
        nets = {p.net for p in comp.pins if p.net}
        if any("V_IN_MAIN" in n or "V_PROTECTED" in n for n in nets):
            v_drop = max(0.0, vin_v - 2.7)
            return (v_drop ** 2) / comp.resistance_ohm
    return base_p


def _solve_linear_system(matrix: List[List[float]], rhs: List[float]) -> Optional[List[float]]:
    """Gaussian elimination with partial pivoting for nodal conductance matrices."""
    n = len(rhs)
    if n == 0:
        return []
    aug = [row[:] + [rhs[i]] for i, row in enumerate(matrix)]
    for col in range(n):
        pivot = max(range(col, n), key=lambda r: abs(aug[r][col]))
        if abs(aug[pivot][col]) < 1e-12:
            return None
        if pivot != col:
            aug[col], aug[pivot] = aug[pivot], aug[col]
        div = aug[col][col]
        for c in range(col, n + 1):
            aug[col][c] /= div
        for r in range(n):
            if r == col:
                continue
            factor = aug[r][col]
            if abs(factor) < 1e-15:
                continue
            for c in range(col, n + 1):
                aug[r][c] -= factor * aug[col][c]
    return [aug[i][n] for i in range(n)]


def solve_dc_ir_drop(board: BoardModel, cfg: KifyConfig) -> None:
    """Solves branch currents and worst-case DC IR-drop on routed & zone-stitched power rails."""
    board.rail_ir_drop_v.clear()
    board.comp_supply_voltage_v.clear()

    tracks_by_net: Dict[str, List[int]] = defaultdict(list)
    for idx, tr in enumerate(board.tracks):
        if tr.net:
            tracks_by_net[tr.net].append(idx)

    vias_by_net: Dict[str, List[int]] = defaultdict(list)
    for idx, via in enumerate(board.vias):
        if via.net:
            vias_by_net[via.net].append(idx)

    zones_by_net: Dict[str, List] = defaultdict(list)
    for zone in board.zones:
        if zone.net and len(zone.points) >= 3:
            zones_by_net[zone.net].append(zone)

    for rail_net, nominal_v in sorted(board.rail_voltages.items()):
        if rail_net.upper() in ("GND", "PGND", "AGND", "VSS"):
            continue
        tr_indices = tracks_by_net.get(rail_net, [])
        net_zones = zones_by_net.get(rail_net, [])
        if not tr_indices and not net_zones:
            continue

        total_rail_i = simulated_net_current_a(rail_net, board, cfg)
        if total_rail_i <= 1e-4:
            continue

        node_index: Dict[Tuple[float, float, str], int] = {}

        def _nid(x: float, y: float, layer: str) -> int:
            key = (round(x, 2), round(y, 2), layer)
            idx = node_index.get(key)
            if idx is None:
                idx = len(node_index)
                node_index[key] = idx
            return idx

        edges: List[Tuple[int, int, float, str, int]] = []
        adj: Dict[int, List[int]] = defaultdict(list)

        def _add_edge(u: int, v: int, r_ohm: float, kind: str, obj_idx: int) -> None:
            if u == v:
                return
            edges.append((u, v, max(1e-5, r_ohm), kind, obj_idx))
            adj[u].append(v)
            adj[v].append(u)

        for t_idx in tr_indices:
            tr = board.tracks[t_idx]
            u = _nid(tr.start[0], tr.start[1], tr.layer)
            v = _nid(tr.end[0], tr.end[1], tr.layer)
            _add_edge(u, v, tr.resistance_mohm / 1000.0, "track", t_idx)

        for v_idx in vias_by_net.get(rail_net, []):
            via = board.vias[v_idx]
            via_r = max(5e-4, 0.002 / max(0.15, via.drill_mm))
            for i in range(len(board.copper_layers) - 1):
                u = _nid(via.x, via.y, board.copper_layers[i])
                v = _nid(via.x, via.y, board.copper_layers[i + 1])
                _add_edge(u, v, via_r, "via", v_idx)

        # Ensure every pin on rail_net has a node and connects to overlapping tracks/zones
        pin_nodes: List[Tuple[str, int, bool, float, float, str]] = []
        for ref, comp in board.components.items():
            for pin in comp.pins:
                if pin.net != rail_net:
                    continue
                layers = board.copper_layers if pin.is_tht else [pin.layer]
                p_nid = _nid(pin.x, pin.y, layers[0])
                for extra_lay in layers[1:]:
                    extra_nid = _nid(pin.x, pin.y, extra_lay)
                    _add_edge(p_nid, extra_nid, 1e-3, "pad", -1)

                for (nx_c, ny_c, nlay), other_id in list(node_index.items()):
                    if other_id == p_nid or nlay not in layers:
                        continue
                    d = math.hypot(nx_c - pin.x, ny_c - pin.y)
                    if d <= max(0.55, 0.6 * max(pin.size_x, pin.size_y)):
                        _add_edge(p_nid, other_id, max(2e-4, d * 0.002), "pad", -1)

                is_source = (
                    pin.role in ("power_out", "sw")
                    or comp.category == "inductor"
                    or (
                        comp.category in ("connector", "fuse", "shunt_resistor", "mosfet", "schottky_diode")
                        and ("V_IN" in rail_net.upper() or "V_PROTECTED" in rail_net.upper())
                    )
                )
                pin_nodes.append((ref, p_nid, is_source, pin.x, pin.y, layers[0]))

        # Stitch nodes inside the same copper zone pour using sheet resistance
        if net_zones:
            all_nodes = list(node_index.items())
            for zone in net_zones:
                t_mm = max(0.01, board.copper_thickness_mm.get(zone.layer, 0.035))
                r_sheet = CU_RESISTIVITY_OHM_MM / t_mm
                inside_ids = [
                    nid for (nx_c, ny_c, nlay), nid in all_nodes
                    if nlay == zone.layer and _point_in_polygon(nx_c, ny_c, zone.points)
                ]
                if len(inside_ids) >= 2:
                    hub = inside_ids[0]
                    hx, hy = next(
                        (nx_c, ny_c) for (nx_c, ny_c, _nl), nid in all_nodes if nid == hub
                    )
                    for other_id in inside_ids[1:]:
                        ox, oy = next(
                            (nx_c, ny_c) for (nx_c, ny_c, _nl), nid in all_nodes if nid == other_id
                        )
                        dist = max(0.2, math.hypot(ox - hx, oy - hy))
                        _add_edge(hub, other_id, max(5e-4, r_sheet * (dist / 2.0)), "zone", -1)

        if not edges or len(node_index) < 2 or len(node_index) > 450:
            continue

        source_nodes: set[int] = set()
        sink_nodes_by_comp: Dict[str, int] = {}
        for ref, p_nid, is_source, _px, _py, _lay in pin_nodes:
            if is_source:
                source_nodes.add(p_nid)
            else:
                sink_nodes_by_comp[ref] = p_nid

        if not source_nodes:
            source_nodes.add(0)

        reachable: set[int] = set(source_nodes)
        queue: deque[int] = deque(source_nodes)
        while queue:
            curr = queue.popleft()
            for nxt in adj.get(curr, ()):
                if nxt not in reachable:
                    reachable.add(nxt)
                    queue.append(nxt)

        sinks = {
            ref: nid for ref, nid in sink_nodes_by_comp.items()
            if nid not in source_nodes and nid in reachable
        }
        if not sinks:
            continue

        n_nodes = len(node_index)
        g_mat = [[0.0] * n_nodes for _ in range(n_nodes)]
        rhs = [0.0] * n_nodes

        for u, v, r_ohm, _kind, _idx in edges:
            g = 1.0 / r_ohm
            g_mat[u][u] += g
            g_mat[v][v] += g
            g_mat[u][v] -= g
            g_mat[v][u] -= g

        for i in range(n_nodes):
            g_mat[i][i] += 1e-6
            rhs[i] += 1e-6 * nominal_v

        i_per_sink = total_rail_i / len(sinks)
        for nid in sinks.values():
            rhs[nid] -= i_per_sink

        for src in source_nodes:
            g_mat[src] = [0.0] * n_nodes
            g_mat[src][src] = 1.0
            rhs[src] = nominal_v

        voltages = _solve_linear_system(g_mat, rhs)
        if voltages is None:
            continue

        min_v = min(voltages[nid] for nid in sinks.values())
        drop_v = max(0.0, min(nominal_v, nominal_v - min_v))
        board.rail_ir_drop_v[rail_net] = drop_v

        for ref, nid in sinks.items():
            board.comp_supply_voltage_v[ref] = max(0.0, voltages[nid])

        for v_idx in vias_by_net.get(rail_net, []):
            board.vias[v_idx].sim_current_a = 0.0

        for u, v, r_ohm, kind, obj_idx in edges:
            if u not in reachable or v not in reachable:
                continue
            branch_i = abs(voltages[u] - voltages[v]) / r_ohm
            if kind == "track" and obj_idx >= 0:
                tr = board.tracks[obj_idx]
                tr.sim_current_a = max(1e-4, branch_i)
                area_mm2 = max(1e-5, tr.width_mm * board.copper_thickness_mm.get(tr.layer, 0.035))
                tr.current_density_a_mm2 = tr.sim_current_a / area_mm2
                tr.temp_rise_c = min(140.0, ((tr.sim_current_a / max(0.05, tr.max_current_a)) ** 2) * cfg.ampacity_delta_t_c)
            elif kind == "via" and obj_idx >= 0:
                via = board.vias[obj_idx]
                via.sim_current_a = max(via.sim_current_a, branch_i)


def compute_differential_pairs(board: BoardModel, cfg: KifyConfig) -> List[DiffPairResult]:
    """Detects differential signal pairs and calculates coupled Zdiff from parallel routed segments."""
    net_tracks: Dict[str, List] = defaultdict(list)
    for tr in board.tracks:
        if tr.net:
            net_tracks[tr.net].append(tr)

    all_nets = sorted(net_tracks)
    paired: List[Tuple[str, str, str]] = []
    used: set[str] = set()

    for net in all_nets:
        if net in used:
            continue
        upper = net.upper()
        partner = None
        pair_label = net
        if upper.endswith("D+"):
            cand = net[:-1] + "-"
            if cand in net_tracks:
                partner = cand
                pair_label = net[:-1] + "±"
        elif re.search(r"(?:_P|\+)$", upper):
            base = net[:-2] if upper.endswith("_P") else net[:-1]
            for suffix in ("_N", "_n", "-"):
                if base + suffix in net_tracks:
                    partner = base + suffix
                    pair_label = base
                    break
        elif "CANH" in upper or upper.endswith("_H"):
            cand = re.sub(r"CANH", "CANL", net, flags=re.IGNORECASE)
            if cand == net and upper.endswith("_H"):
                cand = net[:-2] + "_L"
            if cand != net and cand in net_tracks:
                partner = cand
                pair_label = re.sub(r"CANH|_H$", "CAN", net, flags=re.IGNORECASE)

        if partner and partner not in used:
            used.add(net)
            used.add(partner)
            paired.append((pair_label, net, partner))

    results: List[DiffPairResult] = []
    for label, pos_net, neg_net in paired:
        pos_segs = net_tracks[pos_net]
        neg_segs = net_tracks[neg_net]
        layer_counts: Dict[str, int] = defaultdict(int)
        spacings: List[float] = []
        widths: List[float] = []

        for p_tr in pos_segs:
            dx1, dy1 = p_tr.end[0] - p_tr.start[0], p_tr.end[1] - p_tr.start[1]
            l1 = math.hypot(dx1, dy1)
            if l1 < 0.2:
                continue
            for n_tr in neg_segs:
                if p_tr.layer != n_tr.layer:
                    continue
                dx2, dy2 = n_tr.end[0] - n_tr.start[0], n_tr.end[1] - n_tr.start[1]
                l2 = math.hypot(dx2, dy2)
                if l2 < 0.2:
                    continue
                cos_ang = abs((dx1 * dx2 + dy1 * dy2) / (l1 * l2))
                if cos_ang < 0.85:
                    continue
                mx1, my1 = 0.5 * (p_tr.start[0] + p_tr.end[0]), 0.5 * (p_tr.start[1] + p_tr.end[1])
                mx2, my2 = 0.5 * (n_tr.start[0] + n_tr.end[0]), 0.5 * (n_tr.start[1] + n_tr.end[1])
                center_d = math.hypot(mx2 - mx1, my2 - my1)
                edge_gap = center_d - 0.5 * (p_tr.width_mm + n_tr.width_mm)
                if 0.03 <= edge_gap <= 2.5:
                    spacings.append(edge_gap)
                    widths.append(0.5 * (p_tr.width_mm + n_tr.width_mm))
                    layer_counts[p_tr.layer] += 1

        if not spacings:
            continue
        spacings.sort()
        widths.sort()
        s_coupled = spacings[len(spacings) // 4]
        w_med = widths[len(widths) // 2]
        dom_layer = max(layer_counts, key=layer_counts.__getitem__)
        t_mm = board.copper_thickness_mm.get(dom_layer, 0.035)
        h_mm, er, is_strip = _dielectric_height_and_er(board, dom_layer, cfg)
        z_diff = calc_differential_impedance_ohm(w_med, s_coupled, t_mm, h_mm, er, is_strip, cfg)

        u_lbl = label.upper()
        target = 90.0 if "USB" in u_lbl else (120.0 if "CAN" in u_lbl else 100.0)
        nc_name = board.project_netclass_assignments.get(pos_net) or board.project_netclass_assignments.get(neg_net)
        if nc_name and nc_name in board.project_netclasses:
            nc = board.project_netclasses[nc_name]
            if nc.get("diff_pair_width") and nc.get("diff_pair_gap"):
                target = calc_differential_impedance_ohm(
                    nc["diff_pair_width"], nc["diff_pair_gap"], t_mm, h_mm, er, is_strip, cfg
                )

        results.append(DiffPairResult(
            pair_name=label,
            pos_net=pos_net,
            neg_net=neg_net,
            layer=dom_layer,
            z_diff_ohm=z_diff,
            target_ohm=target,
            spacing_mm=s_coupled,
            width_mm=w_med,
        ))
    return results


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

        sim_i = simulated_net_current_a(tr.net, board, cfg)
        tr.sim_current_a = sim_i
        tr.current_density_a_mm2 = sim_i / area_mm2
        tr.temp_rise_c = min(140.0, ((sim_i / max(0.05, tr.max_current_a)) ** 2) * cfg.ampacity_delta_t_c)

    for via in board.vias:
        via.max_current_a = calc_via_ampacity_a(via.drill_mm, cfg.via_max_temp_rise_c, cfg)
        via.sim_current_a = simulated_net_current_a(via.net, board, cfg) if classify_net(via.net, board, cfg) == "POWER_FLAG" else 0.0

    # Solve branched & zone-stitched DC IR-drop on power rails
    solve_dc_ir_drop(board, cfg)

    # Compute coupled differential pair impedances & copper clearances
    board.diff_pair_results = compute_differential_pairs(board, cfg)
    board.clearance_violations = analyze_copper_clearance(board, cfg)

    # 2D Multi-Layer Copper-Weighted Finite-Difference Thermal Solver
    res = max(24, min(96, cfg.thermal_grid_res))
    out = board.outline
    nx = res
    ny = max(16, int(res * (out.height / out.width)))
    dx, dy = out.width / nx, out.height / ny

    power_grid = [[0.0 for _ in range(nx)] for _ in range(ny)]
    cu_weight = [[1.0 for _ in range(nx)] for _ in range(ny)]
    zone_layers = set()
    total_power_w = 0.0

    for z in board.zones:
        if len(z.points) < 3 or z.layer not in board.copper_layers:
            continue
        zone_layers.add(z.layer)
        t_rel = board.copper_thickness_mm.get(z.layer, 0.035) / 0.035
        xs, ys = [pt[0] for pt in z.points], [pt[1] for pt in z.points]
        gx0 = max(0, min(nx - 1, int((min(xs) - out.min_x) / dx)))
        gx1 = max(0, min(nx - 1, int((max(xs) - out.min_x) / dx)))
        gy0 = max(0, min(ny - 1, int((min(ys) - out.min_y) / dy)))
        gy1 = max(0, min(ny - 1, int((max(ys) - out.min_y) / dy)))
        area_mm2 = abs(sum(
            z.points[i][0] * z.points[(i + 1) % len(z.points)][1]
            - z.points[(i + 1) % len(z.points)][0] * z.points[i][1]
            for i in range(len(z.points))
        )) / 2.0
        if area_mm2 <= 1e-6:
            continue
        boost = 0.45 * t_rel if (gx1 - gx0) * (gy1 - gy0) > 12 else 0.20 * t_rel
        zone_cells = []
        for gy in range(gy0, gy1 + 1):
            row = cu_weight[gy]
            for gx in range(gx0, gx1 + 1):
                wx, wy = out.min_x + (gx + 0.5) * dx, out.min_y + (gy + 0.5) * dy
                if _point_in_polygon(wx, wy, z.points):
                    row[gx] = min(3.8, row[gx] + boost)
                    zone_cells.append((gx, gy))
        if zone_cells:
            path_mm = max(max(xs) - min(xs), max(ys) - min(ys), 0.1)
            thickness_mm = max(0.01, board.copper_thickness_mm.get(z.layer, 0.035))
            resistance_ohm = CU_RESISTIVITY_OHM_MM * path_mm**2 / max(1e-6, thickness_mm * area_mm2)
            zone_current = simulated_net_current_a(z.net, board, cfg)
            zone_power = zone_current**2 * resistance_ohm
            total_power_w += zone_power
            total_cells = len(zone_cells)
            for gx, gy in zone_cells:
                power_grid[gy][gx] += zone_power / total_cells

    for tr in board.tracks:
        p_w = (tr.sim_current_a ** 2) * (tr.resistance_mohm / 1000.0)
        total_power_w += p_w
        gx = int((0.5 * (tr.start[0] + tr.end[0]) - out.min_x) / dx)
        gy = int((0.5 * (tr.start[1] + tr.end[1]) - out.min_y) / dy)
        if 0 <= gx < nx and 0 <= gy < ny:
            cu_weight[gy][gx] = min(4.0, cu_weight[gy][gx] + 0.15 * min(2.0, tr.width_mm))
            if p_w >= 1e-4:
                power_grid[gy][gx] += p_w

    hot_comps = []
    for comp in board.components.values():
        p_w = scaled_comp_power(comp, vin, iload)
        if p_w <= 0:
            continue
        hot_comps.append(comp)
        total_power_w += p_w
        gx = int((comp.center_x - out.min_x) / dx)
        gy = int((comp.center_y - out.min_y) / dy)
        if 0 <= gx < nx and 0 <= gy < ny:
            power_grid[gy][gx] += p_w

    # Thermal-via vertical copper stitching enhancement under dissipating components
    thermal_via_count = 0
    for via in board.vias:
        near_hot = any(
            (c.min_x - 1.5 <= via.x <= c.max_x + 1.5 and c.min_y - 1.5 <= via.y <= c.max_y + 1.5)
            for c in hot_comps
        )
        via.is_thermal = near_hot
        if near_hot:
            thermal_via_count += 1
        gx = int((via.x - out.min_x) / dx)
        gy = int((via.y - out.min_y) / dy)
        if 0 <= gx < nx and 0 <= gy < ny:
            cu_weight[gy][gx] = min(4.5, cu_weight[gy][gx] + (0.35 if near_hot else 0.10))

    t_amb = cfg.ambient_temp_c
    temp = [[t_amb for _ in range(nx)] for _ in range(ny)]
    k_sub_ratio = cfg.effective_k_th() / 0.35
    base_spread = max(0.3, cfg.copper_spreading_factor) * (0.65 + 0.35 * k_sub_ratio)
    cell_area_m2 = (dx * 1e-3) * (dy * 1e-3)
    h_loss = 20.0 * cell_area_m2 * 2.0 * (1.0 + 0.25 * max(0.0, k_sub_ratio - 1.0))

    for _ in range(85):
        for y in range(ny):
            row_t, row_p, row_cu = temp[y], power_grid[y], cu_weight[y]
            y_up = temp[y - 1] if y > 0 else row_t
            y_dn = temp[y + 1] if y < ny - 1 else row_t
            for x in range(nx):
                k_loc = 0.028 * base_spread * row_cu[x]
                t_l = row_t[x - 1] if x > 0 else row_t[x]
                t_r = row_t[x + 1] if x < nx - 1 else row_t[x]
                row_t[x] = (k_loc * (t_l + t_r + y_up[x] + y_dn[x]) + h_loss * t_amb + row_p[x]) / (4.0 * k_loc + h_loss)

    # Apply transient runtime factor (1 min .. 10 h)
    tf = transient_thermal_factor(cfg.sim_duration_min)
    min_t, max_t = 999.0, -999.0
    hot_xy = (out.min_x + out.width / 2, out.min_y + out.height / 2)
    for y in range(ny):
        for x in range(nx):
            val = t_amb + (temp[y][x] - t_amb) * tf
            temp[y][x] = val
            if val < min_t:
                min_t = val
            if val > max_t:
                max_t = val
                hot_xy = (out.min_x + (x + 0.5) * dx, out.min_y + (y + 0.5) * dy)

    comp_temps = {
        ref: temp[max(0, min(ny - 1, int((c.center_y - out.min_y) / dy)))][max(0, min(nx - 1, int((c.center_x - out.min_x) / dx)))]
        for ref, c in board.components.items()
    }
    comp_junction_temps = {}
    comp_temp_uncertainty = {}
    for ref, comp in board.components.items():
        rth = comp.thermal_resistance_c_per_w
        if rth is None:
            continue
        junction_temp = comp_temps[ref] + scaled_comp_power(comp, vin, iload) * rth
        comp_junction_temps[ref] = junction_temp
        comp_temp_uncertainty[ref] = (
            max(0.0, junction_temp - t_amb) * comp.thermal_uncertainty_pct / 100.0
        )
    board.thermal = ThermalResult(
        temp, min_t, max_t, hot_xy, comp_temps, comp_junction_temps, comp_temp_uncertainty
    )

    h_top, er_eff, _ = _dielectric_height_and_er(board, "F.Cu", cfg)
    t_top = board.copper_thickness_mm.get("F.Cu", 0.035)
    z0_s = calc_track_impedance_ohm(0.25, t_top, h_top, er_eff, False, cfg)
    i_s = calc_ipc_ampacity(0.25, t_top, True, cfg.ampacity_delta_t_c, cfg)
    dur_str = f"{cfg.sim_duration_min/60:.1f} h" if cfg.sim_duration_min >= 60 else f"{cfg.sim_duration_min:.0f} min"
    ir_summary = ", ".join(f"{n}: ΔV={dv*1000:.1f}mV" for n, dv in sorted(board.rail_ir_drop_v.items())) or "N/A"
    board.proofs = [
        ("1. Microstrip & Diff-Pair Impedance (IPC-2141)", f"Z0 = {cfg.formula_z0_microstrip} | Zdiff = 2·Z0·(1 - 0.48·exp(-0.96·s/h))",
         f"{cfg.substrate} (er={er_eff:.2f}), F.Cu t={t_top*1000:.1f}um, h={h_top:.4f}mm -> w=0.25mm: Z0={z0_s:.1f} Ohm | Diff pairs: {len(board.diff_pair_results)}"),
        ("2. Trace & Via Ampacity (IPC-2152 / 2221)", f"I_max = {cfg.formula_ipc_ampacity}",
         f"k_outer=0.048, k_inner=0.024, dT={cfg.ampacity_delta_t_c:.1f}C -> 0.25mm F.Cu: I_max={i_s:.2f} A | Thermal vias: {thermal_via_count}"),
        ("3. Multi-Layer Copper Transient Heat Eq.", "T(t) = T_amb + ΔT_ss · (1 - exp(-t/τ))",
         f"Zones on {sorted(zone_layers)} | Vin={vin:.1f}V, Iload={iload:.1f}A, t={dur_str} (factor={tf:.2f}) | P≈{total_power_w:.2f}W -> Tmax≈{max_t:.1f}°C"),
        ("4. Buck Feedback & DC Rail IR-Drop", f"V_out = {cfg.formula_fb_vout} | G·V = I",
         f"Rail IR drops: {ir_summary}"),
    ]


def compute_thermal_sweep(board: BoardModel, cfg: KifyConfig, currents: List[float]) -> Dict[str, List[float]]:
    t_amb = cfg.ambient_temp_c
    tf = transient_thermal_factor(cfg.sim_duration_min)
    rth_scale = 1.0 / (0.65 + 0.35 * (cfg.effective_k_th() / 0.35))
    cands = [
        c for c in board.components.values()
        if c.category in ("buck_regulator", "mosfet", "shunt_resistor", "mcu", "schottky_diode", "tvs_diode")
    ]
    cands.sort(key=lambda c: scaled_comp_power(c, cfg.sim_vin_v, cfg.sim_iload_a), reverse=True)

    curves: Dict[str, List[float]] = {c.ref: [] for c in cands}
    curves["Board Max"] = []
    for i_val in currents:
        peak = t_amb
        for c in cands:
            p_w = scaled_comp_power(c, cfg.sim_vin_v, i_val)
            rth = c.thermal_resistance_c_per_w if c.thermal_resistance_c_per_w is not None else (18.0 * rth_scale)
            if board.thermal and c.ref in board.thermal.comp_temps:
                p_cur = scaled_comp_power(c, cfg.sim_vin_v, cfg.sim_iload_a)
                if p_cur > 0.05:
                    rth_board = max(6.0, (board.thermal.comp_temps[c.ref] - t_amb) / max(0.1, tf) / p_cur)
                    rth = rth_board + (c.thermal_resistance_c_per_w or 0.0)
            t_c = t_amb + p_w * rth * tf
            curves[c.ref].append(t_c)
            peak = max(peak, t_c)
        curves["Board Max"].append(peak)
    return curves