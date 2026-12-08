# KiFy v0.2

**Local, Deterministic, KiCad-Style Multi-Layer Hardware Verifier, Impedance & Thermal Simulator (KiCad 8/9/10)**

KiFy parses `.kicad_pcb` files directly—auto-inferring component categories, voltage/current ratings, power dissipation, stackup dielectrics, and pin roles from KiCad metadata without requiring a manual datasheet for every component.

## Highlights
- **KiCad-Style Workspace:** Dark / Classic / High-Contrast themes, dockable Layer & Appearance Manager (per-layer visibility, Top/Bottom/All presets), Net Highlighter, and live cursor coordinates.
- **Zero-Redundancy Auto-Inference:** Parses `Value`, `Description`, `pinfunction`, and `pintype` directly from KiCad. YAML datasheets are only needed for hidden IC parameters (like `Vref` or `Vclamp`)—and anything can be overridden live in the GUI.
- **Full Multi-Layer Physics Engine:**
  - Analytical Microstrip / Stripline **Impedance ($Z_0$)** from actual PCB stackup (`prepreg`/`core` thickness & $\varepsilon_r$)
  - **IPC-2152 Ampacity** & track resistance ($m\Omega$)
  - **2D Finite-Difference Thermal Solver** (component dissipation + trace/zone $I^2R$ estimates + copper spreading, with 1 min–10 h runtime control)
  - Configurable operating point (1–100 V, 0.1–15 A) and per-rail current estimates
  - **Animated Current Flow** along classified power nets, copper pours & vias
- **Interactive 2D & 3D / Exploded Stackup Views:** Switch between Standard KiCad, Impedance ($Z_0$), Current Density, Thermal Heatmap, Animated Current Flow, and Verification Status—both in 2D and rotatable **3D / Exploded Layer View**.
- **Signal & Failure Analysis:** Net-class heuristics for I2C/UART/CAN and a voltage/current stress screening view.

The thermal, current-flow, signal-integrity and failure results are engineering estimates based on PCB geometry and entered operating conditions. Signal checks do not transmit packets to hardware, and stress ordering is not a substitute for circuit simulation, datasheet review or laboratory validation.

## Quick Start
```bash
git clone git@github.com:0x000f1/KiFy.git
cd KiFy
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
python main.py
```
