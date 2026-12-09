from copy import deepcopy
from dataclasses import asdict, dataclass
import hashlib
import json
from collections import OrderedDict
from threading import RLock
from typing import List

from .config import KifyConfig
from .datasheet_db import DatasheetDB
from .engine import VerificationEngine
from .models import BoardModel, CheckResult
from .physics import run_physics_simulation
from .signal_sim import StressEvent, analyze_stress_failures
from .spice import run_automatic_board_spice


@dataclass
class SimulationSnapshot:
    board: BoardModel
    results: List[CheckResult]
    stress_events: List[StressEvent]


def run_board_simulation(
    board: BoardModel,
    db: DatasheetDB,
    cfg: KifyConfig,
) -> SimulationSnapshot:
    run_physics_simulation(board, cfg)
    board.spice_result = run_automatic_board_spice(board, cfg)
    stress_events = analyze_stress_failures(board, db, cfg)
    results = VerificationEngine(board, db, cfg).run_all()
    return SimulationSnapshot(board, results, stress_events)


class SimulationCache:
    def __init__(self, capacity: int = 6):
        self.capacity = max(1, capacity)
        self._items: OrderedDict[str, SimulationSnapshot] = OrderedDict()
        self._lock = RLock()

    @staticmethod
    def key_for(board: BoardModel, cfg: KifyConfig) -> str:
        normalized_rails = {
            net: (
                0.0 if "V_IN_MAIN" in net or "V_PROTECTED" in net
                else voltage
            )
            for net, voltage in board.rail_voltages.items()
        }
        board_inputs = {
            "file_path": board.file_path,
            "title": board.title,
            "copper_layers": board.copper_layers,
            "stackup": [asdict(layer) for layer in board.stackup],
            "copper_thickness_mm": board.copper_thickness_mm,
            "outline": asdict(board.outline),
            "components": {
                ref: asdict(component) for ref, component in sorted(board.components.items())
            },
            "tracks": [
                {
                    "net": track.net,
                    "layer": track.layer,
                    "width_mm": track.width_mm,
                    "start": track.start,
                    "end": track.end,
                    "length_mm": track.length_mm,
                }
                for track in board.tracks
            ],
            "vias": [asdict(via) for via in board.vias],
            "zones": [asdict(zone) for zone in board.zones],
            "keepouts": [asdict(ko) for ko in board.keepouts],
            "power_nets": sorted(board.power_nets),
            "rail_voltages": normalized_rails,
            "schematic_netlist_source": board.schematic_netlist_source,
            "schematic_net_by_pin": board.schematic_net_by_pin,
            "schematic_net_pintypes": board.schematic_net_pintypes,
            "project_design_rules": board.project_design_rules,
            "project_netclass_assignments": board.project_netclass_assignments,
        }
        payload = json.dumps(
            {"board": board_inputs, "config": cfg.to_dict()},
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
        return hashlib.sha256(payload).hexdigest()

    def get(self, key: str) -> SimulationSnapshot | None:
        with self._lock:
            snapshot = self._items.get(key)
            if snapshot is None:
                return None
            self._items.move_to_end(key)
            return deepcopy(snapshot)

    def contains(self, key: str) -> bool:
        with self._lock:
            return key in self._items

    def put(self, key: str, snapshot: SimulationSnapshot) -> None:
        with self._lock:
            self._items[key] = deepcopy(snapshot)
            self._items.move_to_end(key)
            while len(self._items) > self.capacity:
                self._items.popitem(last=False)