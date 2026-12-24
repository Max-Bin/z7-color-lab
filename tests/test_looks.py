import tempfile
import unittest
from pathlib import Path

import numpy as np
from PIL import Image

from test_core import synthetic_flexible_np3
from z7colorlab import looks
from z7colorlab.chart import _COUNTS, _SYMBOLS, chart_colors, encode_raw
from z7colorlab.models import FlexibleProfile
from z7colorlab.picture_control import parse_picture_control


def decode_raw(data, height, width):
    """Bit-by-bit decoder written from the format, not from the encoder."""
    table, code, position = {}, 0, 0
    for length, count in enumerate(_COUNTS, 1):
        for _ in range(count):
            table[length, code] = _SYMBOLS[position]
            code, position = code + 1, position + 1
        code <<= 1
    bits = iter(np.unpackbits(np.frombuffer(data, np.uint8)).tolist())
    result, above = np.zeros((height, width), int), [[2048, 2048], [2048, 2048]]
    for row in range(height):
        for column in range(width):
            length = code = 0
            while (length, code) not in table:
                length, code = length + 1, code << 1 | next(bits)
            size = table[length, code]
            value = int("".join(str(next(bits)) for _ in range(size)) or "0", 2)
            if size and value < 1 << size - 1:
                value -= (1 << size) - 1
            if column < 2:
                above[row & 1][column] += value
                result[row, column] = above[row & 1][column]
            else:
                result[row, column] = result[row, column - 2] + value
    return result


class ChartTests(unittest.TestCase):
    def test_raw_encoding_round_trips(self):
        mosaic = np.random.default_rng(1).integers(0, 16384, (12, 40)).astype(np.uint16)
        mosaic[4:8] = 1008
        np.testing.assert_array_equal(decode_raw(encode_raw(mosaic), 12, 40), mosaic)

    def test_colors_cover_the_cube_and_favour_muted_ones(self):
        colors = chart_colors(11094)
        self.assertTrue(((colors >= 0) & (colors <= 1)).all())
        self.assertGreater((np.histogramdd(colors, 6, [(0, 1)] * 3)[0] > 0).mean(), 0.95)
        self.assertGreater((np.ptp(colors, 1) < 0.3).mean(), 0.4)


class LookTests(unittest.TestCase):
    def test_neutral_recipe_is_valid(self):
        profile = parse_picture_control(looks.NEUTRAL)
        self.assertIsInstance(profile, FlexibleProfile)
        self.assertEqual((profile.flexible_saturation, profile.highlights), (0, 0))

    def test_detail_is_removed_and_colour_kept(self):
        original = synthetic_flexible_np3()
        before, after = parse_picture_control(original), parse_picture_control(looks.without_detail(original))
        self.assertEqual(after.parameters["clarity"].value, 0)
        self.assertEqual((after.blender, after.grading, after.highlights), (before.blender, before.grading, before.highlights))

    def test_table_reproduces_a_known_look(self):
        with tempfile.TemporaryDirectory() as folder:
            tables = looks.LookTables(Path(folder), None, None)
            colors = np.random.default_rng(2).random((30000, 3)).astype(np.float32)
            entries, weights = looks._corners(colors)
            tables._fit = (np.arange(30000), colors, entries, weights, looks._solver(entries, weights).astype(np.float32))
            def look(c):
                return np.stack([c[..., 0] ** 1.3, c[..., 1] * 0.7 + 0.1, c[..., 2] * 0.5 + c[..., 0] * 0.3], -1)
            image = np.zeros((102, 302, 3), np.float32)
            image[1:-1, 1:-1] = look(colors).reshape(100, 300, 3)
            tables._render = lambda np3, priority: image
            np3 = synthetic_flexible_np3()
            tables.build(np3)
            self.assertTrue(tables.has(np3))
            photo = np.random.default_rng(3).integers(0, 256, (50, 60, 3), np.uint8)
            result = np.asarray(tables.apply(Image.fromarray(photo), np3), float)
            self.assertLess(np.abs(result - look(photo / 255) * 255).max(), 3)

    def test_shipped_tables_are_used_until_better_ones_exist(self):
        with tempfile.TemporaryDirectory() as folder:
            starter, own = Path(folder, "starter"), Path(folder, "own")
            starter.mkdir()
            recipe, image = synthetic_flexible_np3(), Image.new("RGB", (4, 4), (100, 100, 100))
            tables = looks.LookTables(own, None, None, starter)
            self.assertFalse(tables.available(recipe))
            name = tables._path(recipe).name
            np.save(starter / name, np.full((looks.SIZE**3, 3), 0.1, np.float16))
            self.assertEqual((tables.available(recipe), tables.has(recipe)), (True, False))
            self.assertAlmostEqual(tables.apply(image, recipe).getpixel((0, 0))[0], 125, delta=2)
            np.save(own / name, np.full((looks.SIZE**3, 3), 0.2, np.float16))
            self.assertTrue(tables.has(recipe))
            self.assertAlmostEqual(tables.apply(image, recipe).getpixel((0, 0))[0], 151, delta=2)


if __name__ == "__main__":
    unittest.main()
