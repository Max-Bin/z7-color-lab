"""Restart-safe export queue."""
from __future__ import annotations

import os
import shutil
import sqlite3
import subprocess
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Iterator, Optional

from .develop import develop, photo_exif, save_jpeg, save_tiff
from .nikon_engine import MIN_FREE_BYTES, NikonEngine
from .previews import BACKGROUND, EngineSlots

SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
    id INTEGER PRIMARY KEY, created REAL NOT NULL, filter_name TEXT NOT NULL, np3 BLOB,
    strength REAL NOT NULL, format TEXT NOT NULL, quality INTEGER NOT NULL, edge INTEGER, folder TEXT NOT NULL,
    lighting INTEGER NOT NULL DEFAULT 1
);
CREATE TABLE IF NOT EXISTS items (
    id INTEGER PRIMARY KEY, job INTEGER NOT NULL, source TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'pending',
    output TEXT NOT NULL DEFAULT '', size INTEGER, modified INTEGER, error TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS item_status ON items(status);
CREATE INDEX IF NOT EXISTS item_job ON items(job);
"""
STAY_AWAKE = ["/usr/bin/caffeinate", "-i", "-w", str(os.getpid())]  # ends with this program at the latest
FORMATS = {"jpeg": ".jpg", "tiff": ".tif"}


@dataclass(frozen=True)
class ExportOptions:
    folder: Path
    format: str = "jpeg"
    quality: int = 95
    edge: Optional[int] = None
    strength: float = 1
    lighting: bool = True


def check_folder(folder: Path) -> Path:
    folder = Path(folder).expanduser()
    if not folder.is_absolute():
        raise ValueError("Enter the full path of a folder")
    if any(part.lower().endswith((".lrlibrary", ".lrdata", ".photoslibrary")) for part in folder.resolve().parts):
        raise ValueError("You cannot export into a Lightroom or Photos library")
    return folder


def _safe(name: str) -> str:
    return "".join(c if c.isalnum() or c in "-_ ." else "_" for c in name).strip(" .")[:60]


class ExportQueue:
    def __init__(self, database: Path, engine: NikonEngine, slots: EngineSlots, workers: int = 3):
        self.database, self.engine, self.slots, self.workers = Path(database), engine, slots, workers
        self.database.parent.mkdir(parents=True, exist_ok=True)
        self._wake = threading.Condition(threading.RLock())
        self._threads: list[threading.Thread] = []
        self._stopping = False
        self._exporting = 0
        self._awake: Optional[subprocess.Popen] = None
        self.notice = ""
        with self._db() as db:
            db.executescript(SCHEMA)
            if "lighting" not in {row["name"] for row in db.execute("PRAGMA table_info(jobs)")}:  # before version 1.2
                db.execute("ALTER TABLE jobs ADD COLUMN lighting INTEGER NOT NULL DEFAULT 1")
            for row in db.execute("SELECT * FROM items WHERE status='running'").fetchall():
                done = self._already_written(row)
                db.execute("UPDATE items SET status=? WHERE id=?", ("done" if done else "pending", row["id"]))
            waiting = db.execute("SELECT COUNT(*) FROM items WHERE status='pending'").fetchone()[0]
        # Writing files again straight after a restart would surprise people.
        self.paused = bool(waiting)
        if waiting:
            self.notice = f"Not exported last time: {waiting}. Click Resume to continue"

    @contextmanager
    def _db(self) -> Iterator[sqlite3.Connection]:
        db = sqlite3.connect(self.database, timeout=30)
        db.row_factory = sqlite3.Row
        try:
            with db:
                yield db
        finally:
            db.close()

    @staticmethod
    def _already_written(row: sqlite3.Row) -> bool:
        """The file's size and time were noted just before it got its final name."""
        try:
            info = Path(row["output"]).stat()
        except OSError:
            return False
        return bool(row["output"]) and info.st_size == row["size"] and abs(info.st_mtime_ns - row["modified"]) < 2_000_000_000

    def add(self, photos: list[Path], filter_name: str, np3: Optional[bytes], options: ExportOptions) -> int:
        if not photos:
            raise ValueError("Select some photos first")
        if options.format not in FORMATS:
            raise ValueError("Only JPEG and TIFF are supported")
        if not 0 <= options.strength <= 1 or not 1 <= options.quality <= 100:
            raise ValueError("Strength or quality is out of range")
        folder = check_folder(options.folder)
        folder.mkdir(parents=True, exist_ok=True)
        with self._wake, self._db() as db:
            job = db.execute(
                "INSERT INTO jobs(created,filter_name,np3,strength,format,quality,edge,folder,lighting) VALUES(?,?,?,?,?,?,?,?,?)",
                (time.time(), filter_name, np3, options.strength, options.format, options.quality, options.edge, str(folder), options.lighting),
            ).lastrowid
            db.executemany("INSERT INTO items(job,source) VALUES(?,?)", [(job, str(p)) for p in dict.fromkeys(photos)])
        self.resume()
        return int(job)

    def pause(self, notice: str = "") -> None:
        with self._wake:
            self.paused, self.notice = True, notice

    def resume(self) -> None:
        with self._wake:
            self.paused, self.notice = False, ""
            self._threads = [t for t in self._threads if t.is_alive()]
            while len(self._threads) < self.workers:
                thread = threading.Thread(target=self._work, daemon=True)
                self._threads.append(thread)
                thread.start()
            self._wake.notify_all()

    def cancel(self) -> None:
        with self._wake, self._db() as db:
            db.execute("UPDATE items SET status='cancelled' WHERE status='pending'")
            self.paused, self.notice = False, ""

    def retry(self) -> None:
        with self._wake, self._db() as db:
            job = db.execute("SELECT MAX(id) FROM jobs").fetchone()[0]
            db.execute("UPDATE items SET status='pending',error='' WHERE status='failed' AND job=?", (job,))
        self.resume()

    def close(self) -> None:
        """Finish the photos being written and stop."""
        with self._wake:
            self._stopping = True
            self._wake.notify_all()
        for thread in self._threads:
            thread.join()

    def status(self) -> dict:
        """Everything still open, plus the newest job."""
        with self._db() as db:
            scope = """FROM items JOIN jobs ON jobs.id=items.job WHERE job=(SELECT MAX(id) FROM jobs)
                       OR job IN (SELECT job FROM items WHERE status IN ('pending','running'))"""
            counts = dict.fromkeys(("pending", "running", "done", "failed", "cancelled"), 0)
            counts.update(db.execute(f"SELECT items.status,COUNT(*) {scope} GROUP BY items.status").fetchall())
            failures = [
                {"photo": Path(r["source"]).name, "error": r["error"]}
                for r in db.execute(f"SELECT source,error {scope} ORDER BY items.id").fetchall() if r["error"]
            ]
            last = db.execute("SELECT folder FROM jobs ORDER BY id DESC LIMIT 1").fetchone()
        return {
            "counts": counts, "total": sum(counts.values()), "paused": self.paused, "notice": self.notice,
            "failures": failures[:50], "folder": last["folder"] if last else "",
        }

    def _next(self) -> Optional[sqlite3.Row]:
        with self._wake:
            while not self._stopping:
                if not self.paused:
                    with self._db() as db:
                        row = db.execute(
                            """SELECT items.id AS item, source, jobs.* FROM items JOIN jobs ON jobs.id=items.job
                               WHERE status='pending' ORDER BY items.id LIMIT 1"""
                        ).fetchone()
                        if row and self._has_room(Path(row["folder"])):
                            db.execute("UPDATE items SET status='running',output='' WHERE id=?", (row["item"],))
                            self._exporting += 1
                            self._stay_awake()
                            return row
                if not self._exporting:
                    self._let_sleep()
                self._wake.wait()
            if not self._exporting:
                self._let_sleep()
        return None

    def _stay_awake(self) -> None:
        """An unattended export must not stop because the Mac goes to sleep. The display still may."""
        if self._awake is None:
            try:
                self._awake = subprocess.Popen(STAY_AWAKE, stdin=subprocess.DEVNULL, close_fds=False)
            except OSError:
                pass  # exporting matters more

    def _let_sleep(self) -> None:
        if self._awake is not None:
            self._awake.terminate()
            self._awake.wait()
            self._awake = None

    def _has_room(self, folder: Path) -> bool:
        try:
            free = shutil.disk_usage(folder).free
        except OSError:
            self.pause("Paused because the export folder cannot be found. Reconnect the disk, then click Resume")
            return False
        if free < MIN_FREE_BYTES + 1024**3:
            self.pause("Paused because less than 3 GB of disk space is left. Free some space, then click Resume")
            return False
        return True

    def _work(self) -> None:
        while (row := self._next()) is not None:
            try:
                self._export(row)
                outcome = ("done", "")
            except Exception as error:  # one bad photo must not stop the rest
                outcome = ("failed", str(error)[:500] or type(error).__name__)
            with self._wake:
                self._exporting -= 1
                with self._db() as db:
                    db.execute("UPDATE items SET status=?,error=? WHERE id=?", (*outcome, row["item"]))

    def _export(self, row: sqlite3.Row) -> None:
        source, folder = Path(row["source"]), Path(row["folder"])
        pixels = develop(self.engine, source, row["np3"], row["strength"], row["edge"], lambda: self.slots.use(BACKGROUND), bool(row["lighting"]))
        temporary = folder / f".z7colorlab-{row['item']}.part"
        try:
            if row["format"] == "tiff":
                save_tiff(temporary, pixels, photo_exif(source))
            else:
                save_jpeg(temporary, pixels, photo_exif(source), row["quality"])
            label = _safe(row["filter_name"]) or "Original"
            if row["np3"] is not None and row["strength"] < 1:
                label += f"_{round(row['strength'] * 100)}"
            self._publish(row["item"], temporary, folder / f"{source.stem}_{label}{FORMATS[row['format']]}")
        finally:
            temporary.unlink(missing_ok=True)

    def _publish(self, item: int, temporary: Path, wanted: Path) -> None:
        info = temporary.stat()
        with self._wake:  # one name is chosen and taken at a time
            target, number = wanted, 2
            while target.exists():
                target = wanted.with_name(f"{wanted.stem}-{number}{wanted.suffix}")
                number += 1
            with self._db() as db:
                db.execute(
                    "UPDATE items SET output=?,size=?,modified=? WHERE id=?",
                    (str(target), info.st_size, info.st_mtime_ns, item),
                )
            temporary.rename(target)
