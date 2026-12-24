"""Search for the recipe that turns one set of colours into another."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, Optional

import numpy as np

from .color_engine import srgb_to_lab
from .recipe import spline
from .response import Pixels, Settings

KNOTS = np.array([0, 12, 28, 48, 72, 100, 130, 160, 190, 216, 238, 255.0])  # curve points, closer in the dark
_CURVE = len(KNOTS)
SIZE = _CURVE + 1 + 24 + 9
_STRAIGHT = np.diff(KNOTS, prepend=0) / 255
_STEPS = np.r_[np.full(_CURVE, 0.004), np.full(SIZE - _CURVE, 2.0)]
# How strongly each setting is held at zero: gently, so that only settings that help are used.
_HOLD = np.r_[np.zeros(_CURVE), 0.004, np.tile([0.010, 0.006, 0.008], 8), np.full(6, 0.012), np.full(3, 0.006)]
_SMOOTH, _ALIKE = 6.0, 0.012
_ROBUST = 6.0  # colour differences well above this count less: retouched or badly placed spots


def to_settings(x: np.ndarray) -> Settings:
    a, b = x[_CURVE + 25 : _CURVE + 31].reshape(2, 3)
    heights = np.clip(np.cumsum(x[:_CURVE]), 0, 1) * 255
    return Settings(
        np.stack([KNOTS, heights], 1), float(x[_CURVE]), x[_CURVE + 1 : _CURVE + 25].reshape(8, 3).copy(),
        np.stack([np.degrees(np.arctan2(b, a)) % 360, np.hypot(a, b), x[_CURVE + 31 :]], 1),
    )


def finished(x: np.ndarray) -> Settings:
    """Whole numbers, as an NP3 file holds them, and a curve that never turns back."""
    settings = to_settings(x)
    heights = settings.curve[:, 1]
    while np.diff(spline(np.stack([KNOTS, np.round(heights)], 1), np.arange(256.0))).min() < 0:
        inner = (heights[:-2] + 2 * heights[1:-1] + heights[2:]) / 4
        heights = np.r_[heights[0], inner, heights[-1]]
    settings.curve = np.stack([KNOTS, np.round(heights)], 1)
    settings.saturation = round(settings.saturation)
    settings.blender, settings.grading = np.round(settings.blender), np.round(settings.grading)
    return settings


def start() -> np.ndarray:
    return np.r_[_STRAIGHT, np.zeros(SIZE - _CURVE)]


@dataclass
class Goal:
    """Colours to reach. ``correction`` is what the engine did beyond the prediction."""

    colors: np.ndarray  # standard rendering, 0 to 1
    target: np.ndarray
    weight: np.ndarray
    correction: np.ndarray | float = 0.0

    def __post_init__(self):
        self.pixels = Pixels(self.colors)
        self.lab = srgb_to_lab(np.clip(self.target, 0, 1))
        chroma = np.hypot(self.lab[:, 1], self.lab[:, 2])
        unit = self.lab[:, 1:] / np.maximum(chroma, 1e-6)[:, None]
        # Differences in lightness, chroma and hue, scaled much like ΔE2000.
        self.along = unit / (1 + 0.045 * chroma)[:, None]
        self.across = np.stack([-unit[:, 1], unit[:, 0]], 1) / (1 + 0.015 * chroma)[:, None]
        self.scale = np.sqrt(self.weight / self.weight.sum())

    def predict(self, settings: Settings) -> np.ndarray:
        return self.pixels(settings) + self.correction

    def misses(self, settings: Settings) -> np.ndarray:
        rgb = self.predict(settings)
        difference = srgb_to_lab(np.clip(rgb, 0, 1)) - self.lab
        parts = np.stack([difference[:, 0], (difference[:, 1:] * self.along).sum(1), (difference[:, 1:] * self.across).sum(1)], 1)
        size = np.sqrt((parts * parts).sum(1))
        eased = np.sqrt(_ROBUST**2 * np.log1p((size / _ROBUST) ** 2)) / np.maximum(size, 1e-6)
        beyond = 20 * (rgb - np.clip(rgb, 0, 1)) * (np.abs(rgb - 0.5) > 0.55)  # nothing far outside the range
        return np.concatenate([(parts * (eased * self.scale)[:, None]).ravel(), (beyond * self.scale[:, None]).ravel()])


def solve(
    goal: Goal, x: Optional[np.ndarray] = None, limits: Optional[np.ndarray] = None, stay: float = 0.0,
    steps: int = 25, progress: Callable[[float], None] = lambda share: None,
) -> np.ndarray:
    """Levenberg-Marquardt. ``limits`` caps each setting; ``stay`` keeps the result near the given ``x``."""
    x = start() if x is None else x.copy()
    anchor = x.copy()
    top = np.r_[np.full(_CURVE, 1.0), np.full(SIZE - _CURVE, 100.0)] if limits is None else limits
    bottom = np.r_[np.zeros(_CURVE), -top[_CURVE:]]
    widths = np.maximum(np.diff(KNOTS, prepend=-12) / 255, 0.02)

    def misses(v: np.ndarray) -> np.ndarray:
        bend = np.diff(v[1:_CURVE] / widths[1:])  # changes of slope
        bands = v[_CURVE + 1 : _CURVE + 25].reshape(8, 3)
        return np.concatenate([
            goal.misses(to_settings(v)), _SMOOTH * 0.05 * bend, _HOLD * v,
            _ALIKE * (bands - np.roll(bands, 1, 0)).ravel() / 2, stay * (v - anchor) / _STEPS,
            [5 * (v[:_CURVE].sum() - 1)],  # white stays white unless the picture says otherwise
        ])

    damping, now = 1e-2, misses(x)
    cost = now @ now
    for step in range(steps):
        progress(step / steps)
        jacobian = np.empty((len(now), SIZE))
        for i in range(SIZE):
            ahead, size = x.copy(), _STEPS[i] if x[i] + _STEPS[i] <= top[i] else -_STEPS[i]
            ahead[i] += size
            jacobian[:, i] = (misses(ahead) - now) / size
        square, slope = jacobian.T @ jacobian, jacobian.T @ now
        free = ~((x <= bottom) & (slope > 0) | (x >= top) & (slope < 0))
        before = cost
        for _ in range(8):
            damped = square + damping * np.diag(np.maximum(np.diag(square), 1e-5 * np.diag(square).max()))
            move = np.zeros(SIZE)
            move[free] = np.linalg.solve(damped[np.ix_(free, free)], -slope[free])
            candidate = np.clip(x + move, bottom, top)
            after = misses(candidate)
            if after @ after < cost:
                x, now, cost, damping = candidate, after, after @ after, max(damping / 4, 1e-6)
                break
            damping *= 4
        if before - cost < 1e-3 * before:
            break
    return x
