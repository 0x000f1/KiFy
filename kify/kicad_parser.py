import math
import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from .config import KifyConfig
from .datasheet_db import DatasheetDB
from .models import (
    BoardModel, BoardOutline, Component, CopperZone, KeepoutZone, Pin, StackupLayer, TrackSegment, Via
)
from .sexp import find_child, find_children, parse_sexp


def parse_voltage(text: str) -> Optional[float]:
    m_range = re.search(r"\d+(?:\.\d+)?\s*[-~..]+\s*(\d+(?:\.\d+)?)\s*V\b", text, re.IGNORECASE)
    if m_range:
        return float(m_range.group(1))
    m = re.search(r"(\d+(?:\.\d+)?)\s*V\b", text, re.IGNORECASE)
    return float(m.group(1)) if m else None


def parse_current(text: str) -> Optional[float]:
    m = re.search(r"(\d+(?:\.\d+)?)\s*A\b", text)
    return float(m.group(1)) if m else None


def parse_resistance(text: str) -> Optional[float]:
    clean = text.replace("Ω", "R").replace("Ohm", "R")
    m = re.search(r"(\d+(?:\.\d+)?)\s*([mMkK])R?\b", clean)
    if m:
        return float(m.group(1)) * {"m": 1e-3, "k": 1e3, "K": 1e3, "M": 1e6}[m.group(2)]
    m2 = re.search(r"(\d+(?:\.\d+)?)\s*R\b", clean)
    return float(m2.group(1)) if m2 else None


def parse_capacitance(text: str) -> Optional[float]:
    clean = text.replace("µ", "u").replace("μ", "u")
    m = re.search(r"(\d+(?:\.\d+)?)\s*([pnum])F\b", clean, re.IGNORECASE)
    return float(m.group(1)) * {"p": 1e-12, "n": 1e-9, "u": 1e-6, "m": 1e-3}[m.group(2).lower()] if m else None


def parse_inductance(text: str) -> Optional[float]:
    clean = text.replace("µ", "u").replace("μ", "u")
    m = re.search(r"(\d+(?:\.\d+)?)\s*([pnum])H\b", clean, re.IGNORECASE)
    return float(m.group(1)) * {"p": 1e-12, "n": 1e-9, "u": 1e-6, "m": 1e-3}[m.group(2).lower()] if m else None


def infer_category(ref: str, value: str, desc: str) -> str:
    r = ref.upper()
    blob = f"{value} {desc}".upper()
    if r.startswith("R"):
        return "shunt_resistor" if ("10M" in value.upper() or "SHUNT" in blob or "SENSE" in blob) else "resistor"
    if r.startswith("C"):
        return "capacitor"
    if r.startswith("L"):
        return "inductor"
    if r.startswith("Q"):
        return "mosfet"
    if r.startswith("DZ") or "ZENER" in blob:
        return "zener_diode"
    if "TVS" in blob or "TRANSIENT" in blob or "SMBJ" in blob or "SMAJ" in blob:
        return "tvs_diode"
    if "WS2812" in blob or "RGB" in blob or "LED" in blob:
        return "led"
    if r.startswith("D"):
        return "schottky_diode" if "SCHOTTKY" in blob or "B560" in blob else "diode"
    if r.startswith("F") and not r.startswith("FID"):
        return "fuse"
    if r.startswith("J"):
        return "connector"
    if "STEP DOWN" in blob or "BUCK" in blob or "TPS54" in blob or "SY808" in blob:
        return "buck_regulator"
    if "DRIVER" in blob or "UCC27" in blob:
        return "gate_driver"
    if "MCU" in blob or "ESP32" in blob or "STM32" in blob:
        return "mcu"
    if "WATCHDOG" in blob or "STWD" in blob:
        return "watchdog"
    if "OPTO" in blob or "TLP" in blob:
        return "optocoupler"
    if "ESD" in blob or "SRV05" in blob:
        return "esd_array"
    return "ic" if r.startswith("U") else "other"


def auto_assign_pin_role(pnum: str, pname: str, pintype: str, category: str, spec: Optional[dict]) -> str:
    clean = re.sub(r"_\d+$", "", pname).upper()
    if spec and "pins" in spec:
        for role, aliases in spec["pins"].items():
            alias_up = [str(a).upper() for a in aliases]
            if clean in alias_up or pnum.upper() in alias_up:
                return role
    if clean in ("GND", "VSS", "GNDPAD", "EP", "AGND", "PGND"):
        return "gnd"
    if clean in ("VIN", "IN", "V_IN"):
        return "vin"
    if clean in ("VCC", "VDD", "3V3", "VS", "V_{DD}") or "3V3" in clean:
        return "vcc"
    if clean in ("VBUS",):
        return "vbus"
    if clean in ("FB", "VFB"):
        return "fb"
    if clean in ("SW", "LX", "PH"):
        return "sw"
    if clean in ("BOOT", "BST"):
        return "boot"
    if clean in ("EN", "ENA", "ENB", "CHIP_PU", "EN/CHIP_PU"):
        return "en"
    if "SDA" in clean:
        return "sda"
    if "SCL" in clean:
        return "scl"
    if "TX" in clean or "TXD" in clean:
        return "uart_tx"
    if "RX" in clean or "RXD" in clean:
        return "uart_rx"
    if "USB_D+" in clean:
        return "usb_dp"
    if "USB_D-" in clean:
        return "usb_dm"
    if category == "mosfet":
        if clean in ("G", "GATE"):
            return "gate"
        if clean in ("D", "DRAIN"):
            return "drain"
        if clean in ("S", "SOURCE"):
            return "source"
    if category in ("diode", "schottky_diode", "tvs_diode", "zener_diode", "led"):
        if clean in ("K", "CATHODE", "A1"):
            return "cathode"
        if clean in ("A", "ANODE", "A2"):
            return "anode"
    if pintype == "power_in":
        return "power_in"
    if pintype == "power_out":
        return "power_out"
    return "signal"


def estimate_power_w(comp: Component, spec: Optional[dict]) -> float:
    if spec and "power_dissipation_w" in spec:
        return float(spec["power_dissipation_w"])
    cat = comp.category
    if cat == "buck_regulator":
        return 0.45
    if cat == "mcu":
        return 0.35
    if cat == "mosfet":
        return 0.30
    if cat == "shunt_resistor" and comp.resistance_ohm:
        return (5.0 ** 2) * comp.resistance_ohm
    if cat == "schottky_diode":
        return 0.35
    if cat == "gate_driver":
        return 0.12
    if cat == "led":
        return 0.06
    return 0.01 if cat == "ic" else 0.0


def _optional_spec_float(
    spec: Optional[dict], key: str, *, allow_zero: bool = False
) -> Optional[float]:
    if not spec or spec.get(key) is None:
        return None
    try:
        value = float(spec[key])
    except (TypeError, ValueError) as exc:
        raise ValueError(f"Invalid datasheet value for {key}: {spec[key]!r}") from exc
    if not math.isfinite(value) or value < 0.0 or (value == 0.0 and not allow_zero):
        requirement = "a non-negative" if allow_zero else "a positive"
        raise ValueError(f"Datasheet value for {key} must be {requirement} finite number")
    return value


def _kicad_rotate(dx: float, dy: float, deg: float) -> Tuple[float, float]:
    rad = math.radians(-deg)
    return dx * math.cos(rad) - dy * math.sin(rad), dx * math.sin(rad) + dy * math.cos(rad)


def _resolve_net_node(net_node: Optional[List[Any]], net_id_to_name: Dict[str, str]) -> str:
    if not net_node:
        return ""
    if len(net_node) >= 3:
        return str(net_node[2])
    if len(net_node) >= 2:
        raw = str(net_node[1])
        return net_id_to_name.get(raw, raw)
    return ""


def _extract_pts(pts_node: Optional[List[Any]]) -> List[Tuple[float, float]]:
    if not pts_node:
        return []
    raw_pts: List[Tuple[float, float]] = []
    for point in find_children(pts_node, "xy"):
        if len(point) >= 3:
            xy = (float(point[1]), float(point[2]))
            if not raw_pts or xy != raw_pts[-1]:
                raw_pts.append(xy)
    if len(raw_pts) > 1 and raw_pts[0] == raw_pts[-1]:
        raw_pts.pop()
    return raw_pts


def _expand_zone_layers(z_node: List[Any], copper_layers: List[str]) -> List[str]:
    target_layers: List[str] = []
    lay_single = find_child(z_node, "layer")
    lays_multi = find_child(z_node, "layers")
    if lay_single and len(lay_single) >= 2:
        raw_lays = [str(lay_single[1])]
    elif lays_multi and len(lays_multi) >= 2:
        raw_lays = [str(item) for item in lays_multi[1:]]
    else:
        raw_lays = ["F.Cu"]

    for item in raw_lays:
        if item in ("*.Cu", "F&B.Cu"):
            for cl in (copper_layers if item == "*.Cu" else ["F.Cu", "B.Cu"]):
                if cl not in target_layers:
                    target_layers.append(cl)
        elif item not in target_layers:
            target_layers.append(item)
    return target_layers


def parse_kicad_pcb(path: Path, db: DatasheetDB, cfg: KifyConfig) -> BoardModel:
    raw = path.read_text(encoding="utf-8")
    root = parse_sexp(raw)[0]
    model = BoardModel(file_path=str(path))

    tb = find_child(root, "title_block")
    if tb:
        t_n = find_child(tb, "title")
        if t_n and len(t_n) >= 2:
            model.title = t_n[1]

    gen = find_child(root, "general")
    if gen:
        g_th = find_child(gen, "thickness")
        if g_th and len(g_th) >= 2:
            model.board_thickness_mm = float(g_th[1])

    setup = find_child(root, "setup")
    stackup_n = find_child(setup, "stackup") if setup else None
    copper_order: List[str] = []
    z_cursor = 0.0
    if stackup_n:
        for lay in find_children(stackup_n, "layer"):
            lname = lay[1]
            ty_n = find_child(lay, "type")
            th_n = find_child(lay, "thickness")
            er_n = find_child(lay, "epsilon_r")
            ltype = ty_n[1] if ty_n else "other"
            th = float(th_n[1]) if th_n else 0.0
            er = float(er_n[1]) if er_n else cfg.effective_er()
            model.stackup.append(StackupLayer(lname, ltype, th, er, z_cursor))
            if ltype == "copper":
                model.copper_thickness_mm[lname] = th if th > 0 else 0.035
                copper_order.append(lname)
            z_cursor += th
    if z_cursor > 0:
        model.board_thickness_mm = z_cursor
    model.copper_layers = copper_order or ["F.Cu", "B.Cu"]
    if not model.copper_thickness_mm:
        model.copper_thickness_mm = {l: 0.035 for l in model.copper_layers}

    edge_xs, edge_ys = [], []
    corner_r = 0.0
    for tag in ("gr_rect", "gr_line"):
        for g in find_children(root, tag):
            lay = find_child(g, "layer")
            if lay and lay[1] == "Edge.Cuts":
                s_n, e_n, r_n = find_child(g, "start"), find_child(g, "end"), find_child(g, "radius")
                if s_n and e_n:
                    edge_xs.extend([float(s_n[1]), float(e_n[1])])
                    edge_ys.extend([float(s_n[2]), float(e_n[2])])
                if r_n:
                    corner_r = max(corner_r, float(r_n[1]))

    net_id_to_name: Dict[str, str] = {}
    net_names: set[str] = set()
    for net_decl in find_children(root, "net"):
        if len(net_decl) >= 3:
            nid = str(net_decl[1])
            nname = str(net_decl[2])
            net_id_to_name[nid] = nname
            if nname:
                net_names.add(nname)

    for fp in find_children(root, "footprint"):
        fp_name = fp[1]
        lay_n = find_child(fp, "layer")
        layer = lay_n[1] if lay_n else "F.Cu"
        at_n = find_child(fp, "at")
        fx = float(at_n[1]) if at_n else 0.0
        fy = float(at_n[2]) if at_n else 0.0
        frot = float(at_n[3]) if at_n and len(at_n) >= 4 else 0.0

        props: Dict[str, str] = {p[1]: p[2] for p in find_children(fp, "property") if len(p) >= 3}
        ref, val, desc = props.get("Reference", ""), props.get("Value", ""), props.get("Description", "")
        if not ref or ref.startswith(("FID", "H", "REF", "QR")):
            continue

        spec = db.match(val)
        cat = spec["category"] if spec else infer_category(ref, val, desc)

        comp = Component(
            ref=ref, value=val, footprint=fp_name, layer=layer,
            x=fx, y=fy, rotation=frot, description=desc, category=cat,
            resistance_ohm=parse_resistance(val) if cat in ("resistor", "shunt_resistor") else None,
            capacitance_f=parse_capacitance(val) if cat == "capacitor" else None,
            inductance_h=parse_inductance(val) if cat == "inductor" else None,
            voltage_rating_v=parse_voltage(val) or parse_voltage(desc),
            current_rating_a=parse_current(val) or parse_current(desc),
            thermal_resistance_c_per_w=_optional_spec_float(spec, "thermal_resistance_c_per_w"),
            max_junction_temp_c=_optional_spec_float(spec, "max_junction_temp_c"),
            thermal_uncertainty_pct=_optional_spec_float(
                spec, "thermal_uncertainty_pct", allow_zero=True
            ) or 0.0,
            datasheet_part=spec["part"] if spec else None,
        )

        # Exact world-space bounds from F.Fab/B.Fab + Pads
        bxs, bys = [], []
        for tag in ("fp_line", "fp_rect"):
            for g in find_children(fp, tag):
                gl = find_child(g, "layer")
                if gl and gl[1] in ("F.Fab", "B.Fab"):
                    sn, en = find_child(g, "start"), find_child(g, "end")
                    if sn and en:
                        for lx, ly in ((float(sn[1]), float(sn[2])), (float(en[1]), float(en[2]))):
                            rx, ry = _kicad_rotate(lx, ly, frot)
                            bxs.append(fx + rx)
                            bys.append(fy + ry)

        for pad in find_children(fp, "pad"):
            pnum = pad[1]
            if not pnum:
                continue
            is_tht = (pad[2] if len(pad) > 2 else "smd") == "thru_hole"
            net = _resolve_net_node(find_child(pad, "net"), net_id_to_name)
            if net:
                net_names.add(net)
            pf_n, pt_n = find_child(pad, "pinfunction"), find_child(pad, "pintype")
            pname, ptype = (pf_n[1] if pf_n else ""), (pt_n[1] if pt_n else "passive")
            if net and ptype in ("power_in", "power_out", "power_flag"):
                model.power_nets.add(net)
            pat_n, sz_n = find_child(pad, "at"), find_child(pad, "size")
            pdx, pdy = (float(pat_n[1]), float(pat_n[2])) if pat_n else (0.0, 0.0)
            prot = float(pat_n[3]) if pat_n and len(pat_n) >= 4 else frot
            sx, sy = (float(sz_n[1]), float(sz_n[2])) if sz_n else (0.8, 0.8)
            if abs(prot % 180 - 90) < 45:
                sx, sy = sy, sx
            rx, ry = _kicad_rotate(pdx, pdy, frot)
            px, py = fx + rx, fy + ry
            bxs.extend([px - sx / 2.0, px + sx / 2.0])
            bys.extend([py - sy / 2.0, py + sy / 2.0])
            role = auto_assign_pin_role(pnum, pname, ptype, cat, spec)
            comp.pins.append(Pin(pnum, pname, ptype, net, role, px, py, sx, sy, prot, is_tht, layer))

        if bxs and bys:
            comp.min_x, comp.max_x = min(bxs), max(bxs)
            comp.min_y, comp.max_y = min(bys), max(bys)
        else:
            comp.min_x, comp.max_x, comp.min_y, comp.max_y = fx - 1.0, fx + 1.0, fy - 0.8, fy + 0.8

        comp.power_dissipation_w = estimate_power_w(comp, spec)
        model.components[ref] = comp

    for seg in find_children(root, "segment"):
        s_n, e_n = find_child(seg, "start"), find_child(seg, "end")
        w_n, l_n, n_n = find_child(seg, "width"), find_child(seg, "layer"), find_child(seg, "net")
        if s_n and e_n and w_n and l_n:
            net_val = _resolve_net_node(n_n, net_id_to_name)
            sx, sy, ex, ey = float(s_n[1]), float(s_n[2]), float(e_n[1]), float(e_n[2])
            model.tracks.append(TrackSegment(
                net=net_val, layer=l_n[1], width_mm=float(w_n[1]),
                start=(sx, sy), end=(ex, ey), length_mm=math.hypot(ex - sx, ey - sy),
            ))

    for v in find_children(root, "via"):
        at_n, sz_n = find_child(v, "at"), find_child(v, "size")
        dr_n, ly_n, n_n = find_child(v, "drill"), find_child(v, "layers"), find_child(v, "net")
        if at_n and sz_n:
            net_val = _resolve_net_node(n_n, net_id_to_name)
            lays = (ly_n[1], ly_n[2]) if ly_n and len(ly_n) >= 3 else ("F.Cu", "B.Cu")
            model.vias.append(Via(
                x=float(at_n[1]), y=float(at_n[2]),
                size_mm=float(sz_n[1]), drill_mm=float(dr_n[1]) if dr_n else 0.3,
                layers=lays, net=net_val,
            ))

    for z_tag in ("zone", "rule_area"):
        for z in find_children(root, z_tag):
            ko_n = find_child(z, "keepout")
            if ko_n is not None:
                poly_n = find_child(z, "polygon")
                pts_n = find_child(poly_n, "pts") if poly_n else None
                raw_pts = _extract_pts(pts_n)
                if len(raw_pts) >= 3:
                    def _ko_flag(tag: str) -> bool:
                        item = find_child(ko_n, tag)
                        return (str(item[1]).lower() == "not_allowed") if item and len(item) >= 2 else True

                    for ko_lay in _expand_zone_layers(z, model.copper_layers):
                        model.keepouts.append(KeepoutZone(
                            layer=ko_lay,
                            points=raw_pts,
                            no_tracks=_ko_flag("tracks"),
                            no_vias=_ko_flag("vias"),
                            no_pour=_ko_flag("copperpour"),
                            no_footprints=_ko_flag("footprints"),
                        ))
                continue

            nn = find_child(z, "net_name") or find_child(z, "net")
            net_val = _resolve_net_node(nn, net_id_to_name)
            for fpoly in find_children(z, "filled_polygon"):
                ly_n, pts_n = find_child(fpoly, "layer"), find_child(fpoly, "pts")
                if ly_n and pts_n:
                    raw_pts = _extract_pts(pts_n)
                    if len(raw_pts) >= 3:
                        model.zones.append(CopperZone(net=net_val, layer=ly_n[1], points=raw_pts))

    if edge_xs and edge_ys:
        model.outline = BoardOutline(min(edge_xs), min(edge_ys), max(edge_xs), max(edge_ys), corner_r)
    elif model.components:
        xs = [c.center_x for c in model.components.values()]
        ys = [c.center_y for c in model.components.values()]
        model.outline = BoardOutline(min(xs) - 4, min(ys) - 4, max(xs) + 4, max(ys) + 4, 2.0)

    for n in net_names:
        m = re.search(r"\+(\d+(?:\.\d+)?)V", n)
        if m:
            model.rail_voltages[n] = float(m.group(1))
        elif "V_IN_MAIN" in n or "V_PROTECTED" in n:
            model.rail_voltages[n] = cfg.sim_vin_v

    return model