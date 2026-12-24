from __future__ import annotations

from pathlib import Path
from typing import List, Optional, Tuple

import numpy as np

from .acr import export_acr_preset
from .color_engine import (
    translate_flexible_profile,
    validate_candidate_safety,
)
from .models import Candidate, FlexibleProfile
from .picture_control import (
    PictureControlError,
    build_legacy_ncp,
    build_z5_np3,
    parse_picture_control,
)


def convert_profile(
    np3_path: Path | str,
    preview_rgb: Optional[np.ndarray] = None,
) -> Tuple[FlexibleProfile, List[Candidate]]:
    parsed = parse_picture_control(np3_path)
    if not isinstance(parsed, FlexibleProfile):
        raise PictureControlError("输入文件不是云创/灵活色彩 NP3（内部版本应为 0310）")

    # ``preview_rgb`` remains in the signature for source compatibility only.
    # It is intentionally ignored: one NP3 must always produce identical Z5
    # parameters and identical exported bytes.
    _ = preview_rgb
    return parsed, [translate_flexible_profile(parsed)]


def export_candidate(
    candidate: Candidate,
    source_name: str,
    output_directory: Path | str,
) -> Tuple[Path, Path]:
    output_directory = Path(output_directory)
    validate_candidate_safety(candidate)
    output_directory.mkdir(parents=True, exist_ok=True)
    safe = "".join(ch for ch in source_name if ch.isascii() and (ch.isalnum() or ch in "-_"))[:10] or "Z5LOOK"
    suffix = {"overall": "ALL", "skin": "SKIN", "landscape": "LAND", "tonal": "TONE", "z5": "Z5"}.get(
        candidate.key, "Z5"
    )
    profile_name = f"{safe}_{suffix}"[:19]
    np3_path = output_directory / f"{profile_name}.NP3"
    ncp_path = output_directory / f"{profile_name}.NCP"
    # Both files carry the same base and curve. NP3 retains quarter-step global
    # controls; legacy NCP quantises saturation/hue to whole steps.
    np3_path.write_bytes(
        build_z5_np3(
            profile_name,
            candidate.parameters,
            candidate.curve if candidate.uses_custom_curve else None,
            base_profile=candidate.base_profile,
        )
    )
    ncp_path.write_bytes(
        build_legacy_ncp(
            profile_name,
            candidate.parameters,
            candidate.curve,
            base_profile=candidate.base_profile,
        )
    )
    return np3_path, ncp_path


def export_acr(profile: FlexibleProfile, output_directory: Path | str) -> Path:
    """Export the original Flexible Color controls as an ACR XMP preset."""
    return export_acr_preset(profile, output_directory)
