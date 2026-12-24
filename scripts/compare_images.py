"""Mean and P95 ΔE2000 between two sRGB renderings of the same photo."""
import argparse
from pathlib import Path

import numpy as np
import tifffile
from PIL import Image

from z7colorlab.color_engine import delta_e_2000, srgb_to_lab


def load(path: Path, edge: int = 900) -> np.ndarray:
    if path.suffix.lower() in (".tif", ".tiff"):
        data = tifffile.imread(path)[..., :3]
        if data.dtype == np.uint16:
            data = np.round(data / 257).astype(np.uint8)
        image = Image.fromarray(data)
    else:
        image = Image.open(path).convert("RGB")
    image.thumbnail((edge, edge), Image.Resampling.BOX)
    return np.asarray(image, dtype=np.float32) / 255


def compare(first: np.ndarray, second: np.ndarray) -> tuple[float, float]:
    if first.shape != second.shape:
        raise ValueError(f"尺寸不一致：{first.shape} / {second.shape}")
    delta = delta_e_2000(srgb_to_lab(first), srgb_to_lab(second))
    return float(delta.mean()), float(np.percentile(delta, 95))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("first", type=Path)
    parser.add_argument("second", type=Path)
    args = parser.parse_args()
    mean, p95 = compare(load(args.first), load(args.second))
    print(f"ΔE2000 平均 {mean:.2f}，P95 {p95:.2f}")
