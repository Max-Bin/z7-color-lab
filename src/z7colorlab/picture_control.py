from __future__ import annotations

import struct
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Tuple

from .models import (
    ColorBlenderBand,
    ColorGradeBand,
    FlexibleProfile,
    Parameter,
    PictureControl,
)


MAGIC = b"NCP\x00"
BASE_STANDARD = 0x0001
BASE_VIVID = 0x00C3
BASE_NEUTRAL = 0x03C2
BASE_PORTRAIT = 0x0486
BASE_LANDSCAPE = 0x04C7
BASE_MONOCHROME = 0x064D

BLENDER_NAMES = ("red", "orange", "yellow", "green", "cyan", "blue", "purple", "magenta")


class PictureControlError(ValueError):
    pass


def _u32(data: bytes, offset: int) -> int:
    return struct.unpack_from(">I", data, offset)[0]


def _ascii(payload: Optional[bytes], limit: int) -> str:
    if not payload:
        return ""
    return payload[:limit].split(b"\x00", 1)[0].decode("ascii", errors="replace")


def _decode_parameter(payload: Optional[bytes], quarter_steps: bool = True) -> Parameter:
    if payload is None or len(payload) < 1:
        return Parameter("not-applicable")
    value = payload[0]
    if value == 0x00:
        return Parameter("auto")
    if value == 0x01:
        return Parameter("curve")
    if value == 0xFF:
        return Parameter("not-applicable")
    decoded = value - 0x80
    if quarter_steps:
        decoded /= 4.0
    return Parameter("manual", decoded)


def _read_records(data: bytes) -> List[Tuple[int, bytes]]:
    if len(data) < 8 or data[:4] != MAGIC:
        raise PictureControlError("不是有效的 Nikon Picture Control 文件")
    records: List[Tuple[int, bytes]] = []
    seen = set()
    offset = 4
    terminated = False
    while offset + 4 <= len(data):
        record_id = _u32(data, offset)
        offset += 4
        if record_id == 0:
            terminated = True
            break
        if offset + 4 > len(data):
            raise PictureControlError("记录长度字段不完整")
        size = _u32(data, offset)
        offset += 4
        if size > len(data) - offset:
            raise PictureControlError("记录超出文件边界")
        if record_id in seen:
            raise PictureControlError("存在重复记录")
        seen.add(record_id)
        records.append((record_id, data[offset : offset + size]))
        offset += size
    if not terminated:
        raise PictureControlError("缺少文件结束标记")
    if offset != len(data):
        raise PictureControlError("文件结束标记后仍有数据")
    return records


def _read_curve(records: Dict[int, bytes]) -> Optional[List[int]]:
    payload = records.get(2)
    if payload is None:
        return None
    if len(payload) < 578:
        raise PictureControlError("曲线记录长度不足")
    return [struct.unpack_from(">H", payload, 66 + i * 2)[0] for i in range(256)]


def parse_picture_control(source: Path | str | bytes) -> PictureControl:
    path: Optional[Path]
    if isinstance(source, bytes):
        data = source
        path = None
    else:
        path = Path(source)
        data = path.read_bytes()

    records_list = _read_records(data)
    records = dict(records_list)
    tagged_version = _ascii(records.get(0x0100), 4)
    if tagged_version.startswith("03"):
        base = records.get(0x0300)
        if base is None or len(base) != 2:
            raise PictureControlError("NP3 缺少基础优化校准记录")
        params = {
            "sharpening": _decode_parameter(records.get(0x0600)),
            "clarity": _decode_parameter(records.get(0x0700)),
            "contrast": _decode_parameter(records.get(0x0800)),
            "brightness": _decode_parameter(records.get(0x0900)),
            "saturation": _decode_parameter(records.get(0x0A00)),
            "hue": _decode_parameter(records.get(0x0B00)),
            "filter": _decode_parameter(records.get(0x0C00), False),
            "toning": _decode_parameter(records.get(0x0D00), False),
            "toning_strength": _decode_parameter(records.get(0x0E00)),
            "mid_range_sharpening": _decode_parameter(records.get(0x1600)),
        }
        common = dict(
            path=path,
            version=tagged_version,
            name=_ascii(records.get(0x0200), 20),
            base_profile=struct.unpack(">H", base)[0],
            parameters=params,
            records=records,
            curve=_read_curve(records),
        )
        if tagged_version == "0310":
            return _parse_flexible(data, **common)
        return PictureControl(**common)

    settings = records.get(1)
    if settings is None or len(settings) < 36:
        raise PictureControlError("旧式 NCP 缺少设置记录")
    version = _ascii(settings[:4], 4)
    params = {
        "sharpening": _decode_parameter(settings[28:29], False),
        "contrast": _decode_parameter(settings[29:30], False),
        "brightness": _decode_parameter(settings[30:31], False),
        "saturation": _decode_parameter(settings[31:32], False),
        "hue": _decode_parameter(settings[32:33], False),
        "filter": _decode_parameter(settings[33:34], False),
        "toning": _decode_parameter(settings[34:35], False),
        "toning_strength": _decode_parameter(settings[35:36], False),
    }
    return PictureControl(
        path=path,
        version=version,
        name=_ascii(settings[4:24], 20),
        base_profile=struct.unpack_from(">H", settings, 24)[0],
        parameters=params,
        records=records,
        curve=_read_curve(records),
    )


def _parse_flexible(data: bytes, **common) -> FlexibleProfile:
    if len(data) < 392:
        raise PictureControlError("Flexible Color NP3 长度不足")

    def signed_at(offset: int) -> float:
        value = data[offset]
        return float(value - 0x80) if value not in (0x01, 0xFF) else 0.0

    blender: Dict[str, ColorBlenderBand] = {}
    for name, offset in zip(BLENDER_NAMES, range(0x14C, 0x164, 3)):
        blender[name] = ColorBlenderBand(
            hue=signed_at(offset),
            chroma=signed_at(offset + 1),
            brightness=signed_at(offset + 2),
        )

    grading: Dict[str, ColorGradeBand] = {}
    for name, offset in (("shadows", 0x170), ("midtones", 0x174), ("highlights", 0x178)):  # as the engine applies them
        grading[name] = ColorGradeBand(
            hue=float(((data[offset] & 0x0F) << 8) + data[offset + 1]),
            chroma=signed_at(offset + 2),
            brightness=signed_at(offset + 3),
        )

    return FlexibleProfile(
        **common,
        highlights=signed_at(0x11A),
        shadows=signed_at(0x124),
        white_level=signed_at(0x12E),
        black_level=signed_at(0x138),
        flexible_saturation=signed_at(0x142),
        blender=blender,
        grading=grading,
        blending=signed_at(0x180),
        balance=signed_at(0x182),
    )


def _record(record_id: int, payload: bytes) -> bytes:
    return struct.pack(">II", record_id, len(payload)) + payload


def _fixed_ascii(text: str, length: int) -> bytes:
    clean = "".join(ch for ch in text if 0x20 <= ord(ch) <= 0x7E)[: length - 1]
    return clean.encode("ascii") + bytes(length - len(clean))


def _np3_number(value: float, minimum: float, maximum: float) -> bytes:
    bounded = max(minimum, min(maximum, float(value)))
    encoded = max(2, min(0xFE, 0x80 + round(bounded * 4)))
    return bytes((encoded, 0x04))


def _curve_payload(curve: Iterable[int]) -> bytes:
    values = [max(0, min(32767, int(v))) for v in curve]
    if len(values) != 256:
        raise PictureControlError("曲线必须包含 256 个采样值")
    payload = bytearray(578)
    payload[:8] = bytes((0x49, 0x30, 0x00, 0xFF, 0x00, 0xFF, 0x01, 0x00))
    for index, value in enumerate(values):
        struct.pack_into(">H", payload, 66 + index * 2, value)
    return bytes(payload)


def build_z5_np3(
    name: str,
    parameters: Dict[str, float],
    curve: Optional[Iterable[int]] = None,
    base_profile: int = BASE_STANDARD,
) -> bytes:
    """Build the 0300 tagged layout observed in original Z5 C 1.41 exports."""
    has_curve = curve is not None
    monochrome = base_profile == BASE_MONOCHROME
    records = [
        _record(0x0100, b"0300"),
        _record(0x0200, _fixed_ascii(name, 20)),
        _record(0x0300, struct.pack(">H", base_profile)),
        _record(0x0400, b"\x00\x00"),
        _record(0x0500, b"\xFF\x01"),
        _record(0x0600, _np3_number(parameters.get("sharpening", 3), -3, 9)),
        _record(0x0700, _np3_number(parameters.get("clarity", 1), -5, 5)),
        _record(0x0800, b"\x01\x04" if has_curve else _np3_number(parameters.get("contrast", 0), -3, 3)),
        _record(0x0900, b"\x01\x04" if has_curve else _np3_number(parameters.get("brightness", 0), -1.5, 1.5)),
        _record(0x0A00, b"\xFF\x04" if monochrome else _np3_number(parameters.get("saturation", 0), -3, 3)),
        _record(0x0B00, b"\xFF\x04" if monochrome else _np3_number(parameters.get("hue", 0), -3, 3)),
        _record(0x0C00, b"\x80\x00" if monochrome else b"\xFF\x00"),
        _record(0x0D00, b"\x80\x00" if monochrome else b"\xFF\x00"),
        _record(0x0E00, b"\x80\x04" if monochrome else b"\xFF\x04"),
    ]
    for record_id in range(0x0F00, 0x1500, 0x0100):
        records.append(_record(record_id, b"\xFF\x01"))
    records.extend(
        (
            _record(0x1500, b"\xFF\x0A"),
            _record(0x1600, _np3_number(parameters.get("mid_range_sharpening", 2), -5, 5)),
        )
    )
    if curve is not None:
        records.append(_record(2, _curve_payload(curve)))
    return MAGIC + b"".join(records) + bytes(4)


def build_legacy_ncp(
    name: str,
    parameters: Dict[str, float],
    curve: Iterable[int],
    base_profile: int = BASE_STANDARD,
) -> bytes:
    """Build a classic 0100 NCP with a Nikon-style 256-entry luminance LUT."""
    settings = bytearray(36)
    settings[:4] = b"0100"
    settings[4:24] = _fixed_ascii(name, 20)
    struct.pack_into(">H", settings, 24, base_profile)
    settings[26] = 2
    settings[27] = 0xFF
    settings[28] = 0x80 + max(0, min(9, round(parameters.get("sharpening", 3))))
    settings[29] = 0x01
    settings[30] = 0x01
    if base_profile == BASE_MONOCHROME:
        settings[31:36] = bytes((0xFF, 0xFF, 0x80, 0x80, 0x80))
    else:
        settings[31] = 0x80 + max(-3, min(3, round(parameters.get("saturation", 0))))
        settings[32] = 0x80 + max(-3, min(3, round(parameters.get("hue", 0))))
        settings[33:36] = b"\xFF\xFF\xFF"
    return MAGIC + _record(1, bytes(settings)) + _record(2, _curve_payload(curve)) + bytes(4)
