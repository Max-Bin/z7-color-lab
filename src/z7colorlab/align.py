"""Find where a finished picture lies in the full photo: cropped, resized, straightened or turned."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

import numpy as np
from PIL import Image

EDGE = 1024  # long edge of the full photo while aligning
_COARSE, _FFT = 128, 288  # long edge of the first search, and a fast size with room for both pictures
_ANGLES = (-2.5, 2.5, -5.0, 5.0, -7.5, 7.5)  # degrees of straightening
_LUMA = np.array([0.299, 0.587, 0.114], np.float32)
_MARGIN = 4
GOOD = 0.6  # correlation of the details below which the pictures are not the same shot


def box_blur(image: np.ndarray, radius: int) -> np.ndarray:
    """The mean of each pixel's square neighbourhood, for (h, w) or (h, w, channels)."""
    size = 2 * radius + 1
    for axis in (0, 1):
        pad = [(0, 0)] * image.ndim
        pad[axis] = (radius + 1, radius)
        total = np.cumsum(np.pad(image, pad, "edge"), axis=axis, dtype=np.float64)
        ahead, behind = [slice(None)] * image.ndim, [slice(None)] * image.ndim
        ahead[axis], behind[axis] = slice(size, None), slice(None, -size)
        image = (total[tuple(ahead)] - total[tuple(behind)]) / size
    return image.astype(np.float32)


def details(luma: np.ndarray, radius: int) -> np.ndarray:
    """Local contrast without brightness or contrast, so an edited picture still matches."""
    fine = box_blur(luma, 1)
    mean = box_blur(fine, radius)
    spread = np.sqrt(np.maximum(box_blur(fine * fine, radius) - mean * mean, 0))
    return (fine - mean) / (spread + 0.02)


def to_luma(image: Image.Image) -> np.ndarray:
    return np.asarray(image.convert("RGB"), np.float32) / 255 @ _LUMA


def sample(image: np.ndarray, x: np.ndarray, y: np.ndarray) -> np.ndarray:
    """Bilinear values at (x, y); places outside the image repeat its edge."""
    height, width = image.shape[:2]
    x, y = np.clip(x, 0, width - 1.001), np.clip(y, 0, height - 1.001)
    left, top = x.astype(np.int64), y.astype(np.int64)
    u, v = (x - left).astype(np.float32), (y - top).astype(np.float32)
    if image.ndim == 3:
        u, v = u[..., None], v[..., None]
    upper = image[top, left] * (1 - u) + image[top, left + 1] * u
    lower = image[top + 1, left] * (1 - u) + image[top + 1, left + 1] * u
    return upper * (1 - v) + lower * v


@dataclass(frozen=True)
class Alignment:
    turn: int  # quarter turns that make the finished picture upright like the photo
    matrix: np.ndarray  # 2x3: finished picture to photo, both measured from 0 to 1 along the photo's long edge
    score: float  # correlation of the details, 1 is perfect


class _Finder:
    """Finds small pictures inside one photo by normalised correlation."""

    def __init__(self, full: np.ndarray):
        self.height, self.width = full.shape
        self.luma, wanted = full, details(full, 4)
        self.parts = [np.fft.rfft2(np.pad(layer, _MARGIN), (_FFT, _FFT)) for layer in (wanted, wanted * wanted, np.ones_like(wanted))]

    def find(self, part: np.ndarray, mask: np.ndarray) -> tuple[float, int, int]:
        """The best place as (correlation, x, y)."""
        part = part * mask
        window = np.conj(np.fft.rfft2(mask, (_FFT, _FFT)))
        transforms = np.stack([self.parts[0] * np.conj(np.fft.rfft2(part, (_FFT, _FFT))), self.parts[1] * window, self.parts[2] * window])
        cross, energy, seen = np.fft.irfft2(transforms, (_FFT, _FFT))
        score = cross / np.sqrt(np.maximum(energy, 1e-3) * max(float((part * part).sum()), 1e-3))
        score[seen < 0.97 * mask.sum()] = -1  # a crop lies inside the photo
        y, x = divmod(int(score.argmax()), _FFT)
        best = float(score[y, x])
        y, x = (y - _FFT if y > self.height + _MARGIN else y), (x - _FFT if x > self.width + _MARGIN else x)
        return best, x - _MARGIN, y - _MARGIN


def _resized(luma: np.ndarray, width: int, height: int) -> np.ndarray:
    return np.asarray(Image.fromarray(luma).resize((max(width, 8), max(height, 8)), Image.Resampling.BOX))


def _coarse(finder: _Finder, part: np.ndarray, angles: tuple) -> tuple[float, np.ndarray]:
    """The best similarity transform at low resolution."""
    height, width = finder.height, finder.width
    ratio = part.shape[0] / part.shape[1]
    largest = min(width, height / ratio)
    best = (-2.0, np.eye(2, 3))
    for scale in np.geomspace(1.03, 0.25, 48):
        w = largest * scale
        shrunk = _resized(part, round(w), round(w * ratio))
        for angle in angles:
            cos, sin = np.cos(np.radians(angle)), np.sin(np.radians(angle))
            h0, w0 = shrunk.shape
            if angle:
                size_w, size_h = int(np.ceil(w0 * cos + h0 * abs(sin))), int(np.ceil(w0 * abs(sin) + h0 * cos))
                gx, gy = np.meshgrid(np.arange(size_w) - (size_w - 1) / 2, np.arange(size_h) - (size_h - 1) / 2)
                sx, sy = cos * gx + sin * gy + (w0 - 1) / 2, -sin * gx + cos * gy + (h0 - 1) / 2
                mask = ((sx >= 0) & (sx <= w0 - 1) & (sy >= 0) & (sy <= h0 - 1)).astype(np.float32)
                turned = sample(shrunk, sx, sy)
            else:
                size_w, size_h, mask, turned = w0, h0, np.ones_like(shrunk), shrunk
            if size_w > width + 8 or size_h > height + 8:
                continue
            score, x, y = finder.find(details(turned, 4), mask)
            if score > best[0]:
                step = w0 / part.shape[1] * max(part.shape)  # finished picture's long edge, in pixels here
                linear = step * np.array([[cos, -sin], [sin, cos]])
                middle = np.array([x + size_w / 2, y + size_h / 2])
                centre = np.array([part.shape[1], part.shape[0]]) / 2 / max(part.shape)
                best = score, np.column_stack([linear, middle - linear @ centre]) / _COARSE
    return best


def _refine(full: np.ndarray, part: np.ndarray, matrix: np.ndarray, edge: int) -> tuple[float, np.ndarray]:
    """Least-squares alignment of the details, allowing slight stretch and shear."""
    scale = edge / max(full.shape)
    photo = _resized(full, *(round(side * scale) for side in full.shape[::-1]))
    size = np.sqrt(abs(np.linalg.det(matrix[:, :2]))) * edge / max(part.shape)
    picture = _resized(part, *(round(side * min(size, 1)) for side in part.shape[::-1]))
    long_edge = max(picture.shape)
    wanted = details(picture, 8)
    full_details = details(photo, 8)
    grid_y, grid_x = np.mgrid[2 : picture.shape[0] - 2 : 1, 2 : picture.shape[1] - 2 : 1]
    u, v = (grid_x.ravel() + 0.5) / long_edge, (grid_y.ravel() + 0.5) / long_edge
    target = wanted[grid_y.ravel(), grid_x.ravel()]
    down, right = np.gradient(full_details)

    def place(m: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        return (m[0, 0] * u + m[0, 1] * v + m[0, 2]) * edge - 0.5, (m[1, 0] * u + m[1, 1] * v + m[1, 2]) * edge - 0.5

    def correlation(m: np.ndarray) -> float:
        got = sample(full_details, *place(m))
        return float((got * target).sum() / np.sqrt((got * got).sum() * (target * target).sum() + 1e-6))

    score = correlation(matrix)
    for _ in range(12):
        x, y = place(matrix)
        got = sample(full_details, x, y)
        gx, gy = sample(right, x, y) * edge, sample(down, x, y) * edge
        jacobian = np.stack([gx * u, gx * v, gx, gy * u, gy * v, gy], 1)
        gain = float((got * target).sum() / max(float((got * got).sum()), 1e-6))
        error = target - gain * got
        weight = 1 / (1 + (error / 0.7) ** 2)  # retouched places do not pull
        weighted = jacobian * weight[:, None]
        step = np.linalg.lstsq(weighted.T @ jacobian, weighted.T @ error, rcond=None)[0].reshape(2, 3)
        better = correlation(matrix + step)
        if better <= score + 1e-5:
            break
        matrix, score = matrix + step, better
    return score, matrix


def align(full: Image.Image, part: Image.Image) -> Optional[Alignment]:
    """Where ``part`` lies in ``full``, or None if they do not look like the same shot."""
    full, part = full.copy(), part.copy()
    full.thumbnail((EDGE, EDGE), Image.Resampling.BOX, reducing_gap=None)
    part.thumbnail((EDGE, EDGE), Image.Resampling.BOX, reducing_gap=None)
    photo = to_luma(full)
    upright = to_luma(part)
    scale = _COARSE / max(photo.shape)
    finder = _Finder(_resized(photo, *(round(side * scale) for side in photo.shape[::-1])))
    pictures = [np.rot90(upright, turn).copy() for turn in range(4)]
    best: Optional[Alignment] = None
    for angles in ((0.0,), _ANGLES):  # most pictures were not straightened
        found = sorted(((*_coarse(finder, picture, angles), turn) for turn, picture in enumerate(pictures)), key=lambda item: -item[0])
        for score, matrix, turn in found[:2]:
            for edge in (256, 512, EDGE):
                score, matrix = _refine(photo, pictures[turn], matrix, edge)
            if best is None or score > best.score:
                best = Alignment(turn, matrix, score)
            if best.score > 0.85:
                return best
    return best if best and best.score >= GOOD else None


def lookup(photo: np.ndarray, picture_shape: tuple[int, int], alignment: Alignment) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Coordinates in ``photo`` for every pixel of the upright picture, and which of them lie inside."""
    height, width = picture_shape
    v, u = np.mgrid[0:height, 0:width]
    u, v = (u + 0.5) / max(picture_shape), (v + 0.5) / max(picture_shape)
    edge, m = max(photo.shape[:2]), alignment.matrix
    x = (m[0, 0] * u + m[0, 1] * v + m[0, 2]) * edge - 0.5
    y = (m[1, 0] * u + m[1, 1] * v + m[1, 2]) * edge - 0.5
    inside = (x >= 1) & (y >= 1) & (x <= photo.shape[1] - 2) & (y <= photo.shape[0] - 2)
    return x, y, inside
