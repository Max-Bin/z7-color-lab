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

from test_core import synthetic_flexible_np3
from test_studio import FakeEngine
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
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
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

    def test_import(self):
        status, item = self.ask("/api/import", synthetic_flexible_np3(), {"X-File-Name": "%E6%96%B0.NP3"})
        self.assertEqual((status, item["name"], item["known"]), (200, "Soft", True))
        status, item = self.ask("/api/import", synthetic_flexible_np3("NEW"), {"X-File-Name": "%E6%96%B0.NP3"})
        self.assertEqual((status, item["name"], item["category"], item["known"]), (200, "新", "0-我导入的", False))
        self.assertEqual(self.ask("/api/import", b"junk", {"X-File-Name": "x.NP3"})[0], 400)

    def test_other_sites_and_paths_are_refused(self):
        self.assertEqual(self.ask("/api/state", headers={"Host": "evil.example"})[0], 403)
        self.assertEqual(self.ask("/api/state", headers={"Host": f"127.0.0.1:{self.port}"})[0], 403)
        self.assertEqual(self.ask("/api/queue", {"action": "pause"}, {"Origin": "https://evil.example"})[0], 403)
        for path in ("/image/..%2f..%2fsupport%2fsettings.json", "/../studio.py", "/thumb/nope", "/image/x.jpg"):
            self.assertIn(self.ask(path)[0], (400, 404))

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
