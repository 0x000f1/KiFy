from collections import defaultdict
import math
from typing import Dict, List, Tuple

from .config import KifyConfig
from .models import BoardModel, ClearanceViolation


def required_ipc2221_clearance_mm(voltage_diff_v: float, project_min_mm: float = 0.0) -> float:
    """IPC-2221B Table 6-1 (B4 external / B2 coated) minimum spacing combined with project DRC rule."""
    dv = abs(voltage_diff_v)
    if dv <= 15.0:
        ipc_mm = 0.10
    elif dv <= 30.0:
        ipc_mm = 0.13
    elif dv <= 50.0:
        ipc_mm = 0.13
    elif dv <= 100.0:
        ipc_mm = 0.15
    elif dv <= 150.0:
        ipc_mm = 0.40
    elif dv <= 300.0:
        ipc_mm = 0.80
    else:
        ipc_mm = 1.50
    return max(project_min_mm, ipc_mm)


def _segment_to_segment_center_dist(
    ax1: float, ay1: float, ax2: float, ay2: float,
    bx1: float, by1: float, bx2: float, by2: float,
) -> Tuple[float, Tuple[float, float]]:
    def _pt_seg(px: float, py: float, x1: float, y1: float, x2: float, y2: float) -> Tuple[float, float, float]:
        dx, dy = x2 - x1, y2 - y1
        l2 = dx * dx + dy * dy
        if l2 < 1e-12:
            return math.hypot(px - x1, py - y1), x1, y1
        t = max(0.0, min(1.0, ((px - x1) * dx + (py - y1) * dy) / l2))
        qx, qy = x1 + t * dx, y1 + t * dy
        return math.hypot(px - qx, py - qy), qx, qy

    candidates = [
        _pt_seg(ax1, ay1, bx1, by1, bx2, by2),
        _pt_seg(ax2, ay2, bx1, by1, bx2, by2),
        _pt_seg(bx1, by1, ax1, ay1, ax2, ay2),
        _pt_seg(bx2, by2, ax1, ay1, ax2, ay2),
    ]
    best_d, qx, qy = min(candidates, key=lambda item: item[0])
    return best_d, (qx, qy)


def analyze_copper_clearance(board: BoardModel, cfg: KifyConfig) -> List[ClearanceViolation]:
    """Spatial-hashed edge-to-edge clearance check across copper tracks and pads."""
    proj_min = float(board.project_design_rules.get("min_clearance", 0.0))
    if not cfg.enforce_ipc_clearance and proj_min <= 0.0:
        return []

    net_v: Dict[str, float] = {"GND": 0.0, "PGND": 0.0, "AGND": 0.0, "VSS": 0.0}
    for net, v in board.rail_voltages.items():
        net_v[net] = float(v)

    # Build unified copper primitives: (layer, net, kind, x1, y1, x2, y2, half_width)
    primitives: List[Tuple[str, str, str, float, float, float, float, float]] = []
    for tr in board.tracks:
        if not tr.net:
            continue
        primitives.append((
            tr.layer, tr.net, "track",
            tr.start[0], tr.start[1], tr.end[0], tr.end[1],
            0.5 * tr.width_mm,
        ))
    for comp in board.components.values():
        for pin in comp.pins:
            if not pin.net:
                continue
            layers = board.copper_layers if pin.is_tht else [pin.layer]
            hw = 0.5 * min(pin.size_x, pin.size_y)
            for lay in layers:
                primitives.append((lay, pin.net, "pad", pin.x, pin.y, pin.x, pin.y, hw))

    cell_size = 2.5
    buckets: Dict[Tuple[str, int, int], List[int]] = defaultdict(list)
    for idx, (lay, _net, _kind, x1, y1, x2, y2, hw) in enumerate(primitives):
        gx0 = int(math.floor((min(x1, x2) - hw) / cell_size))
        gx1 = int(math.floor((max(x1, x2) + hw) / cell_size))
        gy0 = int(math.floor((min(y1, y2) - hw) / cell_size))
        gy1 = int(math.floor((max(y1, y2) + hw) / cell_size))
        for gx in range(gx0, gx1 + 1):
            for gy in range(gy0, gy1 + 1):
                buckets[(lay, gx, gy)].append(idx)

    worst_by_pair: Dict[Tuple[str, str, str], ClearanceViolation] = {}
    checked_pairs: set[Tuple[int, int]] = set()

    for (lay, _gx, _gy), indices in buckets.items():
        n = len(indices)
        for i in range(n):
            idx_a = indices[i]
            _la, net_a, kind_a, ax1, ay1, ax2, ay2, hw_a = primitives[idx_a]
            va = net_v.get(net_a, 0.0)
            for j in range(i + 1, n):
                idx_b = indices[j]
                if idx_a == idx_b:
                    continue
                pair_idx = (idx_a, idx_b) if idx_a < idx_b else (idx_b, idx_a)
                if pair_idx in checked_pairs:
                    continue
                checked_pairs.add(pair_idx)

                _lb, net_b, kind_b, bx1, by1, bx2, by2, hw_b = primitives[idx_b]
                if net_a == net_b:
                    continue
                vb = net_v.get(net_b, 0.0)
                dv = abs(va - vb)
                req_mm = required_ipc2221_clearance_mm(dv, proj_min if cfg.enforce_ipc_clearance else 0.0)
                if not cfg.enforce_ipc_clearance:
                    req_mm = proj_min
                if req_mm <= 0.0:
                    continue

                center_dist, mid_xy = _segment_to_segment_center_dist(ax1, ay1, ax2, ay2, bx1, by1, bx2, by2)
                gap_mm = max(0.0, center_dist - hw_a - hw_b)
                if gap_mm + 1e-4 < req_mm:
                    n1, n2 = (net_a, net_b) if net_a < net_b else (net_b, net_a)
                    key = (lay, n1, n2)
                    prev = worst_by_pair.get(key)
                    if prev is None or gap_mm < prev.measured_mm:
                        worst_by_pair[key] = ClearanceViolation(
                            net_a=n1,
                            net_b=n2,
                            layer=lay,
                            measured_mm=gap_mm,
                            required_mm=req_mm,
                            voltage_diff_v=dv,
                            xy=mid_xy,
                            details=f"{kind_a}/{kind_b} edge gap on {lay} (ΔV={dv:.1f}V)",
                        )

    return sorted(worst_by_pair.values(), key=lambda v: (v.measured_mm - v.required_mm, v.layer, v.net_a))