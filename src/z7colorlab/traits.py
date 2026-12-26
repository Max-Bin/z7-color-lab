"""What a filter looks like in a few words, and which filters look alike.

Every filter's colour table is asked what it makes of the same few dozen everyday colours.
"""
from __future__ import annotations

import threading
from pathlib import Path
from typing import Optional

import numpy as np

from .color_engine import delta_e_2000, srgb_to_lab
from .looks import LookTables, table_name
from .response import lab_to_srgb, look_up

_GREYS = 9
MONO, WARM, COOL, VIVID, MUTED, STRONG, SOFT, FADED = "mono", "warm", "cool", "vivid", "muted", "strong", "soft", "faded"


def _everyday() -> np.ndarray:
    """Greys from dark to light, then soft and stronger colours all around, in the neutral rendering."""
    greys = [(light, 0, 0) for light in np.linspace(12, 92, _GREYS)]
    around = [(light, chroma * np.cos(hue), chroma * np.sin(hue)) for light, chroma in ((35, 14), (60, 16), (55, 32)) for hue in np.radians(np.arange(20, 380, 30))]
    skin = [(45, 14, 17), (62, 13, 18), (75, 9, 15)]
    return np.clip(lab_to_srgb(np.array(greys + around + skin, float)), 0, 1)


_COLORS = _everyday()


def signature(table: np.ndarray) -> np.ndarray:
    """Lab values of the everyday colours under a filter's table."""
    return srgb_to_lab(np.clip(_COLORS + look_up(table, _COLORS), 0, 1))


def save_signatures(path: Path, tables: dict[str, np.ndarray]) -> None:
    np.savez_compressed(path, names=np.array(list(tables)), values=np.stack([signature(table) for table in tables.values()]).astype(np.float16))


class Traits:
    def __init__(self, looks: LookTables, shipped: Optional[Path] = None):
        """``shipped`` holds the signatures of the filters that come with the app, as reading every table takes a while."""
        self.looks = looks
        self._lock = threading.Lock()
        self._known: dict[str, np.ndarray] = {}
        if shipped and shipped.is_file():
            with np.load(shipped) as data:
                self._known = dict(zip(data["names"].tolist(), data["values"].astype(np.float64)))

    def _signatures(self, filters) -> dict[str, np.ndarray]:
        """Lab values per filter id; filters whose table is not measured yet are missing."""
        found = {}
        with self._lock:
            for item in filters:
                name = table_name(item.data)
                if name not in self._known and (table := self.looks.table(item.data)) is not None:
                    self._known[name] = signature(table)
                if name in self._known:
                    found[item.id] = self._known[name]
        return found

    def describe(self, filters) -> dict[str, list[str]]:
        return {key: words(lab) for key, lab in self._signatures(filters).items()}

    def similar(self, filters, wanted: str, most: int = 120) -> list[str]:
        """Ids of the filters that look most like ``wanted``, which comes first."""
        known = self._signatures(filters)
        if wanted not in known:
            raise ValueError("This filter has not been measured yet. Try again in a moment")
        ids = list(known)
        everyone = np.stack([known[key] for key in ids])
        apart = delta_e_2000(everyone.reshape(-1, 3), np.tile(known[wanted], (len(ids), 1))).reshape(len(ids), -1).mean(1)
        apart[ids.index(wanted)] = -1
        return [ids[at] for at in np.argsort(apart, kind="stable")[:most]]


def words(lab: np.ndarray) -> list[str]:
    """The limits are where about a fifth of the library's filters lie beyond."""
    greys, colors = lab[:_GREYS], lab[_GREYS:, 1:]
    mono = np.abs(colors - colors.mean(0)).mean() < 2  # a toned black-and-white filter gives all colours the same tint
    chroma = np.hypot(*colors.T).mean()
    warmth = (greys[2:7, 2] + 0.5 * greys[2:7, 1]).mean()
    contrast = greys[6, 0] - greys[2, 0]
    found = {
        MONO: mono, WARM: warmth > 3.5, COOL: warmth < -1.5, VIVID: chroma > 25, MUTED: chroma < 15.5 and not mono,
        STRONG: contrast > 53, SOFT: contrast < 45, FADED: greys[0, 0] > 11,
    }
    return [word for word, true in found.items() if true]
