import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from kify.config import KifyConfig
from kify.datasheet_db import DatasheetDB
from kify.models import BoardModel
from kify.profiles import SimulationProfileStore, compare_profiles


class SimulationProfileTests(unittest.TestCase):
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

            comparisons = compare_profiles(
                BoardModel(file_path=""),
                DatasheetDB(Path(temp_dir) / "datasheets"),
                live_cfg,
                store,
                ["Low load", "High load"],
            )

            self.assertEqual([item.vin_v for item in comparisons], [5.0, 12.0])
            self.assertEqual([item.load_a for item in comparisons], [1.0, 3.0])
            self.assertEqual([item.duration_min for item in comparisons], [60.0, 300.0])
            self.assertEqual(live_cfg.sim_vin_v, 24.0)


if __name__ == "__main__":
    unittest.main()
