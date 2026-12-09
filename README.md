# KiFy

**PCB analysis and simulation companion for KiCad**

KiFy is a local desktop application for exploring KiCad PCB layouts and reviewing estimated electrical, thermal, and signal-integrity risks. It reads `.kicad_pcb` files directly and brings board views, engineering checks, simulation controls, and reports together in a KiCad-inspired workspace.

> KiFy is an independent community project; it is not affiliated with or endorsed by the KiCad project.

## Features

- **Board inspection** — interactive 2D and 3D views, layer visibility, net highlighting, component details, bottom-side heatmap mirroring, zone rendering, and mode-aware numeric legends for impedance, current density, temperature, and verification state.
- **Electrical and thermal estimates** — trace impedance and ampacity, copper resistance, power-rail currents, copper-zone heating, and transient board temperatures from 1 minute to 10 hours.
- **Component thermal limits** — enter or load effective thermal resistance, maximum junction temperature, and estimate uncertainty; see junction-limit checks alongside board temperatures.
- **Verification checks** — capacitor derating, feedback dividers, decoupling distance, I²C pull-ups and rise time, UART connector directions, CAN termination and route-length skew, trace ampacity, and component temperature limits.
- **Signal and stress screening** — inspect assigned I²C, UART, CAN, PWM, USB, and watchdog nets; estimate likely voltage, current, and thermal stress events.
- **KiCad schematic connectivity** — import a schematic or XML netlist to compare schematic pins against PCB pads and review power-net assignments.
- **ngspice integration** — run operating-point analysis for exported KiCad schematic netlists or existing SPICE files, then inspect node voltages and device currents.
- **Simulation profiles** — save named operating conditions beside a board, reload them, and compare thermal peaks and verification results without changing the active board state. Room-temperature (25 °C) and outdoor-reference (10 °C) snapshots are created and preloaded in the background when a board opens.
- **Project data and reports** — preserve component overrides in `KiFy.json`; export verification results as Markdown or CSV, or a full PDF board report with checks, component and route summaries, thermal plot, board view, and a transparent heuristic score.

## Requirements

- Python 3.10 or newer
- KiCad PCB files (`.kicad_pcb`)
- PySide6 and PyYAML (installed from `requirements.txt`)

Optional external tools:

- **KiCad command-line interface (`kicad-cli`)** to export schematic netlists and SPICE netlists from `.kicad_sch` files.
- **ngspice** to run circuit simulations. KiFy can also open an existing `.cir`, `.sp`, or `.spice` netlist.

KiCad and ngspice are not required to inspect a PCB or run the built-in estimates. The application asks for confirmation before running a SPICE netlist; only run files you trust.

## Installation

Clone the repository and create an isolated Python environment:

```bash
git clone https://github.com/0x000f1/KiFy.git
cd KiFy
python -m venv .venv
```

Activate the environment:

```bash
# Linux / macOS
source .venv/bin/activate

# Windows PowerShell
.venv\Scripts\Activate.ps1
```

Install dependencies and launch:

```bash
python -m pip install -r requirements.txt
python main.py
```

## Getting started

1. Launch KiFy and open a `.kicad_pcb` file with **Open PCB** or `Ctrl+O`.
2. Enter voltage, current, runtime, and ambient temperature in **Simulation, Plots & Proofs**. Editing values does not start work; click **Run Simulation (OK)** when the operating point is ready. Quick buttons apply the room and outdoor-reference snapshots.
3. Use the layer and net panels to focus the board view. Hover over or select a component to inspect its estimated temperature, power, ratings, and pins.
4. Run **Run Sim & Checks** to refresh the thermal model and verification report.
5. To compare operating cases, open **Simulation Profiles**, save each condition with a distinct name, select two or more profiles, and choose **Compare Selected**.
6. To audit schematic connectivity, import a `.kicad_sch` file or an exported KiCad XML netlist in **Schematic Netlist**.
7. To run circuit simulation, open **ngspice** and select a schematic or SPICE netlist. Schematic export requires `kicad-cli`; simulation requires ngspice.
8. Export a detailed PDF board report, or choose Markdown/CSV from the **Export** menu.
9. In the thermal plot, toggle the series list to choose which component and board-maximum curves are visible; each entry shows the estimated temperature at the active operating current.

### Datasheet overrides

KiFy loads optional `*.yaml` component specifications from the `datasheets/` directory. A specification can supply parameters that are not reliably available from the PCB, for example:

```yaml
part: Example regulator
match_regex: "EXAMPLE-123"
category: buck_regulator
power_dissipation_w: 0.4
thermal_resistance_c_per_w: 42.0
max_junction_temp_c: 150.0
thermal_uncertainty_pct: 15.0
```

Thermal values can also be edited in the component inspector. An effective thermal resistance is required before KiFy can estimate junction temperature; missing values are not silently replaced with a datasheet claim.

## Project files

- `KiFy.json` — project-sidecar settings, component overrides, and last-run summary.
- `<board-name>.kify-profiles.json` — named simulation profiles stored alongside the PCB.
- `kify_settings.json` — application-level settings.

These are local JSON files. Keep them with the relevant board when sharing a project configuration.

## Development and tests

Run the unit tests from the repository root:

```bash
python -m unittest discover -s tests -v
```

Check Python syntax:

```bash
python -m compileall -q kify tests
```

The test suite includes parser, verification, profile, and ngspice-backed cases. The SPICE integration test is skipped when ngspice is unavailable.

## Engineering scope and limitations

KiFy is an **analysis aid**, not a sign-off tool. Board temperature, component heating, current distribution, signal-integrity checks, route-length skew, and failure ordering are estimates based on PCB geometry, configured conditions, and available component data. Results depend on the quality of the imported layout, net classes, stackup, loads, and datasheet parameters.

Repeated runs with identical board inputs and settings can reuse an in-memory simulation result. The cache is session-local; the named reference conditions are saved beside the PCB, so they can be recalculated and preloaded when the board is opened again. The outdoor value is a configurable reference scenario, not location-specific weather data.

The report score is a heuristic starting at 100, with capped deductions for failed checks, warnings, estimated stress events, and temperature above the configured warning limit. It is not a certification or engineering sign-off.

The built-in protocol checks are static topology and rule heuristics: they do not transmit packets or verify electrical reception on hardware. The thermal solver is not a calibrated CFD or package-level thermal model. ngspice results depend on the supplied models and netlist and are not automatically fed into the PCB thermal model. Always confirm critical designs with component datasheets, a qualified circuit/thermal workflow, and appropriate laboratory testing.

## Contributing

Bug reports and focused improvements are welcome. When reporting an issue, include the KiCad version, operating system, relevant application output, and a minimal project or reproduction where possible. Do not include confidential designs or credentials in public reports.
