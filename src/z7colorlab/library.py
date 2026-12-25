"""The user's folder of Picture Control files."""
from __future__ import annotations

import hashlib
import io
import json
import re
import subprocess
import threading
import zipfile
import zlib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

from .models import FlexibleProfile
from .nikon_engine import unique_path
from .picture_control import PictureControlError, parse_picture_control

IMPORTED, MATCHED = "0-我导入的", "0-我仿的色"  # the page shows folder names in the user's language
_SUFFIXES = {".np3", ".ncp", ".np2"}
_FAVORITES = "favorites.json"
_MOST_FILES, _LARGEST = 20_000, 100_000  # in a backup; a filter has about a thousand bytes


def _move_to_trash(path: Path) -> None:
    done = subprocess.run(["/usr/bin/trash", "-s", str(path)], capture_output=True, close_fds=False)
    if done.returncode or path.exists():
        raise ValueError("The filter could not be moved to the Trash")


def _clean(name: str) -> str:
    return re.sub(r'[\x00-\x1f/\\:*?"<>|]', "_", name).strip(". ")[:80]


@dataclass(frozen=True)
class Filter:
    id: str
    name: str
    category: str
    group: str
    path: Path
    usable: bool
    data: bytes = field(repr=False)
    own: bool = False  # the user's, not part of the app

    def public(self) -> dict:
        return {"id": self.id, "name": self.name, "category": self.category, "group": self.group, "own": self.own}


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
        self._changes = threading.RLock()  # one change to the files at a time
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
            path.is_relative_to(self.own) and parts[0] in (IMPORTED, MATCHED),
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
        with self._changes:
            folder = self.own / category
            folder.mkdir(parents=True, exist_ok=True)
            path = unique_path(folder / f"{_clean(Path(filename).stem) or 'Untitled'}.NP3")
            with path.open("xb") as stream:
                stream.write(data)
            return self._keep(path)

    def _keep(self, path: Path) -> Filter:
        item = self._describe(path)
        with self._lock:
            self._filters[item.id] = item
        return item

    def _own(self, filter_id: str) -> Filter:
        item = self.get(filter_id)
        if not item.own:
            raise ValueError("Filters that came with the app cannot be changed")
        return item

    def rename(self, filter_id: str, name: str) -> Filter:
        """The renamed filter, which has another id."""
        with self._changes:
            item, stem = self._own(filter_id), _clean(name)
            if not stem:
                raise ValueError("Enter a name")
            if stem == item.name:
                return item
            same = stem.lower() == item.name.lower()  # only the case differs, so the "other" file is this one
            path = item.path.with_name(f"{stem}{item.path.suffix}") if same else unique_path(item.path.with_name(f"{stem}{item.path.suffix}"))
            item.path.rename(path)
            with self._lock:
                self._filters.pop(filter_id, None)
            return self._keep(path)

    def remove(self, filter_id: str) -> None:
        with self._changes:
            _move_to_trash(self._own(filter_id).path)
            with self._lock:
                self._filters.pop(filter_id, None)

    def backup(self, folder: Path, name: str, favorites: list[str]) -> Path:
        """Everything the user added, and the favorites, in one ZIP file."""
        with self._lock:
            kept = [item for item in self._filters.values() if item.own]
        path = unique_path(folder / name)
        output = io.BytesIO()
        with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as archive:
            for item in kept:
                archive.writestr(f"{item.category}/{item.path.name}", item.data)
            archive.writestr(_FAVORITES, json.dumps(favorites))
        with path.open("xb") as stream:
            stream.write(output.getvalue())
        return path

    def restore(self, data: bytes) -> tuple[list[Filter], list[str]]:
        """Filters from a backup, or any ZIP file with NP3 files, and the favorites it lists."""
        try:
            archive = zipfile.ZipFile(io.BytesIO(data))
        except zipfile.BadZipFile:
            raise ValueError("This ZIP file cannot be read") from None
        found, renamed, favorites = [], {}, []
        with archive:
            for entry in archive.infolist()[:_MOST_FILES]:
                largest = _LARGEST if entry.filename != _FAVORITES else 10 * _LARGEST
                if entry.is_dir() or entry.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
                    continue
                try:
                    with archive.open(entry) as file:
                        content = file.read(largest + 1)  # the size the ZIP file states may be wrong
                    if len(content) > largest:
                        continue
                except (zipfile.BadZipFile, zlib.error, RuntimeError, NotImplementedError, OSError, ValueError):  # damaged or with a password
                    continue
                if entry.filename == _FAVORITES:
                    try:
                        listed = json.loads(content)
                    except ValueError:
                        continue
                    favorites = [str(item) for item in listed] if isinstance(listed, list) else []
                    continue
                *_, folder, filename = ("", *entry.filename.split("/"))
                if not filename.lower().endswith(".np3") or filename.startswith("._") or not _is_flexible(content):
                    continue
                item = self.add(filename, content, folder if folder in (IMPORTED, MATCHED) else IMPORTED)
                found.append(item)
                renamed[hashlib.sha1(entry.filename.encode()).hexdigest()[:12]] = item.id
        if not found and not favorites:
            raise ValueError("There are no Flexible Color NP3 files in this ZIP file")
        return found, [renamed.get(item, item) for item in favorites]
