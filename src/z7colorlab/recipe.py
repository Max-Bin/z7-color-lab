"""Flexible Color recipes: from plain numbers to NP3 files.

The curve block and the order of the grading zones follow picture-control-buddy
(MIT, Copyright (c) 2026 good-news-everyone), which checked them in NX Studio.
"""
from __future__ import annotations

import struct

import numpy as np

from .picture_control import _fixed_ascii, _record

TONE = ("contrast", "highlights", "shadows", "whites", "blacks")
BANDS = ("red", "orange", "yellow", "green", "cyan", "blue", "purple", "magenta")
ZONES = ("shadows", "midtones", "highlights")
_ZERO = 0x80


def _byte(value: float, limit: int = 100) -> int:
    return _ZERO + max(-limit, min(limit, round(float(value))))


def spline(points: np.ndarray, x: np.ndarray) -> np.ndarray:
    """The natural cubic spline NX Studio draws through curve ``points`` (x and y from 0 to 255)."""
    px, py = np.asarray(points, float).T
    step = np.diff(px)
    matrix, right = np.eye(len(px)), np.zeros(len(px))
    for i in range(1, len(px) - 1):
        matrix[i, i - 1 : i + 2] = step[i - 1], 2 * (step[i - 1] + step[i]), step[i]
        right[i] = 6 * ((py[i + 1] - py[i]) / step[i] - (py[i] - py[i - 1]) / step[i - 1])
    bend = np.linalg.solve(matrix, right)
    at = np.clip(np.searchsorted(px, x, "right") - 1, 0, len(px) - 2)
    a, b, h = (px[at + 1] - x) / step[at], (x - px[at]) / step[at], step[at]
    value = a * py[at] + b * py[at + 1] + ((a**3 - a) * bend[at] + (b**3 - b) * bend[at + 1]) * h * h / 6
    return np.clip(value, 0, 255)


def _curve_block(points: np.ndarray) -> bytes:
    points = np.clip(np.round(points), 0, 255).astype(int)
    table = np.round(spline(points, np.arange(257) * 255 / 256) * 32767 / 255).astype(">u2")
    head = bytes((0x49, 0x30, 0, 255, 0, 255, 1, 0, len(points))) + points.astype(np.uint8).tobytes()
    return head.ljust(64, b"\0") + table.tobytes()


def build_recipe(
    name: str = "",
    tone: dict[str, float] | None = None,
    curve: np.ndarray | None = None,
    saturation: float = 0,
    blender: np.ndarray | None = None,
    grading: np.ndarray | None = None,
    blending: float = 50,
    balance: float = 0,
    sharpness: tuple[float, float, float] = (0, 0, 0),
) -> bytes:
    """An NP3 file.

    ``tone`` holds the five tone sliders; ``curve`` (up to 20 points,
    x and y from 0 to 255) replaces them.
    ``blender`` is hue, chroma and brightness for each of the 8 bands, and ``grading`` is
    hue in degrees, chroma and brightness for each of the 3 zones. The rest run from -100 to 100.
    ``sharpness`` is sharpening, mid-range sharpening and clarity in steps of a quarter.
    """
    tone = tone or {}
    blender = np.zeros((8, 3)) if blender is None else np.asarray(blender)
    grading = np.zeros((3, 3)) if grading is None else np.asarray(grading)
    unused = {i: b"\xff\x04" for i in (0x800, 0x900, 0xA00, 0xB00, 0xE00, 0x1700, 0x1800)}
    unused |= {i: b"\xff\x01" for i in (0x500, 0xF00, 0x1000, 0x1100, 0x1200, 0x1300, 0x1400)}
    zones = b"".join(
        struct.pack(">H", 0x8000 | round(float(hue)) % 360) + bytes((_byte(max(0, chroma)), _byte(light))) for hue, chroma, light in grading
    )
    records = unused | {
        0x100: b"0310", 0x200: _fixed_ascii(name, 20), 0x300: b"\0\x20", 0x400: b"\0\0",
        0xC00: b"\xff\0", 0xD00: b"\xff\0", 0x1500: b"\xff\x0a",
        **{i: bytes((_byte(value * 4), 4)) for i, value in zip((0x600, 0x1600, 0x700), sharpness)},
        **{0x1900 + 0x100 * i: bytes((_byte(tone.get(key, 0)) if curve is None else 1, 1)) for i, key in enumerate(TONE)},
        0x1E00: bytes((_byte(saturation), 1)),
        0x1F00: bytes(_byte(v) for v in blender.ravel()) + b"\1\1\1\0",
        0x2000: zones + b"\1\1\1\0" + bytes((_byte(blending), 1, _byte(balance), 1)),
    }
    listed = sorted(records.items())
    if curve is not None:
        listed.append((2, _curve_block(curve)))  # the engine only finds it at the end
    return b"NCP\0" + b"".join(_record(i, v) for i, v in listed) + bytes(4)
