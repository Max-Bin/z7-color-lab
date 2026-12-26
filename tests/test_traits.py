import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

import numpy as np

from z7colorlab.looks import SIZE, table_name
from z7colorlab.traits import Traits, save_signatures, signature, words

GRID = np.stack(np.meshgrid(*[np.linspace(0, 1, SIZE)] * 3, indexing="ij"), -1).reshape(-1, 3)
GREY = GRID.mean(1, keepdims=True)


def described(result):
    return words(signature(np.clip(result, 0, 1) - GRID))


class TraitTests(unittest.TestCase):
    def test_words_follow_the_colors(self):
        self.assertIn("mono", described(np.repeat(GREY, 3, 1)))
        self.assertIn("mono", described(GREY * [1.1, 1.0, 0.8]))  # sepia
        self.assertTrue({"warm"} <= set(described(GRID * [1.1, 1, 0.85])) and "mono" not in described(GRID * [1.1, 1, 0.85]))
        self.assertIn("cool", described(GRID * [0.9, 1, 1.1]))
        self.assertIn("vivid", described(GREY + 1.8 * (GRID - GREY)))
        self.assertIn("muted", described(GREY + 0.4 * (GRID - GREY)))
        self.assertIn("strong", described(0.5 + 1.5 * (GRID - 0.5)))
        self.assertTrue({"soft", "faded"} <= set(described(0.25 + 0.5 * GRID)))

    def test_shipped_signatures_spare_the_tables(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "signatures.npz"
            filters = [SimpleNamespace(id=name, data=name.encode()) for name in ("plain", "nearly", "far", "unknown")]
            tables = [0 * GRID, 0.02 - 0.02 * GRID, np.repeat(GREY, 3, 1) - GRID]
            save_signatures(path, {table_name(item.data): table for item, table in zip(filters, tables)})
            traits = Traits(SimpleNamespace(table=lambda np3: None), path)
            self.assertEqual(traits.similar(filters, "plain"), ["plain", "nearly", "far"])
            self.assertEqual(set(traits.describe(filters)), {"plain", "nearly", "far"})
            with self.assertRaisesRegex(ValueError, "not been measured"):
                traits.similar(filters, "unknown")


if __name__ == "__main__":
    unittest.main()
