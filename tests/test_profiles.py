import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from kify.config import KifyConfig
from kify.datasheet_db import DatasheetDB
from kify.models import BoardModel
from kify.profiles import SimulationProfileStore, compare_profiles
from kify.simulation import SimulationCache, SimulationSnapshot


class SimulationProfileTests(unittest.TestCase):
    def test_reference_snapshots_are_created_once(self):
        with TemporaryDirectory() as temp_dir:
            store = SimulationProfileStore(Path(temp_dir) / "board.kify-profiles.json")
            cfg = KifyConfig(sim_vin_v=50.0, sim_iload_a=3.0, ambient_temp_c=22.0)

            created = store.ensure_reference_snapshots(cfg)
            self.assertEqual(len(created), 2)

            room = KifyConfig()
            outdoor = KifyConfig()
            store.apply("Room temperature — 25 °C", room)
            store.apply("Outdoor average — 10 °C reference", outdoor)
            self.assertEqual(room.ambient_temp_c, 25.0)
            self.assertEqual(outdoor.ambient_temp_c, 10.0)
            self.assertEqual(room.sim_vin_v, 50.0)
            self.assertEqual(room.sim_iload_a, 3.0)
            self.assertEqual(store.ensure_reference_snapshots(cfg), [])

    def test_simulation_cache_keys_include_inputs_and_ignore_derived_input_bus_voltage(self):
        board = BoardModel(file_path="board.kicad_pcb", rail_voltages={"+V_IN_MAIN": 24.0})
        cfg = KifyConfig()
        original_key = SimulationCache.key_for(board, cfg)

        board.rail_voltages["+V_IN_MAIN"] = 48.0
        self.assertEqual(SimulationCache.key_for(board, cfg), original_key)
        cfg.sim_vin_v = 50.0
        self.assertNotEqual(SimulationCache.key_for(board, cfg), original_key)

    def test_simulation_cache_returns_independent_snapshot_copies(self):
        board = BoardModel(file_path="board.kicad_pcb", title="Original")
        cache = SimulationCache(capacity=1)
        key = SimulationCache.key_for(board, KifyConfig())
        cache.put(key, SimulationSnapshot(board, [], []))

        cached = cache.get(key)
        self.assertIsNotNone(cached)
        assert cached is not None
        cached.board.title = "Mutated copy"

        next_read = cache.get(key)
        self.assertIsNotNone(next_read)
        assert next_read is not None
        self.assertEqual(next_read.board.title, "Original")

    def test_profiles_save_load_and_compare_without_changing_live_config(self):
        with TemporaryDirectory() as temp_dir:
            store = SimulationProfileStore(Path(temp_dir) / "board.kify-profiles.json")
            cfg = KifyConfig(sim_vin_v=5.0, sim_iload_a=1.0, sim_duration_min=60.0)
            store.save("Low load", cfg)
            cfg.sim_vin_v = 12.0
            cfg.sim_iload_a = 3.0
            cfg.sim_duration_min = 300.0
            store.save("High load", cfg)

            loaded_cfg = KifyConfig(sim_vin_v=24.0, sim_iload_a=5.0)
            store.apply("Low load", loaded_cfg)
            self.assertEqual(loaded_cfg.sim_vin_v, 5.0)
            self.assertEqual(loaded_cfg.sim_iload_a, 1.0)
            self.assertEqual(store.names(), ["High load", "Low load"])
            live_cfg = KifyConfig(sim_vin_v=24.0, sim_iload_a=5.0)

            comparison_board = BoardModel(file_path="")
            cache = SimulationCache()
            comparisons = compare_profiles(
                comparison_board,
                DatasheetDB(Path(temp_dir) / "datasheets"),
                live_cfg,
                store,
                ["Low load", "High load"],
                cache,
            )

            self.assertEqual([item.vin_v for item in comparisons], [5.0, 12.0])
            self.assertEqual([item.load_a for item in comparisons], [1.0, 3.0])
            self.assertEqual([item.duration_min for item in comparisons], [60.0, 300.0])
            self.assertEqual(live_cfg.sim_vin_v, 24.0)
            for name in ("Low load", "High load"):
                profile_cfg = KifyConfig()
                store.apply(name, profile_cfg)
                self.assertTrue(cache.contains(cache.key_for(comparison_board, profile_cfg)))


if __name__ == "__main__":
    unittest.main()
