import io
import json
import tempfile
import time
import unittest
import zipfile
from pathlib import Path
from unittest import mock

import numpy as np

from test_core import synthetic_flexible_np3
from z7colorlab import library as library_module
from z7colorlab.acr import build_acr_xmp, validate_acr_xmp
from z7colorlab.camera_raw import apply, to_neutral
from z7colorlab.library import IMPORTED, MATCHED, FilterLibrary
from z7colorlab.lightroom import ADOBE_COLOR, Preset, as_preset, convert, read_preset
from z7colorlab.looks import SIZE
from z7colorlab.matching import difference
from z7colorlab.picture_control import parse_picture_control
from z7colorlab.preset_desk import PresetDesk
from z7colorlab.recipe import build_recipe
from z7colorlab.profile import build_profile
from z7colorlab.response import Pixels, look_up


def xmp(attributes="", children="", name="柔和 Matte"):
    return f"""<x:xmpmeta xmlns:x="adobe:ns:meta/"><rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">
<rdf:Description rdf:about="" xmlns:crs="http://ns.adobe.com/camera-raw-settings/1.0/" crs:PresetType="Normal" crs:Version="15.0" {attributes}>
<crs:Name><rdf:Alt><rdf:li xml:lang="x-default">{name}</rdf:li></rdf:Alt></crs:Name>{children}</rdf:Description></rdf:RDF></x:xmpmeta>""".encode()


def curve(channel, *points):
    return f"<crs:ToneCurvePV2012{channel}><rdf:Seq>{''.join(f'<rdf:li>{x}, {y}</rdf:li>' for x, y in points)}</rdf:Seq></crs:ToneCurvePV2012{channel}>"


GREYS = np.repeat(np.linspace(0.02, 0.98, 25)[:, None], 3, 1)


class ReadingTests(unittest.TestCase):
    def test_reads_sliders_curves_and_what_cannot_be_carried_over(self):
        preset = read_preset("a.xmp", xmp('crs:Contrast2012="+25" crs:Saturation="-10" crs:Temperature="5200" crs:GrainAmount="20" crs:CameraProfile="Camera Vivid"', curve("", (0, 20), (255, 240)) + curve("Red", (0, 0), (255, 255))))
        self.assertEqual(preset.name, "柔和 Matte")
        self.assertEqual({k: v for k, v in preset.settings.items() if k != "ToneCurvePV2012"}, {"Contrast2012": 25, "Saturation": -10})
        self.assertEqual(preset.settings["ToneCurvePV2012"].tolist(), [[0, 20], [255, 240]])
        self.assertEqual(preset.left_out, ("camera profile", "white balance", "grain"))

    def test_settings_written_as_elements_and_in_a_phone_preset(self):
        data = xmp(children="<crs:Vibrance>+30</crs:Vibrance>", name="")
        self.assertEqual(read_preset("Phone.dng", b"II*\0" + bytes(500) + data + bytes(99)), Preset("Phone", {"Vibrance": 30.0}, ()))

    def test_toned_black_and_white_and_profiles_are_pointed_out(self):
        preset = read_preset("a.xmp", xmp('crs:ConvertToGrayscale="True" crs:SplitToningShadowHue="220" crs:SplitToningShadowSaturation="30"'))
        self.assertEqual(preset.left_out, ("part of the black-and-white toning",))
        with self.assertRaisesRegex(ValueError, "Lightroom profile"):
            read_preset("a.xmp", build_profile(np.zeros((SIZE**3, 3), np.float32), "A"))

    def test_old_template_with_a_curve(self):
        text = 's = {\n\tid = "X",\n\tinternalName = "Old",\n\ttitle = "Old look",\n\tvalue = {\n\t\tsettings = {\n\t\t\tContrast2012 = 12,\n\t\t\tSaturation = -8,\n\t\t\tToneCurvePV2012 = {\n\t\t\t\t0,\n\t\t\t\t30,\n\t\t\t\t255,\n\t\t\t\t255,\n\t\t\t},\n\t\t},\n\t},\n}\n'
        preset = read_preset("b.lrtemplate", text.encode())
        self.assertEqual((preset.name, preset.settings["Contrast2012"], preset.settings["Saturation"]), ("Old look", 12, -8))
        self.assertEqual(preset.settings["ToneCurvePV2012"].tolist(), [[0, 30], [255, 255]])

    def test_sliders_from_before_2012_start_elsewhere(self):
        neutral = 'crs:Exposure="0.00" crs:Brightness="+50" crs:Contrast="+25" crs:Shadows="5" crs:Vibrance="+10"'
        self.assertEqual(read_preset("c.xmp", xmp(neutral)).settings, {"Vibrance": 10})
        self.assertEqual(read_preset("c.xmp", xmp('crs:FillLight="20" crs:HighlightRecovery="30"')).settings, {"Shadows2012": 20, "Highlights2012": -30})

    def test_hostile_files_are_answered_quickly(self):
        started = time.monotonic()
        for text in ("a" * 900_000, "settings = {" + "a " * 400_000, 'settings = {' + 'a = "' * 150_000, "settings = {" + "a = {1" * 120_000, "a = " + " " * 900_000):
            with self.assertRaises(ValueError):
                read_preset("a.lrtemplate", text.encode())
        with self.assertRaises(ValueError):
            read_preset("a.lrtemplate", bytes(2_000_000))
        many = read_preset("a.xmp", xmp(children=curve("", *((i / 200, 255 - i / 200) for i in range(51_000)))))
        self.assertLessEqual(len(many.settings["ToneCurvePV2012"]), 256)
        self.assertLess(time.monotonic() - started, 20)

    def test_refuses_what_is_no_color_preset(self):
        for data in (b"", b"hello", xmp()[:-40], b"<x:xmpmeta><!DOCTYPE a [<!ENTITY b 'c'>]></x:xmpmeta>"):
            with self.assertRaisesRegex(ValueError, "not a Lightroom preset"):
                read_preset("a.xmp", data)
        with self.assertRaisesRegex(ValueError, "nothing to convert"):
            read_preset("a.xmp", xmp('crs:Sharpness="60" crs:SplitToningShadowHue="200" crs:ParametricShadowSplit="25"'))
        for value in ("nan", "inf", "x"):
            self.assertEqual(read_preset("a.xmp", xmp(f'crs:Contrast2012="{value}" crs:Vibrance="5"')).settings, {"Vibrance": 5})


class ConversionTests(unittest.TestCase):
    def result(self, colors, **settings):
        """What the predicted recipe does compared with one that changes nothing."""
        recipe = convert(Preset("t", settings, ()))
        return Pixels(colors)(recipe), Pixels(colors)(ADOBE_COLOR)

    def test_no_change_gives_lightrooms_own_default(self):
        after, before = self.result(GREYS, Vibrance=0.0)
        self.assertLess(np.abs(after - before).max(), 0.03)

    def test_each_kind_of_setting_goes_the_right_way(self):
        after, before = self.result(GREYS, ToneCurvePV2012=np.array([[0, 60], [255, 255.0]]))
        self.assertGreater(after[2].mean() - before[2].mean(), 0.1)
        after, _ = self.result(GREYS, SplitToningShadowHue=240.0, SplitToningShadowSaturation=60.0)
        self.assertGreater(after[6, 2] - after[6, 0], 0.03)
        self.assertLess(abs(after[22, 2] - after[22, 0]), 0.03)
        after, _ = self.result(GREYS, SplitToningHighlightHue=40.0, SplitToningHighlightSaturation=60.0)
        self.assertGreater(after[18, 0] - after[18, 2], 0.03)
        green = np.array([[0.3, 0.6, 0.3]])
        after, before = self.result(green, SaturationAdjustmentGreen=-100.0)
        self.assertLess(np.ptp(after), 0.6 * np.ptp(before))
        after, _ = self.result(green, ConvertToGrayscale=True)
        self.assertLess(np.ptp(after), 0.04)

    def test_extreme_presets_stay_in_range(self):
        for value in (-100.0, 100.0):
            settings = {name: value for name in ("Contrast2012", "Highlights2012", "Shadows2012", "Whites2012", "Blacks2012", "Clarity2012", "Dehaze", "Saturation", "Vibrance")}
            result = apply(np.random.default_rng(1).uniform(0, 1, (500, 3)), settings | {"Exposure2012": value / 20})
            self.assertTrue(np.isfinite(result).all() and result.min() >= 0 and result.max() <= 1)
            recipe = convert(Preset("t", settings, ()))
            self.assertGreaterEqual(np.diff(recipe.curve[:, 1]).min(), 0)
            parse_picture_control(recipe.np3("t"))

    def test_the_same_preset_gives_the_same_filter(self):
        preset = Preset("t", {"Contrast2012": 20.0}, ())
        self.assertEqual(convert(preset).np3("t"), convert(preset).np3("t"))

    def test_sliders_for_lightroom_reach_the_filters_colors(self):
        axis = np.linspace(0, 1, SIZE)
        grid = np.stack(np.meshgrid(axis, axis, axis, indexing="ij"), -1).reshape(-1, 3)
        grey = grid.mean(1, keepdims=True)
        change = 0.1 + 0.8 * (grey + 0.7 * (grid - grey)) + [0.02, 0, -0.03] - grid  # faded, muted and warm
        colors = np.random.default_rng(2).uniform(0.15, 0.85, (300, 1)) + np.random.default_rng(3).normal(0, 0.05, (300, 3))
        colors = np.clip(colors, 0, 1)
        neutral = np.clip(colors + look_up(to_neutral("color"), colors), 0, 1)
        wanted, found = neutral + look_up(change, neutral), as_preset(change)
        self.assertLess(difference(apply(colors, found), wanted), 1.5)
        written = build_acr_xmp(parse_picture_control(build_recipe("A")), "A", found)
        validate_acr_xmp(written)
        again = read_preset("a.xmp", written).settings
        self.assertLess(difference(apply(colors, again), apply(colors, found | {"Clarity2012": again["Clarity2012"]})), 0.05)

    def test_grading_zones_survive_the_way_to_lightroom_and_back(self):
        grading = np.array([[210, 40, 0], [0, 0, 0], [45, 20, 0.0]])
        written = build_acr_xmp(parse_picture_control(build_recipe("A", grading=grading)), "我的 <滤镜>")
        preset = read_preset("a.xmp", written)
        self.assertEqual(preset.name, "我的 <滤镜>")
        self.assertEqual([preset.settings[f"SplitToning{part}"] for part in ("ShadowHue", "ShadowSaturation", "HighlightHue", "HighlightSaturation")], [210, 40, 45, 20])


class Folder(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        (self.dir / "app" / "1-官方").mkdir(parents=True)
        (self.dir / "app" / "1-官方" / "Soft.NP3").write_bytes(synthetic_flexible_np3("SOFT"))
        self.library = FilterLibrary(self.dir / "app", self.dir / "own")


class LibraryTests(Folder):
    def test_rename_keeps_other_files_and_only_touches_the_users(self):
        [soft] = self.library.entries()
        with self.assertRaisesRegex(ValueError, "came with the app"):
            self.library.rename(soft.id, "Mine")
        first, second = self.library.add("a.NP3", synthetic_flexible_np3("A")), self.library.add("b.NP3", synthetic_flexible_np3("B"), MATCHED)
        third = self.library.add("c.NP3", synthetic_flexible_np3("C"))
        renamed = self.library.rename(third.id, "a")
        self.assertNotEqual(renamed.name, "a")
        self.assertEqual(self.library.read(first.id), synthetic_flexible_np3("A"))
        self.assertEqual(self.library.rename(first.id, "A").name, "A")
        self.assertEqual(self.library.rename(second.id, "../../x/y").path.parent, self.dir / "own" / MATCHED)
        with self.assertRaisesRegex(ValueError, "Enter a name"):
            self.library.rename(renamed.id, " . ")
        self.library.refresh()
        self.assertEqual(len(self.library.entries()), 4)

    def test_remove_uses_the_trash_and_spares_the_apps_filters(self):
        [soft] = self.library.entries()
        mine = self.library.add("a.NP3", synthetic_flexible_np3("A"))
        moved = []
        with mock.patch.object(library_module, "_move_to_trash", moved.append):
            with self.assertRaisesRegex(ValueError, "came with the app"):
                self.library.remove(soft.id)
            self.library.remove(mine.id)
        self.assertEqual(moved, [mine.path])
        self.assertEqual(self.library.entries(), [soft])

    def test_backup_brings_everything_back(self):
        [soft] = self.library.entries()
        kept = [self.library.add("雨夜.NP3", synthetic_flexible_np3("A")), self.library.add("b.NP3", synthetic_flexible_np3("B"), MATCHED)]
        path = self.library.backup(self.dir, "b.zip", [soft.id, kept[1].id])
        self.assertNotEqual(self.library.backup(self.dir, "b.zip", []), path)
        other = FilterLibrary(self.dir / "app", self.dir / "new")
        other.add("雨夜.NP3", synthetic_flexible_np3("Other"))
        found, favorites = other.restore(path.read_bytes())
        self.assertEqual({(item.category, item.data) for item in found}, {(item.category, item.data) for item in kept})
        self.assertEqual({other.get(item).data for item in favorites}, {soft.data, kept[1].data})
        self.assertEqual(len(other.restore(path.read_bytes())[0]), 2)
        self.assertEqual(len(other.entries()), 4)

    def test_foreign_zip_files_cannot_write_elsewhere(self):
        output = io.BytesIO()
        with zipfile.ZipFile(output, "w") as archive:
            archive.writestr("../../evil.NP3", synthetic_flexible_np3("E"))
            archive.writestr("__MACOSX/._evil.NP3", b"x")
            archive.writestr("big.NP3", bytes(2_000_000), zipfile.ZIP_DEFLATED)
            archive.writestr("odd.NP3", synthetic_flexible_np3("O"), zipfile.ZIP_LZMA)
            archive.writestr("broken.NP3", bytes(50_000), zipfile.ZIP_DEFLATED)
            archive.writestr("favorites.json", b"{")
        data = bytearray(output.getvalue())
        data[data.index(b"broken.NP3") + 12] ^= 0xFF
        size = data.rindex(b"big.NP3") - 46 + 24  # let the list of contents claim a small file
        data[size:size + 4] = (1000).to_bytes(4, "little")
        [item], favorites = self.library.restore(bytes(data))
        self.assertEqual((item.path, favorites), (self.dir / "own" / IMPORTED / "evil.NP3", []))
        for data in (b"PK", b""):
            with self.assertRaisesRegex(ValueError, "cannot be read"):
                self.library.restore(data)


class DeskTests(Folder):
    def wait(self, desk):
        for _ in range(4000):
            if not desk.status()["busy"]:
                return desk.status()
            time.sleep(0.05)
        self.fail("still busy")

    def test_converts_in_turn_and_reports(self):
        desk = PresetDesk(self.library)
        desk.add("a.xmp", xmp('crs:Contrast2012="20" crs:PostCropVignetteAmount="-10"', name="A / B"))
        with self.assertRaises(ValueError):
            desk.add("b.xmp", b"no")
        desk.add("c.xmp", xmp('crs:Vibrance="20"', name="C"))
        status = self.wait(desk)
        self.assertEqual([item["filter"]["name"] for item in status["done"]], ["A _ B", "C"])
        self.assertEqual(status["done"][0]["left_out"], ["vignette"])
        json.dumps(status)

    def test_stop_and_begin_again(self):
        desk = PresetDesk(self.library)
        for name in "ABC":
            desk.add("a.xmp", xmp(f'crs:Contrast2012="{ord(name)}"', name=name))
        desk.cancel()
        desk.add("d.xmp", xmp('crs:Vibrance="20"', name="D"))
        self.assertEqual([item["name"] for item in self.wait(desk)["done"]][-1], "D")
        self.assertLessEqual(len(self.library.entries()), 3)


if __name__ == "__main__":
    unittest.main()
