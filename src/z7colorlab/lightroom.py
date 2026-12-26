"""Reads Lightroom presets and finds the recipe that comes closest, and the other way round."""
from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Callable, Optional

import numpy as np

from .camera_raw import NAMES, ZONES, apply, to_neutral
from .response import Pixels, Settings, lab_to_srgb, look_up
from .solve import Goal, finished, solve

SUFFIXES = {".xmp", ".lrtemplate", ".dng"}

@dataclass(frozen=True)
class Preset:
    name: str
    settings: dict
    left_out: tuple[str, ...]  # what a recipe cannot do, in words for the user


_CURVES = tuple(f"ToneCurvePV2012{name}" for name in ("", "Red", "Green", "Blue"))
_NUMBERS = (
    {f"{name}2012" for name in ("Exposure", "Contrast", "Highlights", "Shadows", "Whites", "Blacks", "Clarity")}
    | {"Dehaze", "Texture", "Vibrance", "Saturation", "Sharpness", "SplitToningBalance", "ColorGradeBlending"}
    | {f"{kind}{name}" for kind in ("HueAdjustment", "SaturationAdjustment", "LuminanceAdjustment", "GrayMixer") for name in NAMES}
    | {f"Parametric{name}" for name in ("Shadows", "Darks", "Lights", "Highlights", "ShadowSplit", "MidtoneSplit", "HighlightSplit")}
    | {f"SplitToning{zone}{part}" for zone in ("Shadow", "Highlight") for part in ("Hue", "Saturation")}
    | {f"ColorGrade{name}" for name in ("MidtoneHue", "MidtoneSat", "ShadowLum", "MidtoneLum", "HighlightLum", "GlobalHue", "GlobalSat", "GlobalLum")}
)
_CRS = "{http://ns.adobe.com/camera-raw-settings/1.0/}"
_RDF = "{http://www.w3.org/1999/02/22-rdf-syntax-ns#}"
_UNREADABLE = "This is not a Lightroom preset"
_USUAL_PROFILES = {"", "Adobe Color", "Adobe Standard", "Default Color", "Default Profile", "Embedded"}


def _read_xmp(data: bytes) -> dict:
    """The settings in an XMP packet: text for single values, a list of texts for lists."""
    start, end = data.find(b"<x:xmpmeta"), data.rfind(b"</x:xmpmeta>")
    if start < 0 or end < start:
        raise ValueError(_UNREADABLE)
    packet = data[start : end + 12]
    if b"<!DOCTYPE" in packet or b"<!ENTITY" in packet:  # never part of a preset, and able to exhaust the memory
        raise ValueError(_UNREADABLE)
    try:
        blocks = ET.fromstring(packet).findall(f"{_RDF}RDF/{_RDF}Description")
    except ET.ParseError:
        raise ValueError(_UNREADABLE) from None
    found: dict = {}
    for block in blocks:
        found |= {key[len(_CRS):]: value for key, value in block.attrib.items() if key.startswith(_CRS)}
        for child in block:
            if child.tag.startswith(_CRS):
                items = [item.text or "" for item in child.findall(f"*/{_RDF}li")]
                look = child.find(f"{_RDF}Description")
                name = child.tag[len(_CRS):]
                if name == "Look":
                    found[name] = (look if look is not None else child).get(f"{_CRS}Name", "")
                else:
                    found[name] = items if len(child) else (child.text or "").strip()
    return found


def _read_template(text: str) -> dict:
    """The settings in a preset of Lightroom 7.2 or older, which is a small Lua table."""
    found: dict = {}
    for name, items in re.findall(r"\b(\w{1,64})\s{0,9}=\s{0,9}\{([\d\s,.+-]{0,20000})\}", text):
        numbers = re.findall(r"[-+]?[\d.]+", items)
        found[name] = [f"{x}, {y}" for x, y in zip(numbers[::2], numbers[1::2])]
    for name, quoted, plain in re.findall(r'\b(\w{1,64})\s{0,9}=\s{0,9}(?:"((?:[^"\\]|\\.){0,1000})"|([-+\w.]{1,64}))\s{0,9},', text):
        found.setdefault(name, quoted or plain)
    if not re.search(r"\bsettings\s*=\s*\{", text):
        raise ValueError(_UNREADABLE)
    found["Name"] = found.get("title") or found.get("internalName") or ""
    return found


def _number(value) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return 0.0
    return number if np.isfinite(number) else 0.0


def _curve(items) -> Optional[np.ndarray]:
    """Curve points, or None for a straight line."""
    if not isinstance(items, list):
        return None
    points = {}
    for item in items:
        x, _, y = str(item).partition(",")
        points[round(min(255.0, max(0.0, _number(x))))] = min(255.0, max(0.0, _number(y)))
    curve = np.array(sorted(points.items()), float)
    if len(curve) < 2 or np.allclose(curve[:, 0], curve[:, 1]) and curve[0, 0] == 0 and curve[-1, 0] == 255:
        return None
    if curve[0, 0] > 0:
        curve = np.r_[[[0, curve[0, 1]]], curve]
    if curve[-1, 0] < 255:
        curve = np.r_[curve, [[255, curve[-1, 1]]]]
    return curve


def read_preset(filename: str, data: bytes) -> Preset:
    if filename.lower().endswith(".lrtemplate") and len(data) > 1_000_000:  # usually a few thousand bytes
        raise ValueError(_UNREADABLE)
    found = _read_template(data.decode("utf-8", "replace")) if filename.lower().endswith(".lrtemplate") else _read_xmp(data)
    settings: dict = {name: _number(found[name]) for name in _NUMBERS if _number(found.get(name)) or name == "ColorGradeBlending" and name in found}
    if not any(name.endswith("2012") for name in found):  # made before 2012, with other sliders and other starting points
        old = {name: _number(found[name]) for name in ("Exposure", "Brightness", "Contrast", "Shadows", "FillLight", "HighlightRecovery", "Clarity") if name in found}
        older = {
            "Exposure2012": old.get("Exposure", 0) + (old.get("Brightness", 50) - 50) / 100, "Contrast2012": old.get("Contrast", 25) - 25,
            "Blacks2012": 5 - old.get("Shadows", 5), "Shadows2012": old.get("FillLight", 0), "Highlights2012": -old.get("HighlightRecovery", 0),
            "Clarity2012": old.get("Clarity", 0) / 2,
        }
        settings |= {name: value for name, value in older.items() if value}
        found.setdefault("ToneCurvePV2012", found.get("ToneCurve"))
    if found.get("RGBTable"):
        raise ValueError("This is a Lightroom profile, which holds a color table. Only presets can be converted")
    curves = {name: curve for name in _CURVES if (curve := _curve(found.get(name))) is not None}
    settings |= curves
    treatment = str(found.get("Treatment", ""))
    if str(found.get("ConvertToGrayscale", "")).lower() == "true" or treatment == "Black & White":
        settings["ConvertToGrayscale"] = True
    left_out = []
    look = str(found.get("Look") or found.get("CameraProfile") or "")
    if look not in _USUAL_PROFILES and not (look == "Adobe Monochrome" and settings.get("ConvertToGrayscale")):
        left_out.append("camera profile")
    if any(_number(found.get(name)) for name in ("Temperature", "Tint", "IncrementalTemperature", "IncrementalTint")):
        left_out.append("white balance")
    if any(name in found for name in ("MaskGroupBasedCorrections", "GradientBasedCorrections", "CircularGradientBasedCorrections", "PaintBasedCorrections")):
        left_out.append("masks")
    if _number(found.get("GrainAmount")):
        left_out.append("grain")
    if _number(found.get("PostCropVignetteAmount")):
        left_out.append("vignette")
    if settings.get("ConvertToGrayscale") and any(settings.get(color) for _, _, color, _ in ZONES):
        left_out.append("part of the black-and-white toning")  # Nikon's engine takes the color away after grading
    where_only = re.compile(r"Hue$|Split$|Balance$|Blending$|^Sharpness$|^Texture$")  # these do nothing to colours on their own
    if not any(not where_only.search(name) for name in settings):
        raise ValueError("This preset does not change any colors, so there is nothing to convert" if len(found) > 1 else _UNREADABLE)
    title = found.get("Name")
    title = (title[0] if title else "") if isinstance(title, list) else title or ""
    return Preset(title.strip() or Path(filename).stem, settings, tuple(left_out))


# What Lightroom shows before any edit, its profile "Adobe Color", as a recipe. Fitted to Camera Raw's rendering of the
# chart (average difference ΔE2000 0.9) and checked on a photo from another Z7 (1.1), without Active D-Lighting.
ADOBE_COLOR = Settings(
    np.array([[0, 0], [12, 1], [28, 6], [48, 21], [72, 51], [100, 87], [130, 124], [160, 157], [190, 189], [216, 217], [238, 237], [255, 252.0]]),
    -4,
    np.array([[4, -5, 3], [11, 7, 2], [-5, 13, -3], [-9, 3, -9], [10, 4, -7], [2, -4, 3], [-3, -9, 4], [-4, -11, -1.0]]),
    np.array([[208, 1, -9], [128, 1, 27], [8, 1, 65.0]]),
)


@lru_cache(1)
def _palette() -> tuple[np.ndarray, np.ndarray]:
    """Colours to compare, and their weights: mostly soft ones, as in photos, and a few of every strong one."""
    random = np.random.default_rng(0)
    light = random.uniform(0, 100, 6000)
    tint = random.laplace(0, 14, (6000, 2)) * np.sqrt(np.clip(light / 50, 0.1, 1))[:, None]
    soft = lab_to_srgb(np.c_[light, tint])
    soft = soft[((soft >= 0) & (soft <= 1)).all(1)][:2000]
    axis = np.linspace(0.03, 0.97, 9)
    every = np.stack(np.meshgrid(axis, axis, axis, indexing="ij"), -1).reshape(-1, 3)
    return np.r_[soft, every], np.r_[np.ones(len(soft)), 0.3 * (1.2 - np.ptp(every, axis=1)) ** 2]


def convert(preset: Preset, progress: Callable[[float], None] = lambda share: None) -> Settings:
    """The recipe that comes closest to the preset. The same preset always gives the same recipe."""
    colors, weight = _palette()
    unedited = np.clip(Pixels(colors)(ADOBE_COLOR), 0, 1)
    target = np.clip(apply(unedited, preset.settings), 0, 1)
    return finished(solve(Goal(colors, target, weight), progress=progress))


def _sliders(settings: Settings) -> dict:
    """The same kinds of settings by Adobe's names. What they do differs, so the values do too."""
    found: dict = {"ToneCurvePV2012": settings.curve, "Saturation": settings.saturation}
    for band, values in zip(NAMES, settings.blender):
        found |= {f"{kind}Adjustment{band}": value for kind, value in zip(("Hue", "Saturation", "Luminance"), values)}
    for (_, *names), values in zip(ZONES, settings.grading):
        found |= dict(zip(names, values))
    return found


def as_preset(table: np.ndarray, progress: Callable[[float], None] = lambda share: None) -> dict:
    """Lightroom settings that come closest to a filter, given its table as in ``LookTables``."""
    colors, weight = _palette()
    neutral = np.clip(colors + look_up(to_neutral("color"), colors), 0, 1)
    goal = Goal(colors, neutral + look_up(table, neutral), weight)
    goal.pixels = lambda settings: apply(colors, _sliders(settings))
    return _sliders(finished(solve(goal, steps=12, progress=progress)))


def sharpness(preset: Preset) -> tuple[float, float, float]:
    """Sharpening, mid-range sharpening and clarity: Nikon's defaults plus what the preset adds."""
    texture, clarity = (float(preset.settings.get(name, 0)) / 100 for name in ("Texture", "Clarity2012"))
    return 2.0, float(np.clip(1 + 3 * texture, -5, 5)), float(np.clip(0.5 + 3 * clarity, -5, 5))
