from copy import deepcopy
from dataclasses import dataclass
import json
from pathlib import Path
from typing import Dict, List

from .config import KifyConfig
from .datasheet_db import DatasheetDB
from .models import BoardModel
from .simulation import SimulationCache, run_board_simulation

PROFILE_CONFIG_FIELDS = (
    "substrate",
    "custom_er",
    "custom_k_th",
    "sim_vin_v",
    "sim_iload_a",
    "sim_duration_min",
    "ambient_temp_c",
    "copper_spreading_factor",
    "thermal_grid_res",
    "rail_currents_a",
    "net_classes",
    "cap_derating_pass",
    "cap_derating_warn",
    "fb_tolerance_pass_pct",
    "fb_tolerance_warn_pct",
    "decoupling_default_max_mm",
    "i2c_pullup_min_ohm",
    "i2c_pullup_max_ohm",
    "i2c_bus_capacitance_pf",
    "i2c_max_rise_time_ns",
    "can_max_length_skew_mm",
    "ampacity_delta_t_c",
    "min_signal_ampacity_a",
    "thermal_warn_c",
    "thermal_fail_c",
    "legend_thermal_mode",
    "legend_thermal_min_c",
    "legend_thermal_max_c",
    "legend_current_mode",
    "legend_current_min_a_mm2",
    "legend_current_max_a_mm2",
    "legend_impedance_mode",
    "legend_impedance_min_ohm",
    "legend_impedance_max_ohm",
    "legend_impedance_tol_pct",
    "legend_flow_min_a",
    "formula_z0_microstrip",
    "formula_ipc_ampacity",
    "formula_fb_vout",
)


@dataclass(frozen=True)
class ProfileComparison:
    name: str
    vin_v: float
    load_a: float
    duration_min: float
    max_temp_c: float
    hotspot_component: str
    fail_count: int
    warn_count: int
    first_stress_event: str


class SimulationProfileStore:
    def __init__(self, path: Path):
        self.path = path

    def _read_profiles(self) -> Dict[str, Dict[str, object]]:
        if not self.path.exists():
            return {}
        payload = json.loads(self.path.read_text(encoding="utf-8"))
        profiles = payload.get("profiles") if isinstance(payload, dict) else None
        if not isinstance(profiles, dict):
            raise ValueError(f"Invalid simulation profile file: {self.path}")
        return profiles

    def names(self) -> List[str]:
        return sorted(self._read_profiles())

    def save(self, name: str, cfg: KifyConfig) -> None:
        clean_name = name.strip()
        if not clean_name:
            raise ValueError("A simulation profile name is required.")
        profiles = self._read_profiles()
        settings = {key: getattr(cfg, key) for key in PROFILE_CONFIG_FIELDS}
        profiles[clean_name] = {"settings": settings}
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(
            json.dumps({"profiles": profiles}, indent=2), encoding="utf-8"
        )

    def delete(self, name: str) -> bool:
        clean_name = name.strip()
        if not clean_name:
            return False
        profiles = self._read_profiles()
        if clean_name not in profiles:
            return False
        del profiles[clean_name]
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(
            json.dumps({"profiles": profiles}, indent=2), encoding="utf-8"
        )
        return True

    def ensure_reference_snapshots(self, cfg: KifyConfig) -> List[str]:
        existing = set(self.names())
        reference_profiles = (
            ("Room temperature — 25 °C", 25.0),
            ("Outdoor average — 10 °C reference", 10.0),
        )
        created = []
        for name, ambient_temp_c in reference_profiles:
            if name in existing:
                continue
            profile_cfg = deepcopy(cfg)
            profile_cfg.ambient_temp_c = ambient_temp_c
            self.save(name, profile_cfg)
            created.append(name)
        return created

    def apply(self, name: str, cfg: KifyConfig) -> None:
        profiles = self._read_profiles()
        profile = profiles.get(name)
        if not isinstance(profile, dict):
            raise KeyError(f"Simulation profile not found or invalid: {name}")
        settings = profile.get("settings")
        if not isinstance(settings, dict):
            raise KeyError(f"Simulation profile not found or invalid: {name}")
        updates = {}
        for key in PROFILE_CONFIG_FIELDS:
            if key in settings:
                updates[key] = settings[key]
        cfg.update_from_dict(updates)


def compare_profiles(
    board: BoardModel,
    db: DatasheetDB,
    cfg: KifyConfig,
    store: SimulationProfileStore,
    names: List[str],
    cache: SimulationCache | None = None,
) -> List[ProfileComparison]:
    comparisons = []
    for name in names:
        profile_cfg = deepcopy(cfg)
        store.apply(name, profile_cfg)
        key = cache.key_for(board, profile_cfg) if cache else ""
        snapshot = cache.get(key) if cache else None
        if snapshot is None:
            snapshot = run_board_simulation(deepcopy(board), db, profile_cfg)
            if cache:
                cache.put(key, snapshot)
        checks, events = snapshot.results, snapshot.stress_events
        thermal = snapshot.board.thermal
        hotspot = "Board"
        if thermal and thermal.comp_temps:
            temperatures = thermal.comp_temps
            hotspot = max(temperatures, key=temperatures.__getitem__)
        comparisons.append(ProfileComparison(
            name=name,
            vin_v=profile_cfg.sim_vin_v,
            load_a=profile_cfg.sim_iload_a,
            duration_min=profile_cfg.sim_duration_min,
            max_temp_c=thermal.max_temp_c if thermal else profile_cfg.ambient_temp_c,
            hotspot_component=hotspot,
            fail_count=sum(result.severity == "FAIL" for result in checks),
            warn_count=sum(result.severity == "WARN" for result in checks),
            first_stress_event=events[0].reason if events else "None",
        ))
    return comparisons