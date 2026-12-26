"""What Lightroom's sliders do to colours, from measurements.

Adobe does not publish how its sliders work. A chart with thousands of colours was rendered by
Camera Raw, the engine inside Lightroom, once for every slider position listed here, and
``camera_raw.npz`` holds how each position moved the colours. ``scripts/measure_camera_raw.py``
makes that file. Colours are sRGB from 0 to 1, as Camera Raw shows them with "Adobe Color".
"""
from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Callable

import numpy as np

from .color_engine import srgb_to_lab
from .recipe import spline
from .response import lab_to_srgb, look_up

NAMES = ("Red", "Orange", "Yellow", "Green", "Aqua", "Blue", "Purple", "Magenta")
STOPS = (-3, -2, -1, -0.5, 0, 0.5, 1, 2, 3)
TURNS = 60  # degrees between the measured hues of color grading
BLENDINGS, BALANCES = (0, 50, 100), (-100, -50, 0, 50, 100)
TONE = ("Contrast2012", "Highlights2012", "Shadows2012", "Whites2012", "Blacks2012", "Clarity2012", "Dehaze")
REGIONS = ("Shadows", "Darks", "Lights", "Highlights")
ZONES = (
    ("S", "SplitToningShadowHue", "SplitToningShadowSaturation", "ColorGradeShadowLum"),
    ("M", "ColorGradeMidtoneHue", "ColorGradeMidtoneSat", "ColorGradeMidtoneLum"),
    ("H", "SplitToningHighlightHue", "SplitToningHighlightSaturation", "ColorGradeHighlightLum"),
    ("G", "ColorGradeGlobalHue", "ColorGradeGlobalSat", "ColorGradeGlobalLum"),
)
# Curves bend wide-gamut channels, not those of sRGB.
_WIDE = np.array([[0.5293, 0.3301, 0.1406], [0.0983, 0.8735, 0.0282], [0.0169, 0.1177, 0.8654]])
_NARROW = np.linalg.inv(_WIDE)
# The curves inside the profiles "Adobe Color" and "Adobe Monochrome"; a preset's own main curve comes before them.
_PROFILE_CURVE = np.array([[0, 0], [22, 16], [40, 35], [127, 127], [224, 230], [240, 246], [255, 255.0]])
_GREY_CURVE = np.array([[0, 0], [64, 56], [128, 128], [192, 197], [255, 255.0]])


def decode(rgb: np.ndarray) -> np.ndarray:
    return np.where(rgb <= 0.04045, rgb / 12.92, ((np.maximum(rgb, 0) + 0.055) / 1.055) ** 2.4)


def encode(light: np.ndarray) -> np.ndarray:
    return np.where(light <= 0.0031308, light * 12.92, 1.055 * np.maximum(light, 1e-9) ** (1 / 2.4) - 0.055)


@lru_cache(1)
def _tables() -> dict[str, np.ndarray]:
    with np.load(Path(__file__).with_name("camera_raw.npz")) as file:
        return {name: file[name].astype(np.float32) for name in file.files}


def to_neutral(profile: str) -> np.ndarray:
    """The table from Camera Raw's rendering of a photo, "plain" or with Adobe "color", to Nikon's neutral one."""
    return _tables()[f"nikon_{profile}"]


def _slider(name: str, value: float) -> np.ndarray:
    """The table for a slider measured at 50 and 100: a parabola through zero and both."""
    share = min(abs(value), 100) / 100
    sign = "-" if value < 0 else ""
    tables = _tables()
    return share * (4 - 4 * share) * tables[f"{name}_{sign}50"] + share * (2 * share - 1) * tables[f"{name}_{sign}100"]


def _step(rgb: np.ndarray, table) -> np.ndarray:
    return np.clip(rgb + look_up(table, rgb), 0, 1)


def _expose(rgb: np.ndarray, stops: float) -> np.ndarray:
    stops = float(np.clip(stops, STOPS[0], STOPS[-1]))
    at = int(np.clip(np.searchsorted(STOPS, stops) - 1, 0, len(STOPS) - 2))
    part = (stops - STOPS[at]) / (STOPS[at + 1] - STOPS[at])
    tables = _tables()
    return _step(rgb, sum(weight * tables[f"Exposure_{stop:g}"] for stop, weight in ((STOPS[at], 1 - part), (STOPS[at + 1], part)) if stop))


def _color_mixer(rgb: np.ndarray, s: dict) -> np.ndarray:
    moves = [_slider(name, s[name]) for kind in ("Hue", "Saturation", "Luminance") for band in NAMES if s.get(name := f"{kind}Adjustment{band}")]
    if not moves:
        return rgb
    light, turn, color = look_up(sum(moves), rgb).T
    lab = srgb_to_lab(rgb)
    chroma = np.maximum((np.hypot(lab[:, 1], lab[:, 2]) + 1) * np.exp(color) - 1, 0)
    hue = np.arctan2(lab[:, 2], lab[:, 1]) + turn
    return np.clip(lab_to_srgb(np.stack([lab[:, 0] + light, chroma * np.cos(hue), chroma * np.sin(hue)], 1)), 0, 1)


def _black_and_white(rgb: np.ndarray, s: dict) -> np.ndarray:
    table = _tables()["Gray"] + sum(_slider(name, s[name]) for band in NAMES if s.get(name := f"GrayMixer{band}"))
    grey = np.clip(rgb + look_up(table, rgb), 0, 1).mean(1)
    return np.repeat(grey[:, None], 3, 1)


def _zone_weight(zone: int, blending: float, balance: float, light: np.ndarray) -> np.ndarray:
    """How strongly one zone of color grading reaches each lightness (0 to 100)."""
    weights = _tables()["zones"][zone]
    at, over = min(int(blending / 50), 1), min(int((balance + 100) / 50), 3)
    part, share = blending / 50 - at, (balance + 100) / 50 - over
    rows = (1 - share) * weights[at : at + 2, over] + share * weights[at : at + 2, over + 1]
    profile = (1 - part) * rows[0] + part * rows[1]
    return np.interp(light, np.linspace(2, 98, len(profile)), profile)


def _grade(rgb: np.ndarray, s: dict) -> np.ndarray:
    """Color grading: measured at the usual blending and balance, corrected with the zones' reach for others."""
    blending = float(np.clip(s.get("ColorGradeBlending", 50), 0, 100))
    balance = float(np.clip(s.get("SplitToningBalance", 0), -100, 100))
    tables, moved, total = _tables(), 0, 0
    middle = (rgb.mean(1) + (rgb.max(1) + rgb.min(1)) / 2) / 2
    light = srgb_to_lab(np.repeat(middle[:, None], 3, 1))[:, 0]
    for index, (zone, hue_name, color_name, light_name) in enumerate(ZONES):
        color, lift = float(s.get(color_name, 0)), float(s.get(light_name, 0))
        if not color and not lift:
            continue
        at, part = divmod(float(s.get(hue_name, 0)) % 360 / TURNS, 1)
        near, far = int(at) * TURNS, (int(at) + 1) * TURNS % 360

        def change(z: str) -> np.ndarray:
            tint = color / 50 * ((1 - part) * tables[f"tint{z}_{near}"] + part * tables[f"tint{z}_{far}"]) if color else 0
            return tint + (_slider(f"light{z}", lift) if lift else 0)

        total = total + change(zone)
        if zone != "G" and (blending != 50 or balance):
            reach = _zone_weight(index, blending, balance, light) - _zone_weight(index, 50, 0, light)
            moved = moved + reach[:, None] * look_up(change("G"), rgb)
    return np.clip(rgb + moved + look_up(total, rgb), 0, 1) if np.ndim(total) else rgb


def _bend_light(rgb: np.ndarray, bend: Callable[[np.ndarray], np.ndarray]) -> np.ndarray:
    """A main curve bends the strongest and the weakest channel; the one between keeps its place, so hues stay."""
    top, low = rgb.max(1), rgb.min(1)
    new_top, new_low = bend(top), bend(low)
    return new_low[:, None] + (rgb - low[:, None]) / np.maximum(top - low, 1e-6)[:, None] * (new_top - new_low)[:, None]


def _curves(rgb: np.ndarray, s: dict) -> np.ndarray:
    splits = [float(s.get(f"Parametric{name}Split", at)) / 100 for name, at in (("Shadow", 25), ("Midtone", 50), ("Highlight", 75))]
    regions = [_slider(f"Parametric{name}", s[f"Parametric{name}"]) for name in REGIONS if s.get(f"Parametric{name}")]
    if regions:  # measured with the usual splits; others move the colours to where those would be
        seen = np.interp(rgb, [0, *np.maximum.accumulate(splits), 1], [0, 0.25, 0.5, 0.75, 1])
        rgb = np.clip(rgb + look_up(sum(regions), seen), 0, 1)
    names = [f"ToneCurvePV2012{name}" for name in ("", "Red", "Green", "Blue")]
    if not any(name in s for name in names):
        return rgb
    wide = encode(np.clip(decode(rgb) @ _WIDE.T, 0, 1))
    if names[0] in s:
        steps = np.linspace(0, 1, 2049)
        own = np.clip(spline(np.asarray(s[names[0]], float), steps * 255) / 255, 0, 1)
        profile = spline(_GREY_CURVE if s.get("ConvertToGrayscale") else _PROFILE_CURVE, steps * 255) / 255
        for start, end in ((profile, steps), (steps, own), (steps, profile)):
            wide = np.clip(_bend_light(wide, lambda light: np.interp(light, start, end)), 0, 1)
    for channel, name in enumerate(names[1:]):
        if name in s:
            wide[:, channel] = np.clip(spline(np.asarray(s[name], float), wide[:, channel] * 255) / 255, 0, 1)
    return np.clip(encode(np.clip(decode(wide) @ _NARROW.T, 0, 1)), 0, 1)


def apply(colors: np.ndarray, s: dict) -> np.ndarray:
    """``colors`` as Lightroom shows them without edits, after the settings ``s`` (a plain dict of crs names)."""
    rgb = np.clip(np.asarray(colors, float), 0, 1)
    if s.get("Exposure2012"):
        rgb = _expose(rgb, s["Exposure2012"])
    for name in TONE:
        if s.get(name):
            rgb = _step(rgb, _slider(name, s[name]))
    if s.get("ConvertToGrayscale"):
        rgb = _black_and_white(rgb, s)
    else:
        rgb = _color_mixer(rgb, s)
        for name in ("Vibrance", "Saturation"):
            if s.get(name):
                rgb = _step(rgb, _slider(name, s[name]))
    return _grade(_curves(rgb, s), s)
