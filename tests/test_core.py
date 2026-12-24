from __future__ import annotations

import sqlite3
import struct
import tempfile
import time
import unittest
from dataclasses import asdict
from pathlib import Path

import numpy as np
from PIL import Image

from z7colorlab.acr import acr_settings, build_acr_xmp, validate_acr_xmp
from z7colorlab.batch import BatchQueue
from z7colorlab.color_engine import (
    apply_candidate,
    apply_preview_prediction,
    apply_z5_prediction,
    candidate_safety_report,
    translate_flexible_profile,
    validate_candidate_safety,
    z5_scalar_curve,
)
from z7colorlab.converter import convert_profile, export_acr, export_candidate
from z7colorlab.models import Candidate, ColorBlenderBand, ColorGradeBand, FlexibleProfile
from z7colorlab.picture_control import build_legacy_ncp, build_z5_np3, parse_picture_control
from z7colorlab.webapp import State, _powershell_dialog_script


def synthetic_flexible_np3(name: str = "TESTLOOK") -> bytes:
    """Build a tiny 0310 fixture without redistributing a third-party recipe."""

    def record(record_id: int, payload: bytes) -> bytes:
        return struct.pack(">II", record_id, len(payload)) + payload

    fixed_name = name.encode("ascii")[:19].ljust(20, b"\0")
    ordinary = {
        0x0400: b"\x00\x00",
        0x0500: b"\xff\x01",
        0x0600: b"\x88\x04",
        0x0700: b"\x82\x04",
        0x0800: b"\xff\x04",
        0x0900: b"\xff\x04",
        0x0A00: b"\xff\x04",
        0x0B00: b"\xff\x04",
        0x0C00: b"\xff\x00",
        0x0D00: b"\xff\x00",
        0x0E00: b"\xff\x04",
        0x0F00: b"\xff\x01",
        0x1000: b"\xff\x01",
        0x1100: b"\xff\x01",
        0x1200: b"\xff\x01",
        0x1300: b"\xff\x01",
        0x1400: b"\x80\x01",
        0x1500: b"\xff\x0a",
        0x1600: b"\x84\x04",
        0x1700: b"\xff\x04",
        0x1800: b"\xff\x04",
        0x1900: b"\xa3\x01",  # Contrast +35
        0x1A00: b"\x8b\x01",  # Highlights +11
        0x1B00: b"\x54\x01",  # Shadows -44
        0x1C00: b"\x88\x01",  # Whites +8
        0x1D00: b"\x6a\x01",  # Blacks -22
        0x1E00: b"\x92\x01",  # Saturation +18
        0x1F00: bytes([128] * 24 + [1, 1, 1, 0]),
        0x2000: bytes([0, 0, 128, 128] * 3 + [1, 1, 1, 0, 178, 1, 128, 1]),
    }
    payload = b"NCP\0" + record(0x0100, b"0310") + record(0x0200, fixed_name)
    payload += record(0x0300, b"\x00\x20")
    payload += b"".join(record(key, ordinary[key]) for key in sorted(ordinary))
    payload += b"\0\0\0\0"
    return payload


def write_synthetic_np3(path: Path) -> Path:
    path.write_bytes(synthetic_flexible_np3())
    return path


def candidate(name: str = "overall") -> Candidate:
    curve = [round(index / 255 * 32767) for index in range(256)]
    return Candidate(
        key=name,
        title=name,
        description="test",
        parameters={
            "sharpening": 3, "mid_range_sharpening": 2, "clarity": 1,
            "contrast": 0.5, "brightness": -0.25, "saturation": 0.75, "hue": -0.5,
        },
        curve=curve,
    )


def vibrant_profile() -> FlexibleProfile:
    blender = {name: ColorBlenderBand() for name in (
        "red", "orange", "yellow", "green", "cyan", "blue", "purple", "magenta"
    )}
    blender["red"].hue = 5
    blender["orange"].chroma = -6
    blender["yellow"].hue = -19
    blender["green"] = ColorBlenderBand(chroma=-41, brightness=-69)
    blender["blue"].hue = -51
    blender["magenta"].hue = 39
    return FlexibleProfile(
        path=None,
        version="0310",
        name="Vibrant_Lamoureux",
        base_profile=0x20,
        parameters={},
        records={0x1900: bytes((0x80 + 35, 1))},
        highlights=11,
        shadows=-44,
        white_level=8,
        black_level=-22,
        flexible_saturation=18,
        blender=blender,
        grading={
            "highlights": ColorGradeBand(hue=175, chroma=5),
            "midtones": ColorGradeBand(hue=42, chroma=15),
            "shadows": ColorGradeBand(hue=173, chroma=13),
        },
        blending=50,
    )


class FormatTests(unittest.TestCase):
    def test_z5_np3_roundtrip(self):
        payload = build_z5_np3("ROUNDTRIP", candidate().parameters)
        self.assertEqual(len(payload), 248)
        parsed = parse_picture_control(payload)
        self.assertEqual(parsed.version, "0300")
        self.assertEqual(parsed.name, "ROUNDTRIP")
        self.assertIsNone(parsed.curve)

    def test_z5_np3_custom_curve_and_base_roundtrip(self):
        item = candidate()
        payload = build_z5_np3("CURVE0300", item.parameters, item.curve, base_profile=0x00C3)
        self.assertEqual(len(payload), 834)
        parsed = parse_picture_control(payload)
        self.assertEqual(parsed.version, "0300")
        self.assertEqual(parsed.base_profile, 0x00C3)
        self.assertEqual(len(parsed.curve or []), 256)
        self.assertEqual(parsed.parameters["contrast"].mode, "curve")
        self.assertEqual(parsed.parameters["brightness"].mode, "curve")

    def test_legacy_ncp_roundtrip(self):
        item = candidate()
        payload = build_legacy_ncp("CURVETEST", item.parameters, item.curve)
        parsed = parse_picture_control(payload)
        self.assertEqual(parsed.version, "0100")
        self.assertEqual(len(parsed.curve or []), 256)

    def test_acr_xmp_keeps_full_vibrant_tone_and_colour_recipe(self):
        settings = acr_settings(vibrant_profile())
        self.assertEqual(settings["Contrast2012"], "35")
        self.assertEqual(settings["Highlights2012"], "11")
        self.assertEqual(settings["Shadows2012"], "-44")
        self.assertEqual(settings["Whites2012"], "8")
        self.assertEqual(settings["Blacks2012"], "-22")
        self.assertEqual(settings["Saturation"], "18")
        self.assertEqual(
            {name for name in settings if name.startswith("HueAdjustment")},
            {
                "HueAdjustmentRed", "HueAdjustmentOrange", "HueAdjustmentYellow",
                "HueAdjustmentGreen", "HueAdjustmentAqua", "HueAdjustmentBlue",
                "HueAdjustmentPurple", "HueAdjustmentMagenta",
            },
        )
        self.assertEqual(settings["HueAdjustmentBlue"], "-51")
        self.assertEqual(settings["SaturationAdjustmentGreen"], "-41")
        self.assertEqual(settings["LuminanceAdjustmentGreen"], "-69")
        self.assertEqual(settings["SplitToningShadowHue"], "173")
        self.assertEqual(settings["SplitToningShadowSaturation"], "13")
        self.assertEqual(settings["ColorGradeMidtoneHue"], "42")
        self.assertEqual(settings["ColorGradeMidtoneSat"], "15")
        self.assertEqual(settings["SplitToningHighlightHue"], "175")
        self.assertEqual(settings["SplitToningHighlightSaturation"], "5")

    def test_acr_xmp_is_well_formed_and_preserves_custom_curve(self):
        profile = vibrant_profile()
        profile.curve = [round((index / 255.0) ** 1.8 * 32767) for index in range(256)]
        first = build_acr_xmp(profile)
        second = build_acr_xmp(profile)
        report = validate_acr_xmp(first)
        self.assertEqual(first, second)
        self.assertTrue(report["ok"])
        self.assertEqual(report["curve_points"], 256)
        self.assertEqual(report["camera_profile"], "Camera Standard")
        self.assertIn(b'crs:ToneCurveName2012="Custom"', first)
        self.assertIn(b'crs:CameraModelRestriction="NIKON Z 5"', first)


class PredictionTests(unittest.TestCase):
    def test_z5_scalar_curve_matches_exported_brightness_and_contrast(self):
        curve = z5_scalar_curve({"brightness": 0.5, "contrast": 1.0})
        self.assertAlmostEqual(float(curve[128]), 0.5523, places=3)
        self.assertAlmostEqual(float(curve[191] - curve[64]), 0.5727, places=3)

    def test_z5_prediction_does_not_use_unexported_ncp_curve(self):
        item = candidate()
        item.uses_custom_curve = False
        item.curve = [round((index / 255) ** 2.4 * 32767) for index in range(256)]
        image = np.linspace(0.0, 1.0, 48 * 64 * 3, dtype=np.float32).reshape(48, 64, 3)
        ncp_preview = apply_candidate(image, item)
        z5_preview = apply_z5_prediction(image, item)
        self.assertGreater(float(np.mean(np.abs(ncp_preview - z5_preview))), 0.02)

    def test_z5_prediction_uses_the_curve_that_is_now_exported(self):
        item = candidate()
        item.curve = [round((index / 255) ** 2.4 * 32767) for index in range(256)]
        image = np.linspace(0.0, 1.0, 48 * 64 * 3, dtype=np.float32).reshape(48, 64, 3)
        np.testing.assert_allclose(apply_candidate(image, item), apply_z5_prediction(image, item), atol=1e-6)


class SafetyRegressionTests(unittest.TestCase):
    def test_vibrant_conversion_cannot_create_a_black_plateau(self):
        converted = translate_flexible_profile(vibrant_profile())
        report = candidate_safety_report(converted)
        self.assertTrue(report["ok"])
        self.assertEqual(converted.base_profile, 0x0001)
        self.assertEqual(converted.parameters["hue"], 0.0)
        self.assertGreater(converted.parameters["saturation"], 0.0)
        self.assertEqual(report["last_black_index"], 0)
        self.assertGreaterEqual(report["output_at_10pct"], 0.04)
        self.assertGreaterEqual(report["output_at_20pct"], 0.085)

    def test_local_green_brightness_never_changes_global_tone(self):
        profile = vibrant_profile()
        with_local_darkening = translate_flexible_profile(profile)
        profile.blender["green"].brightness = 0
        without_local_darkening = translate_flexible_profile(profile)
        self.assertEqual(with_local_darkening.curve, without_local_darkening.curve)

    def test_local_hue_never_becomes_a_global_hue_rotation(self):
        profile = vibrant_profile()
        first = translate_flexible_profile(profile)
        profile.blender["blue"].hue = 100
        second = translate_flexible_profile(profile)
        self.assertEqual(first.parameters["hue"], 0.0)
        self.assertEqual(first.parameters["hue"], second.parameters["hue"])
        self.assertEqual(first.curve, second.curve)

    def test_extreme_tone_controls_still_preserve_shadow_steps(self):
        profile = vibrant_profile()
        profile.shadows = -100
        profile.black_level = -100
        converted = translate_flexible_profile(profile)
        self.assertTrue(candidate_safety_report(converted)["ok"])

    def test_export_guard_rejects_the_old_crushed_curve_shape(self):
        unsafe = candidate("unsafe")
        unsafe.curve = [0] * 37 + [round((index - 36) / 219 * 32767) for index in range(37, 256)]
        with self.assertRaises(ValueError):
            validate_candidate_safety(unsafe)

    def test_preview_applies_delta_without_a_second_base_profile(self):
        item = translate_flexible_profile(vibrant_profile())
        image = np.linspace(0.02, 0.95, 48 * 64 * 3, dtype=np.float32).reshape(48, 64, 3)
        preview = apply_preview_prediction(image, item)
        full_model = apply_z5_prediction(image, item)
        self.assertGreater(float(np.mean(np.abs(preview - full_model))), 0.001)


class DeterministicConversionTests(unittest.TestCase):
    def test_photo_pixels_never_change_conversion_or_exported_bytes(self):
        dark = np.zeros((32, 48, 3), dtype=np.float32)
        bright = np.ones((72, 40, 3), dtype=np.float32)
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = write_synthetic_np3(root / "test.NP3")
            profile_a, result_a = convert_profile(source)
            profile_b, result_b = convert_profile(source, dark)
            _, result_c = convert_profile(source, bright)
            self.assertEqual(asdict(result_a[0]), asdict(result_b[0]))
            self.assertEqual(asdict(result_a[0]), asdict(result_c[0]))
            self.assertEqual(result_a[0].key, "z5")
            files_a = export_candidate(result_a[0], profile_a.name, root / "a")
            files_b = export_candidate(result_b[0], profile_b.name, root / "b")
            self.assertEqual(files_a[0].read_bytes(), files_b[0].read_bytes())
            self.assertEqual(files_a[1].read_bytes(), files_b[1].read_bytes())

    def test_analyze_succeeds_without_a_photo(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = write_synthetic_np3(root / "test.NP3")
            state = State(root, dialog_provider=lambda *_: [str(source)])
            state.choose("np3")
            result = state.analyze()
            self.assertEqual(result["candidate"]["key"], "z5")
            self.assertIn("acr", result)
            self.assertIn("color_channels", result["acr"])
            self.assertNotIn("original", result)
            self.assertNotIn("effect", result)

    def test_choosing_a_photo_does_not_invalidate_converted_filter(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            photo = root / "photo.jpg"
            Image.fromarray(np.full((48, 64, 3), 128, dtype=np.uint8), "RGB").save(photo)
            state = State(root / "runtime", dialog_provider=lambda *_: [str(photo)])
            state.profile = object()
            state.candidates = [candidate("z5")]
            result = state.choose("photo")
            self.assertEqual(len(state.candidates), 1)
            self.assertIsNotNone(state.profile)
            self.assertIn("original", result)
            self.assertIn("effect", result)
            self.assertEqual(result["preview_kind"], "JPEG 近似预览")


class QueueTests(unittest.TestCase):
    def test_batch_and_restart_recovery(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "input.jpg"
            Image.fromarray(np.full((48, 64, 3), 128, dtype=np.uint8), "RGB").save(source)
            queue = BatchQueue(root / "queue.sqlite3")
            job = queue.create_job([source], [("LOOK_A", candidate()), ("LOOK_B", candidate())], root / "out")
            queue.start(job)
            deadline = time.time() + 15
            while time.time() < deadline and queue.summary(job)["done"] < 2:
                time.sleep(0.05)
            if queue._worker:
                queue._worker.join(timeout=5)
            self.assertEqual(queue.summary(job)["done"], 2)
            self.assertEqual(len(list((root / "out").rglob("*.jpg"))), 2)
            self.assertEqual(BatchQueue(root / "queue.sqlite3").latest_job(), job)

            connection = sqlite3.connect(root / "queue.sqlite3")
            try:
                connection.execute(
                    "UPDATE items SET status='running' WHERE id=(SELECT id FROM items WHERE job_id=? LIMIT 1)",
                    (job,),
                )
                connection.commit()
            finally:
                connection.close()
            recovered = BatchQueue(root / "queue.sqlite3")
            self.assertEqual(recovered.summary(job)["running"], 0)


class StateTests(unittest.TestCase):
    def test_changing_an_input_invalidates_previous_analysis(self):
        with tempfile.TemporaryDirectory() as directory:
            state = State(Path(directory))
            state.profile = object()
            state.candidates = [candidate()]
            state.invalidate_analysis()
            self.assertIsNone(state.profile)
            self.assertEqual(state.candidates, [])

    def test_export_returns_persistent_directory_and_both_file_types(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            state = State(root / "runtime")
            state.profile = FlexibleProfile(
                path=None,
                version="0310",
                name="TESTLOOK",
                base_profile=1,
                parameters={},
            )
            state.candidates = [candidate()]
            result = state.export(0, str(root / "export"))
            self.assertEqual(Path(result["directory"]), (root / "export").resolve())
            self.assertEqual(state.last_export_directory, (root / "export").resolve())
            self.assertEqual({Path(path).suffix for path in result["files"]}, {".NP3", ".NCP"})
            self.assertTrue(all(Path(path).exists() for path in result["files"]))
            exported_np3 = next(Path(path) for path in result["files"] if Path(path).suffix == ".NP3")
            parsed = parse_picture_control(exported_np3)
            self.assertEqual(len(parsed.curve or []), 256)
            self.assertEqual(parsed.base_profile, state.candidates[0].base_profile)

    def test_acr_export_returns_only_an_importable_xmp(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            state = State(root / "runtime")
            state.profile = vibrant_profile()
            state.candidates = [translate_flexible_profile(state.profile)]
            result = state.export(0, str(root / "export"), "acr")
            self.assertEqual(result["target"], "acr")
            self.assertEqual(len(result["files"]), 1)
            output = Path(result["files"][0])
            self.assertEqual(output.suffix, ".xmp")
            self.assertTrue(validate_acr_xmp(output.read_bytes())["ok"])

    def test_direct_acr_export_is_deterministic(self):
        profile = vibrant_profile()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            first = export_acr(profile, root / "a")
            second = export_acr(profile, root / "b")
            self.assertEqual(first.read_bytes(), second.read_bytes())


class DialogTests(unittest.TestCase):
    def test_file_picker_is_owned_by_the_foreground_app_window(self):
        script = _powershell_dialog_script("np3", False, 123456)
        self.assertIn("$ownerHandle=[IntPtr]::new(123456)", script)
        self.assertIn("-ReferencedAssemblies ([System.Windows.Forms.Form].Assembly.Location)", script)
        self.assertIn("SetForegroundWindow($ownerHandle)", script)
        self.assertIn("BringWindowToTop($ownerHandle)", script)
        self.assertIn("$d.ShowDialog($owner)", script)
        self.assertIn("$d.RestoreDirectory=$true", script)

    def test_folder_picker_uses_the_same_owned_modal_path(self):
        script = _powershell_dialog_script("folder", False, 654321)
        self.assertIn("System.Windows.Forms.FolderBrowserDialog", script)
        self.assertIn("$d.ShowDialog($owner)", script)


if __name__ == "__main__":
    unittest.main()
