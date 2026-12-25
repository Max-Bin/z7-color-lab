import os
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

import numpy as np
import tifffile
from PIL import Image

from test_core import synthetic_flexible_np3
from z7colorlab import export_queue
from z7colorlab.develop import blend, develop, photo_exif, save_jpeg, save_tiff
from z7colorlab.export_queue import ExportOptions, ExportQueue, check_folder
from z7colorlab.library import FilterLibrary
from z7colorlab.nikon_engine import EngineError, EngineStatus
from z7colorlab.previews import EngineSlots, PreviewCache


class FakeEngine:
    """Grey photo; any filter makes it brighter."""

    def __init__(self, delay=0.0):
        self.calls, self.delay, self.gate = [], delay, None

    def status(self):
        return EngineStatus(True, "1", "")

    def render(self, nef, np3, output, width=None, lighting=True, **_):
        self.calls.append((Path(nef).name, np3, width))
        self.lighting = lighting
        if self.gate:
            self.gate.wait(10)
        time.sleep(self.delay)
        if Path(nef).read_bytes() == b"bad":
            raise EngineError("坏文件")
        tifffile.imwrite(output, np.full((20, 30, 3), 40000 if np3 else 20000, np.uint16), photometric="rgb")
        return Path(output)


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)

    def photos(self, count, folder="照片"):
        (self.dir / folder).mkdir(exist_ok=True)
        paths = [self.dir / folder / f"_DSC{i}.NEF" for i in range(count)]
        for path in paths:
            path.write_bytes(b"raw")
        return paths

    def nef(self):
        """A small image with the tags a NEF has."""
        path = self.dir / "a.NEF"
        exif = Image.Exif()
        exif[271], exif[272], exif[274], exif[306] = "NIKON CORPORATION", "NIKON Z 7", 6, "2026:04:28 19:50:51"
        exif[0x8769] = {33434: 1 / 160, 33437: 4.0, 34855: 200, 37500: b"maker", 36867: "2026:04:28 19:50:51"}
        exif[0x8825] = {0: b"\2\3\0\0", 1: "N", 2: (35.0, 30.0, 0.0)}
        Image.new("RGB", (8, 8)).save(path, "JPEG", exif=exif.tobytes())
        return path


class DevelopTests(Base):
    def test_strength_mixes_base_and_effect(self):
        base, effect = np.full((600, 2, 3), 1000, np.uint16), np.full((600, 2, 3), 2000, np.uint16)
        self.assertTrue((blend(base, effect, 0.25) == 1250).all())
        self.assertIs(blend(base, effect, 1), effect)
        self.assertIs(blend(base, effect, 0), base)

    def test_full_strength_renders_once_and_partial_twice(self):
        engine, nef = FakeEngine(), self.photos(1)[0]
        self.assertEqual(develop(engine, nef, b"f", 1)[0, 0, 0], 40000)
        self.assertEqual(len(engine.calls), 1)
        self.assertEqual(develop(engine, nef, b"f", 0.5)[0, 0, 0], 30000)
        self.assertEqual(len(engine.calls), 3)

    def check_file(self, path):
        with Image.open(path) as image:
            self.assertIn("sRGB".encode("utf-16-be"), image.info["icc_profile"])
            exif = image.getexif()
            self.assertEqual((exif[272], exif.get(274, 1)), ("NIKON Z 7", 1))
            detail = exif.get_ifd(0x8769)
            self.assertEqual((float(detail[33437]), detail[34855], detail[40961]), (4.0, 200, 1))
            self.assertNotIn(37500, detail)
            self.assertEqual(exif.get_ifd(0x8825)[1], "N")

    def test_jpeg_keeps_shooting_data_and_colour_profile(self):
        path = self.dir / "x.jpg"
        save_jpeg(path, np.full((9, 9, 3), 32896, np.uint16), photo_exif(self.nef()))
        self.check_file(path)
        self.assertEqual(Image.open(path).getpixel((1, 1)), (128, 128, 128))

    def test_tiff_keeps_16_bits_shooting_data_and_colour_profile(self):
        path, pixels = self.dir / "x.tif", np.arange(243, dtype=np.uint16).reshape(9, 9, 3)
        save_tiff(path, pixels, photo_exif(self.nef()))
        np.testing.assert_array_equal(tifffile.imread(path), pixels)
        with tifffile.TiffFile(path) as file:
            tags = file.pages[0].tags
            self.assertEqual((tags[272].value, tags[34665].value["ISOSpeedRatings"]), ("NIKON Z 7", 200))
            self.assertIn("sRGB".encode("utf-16-be"), tags[34675].value)

    def test_unreadable_metadata_does_not_stop_the_export(self):
        photo = self.photos(1)[0]
        save_jpeg(self.dir / "x.jpg", np.zeros((4, 4, 3), np.uint16), photo_exif(photo))
        save_tiff(self.dir / "x.tif", np.zeros((4, 4, 3), np.uint16), photo_exif(photo))


class LibraryTests(Base):
    def test_lists_flexible_filters_only_and_imports_without_replacing(self):
        (self.dir / "1-官方" / "人像").mkdir(parents=True)
        (self.dir / "1-官方" / "人像" / "Soft.NP3").write_bytes(synthetic_flexible_np3())
        (self.dir / "1-官方" / "old.NCP").write_bytes(b"NCP\0junk")
        library = FilterLibrary(self.dir)
        [item] = library.entries()
        self.assertEqual((item.name, item.category, item.group), ("Soft", "1-官方", "人像"))
        self.assertEqual(library.unusable_count(), 1)
        self.assertEqual(library.add("again.NP3", synthetic_flexible_np3()).id, item.id)
        first, second = (library.add("../../我的/滤:镜.NP3", synthetic_flexible_np3(name)) for name in ("ONE", "TWO"))
        self.assertEqual((first.name, second.name), ("滤_镜", "滤_镜-2"))
        self.assertEqual(first.path.parent, self.dir / "0-我导入的")
        self.assertEqual(library.read(second.id), synthetic_flexible_np3("TWO"))
        with self.assertRaisesRegex(ValueError, "Flexible Color"):
            library.add("x.NP3", b"junk")
        with self.assertRaisesRegex(ValueError, "no longer"):
            library.read("nope")


class PreviewTests(Base):
    def test_cached_until_the_photo_changes(self):
        engine, photo = FakeEngine(), self.photos(1)[0]
        cache = PreviewCache(self.dir / "cache", engine, EngineSlots())
        first = cache.image(photo, b"f", 1600)
        self.assertEqual(cache.image(photo, b"f", 1600), first)
        self.assertEqual(cache.cached(photo, b"f", 1600), first)
        self.assertIsNone(cache.cached(photo, None, 1600))
        self.assertEqual(engine.calls, [("_DSC0.NEF", b"f", 1600)])
        photo.write_bytes(b"raw edited")
        self.assertNotEqual(cache.image(photo, b"f", 1600), first)

    def test_with_and_without_d_lighting_are_kept_apart(self):
        [photo] = self.photos(1)
        cache = PreviewCache(self.dir / "cache", FakeEngine(), EngineSlots())
        lit = cache.image(photo, None, 100)
        cache.lighting = False
        self.assertIsNone(cache.cached(photo, None, 100))
        self.assertNotEqual(cache.image(photo, None, 100), lit)
        self.assertFalse(cache.engine.lighting)
        cache.lighting = True
        self.assertEqual(cache.cached(photo, None, 100), lit)

    def test_same_image_asked_twice_at_once_renders_once(self):
        engine, photo = FakeEngine(delay=0.1), self.photos(1)[0]
        cache = PreviewCache(self.dir / "cache", engine, EngineSlots())
        threads = [threading.Thread(target=cache.image, args=(photo, None, 320)) for _ in range(5)]
        [t.start() for t in threads], [t.join() for t in threads]
        self.assertEqual(len(engine.calls), 1)

    def test_old_files_go_when_the_cache_is_full(self):
        cache = PreviewCache(self.dir / "cache", FakeEngine(), EngineSlots(), limit=1)
        for photo in self.photos(3):
            last = cache.image(photo, None, 320)
        self.assertEqual(list((self.dir / "cache").iterdir()), [last])

    def test_a_large_cache_is_not_counted_again_for_every_picture(self):
        cache = PreviewCache(self.dir / "cache", FakeEngine(), EngineSlots())
        photos = self.photos(3)
        cache.image(photos[0], None, 320)
        with mock.patch.object(cache, "_trim") as trim:
            for photo in photos[1:]:
                cache.image(photo, None, 320)
        trim.assert_not_called()
        self.assertEqual(cache._size, sum(p.stat().st_size for p in (self.dir / "cache").iterdir()))
        self.assertEqual(cache._busy, {})

    def test_interactive_work_jumps_the_line(self):
        slots, order, held = EngineSlots(1), [], threading.Event()

        def job(name, priority, wait=None):
            with slots.use(priority):
                order.append(name)
                if wait:
                    wait.wait(5)

        threads = [threading.Thread(target=job, args=("first", 5, held))]
        for name, priority in (("batch", 5), ("preview", 0)):
            threads.append(threading.Thread(target=job, args=(name, priority)))
        for thread in threads:
            thread.start()
            time.sleep(0.05)
        held.set()
        [t.join() for t in threads]
        self.assertEqual(order, ["first", "preview", "batch"])


class QueueTests(Base):
    def queue(self, engine=None):
        queue = ExportQueue(self.dir / "queue.sqlite3", engine or FakeEngine(), EngineSlots())
        self.addCleanup(queue.close)
        return queue

    def wait(self, queue, check=lambda s: not (s["counts"]["pending"] or s["counts"]["running"])):
        for _ in range(500):
            status = queue.status()
            if check(status):
                return status
            time.sleep(0.02)
        self.fail(f"timed out: {status}")

    def names(self):
        return sorted(p.name for p in (self.dir / "out").iterdir())

    def test_exports_every_photo_without_replacing_files(self):
        queue, out = self.queue(), self.dir / "out"
        out.mkdir()
        (out / "_DSC0_柔 光_80.jpg").write_bytes(b"mine")
        queue.add(self.photos(2) + self.photos(1, "另一组"), "柔 光", b"f", ExportOptions(out, strength=0.8))
        self.assertEqual(self.wait(queue)["counts"]["done"], 3)
        self.assertEqual(self.names(), ["_DSC0_柔 光_80-2.jpg", "_DSC0_柔 光_80-3.jpg", "_DSC0_柔 光_80.jpg", "_DSC1_柔 光_80.jpg"])
        self.assertEqual((out / "_DSC0_柔 光_80.jpg").read_bytes(), b"mine")
        self.assertEqual(Image.open(out / "_DSC1_柔 光_80.jpg").getpixel((0, 0)), (140, 140, 140))

    def test_d_lighting_is_kept_with_the_job_and_old_databases_are_updated(self):
        database = self.dir / "old.sqlite3"
        with sqlite3.connect(database) as db:
            db.execute("CREATE TABLE jobs (id INTEGER PRIMARY KEY, created REAL NOT NULL, filter_name TEXT NOT NULL, np3 BLOB, "
                       "strength REAL NOT NULL, format TEXT NOT NULL, quality INTEGER NOT NULL, edge INTEGER, folder TEXT NOT NULL)")
        engine = FakeEngine()
        for lighting in (True, False):
            queue = ExportQueue(database, engine, EngineSlots())
            self.addCleanup(queue.close)
            queue.add(self.photos(1), "f", None, ExportOptions(self.dir / "out", lighting=lighting))
            self.wait(queue)
            self.assertEqual(engine.lighting, lighting)

    def test_one_bad_photo_does_not_stop_the_rest_and_can_be_retried(self):
        queue, photos = self.queue(), self.photos(3)
        photos[1].write_bytes(b"bad")
        queue.add(photos, "f", b"f", ExportOptions(self.dir / "out", format="tiff"))
        status = self.wait(queue)
        self.assertEqual((status["counts"]["done"], status["counts"]["failed"]), (2, 1))
        self.assertEqual(status["failures"], [{"photo": "_DSC1.NEF", "error": "坏文件"}])
        photos[1].write_bytes(b"raw")
        queue.retry()
        self.assertEqual(self.wait(queue)["counts"]["done"], 3)
        self.assertEqual(self.names(), ["_DSC0_f.tif", "_DSC1_f.tif", "_DSC2_f.tif"])

    def test_pause_resume_and_cancel(self):
        engine = FakeEngine()
        engine.gate = threading.Event()
        queue = self.queue(engine)
        queue.add(self.photos(6), "f", None, ExportOptions(self.dir / "out"))
        self.wait(queue, lambda s: s["counts"]["running"] == 3)
        queue.pause()
        engine.gate.set()
        self.assertEqual(self.wait(queue, lambda s: not s["counts"]["running"])["counts"]["pending"], 3)
        time.sleep(0.1)
        self.assertEqual(queue.status()["counts"]["done"], 3)
        queue.cancel()
        self.assertEqual(self.wait(queue)["counts"]["cancelled"], 3)
        queue.add(self.photos(1), "g", None, ExportOptions(self.dir / "out"))
        self.assertEqual(self.wait(queue)["counts"]["done"], 1)

    def test_the_mac_stays_awake_only_while_exporting(self):
        engine = FakeEngine()
        engine.gate = threading.Event()
        queue = self.queue(engine)
        queue.add(self.photos(4), "f", None, ExportOptions(self.dir / "out"))
        self.wait(queue, lambda s: s["counts"]["running"] == 3)
        awake = queue._awake
        self.assertIsNone(awake.poll())
        engine.gate.set()
        self.wait(queue)
        queue.close()
        self.assertIsNotNone(awake.poll())
        self.assertIsNone(queue._awake)

    def test_low_disk_space_pauses_instead_of_failing(self):
        queue = self.queue()
        with mock.patch.object(export_queue.shutil, "disk_usage", return_value=mock.Mock(free=0)):
            queue.add(self.photos(1), "f", None, ExportOptions(self.dir / "out"))
            status = self.wait(queue, lambda s: s["paused"])
        self.assertIn("disk space", status["notice"])
        queue.resume()
        self.assertEqual(self.wait(queue)["counts"]["done"], 1)

    def test_killed_program_continues_without_gaps_or_duplicates(self):
        photos = self.photos(20)
        script = (
            "import sys; sys.path[:0]=sys.argv[1:3]\n"
            "import time; from pathlib import Path; from test_studio import *\n"
            "d=Path(sys.argv[3]); q=ExportQueue(d/'queue.sqlite3',FakeEngine(0.03),EngineSlots())\n"
            "q.add(sorted((d/'照片').iterdir()),'f',b'f',ExportOptions(d/'out')); time.sleep(30)\n"
        )
        here = Path(__file__).parent
        process = subprocess.Popen([sys.executable, "-c", script, str(here), str(here.parent / "src"), str(self.dir)])
        for _ in range(1000):
            if (self.dir / "out").is_dir() and len(list((self.dir / "out").glob("*.jpg"))) >= 5:
                break
            time.sleep(0.01)
        process.kill()
        process.wait()
        queue = self.queue()
        status = queue.status()
        self.assertTrue(status["paused"])
        self.assertGreater(status["counts"]["pending"], 0)
        queue.resume()
        self.assertEqual(self.wait(queue)["counts"]["done"], 20)
        self.assertEqual(self.names(), sorted(f"{p.stem}_f.jpg" for p in photos))

    def test_file_written_but_not_recorded_is_recognised(self):
        queue = self.queue()
        queue.add(self.photos(1), "f", None, ExportOptions(self.dir / "out"))
        self.wait(queue)
        with queue._db() as db:
            db.execute("UPDATE items SET status='running'")
        self.assertEqual(self.queue().status()["counts"]["done"], 1)
        os.utime(self.dir / "out" / "_DSC0_f.jpg", (1, 1))  # now somebody else's file
        with queue._db() as db:
            db.execute("UPDATE items SET status='running'")
        self.assertEqual(self.queue().status()["counts"]["pending"], 1)

    def test_refuses_photo_library_and_relative_folders(self):
        for bad in (self.dir / "Lightroom Library.lrlibrary" / "x", Path("x")):
            with self.assertRaises(ValueError):
                check_folder(bad)


if __name__ == "__main__":
    unittest.main()
