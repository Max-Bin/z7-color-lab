import io
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

import numpy as np
from PIL import Image

from z7colorlab.align import align
from z7colorlab.develop import to_8bit
from z7colorlab.library import MATCHED, FilterLibrary
from z7colorlab.looks import NEUTRAL
from z7colorlab.match_desk import MatchDesk
from z7colorlab.matching import STANDARD, make_pair, match_pairs, read_picture
from z7colorlab.picture_control import _read_records, parse_picture_control
from z7colorlab.recipe import build_recipe, spline
from z7colorlab.response import Pixels, Settings, look_up, standard_colors
from z7colorlab.style import keep_skin, mixed



def scene(seed=0, width=1024, height=683):
    """A picture with soft shapes in many colours, so that it can be aligned and compared."""
    random = np.random.default_rng(seed)
    y, x = np.mgrid[0:height, 0:width]
    image = np.full((height, width, 3), 0.4) + (y / height)[..., None] * 0.3
    for _ in range(140):
        cx, cy, radius = random.uniform(0, width), random.uniform(0, height), random.uniform(15, 90)
        image[(x - cx) ** 2 + (y - cy) ** 2 < radius**2] = random.uniform(0.05, 0.95) + random.uniform(-0.25, 0.25, 3)
    return (np.clip(image, 0.01, 0.97) * 65535).astype(np.uint16)


def saved(image, kind="JPEG", **options):
    output = io.BytesIO()
    image.save(output, kind, **options)
    return output.getvalue()


class Engine:
    """Develops made-up photos, following the measured response to a recipe."""

    def __init__(self):
        self.calls = 0

    def __call__(self, photo, np3):
        self.calls += 1
        pixels = scene(int(photo.stem[-1]))
        if np3 == STANDARD:
            return pixels
        records = dict(_read_records(np3))
        curve = records.get(2)
        zones = np.frombuffer(records[0x2000][:12], np.uint8).reshape(3, 4).astype(int)
        settings = Settings(
            np.frombuffer(curve[9 : 9 + 2 * curve[8]], np.uint8).reshape(-1, 2).astype(float) if curve else Settings().curve,
            records[0x1E00][0] - 128, np.frombuffer(records[0x1F00][:24], np.uint8).reshape(8, 3).astype(float) - 128,
            np.stack([(zones[:, 0] & 15) * 256 + zones[:, 1], zones[:, 2] - 128, zones[:, 3] - 128], 1).astype(float),
        )
        axis = np.linspace(0, 1, 21)
        grid = np.stack(np.meshgrid(axis, axis, axis, indexing="ij"), -1).reshape(-1, 3)
        result = look_up(np.clip(Pixels(grid)(settings), 0, 1), pixels.reshape(-1, 3) / 65535)
        return (result * 65535).astype(np.uint16).reshape(pixels.shape)


def edited(pixels):
    """An edit made without any Picture Control: contrast, faded blacks, warmer, less colourful."""
    x = pixels / 65535
    x = np.clip(x + 0.25 * (x - 0.5) * x * (1 - x) * 4, 0, 1) * [1.04, 1, 0.93]
    grey = (x @ [0.299, 0.587, 0.114])[..., None]
    return Image.fromarray((np.clip(0.04 + 0.95 * (grey + 0.8 * (x - grey)), 0, 1) * 255).astype(np.uint8))


class RecipeTests(unittest.TestCase):
    def test_curve_is_last_and_replaces_the_tone_sliders(self):
        points = np.array([[0, 20], [128, 140], [255, 240]])
        np3 = build_recipe("Look", curve=points, saturation=-12)
        records = _read_records(np3)
        self.assertEqual(records[-1][0], 2)
        self.assertEqual(records[-1][1][8:15], bytes([3, 0, 20, 128, 140, 255, 240]))
        table = np.frombuffer(records[-1][1][64:], ">u2")
        self.assertEqual((len(table), table[0]), (257, round(20 * 32767 / 255)))
        self.assertEqual(parse_picture_control(np3).name, "Look")
        self.assertEqual(dict(records)[0x1900], b"\1\1")
        np.testing.assert_allclose(spline(points, points[:, 0]), points[:, 1])

    def test_untouched_settings_change_nothing(self):
        colors = np.random.default_rng(0).random((200, 3))
        np.testing.assert_allclose(Pixels(colors)(Settings()), colors, atol=1e-6)


class PictureTests(unittest.TestCase):
    def test_common_formats(self):
        image = edited(scene())
        for kind, options in (("JPEG", {"quality": 95}), ("PNG", {}), ("WEBP", {"quality": 95}), ("AVIF", {"quality": 90}), ("TIFF", {}), ("BMP", {})):
            with self.subTest(kind):
                read = read_picture(saved(image, kind, **options))
                self.assertEqual((read.mode, read.size), ("RGB", image.size))
                self.assertLess(np.abs(np.asarray(read, int) - np.asarray(image, int)).mean(), 3)

    def test_transparency_and_turned_photos(self):
        clear = Image.new("RGBA", (40, 30), (200, 0, 0, 0))
        self.assertEqual(read_picture(saved(clear, "PNG")).getpixel((5, 5)), (255, 255, 255))
        exif = Image.Exif()
        exif[274] = 6
        self.assertEqual(read_picture(saved(Image.new("RGB", (40, 30)), exif=exif)).size, (30, 40))

    def test_junk_is_refused(self):
        for data in (b"", b"hello" * 50, saved(edited(scene()))[:200]):
            with self.assertRaisesRegex(ValueError, "cannot be read"):
                read_picture(data)


class AlignTests(unittest.TestCase):
    def test_a_turned_crop_is_found(self):
        full = Image.fromarray(to_8bit(scene(3)))
        part = edited(scene(3)).crop((150, 80, 850, 560)).resize((560, 384)).rotate(90, expand=True)
        found = align(full, part)
        self.assertEqual(found.turn, 3)
        corner = found.matrix @ [0, 0, 1] * 1024
        np.testing.assert_allclose(corner, [150, 80], atol=1.5)

    def test_another_photo_is_not(self):
        self.assertIsNone(align(Image.fromarray(to_8bit(scene(3))), edited(scene(4))))


class MatchTests(unittest.TestCase):
    def test_an_edit_is_matched_from_a_crop(self):
        engine = Engine()
        pairs = [make_pair(Path(f"p{i}"), scene(i), edited(scene(i)).crop((60, 40, 960, 640))) for i in (1, 2)]
        match = match_pairs(pairs, engine)
        self.assertGreater(match.before, 3)
        self.assertLess(match.after, 1.5)
        self.assertLess(match.unseen, 2)
        self.assertTrue((np.diff(match.settings.curve[:, 1]) >= 0).all())

    def test_skin_keeps_its_hue(self):
        skin, sky = np.array([[0.80, 0.62, 0.52]]), np.array([[0.35, 0.55, 0.85]])
        greener = np.array([[-0.12, 0.08, -0.05]])
        kept, amount = keep_skin(np.vstack([skin, sky]), np.vstack([skin, sky]) + greener)
        self.assertGreater(amount[0], 0.6)
        self.assertLess(amount[1], 0.01)
        self.assertGreater(kept[0, 0] - kept[0, 1], 0.04)
        np.testing.assert_allclose(kept[1], (sky + greener)[0], atol=1e-3)

    def test_different_looks_are_noticed(self):
        color = [scene(i).reshape(-1, 3)[::97] / 65535 for i in range(5)]
        grey = [np.repeat(x.mean(1, keepdims=True), 3, 1) ** 2 for x in color[:2]]
        self.assertFalse(mixed(color))
        self.assertTrue(mixed(grey + color[2:]))

    def test_standard_colors_undo_the_low_contrast_of_previews(self):
        greys = np.repeat(np.array([[0.2], [0.8]]), 3, 1)
        dark, light = standard_colors(greys)[:, 1]
        self.assertTrue(dark < 0.2 and light > 0.8)
        self.assertEqual(look_up(np.zeros((8, 3)), greys).shape, (2, 3))


class DeskTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.photos = [self.dir / f"DSC_{i}.NEF" for i in range(4)]
        self.library = FilterLibrary(self.dir / "lib", self.dir / "own")
        self.engine = Engine()
        self.desk = MatchDesk(self.library, lambda: self.photos, lambda: [], self.engine, lambda path: Image.fromarray(to_8bit(self.engine(path, NEUTRAL))))

    def run_to_end(self, *args, **options):
        self.desk.start(*args, **options)
        self.desk._thread.join(60)
        return self.desk.status()

    def test_edited_photos_by_name_and_by_time(self):
        self.assertEqual(self.desk.add("DSC_1-Edit.jpg", saved(edited(scene(1)), quality=95))["photo"], "DSC_1.NEF")
        self.assertEqual(self.desk.add("DSC_12.jpg", saved(edited(scene(2)), quality=95))["photo"], "")
        exif = Image.Exif()
        exif.get_ifd(0x8769)[36867] = "2026:01:02 03:04:05"
        with mock.patch("z7colorlab.match_desk._taken", side_effect=lambda source: "2026:01:02 03:04:05" if source == self.photos[3] or isinstance(source, io.BytesIO) else ""):
            self.assertEqual(self.desk.add("renamed.jpg", saved(edited(scene(3)), exif=exif))["photo"], "DSC_3.NEF")
        result = self.run_to_end("pairs", "旅行")
        self.assertEqual((result["state"], result["used"], result["skipped"]), ("done", 2, ["DSC_12.jpg"]))
        self.assertEqual((result["filter"]["name"], result["filter"]["category"]), ("旅行", MATCHED))
        self.assertLess(result["after"], result["before"] / 2)
        self.assertEqual(len(self.library.entries()), 1)

    def test_liked_pictures(self):
        for i in (5, 6):
            self.desk.add(f"{i}.png", saved(edited(scene(i)), "PNG"))
        self.assertEqual(self.run_to_end("style", "")["filter"]["name"], "My look")

    def test_mixed_looks_ask_first(self):
        for i in range(3):
            self.desk.add(f"{i}.png", saved(edited(scene(i)), "PNG"))
        with mock.patch("z7colorlab.match_desk.mixed", return_value=True):
            self.assertEqual(self.run_to_end("style", "x")["state"], "mixed")
            self.assertEqual(self.run_to_end("style", "x", anyway=True)["state"], "done")

    def test_failures_and_stopping(self):
        with self.assertRaisesRegex(ValueError, "Add at least one"):
            self.desk.start("style", "x")
        item = self.desk.add("other.jpg", saved(edited(scene(9))))
        self.assertIn("None of these pictures", self.run_to_end("pairs", "x", shown=self.photos[0])["error"])
        self.assertEqual(self.desk.thumbnail(item["id"])[:2], b"\xff\xd8")
        gate = threading.Event()
        self.desk.neutral = lambda path: gate.wait(10) and Image.new("RGB", (64, 48))
        self.desk.start("style", "x")
        with self.assertRaisesRegex(ValueError, "already being made"):
            self.desk.start("style", "x")
        self.desk.cancel()
        gate.set()
        self.desk._thread.join(10)
        self.assertEqual(self.desk.status()["state"], "idle")
        self.assertEqual(self.library.entries(), [])
        self.desk.remove(item["id"])
        self.assertEqual(self.desk.status()["pictures"], [])


if __name__ == "__main__":
    unittest.main()
