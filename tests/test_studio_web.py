import http.client
import json
import os
import socket
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock
from urllib.parse import quote

import numpy as np

from test_core import synthetic_flexible_np3
from test_nikon_engine import lit_nef
from test_presets import xmp
from test_studio import FakeEngine
from z7colorlab.looks import SIZE, table_name
from z7colorlab.studio import Studio, claim, clear_leftovers, make_server, open_window


class WebTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        (self.dir / "lib" / "1-官方").mkdir(parents=True)
        (self.dir / "lib" / "1-官方" / "Soft.NP3").write_bytes(synthetic_flexible_np3())
        (self.dir / "照片" / "子").mkdir(parents=True)
        for name in ("a.NEF", "子/b.nef", "c.jpg", "._a.NEF"):
            (self.dir / "照片" / name).write_bytes(b"raw")
        # The fake engine cannot develop a real chart, so use the path for unsuitable photos.
        sample = mock.patch("z7colorlab.studio.SAMPLE", self.dir / "none.NEF")
        sample.start()
        self.addCleanup(sample.stop)
        self.studio = Studio(self.dir / "lib", self.dir / "support", self.dir / "cache", FakeEngine(), chooser=lambda _: None)
        self.addCleanup(self.studio.queue.close)
        self.server = make_server(self.studio)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.port = self.server.server_address[1]

    def ask(self, path, body=None, headers=None):
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=60)
        data = body if isinstance(body, (bytes, type(None))) else json.dumps(body)
        cookie = {"Host": self.server.host, "Cookie": f"z7colorlab={self.server.key}"}
        connection.request("GET" if body is None else "POST", path, data, cookie | (headers or {}))
        response = connection.getresponse()
        content = response.read()
        connection.close()
        return response.status, json.loads(content) if "json" in response.headers["Content-Type"] else content

    def test_open_preview_and_export(self):
        status, listing = self.ask("/api/folder", {"path": str(self.dir / "照片")})
        self.assertEqual([p["name"] for p in listing["photos"]], ["a.NEF", "b.nef"])
        photo = listing["photos"][0]["id"]
        [recipe] = self.ask("/api/state")[1]["filters"]
        url = self.ask("/api/preview", {"photo": photo, "filter": recipe["id"]})[1]["url"]
        self.assertEqual(self.ask(url)[1][:2], b"\xff\xd8")
        for _ in range(200):
            ready = self.ask("/api/focus", {"photo": photo, "filters": [recipe["id"]]})[1]["ready"]
            if ready:
                break
            time.sleep(0.02)
        self.assertIn(recipe["id"], ready)
        self.assertEqual(self.ask(f"/tile/{photo}/{recipe['id']}")[1][:2], b"\xff\xd8")
        order = {"photos": [photo], "filter": recipe["id"], "strength": 1, "format": "jpeg", "quality": 95, "folder": str(self.dir / "out")}
        self.assertEqual(self.ask("/api/export", order)[0], 200)
        self.studio.queue.close()
        self.assertEqual([p.name for p in (self.dir / "out").iterdir()], ["a_Soft.jpg"])

    def bring(self, name, data):
        status, answer = self.ask("/api/import", data, {"X-File-Name": quote(name)})
        return status, answer["filters"][0] if answer.get("filters") else answer

    def test_looks_and_similar_filters(self):
        _, item = self.bring("新.NP3", synthetic_flexible_np3("NEW"))
        [soft] = [f for f in self.ask("/api/state")[1]["filters"] if not f["own"]]
        self.assertEqual(self.ask("/api/traits")[1], {"traits": {}})
        self.assertEqual(self.ask("/api/similar", {"filter": soft["id"]})[0], 400)
        grid = np.stack(np.meshgrid(*[np.linspace(0, 1, SIZE)] * 3, indexing="ij"), -1).reshape(-1, 3)
        for given, change in ((item, grid.mean(1, keepdims=True) - grid), (soft, 0 * grid)):
            np.save(self.studio.looks.folder / table_name(self.studio.library.read(given["id"])), change.astype(np.float16))
        traits = self.ask("/api/traits")[1]["traits"]
        self.assertIn("mono", traits[item["id"]])
        self.assertNotIn("mono", traits[soft["id"]])
        self.assertEqual(self.ask("/api/similar", {"filter": soft["id"]})[1], {"filters": [soft["id"], item["id"]]})

    def test_import(self):
        status, item = self.bring("新.NP3", synthetic_flexible_np3())
        self.assertEqual((status, item["name"], item["known"], item["own"]), (200, "Soft", True, False))
        status, item = self.bring("新.NP3", synthetic_flexible_np3("NEW"))
        self.assertEqual((status, item["name"], item["category"], item["known"], item["own"]), (200, "新", "0-我导入的", False, True))
        self.assertEqual(self.bring("x.NP3", b"junk")[0], 400)

    def test_import_presets(self):
        self.assertEqual(self.bring("x.xmp", b"junk"), (400, {"error": "This is not a Lightroom preset"}))
        self.assertTrue(self.bring("冷调.xmp", xmp('crs:Contrast2012="20"'))[1]["presets"]["busy"])
        for _ in range(4000):
            status = self.ask("/api/presets")[1]
            if not status["busy"]:
                break
            time.sleep(0.05)
        self.assertEqual(status["done"][0]["filter"]["category"], "0-我导入的")

    def test_rename_save_back_up_and_restore(self):
        _, item = self.bring("新.NP3", synthetic_flexible_np3("NEW"))
        self.ask("/api/favorite", {"filter": item["id"], "on": True})
        status, answer = self.ask("/api/rename", {"filter": item["id"], "name": "雨夜"})
        renamed = answer["filter"]
        self.assertEqual((status, renamed["name"], answer["favorites"]), (200, "雨夜", [renamed["id"]]))
        folder = self.dir / "保存"
        self.assertEqual(self.ask("/api/save", {"kind": "profile", "filter": renamed["id"], "folder": str(folder)})[0], 400)
        np.save(self.studio.looks.folder / table_name(self.studio.library.read(renamed["id"])), np.zeros((SIZE**3, 3), np.float16))
        for kind, name in (("np3", "雨夜.NP3"), ("xmp", "雨夜 (sliders).xmp"), ("np3", "雨夜-2.NP3"), ("profile", "雨夜.xmp")):
            saved = self.ask("/api/save", {"kind": kind, "filter": renamed["id"], "folder": str(folder)})[1]["name"]
            self.assertTrue((folder / saved).is_file())
            self.assertEqual(saved, name)
        self.assertEqual(len(list(folder.iterdir())), 4)
        self.assertIn(b'crs:PresetType="Look"', (folder / saved).read_bytes())
        backup = folder / self.ask("/api/save", {"kind": "backup", "folder": str(folder)})[1]["name"]
        with mock.patch("z7colorlab.library._move_to_trash", Path.unlink):
            self.assertEqual(self.ask("/api/remove", {"filter": renamed["id"]}), (200, {"favorites": []}))
        self.assertEqual(self.ask("/api/state")[1]["favorites"], [])
        status, answer = self.ask("/api/import", backup.read_bytes(), {"X-File-Name": "b.zip"})
        self.assertEqual(([f["name"] for f in answer["filters"]], answer["favorites"]), (["雨夜"], [renamed["id"]]))
        [soft] = [f for f in self.ask("/api/state")[1]["filters"] if not f["own"]]
        for path, body in (("/api/remove", {"filter": soft["id"]}), ("/api/rename", {"filter": soft["id"], "name": "x"}), ("/api/save", {"kind": "np3", "filter": soft["id"], "folder": "relative"}), ("/api/save", {"kind": "odd", "folder": str(folder)})):
            self.assertEqual(self.ask(path, body)[0], 400)

    def test_other_sites_and_paths_are_refused(self):
        self.assertEqual(self.ask("/api/state", headers={"Host": "evil.example"})[0], 403)
        self.assertEqual(self.ask("/api/state", headers={"Host": f"127.0.0.1:{self.port}"})[0], 403)
        self.assertEqual(self.ask("/api/queue", {"action": "pause"}, {"Origin": "https://evil.example"})[0], 403)
        for path in ("/image/..%2f..%2fsupport%2fsettings.json", "/../studio.py", "/thumb/nope", "/image/x.jpg"):
            self.assertIn(self.ask(path)[0], (400, 404))

    def test_d_lighting(self):
        self.assertTrue(self.ask("/api/state")[1]["lighting"])
        self.assertEqual(self.ask("/api/lighting", {"on": False}), (200, {"lighting": False}))
        self.assertFalse(self.studio.previews.lighting)
        self.assertFalse(json.loads((self.studio.support / "settings.json").read_text("utf-8"))["lighting"])
        photos = self.dir / "lit"
        photos.mkdir()
        (photos / "1.NEF").write_bytes(lit_nef(65535))
        (photos / "2.NEF").write_bytes(lit_nef(0))
        listed = self.ask("/api/folder", {"path": str(photos)})[1]["photos"]
        self.assertEqual([self.ask("/api/focus", {"photo": item["id"], "filters": []})[1]["lighting"] for item in listed], [True, False])

    def test_language(self):
        self.studio.system_language = "zh"
        self.assertIn(b'lang="zh"', self.ask("/")[1])
        self.assertEqual(self.ask("/api/language", {"language": "en"})[1]["current"], "en")
        self.assertIn(b'lang="en"', self.ask("/")[1])
        self.assertEqual(self.ask("/api/language", {"language": "xx"})[0], 400)
        self.assertEqual(self.ask("/api/language", {"language": ""})[1]["current"], "zh")
        self.assertEqual(self.ask("/languages/zh.json")[1]["Resume"], "继续")
        self.assertEqual(self.ask("/languages/..%2f..%2fstudio.json")[0], 404)

    def test_the_key_is_required(self):
        for cookie in ("", "x=1", "z7colorlab=wrong"):
            self.assertEqual(self.ask("/api/state", headers={"Cookie": cookie})[0], 403)
            self.assertEqual(self.ask("/api/queue", {"action": "cancel"}, {"Cookie": cookie})[0], 403)
        for path, status in (("/?key=wrong", 403), (f"/api/state?key={self.server.key}", 403), (f"/?key={self.server.key}", 200)):
            connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
            connection.request("GET", path, headers={"Host": self.server.host})
            response = connection.getresponse()
            response.read()
            connection.close()
            self.assertEqual(response.status, status)
        self.assertIn("HttpOnly; SameSite=Strict", response.headers["Set-Cookie"])

    def test_the_key_stays_out_of_process_arguments(self):
        with mock.patch("z7colorlab.studio._open_app") as opened:
            for _ in range(2):
                open_window(self.dir, "http://127.0.0.1:1/?key=secret")
        self.assertNotIn("secret", opened.call_args.args[0])
        page = self.dir / "open.html"
        self.assertEqual(page.stat().st_mode & 0o777, 0o600)
        self.assertIn("?key=secret", page.read_text())

    def test_no_other_program_can_answer_on_ipv6(self):
        with socket.socket(socket.AF_INET6) as other:
            with self.assertRaises(OSError):
                other.bind(("::1", self.port))
        for cookie, status in ((f"z7colorlab={self.server.key}", 200), ("", 403)):
            connection = http.client.HTTPConnection("::1", self.port, timeout=10)
            connection.request("GET", "/api/state", headers={"Host": self.server.host, "Cookie": cookie})
            self.assertEqual(connection.getresponse().status, status)
            connection.close()
        with socket.socket(socket.AF_INET6) as other:
            other.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            other.bind(("::1", 0))
            other.listen()
            with self.assertRaises(OSError):
                make_server(self.studio, other.getsockname()[1])

    def test_waits_for_nx_studio_to_be_installed(self):
        self.ask("/api/folder", {"path": str(self.dir / "照片")})
        photo = next(iter(self.studio.photos))
        missing = mock.Mock(available=False, version="", detail="")
        with mock.patch.object(self.studio.engine, "status", return_value=missing):
            self.ask("/api/focus", {"photo": photo, "filters": []})
            time.sleep(0.1)
            self.assertIsNone(self.studio.looks_ready)
            self.assertEqual(self.studio._failed, set())
        self.ask("/api/focus", {"photo": photo, "filters": []})
        for _ in range(200):
            if self.studio.looks_ready is not None:
                break
            time.sleep(0.02)
        self.assertIsNotNone(self.studio.looks_ready)

    def test_tables_that_came_with_the_app_are_refined_only_in_a_pause(self):
        self.studio._wake.acquire()  # keeps the background threads out
        self.addCleanup(self.studio._wake.release)
        self.studio.open_folder(self.dir / "照片")
        self.studio._photo = next(iter(self.studio.photos.values()))
        self.studio._visible = [item.id for item in self.studio.library.entries()]
        self.studio.looks_ready = True
        with mock.patch.object(self.studio.looks, "available", return_value=False):
            self.assertEqual(self.studio._next_task()[0], self.studio._visible[0])
        with mock.patch.object(self.studio.looks, "available", return_value=True):
            self.studio._active = time.monotonic()
            self.assertIsNone(self.studio._next_task())
            self.studio._active -= 60
            self.assertEqual(self.studio._next_task()[0], self.studio._visible[0])

    def test_last_folder_is_remembered(self):
        self.ask("/api/folder", {"path": str(self.dir / "照片")})
        again = Studio(self.dir / "lib", self.dir / "support", self.dir / "cache", FakeEngine())
        self.addCleanup(again.queue.close)
        self.assertEqual(len(again.photos), 2)

    def test_favorites_are_remembered(self):
        [recipe] = self.ask("/api/state")[1]["filters"]
        for on, expected in ((True, [recipe["id"]]), (True, [recipe["id"]]), (False, [])):
            self.ask("/api/favorite", {"filter": recipe["id"], "on": on})
            self.assertEqual(self.ask("/api/state")[1]["favorites"], expected)

    def test_second_copy_finds_the_first(self):
        lock, _ = claim(self.dir)
        self.assertEqual((self.dir / "running").stat().st_mode & 0o777, 0o600)
        lock.write("http://127.0.0.1:1/")
        lock.flush()
        self.assertEqual(claim(self.dir), (None, "http://127.0.0.1:1/"))
        lock.close()
        again, _ = claim(self.dir)
        self.assertIsNotNone(again)
        again.close()

    def test_only_our_old_working_folders_are_removed(self):
        for name in ("z7colorlab-old", "z7colorlab-new", "other"):
            (self.dir / name).mkdir()
        for name in ("z7colorlab-old", "other"):
            os.utime(self.dir / name, (1, 1))
        clear_leftovers(self.dir)
        self.assertEqual([(self.dir / n).exists() for n in ("z7colorlab-old", "z7colorlab-new", "other")], [False, True, True])


if __name__ == "__main__":
    unittest.main()
