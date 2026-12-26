import hashlib
import struct
import unittest
import xml.etree.ElementTree as ET
import zlib

import numpy as np

from z7colorlab.camera_raw import decode, encode, to_neutral
from z7colorlab.looks import SIZE
from z7colorlab.profile import _DIGITS, _TO_ADOBE_RGB, STEPS, _base85, build_profile
from z7colorlab.response import look_up

CRS = "{http://ns.adobe.com/camera-raw-settings/1.0/}"


def unpack(text):
    """The reverse of what the program writes, following the DNG SDK."""
    data = b""
    for start in range(0, len(text), 5):
        part = text[start : start + 5]
        number = sum(_DIGITS.index(digit) * 85**place for place, digit in enumerate(part))
        data += number.to_bytes(4, "little")[: 4 if len(part) == 5 else len(part) - 1]
    table = zlib.decompress(data[4:])
    assert len(table) == int.from_bytes(data[:4], "little")
    return table


class ProfileTests(unittest.TestCase):
    def test_text_form_for_every_length(self):
        for length in range(4, 9):
            data = bytes(range(250, 250 - length, -1))
            packed = len(data).to_bytes(4, "little") + zlib.compress(data)
            self.assertEqual(unpack(_base85(packed)), data)

    def test_the_table_holds_the_filter(self):
        axis = np.linspace(0, 1, SIZE)
        grid = np.stack(np.meshgrid(axis, axis, axis, indexing="ij"), -1).reshape(-1, 3)
        change = 0.8 * grid + [0.1, 0.05, 0] - grid
        settings = ET.fromstring(build_profile(change, "雨夜 <1>")).find(".//*[@{}RGBTable]".format(CRS))
        mark = settings.get(f"{CRS}RGBTable")
        table = unpack(settings.get(f"{CRS}Table_{mark}"))
        self.assertEqual(hashlib.md5(table).hexdigest().upper(), mark)
        self.assertEqual(struct.unpack("<4I", table[:16]), (1, 1, 3, STEPS))
        self.assertEqual(struct.unpack("<3I2d", table[-28:]), (1, 3, 0, 0, 2))
        self.assertIn("雨夜 <1>", [item.text for item in settings.iter()])
        steps = np.arange(STEPS) * 65535 / (STEPS - 1)
        start = np.round(np.stack(np.meshgrid(steps, steps, steps, indexing="ij"), -1)).reshape(-1, 3)
        values = ((np.frombuffer(table[16:-28], "<u2").reshape(-1, 3) + start) % 65536) / 65535
        given = np.array([[0.3, 0.4, 0.35]])
        neutral = given + look_up(to_neutral("plain"), given)
        read = look_up(values, (decode(given) @ _TO_ADOBE_RGB.T) ** (1 / 2.2))
        shown = encode(read**2.2 @ np.linalg.inv(_TO_ADOBE_RGB).T)
        self.assertLess(np.abs(shown - (0.8 * neutral + [0.1, 0.05, 0])).max(), 0.01)


if __name__ == "__main__":
    unittest.main()
