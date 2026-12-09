# KiFy

**Pre-Order PCB Verification, Multi-Layer Thermal & Signal Integrity Companion for KiCad**

[![Python 3.10+](https://img.shields.io/badge/Python-3.10%2B-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![PySide6](https://img.shields.io/badge/GUI-PySide6%20(Qt6)-41CD52?logo=qt&logoColor=white)](https://doc.qt.io/qtforpython-6/)
[![KiCad 6/7/8/9](https://img.shields.io/badge/KiCad-.kicad__pro%20%7C%20.kicad__pcb%20%7C%20.kicad__sch-314CB0?logo=kicad&logoColor=white)](https://www.kicad.org/)
[![ngspice](https://img.shields.io/badge/SPICE-ngspice%20Auto--Sim-D97706)](https://ngspice.sourceforge.io/)
[![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)](LICENSE)

KiFy is a local desktop engineering companion for KiCad projects (`.kicad_pro`, `.kicad_pcb`, `.kicad_sch`). It inspects your layout, schematic hierarchy, and project design rules to catch electrical, thermal, signal-integrity, and manufacturing risks **before you send your board to fabrication**.

> KiFy is an independent community tool and is not affiliated with or endorsed by the KiCad project.

---

## Key Capabilities

- **Complete KiCad Project Loading (`.kicad_pro`)**
  - Automatically loads the companion `.kicad_pcb`, recursive hierarchical `.kicad_sch` sheets (even without `kicad-cli`), board thickness, `design_settings.rules`, netclass assignments, and `${VAR}` text variables.
- **Pre-Order DRC, Safety & Manufacturing Checks**
  - **Copper Clearance (`SAF-CLR-01`):** Spatial-hashed edge-to-edge spacing check combining `.kicad_pro` rules with IPC-2221B voltage-dependent clearance.
  - **Board Edge Clearance (`PCB-DRC-04`):** Checks copper tracks and pads against `Edge.Cuts` using `min_copper_edge_clearance`.
  - **Keepout / Antenna Area Screening (`PCB-KO-01`):** Parses `(keepout ...)` polygons (e.g. RF/ESP32 antenna keepouts) and flags intruding copper tracks, vias, pours, or footprints.
  - **Floating Critical Pin Detection (`SCH-PIN-01`) & BOM Readiness (`BOM-01`):** Flags unconnected IC power/enable/feedback pins and missing component specs before ordering.
- **Power Integrity, Differential Pairs & Via Ampacity**
  - **Branched DC IR-Drop Solver (`PWR-IR-01`):** Solves nodal conductance across routed segments, vias, and copper zone pours to compute worst-case voltage drop on every power rail.
  - **Single-Ended & Differential Impedance (`BUS-DIFF-01`):** Calculates microstrip/stripline $Z_0$ and edge-coupled differential $Z_{\text{diff}}$ (USB `90 Ω`, CAN `120 Ω`) from actual routed track width and spacing.
  - **Trace & Via Ampacity (`PCB-AMP-01`, `PCB-VIA-01`):** IPC-2152/2221 ampacity for tracks and plated through-hole vias, plus thermal-via stitching enhancement.
- **2D / 3D Visualization & Simulation-Adaptive Legends**
  - Interactive 2D multi-layer viewer and 3D exploded stackup renderer with FLIR-style thermal heatmaps, animated current flow, and packet path tracing.
  - **Configurable & Auto-Scaling Legends:** Click any legend (`[Scale]`) or use **Legend Scale...** to switch between `auto` (maps the board's actual simulated min–max peak to full color), `limits`, or `manual` ranges.
  - **Interactive Thermal Sweep Plot:** Crosshair cursor readout comparing component and board peak temperatures across load currents, with series filtering and lab CSV measurement comparison (`MEAS-01`, `MEAS-02`).
- **Automatic Behavioral SPICE & `ngspice` Integration (`SPICE-01`)**
  - Automatically synthesizes a converging behavioral SPICE netlist from your board's voltage rails, buck converters, feedback dividers, shunts, passives, and load currents, runs `ngspice` in the background, and verifies simulated node voltages.
- **Simulation Profiles & Full PDF / Markdown / CSV Reports**
  - Save operating-point profiles (`.kify-profiles.json`), compare thermal peaks and failure counts side-by-side, and export a comprehensive PDF engineering report.

---

## Verification Rules Summary

| Rule ID | Category | Description |
| :--- | :--- | :--- |
| `PWR-FB-01` | Power | Buck regulator feedback divider $V_{\text{out}}$ accuracy vs. target rail |
| `PWR-IR-01` | Power | Branched DC nodal IR-drop across tracks, vias, and copper pours |
| `CAP-DER-01` | Reliability | Capacitor voltage rating derating margin on active rails |
| `PROT-TVS-01` | Protection | TVS clamping voltage vs. downstream IC absolute maximum rating |
| `PCB-DEC-01` | Layout | Decoupling capacitor distance to IC power pins |
| `BUS-I2C-01/02` | Signal | I²C pull-up resistance range and RC rise-time check |
| `BUS-UART-01` | Signal | UART connector TX/RX availability and short screening |
| `BUS-CAN-02` | Signal | CAN differential pair routed length skew |
| `BUS-DIFF-01` | Signal | Edge-coupled differential impedance $Z_{\text{diff}}$ (USB / CAN / RF) |
| `PCB-AMP-01` | Thermal/Current | Narrowest trace IPC ampacity per copper layer |
| `PCB-VIA-01` | Thermal/Current | Power via barrel current capacity |
| `SAF-CLR-01` | Safety/DRC | Copper-to-copper clearance vs. `.kicad_pro` & IPC-2221B |
| `PCB-DRC-01..04` | Manufacturing | Project min track width, via size/drill, netclass width, and edge clearance |
| `PCB-KO-01` | Manufacturing | Keepout / antenna area intrusion screening |
| `SCH-PIN-01` | Connectivity | Unconnected critical IC pins (`VIN`, `VCC`, `GND`, `FB`, `SW`, `BOOT`, `EN`) |
| `NET-001` | Connectivity | Hierarchical schematic vs. PCB pad connectivity synchronization |
| `SPICE-01` | Simulation | Automatic `ngspice` operating-point rail voltage cross-check |
| `THM-01 / THM-JCT-01` | Thermal | Peak board hotspot and IC junction temperature ($T_j$) limits |
| `MEAS-01 / MEAS-02` | Validation | Imported lab thermal/voltage measurement comparison |

---

## Installation

```bash
git clone [https://github.com/0x000f1/KiFy.git](https://github.com/0x000f1/KiFy.git)
cd KiFy
python -m venv .venv
source .venv/bin/activate        # Windows PowerShell: .venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
python main.py

```

Optional external tools:

* **KiCad CLI (`kicad-cli`)** — optional for XML/SPICE export (KiFy includes a built-in recursive S-expression `.kicad_sch` parser so hierarchical schematics work even without `kicad-cli`).
* **ngspice** — enables automatic operating-point circuit simulation (`SPICE-01` and the **ngspice** tab).

---

## Quick Workflow Before Ordering Your PCB

1. Click **Open Project / PCB** (`Ctrl+O`) and select your `.kicad_pro` file.
2. Review the top status badge (`PASS | WARN | FAIL | Tmax | Score`) and open **5. Verification Report**.
3. **Double-click any row** in the Verification Report or Components table to jump directly to the target component or net in the 2D PCB view.
4. Click **Legend Scale...** (or `[Scale]` on the legend) to tune thermal, current density, or impedance color ranges.
5. Check **8. ngspice** for automatic operating-point node voltages and branch currents, then export a sign-off summary via **Export → Export Board Summary (PDF)**.

---

## Running Tests

```bash
python -m unittest discover -s tests -v

```

---

## Engineering Scope

KiFy is a pre-layout/pre-order engineering screening aid, not a formal sign-off or certification replacement. Always verify critical safety clearances, thermal dissipation, and high-speed impedance with manufacturer datasheets and physical prototypes.