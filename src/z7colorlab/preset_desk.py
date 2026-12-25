"""Turns Lightroom presets into filters, one after another in the background."""
from __future__ import annotations

import threading
from collections import deque

from .library import IMPORTED, FilterLibrary
from .lightroom import Preset, convert, read_preset, sharpness


class _Stopped(Exception):
    pass


class PresetDesk:
    def __init__(self, library: FilterLibrary):
        self.library = library
        self._lock = threading.Lock()
        self._waiting: deque[Preset] = deque()
        self._done: list[dict] = []
        self._now, self._share = "", 0.0
        self._stop = threading.Event()
        self._busy = False

    def add(self, filename: str, data: bytes) -> dict:
        preset = read_preset(filename, data)
        with self._lock:
            if not self._busy:
                self._done, self._busy = [], True
                threading.Thread(target=self._work, daemon=True).start()
            self._waiting.append(preset)
        return self.status()

    def status(self) -> dict:
        with self._lock:
            finished = len(self._done)
            total = finished + len(self._waiting) + bool(self._now)
            return {"busy": self._busy, "total": total, "finished": finished, "now": self._now, "share": round((finished + self._share) / max(total, 1), 3), "done": list(self._done)}

    def cancel(self) -> dict:
        with self._lock:
            self._waiting.clear()
            self._stop.set()
        return self.status()

    def _progress(self, share: float) -> None:
        if self._stop.is_set():
            raise _Stopped
        self._share = share

    def _work(self) -> None:
        while True:
            with self._lock:
                self._now, self._share = "", 0.0
                if not self._waiting:
                    self._busy = False
                    return
                preset = self._waiting.popleft()
                self._now = preset.name
                self._stop.clear()  # whatever is waiting was added after the last cancel
            result: dict = {"name": preset.name, "left_out": list(preset.left_out)}
            try:
                np3 = convert(preset, self._progress).np3(preset.name, sharpness(preset))
                result["filter"] = self.library.add(f"{preset.name.replace('/', '_')}.NP3", np3, IMPORTED).public()
            except _Stopped:
                continue
            except ValueError as error:
                result["error"] = str(error)
            except Exception:
                result["error"] = "The filter could not be made"
            with self._lock:
                self._done.append(result)
