"""Measure every Flexible Color setting with Nikon's engine and write src/z7colorlab/response.npz.

About ten minutes; finished renderings are kept in WORK, so it can be stopped and continued.
Usage: measure_response.py WORK
"""
from __future__ import annotations

import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np
import rawpy
import tifffile

from z7colorlab.chart import build_chart
from z7colorlab.color_engine import srgb_to_lab
from z7colorlab.looks import NEUTRAL
from z7colorlab.nikon_engine import NikonEngine
from z7colorlab.recipe import build_recipe
from z7colorlab.response import LEVELS
from z7colorlab.studio import SAMPLE

SIZE, CELL, AROUND = 13, 12, 2


def flat_points(image: np.ndarray) -> np.ndarray:
    """The flattest pixel of every cell. Lens correction bends the chart, so patches are found, not computed."""
    height, width = image.shape[:2]
    reach = AROUND + 1
    window = np.lib.stride_tricks.sliding_window_view
    values = image.astype(np.float32) / 65535
    high = window(window(values, 2 * reach + 1, 0).max(-1), 2 * reach + 1, 1).max(-1)
    low = window(window(values, 2 * reach + 1, 0).min(-1), 2 * reach + 1, 1).min(-1)
    spread = (high - low).max(-1)
    rows, columns = spread.shape[0] // CELL, spread.shape[1] // CELL
    cells = spread[: rows * CELL, : columns * CELL].reshape(rows, CELL, columns, CELL).transpose(0, 2, 1, 3).reshape(rows * columns, -1)
    best = cells.argmin(1)
    y = np.repeat(np.arange(rows), columns) * CELL + best // CELL + reach
    x = np.tile(np.arange(columns), rows) * CELL + best % CELL + reach
    keep = cells.min(1) < 0.012
    return np.stack([y[keep], x[keep]], 1)


def recipes() -> dict[str, bytes]:
    result = {"standard": NEUTRAL}
    for value in LEVELS:
        result[f"sat_{value}"] = build_recipe(saturation=value)
        for band, setting in np.ndindex(8, 3):
            blender = np.zeros((8, 3))
            blender[band, setting] = value
            result[f"bl_{band}_{setting}_{value}"] = build_recipe(blender=blender)
        for zone in range(3):
            grading = np.zeros((3, 3))
            grading[zone, 2] = value
            result[f"gl_{zone}_{value}"] = build_recipe(grading=grading)
    for zone, hue, chroma in ((z, h, c) for z in range(3) for h in range(0, 360, 45) for c in (50, 100)):
        grading = np.zeros((3, 3))
        grading[zone] = hue, chroma, 0
        result[f"gr_{zone}_{hue}_{chroma}"] = build_recipe(grading=grading)
    return result


def corners(colors: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    scaled = colors * (SIZE - 1)
    cell = np.minimum(scaled.astype(np.int64), SIZE - 2)
    part = scaled - cell
    grid = list(np.ndindex(2, 2, 2))
    return np.stack([(cell + c) @ (SIZE * SIZE, SIZE, 1) for c in grid], 1), np.stack([np.prod(np.where(c, part, 1 - part), 1) for c in grid], 1)


def fit_tables(colors: np.ndarray, values: np.ndarray, weight: np.ndarray, smooth: float = 0.02) -> np.ndarray:
    """Smooth tables (SIZE³, k) through values (n, k)."""
    entries, shares = corners(colors)
    count = SIZE**3
    design = np.zeros((len(colors), count))
    np.put_along_axis(design, entries, shares, 1)
    matrix = design.T @ (design * weight[:, None])
    index = np.arange(count).reshape(SIZE, SIZE, SIZE)
    for axis in range(3):
        line = np.moveaxis(index, axis, 0)
        bend = np.zeros((line[1:-1].size, count))
        rows = np.arange(len(bend))
        for part, factor in ((line[:-2], 1), (line[1:-1], -2), (line[2:], 1)):
            bend[rows, part.ravel()] = factor
        matrix += smooth * bend.T @ bend
    matrix.flat[:: count + 1] += 1e-6
    return np.linalg.solve(matrix, design.T @ (values * weight[:, None]))


def polar(colors: np.ndarray) -> np.ndarray:
    lab = srgb_to_lab(np.clip(colors, 0, 1))
    return np.stack([lab[:, 0], np.arctan2(lab[:, 2], lab[:, 1]), np.log(np.hypot(lab[:, 1], lab[:, 2]) + 1)], 1)


def main() -> None:
    work = Path(sys.argv[1])
    work.mkdir(parents=True, exist_ok=True)
    chart, places, engine = work / "chart.NEF", work / "_points.npy", NikonEngine()
    if not chart.is_file():
        with rawpy.imread(str(SAMPLE)) as raw:
            balance = raw.camera_whitebalance
        build_chart(SAMPLE, chart, (balance[0] / balance[1], balance[2] / balance[1]), light_and_dark=True)

    def measure(name: str, np3: bytes) -> np.ndarray:
        saved = work / f"{name}.npy"
        if not saved.is_file():
            path = engine.render(chart, np3, work / f"{name}.tif", width=1600)
            image = tifffile.imread(path)[..., :3]
            path.unlink()
            if name == "zero":
                np.save(places, flat_points(image))
            y, x = np.load(places).T
            around = range(-AROUND, AROUND + 1)
            np.save(saved, np.mean([image[y + i, x + j].astype(np.float32) / 65535 for i in around for j in around], 0))
        return np.load(saved).astype(np.float64)

    base = measure("zero", build_recipe())
    todo = recipes()
    with ThreadPoolExecutor(2) as pool:
        found = dict(zip(todo, pool.map(lambda item: measure(*item), todo.items())))

    even = np.ones(len(base))
    names = [f"gr_{z}_{h}_{c}" for z in range(3) for h in range(0, 360, 45) for c in (50, 100)] + [f"gl_{z}_{v}" for z in range(3) for v in LEVELS]
    rgb = fit_tables(base, np.concatenate([found[n] - base for n in names], 1), even).reshape(SIZE**3, len(names), 3)
    start = polar(base)
    moves = np.stack([polar(found[f"bl_{b}_{s}_{v}"]) - start for b in range(8) for s in range(3) for v in LEVELS], 1)
    moves[..., 1] = (moves[..., 1] + np.pi) % (2 * np.pi) - np.pi
    count = moves.shape[1]
    colorful = np.minimum(np.expm1(start[:, 2]), 60) ** 2 / 900  # hue and chroma mean little near grey
    blender = np.stack([fit_tables(base, moves[..., k], colorful if k else even) for k in range(3)], -1).reshape(SIZE**3, 8, 3, 4, 3)
    ycc = np.array([[-0.168736, -0.331264, 0.5], [0.5, -0.418688, -0.081312]]).T
    factors = []
    for value in LEVELS:
        after = found[f"sat_{value}"]
        inside = (after.max(1) < 0.97) & (after.min(1) > 0.02)
        first, second = base[inside] @ ycc, after[inside] @ ycc
        factors.append((first * second).sum() / (first * first).sum())
    output = Path(__file__).resolve().parents[1] / "src" / "z7colorlab" / "response.npz"
    np.savez_compressed(
        output, blender=blender.astype(np.float16), grading=rgb[:, :48].reshape(SIZE**3, 3, 8, 2, 3).astype(np.float16),
        light=rgb[:, 48:].reshape(SIZE**3, 3, 4, 3).astype(np.float16), saturation=np.array(factors),
        standard=fit_tables(found["standard"], base - found["standard"], even).astype(np.float16),
    )
    print(f"{len(base)} colours, {count + len(names) + 6} renderings, {output.stat().st_size / 1e6:.1f} MB")


if __name__ == "__main__":
    main()
