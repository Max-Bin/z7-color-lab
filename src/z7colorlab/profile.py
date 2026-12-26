"""Write a filter as a Lightroom / Camera Raw profile: a colour table instead of sliders.

The table takes a photo from Camera Raw's plain rendering ("Adobe Standard") to what Nikon's engine
makes of it, so a filter looks nearly the same in Lightroom. The format is that of the DNG SDK.
"""
from __future__ import annotations

import hashlib
import struct
import zlib
from xml.sax.saxutils import escape

import numpy as np

from .camera_raw import decode, encode, to_neutral
from .response import look_up

STEPS = 32
_DIGITS = "0123456789abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ.-:+=^!/*?`'|()[]{}@%$#"
_ADOBE_RGB, _GAMMA_22, _CLIP = 1, 3, 0  # what the table's numbers mean
_TO_ADOBE_RGB = np.array([[0.7151627, 0.2848373, 0], [0, 1, 0], [0, 0.0411705, 0.9588295]])


def _base85(data: bytes) -> str:
    """Adobe's own variant: the lowest digit first, and an alphabet that is safe in attributes once escaped."""
    padded = np.frombuffer(data + bytes(-len(data) % 4), "<u4").astype(np.uint64)
    digits = np.stack([padded // 85**place % 85 for place in range(5)], 1).ravel()
    return "".join(np.array(list(_DIGITS))[digits.astype(int)].tolist())[: len(data) // 4 * 5 + (len(data) % 4 + 1 if len(data) % 4 else 0)]


def _table(filter_table: np.ndarray) -> bytes:
    axis = np.arange(STEPS) / (STEPS - 1)
    grid = np.stack(np.meshgrid(axis, axis, axis, indexing="ij"), -1).reshape(-1, 3)
    plain = encode(np.clip(grid**2.2 @ np.linalg.inv(_TO_ADOBE_RGB).T, 0, 1))
    neutral = np.clip(plain + look_up(to_neutral("plain"), plain), 0, 1)
    result = np.clip(neutral + look_up(filter_table, neutral), 0, 1)
    wanted = np.round(np.clip(decode(result) @ _TO_ADOBE_RGB.T, 0, 1) ** (1 / 2.2) * 65535).astype(np.int64)
    unchanged = np.round(grid * 65535).astype(np.int64)
    head = struct.pack("<4I", 1, 1, 3, STEPS)
    tail = struct.pack("<3I2d", _ADOBE_RGB, _GAMMA_22, _CLIP, 0, 2)  # strength from 0 to 200 %
    return head + ((wanted - unchanged) & 0xFFFF).astype("<u2").tobytes() + tail


def build_profile(filter_table: np.ndarray, name: str) -> bytes:
    """``filter_table`` is the filter's change of Nikon's neutral rendering, as in ``LookTables``."""
    table = _table(filter_table)
    mark = hashlib.md5(table).hexdigest().upper()
    text = _base85(len(table).to_bytes(4, "little") + zlib.compress(table, 9))
    uuid = hashlib.md5(f"Z7 Color Lab\0{name}\0{mark}".encode()).hexdigest().upper()
    supports = "".join(f'\n   crs:Supports{what}="{value}"' for what, value in (
        ("Amount", True), ("Color", True), ("Monochrome", False), ("HighDynamicRange", False), ("NormalDynamicRange", True), ("SceneReferred", True), ("OutputReferred", False),
    ))

    def words(tag: str, value: str) -> str:
        return f'   <crs:{tag}><rdf:Alt><rdf:li xml:lang="x-default">{escape(value)}</rdf:li></rdf:Alt></crs:{tag}>\n'

    return (
        '<x:xmpmeta xmlns:x="adobe:ns:meta/">\n <rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">\n  <rdf:Description rdf:about=""\n'
        f'   xmlns:crs="http://ns.adobe.com/camera-raw-settings/1.0/"\n   crs:PresetType="Look"\n   crs:Cluster=""\n   crs:UUID="{uuid}"{supports}\n'
        '   crs:CameraModelRestriction=""\n   crs:Copyright=""\n   crs:ContactInfo=""\n   crs:Version="15.4"\n   crs:ProcessVersion="11.0"\n   crs:ConvertToGrayscale="False"\n'
        f'   crs:CameraProfile="Adobe Standard"\n   crs:RGBTable="{mark}"\n   crs:Table_{mark}="{escape(text, {chr(34): "&quot;"})}"\n   crs:HasSettings="True">\n'
        f'{words("Name", name)}{words("ShortName", "")}{words("SortName", "")}{words("Group", "Z7 Color Lab")}{words("Description", "")}'
        "  </rdf:Description>\n </rdf:RDF>\n</x:xmpmeta>\n"
    ).encode("utf-8")
