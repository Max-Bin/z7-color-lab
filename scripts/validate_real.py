from __future__ import annotations

import argparse
import json
import time
from pathlib import Path

from z7colorlab.batch import BatchQueue
from z7colorlab.color_engine import apply_z5_prediction, load_preview_image
from z7colorlab.converter import convert_profile, export_candidate
from z7colorlab.picture_control import parse_picture_control
from z7colorlab.webapp import _image_data


def measured(function, *args):
    started = time.perf_counter()
    value = function(*args)
    return value, time.perf_counter() - started


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--nef", required=True)
    parser.add_argument("--np3", required=True)
    parser.add_argument("--output", required=True)
    args = parser.parse_args()
    output = Path(args.output)
    output.mkdir(parents=True, exist_ok=True)

    preview, decode_seconds = measured(load_preview_image, args.nef)
    converted, fit_seconds = measured(convert_profile, args.np3, preview)
    profile, candidates = converted
    switch_seconds = []
    for candidate in candidates:
        _, duration = measured(lambda: _image_data(apply_z5_prediction(preview, candidate)))
        switch_seconds.append(duration)

    exported = []
    for candidate in candidates:
        np3_path, ncp_path = export_candidate(candidate, profile.name, output / "profiles")
        np3_parsed = parse_picture_control(np3_path)
        ncp_parsed = parse_picture_control(ncp_path)
        exported.append({
            "np3": str(np3_path), "np3_size": np3_path.stat().st_size,
            "np3_version": np3_parsed.version,
            "ncp": str(ncp_path), "ncp_size": ncp_path.stat().st_size,
            "ncp_version": ncp_parsed.version,
        })

    queue = BatchQueue(output / "queue.sqlite3")
    job = queue.create_job(
        [args.nef],
        [(f"{profile.name}_{index + 1}", candidate) for index, candidate in enumerate(candidates)],
        output / "rendered",
    )
    batch_started = time.perf_counter()
    queue.start(job)
    while True:
        summary = queue.summary(job)
        if summary["pending"] == 0 and summary["running"] == 0:
            break
        time.sleep(0.2)
    batch_seconds = time.perf_counter() - batch_started

    report = {
        "nef": args.nef,
        "source_np3": args.np3,
        "source_name": profile.name,
        "source_version": profile.version,
        "preview_decode_seconds": round(decode_seconds, 3),
        "fit_seconds": round(fit_seconds, 3),
        "preview_switch_seconds": [round(value, 3) for value in switch_seconds],
        "preview_switch_max_seconds": round(max(switch_seconds), 3),
        "scores": [round(candidate.score, 2) for candidate in candidates],
        "batch_1x4_seconds": round(batch_seconds, 3),
        "batch_summary": queue.summary(job),
        "exports": exported,
    }
    (output / "validation-report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
