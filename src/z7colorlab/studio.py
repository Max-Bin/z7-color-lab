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
import sys
import tempfile
import threading
import time
import webbrowser
from http.cookies import CookieError, SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Optional
from urllib.parse import parse_qs, unquote, urlparse

from PIL import Image

from .acr import build_acr_xmp
from .align import EDGE
from .develop import develop
from .export_queue import ExportOptions, ExportQueue, check_folder
from .library import FilterLibrary
from .lightroom import SUFFIXES as PRESETS
from .lightroom import as_preset
from .looks import NEUTRAL, LookTables
from .match_desk import MatchDesk
from .nikon_engine import NikonEngine, lighting_mark, unique_path
from .picture_control import parse_picture_control
from .preset_desk import PresetDesk
from .previews import BACKGROUND, INTERACTIVE, EngineSlots, PreviewCache
from .profile import build_profile
from .traits import Traits

SUPPORT = Path.home() / "Library" / "Application Support" / "Z7ColorLab"
CACHE = Path.home() / "Library" / "Caches" / "Z7ColorLab"
PROJECT = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parents[2]))  # inside the packaged app, its data folder
SAMPLE = PROJECT / "samples" / "Z7-colorchecker.NEF"  # CC0; used for the colour chart if no other photo suits
EXAMPLE = "example"  # stands for the example photo that shows filters before any folder is open
WEB = Path(__file__).with_name("studio_web")
PREVIEW_EDGE, TILE_EDGE, MAX_PHOTOS = 2000, 320, 5000
SETTLED = 1.5  # seconds after a choice before the neighbouring photos are prepared
PAUSE = 20  # seconds without a choice before the engine is used for improvements
SOON, IDLE = 2, 9  # between interactive work and exports; after everything else
UNTESTED = "5-"  # over a thousand generated filters, only measured when looked at
MAX_BODY, MAX_IMPORT, MAX_PICTURE = 4 * 1024**2, 100 * 1024**2, 300 * 1024**2
MATCHING = 1  # after what is on screen, before thumbnails and exports
TYPES = {".html": "text/html; charset=utf-8", ".css": "text/css; charset=utf-8", ".js": "text/javascript; charset=utf-8", ".json": "application/json; charset=utf-8", ".jpg": "image/jpeg"}


class _SameText(dict):
    def __missing__(self, text):
        return text


def _languages() -> dict[str, dict[str, str]]:
    """English is written in the code; every other language is one file in studio_web/languages."""
    found = {"en": _SameText({"language name": "English"})}
    for path in sorted((WEB / "languages").glob("*.json")):
        found[path.stem] = _SameText(json.loads(path.read_text("utf-8")))
    return found


LANGUAGES = _languages()


def system_language() -> str:
    """The first language in the user's macOS settings that the app speaks."""
    try:
        listed = subprocess.run(["/usr/bin/defaults", "read", "-g", "AppleLanguages"], capture_output=True, text=True, timeout=5, close_fds=False).stdout
    except (OSError, subprocess.SubprocessError):
        listed = ""
    codes = (item.strip(' ",\n').split("-")[0] for item in listed.strip("()\n ").split(","))
    return next((code for code in codes if code in LANGUAGES), "en")


def choose_folder(prompt: str) -> Optional[Path]:
    script = f'activate\nPOSIX path of (choose folder with prompt "{prompt}")'
    result = subprocess.run(["osascript", "-e", script], capture_output=True, text=True, close_fds=False)
    return Path(result.stdout.strip()) if result.returncode == 0 and result.stdout.strip() else None


class Studio:
    def __init__(self, library: Path, support: Path = SUPPORT, cache: Path = CACHE, engine: Optional[NikonEngine] = None, chooser=choose_folder, starter: Optional[Path] = None):
        self.support, self.chooser = support, chooser
        support.mkdir(parents=True, exist_ok=True)
        self.engine = engine or NikonEngine()
        slots = self.slots = EngineSlots()
        self.example = starter / "example.jpg" if starter and (starter / "example.jpg").is_file() else None
        self.library = FilterLibrary(library, support / "filters")
        self.previews = PreviewCache(cache, self.engine, slots)
        self.queue = ExportQueue(support / "exports.sqlite3", self.engine, slots)
        self.lock = threading.Lock()
        self.photos: dict[str, Path] = {}
        self.folder: Optional[Path] = None
        self.looks = LookTables(support / "looks", self.engine, slots, starter)
        self.traits = Traits(self.looks, starter / "signatures.npz" if starter else None)
        self.desk = MatchDesk(self.library, lambda: list(self.photos.values()), lambda: sorted(SAMPLE.parent.glob("*.NEF")), self._match_render, self._match_neutral)
        self.presets = PresetDesk(self.library)
        self.looks_ready: Optional[bool] = None  # None until tried; False if no photo suits the chart
        self._wake = threading.Condition()
        self._photo: Optional[Path] = None
        self._visible: list[str] = []
        self._neutrals: list[Path] = []
        self._working: set = set()
        self._failed: set = set()
        self._lit: dict[Path, bool] = {}  # photos taken with Active D-Lighting
        self._active = 0.0  # when the user last chose or looked for something
        self._small: dict[Path, Image.Image] = {}
        self._large: Optional[tuple[Path, Image.Image]] = None  # the photo on screen
        for _ in range(2):
            threading.Thread(target=self._prepare_ahead, daemon=True).start()
        self.settings = self._load_settings()
        self.previews.lighting = bool(self.settings.get("lighting", True))
        self.system_language = system_language()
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

    def language(self) -> str:
        chosen = self.settings.get("language")
        return chosen if chosen in LANGUAGES else self.system_language

    def choose_language(self, choice: str) -> dict:
        if choice and choice not in LANGUAGES:
            raise ValueError("Unknown language")
        self._remember(language=choice)
        return self.languages()

    def languages(self) -> dict:
        return {
            "current": self.language(),
            "chosen": self.settings.get("language", ""),
            "all": {code: text["language name"] for code, text in LANGUAGES.items()},
        }

    def open_folder(self, folder: Path) -> dict:
        folder = Path(folder).expanduser()
        if not folder.is_dir():
            raise ValueError("This folder cannot be found")
        found = []
        for root, folders, files in os.walk(folder):
            folders[:] = sorted(name for name in folders if not name.startswith("."))
            found += [Path(root) / name for name in sorted(files) if name.lower().endswith(".nef") and not name.startswith(".")]
            if len(found) >= MAX_PHOTOS:
                break
        if not found:
            raise ValueError("There are no NEF photos in this folder")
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
                raise ValueError("The photo list has changed. Choose the photo again")
            return self.photos[photo_id]

    def _match_render(self, photo: Path, np3: bytes):
        self._active = time.monotonic()
        return develop(self.engine, photo, np3, edge=EDGE, slot=lambda: self.slots.use(MATCHING), lighting=self.previews.lighting)

    def _match_neutral(self, photo: Path) -> Image.Image:
        self._active = time.monotonic()
        with Image.open(self.previews.image(photo, NEUTRAL, PREVIEW_EDGE, MATCHING)) as opened:
            return opened.convert("RGB")

    def add_picture(self, body: dict) -> dict:
        """A picture dropped on the Mac app, which passes on where it is."""
        path = Path(str(body["path"]))
        if not path.is_file() or path.stat().st_size > MAX_PICTURE:
            raise ValueError("This picture cannot be read")
        return self.desk.add(path.name, path.read_bytes())

    def match(self, body: dict) -> dict:
        shown = self.photo(body["photo"]) if body.get("photo") else None
        return self.desk.start(str(body["kind"]), str(body.get("name") or ""), bool(body.get("skin", True)), bool(body.get("anyway")), shown)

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
            "converting": self.presets.status()["busy"],
            "languages": self.languages(),
            "lighting": self.previews.lighting,
            "example": self.example is not None,
        }

    def similar(self, body: dict) -> dict:
        return {"filters": self.traits.similar(self.library.entries(), str(body["filter"]))}

    def preview(self, body: dict) -> dict:
        self._active = time.monotonic()
        recipe = self._recipe(body.get("filter"))
        # The filtered picture matters more than the exact original, which the camera's JPEG stands in for.
        path = self.previews.image(self.photo(body["photo"]), recipe, PREVIEW_EDGE, INTERACTIVE if recipe else INTERACTIVE + 1)
        return {"url": f"/image/{path.name}"}

    def focus(self, body: dict) -> dict:
        """What the user is looking at, so that comes first. Reports what can be shown at once."""
        visible = [str(item) for item in body["filters"][:80]]
        if body["photo"] == EXAMPLE:
            return {"ready": [i for i in visible if self.example and self.looks.available(self._recipe(i))]}
        photo = self.photo(body["photo"])
        with self.lock:
            paths = list(self.photos.values())
        at = paths.index(photo)
        with self._wake:
            if (photo, visible) != (self._photo, self._visible):
                self._active = time.monotonic()
            self._photo, self._visible = photo, visible
            self._neutrals = [photo, *paths[at + 1 : at + 3], *paths[max(0, at - 1) : at]]
            self._wake.notify_all()
        if self.looks_ready is False:
            ready = [i for i in visible if self.previews.cached(photo, self._recipe(i), TILE_EDGE)]
        elif self.previews.cached(photo, NEUTRAL, PREVIEW_EDGE):
            ready = [i for i in visible if self.looks.available(self._recipe(i))]
        else:
            ready = []
        return {"ready": ready, "lighting": self._has_lighting(photo)}

    def _has_lighting(self, photo: Path) -> bool:
        if photo not in self._lit:
            self._lit[photo] = lighting_mark(photo) is not None
        return self._lit[photo]

    def use_lighting(self, on: bool) -> dict:
        """Whether photos keep the Active D-Lighting they were taken with. Lightroom ignores it."""
        self.previews.lighting = on
        self._remember(lighting=on)
        with self._wake:
            self._failed.clear()
            self._active = time.monotonic()
            self._wake.notify_all()
        return {"lighting": on}

    def look(self, photo_id: str, filter_id: str, edge: int) -> bytes:
        """An instant rendering from the filter's colour table."""
        recipe = self._recipe(filter_id)
        if photo_id == EXAMPLE:
            source = self.example
        else:
            photo = self.photo(photo_id)
            if self.looks_ready is False:
                return self.previews.image(photo, recipe, edge).read_bytes()
            source = self.previews.cached(photo, NEUTRAL, PREVIEW_EDGE)
        if not source or not self.looks.available(recipe):
            raise ValueError("This preview is not ready yet")
        large = self._large
        image = self._small.get(source) if edge == TILE_EDGE else large[1] if large and large[0] == source else None
        if image is None:
            with Image.open(source) as opened:
                image = opened.convert("RGB")
            if edge == TILE_EDGE:
                image.thumbnail((edge, edge), Image.Resampling.BOX)
                if len(self._small) > 50:
                    self._small.clear()
                self._small[source] = image
            else:
                self._large = source, image
        output = io.BytesIO()
        self.looks.apply(image, recipe).save(output, "JPEG", quality=88)
        return output.getvalue()

    def _next_task(self):
        """The most useful thing to prepare now, as (key, work)."""
        if not self.engine.status().available:  # try again once NX Studio has been installed
            return None
        def candidates():
            photo = self._photo
            if photo is None:
                return
            if self.looks_ready is None:
                if not self.previews.cached(photo, NEUTRAL, PREVIEW_EDGE):
                    yield photo, lambda: self.previews.image(photo, NEUTRAL, PREVIEW_EDGE, INTERACTIVE)
                yield "chart", self._prepare_looks
                return
            if self.looks_ready is False:
                for item in self._visible:
                    if not self.previews.cached(photo, self._recipe(item), TILE_EDGE):
                        yield (photo, item), lambda item=item: self.previews.image(photo, self._recipe(item), TILE_EDGE, BACKGROUND)
                return
            since = time.monotonic() - self._active
            for index, path in enumerate(self._neutrals):
                if index == 1:
                    yield from tables(self._visible, SOON)
                    if since < SETTLED:  # the page is about to ask for the chosen photo itself
                        return
                if not self.previews.cached(path, NEUTRAL, PREVIEW_EDGE):
                    when = SOON if index else INTERACTIVE  # every thumbnail waits for the photo on screen
                    yield path, lambda path=path, when=when: self.previews.image(path, NEUTRAL, PREVIEW_EDGE, when)
            yield from tables(self._visible, SOON)
            # Tables that came with the app do for now. Refining them would keep the engine busy
            # just when somebody is choosing, so it waits for a pause, and for exports.
            if since < PAUSE:
                return
            yield from tables(self._visible, IDLE, refine=True)
            yield from tables([f.id for f in self.library.entries() if not f.category.startswith(UNTESTED)], IDLE, refine=True)

        def tables(items, priority, refine=False):
            for item in items:
                recipe = self._recipe(item)
                if not (self.looks.has(recipe) if refine else self.looks.available(recipe)):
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
                    # Requests wake this up; only the pause after recent use has to be waited out.
                    self._wake.wait(1 if time.monotonic() - self._active < PAUSE + 10 else 300)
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
        name = self.library.get(filter_id).name if filter_id else LANGUAGES[self.language()]["Original"]
        options = ExportOptions(
            folder, str(body["format"]), int(body["quality"]), int(body["edge"]) if body.get("edge") else None, float(body["strength"]), self.previews.lighting
        )
        self.queue.add(photos, name, self._recipe(filter_id), options)
        self._remember(export={"folder": str(folder), "format": options.format, "quality": options.quality, "edge": options.edge})
        return self.queue.status()

    def import_file(self, name: str, data: bytes) -> dict:
        """An NP3 file, a ZIP file of them, or a Lightroom preset, which takes a moment to convert."""
        kind = Path(name).suffix.lower()
        if kind in PRESETS:
            return {"presets": self.presets.add(name, data)}
        before = {item.id for item in self.library.entries()}
        if kind == ".zip":
            found, favorites = self.library.restore(data)
            here = {item.id for item in self.library.entries()}
            kept = self.settings.get("favorites", [])
            self._remember(favorites=list(dict.fromkeys([*kept, *(item for item in favorites if item in here)])))
        else:
            found = [self.library.add(name, data)]
        return {"filters": [item.public() | {"known": item.id in before} for item in found], "favorites": self.settings.get("favorites", [])}

    def rename(self, body: dict) -> dict:
        old = str(body["filter"])
        item = self.library.rename(old, str(body["name"]))
        self._remember(favorites=[item.id if other == old else other for other in self.settings.get("favorites", [])])
        return {"filter": item.public(), "favorites": self.settings["favorites"]}

    def remove(self, body: dict) -> dict:
        old = str(body["filter"])
        self.library.remove(old)
        self._remember(favorites=[other for other in self.settings.get("favorites", []) if other != old])
        return {"favorites": self.settings["favorites"]}

    def save(self, body: dict) -> dict:
        """Write a filter as NP3, Lightroom profile or Lightroom preset, or a backup of all the user's filters, into a folder."""
        folder, kind = check_folder(Path(str(body.get("folder") or ""))), body["kind"]
        folder.mkdir(parents=True, exist_ok=True)
        if kind == "backup":
            path = self.library.backup(folder, f"Z7 Color Lab {time.strftime('%Y-%m-%d')}.zip", self.settings.get("favorites", []))
        elif kind in ("np3", "profile", "xmp"):
            item = self.library.get(str(body["filter"]))
            name, data = f"{item.name}.NP3", item.data
            if kind != "np3":
                table = self.looks.table(item.data)
                if table is None:
                    raise ValueError("This filter has not been measured yet. Try again in a moment")
                if kind == "profile":
                    name, data = f"{item.name}.xmp", build_profile(table, item.name)
                else:
                    name, data = f"{item.name} (sliders).xmp", build_acr_xmp(parse_picture_control(item.data), item.name, as_preset(table))
            path = unique_path(folder / name)
            with path.open("xb") as stream:
                stream.write(data)
        else:
            raise ValueError("Unknown action")
        self._remember(saved=str(folder))
        return {"name": path.name, "folder": folder.name}

    def favorite(self, body: dict) -> dict:
        item = self.library.get(body["filter"]).id
        kept = [other for other in self.settings.get("favorites", []) if other != item]
        self._remember(favorites=kept + [item] if body["on"] else kept)
        return {"favorites": self.settings["favorites"]}

    def control(self, action: str) -> dict:
        actions = {"pause": self.queue.pause, "resume": self.queue.resume, "cancel": self.queue.cancel, "retry": self.queue.retry}
        if action not in actions:
            raise ValueError("Unknown action")
        actions[action]()
        return self.queue.status()

    def pick(self, kind: str) -> dict:
        folder = self.chooser(LANGUAGES[self.language()][{"photos": "Choose a photo folder", "save": "Choose where to save"}.get(kind, "Choose where to export")])
        if folder is None:
            return {"cancelled": True}
        return self.open_folder(folder) if kind == "photos" else {"folder": str(check_folder(folder))}

    def reveal(self) -> dict:
        folder = self.queue.status()["folder"]
        if not folder or not Path(folder).is_dir():
            raise ValueError("No photos have been exported yet")
        subprocess.Popen(["/usr/bin/open", folder], close_fds=False)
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


def make_server(studio: Studio, port: int = 0, embedded: bool = False) -> ThreadingHTTPServer:
    """The server's ``key`` must come along once in the address; a cookie carries it from then on."""
    key = secrets.token_urlsafe(32)
    # Cookies ignore ports, so a name of its own keeps the key from other local servers.
    # The Mac app's own window shows nothing else, so there the plain address will do.
    name = "127.0.0.1" if embedded else f"z7-{secrets.token_hex(8)}.localhost"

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
                self._json({"error": "Open this page from Z7 Color Lab"}, 403)
                return
            self.server.last_seen = time.monotonic()
            try:
                action()
            except (BrokenPipeError, ConnectionResetError):
                self.close_connection = True
            except Exception as error:
                self._json({"error": str(error) if not isinstance(error, KeyError) else "The request is incomplete"}, 400)

        def do_GET(self):
            self._answer(self._get)

        def do_POST(self):
            self._answer(self._post)

        def _file(self, path: Path, cache: str = "no-store") -> None:
            if not path.is_file():
                self._json({"error": "No such file"}, 404)
                return
            self._send(path.read_bytes(), TYPES[path.suffix], cache=cache)

        def _get(self) -> None:
            route = unquote(urlparse(self.path).path)
            name = route.rsplit("/", 1)[-1]
            if route == "/api/state":
                self._json(studio.state())
            elif route == "/api/queue":
                self._json(studio.queue.status())
            elif route == "/api/traits":
                self._json({"traits": studio.traits.describe(studio.library.entries())})
            elif route == "/api/presets":
                self._json(studio.presets.status())
            elif route == "/api/match":
                self._json(studio.desk.status())
            elif route == f"/picture/{name}":
                self._send(studio.desk.thumbnail(name), "image/jpeg", cache="max-age=600")
            elif route == f"/thumb/{EXAMPLE}" and studio.example:
                self._file(studio.example.with_name("example-camera.jpg"), "max-age=3600")
            elif route == f"/thumb/{name}":
                self._file(studio.previews.thumbnail(studio.photo(name)), "max-age=3600")
            elif route == f"/large/{name}":
                self._file(studio.previews.thumbnail(studio.photo(name), PREVIEW_EDGE), "max-age=3600")
            elif route.startswith(("/tile/", "/quick/")) and route.count("/") == 3:
                _, kind, photo, recipe = route.split("/")
                self._send(studio.look(photo, recipe, TILE_EDGE if kind == "tile" else PREVIEW_EDGE), "image/jpeg", cache="max-age=600")
            elif route == f"/image/{name}" and name.endswith(".jpg"):
                self._file(studio.previews.folder / name, "max-age=31536000, immutable")
            elif route == "/":
                page = (WEB / "index.html").read_bytes()
                self._send(page.replace(b'lang="en"', f'lang="{studio.language()}"'.encode(), 1), TYPES[".html"])
            elif route == f"/languages/{name}" and name.removesuffix(".json") in LANGUAGES:
                self._file(WEB / "languages" / name)
            elif route in ("/studio.css", "/studio.js"):
                self._file(WEB / name)
            else:
                self._json({"error": "No such page"}, 404)

        def _post(self) -> None:
            length = int(self.headers.get("Content-Length") or 0)
            if length > {"/api/match/upload": MAX_PICTURE, "/api/import": MAX_IMPORT}.get(self.path, MAX_BODY):
                self.close_connection = True
                raise ValueError("The file is too large")
            data = self.rfile.read(length)
            if self.path == "/api/import":
                self._json(studio.import_file(unquote(self.headers.get("X-File-Name", "")), data))
                return
            if self.path == "/api/match/upload":
                self._json(studio.desk.add(unquote(self.headers.get("X-File-Name", "")), data))
                return
            body = json.loads(data or b"{}")
            routes = {
                "/api/folder": lambda: studio.open_folder(Path(body["path"])),
                "/api/samples": lambda: studio.open_folder(SAMPLE.parent),
                "/api/pick": lambda: studio.pick(body["kind"]),
                "/api/preview": lambda: studio.preview(body),
                "/api/focus": lambda: studio.focus(body),
                "/api/language": lambda: studio.choose_language(str(body["language"])),
                "/api/lighting": lambda: studio.use_lighting(bool(body["on"])),
                "/api/similar": lambda: studio.similar(body),
                "/api/favorite": lambda: studio.favorite(body),
                "/api/rename": lambda: studio.rename(body),
                "/api/remove": lambda: studio.remove(body),
                "/api/save": lambda: studio.save(body),
                "/api/presets/cancel": studio.presets.cancel,
                "/api/export": lambda: studio.export(body),
                "/api/queue": lambda: studio.control(body["action"]),
                "/api/reveal": studio.reveal,
                "/api/match/add": lambda: studio.add_picture(body),
                "/api/match/remove": lambda: studio.desk.remove(str(body["id"])),
                "/api/match/start": lambda: studio.match(body),
                "/api/match/cancel": studio.desk.cancel,
            }
            if self.path in routes:
                self._json(routes[self.path]())
            else:
                self._json({"error": "Unknown request"}, 404)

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
        if time.monotonic() - server.last_seen > 180 and not exporting and not studio.presets.status()["busy"]:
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


def _open_app(url: str) -> None:
    """A window of its own in Chrome or Edge, else a tab in the default browser."""
    for browser in ("Google Chrome", "Microsoft Edge"):
        path = Path("/Applications") / f"{browser}.app"
        if path.exists():
            # -n passes the arguments on even if the browser is already running.
            subprocess.Popen(["/usr/bin/open", "-na", str(path), "--args", f"--app={url}"], close_fds=False)
            return
    webbrowser.open(url)


def open_window(support: Path, address: str) -> None:
    """Hand the browser a private file, because everyone on the computer can read process arguments."""
    page = support / "open.html"
    page.unlink(missing_ok=True)
    with open(page, "x", opener=lambda path, flags: os.open(path, flags, 0o600)) as stream:
        stream.write(f'<!doctype html><meta http-equiv="refresh" content="0;url={html.escape(address)}"><title>Z7 Color Lab</title>')
    _open_app(page.as_uri())


def main() -> int:
    support = Path(os.environ.get("Z7COLORLAB_SUPPORT") or SUPPORT)
    embedded = bool(os.environ.get("Z7COLORLAB_EMBEDDED"))  # started by the Mac app
    browser = not embedded and not os.environ.get("Z7COLORLAB_NO_BROWSER")
    lock, address = claim(support)
    for _ in range(40 if embedded else 0):  # the last one may still be closing
        if lock:
            break
        time.sleep(0.25)
        lock, address = claim(support)
    if lock is None:
        print(address if embedded else "Already running", flush=True)
        if address and browser:
            open_window(support, address)
        return 0
    clear_leftovers(Path(tempfile.gettempdir()))
    starter = PROJECT / "build" / "looks"
    studio = Studio(default_library(), support, starter=starter if starter.is_dir() else None)
    server = make_server(studio, int(os.environ.get("Z7COLORLAB_PORT") or 0), embedded)
    url = f"http://{server.host}/?key={server.key}"
    lock.truncate(0)
    lock.write(url)
    lock.flush()
    print(url if not browser else "Z7 Color Lab has started", flush=True)
    if browser:
        threading.Timer(0.3, open_window, args=(support, url)).start()
        threading.Thread(target=_stop_when_closed, args=(server, studio), daemon=True).start()
    if embedded:
        threading.Thread(target=lambda: (sys.stdin.read(), server.shutdown()), daemon=True).start()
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
