from dataclasses import dataclass
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
from typing import Dict, List

from .config import KifyConfig
from .models import BoardModel, Component
from .signal_sim import simulated_net_current_a


@dataclass(frozen=True)
class SpiceResult:
    source: str
    simulator: str
    output: str
    node_voltages_v: dict[str, float]
    device_currents_a: dict[str, float]
    generated_netlist: str = ""
    is_auto_synthesized: bool = False


_ANALYSIS_RE = re.compile(r"^\s*\.(?:op|tran|ac|dc)\b", re.IGNORECASE | re.MULTILINE)
_NODE_VOLTAGE_RE = re.compile(r"^v\(([^)]+)\)\s*=\s*([-+0-9.eE]+)", re.IGNORECASE | re.MULTILINE)
_DEVICE_CURRENT_RE = re.compile(r"^i\(([^)]+)\)\s*=\s*([-+0-9.eE]+)", re.IGNORECASE | re.MULTILINE)
_PRINT_VALUE_RE = re.compile(r"^\s*([A-Za-z0-9_.$+#-]+)\s*=\s*([-+0-9.eE]+)\s*$", re.MULTILINE)
_MODEL_DEF_RE = re.compile(r"^\s*\.model\s+([A-Za-z0-9_.$+-]+)", re.IGNORECASE | re.MULTILINE)
_SUBCKT_DEF_RE = re.compile(r"^\s*\.subckt\s+([A-Za-z0-9_.$+-]+)", re.IGNORECASE | re.MULTILINE)


def _spice_node(net: str) -> str:
    """Converts a KiCad net name into a valid ngspice node identifier ('0' for ground)."""
    clean = net.replace("{slash}", "_").strip()
    if not clean or clean.upper() in ("GND", "PGND", "AGND", "VSS", "0"):
        return "0"
    sanitized = re.sub(r"[^A-Za-z0-9_]", "_", clean)
    sanitized = re.sub(r"_+", "_", sanitized).strip("_")
    return sanitized.lower() or "n_unnamed"


def _spice_dev(ref: str) -> str:
    return re.sub(r"[^A-Za-z0-9_]", "_", ref.strip()).lower()


def _sanitize_kicad_spice_netlist(netlist: str) -> str:
    """Cleans raw KiCad schematic SPICE exports so unmodeled symbols & mounting holes do not crash ngspice."""
    defined_models = {m.lower() for m in _MODEL_DEF_RE.findall(netlist)}
    defined_subckts = {s.lower() for s in _SUBCKT_DEF_RE.findall(netlist)}

    header_models = [
        "* KiFy fallback SPICE models for unmodeled KiCad schematic symbols",
        ".model __kify_d_gen D(IS=1e-12 N=1.05 RS=0.05)",
        ".model __kify_d_schottky D(IS=2e-6 N=1.08 RS=0.025)",
        ".model __kify_d_zener D(IS=1e-12 N=1.1 BV=15 IBV=1e-3)",
        ".model __kify_d_led D(IS=1e-18 N=2.2 RS=2.0)",
        ".model __kify_nmos NMOS(VTO=2.0 KP=5.0)",
        ".model __kify_pmos PMOS(VTO=-2.0 KP=5.0)",
    ]

    out_lines: List[str] = []
    discovered_nodes: set[str] = set()
    injected_models = False

    def _track_nodes(nodes: List[str]) -> None:
        for nd in nodes:
            low = nd.lower()
            if low and low != "0" and not low.startswith(("unconnected-", "__")):
                discovered_nodes.add(low)

    for raw_line in netlist.splitlines():
        line = raw_line.strip()
        if not line:
            out_lines.append(raw_line)
            continue
        if line.startswith("*"):
            out_lines.append(raw_line)
            if not injected_models:
                out_lines.extend(header_models)
                injected_models = True
            continue
        if not injected_models:
            out_lines.extend(header_models)
            injected_models = True

        if line.startswith((".", "+")):
            out_lines.append(raw_line)
            continue

        tokens = line.split()
        dev_name = tokens[0]
        dev_up = dev_name.upper()
        prefix = dev_up[0]

        if dev_up.startswith(("H", "FID", "MH", "MP", "LOGO", "TP", "G***")):
            out_lines.append(f"* [KiFy skipped mechanical/non-SPICE symbol] {raw_line}")
            continue

        if prefix in ("R", "C", "L"):
            if len(tokens) < 4:
                out_lines.append(f"* [KiFy skipped incomplete passive] {raw_line}")
                continue
            _track_nodes(tokens[1:3])
            val_tok = tokens[3].replace("Ω", "").replace("Ohm", "").replace("µ", "u").replace("μ", "u")
            m = re.match(r"^([0-9]+(?:\.[0-9]+)?(?:[fpnumkMGT]|meg)?)", val_tok, re.IGNORECASE)
            if m:
                out_lines.append(f"{dev_name} {tokens[1]} {tokens[2]} {m.group(1)}")
                continue

        if prefix == "F":
            if len(tokens) >= 3 and not tokens[2].startswith("_"):
                _track_nodes(tokens[1:3])
                out_lines.append(f"R_{dev_name} {tokens[1]} {tokens[2]} 5m")
            else:
                out_lines.append(f"* [KiFy skipped unmodeled fuse] {raw_line}")
            continue

        if prefix == "D":
            if len(tokens) < 4:
                out_lines.append(f"* [KiFy skipped unmodeled diode/zener] {raw_line}")
                continue
            _track_nodes(tokens[1:3])
            mdl = tokens[3].lower()
            if mdl not in defined_models:
                if "led" in mdl or "ws2812" in mdl:
                    mdl = "__kify_d_led"
                elif dev_up.startswith("DZ") or any(k in mdl for k in ("bzt", "smbj", "smaj", "zener", "tvs")):
                    mdl = "__kify_d_zener"
                elif any(k in mdl for k in ("b560", "ss3", "ss5", "mbr", "schottky")):
                    mdl = "__kify_d_schottky"
                else:
                    mdl = "__kify_d_gen"
            out_lines.append(f"{dev_name} {tokens[1]} {tokens[2]} {mdl}")
            continue

        if prefix == "Q":
            if len(tokens) < 5:
                out_lines.append(f"* [KiFy skipped incomplete transistor] {raw_line}")
                continue
            mdl = tokens[-1].lower()
            if mdl not in defined_models:
                _track_nodes(tokens[1:4])
                mos_mdl = "__kify_pmos" if ("80p" in mdl or mdl.startswith("p")) else "__kify_nmos"
                out_lines.append(f"M_{dev_name} {tokens[1]} {tokens[2]} {tokens[3]} {tokens[3]} {mos_mdl}")
                continue

        if prefix == "X":
            if len(tokens) < 3:
                out_lines.append(f"* [KiFy skipped incomplete subcircuit] {raw_line}")
                continue
            sub_name = tokens[-1].lower()
            if sub_name not in defined_subckts:
                _track_nodes(tokens[1:-1])
                out_lines.append(f"* [KiFy skipped unmodeled subcircuit] {raw_line}")
                continue

        if dev_up.startswith(("J", "JP", "SW", "U")):
            _track_nodes(tokens[1:-1] if len(tokens) > 2 else tokens[1:])
            out_lines.append(f"* [KiFy skipped unmodeled symbol] {raw_line}")
            continue

        if len(tokens) >= 3:
            _track_nodes(tokens[1:3])
        out_lines.append(raw_line)

    if discovered_nodes:
        out_lines.append("* KiFy high-impedance DC reference bleeds")
        for idx, nd in enumerate(sorted(discovered_nodes), start=1):
            out_lines.append(f"R_KIFY_BLEED_{idx} {nd} 0 1G")

    return "\n".join(out_lines) + "\n"


def build_behavioral_spice_netlist(board: BoardModel, cfg: KifyConfig) -> str:
    """Synthesizes a self-contained behavioral SPICE netlist from BoardModel & KifyConfig."""
    lines: List[str] = [
        f"* KiFy Automatic Behavioral SPICE Netlist — {board.title or Path(board.file_path).name or 'Board'}",
        f"* Operating point: Vin={cfg.sim_vin_v:.2f} V, Iload={cfg.sim_iload_a:.2f} A, Tamb={cfg.ambient_temp_c:.1f} C",
        ".model D_GEN D(IS=1e-12 N=1.05 RS=0.05)",
        ".model D_SCHOTTKY D(IS=2e-6 N=1.08 RS=0.025)",
        ".model D_LED D(IS=1e-18 N=2.2 RS=2.0)",
        "",
    ]

    active_nodes: set[str] = {"0"}
    driven_rails: set[str] = set()

    # Detect rails fed across a shunt resistor so we do not short both sides with ideal voltage sources
    shunt_pairs: list[tuple[str, str]] = []
    for comp in board.components.values():
        if comp.category == "shunt_resistor" and len(comp.pins) >= 2:
            n1, n2 = comp.pins[0].net, comp.pins[1].net
            if n1 and n2 and n1 != n2:
                shunt_pairs.append((n1, n2))

    # 1. Primary input voltage source(s)
    input_rails = [
        net for net in sorted(board.rail_voltages)
        if any(tag in net.upper() for tag in ("V_PROTECTED", "V_IN_MAIN", "VIN", "+24V", "+48V", "+12V"))
    ]
    if not input_rails and board.rail_voltages:
        highest = max(board.rail_voltages.items(), key=lambda kv: kv[1])[0]
        input_rails = [highest]

    # Prefer upstream V_PROTECTED over downstream V_IN_MAIN when a shunt connects them
    if any("V_PROTECTED" in n.upper() for n in input_rails) and any("V_IN_MAIN" in n.upper() for n in input_rails):
        if shunt_pairs:
            input_rails = [n for n in input_rails if "V_IN_MAIN" not in n.upper()]

    shunt_fed_rails: set[str] = set()
    for n1, n2 in shunt_pairs:
        if n1 in input_rails and n2 not in input_rails:
            shunt_fed_rails.add(n2)
        elif n2 in input_rails and n1 not in input_rails:
            shunt_fed_rails.add(n1)

    for idx, rnet in enumerate(input_rails, start=1):
        snode = _spice_node(rnet)
        if snode != "0" and snode not in driven_rails:
            v_val = board.rail_voltages.get(rnet, cfg.sim_vin_v)
            lines.append(f"V_IN{idx} {snode} 0 DC {v_val:.4f}")
            driven_rails.add(snode)
            active_nodes.add(snode)

    # 2. Buck regulators (behavioral output voltage from feedback divider + series output resistance)
    def _on_net(net: str) -> List[Component]:
        return [c for c in board.components.values() if any(p.net == net for p in c.pins)]

    for comp in sorted(board.components.values(), key=lambda c: c.ref):
        if comp.category != "buck_regulator":
            continue
        fb_net = comp.net_for_role("fb")
        v_ref = comp.v_ref_override or (0.6 if "SY808" in comp.value.upper() else 0.8)
        if not fb_net:
            continue
        r_top = r_bot = out_net = None
        for res in _on_net(fb_net):
            if res.category != "resistor" or not res.resistance_ohm:
                continue
            others = [p.net for p in res.pins if p.net and p.net != fb_net]
            if not others:
                continue
            if others[0].upper() in ("GND", "PGND", "AGND"):
                r_bot = res
            elif others[0] in board.rail_voltages:
                r_top, out_net = res, others[0]
        if r_top and r_bot and out_net:
            v_out = v_ref * (1.0 + r_top.resistance_ohm / r_bot.resistance_ohm)
            s_out = _spice_node(out_net)
            if s_out != "0" and s_out not in driven_rails:
                dev = _spice_dev(comp.ref)
                lines.append(f"V_BUCK_{dev} {s_out}_ideal 0 DC {v_out:.4f}")
                lines.append(f"R_OUT_{dev} {s_out}_ideal {s_out} 0.015")
                driven_rails.add(s_out)
                active_nodes.add(s_out)

    # 3. Passive components, shunts, fuses, diodes, and inductors
    for comp in sorted(board.components.values(), key=lambda c: c.ref):
        dev = _spice_dev(comp.ref)
        cat = comp.category
        if cat in ("resistor", "shunt_resistor") and len(comp.pins) >= 2:
            n1, n2 = _spice_node(comp.pins[0].net), _spice_node(comp.pins[1].net)
            if n1 != n2 and comp.resistance_ohm and comp.resistance_ohm > 0:
                lines.append(f"R_{dev} {n1} {n2} {comp.resistance_ohm:.6g}")
                active_nodes.update((n1, n2))
        elif cat == "capacitor" and len(comp.pins) >= 2:
            n1, n2 = _spice_node(comp.pins[0].net), _spice_node(comp.pins[1].net)
            if n1 != n2:
                c_val = comp.capacitance_f if (comp.capacitance_f and comp.capacitance_f > 0) else 100e-9
                lines.append(f"C_{dev} {n1} {n2} {c_val:.6g}")
                active_nodes.update((n1, n2))
        elif cat == "inductor" and len(comp.pins) >= 2:
            n1, n2 = _spice_node(comp.pins[0].net), _spice_node(comp.pins[1].net)
            if n1 != n2:
                l_val = comp.inductance_h if (comp.inductance_h and comp.inductance_h > 0) else 10e-6
                lines.append(f"L_{dev} {n1} {n2} {l_val:.6g}")
                active_nodes.update((n1, n2))
        elif cat == "fuse" and len(comp.pins) >= 2:
            n1, n2 = _spice_node(comp.pins[0].net), _spice_node(comp.pins[1].net)
            if n1 != n2:
                lines.append(f"R_FUSE_{dev} {n1} {n2} 0.005")
                active_nodes.update((n1, n2))
        elif cat in ("diode", "schottky_diode", "led") and len(comp.pins) >= 2:
            k_net = comp.net_for_role("cathode") or comp.pins[0].net
            a_net = comp.net_for_role("anode") or comp.pins[1].net
            na, nk = _spice_node(a_net), _spice_node(k_net)
            if na != nk:
                mdl = "D_LED" if cat == "led" else ("D_SCHOTTKY" if cat == "schottky_diode" else "D_GEN")
                lines.append(f"D_{dev} {na} {nk} {mdl}")
                active_nodes.update((na, nk))

    # 4. Rail DC load current sinks (avoid duplicating load across both ends of a shunt)
    loadable_rails = driven_rails | {_spice_node(n) for n in shunt_fed_rails}
    upstream_shunt_nodes = {_spice_node(n) for n in input_rails if shunt_fed_rails}
    for rnet, v_nom in sorted(board.rail_voltages.items()):
        snode = _spice_node(rnet)
        if snode == "0" or snode not in loadable_rails or snode in upstream_shunt_nodes or v_nom <= 0.1:
            continue
        i_load = simulated_net_current_a(rnet, board, cfg)
        if i_load > 1e-4:
            r_load = max(0.05, v_nom / i_load)
            lines.append(f"R_LOAD_{snode} {snode} 0 {r_load:.4f}")

    # 5. Weak bleed resistors on every non-ground node
    for node in sorted(active_nodes):
        if node != "0":
            lines.append(f"R_BLEED_{node} {node} 0 1G")

    lines.extend([
        "",
        ".control",
        "op",
        "print all",
        "quit",
        ".endc",
        ".end",
        "",
    ])
    return "\n".join(lines)


def _export_schematic_spice(source: Path, destination: Path) -> None:
    cli = shutil.which("kicad-cli")
    if not cli:
        raise RuntimeError("kicad-cli is required to export a schematic to SPICE.")
    try:
        result = subprocess.run(
            [cli, "sch", "export", "netlist", "--format", "spice", "--output", str(destination), str(source)],
            capture_output=True,
            text=True,
            check=False,
            timeout=60,
        )
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError("KiCad SPICE export timed out after 60 seconds.") from exc
    if result.returncode or not destination.is_file():
        message = result.stderr.strip() or result.stdout.strip() or "KiCad CLI returned an error."
        raise RuntimeError(f"KiCad SPICE export failed: {message}")


def _add_operating_point_if_missing(netlist: str) -> str:
    has_control = re.search(r"^\s*\.control\b", netlist, re.IGNORECASE | re.MULTILINE)
    if has_control or _ANALYSIS_RE.search(netlist):
        return netlist
    control = "\n.control\nop\nprint all\nquit\n.endc\n"
    end_match = re.search(r"^\s*\.end\s*$", netlist, re.IGNORECASE | re.MULTILINE)
    if end_match:
        return netlist[:end_match.start()] + control + netlist[end_match.start():]
    return netlist.rstrip() + control + ".end\n"


def _execute_ngspice_text(
    netlist_text: str,
    source_label: str,
    timeout_s: int = 90,
    is_auto_synthesized: bool = False,
) -> SpiceResult:
    executable = shutil.which("ngspice")
    if not executable:
        raise RuntimeError("ngspice was not found. Install ngspice and try again.")

    with tempfile.TemporaryDirectory(prefix="kify-spice-") as temp_dir:
        work = Path(temp_dir)
        netlist = work / "simulation.cir"
        prepared = _add_operating_point_if_missing(netlist_text)
        netlist.write_text(prepared, encoding="utf-8")
        log_path = work / "ngspice.log"
        try:
            proc = subprocess.run(
                [executable, "-b", "-n", "-o", str(log_path), str(netlist)],
                cwd=work,
                capture_output=True,
                text=True,
                check=False,
                timeout=timeout_s,
            )
        except subprocess.TimeoutExpired as exc:
            raise RuntimeError(f"ngspice did not finish within {timeout_s} seconds.") from exc

        log = log_path.read_text(encoding="utf-8", errors="replace") if log_path.is_file() else ""
        output = "\n".join(part for part in (proc.stdout.strip(), proc.stderr.strip(), log.strip()) if part)
        if proc.returncode:
            raise RuntimeError(f"ngspice failed with exit code {proc.returncode}.\n{output}")
        if re.search(r"^\s*Error:", output, re.IGNORECASE | re.MULTILINE):
            raise RuntimeError(f"ngspice reported a simulation error.\n{output}")

        node_voltages: Dict[str, float] = {
            name.lower(): float(value) for name, value in _NODE_VOLTAGE_RE.findall(output)
        }
        device_currents: Dict[str, float] = {
            name.lower(): float(value) for name, value in _DEVICE_CURRENT_RE.findall(output)
        }
        for name, value in _PRINT_VALUE_RE.findall(output):
            normalized = name.lower()
            if normalized.endswith("#branch"):
                device_currents[normalized.removesuffix("#branch")] = float(value)
            else:
                node_voltages.setdefault(normalized, float(value))
        return SpiceResult(
            source=source_label,
            simulator=executable,
            output=output or "ngspice completed without textual output.",
            node_voltages_v=node_voltages,
            device_currents_a=device_currents,
            generated_netlist=prepared,
            is_auto_synthesized=is_auto_synthesized,
        )


def run_automatic_board_spice(board: BoardModel, cfg: KifyConfig, timeout_s: int = 30) -> SpiceResult | None:
    """Automatically synthesizes and runs an operating-point SPICE simulation when ngspice is installed."""
    if not shutil.which("ngspice") or not board.components:
        return None
    netlist = build_behavioral_spice_netlist(board, cfg)
    try:
        return _execute_ngspice_text(
            netlist,
            source_label=f"Auto-synthesized behavioral netlist ({Path(board.file_path).name or 'board'})",
            timeout_s=timeout_s,
            is_auto_synthesized=True,
        )
    except RuntimeError:
        return None


def run_ngspice_simulation(source: Path, timeout_s: int = 90) -> SpiceResult:
    source = source.resolve()
    if not source.is_file():
        raise FileNotFoundError(f"SPICE input does not exist: {source}")
    accepted = {".kicad_sch", ".cir", ".sp", ".spice"}
    if source.suffix.lower() not in accepted:
        raise ValueError(f"Unsupported SPICE input {source.suffix!r}; use a schematic, .cir, .sp, or .spice file.")

    with tempfile.TemporaryDirectory(prefix="kify-spice-export-") as temp_dir:
        if source.suffix.lower() == ".kicad_sch":
            exported = Path(temp_dir) / "exported.cir"
            _export_schematic_spice(source, exported)
            raw_text = _sanitize_kicad_spice_netlist(exported.read_text(encoding="utf-8"))
        else:
            raw_text = source.read_text(encoding="utf-8")

    return _execute_ngspice_text(raw_text, source_label=str(source), timeout_s=timeout_s)