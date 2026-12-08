from dataclasses import dataclass
from pathlib import Path
import re
import shutil
import subprocess
import tempfile


@dataclass(frozen=True)
class SpiceResult:
    source: str
    simulator: str
    output: str
    node_voltages_v: dict[str, float]
    device_currents_a: dict[str, float]


_ANALYSIS_RE = re.compile(r"^\s*\.(?:op|tran|ac|dc)\b", re.IGNORECASE | re.MULTILINE)
_NODE_VOLTAGE_RE = re.compile(r"^v\(([^)]+)\)\s*=\s*([-+0-9.eE]+)", re.IGNORECASE | re.MULTILINE)
_DEVICE_CURRENT_RE = re.compile(r"^i\(([^)]+)\)\s*=\s*([-+0-9.eE]+)", re.IGNORECASE | re.MULTILINE)
_PRINT_VALUE_RE = re.compile(r"^\s*([A-Za-z0-9_.$+#-]+)\s*=\s*([-+0-9.eE]+)\s*$", re.MULTILINE)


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


def run_ngspice_simulation(source: Path, timeout_s: int = 90) -> SpiceResult:
    source = source.resolve()
    if not source.is_file():
        raise FileNotFoundError(f"SPICE input does not exist: {source}")
    accepted = {".kicad_sch", ".cir", ".sp", ".spice"}
    if source.suffix.lower() not in accepted:
        raise ValueError(f"Unsupported SPICE input {source.suffix!r}; use a schematic, .cir, .sp, or .spice file.")
    executable = shutil.which("ngspice")
    if not executable:
        raise RuntimeError("ngspice was not found. Install ngspice and try again.")

    with tempfile.TemporaryDirectory(prefix="kify-spice-") as temp_dir:
        work = Path(temp_dir)
        netlist = work / "simulation.cir"
        if source.suffix.lower() == ".kicad_sch":
            _export_schematic_spice(source, netlist)
        else:
            netlist.write_text(source.read_text(encoding="utf-8"), encoding="utf-8")
        text = _add_operating_point_if_missing(netlist.read_text(encoding="utf-8"))
        netlist.write_text(text, encoding="utf-8")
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

        node_voltages = {
            name: float(value) for name, value in _NODE_VOLTAGE_RE.findall(output)
        }
        device_currents = {
            name: float(value) for name, value in _DEVICE_CURRENT_RE.findall(output)
        }
        for name, value in _PRINT_VALUE_RE.findall(output):
            normalized = name.lower()
            if normalized.endswith("#branch"):
                device_currents[normalized.removesuffix("#branch")] = float(value)
            else:
                node_voltages.setdefault(normalized, float(value))
        return SpiceResult(
            source=str(source),
            simulator=executable,
            output=output or "ngspice completed without textual output.",
            node_voltages_v=node_voltages,
            device_currents_a=device_currents,
        )
