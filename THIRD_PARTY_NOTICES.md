# Third-party notices

This project uses these Python packages under their respective licenses:

- NumPy
- Pillow
- rawpy / LibRaw
- tifffile

Nikon, Nikon Z5, Nikon Z7, Nikon Imaging Cloud, Picture Control, NX Studio and NEF are
trademarks or product names of Nikon Corporation. This project is independent,
unofficial software and is not endorsed by Nikon.

Adobe, Lightroom, Photoshop and Camera Raw are trademarks of Adobe Inc. The file
`src/z7colorlab/camera_raw.npz` holds this project's own measurements of what their settings do to a
synthetic chart. No Adobe software, profile or preset is included.

Filters in `filters/` belong to Nikon and their authors, not to this project:
see `filters/LICENSES.md`. Photos in `samples/` are CC0: see `samples/README.md`.

## Source code this project is built on

- Z5 Color Lab 0.5.0 (commit 9791df3), MIT, Copyright (c) 2026 Z5 Color Lab
  contributors. https://github.com/FrogINcharge/Z5-Color-Lab — see `LICENSE`.
- nikon-picture-control-matcher (commit 59ba710), MIT, Copyright (c) 2026 Gerry
  Needham. https://github.com/gerard662/nikon-picture-control-matcher — the
  sidecar and job-file layout in `nikon_engine.py`. License text:
  `licenses/nikon-picture-control-matcher.txt`.
- picture-control-buddy (commit 121374c), MIT, Copyright (c) 2026
  good-news-everyone. https://github.com/good-news-everyone/picture-control-buddy — the curve block, its spline and
  the order of the grading zones in `recipe.py`, and the order in which settings
  act in `response.py`. License text: `licenses/picture-control-buddy.txt`.
