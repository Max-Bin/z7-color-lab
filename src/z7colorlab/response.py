"""What each Flexible Color setting does to a colour, measured from Nikon's engine.

``response.npz`` holds one colour table per setting and level, made by
scripts/measure_response.py. Settings are combined in the order that agreed best
with the engine: grading, color blender, saturation, tone curve. It is a close
guess, used to search for settings; the engine has the last word.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

import numpy as np

from .color_engine import srgb_to_lab
from .recipe import build_recipe, spline

LEVELS = (-100, -50, 50, 100)
HUES = 8  # grading directions, 45 degrees apart
_LUMA = np.array([0.299, 0.587, 0.114])
_YCC = np.array([[0.299, 0.587, 0.114], [-0.168736, -0.331264, 0.5], [0.5, -0.418688, -0.081312]])
_RGB = np.linalg.inv(_YCC)
_XYZ = np.linalg.inv(np.array([[0.4124564, 0.3575761, 0.1804375], [0.2126729, 0.7151522, 0.0721750], [0.0193339, 0.1191920, 0.9503041]]))
_WHITE = np.array([0.95047, 1.0, 1.08883])


@dataclass
class Settings:
    """One recipe as numbers; the curve points run from 0 to 255."""

    curve: np.ndarray = field(default_factory=lambda: np.array([[0.0, 0.0], [255.0, 255.0]]))
    saturation: float = 0.0
    blender: np.ndarray = field(default_factory=lambda: np.zeros((8, 3)))
    grading: np.ndarray = field(default_factory=lambda: np.zeros((3, 3)))  # hue in degrees, chroma, brightness

    def np3(self, name: str = "", sharpness: tuple[float, float, float] = (0, 0, 0)) -> bytes:
        return build_recipe(name, curve=self.curve, saturation=self.saturation, blender=self.blender, grading=self.grading, sharpness=sharpness)


def lab_to_srgb(lab: np.ndarray) -> np.ndarray:
    """Without limiting the result to 0..1."""
    middle = (lab[..., 0] + 16) / 116
    f = np.stack([middle + lab[..., 1] / 500, middle, middle - lab[..., 2] / 200], -1)
    linear = (np.where(f > 6 / 29, f**3, (116 * f - 16) * 27 / 24389) * _WHITE) @ _XYZ.T
    return np.where(linear <= 0.0031308, linear * 12.92, 1.055 * np.maximum(linear, 1e-9) ** (1 / 2.4) - 0.055)


def look_up(table: np.ndarray, colors: np.ndarray) -> np.ndarray:
    """Trilinear values of ``table`` (size³, ...) at ``colors`` (n, 3)."""
    size = round(len(table) ** (1 / 3))
    scaled = np.clip(colors, 0, 1) * (size - 1)
    cell = np.minimum(scaled.astype(np.int64), size - 2)
    part = (scaled - cell).T
    sides, first = (1 - part, part), cell[:, 0] * size * size + cell[:, 1] * size + cell[:, 2]
    result = 0
    for x, y, z in np.ndindex(2, 2, 2):
        weight = sides[x][0] * sides[y][1] * sides[z][2]
        result = result + table[first + x * size * size + y * size + z] * weight.reshape(-1, *[1] * (table.ndim - 1))
    return result


@lru_cache(1)
def _measured() -> dict[str, np.ndarray]:
    with np.load(Path(__file__).with_name("response.npz")) as data:
        return {name: data[name].astype(np.float32) for name in data.files}


def standard_colors(preview: np.ndarray) -> np.ndarray:
    """Colours of the untouched recipe, from those of the low-contrast one that previews are made with."""
    return np.clip(preview + look_up(_measured()["standard"], preview), 0, 1)


def _level(value: float) -> list[tuple[int, float]]:
    """Which measured levels to mix, and how much of each, for a setting."""
    if not value:
        return []
    near, far = (2, 3) if value > 0 else (1, 0)
    size = min(abs(value), 100) / 50
    return [(near, size)] if size <= 1 else [(near, 2 - size), (far, size - 1)]


class Pixels:
    """Predicts what settings make of a fixed set of standard colours."""

    def __init__(self, colors: np.ndarray):
        data = _measured()
        self.colors = np.asarray(colors, np.float64)
        self.blender = look_up(data["blender"], colors)  # n, 8 bands, 3 settings, 4 levels, (L, hue, log chroma)
        self.grading = look_up(data["grading"], colors)  # n, 3 zones, 8 hues, 2 levels, rgb
        self.light = look_up(data["light"], colors)  # n, 3 zones, 4 levels, rgb
        self.saturation = np.array([data["saturation"][0], data["saturation"][1], data["saturation"][2], data["saturation"][3]]) - 1

    def __call__(self, settings: Settings) -> np.ndarray:
        """sRGB from 0 to 1; not limited, so that a search still feels which way to go."""
        rgb = self.colors
        for zone, (hue, chroma, light) in enumerate(settings.grading):
            if chroma > 0:
                at = hue % 360 / 45
                first, part = int(at) % HUES, at - int(at)
                near = min(chroma, 50) / 50 if chroma <= 50 else 2 - chroma / 50
                for direction, share in ((first, 1 - part), ((first + 1) % HUES, part)):
                    rgb = rgb + share * near * self.grading[:, zone, direction, 0]
                    if chroma > 50:
                        rgb = rgb + share * (chroma / 50 - 1) * self.grading[:, zone, direction, 1]
            for level, amount in _level(light):
                rgb = rgb + amount * self.light[:, zone, level]
        if np.any(settings.blender):
            change = 0
            for band, setting in zip(*np.nonzero(settings.blender)):
                for level, amount in _level(settings.blender[band, setting]):
                    change = change + amount * self.blender[:, band, setting, level]
            lab = srgb_to_lab(np.clip(rgb, 0, 1))
            chroma = np.maximum((np.hypot(lab[:, 1], lab[:, 2]) + 1) * np.exp(change[:, 2]) - 1, 0)
            hue = np.arctan2(lab[:, 2], lab[:, 1]) + change[:, 1]
            rgb = lab_to_srgb(np.stack([lab[:, 0] + change[:, 0], chroma * np.cos(hue), chroma * np.sin(hue)], 1))
        if settings.saturation:
            factor = 1 + sum(amount * self.saturation[level] for level, amount in _level(settings.saturation))
            rgb = rgb @ (_YCC.T * [1, factor, factor] @ _RGB.T)
        luma = np.clip(rgb @ _LUMA, 0, 1)
        return rgb + (spline(settings.curve, luma * 255) / 255 - luma)[:, None]
