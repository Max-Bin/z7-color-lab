"""Measure Lightroom's sliders with Camera Raw and write src/z7colorlab/camera_raw.npz.

Needs Photoshop 2026 (another version: change PHOTOSHOP), which opens copies of a synthetic chart, never your
photos. About 270 renderings of 2 to 8 seconds; finished ones are kept in WORK, so it can be stopped and continued.
Usage: measure_camera_raw.py CHART.NEF WORK   (build/looks/chart.NEF is made by build_looks.py)
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from xml.sax.saxutils import quoteattr

import numpy as np
import tifffile

from z7colorlab import looks
from z7colorlab.acr import look
from z7colorlab.camera_raw import BALANCES, BLENDINGS, NAMES, REGIONS, STOPS, TONE, TURNS, ZONES
from z7colorlab.color_engine import srgb_to_lab
from z7colorlab.nikon_engine import NikonEngine

PHOTOSHOP = "Adobe Photoshop 2026"
SIZE, LEVELS = 13, (-100, -50, 50, 100)
OPEN_AND_SAVE = """app.displayDialogs = DialogModes.NO;
var names = %s, folder = %s;
for (var i = 0; i < names.length; i++) {
  var how = new CameraRAWOpenOptions();
  how.bitsPerChannel = BitsPerChannelType.SIXTEEN; how.colorSpace = ColorSpaceType.SRGB;
  how.size = CameraRAWSize.MINIMUM; how.settings = CameraRAWSettingsType.SELECTEDIMAGE;
  var picture = app.open(new File(folder + '/' + names[i] + '.NEF'), how), tiff = new TiffSaveOptions();
  tiff.imageCompression = TIFFEncoding.NONE;
  picture.saveAs(new File(folder + '/' + names[i] + '.tif'), tiff, true);
  picture.close(SaveOptions.DONOTSAVECHANGES);
}"""


def sidecar(settings: dict, profile: bool = True) -> str:
    values = {"Sharpness": 0, "LuminanceSmoothing": 0, "ColorNoiseReduction": 0} | settings
    attributes = "".join(f" crs:{name}={quoteattr(str(value))}" for name, value in values.items())
    return (
        '<x:xmpmeta xmlns:x="adobe:ns:meta/"><rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#"><rdf:Description rdf:about=""'
        ' xmlns:crs="http://ns.adobe.com/camera-raw-settings/1.0/" crs:Version="17.0" crs:ProcessVersion="15.4" crs:HasSettings="True"'
        f' crs:CameraProfile="Adobe Standard"{attributes}>{look("ConvertToGrayscale" in settings) if profile else ""}</rdf:Description></rdf:RDF></x:xmpmeta>'
    )


def positions() -> dict[str, dict]:
    """Every rendering: the name of its table and the settings."""
    plain = [*TONE, "Vibrance", "Saturation", *(f"{kind}Adjustment{band}" for kind in ("Hue", "Saturation", "Luminance") for band in NAMES), *(f"Parametric{region}" for region in REGIONS)]
    found: dict[str, dict] = {"base": {}, "plain": {}, "Gray": {"ConvertToGrayscale": True}}
    found |= {f"{name}_{value}": {name: value} for name in plain for value in LEVELS}
    found |= {f"Exposure_{stops:g}": {"Exposure2012": stops} for stops in STOPS if stops}
    found |= {f"GrayMixer{band}_{value}": {"ConvertToGrayscale": True, f"GrayMixer{band}": value} for band in NAMES for value in (-100, 100)}
    for zone, hue, color, light in ZONES:
        found |= {f"tint{zone}_{turn}": {hue: turn, color: 50, "ColorGradeBlending": 50} for turn in range(0, 360, TURNS)}
        found |= {f"light{zone}_{value}": {light: value, "ColorGradeBlending": 50} for value in LEVELS}
        if zone != "G":
            found |= {f"zone{zone}_{blending}_{balance}": {hue: 0, color: 50, "ColorGradeBlending": blending, "SplitToningBalance": balance} for blending in BLENDINGS for balance in BALANCES}
    return found


def render(chart: Path, work: Path, wanted: dict[str, dict], batch: int = 5) -> None:
    waiting = [name for name in wanted if not (work / f"{name}.npy").is_file()]
    for start in range(0, len(waiting), batch):
        names = waiting[start : start + batch]
        for name in names:
            subprocess.run(["cp", "-c", chart, work / f"{name}.NEF"], check=True)
            (work / f"{name}.xmp").write_text(sidecar(wanted[name], name != "plain"), "utf-8")
        script = work / "open.jsx"
        script.write_text(OPEN_AND_SAVE % (json.dumps(names), json.dumps(str(work))), "utf-8")
        order = f'with timeout of 600 seconds\ntell application "{PHOTOSHOP}" to do javascript (read POSIX file "{script}" as «class utf8»)\nend timeout'
        subprocess.run(["osascript", "-e", order], check=True, stdout=subprocess.DEVNULL)
        for name in names:
            np.save(work / f"{name}.npy", tifffile.imread(work / f"{name}.tif")[..., :3])
            for suffix in (".NEF", ".xmp", ".tif"):
                (work / f"{name}{suffix}").unlink()
        print(f"{start + len(names)}/{len(waiting)}", flush=True)


def pack(work: Path, names) -> dict[str, np.ndarray]:
    looks.SIZE = SIZE

    def colors(name: str) -> np.ndarray:
        return np.load(work / f"{name}.npy")[1:-1, 1:-1].reshape(-1, 3)[spots] / 65535.0

    def fit(change: np.ndarray) -> np.ndarray:
        return solver @ np.stack([np.bincount(entries.ravel(), (weights * change[:, k : k + 1]).ravel(), SIZE**3) for k in range(3)], 1)

    # Profiles start from Camera Raw's plain rendering and need to know what Nikon's neutral one looks like.
    spots = looks._flat_spots(np.load(work / "plain.npy").astype(np.float32) / 65535)
    plain = colors("plain")
    entries, weights = looks._corners(plain)
    solver = looks._solver(entries, weights, 0.5)
    tables = {"nikon_plain": fit(colors("nikon") - plain)}
    spots = looks._flat_spots(np.load(work / "base.npy").astype(np.float32) / 65535)
    unedited = colors("base")
    lab = srgb_to_lab(unedited)
    chroma, hue = np.hypot(lab[:, 1], lab[:, 2]), np.arctan2(lab[:, 2], lab[:, 1])
    entries, weights = looks._corners(unedited)
    solver = looks._solver(entries, weights, 0.5)
    tables["nikon_color"] = fit(colors("nikon") - unedited)
    solver = looks._solver(entries, weights)

    def mixer(name: str) -> np.ndarray:
        """Change of lightness, hue and the logarithm of chroma, which can be added up for several sliders."""
        new = srgb_to_lab(colors(name))
        new_chroma = np.hypot(new[:, 1], new[:, 2])
        turn = (np.arctan2(new[:, 2], new[:, 1]) - hue + np.pi) % (2 * np.pi) - np.pi
        return fit(np.stack([new[:, 0] - lab[:, 0], turn * np.clip(np.minimum(chroma, new_chroma) / 6, 0, 1), np.log((new_chroma + 1) / (chroma + 1))], 1))

    greys = chroma < 4
    steps = np.linspace(2, 98, 25)

    def tint(name: str) -> np.ndarray:
        """How far each grey moved towards red."""
        moved = srgb_to_lab(colors(name))[:, 1] - lab[:, 1]
        return np.array([np.median(moved[greys & (np.abs(lab[:, 0] - step) < 3)]) for step in steps])

    tables |= {name: (mixer if "Adjustment" in name else lambda name: fit(colors(name) - unedited))(name) for name in names if name not in ("base", "plain") and not name.startswith("zone")}
    for band in NAMES:
        for value in (-100, 100):
            tables[f"GrayMixer{band}_{value}"] -= tables["Gray"]
            tables[f"GrayMixer{band}_{value // 2}"] = tables[f"GrayMixer{band}_{value}"] / 2
    everywhere = np.maximum(tint("tintG_0"), 0.3)
    tables["zones"] = np.clip([[[tint(f"zone{zone}_{blending}_{balance}") / everywhere for balance in BALANCES] for blending in BLENDINGS] for zone in "SMH"], 0, 4)
    return tables


def main() -> int:
    chart, work = Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve()
    work.mkdir(parents=True, exist_ok=True)
    wanted = positions()
    render(chart, work, wanted)
    if not (work / "nikon.npy").is_file():
        neutral = NikonEngine().render(chart, looks.NEUTRAL, work / "nikon.tif", width=np.load(work / "plain.npy").shape[1])
        np.save(work / "nikon.npy", tifffile.imread(neutral)[..., :3])
    output = Path(__file__).resolve().parents[1] / "src" / "z7colorlab" / "camera_raw.npz"
    np.savez_compressed(output, **{name: table.astype(np.float16) for name, table in pack(work, wanted).items()})
    print(output)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
