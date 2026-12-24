"""Guess the look of pictures whose originals are unknown.

The pictures' tones and colours are compared with those of the user's own unfiltered
photos. Subjects differ, so a difference only counts as far as it exceeds what is usual
between photos, and only looks that resemble known filters are considered.
"""
from __future__ import annotations

from functools import lru_cache
from pathlib import Path

import numpy as np

from .color_engine import srgb_to_lab
from .response import lab_to_srgb, look_up

_TONES = np.array([0.01, 0.05, 0.15, 0.3, 0.5, 0.7, 0.85, 0.95, 0.99])
_BANDS = 8
# How much each statistic usually varies from photo to photo, whatever the look.
_USUAL = np.r_[6, 9, 12, 15, 17, 17, 15, 12, 9, np.full(8, 7), 7, 14, np.tile([8, 9, 16], _BANDS)].astype(float)
# Depth of the blacks, colourfulness and the hues of reds and oranges tell looks apart best. In blind tests
# this much variation between five samples meant different looks 97 times out of 100.
_TELLING, _MIXED = [0, 1, 17, 18, 19, 22], 1.2


def statistics(colors: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Tones, casts from dark to light, colourfulness, and hue, chroma and lightness of each colour band.

    The second array tells which of them the picture shows at all.
    """
    lab = srgb_to_lab(np.clip(colors, 0, 1))
    light, chroma, hue = lab[:, 0], np.hypot(lab[:, 1], lab[:, 2]), np.arctan2(lab[:, 2], lab[:, 1])
    order = light.argsort()
    values = [*light[order][(_TONES * (len(order) - 1)).astype(int)]]
    for quarter in np.array_split(order, 4):
        values += [lab[quarter, 1].mean(), lab[quarter, 2].mean()]
    values += [chroma.mean(), np.quantile(chroma, 0.9)]
    seen = [1.0] * len(values)
    for band in range(_BANDS):
        away = (hue - np.radians(30 + 45 * band) + np.pi) % (2 * np.pi) - np.pi
        weight = np.exp(-((away / 0.45) ** 2)) * np.clip((chroma - 4) / 8, 0, 1)
        total = weight.sum()
        there = total > 0.01 * len(light)
        values += [(weight * away).sum() / total * 40, (weight * chroma).sum() / total, (weight * light).sum() / total] if there else [0, 0, 0]
        seen += [float(there)] * 3
    return np.array(values), np.array(seen)


def _summary(images: list[np.ndarray]) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    values, seen = (np.array(part) for part in zip(*map(statistics, images)))
    count = seen.sum(0)
    return (values * seen).sum(0) / np.maximum(count, 1), count, values, seen


def mixed(samples: list[np.ndarray]) -> bool:
    """Whether the pictures look too different to share one style."""
    if len(samples) < 3:
        return False
    mean, count, values, seen = _summary(samples)
    apart = (((values - mean) / _USUAL) ** 2 * seen).sum(0) / np.maximum(count - 1, 1)
    return bool(apart[_TELLING].mean() > _MIXED)


@lru_cache(1)
def _known() -> tuple[np.ndarray, np.ndarray]:
    with np.load(Path(__file__).with_name("styles.npz")) as data:
        return data["mean"].astype(np.float32), data["parts"].astype(np.float32)


def find_look(photos: list[np.ndarray], samples: list[np.ndarray], steps: int = 8) -> np.ndarray:
    """A colour table (change per colour of the preview rendering) that gives ``photos`` the samples' statistics."""
    mean, parts = _known()
    size = len(parts)
    wanted, count, _, _ = _summary(samples)
    ends = np.cumsum([len(photo) for photo in photos])[:-1]
    colors = np.concatenate(photos)
    base = colors + look_up(mean, colors)
    moves = look_up(parts.transpose(1, 0, 2).reshape(len(mean), -1), colors).reshape(len(colors), size, 3)

    def misses(amounts: np.ndarray) -> np.ndarray:
        now, shown, _, _ = _summary(np.split(base + np.einsum("nkc,k->nc", moves, amounts), ends))
        usual = _USUAL * np.sqrt(1 / np.maximum(count, 0.01) + 1 / np.maximum(shown, 0.01))
        return np.r_[(now - wanted) / usual * (count > 0) * (shown > 0), amounts]

    amounts, damping = np.zeros(size), 1.0
    now = misses(amounts)
    for _ in range(steps):
        before = now @ now
        jacobian = np.stack([(misses(amounts + 0.15 * one) - now) / 0.15 for one in np.eye(size)], 1)
        for _ in range(5):
            move = np.linalg.solve(jacobian.T @ jacobian + damping * np.eye(size), -jacobian.T @ now)
            after = misses(amounts + move)
            if after @ after < before:
                amounts, now, damping = amounts + move, after, damping / 4
                break
            damping *= 4
        if before - now @ now < 0.01 * before:
            break
    return mean + np.einsum("kgc,k->gc", parts, amounts)


def keep_skin(colors: np.ndarray, target: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """``target`` with natural skin colours, and how much each colour looks like skin, from 0 to 1."""
    old, new = srgb_to_lab(np.clip(colors, 0, 1)), srgb_to_lab(np.clip(target, 0, 1))
    hue, chroma = np.arctan2(old[:, 2], old[:, 1]), np.hypot(old[:, 1], old[:, 2])
    skin = np.exp(-(((np.degrees(hue) - 50) / 20) ** 2)) * np.clip((chroma - 8) / 8, 0, 1) * np.clip((55 - chroma) / 15, 0, 1) * np.clip((old[:, 0] - 20) / 15, 0, 1)
    turn = (np.arctan2(new[:, 2], new[:, 1]) - hue + np.pi) % (2 * np.pi) - np.pi
    kept_hue = hue + np.clip(turn, -0.1, 0.1)
    kept_chroma = np.clip(np.hypot(new[:, 1], new[:, 2]), 0.75 * chroma, 1.25 * chroma)
    kept = lab_to_srgb(np.stack([new[:, 0], kept_chroma * np.cos(kept_hue), kept_chroma * np.sin(kept_hue)], 1))
    return target + (np.clip(kept, 0, 1) - target) * skin[:, None], skin
