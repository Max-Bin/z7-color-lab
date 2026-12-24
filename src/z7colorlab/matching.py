"""Make a recipe from finished pictures: each with its NEF, or only pictures whose look is liked."""
from __future__ import annotations

import io
import subprocess
import tempfile
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional

import numpy as np
import rawpy
from PIL import Image, ImageCms, ImageOps

from .align import EDGE, Alignment, align, box_blur, lookup, sample
from .color_engine import delta_e_2000, srgb_to_lab
from .develop import SRGB_ICC, to_8bit
from .recipe import build_recipe
from .response import Settings, look_up, standard_colors
from .solve import SIZE as SETTINGS, KNOTS, Goal, finished, solve
from .style import find_look, keep_skin

STANDARD = build_recipe()
SHARPNESS = (2.0, 1.0, 0.5)  # Nikon's own defaults
_LONGEST = 3000  # pixels; more detail than any comparison needs
_SPOTS = 3000  # colours compared per photo
_ROUNDS = 3  # corrections against the engine
_SEEN = 4  # photos rendered in each of them
Render = Callable[[Path, bytes], np.ndarray]  # 16-bit pixels, EDGE long


def _from_raw(data: bytes) -> Image.Image:
    """The camera's own JPEG inside a RAW file."""
    with rawpy.imread(io.BytesIO(data)) as raw:
        thumbnail, flip = raw.extract_thumb(), raw.sizes.flip
    if thumbnail.format != rawpy.ThumbFormat.JPEG:
        raise ValueError
    image = Image.open(io.BytesIO(thumbnail.data))
    image.draft("RGB", (_LONGEST, _LONGEST))
    image.load()
    if image.getexif().get(274, 1) == 1:  # many cameras leave the JPEG unturned and do not say so
        turn = {3: Image.Transpose.ROTATE_180, 5: Image.Transpose.ROTATE_90, 6: Image.Transpose.ROTATE_270}.get(flip)
        if turn is not None and image.width > image.height:
            return image.transpose(turn)
    return image


def _with_macos(data: bytes) -> Image.Image:
    """Formats that only macOS can read, such as HEIC."""
    with tempfile.TemporaryDirectory(prefix="z7colorlab-pic-") as folder:
        source, result = Path(folder) / "picture", Path(folder) / "picture.tif"
        source.write_bytes(data)
        done = subprocess.run(["/usr/bin/sips", "-s", "format", "tiff", str(source), "--out", str(result)], capture_output=True, timeout=60, close_fds=False)
        if done.returncode or not result.is_file():
            raise ValueError
        with Image.open(result) as opened:
            opened.load()
            return opened.copy()


def _eight_bit(image: Image.Image) -> Image.Image:
    """RGB with any transparency on white, like a web page shows it."""
    if image.mode.startswith("I;16"):
        image = Image.fromarray((np.asarray(image).astype(np.uint32) // 257).astype(np.uint8))
    if image.mode in ("RGBA", "LA", "PA") or "transparency" in image.info:
        image = image.convert("RGBA")
        image = Image.alpha_composite(Image.new("RGBA", image.size, "white"), image)
    return image.convert("RGB")


def read_picture(data: bytes) -> Image.Image:
    """An upright sRGB picture from any common format, whatever colour space it was saved in."""
    try:
        try:
            opened = Image.open(io.BytesIO(data))
            if opened.format == "TIFF" and (opened.tag_v2.get(254) == 1 or 50706 in opened.tag_v2):
                raise ValueError  # a RAW file, which is a TIFF that begins with a small preview
            opened.draft("RGB", (_LONGEST, _LONGEST))
            opened.load()
        except (OSError, SyntaxError, ValueError):
            try:
                opened = _from_raw(data)
            except (rawpy.LibRawError, OSError, ValueError):
                opened = _with_macos(data)
        profile = opened.info.get("icc_profile")
        image = ImageOps.exif_transpose(opened)
        image.thumbnail((_LONGEST, _LONGEST), Image.Resampling.BOX)
        if profile and image.mode in ("RGB", "CMYK", "L"):
            try:
                source = ImageCms.ImageCmsProfile(io.BytesIO(profile))
                image = ImageCms.profileToProfile(image, source, ImageCms.ImageCmsProfile(io.BytesIO(SRGB_ICC)), outputMode="RGB")
            except (ImageCms.PyCMSError, OSError):
                pass  # a damaged profile; the colours are most likely sRGB
        return _eight_bit(image)
    except (OSError, SyntaxError, ValueError, subprocess.SubprocessError, Image.DecompressionBombError):
        raise ValueError("This picture cannot be read") from None


@dataclass
class Pair:
    """The colours that a photo and its finished picture have in the same places."""

    photo: Path
    x: np.ndarray
    y: np.ndarray
    colors: np.ndarray
    target: np.ndarray
    weight: np.ndarray

    def read(self, pixels: np.ndarray) -> np.ndarray:
        """Colours of another rendering of the photo in those places."""
        return sample(_soft(pixels), self.x, self.y)


def _soft(pixels: np.ndarray) -> np.ndarray:
    return box_blur(pixels.astype(np.float32) / (65535 if pixels.dtype == np.uint16 else 255), 2)


def make_pair(photo: Path, pixels: np.ndarray, picture: Image.Image, seed: int = 0, found: Optional[Alignment] = None) -> Optional[Pair]:
    """None if the picture was not made from this photo."""
    found = found or align(Image.fromarray(to_8bit(pixels)), picture)
    if found is None:
        return None
    long_edge = np.sqrt(abs(np.linalg.det(found.matrix[:, :2]))) * EDGE  # the picture at the photo's scale
    scale = long_edge / max(picture.size)
    size = tuple(max(16, round(side * scale)) for side in picture.size)
    small = np.asarray(picture.resize(size, Image.Resampling.BOX if scale < 1 else Image.Resampling.BICUBIC))
    small = np.rot90(small, found.turn)
    target = _soft(small)
    x, y, inside = lookup(pixels, target.shape[:2], found)
    colors = sample(_soft(pixels), x, y)
    # Edges would compare neighbours if the pictures are half a pixel apart.
    luma = target.mean(-1)
    uneven = np.sqrt(np.maximum(box_blur(luma * luma, 3) - box_blur(luma, 3) ** 2, 0))
    inside[:6], inside[-6:], inside[:, :6], inside[:, -6:] = False, False, False, False
    usable = inside & (uneven <= max(0.02, np.quantile(uneven[inside], 0.6)))
    usable &= (colors.min(-1) < 0.985) | (target.min(-1) < 0.985)
    places = np.flatnonzero(usable)
    if len(places) < 500:
        return None
    # A big sky should not outvote the few pixels of skin.
    cell = (colors.reshape(-1, 3)[places] * 11.99).astype(int) @ (144, 12, 1)
    share = 1 / np.sqrt(np.bincount(cell, minlength=1728)[cell])
    chosen = np.random.default_rng(seed).choice(len(places), min(_SPOTS, len(places)), replace=False, p=share / share.sum())
    places = places[chosen]
    return Pair(
        photo, x.ravel()[places], y.ravel()[places], colors.reshape(-1, 3)[places].astype(np.float64),
        target.reshape(-1, 3)[places].astype(np.float64), np.ones(len(places)),
    )


def difference(first: np.ndarray, second: np.ndarray) -> float:
    """Mean ΔE2000 between sRGB colours."""
    return float(delta_e_2000(srgb_to_lab(np.clip(first, 0, 1)), srgb_to_lab(np.clip(second, 0, 1))).mean())


@dataclass(frozen=True)
class Match:
    settings: Settings
    before: float  # mean ΔE2000 to the finished pictures without the recipe
    after: float  # and with it, both as rendered by the engine
    unseen: Optional[float]  # the same on each photo while it was left out; needs two photos

    def np3(self, name: str) -> bytes:
        return self.settings.np3(name, SHARPNESS)


def _goal(pairs: list[Pair], correction: np.ndarray | float = 0.0) -> Goal:
    return Goal(*(np.concatenate([getattr(pair, name) for pair in pairs]) for name in ("colors", "target", "weight")), correction)


def match_pairs(
    pairs: list[Pair], render: Render, progress: Callable[[float], None] = lambda share: None,
    limits: Optional[np.ndarray] = None, rounds: int = _ROUNDS, check: bool = True,
) -> Match:
    """Fit a recipe and correct it with the engine. ``check`` estimates the error on photos left out."""
    x = solve(_goal(pairs), limits=limits, progress=lambda share: progress(0.2 * share))
    seen = pairs[:_SEEN]
    goal = _goal(seen)
    before = difference(goal.colors, goal.target)
    best: Optional[tuple[float, Settings]] = None
    with ThreadPoolExecutor(2) as pool:
        for turn in range(rounds):
            progress(0.2 + 0.6 * turn / rounds)
            settings = finished(x)
            np3 = settings.np3()
            actual = np.concatenate(list(pool.map(lambda pair: pair.read(render(pair.photo, np3)), seen)))
            after = difference(actual, goal.target)
            if best and after > best[0] - 0.02:
                break
            best = after, settings
            if turn < rounds - 1:
                everything = _goal(pairs)
                everything.correction = np.zeros_like(everything.colors)
                everything.correction[: len(actual)] = actual - goal.pixels(settings)
                x = solve(everything, x, limits, stay=0.02, steps=8)
    progress(0.8)
    unseen = None
    if check and len(pairs) > 1:
        errors = []
        for index, left_out in enumerate(pairs[:6]):
            other = finished(solve(_goal([pair for pair in pairs if pair is not left_out]), x, steps=8))
            errors.append(difference(_goal([left_out]).predict(other), left_out.target))
            progress(0.8 + 0.2 * (index + 1) / min(len(pairs), 6))
        unseen = float(np.mean(errors))
    return Match(best[1], before, best[0], unseen)


# Samples only hint at a look, so nothing extreme: curve, saturation, blender, grading colour, grading brightness.
_MODEST = np.r_[np.ones(len(KNOTS)), 45, np.tile([45, 60, 50], 8), np.full(6, 35), np.full(3, 40)]
assert len(_MODEST) == SETTINGS


def spots(picture: Image.Image, count: int, seed: int = 0) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Random places of a picture shrunk to EDGE, as x, y and colours from 0 to 1."""
    small = picture.convert("RGB")
    small.thumbnail((EDGE, EDGE), Image.Resampling.BOX, reducing_gap=None)
    pixels = np.asarray(small)
    height, width = pixels.shape[:2]
    chosen = np.random.default_rng(seed).choice(height * width, min(count, height * width), replace=False)
    y, x = chosen // width, chosen % width
    return x.astype(float), y.astype(float), _soft(pixels)[y, x].astype(np.float64)


def match_style(
    photos: list[tuple[Path, Image.Image]], samples: list[Image.Image], render: Render,
    skin: bool = True, progress: Callable[[float], None] = lambda share: None,
) -> Match:
    """``photos`` are the user's own, as rendered for previews with the neutral recipe."""
    own = [spots(picture, 800, seed) for seed, (_, picture) in enumerate(photos)]
    liked = [spots(sample, 1500, seed)[2] for seed, sample in enumerate(samples)]
    look = find_look([colors for _, _, colors in own], liked)
    colorless = all(np.median(np.ptp(colors, axis=1)) < 0.02 for colors in liked)
    pairs = []
    for (path, _), (x, y, colors) in zip(photos, own):
        standard = standard_colors(colors)
        target = np.clip(colors + look_up(look, colors), 0, 1)
        weight = np.ones(len(colors))
        if colorless:
            target = np.repeat(target @ [[0.299], [0.587], [0.114]], 3, 1)
        elif skin:
            target, amount = keep_skin(standard, target)
            weight += 2 * amount
        pairs.append(Pair(path, x, y, standard, target, weight))
    limits = _MODEST.copy()
    if colorless:
        limits[len(KNOTS)] = 100
    # The photos corrected with the engine should differ from each other.
    order = np.argsort(np.arange(len(pairs)) % max(1, len(pairs) // 2), kind="stable")
    return match_pairs([pairs[i] for i in order], render, progress, limits, rounds=2, check=False)
