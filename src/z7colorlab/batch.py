from __future__ import annotations

import json
import hashlib
import sqlite3
import threading
import time
import uuid
from contextlib import contextmanager
from dataclasses import asdict
from pathlib import Path
from typing import Callable, Iterable, Iterator, Optional

from .color_engine import apply_candidate, load_export_image, save_rgb
from .models import Candidate


SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
    id TEXT PRIMARY KEY,
    created REAL NOT NULL,
    output_dir TEXT NOT NULL,
    format TEXT NOT NULL,
    quality INTEGER NOT NULL,
    status TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS items (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id TEXT NOT NULL,
    source TEXT NOT NULL,
    profile_name TEXT NOT NULL,
    candidate_json TEXT NOT NULL,
    output TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending',
    progress REAL NOT NULL DEFAULT 0,
    attempts INTEGER NOT NULL DEFAULT 0,
    error TEXT NOT NULL DEFAULT '',
    updated REAL NOT NULL,
    UNIQUE(job_id, source, profile_name)
);
"""


def _candidate_to_json(candidate: Candidate) -> str:
    return json.dumps(asdict(candidate), ensure_ascii=False, separators=(",", ":"))


def _candidate_from_json(payload: str) -> Candidate:
    data = json.loads(payload)
    data["recommended_settings"] = tuple(data.get("recommended_settings", ()))
    return Candidate(**data)


class BatchQueue:
    """SQLite-backed, restart-safe fast-render queue."""

    def __init__(self, database: Path | str):
        self.database = Path(database)
        self.database.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._pause = threading.Event()
        self._cancel = threading.Event()
        self._worker: Optional[threading.Thread] = None
        with self._connect() as conn:
            conn.executescript(SCHEMA)
            conn.execute("UPDATE items SET status='pending' WHERE status='running'")
            conn.execute("UPDATE jobs SET status='paused' WHERE status='running'")

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.database, timeout=30)
        conn.row_factory = sqlite3.Row
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def create_job(
        self,
        sources: Iterable[Path | str],
        candidates: Iterable[tuple[str, Candidate]],
        output_dir: Path | str,
        image_format: str = "JPEG",
        quality: int = 95,
    ) -> str:
        job_id = uuid.uuid4().hex[:12]
        output_dir = Path(output_dir)
        output_dir.mkdir(parents=True, exist_ok=True)
        extension = ".jpg" if image_format.upper() == "JPEG" else ".png"
        now = time.time()
        with self._connect() as conn:
            conn.execute(
                "INSERT INTO jobs VALUES(?,?,?,?,?,?)",
                (job_id, now, str(output_dir), image_format.upper(), int(quality), "pending"),
            )
            for source in sources:
                source = Path(source)
                source_tag = hashlib.sha1(str(source).encode("utf-8")).hexdigest()[:6]
                for profile_name, candidate in candidates:
                    safe_profile = "".join(c for c in profile_name if c.isalnum() or c in "-_")[:32] or "LOOK"
                    target = output_dir / safe_profile / f"{source.stem}_{source_tag}_{safe_profile}{extension}"
                    conn.execute(
                        """INSERT OR IGNORE INTO items
                           (job_id,source,profile_name,candidate_json,output,status,updated)
                           VALUES(?,?,?,?,?,'pending',?)""",
                        (job_id, str(source), safe_profile, _candidate_to_json(candidate), str(target), now),
                    )
        return job_id

    def latest_job(self) -> Optional[str]:
        with self._connect() as conn:
            row = conn.execute("SELECT id FROM jobs ORDER BY created DESC LIMIT 1").fetchone()
        return str(row["id"]) if row else None

    def list_items(self, job_id: str) -> list[dict]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT id,source,profile_name,output,status,progress,attempts,error FROM items WHERE job_id=? ORDER BY id",
                (job_id,),
            ).fetchall()
        return [dict(row) for row in rows]

    def summary(self, job_id: str) -> dict[str, int]:
        result = {"pending": 0, "running": 0, "done": 0, "failed": 0, "cancelled": 0}
        with self._connect() as conn:
            for row in conn.execute("SELECT status,COUNT(*) n FROM items WHERE job_id=? GROUP BY status", (job_id,)):
                result[row["status"]] = row["n"]
        return result

    def pause(self) -> None:
        self._pause.set()

    def resume(self) -> None:
        self._pause.clear()

    def cancel(self, job_id: Optional[str] = None) -> None:
        self._cancel.set()
        if job_id and not (self._worker and self._worker.is_alive()):
            with self._connect() as conn:
                conn.execute(
                    "UPDATE items SET status='cancelled',updated=? WHERE job_id=? AND status='pending'",
                    (time.time(), job_id),
                )
                conn.execute("UPDATE jobs SET status='cancelled' WHERE id=?", (job_id,))

    def retry_failed(self, job_id: str) -> None:
        with self._connect() as conn:
            conn.execute(
                "UPDATE items SET status='pending',progress=0,error='',updated=? WHERE job_id=? AND status IN ('failed','cancelled')",
                (time.time(), job_id),
            )
            conn.execute("UPDATE jobs SET status='pending' WHERE id=?", (job_id,))

    def start(self, job_id: str, callback: Optional[Callable[[dict], None]] = None) -> None:
        if self._worker and self._worker.is_alive():
            return
        self._pause.clear()
        self._cancel.clear()
        self._worker = threading.Thread(target=self._run, args=(job_id, callback), daemon=True)
        self._worker.start()

    def _notify(self, callback: Optional[Callable[[dict], None]], job_id: str, **extra) -> None:
        if callback:
            callback({"job_id": job_id, "summary": self.summary(job_id), **extra})

    def _run(self, job_id: str, callback: Optional[Callable[[dict], None]]) -> None:
        with self._connect() as conn:
            job = conn.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
            if not job:
                return
            conn.execute("UPDATE jobs SET status='running' WHERE id=?", (job_id,))
        while True:
            if self._cancel.is_set():
                with self._connect() as conn:
                    conn.execute("UPDATE items SET status='cancelled',updated=? WHERE job_id=? AND status='pending'", (time.time(), job_id))
                    conn.execute("UPDATE jobs SET status='cancelled' WHERE id=?", (job_id,))
                self._notify(callback, job_id, state="cancelled")
                return
            if self._pause.is_set():
                with self._connect() as conn:
                    conn.execute("UPDATE jobs SET status='paused' WHERE id=?", (job_id,))
                self._notify(callback, job_id, state="paused")
                while self._pause.is_set() and not self._cancel.is_set():
                    time.sleep(0.15)
                with self._connect() as conn:
                    conn.execute("UPDATE jobs SET status='running' WHERE id=?", (job_id,))
            with self._connect() as conn:
                first = conn.execute(
                    "SELECT * FROM items WHERE job_id=? AND status='pending' ORDER BY id LIMIT 1",
                    (job_id,),
                ).fetchone()
                rows = []
                if first:
                    rows = conn.execute(
                        "SELECT * FROM items WHERE job_id=? AND source=? AND status='pending' ORDER BY id",
                        (job_id, first["source"]),
                    ).fetchall()
                    conn.executemany(
                        "UPDATE items SET status='running',attempts=attempts+1,updated=? WHERE id=?",
                        [(time.time(), row["id"]) for row in rows],
                    )
            if not rows:
                with self._connect() as conn:
                    failed = conn.execute("SELECT COUNT(*) FROM items WHERE job_id=? AND status='failed'", (job_id,)).fetchone()[0]
                    conn.execute("UPDATE jobs SET status=? WHERE id=?", ("finished_with_errors" if failed else "done", job_id))
                self._notify(callback, job_id, state="done")
                return
            self._notify(callback, job_id, state="running", item_id=rows[0]["id"], source=rows[0]["source"])
            try:
                # Decode one RAW once, then fan it out to every requested look.
                rgb = load_export_image(rows[0]["source"])
            except Exception as exc:
                with self._connect() as conn:
                    conn.executemany(
                        "UPDATE items SET status='failed',error=?,updated=? WHERE id=?",
                        [(str(exc)[:1000], time.time(), row["id"]) for row in rows],
                    )
                self._notify(callback, job_id, item_id=rows[0]["id"])
                continue
            for row in rows:
                try:
                    rendered = apply_candidate(rgb, _candidate_from_json(row["candidate_json"]))
                    target = Path(row["output"])
                    target.parent.mkdir(parents=True, exist_ok=True)
                    save_rgb(target, rendered, quality=int(job["quality"]))
                    with self._connect() as conn:
                        conn.execute(
                            "UPDATE items SET status='done',progress=1,error='',updated=? WHERE id=?",
                            (time.time(), row["id"]),
                        )
                except Exception as exc:
                    with self._connect() as conn:
                        conn.execute(
                            "UPDATE items SET status='failed',error=?,updated=? WHERE id=?",
                            (str(exc)[:1000], time.time(), row["id"]),
                        )
                self._notify(callback, job_id, item_id=row["id"])
