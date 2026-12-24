"""Summarise the colour tables of all filters as the ways in which looks usually differ.

Writes src/z7colorlab/styles.npz: the average look, and the main directions around it.
Usage: build_styles.py [TABLES], where TABLES holds the tables that ship with the app.
"""
from __future__ import annotations

import sys
from pathlib import Path

import numpy as np

from z7colorlab.library import FilterLibrary
from z7colorlab.looks import SIZE, _table_name

ROOT = Path(__file__).resolve().parents[1]
COUNT = 20


def styles(tables: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """The mean of ``tables`` (n, SIZE³, 3), and COUNT directions scaled to one standard deviation."""
    axis = np.linspace(0, 1, SIZE)
    grid = np.stack(np.meshgrid(axis, axis, axis, indexing="ij"), -1).reshape(-1, 3)
    # Photos are mostly made of muted colours.
    weight = np.sqrt(0.05 + np.exp(-((np.ptp(grid, axis=1) / 0.35) ** 2)))[:, None]
    flat = (tables * weight).reshape(len(tables), -1)
    mean = flat.mean(0)
    values, vectors = np.linalg.eigh((flat - mean) @ (flat - mean).T)
    order = values.argsort()[::-1][:COUNT]
    parts = (flat - mean).T @ vectors[:, order] / np.sqrt(len(tables))
    return mean.reshape(-1, 3) / weight, parts.T.reshape(COUNT, -1, 3) / weight


def main() -> None:
    folder = Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / "build" / "looks"
    names = sorted({_table_name(item.data) for item in FilterLibrary(ROOT / "filters").entries()})
    tables = np.stack([np.load(folder / name).astype(np.float32) for name in names])
    mean, parts = styles(tables)
    output = ROOT / "src" / "z7colorlab" / "styles.npz"
    np.savez_compressed(output, mean=mean.astype(np.float16), parts=parts.astype(np.float16))
    print(f"{len(tables)} looks, {output.stat().st_size / 1e6:.1f} MB")


if __name__ == "__main__":
    main()
