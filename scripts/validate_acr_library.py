from __future__ import annotations

import argparse
from pathlib import Path

from z7colorlab.acr import build_acr_xmp, validate_acr_xmp
from z7colorlab.models import FlexibleProfile
from z7colorlab.picture_control import parse_picture_control


def main() -> int:
    parser = argparse.ArgumentParser(
        description="批量检查目录里的 0310 NP3 能否生成合法 ACR XMP"
    )
    parser.add_argument("directory", type=Path)
    args = parser.parse_args()

    checked = 0
    curves = 0
    failures: list[str] = []
    for path in sorted(args.directory.rglob("*")):
        if not path.is_file() or path.suffix.lower() != ".np3":
            continue
        try:
            profile = parse_picture_control(path)
            if not isinstance(profile, FlexibleProfile):
                continue
            validate_acr_xmp(build_acr_xmp(profile))
            checked += 1
            curves += int(bool(profile.curve))
        except Exception as error:  # report every bad recipe in one run
            failures.append(f"{path}: {error}")

    print(f"0310 NP3: {checked}")
    print(f"自定义曲线: {curves}")
    print(f"失败: {len(failures)}")
    for failure in failures:
        print(f"- {failure}")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
