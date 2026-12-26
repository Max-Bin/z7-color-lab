from __future__ import annotations

import hashlib
import json
import re
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any
from xml.sax.saxutils import escape

from .models import FlexibleProfile


CRS_NS = "http://ns.adobe.com/camera-raw-settings/1.0/"
RDF_NS = "http://www.w3.org/1999/02/22-rdf-syntax-ns#"
XMP_NS = "adobe:ns:meta/"

COLOR_TO_ACR = {
    "red": "Red",
    "orange": "Orange",
    "yellow": "Yellow",
    "green": "Green",
    "cyan": "Aqua",
    "blue": "Blue",
    "purple": "Purple",
    "magenta": "Magenta",
}

COLOR_LABELS = {
    "red": "红",
    "orange": "橙",
    "yellow": "黄",
    "green": "绿",
    "cyan": "青",
    "blue": "蓝",
    "purple": "紫",
    "magenta": "洋红",
}


def _clamp_int(value: float, minimum: int = -100, maximum: int = 100) -> int:
    return max(minimum, min(maximum, int(round(float(value)))))


def _manual_value(profile: FlexibleProfile, name: str, fallback: float = 0.0) -> float:
    parameter = profile.parameters.get(name)
    if parameter and parameter.mode == "manual" and parameter.value is not None:
        return float(parameter.value)
    return fallback


def _signed_record(profile: FlexibleProfile, record_id: int) -> int:
    payload = profile.records.get(record_id)
    if not payload or payload[0] in (0x01, 0xFF):
        return 0
    return _clamp_int(payload[0] - 0x80)


def _tone_curve_points(profile: FlexibleProfile) -> list[tuple[int, int]]:
    if not profile.curve:
        return [(0, 0), (255, 255)]
    if len(profile.curve) != 256:
        raise ValueError("云创自定义曲线不是 256 点，无法生成 ACR 预设")
    # Camera Raw draws a smooth curve through its points, and its editor allows sixteen.
    return [
        (index, max(0, min(255, int(round(profile.curve[index] / 32767.0 * 255.0)))))
        for index in range(0, 256, 17)
    ]


def acr_settings(profile: FlexibleProfile) -> dict[str, str]:
    """Map Flexible Color controls to Camera Raw's native editing controls.

    Unlike the Z5 path, this is not a global compression. Camera Raw has the
    same eight HSL bands and three tonal grading regions, so local controls are
    kept local. Values share the same documented ranges; they are clamped but
    otherwise transferred directly to avoid inventing cross-colour effects.
    """
    settings: dict[str, str] = {
        "Version": "13.0",
        "ProcessVersion": "11.0",
        "CameraProfile": "Camera Standard",
        "Contrast2012": str(_signed_record(profile, 0x1900)),
        "Highlights2012": str(_clamp_int(profile.highlights)),
        "Shadows2012": str(_clamp_int(profile.shadows)),
        "Whites2012": str(_clamp_int(profile.white_level)),
        "Blacks2012": str(_clamp_int(profile.black_level)),
        "Texture": str(_clamp_int((_manual_value(profile, "mid_range_sharpening", 1.0) - 1.0) * 33.0)),
        "Clarity2012": str(_clamp_int((_manual_value(profile, "clarity", 0.5) - 0.5) * 33.0)),
        "Sharpness": str(
            _clamp_int(40.0 + (_manual_value(profile, "sharpening", 2.0) - 2.0) * 8.0, 0, 100)
        ),
        "Vibrance": "0",
        "Saturation": str(_clamp_int(profile.flexible_saturation)),
    }

    for nikon_name, acr_name in COLOR_TO_ACR.items():
        band = profile.blender[nikon_name]
        settings[f"HueAdjustment{acr_name}"] = str(_clamp_int(band.hue))
        settings[f"SaturationAdjustment{acr_name}"] = str(_clamp_int(band.chroma))
        settings[f"LuminanceAdjustment{acr_name}"] = str(_clamp_int(band.brightness))

    shadows = profile.grading["shadows"]
    midtones = profile.grading["midtones"]
    highlights = profile.grading["highlights"]
    settings.update(
        {
            # Current ACR keeps the historical SplitToning field names for
            # shadow/highlight hue and saturation. Midtones and luminance use
            # the newer ColorGrade fields.
            "SplitToningShadowHue": str(_clamp_int(shadows.hue, 0, 360)),
            "SplitToningShadowSaturation": str(_clamp_int(shadows.chroma, 0, 100)),
            "SplitToningHighlightHue": str(_clamp_int(highlights.hue, 0, 360)),
            "SplitToningHighlightSaturation": str(_clamp_int(highlights.chroma, 0, 100)),
            "SplitToningBalance": str(_clamp_int(profile.balance)),
            "ColorGradeMidtoneHue": str(_clamp_int(midtones.hue, 0, 360)),
            "ColorGradeMidtoneSat": str(_clamp_int(midtones.chroma, 0, 100)),
            "ColorGradeShadowLum": str(_clamp_int(shadows.brightness)),
            "ColorGradeMidtoneLum": str(_clamp_int(midtones.brightness)),
            "ColorGradeHighlightLum": str(_clamp_int(highlights.brightness)),
            "ColorGradeBlending": str(_clamp_int(profile.blending, 0, 100)),
            "ColorGradeGlobalHue": "0",
            "ColorGradeGlobalSat": "0",
            "ColorGradeGlobalLum": "0",
            "ColorGradePerceptual": "False",
            "ConvertToGrayscale": "False",
            "ToneCurveName2012": "Custom" if profile.curve else "Linear",
            "HasSettings": "True",
        }
    )
    return settings


def acr_summary(profile: FlexibleProfile) -> dict[str, Any]:
    tone_values = (
        _signed_record(profile, 0x1900),
        profile.highlights,
        profile.shadows,
        profile.white_level,
        profile.black_level,
    )
    active_tones = sum(value != 0 for value in tone_values) + int(bool(profile.curve))
    colour_changes: list[tuple[float, str]] = []
    active_channels = 0
    for name, band in profile.blender.items():
        values = (band.hue, band.chroma, band.brightness)
        active_channels += sum(value != 0 for value in values)
        strength = max(abs(value) for value in values)
        if strength:
            colour_changes.append((strength, COLOR_LABELS[name]))
    active_zones = sum(
        grade.chroma != 0 or grade.brightness != 0 for grade in profile.grading.values()
    )
    strongest = [label for _, label in sorted(colour_changes, reverse=True)[:4]]
    return {
        "camera_profile": "Camera Standard",
        "tone_controls": active_tones,
        "custom_curve": bool(profile.curve),
        "color_channels": active_channels,
        "active_colors": len(colour_changes),
        "strongest_colors": strongest,
        "grading_zones": active_zones,
    }


def _xml_text(value: object) -> str:
    return escape(str(value), {'"': "&quot;", "'": "&apos;"})


def look(mono: bool = False) -> str:
    """Lightroom's profile for new photos, spelled out: otherwise Camera Raw falls back to a plainer one."""
    name = "Adobe Monochrome" if mono else "Adobe Color"
    ids = ("0CFE8F8AB5F63B2A73CE0B0077D20817", "73ED6C18DDE909DD7EA2D771F5AC282D") if mono else ("B952C231111CD8E0ECCF14B86BAA7077", "E1095149FDB39D7A057BAB208837E2E1")
    curve = "0, 0|64, 56|128, 128|192, 197|255, 255" if mono else "0, 0|22, 16|40, 35|127, 127|224, 230|240, 246|255, 255"
    points = "".join(f"<rdf:li>{point}</rdf:li>" for point in curve.split("|"))
    return (
        f'<crs:Look><rdf:Description crs:Name="{name}" crs:Amount="1" crs:UUID="{ids[0]}" crs:SupportsAmount="false" crs:SupportsMonochrome="{str(mono).lower()}"'
        f' crs:SupportsOutputReferred="false"><crs:Parameters><rdf:Description crs:Version="17.0" crs:ProcessVersion="15.4" crs:ConvertToGrayscale="{mono}"'
        f' crs:CameraProfile="Adobe Standard" crs:LookTable="{ids[1]}"><crs:ToneCurvePV2012><rdf:Seq>{points}</rdf:Seq></crs:ToneCurvePV2012></rdf:Description>'
        "</crs:Parameters></rdf:Description></crs:Look>"
    )


def build_acr_xmp(profile: FlexibleProfile, title: str = "", fitted: dict | None = None) -> bytes:
    """``fitted`` holds slider values and a curve found for Lightroom; without it the recipe's own numbers are copied."""
    settings = acr_settings(profile)
    points = _tone_curve_points(profile)
    if fitted:
        points = [(int(x), int(y)) for x, y in fitted["ToneCurvePV2012"]]
        settings |= {name: "0" for name in ("Contrast2012", "Highlights2012", "Shadows2012", "Whites2012", "Blacks2012", "SplitToningBalance")}
        settings |= {name: str(_clamp_int(value, 0 if name.endswith("Hue") else -100, 360 if name.endswith("Hue") else 100)) for name, value in fitted.items() if name != "ToneCurvePV2012"}
        settings |= {"CameraProfile": "Adobe Standard", "ColorGradeBlending": "50", "ToneCurveName2012": "Custom"}
    identity = [(0, 0), (255, 255)]
    title = title or profile.name
    signature = json.dumps(
        {"name": title, "settings": settings, "curve": points},
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    preset_uuid = hashlib.sha256(b"Z7ColorLab-ACR-v1\0" + signature).hexdigest()[:32].upper()
    
    attributes = {
        "PresetType": "Normal",
        "Cluster": "Z7 Color Lab",
        "UUID": preset_uuid,
        "SupportsAmount": "True",
        "SupportsColor": "True",
        "SupportsMonochrome": "True",
        "SupportsHighDynamicRange": "False",
        "SupportsNormalDynamicRange": "True",
        "SupportsSceneReferred": "True",
        "SupportsOutputReferred": "True",
        "CameraModelRestriction": "",
        "Copyright": "",
        "ContactInfo": "",
        **settings,
    }
    attr_text = "\n".join(
        f'   crs:{key}="{_xml_text(value)}"' for key, value in attributes.items()
    )

    def alt_node(name: str, value: str) -> str:
        return (
            f"   <crs:{name}>\n"
            "    <rdf:Alt>\n"
            f'     <rdf:li xml:lang="x-default">{_xml_text(value)}</rdf:li>\n'
            "    </rdf:Alt>\n"
            f"   </crs:{name}>"
        )

    def curve_node(name: str, curve: list[tuple[int, int]]) -> str:
        rows = "\n".join(f"     <rdf:li>{x}, {y}</rdf:li>" for x, y in curve)
        return (
            f"   <crs:{name}>\n"
            "    <rdf:Seq>\n"
            f"{rows}\n"
            "    </rdf:Seq>\n"
            f"   </crs:{name}>"
        )

    document = (
        f'<x:xmpmeta xmlns:x="{XMP_NS}" x:xmptk="Z7 Color Lab">\n'
        f' <rdf:RDF xmlns:rdf="{RDF_NS}">\n'
        '  <rdf:Description rdf:about=""\n'
        f'    xmlns:crs="{CRS_NS}"\n'
        f"{attr_text}>\n"
        f"{alt_node('Name', title)}\n"
        f"{alt_node('ShortName', '')}\n"
        f"{alt_node('SortName', '')}\n"
        f"{alt_node('Group', 'Z7 Color Lab')}\n"
        f"{alt_node('Description', 'Converted from a Nikon Flexible Color recipe. The look is close, not identical.')}\n"
        f"{curve_node('ToneCurvePV2012', points)}\n"
        f"{curve_node('ToneCurvePV2012Red', identity)}\n"
        f"{curve_node('ToneCurvePV2012Green', identity)}\n"
        f"{curve_node('ToneCurvePV2012Blue', identity)}\n"
        f"{look() if fitted else ''}\n"
        "  </rdf:Description>\n"
        " </rdf:RDF>\n"
        "</x:xmpmeta>\n"
    )
    payload = document.encode("utf-8")
    validate_acr_xmp(payload)
    return payload


def validate_acr_xmp(payload: bytes | str) -> dict[str, Any]:
    root = ET.fromstring(payload)
    description = root.find(f".//{{{RDF_NS}}}Description")
    if description is None:
        raise ValueError("ACR XMP 缺少 RDF 设置块")

    def attr(name: str) -> str:
        value = description.attrib.get(f"{{{CRS_NS}}}{name}")
        if value is None:
            raise ValueError(f"ACR XMP 缺少 {name}")
        return value

    if attr("PresetType") != "Normal" or attr("HasSettings") != "True":
        raise ValueError("ACR XMP 不是可导入的普通预设")
    if not re.fullmatch(r"[0-9A-F]{32}", attr("UUID")):
        raise ValueError("ACR XMP UUID 无效")

    bounded: dict[str, tuple[int, int]] = {
        "Contrast2012": (-100, 100),
        "Highlights2012": (-100, 100),
        "Shadows2012": (-100, 100),
        "Whites2012": (-100, 100),
        "Blacks2012": (-100, 100),
        "Texture": (-100, 100),
        "Clarity2012": (-100, 100),
        "Sharpness": (0, 100),
        "Vibrance": (-100, 100),
        "Saturation": (-100, 100),
        "SplitToningShadowHue": (0, 360),
        "SplitToningShadowSaturation": (0, 100),
        "SplitToningHighlightHue": (0, 360),
        "SplitToningHighlightSaturation": (0, 100),
        "SplitToningBalance": (-100, 100),
        "ColorGradeMidtoneHue": (0, 360),
        "ColorGradeMidtoneSat": (0, 100),
        "ColorGradeShadowLum": (-100, 100),
        "ColorGradeMidtoneLum": (-100, 100),
        "ColorGradeHighlightLum": (-100, 100),
        "ColorGradeBlending": (0, 100),
        "ColorGradeGlobalHue": (0, 360),
        "ColorGradeGlobalSat": (0, 100),
        "ColorGradeGlobalLum": (-100, 100),
    }
    for acr_name in COLOR_TO_ACR.values():
        bounded[f"HueAdjustment{acr_name}"] = (-100, 100)
        bounded[f"SaturationAdjustment{acr_name}"] = (-100, 100)
        bounded[f"LuminanceAdjustment{acr_name}"] = (-100, 100)
    for name, (minimum, maximum) in bounded.items():
        value = int(attr(name))
        if not minimum <= value <= maximum:
            raise ValueError(f"ACR XMP 参数越界：{name}={value}")

    curve = description.find(f"{{{CRS_NS}}}ToneCurvePV2012/{{{RDF_NS}}}Seq")
    if curve is None:
        raise ValueError("ACR XMP 缺少影调曲线")
    points: list[tuple[int, int]] = []
    for item in curve.findall(f"{{{RDF_NS}}}li"):
        try:
            x_text, y_text = (item.text or "").split(",", 1)
            points.append((int(x_text.strip()), int(y_text.strip())))
        except ValueError as exc:
            raise ValueError("ACR XMP 影调曲线点无效") from exc
    if len(points) < 2 or any(not (0 <= x <= 255 and 0 <= y <= 255) for x, y in points):
        raise ValueError("ACR XMP 影调曲线范围无效")
    if any(left[0] >= right[0] for left, right in zip(points, points[1:])):
        raise ValueError("ACR XMP 影调曲线横坐标必须递增")
    return {
        "ok": True,
        "uuid": attr("UUID"),
        "curve_points": len(points),
        "camera_profile": attr("CameraProfile"),
    }


def export_acr_preset(profile: FlexibleProfile, output_directory: Path | str) -> Path:
    output_directory = Path(output_directory)
    output_directory.mkdir(parents=True, exist_ok=True)
    safe = "".join(
        character
        for character in profile.name
        if character.isascii() and (character.isalnum() or character in "-_")
    )[:40] or "Z5LOOK"
    path = output_directory / f"{safe}_ACR.xmp"
    path.write_bytes(build_acr_xmp(profile))
    return path
