from __future__ import annotations

import copy
import json
import unittest
from pathlib import Path

from collector.config_loader import RegistryError, validate_collector_registry


ROOT = Path(__file__).resolve().parents[1]


class CollectorConcurrencyConfigTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.config = json.loads((ROOT / "config" / "collector.json").read_text(encoding="utf-8"))

    def test_production_registry_accepts_256_workers_and_200_endpoint_requests(self) -> None:
        cfg = copy.deepcopy(self.config)
        self.assertEqual(cfg["parallel"]["max_workers"], 256)
        self.assertEqual(cfg["parallel"]["max_per_endpoint"], 200)
        self.assertEqual(cfg["endpoints"]["main"]["max_concurrent_requests"], 200)
        self.assertIs(validate_collector_registry(cfg), cfg)

    def test_worker_pool_cannot_exceed_hard_runtime_ceiling(self) -> None:
        cfg = copy.deepcopy(self.config)
        cfg["parallel"]["max_workers"] = 257
        with self.assertRaisesRegex(RegistryError, "max_workers must be between 1 and 256"):
            validate_collector_registry(cfg)

    def test_endpoint_limit_cannot_exceed_worker_pool(self) -> None:
        cfg = copy.deepcopy(self.config)
        cfg["parallel"]["max_workers"] = 128
        cfg["parallel"]["max_per_endpoint"] = 128
        cfg["endpoints"]["main"]["max_concurrent_requests"] = 129
        with self.assertRaisesRegex(RegistryError, "cannot exceed parallel.max_workers"):
            validate_collector_registry(cfg)

    def test_per_endpoint_parallelism_cannot_exceed_global_workers(self) -> None:
        cfg = copy.deepcopy(self.config)
        cfg["parallel"]["max_workers"] = 128
        cfg["parallel"]["max_per_endpoint"] = 129
        with self.assertRaisesRegex(RegistryError, "max_per_endpoint cannot exceed"):
            validate_collector_registry(cfg)


if __name__ == "__main__":
    unittest.main()
