"""Collects pictures to match, finds the NEF each was made from, and makes the filter in the background."""
from __future__ import annotations

import io
import re
import secrets
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional

import numpy as np
from PIL import Image

from .align import Alignment, align
from .develop import to_8bit
from .library import MATCHED, Filter, FilterLibrary
from .matching import STANDARD, Pair, make_pair, match_pairs, match_style, read_picture, spots
from .nikon_engine import EngineError
from .style import mixed

MOST = 10  # pictures
_OWN = 8  # of the user's photos that samples are compared with
_ENOUGH = 4  # below this the example photos help out


class _Stopped(Exception):
    pass


@dataclass(frozen=True)
class Picture:
    id: str
    name: str
    image: Image.Image
    taken: str


def _taken(source) -> str:
    """When a picture was shot, to the second; edited copies usually keep this."""
    try:
        with Image.open(source) as image:
            exif = image.getexif()
            return str(exif.get_ifd(0x8769).get(36867) or exif.get(36867) or "")
    except Exception:  # damaged or unknown metadata only means that the time cannot help
        return ""


class MatchDesk:
    def __init__(
        self, library: FilterLibrary, photos: Callable[[], list[Path]], examples: Callable[[], list[Path]],
        render: Callable[[Path, bytes], np.ndarray], neutral: Callable[[Path], Image.Image],
    ):
        """``render`` gives 16-bit pixels at the size used for matching, ``neutral`` the picture that previews start from."""
        self.library, self.photos, self.examples, self.render, self.neutral = library, photos, examples, render, neutral
        self._lock = threading.Lock()
        self._pictures: dict[str, Picture] = {}
        self._times: dict[Path, str] = {}
        self._state: dict = {"state": "idle"}
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None

    def add(self, name: str, data: bytes) -> dict:
        with self._lock:
            if len(self._pictures) >= MOST:
                raise ValueError("Ten pictures are the most that can be used at once")
        picture = Picture(secrets.token_hex(6), Path(name).name, read_picture(data), _taken(io.BytesIO(data)))
        with self._lock:
            self._pictures[picture.id] = picture
        return self.public(picture)

    def public(self, picture: Picture) -> dict:
        found = self._made_from(picture)
        return {"id": picture.id, "name": picture.name, "photo": found[0].name if found else ""}

    def remove(self, picture_id: str) -> dict:
        with self._lock:
            self._pictures.pop(picture_id, None)
        return {}

    def thumbnail(self, picture_id: str) -> bytes:
        with self._lock:
            if picture_id not in self._pictures:
                raise ValueError("This picture is no longer in the list")
            image = self._pictures[picture_id].image.copy()
        image.thumbnail((320, 320))
        output = io.BytesIO()
        image.save(output, "JPEG", quality=85)
        return output.getvalue()

    def status(self) -> dict:
        with self._lock:
            pictures = list(self._pictures.values())
            state = dict(self._state)
        return state | {"pictures": [self.public(picture) for picture in pictures]}

    def cancel(self) -> dict:
        self._stop.set()
        return self.status()

    def _made_from(self, picture: Picture) -> list[Path]:
        """NEFs with the picture's name, else those shot in the same second."""
        photos = self.photos()
        stem = Path(picture.name).stem.lower()
        named = [path for path in photos if re.match(re.escape(path.stem.lower()) + r"(?!\d)", stem)]
        if named or not picture.taken:
            return named
        for path in photos:
            if path not in self._times:
                self._times[path] = _taken(path)
        return [path for path in photos if self._times[path] == picture.taken]

    def start(self, kind: str, name: str, skin: bool = True, anyway: bool = False, shown: Optional[Path] = None) -> dict:
        """``kind`` is "style" for pictures that are liked, or "pairs" for the user's own edited photos."""
        if kind not in ("style", "pairs"):
            raise ValueError("Unknown action")
        with self._lock:
            if self._state["state"] == "working":
                raise ValueError("A filter is already being made")
            pictures = list(self._pictures.values())
            if not pictures:
                raise ValueError("Add at least one picture first")
            self._state = {"state": "working", "progress": 0.0}
            self._stop.clear()

        def work() -> None:
            try:
                result = self._style(pictures, name, skin, anyway) if kind == "style" else self._pairs(pictures, name, shown)
            except _Stopped:
                result = {"state": "idle"}
            except (ValueError, EngineError) as error:
                result = {"state": "failed", "error": str(error)}
            except Exception:
                result = {"state": "failed", "error": "The filter could not be made"}
            with self._lock:
                self._state = result

        self._thread = threading.Thread(target=work, daemon=True)
        self._thread.start()
        return self.status()

    def _progress(self, first: float, last: float) -> Callable[[float], None]:
        def report(share: float) -> None:
            if self._stop.is_set():
                raise _Stopped
            with self._lock:
                self._state["progress"] = round(first + (last - first) * share, 3)
        return report

    def _render(self, path: Path, np3: bytes) -> np.ndarray:
        if self._stop.is_set():
            raise _Stopped
        return self.render(path, np3)

    def _each(self, work: Callable, items: list, last: float) -> list:
        """Results of ``work`` for all items, two at a time, without those that failed."""
        report, results = self._progress(0, last), []

        def one(item):
            if self._stop.is_set():
                return None
            try:
                return work(item)
            except (EngineError, OSError, ValueError):  # not a Z7 photo, or unreadable
                return None

        with ThreadPoolExecutor(2) as pool:
            for index, result in enumerate(pool.map(one, items)):
                report((index + 1) / len(items))
                if result is not None:
                    results.append(result)
        report(1)
        return results

    def _save(self, name: str, np3: bytes) -> Filter:
        return self.library.add(f"{name.strip() or 'My look'}.NP3", np3, MATCHED)

    def _style(self, pictures: list[Picture], name: str, skin: bool, anyway: bool) -> dict:
        samples = [picture.image for picture in pictures]
        if not anyway and mixed([spots(sample, 1500, seed)[2] for seed, sample in enumerate(samples)]):
            return {"state": "mixed"}
        photos = self.photos()
        chosen = [photos[i] for i in np.unique(np.linspace(0, len(photos) - 1, _OWN).round().astype(int))] if photos else []
        if len(chosen) < _ENOUGH:
            chosen += [path for path in self.examples() if path not in chosen]
        own = self._each(lambda path: (path, self.neutral(path)), chosen, 0.4)
        if not own:
            raise ValueError("None of the photos in this folder could be developed")
        match = match_style(own, samples, self._render, skin, self._progress(0.4, 1))
        saved = self._save(name, match.np3(name))
        return {"state": "done", "kind": "style", "filter": saved.public(), "used": len(samples), "skipped": []}

    def _pairs(self, pictures: list[Picture], name: str, shown: Optional[Path]) -> dict:
        def pair(item: tuple[int, Picture]) -> tuple[str, Optional[Pair]]:
            seed, picture = item
            best: Optional[tuple[Alignment, Path, np.ndarray]] = None
            for path in (self._made_from(picture) or ([shown] if shown else []))[:4]:
                pixels = self._render(path, STANDARD)
                found = align(Image.fromarray(to_8bit(pixels)), picture.image)
                if found and (best is None or found.score > best[0].score):
                    best = found, path, pixels
            return picture.name, make_pair(best[1], best[2], picture.image, seed, best[0]) if best else None

        found = self._each(pair, list(enumerate(pictures)), 0.3)
        pairs = [pair for _, pair in found if pair]
        if not pairs:
            raise ValueError("None of these pictures were made from the photos in this folder")
        match = match_pairs(pairs, self._render, self._progress(0.3, 1))
        used = {name for name, pair in found if pair}
        return {
            "state": "done", "kind": "pairs", "filter": self._save(name, match.np3(name)).public(), "used": len(pairs),
            "skipped": [picture.name for picture in pictures if picture.name not in used],
            "before": round(match.before, 1), "after": round(match.after, 1), "unseen": None if match.unseen is None else round(match.unseen, 1),
        }
