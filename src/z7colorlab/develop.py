"""Turn Nikon engine output into finished JPEG / TIFF files."""
from __future__ import annotations

import os
import struct
import tempfile
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from pathlib import Path
from typing import Optional

import numpy as np
import tifffile
from PIL import Image, ImageCms
from PIL.TiffImagePlugin import ImageFileDirectory_v2

from .nikon_engine import NikonEngine

SRGB_ICC = ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes()
_ROWS = 128
_POOL = ThreadPoolExecutor(os.cpu_count() or 4, thread_name_prefix="pixels")
_EXIF_IFD, _GPS_IFD = 0x8769, 0x8825
_BASE_TAGS = (271, 272, 306, 315, 33432)  # maker, model, date, artist, copyright
# Maker notes hold absolute offsets into the NEF, and the others describe the RAW frame.
_SKIP_EXIF = {37500, 37510, 40960, 40961, 40962, 40963, 40965}


def blend(base: np.ndarray, effect: np.ndarray, strength: float) -> np.ndarray:
    """Mix two renderings of one photo; 0 is ``base`` and 1 is ``effect``."""
    if base.shape != effect.shape:
        raise ValueError("The two renders differ in size")
    if strength >= 1:
        return effect
    if strength <= 0:
        return base
    result = np.empty_like(base)
    amount = round(strength * 65536)

    def mix(part: slice) -> None:
        first, second = base[part].astype(np.int64), effect[part].astype(np.int64)
        result[part] = (first * 65536 + (second - first) * amount + 32768) >> 16

    _by_rows(mix, len(base))
    return result


def _by_rows(work, rows: int) -> None:
    """Run ``work`` on slices of rows on all cores; numpy releases the lock."""
    list(_POOL.map(work, (slice(top, top + _ROWS) for top in range(0, rows, _ROWS))))


def develop(engine: NikonEngine, nef: Path, np3: Optional[bytes], strength: float = 1, edge: Optional[int] = None, slot=nullcontext, lighting: bool = True) -> np.ndarray:
    """16-bit sRGB pixels of ``nef`` with ``np3`` applied at ``strength``. ``slot()`` is held only while the engine runs."""
    with tempfile.TemporaryDirectory(prefix="z7colorlab-dev-") as folder:
        def render(recipe: Optional[bytes], name: str) -> np.ndarray:
            with slot():
                path = engine.render(nef, recipe, Path(folder) / name, width=edge, lighting=lighting)
            pixels = tifffile.imread(path)[..., :3]
            path.unlink()
            return pixels

        if np3 is None or strength <= 0:
            return render(None, "base.tif")
        effect = render(np3, "effect.tif")
        return effect if strength >= 1 else blend(render(None, "base.tif"), effect, strength)


def photo_exif(nef: Path) -> dict:
    """Shooting data worth keeping, by tag number; EXIF and GPS are nested. Empty if unreadable."""
    try:
        with Image.open(nef) as image:
            source = image.getexif()
            main = {tag: source[tag] for tag in _BASE_TAGS if tag in source}
            detail = {k: v for k, v in source.get_ifd(_EXIF_IFD).items() if k not in _SKIP_EXIF}
            detail.setdefault(36867, source.get(36867))
            gps = dict(source.get_ifd(_GPS_IFD))
    except (OSError, SyntaxError, ValueError, KeyError, struct.error):
        return {}
    result: dict = {tag: value for tag, value in main.items() if value not in (None, "")}
    result[274] = 1  # the engine has already turned the pixels upright
    result[_EXIF_IFD] = {k: v for k, v in detail.items() if v is not None} | {40961: 1}
    if len(gps) > 1:  # a lone version tag means the photo has no position
        result[_GPS_IFD] = gps
    return result


def to_8bit(pixels: np.ndarray) -> np.ndarray:
    result = np.empty(pixels.shape, np.uint8)

    def convert(part: slice) -> None:
        result[part] = (pixels[part].astype(np.uint32) + 128) // 257

    _by_rows(convert, len(pixels))
    return result


def save_jpeg(path: Path, pixels: np.ndarray, exif: Optional[dict] = None, quality: int = 95) -> None:
    options = {}
    if exif:
        block = Image.Exif()
        for tag, value in exif.items():
            block[tag] = value
        options["exif"] = block.tobytes()
    Image.fromarray(to_8bit(pixels)).save(
        path, "JPEG", quality=quality, subsampling=0 if quality >= 90 else 2, icc_profile=SRGB_ICC, **options
    )


def save_tiff(path: Path, pixels: np.ndarray, exif: Optional[dict] = None) -> None:
    """16-bit TIFF. The EXIF directories go after the pixels, then get linked."""
    exif = exif or {}
    folders = {tag: exif[tag] for tag in (_EXIF_IFD, _GPS_IFD) if tag in exif}
    extra = [(tag, "s", 0, str(exif[tag]), True) for tag in _BASE_TAGS if tag in exif and tag != 306]
    tifffile.imwrite(
        path, pixels, photometric="rgb", byteorder="<", bigtiff=False, metadata=None, software="Z7 Color Lab",
        datetime=str(exif[306]) if 306 in exif else None, resolution=(300, 300), resolutionunit="INCH",
        iccprofile=SRGB_ICC, extratags=extra,
    )
    if folders:
        _link_folders(path, folders)


def _link_folders(path: Path, folders: dict) -> None:
    """Append EXIF/GPS directories and a new main directory that points to them."""
    with path.open("r+b") as stream:
        stream.seek(4)
        start = struct.unpack("<I", stream.read(4))[0]
        stream.seek(start)
        count = struct.unpack("<H", stream.read(2))[0]
        entries = [stream.read(12) for _ in range(count)]

        def append(make) -> int:
            offset = stream.seek(0, 2)
            offset += stream.write(b"\0" * (offset % 2))
            stream.write(make(offset))
            return offset

        for tag, values in folders.items():
            directory = ImageFileDirectory_v2(b"II*\0\0\0\0\0")
            for key, value in values.items():
                directory[key] = value
            entries.append(struct.pack("<HHII", tag, 4, 1, append(directory.tobytes)))
        entries.sort(key=lambda entry: struct.unpack("<H", entry[:2]))
        main = struct.pack("<H", len(entries)) + b"".join(entries) + b"\0\0\0\0"
        offset = append(lambda _: main)
        stream.seek(4)
        stream.write(struct.pack("<I", offset))
