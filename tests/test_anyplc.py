from pathlib import Path
from kify.config import KifyConfig
from kify.datasheet_db import DatasheetDB
from kify.engine import VerificationEngine
from kify.kicad_parser import parse_kicad_pcb
from kify.physics import run_physics_simulation


def run_smoke(pcb_path: Path):
    cfg = KifyConfig()
    db = DatasheetDB(Path(__file__).parent.parent / "datasheets")
    board = parse_kicad_pcb(pcb_path, db, cfg)
    run_physics_simulation(board, cfg)
    results = VerificationEngine(board, db, cfg).run_all()
    print(f"Layers: {board.copper_layers} | Tracks: {len(board.tracks)} | Vias: {len(board.vias)} | Zones: {len(board.zones)}")
    print(f"Outline: {board.outline.width:.1f}x{board.outline.height:.1f} mm")
    z0s = [t.impedance_ohm for t in board.tracks]
    print(f"Impedance Z0 range: {min(z0s):.1f} .. {max(z0s):.1f} Ohm")
    print(f"Thermal: min={board.thermal.min_temp_c:.1f}C, max={board.thermal.max_temp_c:.1f}C at {board.thermal.hotspot_xy}")
    for sev in ("PASS", "WARN", "FAIL"):
        print(f"  {sev}: {sum(1 for r in results if r.severity == sev)}")


if __name__ == "__main__":
    import sys
    run_smoke(Path(sys.argv[1]))
