"""What a Lightroom preset does to colours, and the recipe that comes closest.

Adobe does not publish how its sliders work. The shapes here follow what they are known
to do; how strong each one is was measured on photos that Lightroom itself had rendered.
"""
from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Callable, Optional

import numpy as np

from .recipe import spline
from .response import Pixels, Settings, lab_to_srgb
from .solve import Goal, finished, solve

SUFFIXES = {".xmp", ".lrtemplate", ".dng"}

_LUMA = np.array([0.2126, 0.7152, 0.0722])
HUES = np.array([0, 30, 60, 120, 180, 240, 275, 310.0])  # red, orange, yellow, green, aqua, blue, purple, magenta
NAMES = ("Red", "Orange", "Yellow", "Green", "Aqua", "Blue", "Purple", "Magenta")
# Strength of each slider at 100.
STRENGTH = {
    "exposure": 1.5, "contrast": 0.12, "highlights": 0.2, "shadows": 0.07, "whites": 0.64, "blacks": 0.06, "clarity": 0.12,
    "dehaze": 0.09, "dehaze_saturation": 0.39, "saturation": 1.05, "vibrance": 1.87, "tint": 0.27, "colorful": 0.32,
}


def _decode(rgb):
    return np.where(rgb <= 0.04045, rgb / 12.92, ((np.maximum(rgb, 0) + 0.055) / 1.055) ** 2.4)


def _encode(rgb):
    return np.where(rgb <= 0.0031308, rgb * 12.92, 1.055 * np.maximum(rgb, 1e-9) ** (1 / 2.4) - 0.055)


def _expose(rgb: np.ndarray, stops: float) -> np.ndarray:
    """More light before the tone curve, which bends towards white."""
    light = np.clip(_decode(rgb), 0, 0.999)
    scene = -np.log1p(-light) * 2.0**stops
    return _encode(1 - np.exp(-scene))


def _bump(x, middle, width):
    return np.exp(-(((x - middle) / width) ** 2)) * np.clip(x / 0.06, 0, 1) * np.clip((1 - x) / 0.06, 0, 1)


def _hsv(rgb):
    top, low = rgb.max(-1), rgb.min(-1)
    spread = np.maximum(top - low, 1e-9)
    r, g, b = rgb.T
    hue = np.where(top == r, (g - b) / spread % 6, np.where(top == g, (b - r) / spread + 2, (r - g) / spread + 4)) * 60
    return hue, top, low


def _band_weights(hue: np.ndarray) -> np.ndarray:
    """How much each colour belongs to each of the eight bands; adds up to 1."""
    around = np.r_[HUES, 360]
    at = np.clip(np.searchsorted(around, hue % 360, "right") - 1, 0, 7)
    part = (hue % 360 - around[at]) / (around[at + 1] - around[at])
    part = part * part * (3 - 2 * part)
    weights = np.zeros((len(hue), 8))
    weights[np.arange(len(hue)), at] = 1 - part
    weights[np.arange(len(hue)), (at + 1) % 8] += part
    return weights


def _pure(hue: float) -> np.ndarray:
    return np.clip(np.abs((hue / 60 + np.array([0, 4, 2])) % 6 - 3) - 1, 0, 1)


def apply(colors: np.ndarray, s: dict, k: dict = STRENGTH) -> np.ndarray:
    """``colors`` as Lightroom shows them without edits, after the settings ``s`` (a plain dict of crs names)."""
    def v(name: str) -> float:
        return float(s.get(name, 0)) / 100

    rgb = _expose(colors, k["exposure"] * float(s.get("Exposure2012", 0))) if s.get("Exposure2012") else colors
    luma = np.clip(rgb @ _LUMA, 0, 1)
    contrast = v("Contrast2012") * k["contrast"] + v("Clarity2012") * k["clarity"] + v("Dehaze") * k["dehaze"]
    move = -contrast * np.sin(2 * np.pi * luma)
    move += v("Highlights2012") * k["highlights"] * _bump(luma, 0.72, 0.25) + v("Shadows2012") * k["shadows"] * _bump(luma, 0.27, 0.2)
    move += v("Whites2012") * k["whites"] * np.clip(luma, 0, 1) ** 3 * (1 if v("Whites2012") < 0 else np.clip((1 - luma) / 0.2, 0, 1))
    move += (v("Blacks2012") * k["blacks"] - v("Dehaze") * k["dehaze"] * 0.5) * (1 - luma) ** 5 * np.clip(luma / 0.05, 0, 1)
    new = np.clip(luma + move, 0, 1)
    ratio = new / np.maximum(luma, 1e-3)
    rgb = (1 - k["colorful"]) * (rgb + (new - luma)[:, None]) + k["colorful"] * rgb * ratio[:, None]
    rgb = np.clip(rgb, 0, 1)
    if any(s.get(f"{kind}Adjustment{n}") for kind in ("Hue", "Saturation", "Luminance") for n in NAMES):
        hue, top, low = _hsv(rgb)
        weights = _band_weights(hue)
        turn, color, light = (weights @ [v(f"{kind}Adjustment{n}") for n in NAMES] for kind in ("Hue", "Saturation", "Luminance"))
        vivid = (top - low) / np.maximum(top, 1e-6)
        angle = (hue + 30 * turn) / 60
        pure = np.clip(np.abs((angle[:, None] + np.array([0, 4, 2])) % 6 - 3) - 1, 0, 1)
        turned = low[:, None] + (top - low)[:, None] * pure
        turned += ((rgb - turned) @ _LUMA)[:, None]
        grey = (turned @ _LUMA)[:, None]
        rgb = grey + (turned - grey) * (1 + color)[:, None]
        rgb = rgb * (1 + 0.5 * light * np.sqrt(vivid))[:, None]
    amount = v("Saturation") * k["saturation"] + v("Dehaze") * k["dehaze_saturation"]
    grey = (rgb @ _LUMA)[:, None]
    vivid = np.ptp(rgb, axis=1) / np.maximum(rgb.max(1), 1e-6)
    rgb = grey + (rgb - grey) * (1 + amount + v("Vibrance") * k["vibrance"] * (1 - vivid))[:, None]
    luma = np.clip(rgb @ _LUMA, 0, 1)
    if s.get("ConvertToGrayscale"):
        hue, top, low = _hsv(np.clip(rgb, 0, 1))
        mixer = _band_weights(hue) @ [v(f"GrayMixer{n}") for n in NAMES]
        luma = np.clip(luma * (1 + mixer * np.sqrt((top - low) / np.maximum(top, 1e-6))), 0, 1)
        rgb = np.repeat(luma[:, None], 3, 1)
    shift = luma ** (2.0 ** (-v("SplitToningBalance")))  # the balance decides how far down highlights reach
    zones = (("SplitToningShadowHue", "SplitToningShadowSaturation", "ColorGradeShadowLum", (1 - shift) ** 2),
             ("ColorGradeMidtoneHue", "ColorGradeMidtoneSat", "ColorGradeMidtoneLum", 4 * shift * (1 - shift)),
             ("SplitToningHighlightHue", "SplitToningHighlightSaturation", "ColorGradeHighlightLum", shift**2),
             ("ColorGradeGlobalHue", "ColorGradeGlobalSat", "ColorGradeGlobalLum", np.ones_like(luma)))
    for hue_name, saturation, light, weight in zones:
        if s.get(saturation):
            tint = _pure(float(s.get(hue_name, 0)))
            tint = tint - tint @ _LUMA
            rgb = rgb + v(saturation) * k["tint"] * (weight * np.sqrt(np.clip(4 * luma * (1 - luma), 0, 1)))[:, None] * tint
        if s.get(light):
            rgb = rgb + 0.2 * v(light) * (weight * np.clip(4 * luma * (1 - luma), 0, 1))[:, None]
    return _curves(np.clip(rgb, 0, 1), s)


def _curves(rgb: np.ndarray, s: dict) -> np.ndarray:
    regions = [float(s.get(f"Parametric{name}", 0)) / 100 for name in ("Shadows", "Darks", "Lights", "Highlights")]
    if any(regions):
        low, middle, high = (float(s.get(f"Parametric{name}Split", at)) / 100 for name, at in (("Shadow", 25), ("Midtone", 50), ("Highlight", 75)))
        ends = (0, low, middle, high, 1)
        move = sum(0.12 * amount * np.exp(-(((rgb - (a + b) / 2) / (0.75 * (b - a) + 0.05)) ** 2)) for amount, a, b in zip(regions, ends, ends[1:]))
        rgb = np.clip(rgb + move * np.clip(4 * rgb * (1 - rgb), 0, 1), 0, 1)
    for name, channels in (("", (0, 1, 2)), ("Red", (0,)), ("Green", (1,)), ("Blue", (2,))):
        points = s.get(f"ToneCurvePV2012{name}")
        if points is not None:
            rgb = rgb.copy()
            for channel in channels:
                rgb[:, channel] = spline(points, rgb[:, channel] * 255) / 255
    return rgb


@dataclass(frozen=True)
class Preset:
    name: str
    settings: dict
    left_out: tuple[str, ...]  # what a recipe cannot do, in words for the user


_CURVES = tuple(f"ToneCurvePV2012{name}" for name in ("", "Red", "Green", "Blue"))
_NUMBERS = (
    {f"{name}2012" for name in ("Exposure", "Contrast", "Highlights", "Shadows", "Whites", "Blacks", "Clarity")}
    | {"Dehaze", "Texture", "Vibrance", "Saturation", "Sharpness", "SplitToningBalance"}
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
    settings: dict = {name: _number(found[name]) for name in _NUMBERS if _number(found.get(name))}
    if not any(name.endswith("2012") for name in found):  # made before 2012, with other sliders and other starting points
        old = {name: _number(found[name]) for name in ("Exposure", "Brightness", "Contrast", "Shadows", "FillLight", "HighlightRecovery", "Clarity") if name in found}
        older = {
            "Exposure2012": old.get("Exposure", 0) + (old.get("Brightness", 50) - 50) / 100, "Contrast2012": old.get("Contrast", 25) - 25,
            "Blacks2012": 5 - old.get("Shadows", 5), "Shadows2012": old.get("FillLight", 0), "Highlights2012": -old.get("HighlightRecovery", 0),
            "Clarity2012": old.get("Clarity", 0) / 2,
        }
        settings |= {name: value for name, value in older.items() if value}
        found.setdefault("ToneCurvePV2012", found.get("ToneCurve"))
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
    where_only = re.compile(r"Hue$|Split$|Balance$|^Sharpness$|^Texture$")  # these do nothing to colours on their own
    if not any(not where_only.search(name) for name in settings):
        raise ValueError("This preset does not change any colors, so there is nothing to convert" if len(found) > 1 else _UNREADABLE)
    title = found.get("Name")
    title = (title[0] if title else "") if isinstance(title, list) else title or ""
    return Preset(title.strip() or Path(filename).stem, settings, tuple(left_out))


# What Lightroom shows before any edit, its profile "Adobe Color", as a recipe: fitted to eight photos and
# checked on others, where the average difference was ΔE2000 1.2 to 1.5 by day and 3.7 by night.
ADOBE_COLOR = Settings(
    np.array([[0, 4], [12, 9], [28, 16], [48, 32], [72, 60], [100, 93], [130, 130], [160, 164], [190, 197], [216, 221], [238, 241], [255, 255.0]]),
    -18,
    np.array([[7, -15, 8], [21, -1, 9], [-4, 2, 5], [-19, 0, 13], [-4, -12, 6], [-6, -7, 13], [-3, -2, 4], [0, -6, 2.0]]),
    np.array([[246, 2, -57], [25, 2, -69], [257, 1, 13.0]]),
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


def sharpness(preset: Preset) -> tuple[float, float, float]:
    """Sharpening, mid-range sharpening and clarity: Nikon's defaults plus what the preset adds."""
    texture, clarity = (float(preset.settings.get(name, 0)) / 100 for name in ("Texture", "Clarity2012"))
    return 2.0, float(np.clip(1 + 3 * texture, -5, 5)), float(np.clip(0.5 + 3 * clarity, -5, 5))
