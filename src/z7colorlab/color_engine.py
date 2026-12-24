from __future__ import annotations

import math
from io import BytesIO
from pathlib import Path
from typing import Dict, Iterable, Optional, Tuple

import numpy as np
from PIL import Image, ImageOps

from .models import Candidate, FlexibleProfile


LUMA = np.array([0.2126, 0.7152, 0.0722], dtype=np.float32)
CLASSIC_LUMA = np.array([0.2990, 0.5870, 0.1140], dtype=np.float32)
HUE_ANCHORS = np.array([0.0, 30.0, 60.0, 120.0, 180.0, 240.0, 270.0, 300.0], dtype=np.float32)
BLENDER_NAMES = ("red", "orange", "yellow", "green", "cyan", "blue", "purple", "magenta")

BASE_PROFILE_NAMES = {
    0x0001: "Standard",
    0x00C3: "Vivid",
    0x03C2: "Neutral",
    0x0486: "Portrait",
    0x04C7: "Landscape",
}

# Broad response models used only for fitting and preview.  The exported file
# contains Nikon's real base Picture Control identifier, so NX Studio and the
# camera use Nikon's own rendering.  These approximations let the optimizer
# compare the five useful Z5 bases instead of silently forcing Standard.
BASE_PROFILE_RESPONSE = {
    0x0001: (1.05, 1.06),
    0x00C3: (1.12, 1.22),
    0x03C2: (0.94, 0.92),
    0x0486: (0.96, 1.03),
    0x04C7: (1.10, 1.15),
}

MODE_BASE_PROFILES = {
    "overall": (0x0001, 0x00C3, 0x03C2, 0x0486, 0x04C7),
    "skin": (0x0486, 0x0001, 0x00C3),
    "landscape": (0x00C3, 0x04C7, 0x0001),
    "tonal": (0x03C2, 0x0001, 0x00C3),
}


def load_preview_image(path: Path | str, max_edge: int = 1400) -> np.ndarray:
    """Return the filter-rendering surface kept for backwards compatibility."""
    _, render_surface, _ = load_preview_surfaces(path, max_edge=max_edge)
    return render_surface


def _preview_array(image: Image.Image, max_edge: int) -> np.ndarray:
    image = ImageOps.exif_transpose(image).convert("RGB")
    image.thumbnail((max_edge, max_edge), Image.Resampling.LANCZOS)
    return np.asarray(image, dtype=np.float32) / 255.0


def load_preview_surfaces(
    path: Path | str,
    max_edge: int = 1400,
) -> tuple[np.ndarray, np.ndarray, str]:
    """Load the visible original and the surface used for the converted look.

    Both sides must start from the same pixels.  For a NEF we prefer the
    embedded camera JPEG; using a separately auto-brightened RAW decode on the
    right can conceal crushed shadows and makes the before/after comparison
    invalid.  The converted look is still an approximation, but it is now an
    honest delta applied to one common baseline.
    """
    path = Path(path)
    if path.suffix.lower() in (".nef", ".nrw"):
        try:
            import rawpy
        except ImportError as exc:
            raise RuntimeError("缺少 RAW 解码组件 rawpy") from exc
        with rawpy.imread(str(path)) as raw:
            try:
                thumbnail = raw.extract_thumb()
            except Exception:
                thumbnail = None
            if thumbnail is None:
                data = raw.postprocess(
                    use_camera_wb=True,
                    half_size=True,
                    no_auto_bright=False,
                    output_bps=8,
                    output_color=rawpy.ColorSpace.sRGB,
                )
                original_image = Image.fromarray(data, "RGB")
            elif thumbnail.format == rawpy.ThumbFormat.JPEG:
                original_image = Image.open(BytesIO(thumbnail.data))
            else:
                original_image = Image.fromarray(thumbnail.data, "RGB")
        original = _preview_array(original_image, max_edge)
        return original, original.copy(), "NEF 机内 JPEG 近似预览"
    else:
        original = _preview_array(Image.open(path), max_edge)
        return original, original.copy(), "JPEG 近似预览"


def load_export_image(path: Path | str, max_edge: int = 6200) -> np.ndarray:
    """Decode a full-quality export surface while bounding peak laptop memory."""
    path = Path(path)
    if path.suffix.lower() in (".nef", ".nrw"):
        try:
            import rawpy
        except ImportError as exc:
            raise RuntimeError("缺少 RAW 解码组件 rawpy") from exc
        with rawpy.imread(str(path)) as raw:
            data = raw.postprocess(
                use_camera_wb=True,
                half_size=False,
                no_auto_bright=False,
                output_bps=8,
                output_color=rawpy.ColorSpace.sRGB,
            )
        image = Image.fromarray(data, "RGB")
    else:
        image = Image.open(path).convert("RGB")
    if max(image.size) > max_edge:
        image.thumbnail((max_edge, max_edge), Image.Resampling.LANCZOS)
    return np.asarray(image, dtype=np.float32) / 255.0


def save_rgb(path: Path | str, rgb: np.ndarray, quality: int = 95) -> None:
    image = Image.fromarray(np.clip(rgb * 255.0 + 0.5, 0, 255).astype(np.uint8), "RGB")
    image.save(path, quality=quality, subsampling=0)


def resize_for_fit(rgb: np.ndarray, max_edge: int = 320) -> np.ndarray:
    image = Image.fromarray(np.clip(rgb * 255.0 + 0.5, 0, 255).astype(np.uint8), "RGB")
    image.thumbnail((max_edge, max_edge), Image.Resampling.BILINEAR)
    return np.asarray(image, dtype=np.float32) / 255.0


def rgb_to_hsv(rgb: np.ndarray) -> np.ndarray:
    rgb = np.asarray(rgb, dtype=np.float32)
    maximum = rgb.max(axis=-1)
    minimum = rgb.min(axis=-1)
    delta = maximum - minimum
    saturation = np.divide(delta, maximum, out=np.zeros_like(delta), where=maximum > 1e-8)
    hue = np.zeros_like(maximum)
    mask = delta > 1e-8
    red = mask & (maximum == rgb[..., 0])
    green = mask & (maximum == rgb[..., 1])
    blue = mask & (maximum == rgb[..., 2])
    hue[red] = ((rgb[..., 1][red] - rgb[..., 2][red]) / delta[red]) % 6.0
    hue[green] = (rgb[..., 2][green] - rgb[..., 0][green]) / delta[green] + 2.0
    hue[blue] = (rgb[..., 0][blue] - rgb[..., 1][blue]) / delta[blue] + 4.0
    hue /= 6.0
    return np.stack((hue, saturation, maximum), axis=-1)


def hsv_to_rgb(hsv: np.ndarray) -> np.ndarray:
    hsv = np.asarray(hsv, dtype=np.float32)
    h = (hsv[..., 0] % 1.0) * 6.0
    s = np.clip(hsv[..., 1], 0.0, 1.0)
    v = np.clip(hsv[..., 2], 0.0, 1.0)
    i = np.floor(h).astype(np.int32)
    f = h - i
    p = v * (1.0 - s)
    q = v * (1.0 - s * f)
    t = v * (1.0 - s * (1.0 - f))
    choices = (
        np.stack((v, t, p), axis=-1),
        np.stack((q, v, p), axis=-1),
        np.stack((p, v, t), axis=-1),
        np.stack((p, q, v), axis=-1),
        np.stack((t, p, v), axis=-1),
        np.stack((v, p, q), axis=-1),
    )
    result = np.empty_like(choices[0])
    for sector, values in enumerate(choices):
        selected = (i % 6) == sector
        result[selected] = values[selected]
    return result


def _circular_distance(a: np.ndarray, b: float) -> np.ndarray:
    return np.abs((a - b + 180.0) % 360.0 - 180.0)


def _apply_luma_curve(rgb: np.ndarray, curve: np.ndarray) -> np.ndarray:
    old_luma = np.tensordot(rgb, LUMA, axes=([-1], [0]))
    x = np.linspace(0.0, 1.0, len(curve), dtype=np.float32)
    new_luma = np.interp(old_luma, x, np.clip(curve, 0.0, 1.0)).astype(np.float32)
    ratio = np.divide(new_luma, old_luma, out=np.ones_like(new_luma), where=old_luma > 1e-5)
    adjusted = rgb * ratio[..., None]
    adjusted[old_luma <= 1e-5] = new_luma[old_luma <= 1e-5, None]
    return np.clip(adjusted, 0.0, 1.0)


def _normalised_basis(values: np.ndarray) -> np.ndarray:
    peak = float(np.max(np.abs(values)))
    return values / peak if peak > 1e-8 else values


def _record_signed(profile: FlexibleProfile, record_id: int) -> float:
    payload = profile.records.get(record_id)
    if not payload or payload[0] in (0x01, 0xFF):
        return 0.0
    return float(payload[0] - 0x80)


def _safe_tone_envelope(values: np.ndarray) -> np.ndarray:
    """Return a strictly increasing, endpoint-preserving camera-safe curve.

    Z5 custom curves are global.  A local Flexible Color adjustment must never
    be allowed to create a long 0/32767 plateau after projection.  The envelope
    limits the global result to roughly 1.15 stops of compression at either end
    and retains a 25% identity component so 15-bit quantisation stays strictly
    increasing.
    """
    x = np.linspace(0.0, 1.0, 256, dtype=np.float32)
    target = np.asarray(values, dtype=np.float32)
    target = np.where(np.isnan(target), x, target)
    target = np.where(np.isposinf(target), 1.0, target)
    target = np.where(np.isneginf(target), 0.0, target)
    target = np.clip(target, 0.0, 1.0)
    target[0], target[-1] = 0.0, 1.0
    target = _weighted_monotonic_curve(x, target, np.ones(256, dtype=np.float32))
    target = x * 0.25 + target * 0.75
    lower = x * 0.45
    upper = 1.0 - (1.0 - x) * 0.45
    target = np.clip(target, lower, upper)
    target[0], target[-1] = 0.0, 1.0
    return target.astype(np.float32)


def _flexible_tone_curve(profile: FlexibleProfile) -> np.ndarray:
    x = np.linspace(0.0, 1.0, 256, dtype=np.float32)
    y = np.asarray(profile.curve, dtype=np.float32) / 32767.0 if profile.curve else x.copy()

    # Flexible Color controls describe regions, not offsets at x=0 or x=1.
    # Endpoint-preserving bases avoid the old failure where Shadows=-44 moved
    # every input below 14% to exact black.
    contrast = _record_signed(profile, 0x1900) / 100.0
    contrast_basis = _normalised_basis(4.0 * x * (1.0 - x) * (x - 0.5))
    shadow_basis = _normalised_basis(4.0 * x * (1.0 - x) ** 2)
    highlight_basis = _normalised_basis(4.0 * x**2 * (1.0 - x))
    black_basis = _normalised_basis(x * (1.0 - x) ** 4)
    white_basis = _normalised_basis(x**4 * (1.0 - x))
    y += contrast * contrast_basis * 0.08
    y += (profile.shadows / 100.0) * shadow_basis * 0.10
    y += (profile.highlights / 100.0) * highlight_basis * 0.08
    y += (profile.black_level / 100.0) * black_basis * 0.08
    y += (profile.white_level / 100.0) * white_basis * 0.08
    return _safe_tone_envelope(y)


def apply_flexible(rgb: np.ndarray, profile: FlexibleProfile) -> np.ndarray:
    result = _apply_luma_curve(np.asarray(rgb, dtype=np.float32), _flexible_tone_curve(profile))
    hsv = rgb_to_hsv(result)
    hue_degrees = hsv[..., 0] * 360.0
    hue_delta = np.zeros_like(hue_degrees)
    chroma_delta = np.zeros_like(hue_degrees)
    brightness_delta = np.zeros_like(hue_degrees)
    total = np.zeros_like(hue_degrees)
    for name, anchor in zip(BLENDER_NAMES, HUE_ANCHORS):
        band = profile.blender[name]
        distance = _circular_distance(hue_degrees, float(anchor))
        weight = np.clip(1.0 - distance / 60.0, 0.0, 1.0) ** 2
        total += weight
        hue_delta += weight * band.hue * 0.3
        chroma_delta += weight * band.chroma
        brightness_delta += weight * band.brightness
    total = np.maximum(total, 1e-6)
    hsv[..., 0] = (hsv[..., 0] + (hue_delta / total) / 360.0) % 1.0
    global_saturation = 1.0 + profile.flexible_saturation / 100.0
    hsv[..., 1] = np.clip(hsv[..., 1] * global_saturation * (1.0 + (chroma_delta / total) / 100.0), 0.0, 1.0)
    hsv[..., 2] = np.clip(hsv[..., 2] + (brightness_delta / total) / 250.0, 0.0, 1.0)
    result = hsv_to_rgb(hsv)

    luma = np.tensordot(result, LUMA, axes=([-1], [0]))
    blend_width = 0.14 + np.clip(profile.blending, 0.0, 100.0) / 100.0 * 0.28
    pivot = profile.balance / 500.0
    masks = {
        "shadows": 1.0 / (1.0 + np.exp((luma - (0.30 + pivot)) / blend_width)),
        "highlights": 1.0 / (1.0 + np.exp(((0.70 + pivot) - luma) / blend_width)),
    }
    masks["midtones"] = np.clip(1.0 - masks["shadows"] - masks["highlights"], 0.0, 1.0)
    for name in ("shadows", "midtones", "highlights"):
        grade = profile.grading[name]
        if abs(grade.chroma) < 1e-6 and abs(grade.brightness) < 1e-6:
            continue
        tint_hsv = np.array([grade.hue / 360.0, min(abs(grade.chroma) / 100.0, 1.0), 0.72], dtype=np.float32)
        tint = hsv_to_rgb(tint_hsv)
        amount = masks[name] * abs(grade.chroma) / 100.0 * 0.28
        result = result * (1.0 - amount[..., None]) + tint * amount[..., None]
        result += (masks[name] * grade.brightness / 500.0)[..., None]
    return np.clip(result, 0.0, 1.0)


def apply_base_profile(rgb: np.ndarray, base_profile: int) -> np.ndarray:
    """Approximate a Nikon built-in base Picture Control for fitting/preview.

    The approximation is deliberately modest: the exported NP3 stores the
    real Nikon base identifier, so NX Studio and the Z5 use Nikon's rendering.
    Its purpose here is to let the optimizer account for the large contrast
    and chroma headroom differences between Standard, Vivid, Neutral,
    Portrait and Landscape instead of pretending that all five are Standard.
    """
    source = np.asarray(rgb, dtype=np.float32)
    contrast, saturation = BASE_PROFILE_RESPONSE.get(base_profile, BASE_PROFILE_RESPONSE[0x0001])
    luma = np.tensordot(source, CLASSIC_LUMA, axes=([-1], [0]))
    adjusted_luma = np.clip((luma - 0.5) * contrast + 0.5, 0.0, 1.0)
    result = source + (adjusted_luma - luma)[..., None]
    result = adjusted_luma[..., None] + (result - adjusted_luma[..., None]) * saturation

    # Small selective terms distinguish Nikon's portrait/landscape starting
    # points during fitting.  They are preview models, not baked into output.
    if base_profile in (0x0486, 0x04C7):
        hsv = rgb_to_hsv(np.clip(result, 0.0, 1.0))
        hue = hsv[..., 0] * 360.0
        sat = hsv[..., 1]
        if base_profile == 0x0486:
            mask = np.clip(1.0 - _circular_distance(hue, 28.0) / 42.0, 0.0, 1.0)
            mask *= np.clip((sat - 0.05) / 0.35, 0.0, 1.0)
            hsv[..., 0] = (hsv[..., 0] - mask * 1.5 / 360.0) % 1.0
            hsv[..., 1] *= 1.0 - mask * 0.035
        else:
            mask = np.maximum(
                np.clip(1.0 - _circular_distance(hue, 120.0) / 72.0, 0.0, 1.0),
                np.clip(1.0 - _circular_distance(hue, 220.0) / 65.0, 0.0, 1.0),
            )
            hsv[..., 1] *= 1.0 + mask * 0.055
        result = hsv_to_rgb(hsv)
    return np.clip(result, 0.0, 1.0)


def _classic_saturation_factor(value: float) -> float:
    """Map Nikon's -3..+3 classic control to an approximate chroma factor."""
    bounded = max(-3.0, min(3.0, float(value)))
    if bounded >= 0.0:
        return 1.0 + bounded * 0.50
    return max(0.0, 1.0 + bounded / 3.0)


def _saturation_parameter(factor: float) -> float:
    """Inverse of ``_classic_saturation_factor`` for optimizer seeding."""
    factor = max(0.0, float(factor))
    if factor >= 1.0:
        return (factor - 1.0) / 0.50
    return (factor - 1.0) * 3.0


def _apply_classic_chunk(
    rgb: np.ndarray,
    dense_curve: np.ndarray,
    cosine: float,
    sine: float,
    saturation: float,
    base_profile: int,
    apply_base: bool = True,
) -> np.ndarray:
    source = apply_base_profile(rgb, base_profile) if apply_base else np.asarray(rgb, dtype=np.float32)
    red, green, blue = source[..., 0], source[..., 1], source[..., 2]
    old_luma = red * 0.299 + green * 0.587 + blue * 0.114
    indices = np.clip(old_luma * 65535.0 + 0.5, 0, 65535).astype(np.uint16)
    new_luma = dense_curve[indices]
    in_phase = red * 0.595716 - green * 0.274453 - blue * 0.321263
    quadrature = red * 0.211456 - green * 0.522591 + blue * 0.311135
    rotated_i = (in_phase * cosine - quadrature * sine) * saturation
    rotated_q = (in_phase * sine + quadrature * cosine) * saturation
    result = np.empty_like(source)
    result[..., 0] = new_luma + 0.9563 * rotated_i + 0.6210 * rotated_q
    result[..., 1] = new_luma - 0.2721 * rotated_i - 0.6474 * rotated_q
    result[..., 2] = new_luma - 1.1070 * rotated_i + 1.7046 * rotated_q
    return np.clip(result, 0.0, 1.0, out=result)


def _apply_classic_controls(
    rgb: np.ndarray,
    curve: np.ndarray,
    parameters: Dict[str, float],
    base_profile: int = 0x0001,
    apply_base: bool = True,
) -> np.ndarray:
    """Apply classic global controls with a memory-bounded YIQ path.

    A 24 MP Z5 frame makes a conventional HSV conversion allocate many
    full-frame temporary arrays.  YIQ lets us rotate hue and scale chroma with
    three scalar planes, while a dense luminance LUT avoids float64
    interpolation.  The output target is 8-bit JPEG, so a 16-bit LUT is beyond
    the precision carried by the export.
    """
    curve = np.asarray(curve, dtype=np.float32)
    dense_curve = np.interp(
        np.linspace(0.0, 1.0, 65536, dtype=np.float32),
        np.linspace(0.0, 1.0, len(curve), dtype=np.float32),
        curve,
    ).astype(np.float32)
    # YIQ's positive phase rotation moves HSV hue in the negative direction;
    # invert it so a positive Nikon-style value means a positive hue shift.
    angle = math.radians(parameters.get("hue", 0.0) * -12.0)
    cosine, sine = math.cos(angle), math.sin(angle)
    saturation = _classic_saturation_factor(parameters.get("saturation", 0.0))
    source = np.asarray(rgb, dtype=np.float32)
    if source.ndim == 3 and source.shape[0] * source.shape[1] > 4_000_000:
        # Keep roughly two million pixels per working set.  This avoids several
        # simultaneous 24 MP temporary planes and the severe paging they cause
        # on the target 16 GB laptop.
        rows_per_chunk = max(64, 2_000_000 // max(source.shape[1], 1))
        result = np.empty_like(source)
        for start in range(0, source.shape[0], rows_per_chunk):
            end = min(source.shape[0], start + rows_per_chunk)
            result[start:end] = _apply_classic_chunk(
                source[start:end],
                dense_curve,
                cosine,
                sine,
                saturation,
                base_profile,
                apply_base,
            )
        return result
    return _apply_classic_chunk(source, dense_curve, cosine, sine, saturation, base_profile, apply_base)


def apply_candidate(rgb: np.ndarray, candidate: Candidate) -> np.ndarray:
    """Render the shared NP3/NCP candidate approximation."""
    curve = np.asarray(candidate.curve, dtype=np.float32) / 32767.0
    return _apply_classic_controls(rgb, curve, candidate.parameters, candidate.base_profile)


def z5_scalar_curve(parameters: Dict[str, float]) -> np.ndarray:
    """Reconstruct the tone response represented by the exported 0300 NP3."""
    x = np.linspace(0.0, 1.0, 256, dtype=np.float32)
    slope = 1.0 + float(parameters.get("contrast", 0.0)) * 0.15
    midpoint = 0.5 + float(parameters.get("brightness", 0.0)) * 0.10
    return np.clip((x - 0.5) * slope + midpoint, 0.0, 1.0)


def apply_z5_prediction(rgb: np.ndarray, candidate: Candidate) -> np.ndarray:
    """Predict the controls actually written into the 0300 Z5 NP3."""
    curve = (
        np.asarray(candidate.curve, dtype=np.float32) / 32767.0
        if candidate.uses_custom_curve
        else z5_scalar_curve(candidate.parameters)
    )
    return _apply_classic_controls(rgb, curve, candidate.parameters, candidate.base_profile)


def apply_preview_prediction(rgb: np.ndarray, candidate: Candidate) -> np.ndarray:
    """Apply only the converted delta to an already camera-rendered preview.

    The embedded JPEG already contains a Nikon base Picture Control. Applying
    our approximate base model again would double the contrast/saturation and
    make the preview look more confident than it is.
    """
    curve = (
        np.asarray(candidate.curve, dtype=np.float32) / 32767.0
        if candidate.uses_custom_curve
        else z5_scalar_curve(candidate.parameters)
    )
    return _apply_classic_controls(
        rgb,
        curve,
        candidate.parameters,
        candidate.base_profile,
        apply_base=False,
    )


def synthetic_color_samples(levels: int = 17) -> np.ndarray:
    values = np.linspace(0.0, 1.0, levels, dtype=np.float32)
    grid = np.stack(np.meshgrid(values, values, values, indexing="ij"), axis=-1).reshape(-1, 3)
    skin = np.array(
        [[0.82, 0.62, 0.50], [0.62, 0.39, 0.28], [0.95, 0.78, 0.66], [0.42, 0.24, 0.18]],
        dtype=np.float32,
    )
    return np.concatenate((grid, np.repeat(skin, 80, axis=0)), axis=0)


def candidate_weights(rgb: np.ndarray, mode: str) -> np.ndarray:
    hsv = rgb_to_hsv(rgb)
    hue = hsv[..., 0] * 360.0
    sat = hsv[..., 1]
    luma = np.tensordot(rgb, LUMA, axes=([-1], [0]))
    weights = np.ones_like(luma, dtype=np.float32)
    if mode == "skin":
        skin = (((hue <= 55.0) | (hue >= 345.0)) & (sat > 0.08) & (sat < 0.80) & (luma > 0.12))
        weights += skin.astype(np.float32) * 5.0
    elif mode == "landscape":
        landscape = (sat > 0.28) & (((hue >= 55.0) & (hue <= 210.0)) | (hue >= 330.0))
        weights += landscape.astype(np.float32) * 4.0
    elif mode == "tonal":
        weights += ((luma < 0.28) | (luma > 0.72)).astype(np.float32) * 4.5
    return weights


def _weighted_monotonic_curve(
    source_luma: np.ndarray,
    target_luma: np.ndarray,
    weights: np.ndarray,
) -> np.ndarray:
    """Fit a smooth monotonic 256-point luminance mapping."""
    bins = np.clip((source_luma * 255.0 + 0.5).astype(np.int32), 0, 255)
    mass = np.bincount(bins, weights=weights, minlength=256).astype(np.float64)
    sums = np.bincount(bins, weights=weights * target_luma, minlength=256).astype(np.float64)
    valid = mass > 1e-8
    if np.count_nonzero(valid) < 2:
        return np.linspace(0.0, 1.0, 256, dtype=np.float32)

    raw = np.divide(sums, mass, out=np.zeros(256, dtype=np.float64), where=valid)
    indices = np.arange(256)
    filled = np.interp(indices, indices[valid], raw[valid])
    kernel = np.array([1.0, 2.0, 3.0, 4.0, 3.0, 2.0, 1.0], dtype=np.float64)
    padded_sums = np.pad(sums, (3, 3), mode="edge")
    padded_mass = np.pad(mass, (3, 3), mode="edge")
    smooth_mass = np.convolve(padded_mass, kernel, mode="valid")
    smooth = np.divide(
        np.convolve(padded_sums, kernel, mode="valid"),
        smooth_mass,
        out=filled.copy(),
        where=smooth_mass > 1e-8,
    )
    values = np.where(valid, raw * 0.72 + smooth * 0.28, smooth)

    # Weighted pool-adjacent-violators avoids the staircase overshoot caused
    # by a simple maximum-accumulate pass around sparse/noisy bins.
    block_values: list[float] = []
    block_weights: list[float] = []
    block_starts: list[int] = []
    block_ends: list[int] = []
    fallback_weight = max(float(np.median(mass[valid])) * 0.03, 1e-3)
    for index, value in enumerate(values):
        block_values.append(float(value))
        block_weights.append(max(float(mass[index]), fallback_weight))
        block_starts.append(index)
        block_ends.append(index)
        while len(block_values) >= 2 and block_values[-2] > block_values[-1]:
            right_value = block_values.pop()
            right_weight = block_weights.pop()
            right_end = block_ends.pop()
            block_starts.pop()
            left_value = block_values.pop()
            left_weight = block_weights.pop()
            left_start = block_starts.pop()
            block_ends.pop()
            merged_weight = left_weight + right_weight
            block_values.append((left_value * left_weight + right_value * right_weight) / merged_weight)
            block_weights.append(merged_weight)
            block_starts.append(left_start)
            block_ends.append(right_end)

    curve = np.empty(256, dtype=np.float32)
    for value, start, end in zip(block_values, block_starts, block_ends):
        curve[start : end + 1] = value
    return np.clip(curve, 0.0, 1.0)


def _yiq_planes(rgb: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    source = np.asarray(rgb, dtype=np.float32)
    red, green, blue = source[..., 0], source[..., 1], source[..., 2]
    y = red * 0.299 + green * 0.587 + blue * 0.114
    i = red * 0.595716 - green * 0.274453 - blue * 0.321263
    q = red * 0.211456 - green * 0.522591 + blue * 0.311135
    return y, i, q


def _render_yiq(
    luma: np.ndarray,
    in_phase: np.ndarray,
    quadrature: np.ndarray,
    saturation: float,
    hue: float,
) -> np.ndarray:
    angle = math.radians(hue * -12.0)
    cosine, sine = math.cos(angle), math.sin(angle)
    factor = _classic_saturation_factor(saturation)
    rotated_i = (in_phase * cosine - quadrature * sine) * factor
    rotated_q = (in_phase * sine + quadrature * cosine) * factor
    result = np.empty((len(luma), 3), dtype=np.float32)
    result[:, 0] = luma + 0.9563 * rotated_i + 0.6210 * rotated_q
    result[:, 1] = luma - 0.2721 * rotated_i - 0.6474 * rotated_q
    result[:, 2] = luma - 1.1070 * rotated_i + 1.7046 * rotated_q
    return np.clip(result, 0.0, 1.0)


def _quarter(value: float, minimum: float, maximum: float) -> float:
    return round(max(minimum, min(maximum, value)) * 4.0) / 4.0


GENERAL_COLOR_WEIGHTS = np.array(
    [0.14, 0.17, 0.13, 0.20, 0.12, 0.11, 0.06, 0.07],
    dtype=np.float32,
)


def _direct_base_profile(profile: FlexibleProfile, desired_saturation: float) -> int:
    """Use one measured, predictable base instead of guessing from local colour.

    A Flexible Color base (for example 0x0020) is not a Z5 classic base.  The
    previous saturation heuristic selected Vivid and then tried to cancel an
    unmeasured Vivid tone response with the custom curve.  Standard is the
    conservative Z5 reference and keeps conversion deterministic.
    """
    _ = profile, desired_saturation
    return 0x0001


def _direct_tone_curve(profile: FlexibleProfile, base_profile: int) -> np.ndarray:
    """Project Flexible Color tone controls onto one monotonic Z5 curve."""
    x = np.linspace(0.0, 1.0, 256, dtype=np.float32)
    target = _flexible_tone_curve(profile).astype(np.float32)

    # Colour Grading brightness is tonal-region based, so a small local
    # projection is meaningful.  Colour Blender brightness is colour-selective
    # and is deliberately excluded: green=-69 must never darken blue, skin or
    # the whole frame.
    blend_width = 0.14 + np.clip(profile.blending, 0.0, 100.0) / 100.0 * 0.28
    pivot = profile.balance / 500.0
    shadow_mask = 1.0 / (1.0 + np.exp((x - (0.30 + pivot)) / blend_width))
    highlight_mask = 1.0 / (1.0 + np.exp(((0.70 + pivot) - x) / blend_width))
    midtone_mask = np.clip(1.0 - shadow_mask - highlight_mask, 0.0, 1.0)
    endpoint_window = 4.0 * x * (1.0 - x)
    target += shadow_mask * endpoint_window * profile.grading["shadows"].brightness / 2500.0
    target += midtone_mask * endpoint_window * profile.grading["midtones"].brightness / 2500.0
    target += highlight_mask * endpoint_window * profile.grading["highlights"].brightness / 2500.0
    _ = base_profile
    return _safe_tone_envelope(target)


def translate_flexible_profile(profile: FlexibleProfile) -> Candidate:
    """Deterministically compress one 0310 recipe into one Z5 representation.

    Only parsed recipe fields participate.  A selected photo is deliberately
    absent from this function so conversion and exported bytes stay invariant.
    """
    # Only Flexible Color's true global saturation is representable as a Z5
    # global control. Local 8-colour chroma and grading tint are intentionally
    # not averaged; doing so changes colours that the recipe never targeted.
    desired_saturation = max(0.05, 1.0 + profile.flexible_saturation / 100.0)
    base_profile = _direct_base_profile(profile, desired_saturation)
    base_saturation = BASE_PROFILE_RESPONSE[base_profile][1]
    saturation = _quarter(
        _saturation_parameter(desired_saturation / base_saturation),
        -3.0,
        3.0,
    )

    # Every hue field in Flexible Color is selective. A global rotation cannot
    # preserve it, so zero is safer and more faithful for unaffected colours.
    hue = 0.0
    curve = _direct_tone_curve(profile, base_profile)
    x = np.linspace(0.0, 1.0, 256, dtype=np.float32)
    midpoint = float(np.interp(0.5, x, curve))
    low = float(np.interp(0.375, x, curve))
    high = float(np.interp(0.625, x, curve))

    parameters = {
        "sharpening": _quarter(_manual_value(profile, "sharpening", 3.0), -3.0, 9.0),
        "mid_range_sharpening": _quarter(
            _manual_value(profile, "mid_range_sharpening", 2.0), -5.0, 5.0
        ),
        "clarity": _quarter(_manual_value(profile, "clarity", 1.0), -5.0, 5.0),
        "contrast": _quarter(((high - low) / 0.25 - 1.0) / 0.15, -3.0, 3.0),
        "brightness": _quarter((midpoint - 0.5) / 0.10, -1.5, 1.5),
        "saturation": saturation,
        "hue": hue,
    }
    safe_name = "".join(ch for ch in profile.name if ch.isascii() and ch.isalnum())[:10] or "Z5LOOK"
    candidate = Candidate(
        key="z5",
        title="Z5 转换结果",
        description="由云创参数直接压缩，不受预览照片影响",
        parameters=parameters,
        curve=[int(round(value * 32767.0)) for value in curve],
        base_profile=base_profile,
        base_profile_name=BASE_PROFILE_NAMES[base_profile],
        uses_custom_curve=True,
        recommended_settings=(
            "白平衡：按拍摄场景设置",
            "动态 D-Lighting：建议关闭，避免重复改变影调",
            "曝光补偿：先从 0 EV 开始",
            f"机内名称建议：{safe_name}_Z5",
        ),
    )
    validate_candidate_safety(candidate)
    return candidate


def candidate_safety_report(candidate: Candidate) -> dict[str, float | int | bool]:
    curve = np.asarray(candidate.curve, dtype=np.int64)
    valid_length = len(curve) == 256
    if not valid_length:
        return {"ok": False, "length": int(len(curve))}
    differences = np.diff(curve)
    last_black = int(np.max(np.flatnonzero(curve == 0))) if np.any(curve == 0) else -1
    first_white = int(np.min(np.flatnonzero(curve == 32767))) if np.any(curve == 32767) else 256
    report: dict[str, float | int | bool] = {
        "ok": bool(
            curve[0] == 0
            and curve[-1] == 32767
            and np.all(differences > 0)
            and last_black == 0
            and first_white == 255
            and curve[26] / 32767.0 >= 0.04
            and curve[51] / 32767.0 >= 0.085
        ),
        "length": 256,
        "strictly_increasing": bool(np.all(differences > 0)),
        "last_black_index": last_black,
        "first_white_index": first_white,
        "output_at_10pct": float(curve[26] / 32767.0),
        "output_at_20pct": float(curve[51] / 32767.0),
    }
    return report


def validate_candidate_safety(candidate: Candidate) -> None:
    report = candidate_safety_report(candidate)
    if not report.get("ok"):
        raise ValueError(f"转换结果未通过暗部/高光安全检查：{report}")


def _manual_value(profile: FlexibleProfile, name: str, fallback: float) -> float:
    parameter = profile.parameters.get(name)
    if parameter and parameter.mode == "manual" and parameter.value is not None:
        return float(parameter.value)
    return fallback


def fit_candidate(
    original: np.ndarray,
    target: np.ndarray,
    mode: str,
    source_name: str,
    sharpening: float,
    clarity: float,
    mid_sharp: float,
    profile: Optional[FlexibleProfile] = None,
) -> Candidate:
    """Compress Flexible Color into the best Z5-representable classic look."""
    flat_original = np.asarray(original, dtype=np.float32).reshape(-1, 3)
    flat_target = np.asarray(target, dtype=np.float32).reshape(-1, 3)
    weights = candidate_weights(flat_original, mode).reshape(-1).astype(np.float32)
    style_change = np.mean(np.abs(flat_target - flat_original), axis=1)
    if mode == "landscape":
        weights *= 1.0 + np.clip(style_change / 0.055, 0.0, 4.0)
    elif mode == "tonal":
        target_luma = flat_target @ LUMA
        weights *= 1.0 + np.clip(np.abs(target_luma - flat_original @ LUMA) / 0.06, 0.0, 3.0)

    sample_count = min(len(flat_original), 24000)
    sample_indices = np.linspace(0, len(flat_original) - 1, sample_count, dtype=np.int64)
    target_sample = flat_target[sample_indices]
    weight_sample = weights[sample_indices]
    weight_sum = max(float(np.sum(weight_sample)), 1e-8)
    target_y, target_i, target_q = _yiq_planes(target_sample)
    target_complex = target_i.astype(np.float64) + 1j * target_q.astype(np.float64)

    mode_mix = {
        "overall": (0.45, 0.55),
        "skin": (0.32, 0.68),
        "landscape": (0.20, 0.80),
        "tonal": (0.78, 0.22),
    }[mode]
    prior_mix = {"overall": 0.18, "skin": 0.10, "landscape": 0.42, "tonal": 0.06}[mode]
    flexible_factor = 1.0 + (profile.flexible_saturation / 100.0 if profile is not None else 0.0)
    best: Optional[tuple[float, int, np.ndarray, float, float]] = None
    base_profiles = MODE_BASE_PROFILES[mode]
    if profile is not None and mode == "landscape":
        if profile.flexible_saturation >= 8.0:
            # A clearly positive global Flexible Color saturation setting is
            # creator intent, not noise to be averaged away.  Vivid gives the
            # Z5 enough chroma headroom before its global control is applied.
            base_profiles = (0x00C3,)
        elif profile.flexible_saturation <= -8.0:
            base_profiles = (0x03C2, 0x0001)
    intent_fraction = {"overall": 0.70, "skin": 0.55, "landscape": 1.00, "tonal": 0.40}[mode]
    intended_effective_saturation = max(
        0.05,
        1.0 + (profile.flexible_saturation / 100.0 * intent_fraction if profile is not None else 0.0),
    )

    for base_profile in base_profiles:
        based = apply_base_profile(flat_original, base_profile)
        source_luma = based @ CLASSIC_LUMA
        target_luma = flat_target @ CLASSIC_LUMA
        curve = _weighted_monotonic_curve(source_luma, target_luma, weights)
        toned = _apply_classic_controls(
            flat_original,
            curve,
            {"saturation": 0.0, "hue": 0.0},
            base_profile,
        )
        toned_sample = toned[sample_indices]
        source_y, source_i, source_q = _yiq_planes(toned_sample)
        source_complex = source_i.astype(np.float64) + 1j * source_q.astype(np.float64)

        chroma_reliability = np.clip(np.abs(source_complex) * 10.0, 0.05, 1.0)
        color_weights = weight_sample.astype(np.float64) * chroma_reliability
        denominator = np.sum(color_weights * np.abs(source_complex) ** 2)
        if denominator > 1e-12:
            coefficient = np.sum(color_weights * target_complex * np.conj(source_complex)) / denominator
            seed_factor = abs(coefficient)
            seed_hue = -math.degrees(math.atan2(coefficient.imag, coefficient.real)) / 12.0
        else:
            seed_factor, seed_hue = 1.0, 0.0
        seed_saturation = _saturation_parameter(seed_factor)

        base_saturation = BASE_PROFILE_RESPONSE[base_profile][1]
        prior_saturation = _saturation_parameter(max(0.05, flexible_factor / base_saturation))
        seed_saturation = seed_saturation * (1.0 - prior_mix) + prior_saturation * prior_mix
        seed_saturation = _quarter(seed_saturation, -3.0, 3.0)
        seed_hue = _quarter(seed_hue, -3.0, 3.0)
        saturation_values = sorted(
            {_quarter(seed_saturation + step * 0.25, -3.0, 3.0) for step in range(-3, 4)}
            | {_quarter(prior_saturation, -3.0, 3.0)}
        )
        raw_intent_parameter = max(
            -3.0,
            min(3.0, _saturation_parameter(intended_effective_saturation / base_saturation)),
        )
        if profile is not None and profile.flexible_saturation > 2.0:
            if mode == "landscape":
                raw_intent_parameter = max(0.0, raw_intent_parameter)
            intent_parameter = math.ceil(raw_intent_parameter * 4.0 - 1e-8) / 4.0
        elif profile is not None and profile.flexible_saturation < -2.0:
            intent_parameter = math.floor(raw_intent_parameter * 4.0 + 1e-8) / 4.0
        else:
            intent_parameter = _quarter(raw_intent_parameter, -3.0, 3.0)
        saturation_values = sorted(set(saturation_values) | {intent_parameter})
        if profile is not None and profile.flexible_saturation > 2.0:
            saturation_values = [value for value in saturation_values if value >= intent_parameter]
        elif profile is not None and profile.flexible_saturation < -2.0:
            saturation_values = [value for value in saturation_values if value <= intent_parameter]
        hue_values = sorted(
            {_quarter(seed_hue + step * 0.25, -3.0, 3.0) for step in range(-3, 4)} | {0.0}
        )

        tone_error = float(np.sum(weight_sample * (source_y - target_y) ** 2) / weight_sum)
        for saturation in saturation_values:
            for hue in hue_values:
                rendered = _render_yiq(source_y, source_i, source_q, saturation, hue)
                rendered_y, rendered_i, rendered_q = _yiq_planes(rendered)
                color_error = float(
                    np.sum(weight_sample * ((rendered_i - target_i) ** 2 + (rendered_q - target_q) ** 2))
                    / weight_sum
                )
                rgb_error = float(
                    np.sum(weight_sample[:, None] * (rendered - target_sample) ** 2) / (weight_sum * 3.0)
                )
                clipped_tone_error = float(
                    np.sum(weight_sample * (rendered_y - target_y) ** 2) / weight_sum
                )
                objective = (
                    mode_mix[0] * (tone_error * 0.55 + clipped_tone_error * 0.45)
                    + mode_mix[1] * color_error * 1.45
                    + rgb_error * 0.12
                )
                if best is None or objective < best[0]:
                    best = (objective, base_profile, curve, saturation, hue)

    assert best is not None
    _, base_profile, curve, saturation, hue = best
    x = np.linspace(0.0, 1.0, 256, dtype=np.float32)
    midpoint = float(np.interp(0.5, x, curve))
    low = float(np.interp(0.375, x, curve))
    high = float(np.interp(0.625, x, curve))
    brightness = (midpoint - 0.5) / 0.10
    contrast = ((high - low) / 0.25 - 1.0) / 0.15
    parameters = {
        "sharpening": _quarter(sharpening, -3.0, 9.0),
        "mid_range_sharpening": _quarter(mid_sharp, -5.0, 5.0),
        "clarity": _quarter(clarity, -5.0, 5.0),
        "contrast": _quarter(contrast, -3.0, 3.0),
        "brightness": _quarter(brightness, -1.5, 1.5),
        "saturation": saturation,
        "hue": hue,
    }
    titles = {
        "overall": ("整体匹配", "均衡还原影调与整体色彩"),
        "skin": ("肤色优先", "优先保护橙红色与中等亮度肤色"),
        "landscape": ("色彩风格优先", "优先保留原滤镜的色彩倾向与浓度"),
        "tonal": ("影调优先", "优先还原高光、阴影与明暗层次"),
    }
    title, description = titles[mode]
    safe_name = "".join(ch for ch in source_name if ch.isascii() and ch.isalnum())[:10] or "Z5LOOK"
    base_name = BASE_PROFILE_NAMES[base_profile]
    return Candidate(
        key=mode,
        title=title,
        description=f"{description}；基础优化校准：{base_name}",
        parameters=parameters,
        curve=[int(round(value * 32767.0)) for value in curve],
        base_profile=base_profile,
        base_profile_name=base_name,
        uses_custom_curve=True,
        recommended_settings=(
            "白平衡：自动（保留暖色）",
            "动态 D-Lighting：关闭或标准，避免重复提亮阴影",
            "曝光补偿：先从 0 EV 开始",
            f"机内名称建议：{safe_name}_{mode[:2].upper()}",
        ),
    )


def srgb_to_lab(rgb: np.ndarray) -> np.ndarray:
    rgb = np.clip(np.asarray(rgb, dtype=np.float32), 0.0, 1.0)
    linear = np.where(rgb <= 0.04045, rgb / 12.92, ((rgb + 0.055) / 1.055) ** 2.4)
    matrix = np.array(
        [[0.4124564, 0.3575761, 0.1804375], [0.2126729, 0.7151522, 0.0721750], [0.0193339, 0.1191920, 0.9503041]],
        dtype=np.float32,
    )
    xyz = linear @ matrix.T
    xyz /= np.array([0.95047, 1.0, 1.08883], dtype=np.float32)
    delta = 6.0 / 29.0
    f = np.where(xyz > delta**3, np.cbrt(xyz), xyz / (3.0 * delta**2) + 4.0 / 29.0)
    return np.stack((116.0 * f[..., 1] - 16.0, 500.0 * (f[..., 0] - f[..., 1]), 200.0 * (f[..., 1] - f[..., 2])), axis=-1)


def delta_e_2000(lab1: np.ndarray, lab2: np.ndarray) -> np.ndarray:
    l1, a1, b1 = np.moveaxis(np.asarray(lab1, dtype=np.float64), -1, 0)
    l2, a2, b2 = np.moveaxis(np.asarray(lab2, dtype=np.float64), -1, 0)
    c1 = np.sqrt(a1 * a1 + b1 * b1)
    c2 = np.sqrt(a2 * a2 + b2 * b2)
    c_bar = (c1 + c2) / 2.0
    g = 0.5 * (1.0 - np.sqrt(c_bar**7 / (c_bar**7 + 25.0**7 + 1e-30)))
    ap1, ap2 = (1.0 + g) * a1, (1.0 + g) * a2
    cp1, cp2 = np.sqrt(ap1**2 + b1**2), np.sqrt(ap2**2 + b2**2)
    hp1 = np.mod(np.degrees(np.arctan2(b1, ap1)), 360.0)
    hp2 = np.mod(np.degrees(np.arctan2(b2, ap2)), 360.0)
    dl = l2 - l1
    dc = cp2 - cp1
    dh_raw = hp2 - hp1
    dh = np.where(cp1 * cp2 == 0, 0.0, np.where(dh_raw > 180.0, dh_raw - 360.0, np.where(dh_raw < -180.0, dh_raw + 360.0, dh_raw)))
    d_h = 2.0 * np.sqrt(cp1 * cp2) * np.sin(np.radians(dh / 2.0))
    l_bar = (l1 + l2) / 2.0
    c_bar_p = (cp1 + cp2) / 2.0
    h_sum = hp1 + hp2
    h_bar = np.where(cp1 * cp2 == 0, h_sum, np.where(np.abs(hp1 - hp2) <= 180.0, h_sum / 2.0, np.where(h_sum < 360.0, (h_sum + 360.0) / 2.0, (h_sum - 360.0) / 2.0)))
    t = 1.0 - 0.17 * np.cos(np.radians(h_bar - 30.0)) + 0.24 * np.cos(np.radians(2.0 * h_bar)) + 0.32 * np.cos(np.radians(3.0 * h_bar + 6.0)) - 0.20 * np.cos(np.radians(4.0 * h_bar - 63.0))
    sl = 1.0 + 0.015 * (l_bar - 50.0) ** 2 / np.sqrt(20.0 + (l_bar - 50.0) ** 2)
    sc = 1.0 + 0.045 * c_bar_p
    sh = 1.0 + 0.015 * c_bar_p * t
    delta_theta = 30.0 * np.exp(-((h_bar - 275.0) / 25.0) ** 2)
    rc = 2.0 * np.sqrt(c_bar_p**7 / (c_bar_p**7 + 25.0**7 + 1e-30))
    rt = -rc * np.sin(np.radians(2.0 * delta_theta))
    return np.sqrt((dl / sl) ** 2 + (dc / sc) ** 2 + (d_h / sh) ** 2 + rt * (dc / sc) * (d_h / sh))


def score_candidate(original: np.ndarray, target: np.ndarray, candidate: Candidate) -> Candidate:
    predicted = apply_z5_prediction(original, candidate)
    flat_original = np.asarray(original, dtype=np.float32).reshape(-1, 3)
    flat_target = np.asarray(target, dtype=np.float32).reshape(-1, 3)
    flat_predicted = np.asarray(predicted, dtype=np.float32).reshape(-1, 3)
    sample_count = min(len(flat_original), 50000)
    indices = np.linspace(0, len(flat_original) - 1, sample_count, dtype=np.int64)
    flat_original = flat_original[indices]
    flat_target = flat_target[indices]
    flat_predicted = flat_predicted[indices]
    lab_original = srgb_to_lab(flat_original)
    lab_target = srgb_to_lab(flat_target)
    lab_predicted = srgb_to_lab(flat_predicted)
    delta = delta_e_2000(lab_target, lab_predicted)
    target_luma = flat_target @ LUMA
    original_luma = flat_original @ LUMA
    predicted_luma = flat_predicted @ LUMA
    candidate.mean_delta_e = float(np.mean(delta))
    candidate.p95_delta_e = float(np.percentile(delta, 95))
    candidate.luminance_rmse = float(np.sqrt(np.mean((target_luma - predicted_luma) ** 2)))

    baseline_chroma = float(np.sqrt(np.mean((lab_original[:, 1:] - lab_target[:, 1:]) ** 2)))
    predicted_chroma = float(np.sqrt(np.mean((lab_predicted[:, 1:] - lab_target[:, 1:]) ** 2)))
    baseline_tone = float(np.sqrt(np.mean((original_luma - target_luma) ** 2)))
    if baseline_chroma < 1e-4:
        candidate.color_retention = 100.0 if predicted_chroma < 0.25 else 0.0
    else:
        candidate.color_retention = float(np.clip(100.0 * (1.0 - predicted_chroma / baseline_chroma), 0.0, 100.0))
    if baseline_tone < 1e-5:
        candidate.tone_retention = 100.0 if candidate.luminance_rmse < 0.002 else 0.0
    else:
        candidate.tone_retention = float(
            np.clip(100.0 * (1.0 - candidate.luminance_rmse / baseline_tone), 0.0, 100.0)
        )
    candidate.score = float(
        np.clip(candidate.color_retention * 0.62 + candidate.tone_retention * 0.38, 0.0, 100.0)
    )
    return candidate
