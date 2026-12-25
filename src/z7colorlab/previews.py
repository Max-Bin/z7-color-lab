"""Engine scheduling and an on-disk cache of small renderings."""
from __future__ import annotations

import hashlib
import heapq
import io
import itertools
import os
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator, Optional

import rawpy
from PIL import Image

from .develop import develop, save_jpeg
from .nikon_engine import NikonEngine

CACHE_BYTES = 1024**3
INTERACTIVE, BACKGROUND = 0, 5


class EngineSlots:
    """Two renders at once is fastest on this engine; the lowest priority number goes first."""

    def __init__(self, count: int = 2):
        self._free = count
        self._waiting: list[tuple[int, int]] = []
        self._order = itertools.count()
        self._ready = threading.Condition()

    @contextmanager
    def use(self, priority: int = BACKGROUND) -> Iterator[None]:
        ticket = (priority, next(self._order))
        with self._ready:
            heapq.heappush(self._waiting, ticket)
            self._ready.wait_for(lambda: self._free and self._waiting[0] == ticket)
            heapq.heappop(self._waiting)
            self._free -= 1
            self._ready.notify_all()
        try:
            yield
        finally:
            with self._ready:
                self._free += 1
                self._ready.notify_all()


class PreviewCache:
    def __init__(self, folder: Path, engine: NikonEngine, slots: EngineSlots, limit: int = CACHE_BYTES):
        self.folder, self.engine, self.slots, self.limit = Path(folder), engine, slots, limit
        self.folder.mkdir(parents=True, exist_ok=True)
        self.lighting = True  # whether Active D-Lighting counts
        self._guard = threading.Lock()
        self._busy: dict[str, list] = {}  # a lock and how many threads want it
        self._size: Optional[int] = None  # bytes in the cache, once counted

    def _path(self, photo: Path, kind: str) -> Path:
        info = photo.stat()
        key = f"{photo}|{info.st_size}|{info.st_mtime_ns}|{kind}|{self.engine.status().version}"
        return self.folder / (hashlib.sha256(key.encode()).hexdigest()[:32] + ".jpg")

    def _render_path(self, photo: Path, np3: Optional[bytes], edge: int, lighting: bool) -> Path:
        return self._path(photo, f"{hashlib.sha256(np3).hexdigest() if np3 else 'base'}|{edge}{'' if lighting else '|flat'}")

    def cached(self, photo: Path, np3: Optional[bytes], edge: int) -> Optional[Path]:
        path = self._render_path(photo, np3, edge, self.lighting)
        return path if path.is_file() else None

    def image(self, photo: Path, np3: Optional[bytes], edge: int, priority: int = INTERACTIVE) -> Path:
        lighting = self.lighting
        path = self._render_path(photo, np3, edge, lighting)
        with self._once(path):
            if not path.is_file():
                with self.slots.use(priority):
                    pixels = develop(self.engine, photo, np3, edge=edge, lighting=lighting)
                self._store(path, lambda target: save_jpeg(target, pixels, quality=92))
        os.utime(path)
        return path

    def thumbnail(self, photo: Path, edge: int = 360) -> Path:
        """From the JPEG inside the NEF, so it needs no engine time."""
        path = self._path(photo, f"embedded|{edge}")
        with self._once(path):
            if not path.is_file():
                with rawpy.imread(str(photo)) as raw:
                    data, flip = raw.extract_thumb().data, raw.sizes.flip
                with Image.open(io.BytesIO(data)) as image:
                    image.draft("RGB", (edge * 2, edge * 2))
                    image = image.convert("RGB")
                    image.thumbnail((edge, edge), Image.Resampling.LANCZOS)
                    turn = {3: Image.Transpose.ROTATE_180, 5: Image.Transpose.ROTATE_90, 6: Image.Transpose.ROTATE_270}.get(flip)
                    if turn is not None:
                        image = image.transpose(turn)
                self._store(path, lambda target: image.save(target, "JPEG", quality=85))
        return path

    @contextmanager
    def _once(self, path: Path) -> Iterator[None]:
        with self._guard:
            entry = self._busy.setdefault(path.name, [threading.Lock(), 0])
            entry[1] += 1
        try:
            with entry[0]:
                yield
        finally:
            with self._guard:
                entry[1] -= 1
                if not entry[1]:
                    del self._busy[path.name]

    def _store(self, path: Path, write) -> None:
        temporary = path.with_suffix(f".{threading.get_ident()}.part")
        try:
            write(temporary)
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)
        with self._guard:
            if self._size is not None:
                self._size += path.stat().st_size
            if self._size is None or self._size > self.limit:
                self._trim(keep=path)

    def _trim(self, keep: Path) -> None:
        """Count the cache; if it is too big, remove the oldest files with some room to spare."""
        files = []
        for path in self.folder.glob("*.jpg"):
            try:
                info = path.stat()
                files.append((info.st_mtime, info.st_size, path))
            except FileNotFoundError:
                pass
        self._size = sum(size for _, size, _ in files)
        if self._size <= self.limit:
            return
        for _, size, path in sorted(files):
            if self._size <= self.limit * 0.9:
                return
            if path != keep:
                path.unlink(missing_ok=True)
                self._size -= size
