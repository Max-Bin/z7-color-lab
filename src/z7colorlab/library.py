"""The user's folder of Picture Control files."""
from __future__ import annotations

import hashlib
import re
import threading
from dataclasses import dataclass
from pathlib import Path

from .models import FlexibleProfile
from .nikon_engine import unique_path
from .picture_control import PictureControlError, parse_picture_control

IMPORTED = "0-我导入的"
_SUFFIXES = {".np3", ".ncp", ".np2"}


@dataclass(frozen=True)
class Filter:
    id: str
    name: str
    category: str
    group: str
    path: Path
    usable: bool

    def public(self) -> dict:
        return {"id": self.id, "name": self.name, "category": self.category, "group": self.group}


def _is_flexible(data: bytes) -> bool:
    try:
        return isinstance(parse_picture_control(data), FlexibleProfile)
    except (PictureControlError, IndexError, ValueError):
        return False


class FilterLibrary:
    def __init__(self, root: Path):
        self.root = Path(root)
        self._lock = threading.Lock()
        self._filters: dict[str, Filter] = {}
        self.refresh()

    def _describe(self, path: Path) -> Filter:
        parts = path.relative_to(self.root).parts
        return Filter(
            hashlib.sha1("/".join(parts).encode()).hexdigest()[:12],
            path.stem,
            parts[0] if len(parts) > 1 else "其他",
            " / ".join(parts[1:-1]),
            path,
            _is_flexible(path.read_bytes()),
        )

    def refresh(self) -> None:
        paths = []
        if self.root.is_dir():
            paths = sorted(p for p in self.root.rglob("*") if p.suffix.lower() in _SUFFIXES and p.is_file())
        filters = {item.id: item for item in map(self._describe, paths)}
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
                raise ValueError("滤镜库里没有这款滤镜")
            return self._filters[filter_id]

    def read(self, filter_id: str) -> bytes:
        return self.get(filter_id).path.read_bytes()

    def add(self, filename: str, data: bytes) -> Filter:
        """Copy a file into the library, never replacing another one."""
        if not _is_flexible(data):
            raise ValueError("这个文件不是云创/灵活颜色 NP3，电脑上无法套用")
        stem = re.sub(r'[\x00-\x1f/\\:*?"<>|]', "_", Path(filename).stem).strip(". ")[:80] or "未命名"
        folder = self.root / IMPORTED
        folder.mkdir(parents=True, exist_ok=True)
        path = unique_path(folder / f"{stem}.NP3")
        with path.open("xb") as stream:
            stream.write(data)
        item = self._describe(path)
        with self._lock:
            self._filters[item.id] = item
        return item
