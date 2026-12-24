# Z7 Color Lab

English | [简体中文](README.zh-CN.md)

Apply **Nikon Imaging Cloud (Flexible Color) recipes** to Nikon Z7 NEF photos on a Mac and export them in batches. It is meant to replace the color part of Lightroom.

**[Website](https://max-bin.github.io/z7-color-lab/)**, **[Download for Mac](https://github.com/Max-Bin/z7-color-lab/releases/latest)**

![Z7 Color Lab showing a photo before and after a filter](docs/images/app-en.webp)

The original Z7 does not support Flexible Color in the camera, but Nikon's NX Studio can apply it to Z7 NEF files on a computer.
This app uses only NX Studio's rendering engine and brings its own interface and batch export, so you get Nikon's colors without NX Studio's interface.

## Features

- **See a filter the moment you click it.** Each filter is measured once on a synthetic color chart and turned into a color table, which then gives instant previews on any photo. When you pause, the preview is replaced by an exact render from Nikon's engine.
- **Colors you can trust.** The average difference from a manual NX Studio export is ΔE2000 0.04. Exports always use Nikon's engine.
- **Adjustable strength**, updated live as you drag.
- **Batch export** to JPEG or 16-bit TIFF with an sRGB profile and the shooting data. You can pause and retry, and an export interrupted by a crash continues without missing or repeating photos. The Mac stays awake until the export is done.
- **English and Simplified Chinese.** The app follows the system language and can be switched at any time.
- **2013 filters included**, with search, favorites and import of your own NP3 files. 1685 of them work on the computer; 328 are in an older format for in-camera use. 1247 were computer-generated from film data and are untested.
- **Your photos stay on your computer.** NEF files are only read, and existing files are never overwritten.

## Requirements

- A Mac with macOS 13 or later that can run NX Studio. Developed on Apple silicon; the Intel version has only been tested through Rosetta.
- [NX Studio](https://downloadcenter.nikonimglib.com/), installed and signed in once; developed with version 1.11.0

## Installation

1. Install NX Studio, open it once and sign in.
2. Download the latest version for [Apple silicon](https://github.com/Max-Bin/z7-color-lab/releases/latest/download/Z7-Color-Lab-Apple-silicon.dmg) or [Intel](https://github.com/Max-Bin/z7-color-lab/releases/latest/download/Z7-Color-Lab-Intel.dmg), open it and drag Z7 Color Lab to Applications.
3. Open Z7 Color Lab. It is signed and notarized by Apple; the first time, macOS asks whether to open an app from the internet. Click **Open**.

Two CC0 sample photos are included; choose **Try the sample photos** on the start screen.

### From source

This needs [uv](https://docs.astral.sh/uv/) (`brew install uv`), which sets up a suitable Python by itself. The interface opens in Chrome or Edge.

```sh
git clone https://github.com/Max-Bin/z7-color-lab.git
cd z7-color-lab
uv venv --python 3.13
uv pip install -e .
.venv/bin/python launcher.py
```

To build the app and disk image, run `scripts/build_looks.py` once and then `scripts/make_dmg.sh`. The Xcode command line tools are required.

## Keyboard shortcuts

| Key | Action |
|---|---|
| ← → | Previous or next photo |
| ↑ ↓ | Previous or next filter |
| Space (hold) | Show the original |
| ⌘A | Select all photos |
| ⌘R | Reload the folder, for example after copying more photos into it |
| F | Add the current filter to favorites |
| Shift + checkbox | Select a range of photos |

## Known limitations

- Running NX Studio's engine this way is **not a feature Nikon documents**, so an NX Studio update may break it.
- Only photos from the original Z7 (firmware 3.80) have been tested systematically.
- Instant previews are approximate: about ΔE2000 0.6 to 1.6 on average on four photos that were not used to build the tables, and around 3 for photos with very different in-camera settings. Exact previews and exports are not affected.
- A full-size export takes about 3 to 6 seconds per photo, depending on how busy the computer is.

## Code

| File | Purpose |
|---|---|
| `nikon_engine.py` | Runs Nikon's engine |
| `chart.py`, `looks.py` | Create the color chart NEF and measure each filter's color table |
| `previews.py` | Engine queue and preview cache |
| `develop.py`, `export_queue.py` | Final images and batch export |
| `library.py` | Filter library |
| `studio.py`, `studio_web/` | Local interface, reachable only from this computer |
| `studio_web/languages/` | Translations; copy `zh.json` to add a language |
| `mac/` | Native Mac window, icon and disk image |

Run the tests with `.venv/bin/python -m unittest discover -s tests`.

Settings and export history are kept in `~/Library/Application Support/Z7ColorLab`, and the preview cache in `~/Library/Caches/Z7ColorLab` (up to 1 GB).

## License and credits

The code is released under the [MIT license](LICENSE). It is based on [Z5 Color Lab](https://github.com/FrogINcharge/Z5-Color-Lab) and draws on [nikon-picture-control-matcher](https://github.com/gerard662/nikon-picture-control-matcher); see [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).

**The filters in `filters/` are not covered by the MIT license.** They belong to Nikon and their authors. Every source and its license is listed in [filters/LICENSES.md](filters/LICENSES.md). If you are an author and want a credit corrected or a file removed, please open an issue.

This project is not affiliated with or endorsed by Nikon. Nikon, NX Studio, Picture Control and other names belong to Nikon Corporation.
