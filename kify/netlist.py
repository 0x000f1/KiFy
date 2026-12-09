from dataclasses import dataclass, field
import re
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Dict, List, Set
import xml.etree.ElementTree as ET

from .config import KifyConfig
from .models import BoardModel
from .schematic_parser import parse_kicad_schematic_hierarchy


@dataclass
class SchematicNetlist:
    source: str
    nets: Dict[str, Set[tuple[str, str]]] = field(default_factory=dict)
    pin_types: Dict[str, str] = field(default_factory=dict)
    hierarchical_sheets: List[str] = field(default_factory=list)

    @property
    def net_by_pin(self) -> Dict[str, str]:
        return {
            f"{ref}.{pin}": net
            for net, nodes in self.nets.items()
            for ref, pin in nodes
        }


@dataclass(frozen=True)
class NetlistDifference:
    ref: str
    pin: str
    schematic_net: str
    pcb_net: str
    status: str


def normalize_net_name(net: str) -> str:
    """Normalizes KiCad escaped net names (e.g. '{slash}' -> '/') for reliable comparison."""
    if not net:
        return ""
    cleaned = net.replace("{slash}", "/").replace("{backslash}", "\\").strip()
    if cleaned.lower().startswith("unconnected-("):
        return ""
    return cleaned


def _read_xml_netlist(
    path: Path, source: str, hierarchical_sheets: List[str] | None = None
) -> SchematicNetlist:
    try:
        root = ET.parse(path).getroot()
    except (ET.ParseError, OSError) as exc:
        raise ValueError(f"Unable to read KiCad XML netlist: {exc}") from exc
    if root.tag != "export":
        raise ValueError("Expected a KiCad XML netlist with an <export> root element.")

    nets_node = root.find("nets")
    if nets_node is None:
        raise ValueError("The netlist has no <nets> section.")

    parsed = SchematicNetlist(
        source=source,
        hierarchical_sheets=list(hierarchical_sheets or []),
    )
    for net_node in nets_node.findall("net"):
        net_name = normalize_net_name(net_node.get("name") or "")
        if not net_name:
            continue
        nodes: Set[tuple[str, str]] = set()
        for node in net_node.findall("node"):
            ref, pin = node.get("ref"), node.get("pin")
            if not ref or not pin:
                continue
            nodes.add((ref, pin))
            pintype = node.get("pintype", "")
            if pintype:
                parsed.pin_types[f"{ref}.{pin}"] = pintype
        if nodes:
            parsed.nets[net_name] = nodes
    return parsed


def load_schematic_netlist(path: Path) -> SchematicNetlist:
    source = path.resolve()
    if source.suffix.lower() not in (".kicad_sch", ".xml", ".net"):
        raise ValueError("Choose a KiCad schematic (.kicad_sch) or KiCad XML netlist (.xml/.net).")

    if source.suffix.lower() != ".kicad_sch":
        return _read_xml_netlist(source, str(source))

    # Always parse the S-expression hierarchy to discover all sub-sheets and provide a CLI-free fallback
    sexp_parsed = parse_kicad_schematic_hierarchy(source)
    sheets = sexp_parsed.hierarchical_sheets

    cli = shutil.which("kicad-cli")
    if cli:
        with tempfile.TemporaryDirectory(prefix="kify-netlist-") as temp_dir:
            output = Path(temp_dir) / "schematic.xml"
            try:
                result = subprocess.run(
                    [cli, "sch", "export", "netlist", "--format", "kicadxml", "--output", str(output), str(source)],
                    capture_output=True,
                    text=True,
                    check=False,
                    timeout=60,
                )
                if result.returncode == 0 and output.is_file():
                    return _read_xml_netlist(output, str(source), hierarchical_sheets=sheets)
            except (subprocess.TimeoutExpired, OSError):
                pass

    norm_nets: Dict[str, Set[tuple[str, str]]] = {}
    for raw_net, nodes in sexp_parsed.nets.items():
        clean = normalize_net_name(raw_net)
        if clean:
            norm_nets.setdefault(clean, set()).update(nodes)

    return SchematicNetlist(
        source=str(source),
        nets=norm_nets,
        pin_types=dict(sexp_parsed.pin_types),
        hierarchical_sheets=sheets,
    )


def _rail_voltage(net: str, cfg: KifyConfig) -> float | None:
    if "V_IN_MAIN" in net.upper() or "V_PROTECTED" in net.upper():
        return cfg.sim_vin_v
    match = re.search(r"(?<![A-Z0-9.])([0-9]+(?:\.[0-9]+)?)\s*V(?![A-Z0-9])", net, re.IGNORECASE)
    return float(match.group(1)) if match else None


def apply_schematic_netlist(board: BoardModel, netlist: SchematicNetlist, cfg: KifyConfig) -> None:
    board.schematic_netlist_source = netlist.source
    board.schematic_net_by_pin = netlist.net_by_pin
    board.schematic_net_pintypes = dict(netlist.pin_types)
    board.hierarchical_sheets = list(netlist.hierarchical_sheets)

    for net, nodes in netlist.nets.items():
        if any(
            netlist.pin_types.get(f"{ref}.{pin}", "").lower() in {"power_in", "power_out", "power_flag"}
            for ref, pin in nodes
        ):
            board.power_nets.add(net)
        voltage = _rail_voltage(net, cfg)
        if voltage is not None:
            board.rail_voltages[net] = voltage


def compare_board_netlist(board: BoardModel) -> list[NetlistDifference]:
    if not board.schematic_netlist_source:
        return []

    pcb_by_pin = {
        f"{ref}.{pin.number}": normalize_net_name(pin.net)
        for ref, component in board.components.items()
        for pin in component.pins
        if normalize_net_name(pin.net)
    }
    sch_by_pin = {
        key: normalize_net_name(net)
        for key, net in board.schematic_net_by_pin.items()
        if normalize_net_name(net)
    }
    differences: list[NetlistDifference] = []
    for key in sorted(set(sch_by_pin) | set(pcb_by_pin)):
        schematic_net = sch_by_pin.get(key, "")
        pcb_net = pcb_by_pin.get(key, "")
        if schematic_net == pcb_net:
            continue
        ref, pin = key.rsplit(".", 1)
        status = "MISMATCH" if schematic_net and pcb_net else ("MISSING_ON_PCB" if schematic_net else "PCB_ONLY")
        differences.append(NetlistDifference(ref, pin, schematic_net, pcb_net, status))
    return differences