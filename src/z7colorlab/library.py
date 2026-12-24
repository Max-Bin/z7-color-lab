"""The user's folder of Picture Control files."""
from __future__ import annotations

import hashlib
import re
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

from .models import FlexibleProfile
from .nikon_engine import unique_path
from .picture_control import PictureControlError, parse_picture_control

IMPORTED, MATCHED = "0-我导入的", "0-我仿的色"  # the page shows folder names in the user's language
_SUFFIXES = {".np3", ".ncp", ".np2"}


@dataclass(frozen=True)
class Filter:
    id: str
    name: str
    category: str
    group: str
    path: Path
    usable: bool
    data: bytes = field(repr=False)

    def public(self) -> dict:
        return {"id": self.id, "name": self.name, "category": self.category, "group": self.group}


def _is_flexible(data: bytes) -> bool:
    try:
        return isinstance(parse_picture_control(data), FlexibleProfile)
    except (PictureControlError, IndexError, ValueError):
        return False


class FilterLibrary:
    def __init__(self, root: Path, own: Optional[Path] = None):
        """``own`` keeps what the user imports, outside the library that comes with the app."""
        self.root, self.own = Path(root), Path(own or root)
        self._lock = threading.Lock()
        self._filters: dict[str, Filter] = {}
        self.refresh()

    def _describe(self, path: Path) -> Filter:
        parts = path.relative_to(self.own if path.is_relative_to(self.own) else self.root).parts
        data = path.read_bytes()
        return Filter(
            hashlib.sha1("/".join(parts).encode()).hexdigest()[:12],
            path.stem,
            parts[0] if len(parts) > 1 else "Other",
            " / ".join(parts[1:-1]),
            path,
            _is_flexible(data),
            data,
        )

    def refresh(self) -> None:
        paths = {p for root in (self.root, self.own) for p in root.rglob("*") if p.suffix.lower() in _SUFFIXES and p.is_file()}
        filters = {item.id: item for item in map(self._describe, sorted(paths))}
        with self._lock:
            self._filters = filters

    def entries(self) -> list[Filter]:
        """Filters the engine can apply; older formats only work in the camera."""
        with self._lock:
            return [item for item in self._filters.values() if item.usable]

    def unusable_count(self) -> int:
        with self._lock:
            return sum(not item.usable for item in self._filters.values())

    def get(self, filter_id: str) -> Filter:
        with self._lock:
            if filter_id not in self._filters:
                raise ValueError("This filter is no longer in the library")
            return self._filters[filter_id]

    def read(self, filter_id: str) -> bytes:
        return self.get(filter_id).data

    def add(self, filename: str, data: bytes, category: str = IMPORTED) -> Filter:
        """Copy a file into the library, never replacing another one. A recipe that is already there is returned as it is."""
        if not _is_flexible(data):
            raise ValueError("This is not a Flexible Color NP3 file, so it cannot be used on the computer")
        known = next((item for item in self.entries() if item.data == data), None)
        if known:
            return known
        stem = re.sub(r'[\x00-\x1f/\\:*?"<>|]', "_", Path(filename).stem).strip(". ")[:80] or "Untitled"
        folder = self.own / category
        folder.mkdir(parents=True, exist_ok=True)
        path = unique_path(folder / f"{stem}.NP3")
        with path.open("xb") as stream:
            stream.write(data)
        item = self._describe(path)
        with self._lock:
            self._filters[item.id] = item
        return item
