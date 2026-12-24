"""Build a synthetic colour-chart NEF, so one render samples a filter's whole colour range.

The chart borrows the header of one of the user's own NEFs (a copy) and replaces
its RAW pixels with flat patches, written in Nikon's lossless 14-bit encoding.
"""
from __future__ import annotations

import struct
from pathlib import Path

import numpy as np

PATCH = 64  # RAW pixels per patch side
BLACK, WHITE = 1008, 15800
# Code lengths and symbols of Nikon's 14-bit lossless Huffman table.
_COUNTS = (0, 1, 4, 2, 2, 3, 1, 2, 0, 0, 0, 0, 0, 0, 0, 0)
_SYMBOLS = (7, 6, 8, 5, 9, 4, 10, 3, 11, 12, 2, 0, 1, 13, 14)
# XYZ (D65) to linear sRGB, and the Z7's XYZ-to-camera matrix.
_XYZ_TO_SRGB = np.array([[3.2406, -1.5372, -0.4986], [-0.9689, 1.8758, 0.0415], [0.0557, -0.2040, 1.0570]])
_XYZ_TO_CAMERA = np.array([[1.370, -0.600, -0.140], [-0.546, 1.357, 0.206], [-0.094, 0.171, 0.762]])


class ChartError(RuntimeError):
    pass


def _entries(data: bytes, offset: int, base: int = 0) -> dict[int, tuple[int, int, int, int]]:
    """tag -> (type, count, value-or-offset, position of the value field)"""
    count = struct.unpack_from("<H", data, offset)[0]
    result = {}
    for index in range(count):
        at = offset + 2 + index * 12
        tag, kind, number, value = struct.unpack_from("<HHII", data, at)
        result[tag] = (kind, number, value, at + 8)
    return result


def _raw_strip(data: bytes) -> tuple[int, int, int, int]:
    """width, height, position and length of the full-size RAW strip"""
    if data[:4] != b"II*\0":
        raise ChartError("not a little-endian NEF")
    main = _entries(data, struct.unpack_from("<I", data, 4)[0])
    _, count, offset, at = main[330]
    for position in struct.unpack_from(f"<{count}I", data, offset if count > 1 else at):
        sub = _entries(data, position)
        if sub.get(259, (0, 0, 0))[2] & 0xFFFF == 34713 and sub[256][2] & 0xFFFF == 8288:
            maker = _entries(data, main[34665][2])[37500][2] + 10
            notes = _entries(data, maker + struct.unpack_from("<I", data, maker + 4)[0])
            table = maker + notes[0x96][2]
            if data[table] != 0x46 or struct.unpack_from("<4H", data, table + 2) != (2048,) * 4:
                raise ChartError("a 14-bit lossless compressed Z7 NEF is needed")
            return 8288, sub[257][2], sub[273][2], sub[279][2]
    raise ChartError("a full-size Z7 NEF is needed")


def encode_raw(mosaic: np.ndarray) -> bytes:
    pixels = mosaic.astype(np.int32)
    left = np.empty_like(pixels)
    left[:, 2:] = pixels[:, :-2]
    left[2:, :2] = pixels[:-2, :2]
    left[:2, :2] = 2048
    change = (pixels - left).ravel()
    size = np.zeros(change.shape, np.int64)
    magnitude = np.abs(change)
    while magnitude.any():
        size += magnitude > 0
        magnitude >>= 1
    codes, lengths, code, position = np.zeros(15, np.int64), np.zeros(15, np.int64), 0, 0
    for length, count in enumerate(_COUNTS, 1):
        for _ in range(count):
            codes[_SYMBOLS[position]], lengths[_SYMBOLS[position]] = code, length
            code, position = code + 1, position + 1
        code <<= 1
    value = np.where(change < 0, change + (1 << size) - 1, change)
    word, total = codes[size] << size | value, lengths[size] + size
    chunks, start = [], np.concatenate(([0], np.cumsum(total)))
    bits = np.zeros(start[-1] + 7 & ~7, np.uint8)
    for step in range(int(total.max())):  # bit ``step`` counted from the end of each word
        has = total > step
        bits[start[1:][has] - 1 - step] = word[has] >> step & 1
    chunks.append(np.packbits(bits).tobytes())
    return b"".join(chunks)


def chart_colors(count: int) -> np.ndarray:
    """``count`` sRGB colours: the whole cube, and more densely the muted colours of real scenes."""
    # Additive recurrence with irrational steps fills the cube evenly.
    points = (np.arange(1, count + 1)[:, None] * (0.8191725134, 0.6710436067, 0.5497004779) + 0.5) % 1
    grey = points.mean(1, keepdims=True)
    muted = np.array([1, 0.6, 0.35, 0.15])[np.arange(count) % 4][:, None]
    colors = grey + (points - grey) * muted
    # Neighbours should be alike: sort along a snake through a coarse grid.
    cell = np.minimum((colors * 12).astype(int), 11)
    green = np.where(cell[:, 0] % 2, 11 - cell[:, 1], cell[:, 1])
    blue = np.where((cell[:, 0] * 12 + green) % 2, 11 - cell[:, 2], cell[:, 2])
    return colors[np.lexsort((colors.sum(1), blue, green, cell[:, 0]))]


def build_chart(donor: Path, output: Path, white_balance: tuple[float, float], light_and_dark: bool = False) -> tuple[int, int]:
    """Write the chart and return its patch grid as (rows, columns). ``light_and_dark`` adds a darker copy of every second colour."""
    data = bytearray(Path(donor).read_bytes())
    width, height, position, room = _raw_strip(data)
    rows, columns = height // PATCH, width // PATCH
    srgb = chart_colors(rows * columns)
    if light_and_dark:
        srgb[::2] *= srgb[::2].mean(1, keepdims=True)
    # The engine brightens the midtones, so start darker.
    linear = 0.7 * np.where(srgb <= 0.04045, srgb / 12.92, ((srgb + 0.055) / 1.055) ** 2.4)
    to_camera = _XYZ_TO_CAMERA @ np.linalg.inv(_XYZ_TO_SRGB)
    to_camera /= to_camera.sum(1, keepdims=True)
    camera = np.clip(linear @ to_camera.T, 0, None) / (white_balance[0], 1, white_balance[1])
    values = np.clip(BLACK + camera * (WHITE - BLACK), BLACK, 16383).astype(np.uint16)
    grid = values.reshape(rows, columns, 3)
    grid[1::2] = grid[1::2, ::-1]
    index_y = np.minimum(np.arange(height) // PATCH, rows - 1)
    index_x = np.minimum(np.arange(width) // PATCH, columns - 1)
    full = grid[index_y][:, index_x]
    mosaic = full[..., 1].copy()
    mosaic[::2, ::2] = full[::2, ::2, 0]
    mosaic[1::2, 1::2] = full[1::2, 1::2, 2]
    strip = encode_raw(mosaic)
    if len(strip) > room:
        raise ChartError("the chart does not fit in place of the photo")
    data[position : position + room] = strip.ljust(room, b"\0")
    Path(output).write_bytes(data)
    return rows, columns
