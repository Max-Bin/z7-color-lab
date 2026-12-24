from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional, Tuple


@dataclass(frozen=True)
class Parameter:
    mode: str
    value: Optional[float] = None


@dataclass
class ColorBlenderBand:
    hue: float = 0.0
    chroma: float = 0.0
    brightness: float = 0.0


@dataclass
class ColorGradeBand:
    hue: float = 0.0
    chroma: float = 0.0
    brightness: float = 0.0


@dataclass
class PictureControl:
    path: Optional[Path]
    version: str
    name: str
    base_profile: int
    parameters: Dict[str, Parameter]
    records: Dict[int, bytes] = field(default_factory=dict)
    curve: Optional[List[int]] = None


@dataclass
class FlexibleProfile(PictureControl):
    highlights: float = 0.0
    shadows: float = 0.0
    white_level: float = 0.0
    black_level: float = 0.0
    flexible_saturation: float = 0.0
    blender: Dict[str, ColorBlenderBand] = field(default_factory=dict)
    grading: Dict[str, ColorGradeBand] = field(default_factory=dict)
    blending: float = 50.0
    balance: float = 0.0
    comment: str = ""


@dataclass
class Candidate:
    key: str
    title: str
    description: str
    parameters: Dict[str, float]
    curve: List[int]
    score: float = 0.0
    mean_delta_e: float = 0.0
    p95_delta_e: float = 0.0
    luminance_rmse: float = 0.0
    recommended_settings: Tuple[str, ...] = ()
    base_profile: int = 0x0001
    base_profile_name: str = "Standard"
    uses_custom_curve: bool = True
    color_retention: float = 0.0
    tone_retention: float = 0.0
