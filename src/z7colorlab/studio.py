"""Z7 Color Lab's local web app. Listens on this computer only (127.0.0.1 and ::1)."""
from __future__ import annotations

import errno
import fcntl
import hashlib
import hmac
import html
import io
import json
import os
import secrets
import shutil
import signal
import socket
import socketserver
import subprocess
import tempfile
import threading
import time
from http.cookies import CookieError, SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Optional
from urllib.parse import parse_qs, unquote, urlparse

from PIL import Image

from .export_queue import ExportOptions, ExportQueue, check_folder
from .library import FilterLibrary
from .looks import NEUTRAL, LookTables
from .nikon_engine import NikonEngine
from .previews import BACKGROUND, EngineSlots, PreviewCache
from .webapp import _open_app

SUPPORT = Path.home() / "Library" / "Application Support" / "Z7ColorLab"
CACHE = Path.home() / "Library" / "Caches" / "Z7ColorLab"
PROJECT = Path(__file__).resolve().parents[2]
SAMPLE = PROJECT / "samples" / "Z7-colorchecker.NEF"  # CC0; used for the colour chart if no other photo suits
WEB = Path(__file__).with_name("studio_web")
PREVIEW_EDGE, TILE_EDGE, MAX_PHOTOS = 2000, 320, 5000
SOON, IDLE = 2, 9  # between interactive work and exports; after everything else
UNTESTED = "5-"  # over a thousand generated filters, only measured when looked at
MAX_BODY = 4 * 1024**2
TYPES = {".html": "text/html; charset=utf-8", ".css": "text/css; charset=utf-8", ".js": "text/javascript; charset=utf-8", ".jpg": "image/jpeg"}


def choose_folder(prompt: str) -> Optional[Path]:
    script = f'activate\nPOSIX path of (choose folder with prompt "{prompt}")'
    result = subprocess.run(["osascript", "-e", script], capture_output=True, text=True)
    return Path(result.stdout.strip()) if result.returncode == 0 and result.stdout.strip() else None


class Studio:
    def __init__(self, library: Path, support: Path = SUPPORT, cache: Path = CACHE, engine: Optional[NikonEngine] = None, chooser=choose_folder):
        self.support, self.chooser = support, chooser
        support.mkdir(parents=True, exist_ok=True)
        self.engine = engine or NikonEngine()
        slots = EngineSlots()
        self.library = FilterLibrary(library)
        self.previews = PreviewCache(cache, self.engine, slots)
        self.queue = ExportQueue(support / "exports.sqlite3", self.engine, slots)
        self.lock = threading.Lock()
        self.photos: dict[str, Path] = {}
        self.folder: Optional[Path] = None
        self.looks = LookTables(support / "looks", self.engine, slots)
        self.looks_ready: Optional[bool] = None  # None until tried; False if no photo suits the chart
        self._wake = threading.Condition()
        self._photo: Optional[Path] = None
        self._visible: list[str] = []
        self._neutrals: list[Path] = []
        self._working: set = set()
        self._failed: set = set()
        self._idle: set = set()
        self._active = 0.0  # when the user last asked for a picture
        self._small: dict[Path, Image.Image] = {}
        for _ in range(2):
            threading.Thread(target=self._prepare_ahead, daemon=True).start()
        self.settings = self._load_settings()
        if self.settings.get("folder"):
            try:
                self.open_folder(Path(self.settings["folder"]))
            except (OSError, ValueError):
                pass

    def _load_settings(self) -> dict:
        try:
            data = json.loads((self.support / "settings.json").read_text("utf-8"))
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    def _remember(self, **values) -> None:
        with self.lock:
            self.settings.update(values)
            temporary = self.support / "settings.tmp"
            temporary.write_text(json.dumps(self.settings, ensure_ascii=False), "utf-8")
            temporary.replace(self.support / "settings.json")

    def open_folder(self, folder: Path) -> dict:
        folder = Path(folder).expanduser()
        if not folder.is_dir():
            raise ValueError("找不到这个文件夹")
        found = []
        for root, folders, files in os.walk(folder):
            folders[:] = sorted(name for name in folders if not name.startswith("."))
            found += [Path(root) / name for name in sorted(files) if name.lower().endswith(".nef") and not name.startswith(".")]
            if len(found) >= MAX_PHOTOS:
                break
        if not found:
            raise ValueError("这个文件夹里没有 NEF 照片")
        with self.lock:
            self.folder = folder
            self.photos = {hashlib.sha1(str(path).encode()).hexdigest()[:12]: path for path in found[:MAX_PHOTOS]}
        self._remember(folder=str(folder))
        return self.photo_list()

    def photo_list(self) -> dict:
        with self.lock:
            return {"folder": str(self.folder or ""), "photos": [{"id": key, "name": path.name} for key, path in self.photos.items()]}

    def photo(self, photo_id: str) -> Path:
        with self.lock:
            if photo_id not in self.photos:
                raise ValueError("照片列表已更新，请重新选择照片")
            return self.photos[photo_id]

    def _recipe(self, filter_id: Optional[str]) -> Optional[bytes]:
        return self.library.read(filter_id) if filter_id else None

    def state(self) -> dict:
        engine = self.engine.status()
        return self.photo_list() | {
            "engine": {"available": engine.available, "detail": engine.detail},
            "filters": [item.public() for item in self.library.entries()],
            "unusable": self.library.unusable_count(),
            "favorites": self.settings.get("favorites", []),
            "export": self.settings.get("export", {}),
            "queue": self.queue.status(),
        }

    def preview(self, body: dict) -> dict:
        self._active = time.monotonic()
        path = self.previews.image(self.photo(body["photo"]), self._recipe(body.get("filter")), PREVIEW_EDGE)
        return {"url": f"/image/{path.name}"}

    def focus(self, body: dict) -> dict:
        """What the user is looking at, so that comes first. Reports what can be shown at once."""
        photo = self.photo(body["photo"])
        visible = [str(item) for item in body["filters"][:80]]
        with self.lock:
            paths = list(self.photos.values())
        at = paths.index(photo)
        with self._wake:
            self._photo, self._visible = photo, visible
            self._neutrals = [photo, *paths[at + 1 : at + 3], *paths[max(0, at - 1) : at]]
            self._wake.notify_all()
        if self.looks_ready is False:
            ready = [i for i in visible if self.previews.cached(photo, self._recipe(i), TILE_EDGE)]
        elif self.looks_ready and self.previews.cached(photo, NEUTRAL, PREVIEW_EDGE):
            ready = [i for i in visible if self.looks.has(self._recipe(i))]
        else:
            ready = []
        return {"ready": ready}

    def look(self, photo_id: str, filter_id: str, edge: int) -> bytes:
        """An instant rendering from the filter's colour table."""
        photo, recipe = self.photo(photo_id), self._recipe(filter_id)
        if self.looks_ready is False:
            return self.previews.image(photo, recipe, edge).read_bytes()
        source = self.previews.cached(photo, NEUTRAL, PREVIEW_EDGE)
        if not source or not self.looks.has(recipe):
            raise ValueError("还没有准备好")
        image = self._small.get(source) if edge == TILE_EDGE else None
        if image is None:
            with Image.open(source) as opened:
                image = opened.convert("RGB")
            if edge == TILE_EDGE:
                image.thumbnail((edge, edge), Image.Resampling.BOX)
                if len(self._small) > 50:
                    self._small.clear()
                self._small[source] = image
        output = io.BytesIO()
        self.looks.apply(image, recipe).save(output, "JPEG", quality=88)
        return output.getvalue()

    def _next_task(self):
        """The most useful thing to prepare now, as (key, work)."""
        def candidates():
            photo = self._photo
            if photo is None:
                return
            if self.looks_ready is None:
                yield "chart", self._prepare_looks
                return
            if self.looks_ready is False:
                for item in self._visible:
                    if not self.previews.cached(photo, self._recipe(item), TILE_EDGE):
                        yield (photo, item), lambda item=item: self.previews.image(photo, self._recipe(item), TILE_EDGE, BACKGROUND)
                return
            for index, path in enumerate(self._neutrals):
                if index == 1:
                    yield from tables(self._visible, SOON)
                if not self.previews.cached(path, NEUTRAL, PREVIEW_EDGE):
                    yield path, lambda path=path: self.previews.image(path, NEUTRAL, PREVIEW_EDGE, SOON)
            yield from tables(self._visible, SOON)
            # Leave one engine free while somebody is choosing, so their picture does not queue.
            if self._idle & self._working and time.monotonic() - self._active < 20:
                return
            for item, work in tables([f.id for f in self.library.entries() if not f.category.startswith(UNTESTED)], IDLE):
                if item not in self._working and item not in self._failed:
                    self._idle = {item, *(self._idle & self._working)}
                yield item, work

        def tables(items, priority):
            for item in items:
                recipe = self._recipe(item)
                if not self.looks.has(recipe):
                    yield item, lambda recipe=recipe: self.looks.build(recipe, priority)

        return next(((key, work) for key, work in candidates() if key not in self._working and key not in self._failed), None)

    def _prepare_looks(self) -> None:
        with self.lock:
            donors = list(self.photos.values())
        # In-camera settings affect the result, so the user's own photos suit best.
        for donor in [*donors[:5], SAMPLE]:
            try:
                self.looks.prepare(donor)
                self.looks_ready = True
                return
            except Exception:  # not a full-size Z7 file, or unreadable; try another
                continue
        self.looks_ready = False

    def _prepare_ahead(self) -> None:
        while True:
            with self._wake:
                while True:
                    try:
                        task = self._next_task()
                    except (OSError, ValueError):  # a filter or photo went away meanwhile
                        task = None
                    if task:
                        break
                    self._wake.wait(5)
                key, work = task
                self._working.add(key)
            try:
                work()
            except Exception:  # do not retry a broken file forever
                self._failed.add(key)
            finally:
                with self._wake:
                    self._working.discard(key)
                    self._wake.notify_all()

    def export(self, body: dict) -> dict:
        photos = [self.photo(photo_id) for photo_id in body["photos"]]
        folder = check_folder(Path(str(body.get("folder") or "")))
        filter_id = body.get("filter")
        name = self.library.get(filter_id).name if filter_id else "原样"
        options = ExportOptions(
            folder, str(body["format"]), int(body["quality"]), int(body["edge"]) if body.get("edge") else None, float(body["strength"])
        )
        self.queue.add(photos, name, self._recipe(filter_id), options)
        self._remember(export={"folder": str(folder), "format": options.format, "quality": options.quality, "edge": options.edge})
        return self.queue.status()

    def favorite(self, body: dict) -> dict:
        item = self.library.get(body["filter"]).id
        kept = [other for other in self.settings.get("favorites", []) if other != item]
        self._remember(favorites=kept + [item] if body["on"] else kept)
        return {"favorites": self.settings["favorites"]}

    def control(self, action: str) -> dict:
        actions = {"pause": self.queue.pause, "resume": self.queue.resume, "cancel": self.queue.cancel, "retry": self.queue.retry}
        if action not in actions:
            raise ValueError("未知操作")
        actions[action]()
        return self.queue.status()

    def pick(self, kind: str) -> dict:
        folder = self.chooser("选择照片文件夹" if kind == "photos" else "选择导出到哪里")
        if folder is None:
            return {"cancelled": True}
        return self.open_folder(folder) if kind == "photos" else {"folder": str(check_folder(folder))}

    def reveal(self) -> dict:
        folder = self.queue.status()["folder"]
        if not folder or not Path(folder).is_dir():
            raise ValueError("还没有导出过照片")
        subprocess.Popen(["/usr/bin/open", folder])
        return {}


class _IPv6Side(socketserver.TCPServer):
    address_family = socket.AF_INET6
    allow_reuse_address = True


class LocalServer(ThreadingHTTPServer):
    """Answers on the same port of 127.0.0.1 and ::1.

    Browsers may look for a .localhost name on either, so another program must not be able to
    wait on one of them for the key.
    """

    daemon_threads = True

    def __init__(self, port: int, handler) -> None:
        self.ipv6 = None
        for attempt in range(20):
            super().__init__(("127.0.0.1", port), handler)
            try:
                self.ipv6 = _IPv6Side(("::1", self.server_address[1]), handler)
                self.ipv6.process_request = self.process_request
                return
            except OSError as error:
                if error.errno in (errno.EAFNOSUPPORT, errno.EADDRNOTAVAIL):
                    return  # without IPv6 nobody can listen there
                self.server_close()
                if port or error.errno != errno.EADDRINUSE or attempt == 19:
                    raise

    def serve_forever(self, poll_interval: float = 0.5) -> None:
        if self.ipv6:
            threading.Thread(target=self.ipv6.serve_forever, args=(poll_interval,), daemon=True).start()
        try:
            super().serve_forever(poll_interval)
        finally:
            if self.ipv6:
                self.ipv6.shutdown()

    def server_close(self) -> None:
        super().server_close()
        if self.ipv6:
            self.ipv6.server_close()


def make_server(studio: Studio, port: int = 0) -> ThreadingHTTPServer:
    """The server's ``key`` must come along once in the address; a cookie carries it from then on."""
    key = secrets.token_urlsafe(32)
    # Cookies ignore ports, so a name of its own keeps the key from other local servers.
    name = f"z7-{secrets.token_hex(8)}.localhost"

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *_args):
            pass

        def _send(self, data: bytes, kind: str, status: int = 200, cache: str = "no-store") -> None:
            self.send_response(status)
            for name, value in (
                ("Content-Type", kind), ("Content-Length", str(len(data))), ("Cache-Control", cache),
                ("X-Content-Type-Options", "nosniff"), ("Content-Security-Policy", "default-src 'self'; img-src 'self' data:"),
            ):
                self.send_header(name, value)
            self.end_headers()
            self.wfile.write(data)

        def _json(self, payload: dict, status: int = 200) -> None:
            self._send(json.dumps(payload, ensure_ascii=False).encode(), "application/json; charset=utf-8", status)

        def _trusted(self) -> bool:
            """Keep other web pages from driving this server through the browser."""
            host = self.server.host
            return self.headers.get("Host") == host and self.headers.get("Origin", f"http://{host}") == f"http://{host}"

        def _knows_key(self) -> bool:
            try:
                sent = SimpleCookie(self.headers.get("Cookie", "")).get("z7colorlab")
            except CookieError:
                return False
            return sent is not None and hmac.compare_digest(sent.value.encode(), key.encode())

        def _sign_in(self) -> bool:
            address = urlparse(self.path)
            sent = parse_qs(address.query).get("key", [""])[0]
            if self.command != "GET" or address.path != "/" or not hmac.compare_digest(sent.encode(), key.encode()):
                return False
            # A page rather than a redirect: browsers withhold a strict cookie from redirects that began elsewhere.
            page = b'<!doctype html><meta http-equiv="refresh" content="0;url=/"><title>Z7 Color Lab</title>'
            self.send_response(200)
            self.send_header("Set-Cookie", f"z7colorlab={key}; HttpOnly; SameSite=Strict; Path=/")
            self.send_header("Content-Type", TYPES[".html"])
            self.send_header("Content-Length", str(len(page)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("Referrer-Policy", "no-referrer")
            self.end_headers()
            self.wfile.write(page)
            return True

        def _answer(self, action) -> None:
            if self._trusted() and self._sign_in():
                return
            if not self._trusted() or not self._knows_key():
                self.close_connection = True
                self._json({"error": "请从 Z7 Color Lab 打开这个页面"}, 403)
                return
            self.server.last_seen = time.monotonic()
            try:
                action()
            except (BrokenPipeError, ConnectionResetError):
                self.close_connection = True
            except Exception as error:
                self._json({"error": str(error) if not isinstance(error, KeyError) else "请求不完整"}, 400)

        def do_GET(self):
            self._answer(self._get)

        def do_POST(self):
            self._answer(self._post)

        def _file(self, path: Path, cache: str = "no-store") -> None:
            if not path.is_file():
                self._json({"error": "没有这个文件"}, 404)
                return
            self._send(path.read_bytes(), TYPES[path.suffix], cache=cache)

        def _get(self) -> None:
            route = unquote(urlparse(self.path).path)
            name = route.rsplit("/", 1)[-1]
            if route == "/api/state":
                self._json(studio.state())
            elif route == "/api/queue":
                self._json(studio.queue.status())
            elif route == f"/thumb/{name}":
                self._file(studio.previews.thumbnail(studio.photo(name)), "max-age=3600")
            elif route == f"/large/{name}":
                self._file(studio.previews.thumbnail(studio.photo(name), PREVIEW_EDGE), "max-age=3600")
            elif route.startswith(("/tile/", "/quick/")) and route.count("/") == 3:
                _, kind, photo, recipe = route.split("/")
                self._send(studio.look(photo, recipe, TILE_EDGE if kind == "tile" else PREVIEW_EDGE), "image/jpeg", cache="max-age=600")
            elif route == f"/image/{name}" and name.endswith(".jpg"):
                self._file(studio.previews.folder / name, "max-age=31536000, immutable")
            elif route in ("/", "/studio.css", "/studio.js"):
                self._file(WEB / (name or "index.html"))
            else:
                self._json({"error": "没有这个页面"}, 404)

        def _post(self) -> None:
            length = int(self.headers.get("Content-Length") or 0)
            if length > MAX_BODY:
                self.close_connection = True
                raise ValueError("文件太大")
            data = self.rfile.read(length)
            if self.path == "/api/import":
                item = studio.library.add(unquote(self.headers.get("X-File-Name", "")), data)
                self._json(item.public())
                return
            body = json.loads(data or b"{}")
            routes = {
                "/api/folder": lambda: studio.open_folder(Path(body["path"])),
                "/api/pick": lambda: studio.pick(body["kind"]),
                "/api/preview": lambda: studio.preview(body),
                "/api/focus": lambda: studio.focus(body),
                "/api/favorite": lambda: studio.favorite(body),
                "/api/export": lambda: studio.export(body),
                "/api/queue": lambda: studio.control(body["action"]),
                "/api/reveal": studio.reveal,
            }
            if self.path in routes:
                self._json(routes[self.path]())
            else:
                self._json({"error": "未知接口"}, 404)

    server = LocalServer(port, Handler)
    server.last_seen = time.monotonic()
    server.key = key
    server.host = f"{name}:{server.server_address[1]}"
    return server


def _stop_when_closed(server: ThreadingHTTPServer, studio: Studio) -> None:
    """Quit a few minutes after the window is closed, once exports are finished."""
    while True:
        time.sleep(15)
        status = studio.queue.status()
        exporting = status["counts"]["running"] or (status["counts"]["pending"] and not status["paused"])
        if time.monotonic() - server.last_seen > 180 and not exporting:
            server.shutdown()
            return


def default_library() -> Path:
    in_project = PROJECT / "filters"
    return Path(os.environ.get("Z7COLORLAB_LIBRARY") or (in_project if in_project.is_dir() else SUPPORT / "filters"))


def clear_leftovers(folder: Path, older_than: float = 3600) -> None:
    """Remove our own working folders that a crash left behind."""
    for path in folder.glob("z7colorlab-*"):
        try:
            if path.is_dir() and not path.is_symlink() and time.time() - path.stat().st_mtime > older_than:
                shutil.rmtree(path)
        except OSError:
            pass


def claim(support: Path):
    """An open lock file if this is the only copy running, else the other copy's address."""
    support.mkdir(parents=True, exist_ok=True)
    lock = open(support / "running", "a+", opener=lambda path, flags: os.open(path, flags, 0o600))
    os.fchmod(lock.fileno(), 0o600)  # it holds the key
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return lock, ""
    except OSError:
        lock.seek(0)
        return None, lock.read().strip()


def open_window(support: Path, address: str) -> None:
    """Hand the browser a private file, because everyone on the computer can read process arguments."""
    page = support / "open.html"
    page.unlink(missing_ok=True)
    with open(page, "x", opener=lambda path, flags: os.open(path, flags, 0o600)) as stream:
        stream.write(f'<!doctype html><meta http-equiv="refresh" content="0;url={html.escape(address)}"><title>Z7 Color Lab</title>')
    _open_app(page.as_uri())


def main() -> int:
    support = Path(os.environ.get("Z7COLORLAB_SUPPORT") or SUPPORT)
    lock, address = claim(support)
    browser = not os.environ.get("Z7COLORLAB_NO_BROWSER")
    if lock is None:
        print("已经在运行")
        if address and browser:
            open_window(support, address)
        return 0
    clear_leftovers(Path(tempfile.gettempdir()))
    studio = Studio(default_library(), support)
    server = make_server(studio, int(os.environ.get("Z7COLORLAB_PORT") or 0))
    url = f"http://{server.host}/?key={server.key}"
    lock.truncate(0)
    lock.write(url)
    lock.flush()
    print(url if not browser else "Z7 Color Lab 已启动", flush=True)
    if browser:
        threading.Timer(0.3, open_window, args=(support, url)).start()
        threading.Thread(target=_stop_when_closed, args=(server, studio), daemon=True).start()
    # A program started in the background ignores Ctrl-C, so stop tidily on a normal kill too.
    signal.signal(signal.SIGTERM, lambda *_: threading.Thread(target=server.shutdown).start())
    try:
        server.serve_forever(poll_interval=0.25)
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        studio.queue.close()
        lock.close()
    return 0
