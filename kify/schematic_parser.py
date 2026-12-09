from collections import defaultdict
from dataclasses import dataclass, field
import math
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

from .sexp import find_child, find_children, parse_sexp


@dataclass
class ParsedSchematicResult:
    source: str
    nets: Dict[str, Set[Tuple[str, str]]] = field(default_factory=dict)
    pin_types: Dict[str, str] = field(default_factory=dict)
    hierarchical_sheets: List[str] = field(default_factory=list)


class _UnionFind:
    def __init__(self) -> None:
        self.parent: Dict[Any, Any] = {}

    def find(self, item: Any) -> Any:
        if item not in self.parent:
            self.parent[item] = item
            return item
        root = item
        while self.parent[root] != root:
            root = self.parent[root]
        curr = item
        while self.parent[curr] != root:
            nxt = self.parent[curr]
            self.parent[curr] = root
            curr = nxt
        return root

    def union(self, a: Any, b: Any) -> None:
        ra, rb = self.find(a), self.find(b)
        if ra != rb:
            self.parent[rb] = ra


def _pt_key(x: float, y: float) -> Tuple[float, float]:
    return (round(float(x), 3), round(float(y), 3))


def _transform_sch_pin(
    sym_x: float, sym_y: float, rot_deg: float, mirror: Optional[str],
    pin_x: float, pin_y: float,
) -> Tuple[float, float]:
    """Converts KiCad symbol-local pin coordinates into schematic sheet coordinates."""
    lx, ly = pin_x, pin_y
    if mirror == "x":
        ly = -ly
    elif mirror == "y":
        lx = -lx
    rad = math.radians(rot_deg)
    rx = lx * math.cos(rad) - ly * math.sin(rad)
    ry = lx * math.sin(rad) + ly * math.cos(rad)
    # In KiCad schematics, local symbol +Y points up while sheet +Y points down
    return sym_x + rx, sym_y - ry


def _point_on_segment(
    px: float, py: float, x1: float, y1: float, x2: float, y2: float, tol: float = 0.02
) -> bool:
    if px < min(x1, x2) - tol or px > max(x1, x2) + tol:
        return False
    if py < min(y1, y2) - tol or py > max(y1, y2) + tol:
        return False
    dx, dy = x2 - x1, y2 - y1
    seg_len = math.hypot(dx, dy)
    if seg_len < 1e-6:
        return math.hypot(px - x1, py - y1) <= tol
    cross = abs((px - x1) * dy - (py - y1) * dx) / seg_len
    return cross <= tol


def _extract_lib_symbols(root: List[Any]) -> Dict[str, Tuple[bool, Dict[str, List[Tuple[str, str, float, float]]]]]:
    """Maps lib_id -> (is_power, {unit_num: [(pin_num, pin_name, pin_type, x, y)]})."""
    lib_map: Dict[str, Tuple[bool, Dict[str, List[Tuple[str, str, str, float, float]]]]] = {}
    lib_sec = find_child(root, "lib_symbols")
    if not lib_sec:
        return lib_map

    for sym in find_children(lib_sec, "symbol"):
        if len(sym) < 2:
            continue
        lib_id = str(sym[1])
        is_power = find_child(sym, "power") is not None
        units: Dict[str, List[Tuple[str, str, str, float, float]]] = defaultdict(list)

        def _collect_pins(node: List[Any], unit_tag: str) -> None:
            for pin in find_children(node, "pin"):
                ptype = str(pin[1]) if len(pin) > 1 else "passive"
                at_n = find_child(pin, "at")
                px = float(at_n[1]) if at_n and len(at_n) >= 3 else 0.0
                py = float(at_n[2]) if at_n and len(at_n) >= 3 else 0.0
                name_n = find_child(pin, "name")
                num_n = find_child(pin, "number")
                pname = str(name_n[1]) if name_n and len(name_n) >= 2 else ""
                pnum = str(num_n[1]) if num_n and len(num_n) >= 2 else ""
                if pnum:
                    units[unit_tag].append((pnum, pname, ptype, px, py))

        _collect_pins(sym, "0")
        for sub in find_children(sym, "symbol"):
            sub_name = str(sub[1]) if len(sub) > 1 else ""
            parts = sub_name.rsplit("_", 2)
            u_tag = parts[-2] if len(parts) >= 3 and parts[-2].isdigit() else "0"
            _collect_pins(sub, u_tag)

        lib_map[lib_id] = (is_power, dict(units))
    return lib_map


def parse_kicad_schematic_hierarchy(root_sch: Path) -> ParsedSchematicResult:
    """Recursively parses a root .kicad_sch and all hierarchical sub-sheets without external CLI."""
    root_sch = root_sch.resolve()
    if not root_sch.is_file():
        raise FileNotFoundError(f"KiCad schematic not found: {root_sch}")

    uf = _UnionFind()
    all_component_pins: List[Tuple[str, str, str, str, Any]] = []
    sheet_names: List[str] = []
    visited_files: Set[Tuple[Path, str]] = set()

    def _visit_sheet(
        sch_path: Path,
        hier_prefix: str,
        parent_sheet_pin_nodes: Dict[str, Any],
    ) -> None:
        canon = (sch_path.resolve(), hier_prefix)
        if canon in visited_files or not sch_path.is_file():
            return
        visited_files.add(canon)
        sheet_names.append(hier_prefix or sch_path.stem)

        raw = sch_path.read_text(encoding="utf-8")
        parsed = parse_sexp(raw)
        if not parsed:
            return
        root = parsed[0]
        lib_syms = _extract_lib_symbols(root)

        wires: List[Tuple[float, float, float, float]] = []
        sheet_points: List[Tuple[float, float, Any]] = []

        def _reg_point(x: float, y: float) -> Tuple[str, str, Tuple[float, float]]:
            pt = _pt_key(x, y)
            node = ("pt", hier_prefix, pt)
            sheet_points.append((pt[0], pt[1], node))
            return node

        for wire in find_children(root, "wire"):
            pts = find_child(wire, "pts")
            if not pts:
                continue
            xys = find_children(pts, "xy")
            for i in range(len(xys) - 1):
                if len(xys[i]) >= 3 and len(xys[i + 1]) >= 3:
                    x1, y1 = float(xys[i][1]), float(xys[i][2])
                    x2, y2 = float(xys[i + 1][1]), float(xys[i + 1][2])
                    wires.append((x1, y1, x2, y2))
                    n1 = _reg_point(x1, y1)
                    n2 = _reg_point(x2, y2)
                    uf.union(n1, n2)

        for junc in find_children(root, "junction"):
            at_n = find_child(junc, "at")
            if at_n and len(at_n) >= 3:
                _reg_point(float(at_n[1]), float(at_n[2]))

        for lbl in find_children(root, "label"):
            if len(lbl) < 2:
                continue
            lname = str(lbl[1])
            at_n = find_child(lbl, "at")
            if at_n and len(at_n) >= 3:
                pnode = _reg_point(float(at_n[1]), float(at_n[2]))
                full_net = f"{hier_prefix}{lname}" if hier_prefix else lname
                uf.union(pnode, ("local_net", hier_prefix, full_net))

        for glbl in find_children(root, "global_label"):
            if len(glbl) < 2:
                continue
            gname = str(glbl[1])
            at_n = find_child(glbl, "at")
            if at_n and len(at_n) >= 3:
                pnode = _reg_point(float(at_n[1]), float(at_n[2]))
                uf.union(pnode, ("global_net", gname))

        for hlbl in find_children(root, "hierarchical_label"):
            if len(hlbl) < 2:
                continue
            hname = str(hlbl[1])
            at_n = find_child(hlbl, "at")
            if at_n and len(at_n) >= 3:
                pnode = _reg_point(float(at_n[1]), float(at_n[2]))
                if hname in parent_sheet_pin_nodes:
                    uf.union(pnode, parent_sheet_pin_nodes[hname])
                full_net = f"{hier_prefix}{hname}" if hier_prefix else hname
                uf.union(pnode, ("local_net", hier_prefix, full_net))

        for sym in find_children(root, "symbol"):
            lib_n = find_child(sym, "lib_id")
            if not lib_n or len(lib_n) < 2:
                continue
            lib_id = str(lib_n[1])
            at_n = find_child(sym, "at")
            sx = float(at_n[1]) if at_n and len(at_n) >= 3 else 0.0
            sy = float(at_n[2]) if at_n and len(at_n) >= 3 else 0.0
            srot = float(at_n[3]) if at_n and len(at_n) >= 4 else 0.0
            mir_n = find_child(sym, "mirror")
            mirror = str(mir_n[1]) if mir_n and len(mir_n) >= 2 else None
            unit_n = find_child(sym, "unit")
            unit_str = str(unit_n[1]) if unit_n and len(unit_n) >= 2 else "1"
            dnp_n = find_child(sym, "dnp")
            in_board_n = find_child(sym, "in_bom")

            props: Dict[str, str] = {}
            for prop in find_children(sym, "property"):
                if len(prop) >= 3:
                    props[str(prop[1])] = str(prop[2])

            ref = props.get("Reference", "")
            val = props.get("Value", "")
            # Check hierarchical instance override for Reference
            inst_sec = find_child(sym, "instances")
            if inst_sec:
                for proj_n in find_children(inst_sec, "project"):
                    for path_n in find_children(proj_n, "path"):
                        ref_n = find_child(path_n, "reference")
                        if ref_n and len(ref_n) >= 2 and ref_n[1]:
                            ref = str(ref_n[1])

            if dnp_n and len(dnp_n) >= 2 and str(dnp_n[1]).lower() == "yes":
                continue
            if props.get("Exclude from board", "").lower() in ("yes", "true", "1"):
                continue
            if in_board_n and len(in_board_n) >= 2 and str(in_board_n[1]).lower() == "no" and not ref.startswith("#"):
                continue

            is_power_sym, units_dict = lib_syms.get(lib_id, (False, {}))
            if ref.startswith("#PWR") or ":power/" in lib_id.lower() or lib_id.lower().startswith("power:"):
                is_power_sym = True

            pins_to_place = list(units_dict.get("0", [])) + list(units_dict.get(unit_str, []))
            if not pins_to_place and is_power_sym:
                pins_to_place = [("1", val, "power_in", 0.0, 0.0)]

            for pnum, pname, ptype, px, py in pins_to_place:
                wx, wy = _transform_sch_pin(sx, sy, srot, mirror, px, py)
                pnode = _reg_point(wx, wy)
                if is_power_sym:
                    if val:
                        uf.union(pnode, ("global_net", val))
                elif ref and not ref.startswith("#"):
                    all_component_pins.append((ref, pnum, pname, ptype, pnode))

        # Connect T-junctions where a pin/label/junction lands mid-segment on a wire
        for px, py, pnode in sheet_points:
            for x1, y1, x2, y2 in wires:
                if _point_on_segment(px, py, x1, y1, x2, y2):
                    uf.union(pnode, ("pt", hier_prefix, _pt_key(x1, y1)))

        # Traverse hierarchical sub-sheets recursively
        for sheet_n in find_children(root, "sheet"):
            s_props: Dict[str, str] = {}
            for prop in find_children(sheet_n, "property"):
                if len(prop) >= 3:
                    s_props[str(prop[1])] = str(prop[2])
            sname = s_props.get("Sheetname", "")
            sfile = s_props.get("Sheetfile", "")
            if not sfile:
                continue
            child_pins: Dict[str, Any] = {}
            for spin in find_children(sheet_n, "pin"):
                if len(spin) < 2:
                    continue
                sp_name = str(spin[1])
                at_n = find_child(spin, "at")
                if at_n and len(at_n) >= 3:
                    child_pins[sp_name] = _reg_point(float(at_n[1]), float(at_n[2]))

            next_prefix = f"{hier_prefix}/{sname}/" if hier_prefix else f"/{sname}/"
            next_prefix = next_prefix.replace("//", "/")
            _visit_sheet(sch_path.parent / sfile, next_prefix, child_pins)

    _visit_sheet(root_sch, "", {})

    # Group connected components and assign canonical KiCad net names
    cluster_members: Dict[Any, List[Tuple[str, str, str, str]]] = defaultdict(list)
    cluster_names: Dict[Any, List[Tuple[int, str]]] = defaultdict(list)

    for key in list(uf.parent.keys()):
        root_key = uf.find(key)
        if isinstance(key, tuple) and key[0] == "global_net":
            cluster_names[root_key].append((0, key[1]))
        elif isinstance(key, tuple) and key[0] == "local_net":
            cluster_names[root_key].append((1, key[2]))

    for ref, pnum, pname, ptype, pnode in all_component_pins:
        root_key = uf.find(pnode)
        cluster_members[root_key].append((ref, pnum, pname, ptype))

    nets: Dict[str, Set[Tuple[str, str]]] = defaultdict(set)
    pin_types: Dict[str, str] = {}

    for root_key, members in cluster_members.items():
        named = sorted(cluster_names.get(root_key, []), key=lambda x: (x[0], len(x[1]), x[1]))
        if named:
            net_name = named[0][1]
        elif len(members) == 1:
            ref, pnum, _pname, _ptype = members[0]
            net_name = f"unconnected-({ref}-Pad{pnum})"
        else:
            first_ref, first_pin, first_pname, _ptype = sorted(members)[0]
            tag = first_pname or f"Pad{first_pin}"
            net_name = f"Net-({first_ref}-{tag})"

        for ref, pnum, _pname, ptype in members:
            nets[net_name].add((ref, pnum))
            if ptype:
                pin_types[f"{ref}.{pnum}"] = ptype

    return ParsedSchematicResult(
        source=str(root_sch),
        nets=dict(nets),
        pin_types=pin_types,
        hierarchical_sheets=sheet_names,
    )