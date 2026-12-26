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
- **Make a filter from pictures.** Add 1 to 10 pictures whose look you like, in any common format (JPEG, PNG, HEIC, WebP, AVIF, TIFF, RAW), and get an NP3 file with a similar style. Or add photos you have edited in Lightroom: each is compared with its NEF, even if it was cropped or straightened, and the filter comes very close.
- **Take filters to Lightroom.** Save any Flexible Color filter as a Lightroom / Camera Raw profile. It holds a color table, so the colors stay very close to Nikon's own (ΔE2000 0.2 to 0.8 for five filters on a real Z7 photo). It can also be saved as an ordinary preset with sliders you can go on adjusting, which is less exact.
- **Bring Lightroom presets here.** Import `.xmp`, `.lrtemplate` and `.dng` presets and get NP3 filters. The effect of every slider, curve, color mixer band and color grading wheel was measured with Adobe Camera Raw; on 30 of Adobe's own presets, none of them used for the measurement, the predicted colors differ by ΔE2000 1.0 on average. An NP3 cannot do everything a preset can, so the finished filter is further away: 2.6 on average for nine of those presets on a real photo, where the unfiltered photo is 6.2 away. Black and white presets with strong toning lose part of it (7.7 for the one tested). White balance, camera profiles, masks, grain and vignettes are not carried over; the app lists what was left out of each preset.
- **Find a filter by its look.** Show only black and white, warm, cool, vivid, muted, high or low contrast or faded filters, or list the ones most similar to a filter you like. This goes by the measured colors, not by names.
- **The brightness you know from Lightroom.** With Active D-Lighting on, Nikon's engine brightens photos noticeably, while Lightroom ignores the setting. Switch D-Lighting off to develop photos without it.
- **Your own filters, in order.** Rename them, move them to the Trash, save them as files, and back all of them up with your favorites into one ZIP that can be imported again.
- **Adjustable strength**, updated live as you drag.
- **Batch export** to JPEG or 16-bit TIFF with an sRGB profile and the shooting data. You can pause and retry, and an export interrupted by a crash continues without missing or repeating photos. The Mac stays awake until the export is done.
- **English and Simplified Chinese.** The app follows the system language and can be switched at any time.
- **2030 filters included**, with search, favorites and import of your own NP3 files. 1702 of them work on the computer; 328 are in an older format for in-camera use. 1247 were computer-generated from film data and are untested.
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
- A filter made from liked pictures is similar in style, not identical, because the originals are unknown. In 40 blind tests with hidden filters the average difference on other photos fell from ΔE2000 9.3 to 5.4 with four pictures and to 4.7 with ten; one picture is only a rough hint.
- A filter made from your edited photos cannot repeat masks, retouching or anything else that a Picture Control lacks. Measured on real Lightroom pictures that were not used for the match: Lightroom's default Adobe Color fell from ΔE2000 8–10 to about 1.3 (3.7 on a night shot), and a heavy edit with Dehaze and Clarity from about 19 to 3–4, with two of five photos near 9, because those two tools change with the content of each photo.
- Exported Lightroom profiles were made with a chart for the Z7 and checked with Z7 photos. Other cameras may differ a little more.
- The sliders of an exported Lightroom preset are calculated from the measurements: ΔE2000 0.4 to 2.0 for the same five filters. This has not been confirmed with renders from Lightroom itself.
- A full-size export takes about 3 to 6 seconds per photo, depending on how busy the computer is.

## Code

| File | Purpose |
|---|---|
| `nikon_engine.py` | Runs Nikon's engine |
| `chart.py`, `looks.py` | Create the color chart NEF and measure each filter's color table |
| `matching.py`, `match_desk.py` | Make a filter from pictures |
| `align.py` | Finds where a cropped or turned picture lies in its photo |
| `recipe.py`, `response.py`, `solve.py` | Write NP3 files, predict what each setting does, search for settings |
| `camera_raw.py`, `profile.py` | What Lightroom's sliders do, from measurements; write a filter as a Lightroom profile |
| `traits.py` | Describes how a filter looks and finds similar ones |
| `style.py` | Estimates the look of pictures without originals |
| `previews.py` | Engine queue and preview cache |
| `develop.py`, `export_queue.py` | Final images and batch export |
| `library.py` | Filter library |
| `studio.py`, `studio_web/` | Local interface, reachable only from this computer |
| `studio_web/languages/` | Translations; copy `zh.json` to add a language |
| `mac/` | Native Mac window, icon and disk image |

Run the tests with `.venv/bin/python -m unittest discover -s tests`.

Settings and export history are kept in `~/Library/Application Support/Z7ColorLab`, and the preview cache in `~/Library/Caches/Z7ColorLab` (up to 1 GB).

## License and credits

The code is released under the [MIT license](LICENSE). It is based on [Z5 Color Lab](https://github.com/FrogINcharge/Z5-Color-Lab) and draws on [nikon-picture-control-matcher](https://github.com/gerard662/nikon-picture-control-matcher) and [picture-control-buddy](https://github.com/good-news-everyone/picture-control-buddy); see [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).

**The filters in `filters/` are not covered by the MIT license.** They belong to Nikon and their authors. Every source and its license is listed in [filters/LICENSES.md](filters/LICENSES.md). If you are an author and want a credit corrected or a file removed, please open an issue.

This project is not affiliated with or endorsed by Nikon. Nikon, NX Studio, Picture Control and other names belong to Nikon Corporation.
