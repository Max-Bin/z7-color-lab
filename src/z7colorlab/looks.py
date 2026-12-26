"""Instant previews: a colour table per filter, measured once from Nikon's engine.

A chart NEF is developed twice, with a neutral recipe and with the filter. The
difference, as a 17-step 3D table, then maps any photo's neutral rendering to
the filtered look in milliseconds. It is close (mean ΔE2000 about 0.3-1.4 on
photos it never saw) but only used for previews; exports always use the engine.
"""
from __future__ import annotations

import hashlib
import struct
import threading
from functools import lru_cache
from pathlib import Path
from typing import Optional

import numpy as np
import rawpy
import tifffile
from PIL import Image, ImageFilter

from .chart import build_chart
from .nikon_engine import EngineError, NikonEngine
from .picture_control import _read_records
from .previews import BACKGROUND, EngineSlots

SIZE = 17
_SMOOTH = 1.0
_CHART_WIDTH, _SAMPLES = 1600, 120_000
_ZERO = b"\x80"
_DETAIL = {0x600: _ZERO, 0x700: _ZERO, 0x1600: _ZERO}  # sharpening and clarity depend on neighbours


def _build_neutral() -> bytes:
    unused = {**{i: b"\xff\x04" for i in (0x800, 0x900, 0xA00, 0xB00, 0xE00, 0x1700, 0x1800)}, 0xC00: b"\xff\x00", 0xD00: b"\xff\x00"}
    unused.update({i: b"\xff\x01" for i in (0x500, 0xF00, 0x1000, 0x1100, 0x1200, 0x1300, 0x1400)})
    records = unused | {
        0x100: b"0310", 0x200: b"Z7LAB-NEUTRAL".ljust(20, b"\0"), 0x300: b"\0\x20", 0x400: b"\0\0",
        0x600: b"\x80\x04", 0x700: b"\x80\x04", 0x1500: b"\xff\x0a", 0x1600: b"\x80\x04",
        0x1900: b"\x50\x01",  # low contrast keeps shadows and highlights apart
        **{i: b"\x80\x01" for i in range(0x1A00, 0x1F00, 0x100)},
        0x1F00: _ZERO * 24 + b"\1\1\1\0", 0x2000: _ZERO * 12 + b"\1\1\1\0" + b"\xb2\1\x80\1",
    }
    return b"NCP\0" + b"".join(struct.pack(">II", i, len(v)) + v for i, v in sorted(records.items())) + b"\0\0\0\0"


NEUTRAL = _build_neutral()


def without_detail(np3: bytes) -> bytes:
    """The same recipe with sharpening and clarity at zero, so colours map one to one."""
    result, offset = bytearray(np3), 4
    for record, value in _read_records(np3):
        offset += 8
        if record in _DETAIL:
            result[offset : offset + 1] = _DETAIL[record]
        offset += len(value)
    return bytes(result)


def _corners(colors: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """The 8 table entries around each colour, and their trilinear weights."""
    scaled = colors * (SIZE - 1)
    cell = np.minimum(scaled.astype(np.int64), SIZE - 2)
    part = scaled - cell
    entries, weights = [], []
    for corner in np.ndindex(2, 2, 2):
        entries.append((cell + corner) @ (SIZE * SIZE, SIZE, 1))
        weights.append(np.prod(np.where(corner, part, 1 - part), axis=1))
    return np.stack(entries, 1), np.stack(weights, 1)


def _solver(entries: np.ndarray, weights: np.ndarray, smooth: float = _SMOOTH) -> np.ndarray:
    """Inverse normal matrix of a table fit that prefers smooth tables where samples are few."""
    count = SIZE**3
    matrix = np.zeros(count * count)
    for a in range(8):
        for b in range(8):
            matrix += np.bincount(entries[:, a] * count + entries[:, b], weights[:, a] * weights[:, b], count * count)
    matrix = matrix.reshape(count, count)
    index = np.arange(count).reshape(SIZE, SIZE, SIZE)
    for axis in range(3):
        line = np.moveaxis(index, axis, 0)
        terms = ((line[:-2].ravel(), 1), (line[1:-1].ravel(), -2), (line[2:].ravel(), 1))
        for first, u in terms:
            for second, v in terms:
                np.add.at(matrix, (first, second), smooth * u * v)
    matrix.flat[:: count + 1] += 1e-6
    return np.linalg.inv(matrix)


def _flat_spots(image: np.ndarray) -> np.ndarray:
    """Pixels whose neighbours are the same colour, i.e. not on a patch edge."""
    inner = image[1:-1, 1:-1]
    height, width = image.shape[:2]
    spread = np.zeros(inner.shape[:2], np.float32)
    for dy in range(3):
        for dx in range(3):
            np.maximum(spread, np.abs(inner - image[dy : height - 2 + dy, dx : width - 2 + dx]).max(-1), out=spread)
    found = np.flatnonzero(spread < 0.004)
    return found[:: max(1, len(found) // _SAMPLES)]


@lru_cache(4096)
def table_name(np3: bytes) -> str:
    return hashlib.sha256(np3).hexdigest()[:32] + ".npy"


class LookTables:
    def __init__(self, folder: Path, engine: NikonEngine, slots: EngineSlots, starter: Optional[Path] = None):
        """``starter`` holds tables that ship with the app, used until better ones are measured."""
        self.starter = starter
        self.folder, self.engine, self.slots = Path(folder), engine, slots
        self.folder.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._fit: Optional[tuple] = None
        self._memory: dict[Path, ImageFilter.Color3DLUT] = {}

    @property
    def chart(self) -> Path:
        return self.folder / "chart.NEF"

    def _render(self, np3: bytes, priority: int) -> np.ndarray:
        output = self.folder / f".chart-{threading.get_ident()}.tif"
        with self.slots.use(priority):
            path = self.engine.render(self.chart, np3, output, width=_CHART_WIDTH)
        try:
            return tifffile.imread(path)[..., :3].astype(np.float32) / 65535
        finally:
            path.unlink(missing_ok=True)

    def prepare(self, donor: Path) -> None:
        """Make the chart and the shared part of the fit. Raises if ``donor`` does not suit."""
        with self._lock:
            if self._fit:
                return
            saved = self.folder / "fit.npz"
            if not (self.chart.is_file() and saved.is_file()):
                with rawpy.imread(str(donor)) as raw:
                    balance = raw.camera_whitebalance
                building = self.folder / "chart.part"
                build_chart(donor, building, (balance[0] / balance[1], balance[2] / balance[1]))
                building.replace(self.chart)
                base = self._render(NEUTRAL, BACKGROUND)
                spots = _flat_spots(base)
                colors = base[1:-1, 1:-1].reshape(-1, 3)[spots]
                entries, weights = _corners(colors)
                np.savez(self.folder / "fit.part.npz", spots=spots, colors=colors, solver=_solver(entries, weights).astype(np.float32))
                (self.folder / "fit.part.npz").replace(saved)
            with np.load(saved) as data:
                spots, colors, solver = data["spots"], data["colors"], data["solver"]
            self._fit = (spots, colors, *_corners(colors), solver)

    def _path(self, np3: bytes) -> Path:
        return self.folder / table_name(np3)

    def has(self, np3: bytes) -> bool:
        return self._path(np3).is_file()

    def _best(self, np3: bytes) -> Optional[Path]:
        own = self._path(np3)
        if own.is_file():
            return own
        shipped = self.starter / own.name if self.starter else None
        return shipped if shipped and shipped.is_file() else None

    def available(self, np3: bytes) -> bool:
        return self._best(np3) is not None

    def build(self, np3: bytes, priority: int = BACKGROUND) -> None:
        if self.has(np3):
            return
        if not self._fit:
            raise EngineError("The color chart is not ready")
        spots, colors, entries, weights, solver = self._fit
        effect = self._render(without_detail(np3), priority)[1:-1, 1:-1].reshape(-1, 3)[spots]
        change = effect - colors
        sums = [np.bincount(entries.ravel(), (weights * change[:, k : k + 1]).ravel(), SIZE**3) for k in range(3)]
        table = solver @ np.stack(sums, 1).astype(np.float32)
        path = self._path(np3)
        temporary = path.with_suffix(f".{threading.get_ident()}.part")
        with temporary.open("wb") as stream:
            np.save(stream, table.astype(np.float16))
        temporary.replace(path)

    def table(self, np3: bytes) -> Optional[np.ndarray]:
        """The change per colour of the neutral rendering, or None if it is not measured yet."""
        path = self._best(np3)
        return np.load(path).astype(np.float32) if path else None

    def apply(self, neutral: Image.Image, np3: bytes) -> Image.Image:
        key = self._best(np3)
        lut = self._memory.get(key)
        if lut is None:
            change = self.table(np3).reshape(SIZE, SIZE, SIZE, 3)
            axis = np.linspace(0, 1, SIZE, dtype=np.float32)
            total = change + np.stack(np.meshgrid(axis, axis, axis, indexing="ij"), -1)
            # Pillow wants red to change fastest.
            lut = ImageFilter.Color3DLUT(SIZE, total.transpose(2, 1, 0, 3).ravel(), _copy_table=False)
            self._memory[key] = lut
        return neutral.filter(lut)
