from __future__ import annotations

import base64
import io
import json
import os
import shutil
import socket
import subprocess
import sys
import threading
import time
import webbrowser
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlparse

import numpy as np
from PIL import Image

from .acr import acr_summary
from .batch import BatchQueue
from .color_engine import apply_preview_prediction, load_preview_surfaces
from .converter import convert_profile, export_acr, export_candidate
from .models import FlexibleProfile
from .nxstudio import NxStudioBridge
from .picture_control import parse_picture_control


def _runtime_dir() -> Path:
    base = Path(sys.executable).resolve().parent if getattr(sys, "frozen", False) else Path(__file__).resolve().parents[2]
    # A macOS .app bundle is not a writable location. Keep the portable
    # beside-executable layout on Windows, but use Apple's application-support
    # directory on macOS so the queue survives upgrades.
    if sys.platform == "darwin":
        preferred = Path.home() / "Library" / "Application Support" / "Z5ColorLab"
    else:
        preferred = base / "data"
    try:
        preferred.mkdir(parents=True, exist_ok=True)
        return preferred
    except OSError:
        if os.name == "nt":
            root = Path(os.environ.get("LOCALAPPDATA", Path.cwd()))
        else:
            root = Path(os.environ.get("XDG_STATE_HOME", Path.home() / ".local" / "state"))
        fallback = root / "Z5ColorLab"
        fallback.mkdir(parents=True, exist_ok=True)
        return fallback


def _image_data(rgb: np.ndarray, quality: int = 90) -> str:
    image = Image.fromarray(np.clip(rgb * 255.0 + 0.5, 0, 255).astype(np.uint8), "RGB")
    image.thumbnail((1800, 1200), Image.Resampling.LANCZOS)
    buffer = io.BytesIO()
    image.save(buffer, format="JPEG", quality=quality, optimize=True)
    return "data:image/jpeg;base64," + base64.b64encode(buffer.getvalue()).decode("ascii")


def _foreground_window_handle() -> int:
    """Capture the window that initiated the dialog request.

    The UI is hosted by Edge while the picker is created by a hidden
    PowerShell process.  Without an explicit owner Windows may place that
    picker behind the app window.
    """
    if os.name != "nt":
        return 0
    try:
        import ctypes

        return int(ctypes.windll.user32.GetForegroundWindow())
    except (AttributeError, OSError):
        return 0


def _powershell_dialog_script(kind: str, multiple: bool, owner_handle: int) -> str:
    filters = {
        "np3": "Nikon NP3 (*.NP3)|*.NP3|所有文件 (*.*)|*.*",
        "photo": "Z5 照片 (*.NEF;*.JPG;*.JPEG;*.PNG)|*.NEF;*.JPG;*.JPEG;*.PNG|所有文件 (*.*)|*.*",
    }
    owner = (
        "$ownerSource=@'\n"
        "using System;\n"
        "using System.Runtime.InteropServices;\n"
        "using System.Windows.Forms;\n"
        "public sealed class DialogOwner : IWin32Window {\n"
        "  public DialogOwner(IntPtr handle) { Handle = handle; }\n"
        "  public IntPtr Handle { get; private set; }\n"
        "}\n"
        "public static class DialogForeground {\n"
        "  [DllImport(\"user32.dll\")] public static extern bool SetForegroundWindow(IntPtr hWnd);\n"
        "  [DllImport(\"user32.dll\")] public static extern bool BringWindowToTop(IntPtr hWnd);\n"
        "}\n"
        "'@;"
        "Add-Type -TypeDefinition $ownerSource "
        "-ReferencedAssemblies ([System.Windows.Forms.Form].Assembly.Location);"
        f"$ownerHandle=[IntPtr]::new({max(0, int(owner_handle))});"
        "$owner=if($ownerHandle -ne [IntPtr]::Zero){[DialogOwner]::new($ownerHandle)}else{$null};"
        "if($owner){[void][DialogForeground]::SetForegroundWindow($ownerHandle);"
        "[void][DialogForeground]::BringWindowToTop($ownerHandle)};"
    )
    if kind == "folder":
        dialog = (
            "Add-Type -AssemblyName System.Windows.Forms;"
            "$d=New-Object System.Windows.Forms.FolderBrowserDialog;"
            "$d.Description='选择输出目录';"
            "$result=if($owner){$d.ShowDialog($owner)}else{$d.ShowDialog()};"
            "if($result -eq 'OK'){[Console]::OutputEncoding=[Text.Encoding]::UTF8;$d.SelectedPath}"
        )
    else:
        filt = filters["np3" if kind in ("np3", "np3s") else "photo"].replace("'", "''")
        multi = "$true" if multiple or kind in ("np3s", "photos") else "$false"
        dialog = (
            "Add-Type -AssemblyName System.Windows.Forms;"
            "$d=New-Object System.Windows.Forms.OpenFileDialog;"
            f"$d.Filter='{filt}';$d.Multiselect={multi};$d.RestoreDirectory=$true;"
            "$result=if($owner){$d.ShowDialog($owner)}else{$d.ShowDialog()};"
            "if($result -eq 'OK'){[Console]::OutputEncoding=[Text.Encoding]::UTF8;$d.FileNames}"
        )
    return "Add-Type -AssemblyName System.Windows.Forms;" + owner + dialog


def _powershell_dialog(kind: str, multiple: bool = False) -> list[str]:
    script = _powershell_dialog_script(kind, multiple, _foreground_window_handle())
    completed = subprocess.run(
        ["powershell", "-NoProfile", "-STA", "-Command", script],
        capture_output=True,
        timeout=180,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    return [line.strip() for line in completed.stdout.decode("utf-8", errors="replace").splitlines() if line.strip()]


def _macos_dialog(kind: str, multiple: bool = False) -> list[str]:
    """Open a native macOS picker and return POSIX paths."""
    if not shutil.which("osascript"):
        return []
    if kind == "folder":
        script = """
tell application "System Events"
    activate
    try
        set chosenFolder to choose folder with prompt "选择输出目录"
        return POSIX path of chosenFolder
    on error number -128
        return ""
    end try
end tell
"""
    else:
        prompt = "选择 Nikon NP3 文件" if kind in ("np3", "np3s") else "选择 Z5 照片"
        allow_multiple = "true" if (multiple or kind in ("np3s", "photos")) else "false"
        if allow_multiple == "true":
            selection = f"""
        set chosenFiles to choose file with prompt "{prompt}" with multiple selections allowed true
        set outputText to ""
        repeat with oneFile in chosenFiles
            set outputText to outputText & (POSIX path of oneFile) & linefeed
        end repeat
        return outputText
        """
        else:
            selection = f"""
        set chosenFile to choose file with prompt "{prompt}"
        return POSIX path of chosenFile
"""
        script = f"""
tell application "System Events"
    activate
    try
{selection}
    on error number -128
        return ""
    end try
end tell
"""
    try:
        completed = subprocess.run(
            ["osascript", "-e", script],
            capture_output=True,
            text=True,
            timeout=180,
        )
    except (OSError, subprocess.TimeoutExpired):
        return []
    if completed.returncode != 0:
        return []
    return [line.strip() for line in completed.stdout.splitlines() if line.strip()]


def _native_dialog(kind: str, multiple: bool = False) -> list[str]:
    if sys.platform == "darwin":
        return _macos_dialog(kind, multiple)
    if os.name == "nt":
        return _powershell_dialog(kind, multiple)
    return []


class State:
    def __init__(
        self,
        runtime_dir: Path | None = None,
        dialog_provider: Callable[[str, bool], list[str]] | None = None,
    ):
        self.lock = threading.RLock()
        self.np3: Path | None = None
        self.photo: Path | None = None
        self.preview: np.ndarray | None = None
        self.original_preview: np.ndarray | None = None
        self.preview_kind = ""
        self.profile = None
        self.candidates = []
        self.queue = BatchQueue((runtime_dir or _runtime_dir()) / "queue.sqlite3")
        self.job: str | None = self.queue.latest_job()
        self.nx = NxStudioBridge()
        self.dialog_provider = dialog_provider or _native_dialog
        self.last_export_directory: Path | None = None

    def invalidate_analysis(self) -> None:
        with self.lock:
            self.profile = None
            self.candidates = []

    def choose(self, kind: str, multiple: bool = False) -> dict:
        paths = self.dialog_provider(kind, multiple)
        if not paths:
            return {"cancelled": True, "paths": []}
        if kind == "np3":
            parsed = parse_picture_control(paths[0])
            if not isinstance(parsed, FlexibleProfile):
                raise ValueError("请选择内部版本 0310 的 Flexible Color NP3")
            with self.lock:
                self.np3 = Path(paths[0])
                self.profile = None
                self.candidates = []
            return {"paths": paths, "name": parsed.name, "version": parsed.version}
        if kind == "photo":
            photo = Path(paths[0])
            original, preview, preview_kind = load_preview_surfaces(photo)
            with self.lock:
                self.photo = photo
                self.preview = preview
                self.original_preview = original
                self.preview_kind = preview_kind
                candidate = self.candidates[0] if self.candidates else None
            result = {
                "paths": paths,
                "original": _image_data(original),
                "preview_kind": preview_kind,
            }
            if candidate is not None:
                result["effect"] = _image_data(apply_preview_prediction(preview, candidate))
            return result
        return {"paths": paths}

    def analyze(self) -> dict:
        if not self.np3:
            raise ValueError("请先选择云创 NP3")
        profile, candidates = convert_profile(self.np3)
        with self.lock:
            self.profile = profile
            self.candidates = candidates
        payload: dict[str, Any] = {
            "source": {"name": profile.name, "version": profile.version},
            "candidate": self._candidate_payload(candidates[0]),
            "candidates": [self._candidate_payload(candidates[0])],
            "acr": acr_summary(profile),
            "loss": [
                "Z5：影调会压缩成安全曲线，局部颜色和三向调色无法完整写入机身",
                "ACR：保留全局影调、八色 HSL 和高光/中间调/阴影调色",
                "尼康与 Adobe 显色引擎不同，两种输出都只能接近原版",
            ],
        }
        if self.preview is not None and self.original_preview is not None:
            payload["original"] = _image_data(self.original_preview)
            payload["effect"] = _image_data(apply_preview_prediction(self.preview, candidates[0]))
            payload["preview_kind"] = self.preview_kind
        return payload

    def select(self, index: int) -> dict:
        if not self.candidates:
            raise ValueError("尚未生成候选")
        candidate = self.candidates[index]
        result = {"candidate": self._candidate_payload(candidate)}
        if self.preview is not None:
            result["image"] = _image_data(apply_preview_prediction(self.preview, candidate))
        return result

    @staticmethod
    def _candidate_payload(candidate) -> dict:
        return {
            "key": candidate.key,
            "title": candidate.title,
            "description": candidate.description,
            "score": round(candidate.score, 2),
            "mean_delta_e": round(candidate.mean_delta_e, 3),
            "p95_delta_e": round(candidate.p95_delta_e, 3),
            "luminance_rmse": round(candidate.luminance_rmse, 5),
            "color_retention": round(candidate.color_retention, 2),
            "tone_retention": round(candidate.tone_retention, 2),
            "base_profile": candidate.base_profile,
            "base_profile_name": candidate.base_profile_name,
            "uses_custom_curve": candidate.uses_custom_curve,
            "parameters": candidate.parameters,
            "recommended_settings": list(candidate.recommended_settings),
        }

    def export(self, index: int | None, output: str, target: str = "z5") -> dict:
        if not self.profile or not self.candidates:
            raise ValueError("尚未转换滤镜")
        if target not in {"z5", "acr", "all"}:
            raise ValueError("未知导出格式")
        files: list[str] = []
        if target in {"z5", "all"}:
            np3, ncp = export_candidate(self.candidates[0], self.profile.name, output)
            files.extend((str(np3), str(ncp)))
        if target in {"acr", "all"}:
            files.append(str(export_acr(self.profile, output)))
        self.last_export_directory = Path(output).resolve()
        return {"files": files, "directory": str(self.last_export_directory), "target": target}

    def open_export_directory(self) -> dict:
        directory = self.last_export_directory
        if not directory or not directory.exists():
            raise ValueError("尚无可打开的导出目录")
        if os.name == "nt":
            subprocess.Popen(
                ["explorer.exe", str(directory)],
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        elif sys.platform == "darwin":
            subprocess.Popen(["open", str(directory)])
        else:
            opener = shutil.which("xdg-open") or shutil.which("gio")
            if opener:
                subprocess.Popen([opener, str(directory)])
        return {"ok": True, "directory": str(directory)}

    def create_batch(self, photos: list[str], np3s: list[str], output: str) -> dict:
        candidates = []
        for index, filename in enumerate(np3s, start=1):
            profile, versions = convert_profile(filename)
            label = f"{Path(filename).stem}_{index:02d}"
            candidates.append((label, versions[0]))
        self.job = self.queue.create_job(photos, candidates, output)
        self.queue.start(self.job)
        return {"job": self.job, "count": len(photos) * len(candidates)}

    def batch_status(self) -> dict:
        if not self.job:
            return {"job": None, "items": [], "summary": {}}
        items = self.queue.list_items(self.job)
        return {"job": self.job, "items": items[-500:], "summary": self.queue.summary(self.job), "total": len(items)}


STATE = State()
LAST_HEARTBEAT = time.monotonic()


class Handler(BaseHTTPRequestHandler):
    server_version = "Z5ColorLab/0.5.0"

    def log_message(self, _format, *_args):
        return

    def _json(self, payload: dict, status: int = 200) -> None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def _body(self) -> dict:
        length = int(self.headers.get("Content-Length", "0"))
        return json.loads(self.rfile.read(length).decode("utf-8")) if length else {}

    def do_GET(self):
        global LAST_HEARTBEAT
        parsed = urlparse(self.path)
        if parsed.path == "/api/heartbeat":
            LAST_HEARTBEAT = time.monotonic()
            self._json({"ok": True})
            return
        if parsed.path == "/api/status":
            LAST_HEARTBEAT = time.monotonic()
            nx = STATE.nx.status()
            self._json({"nx": {"available": nx.available, "detail": nx.detail}, "batch": STATE.batch_status()})
            return
        if parsed.path == "/api/batch":
            self._json(STATE.batch_status())
            return
        resource = "index.html" if parsed.path in ("/", "/index.html") else parsed.path.lstrip("/")
        web_root = Path(__file__).with_name("web")
        target = (web_root / resource).resolve()
        if web_root.resolve() not in target.parents and target != web_root.resolve():
            self.send_error(HTTPStatus.FORBIDDEN)
            return
        if not target.exists():
            self.send_error(HTTPStatus.NOT_FOUND)
            return
        mime = {".html": "text/html; charset=utf-8", ".css": "text/css; charset=utf-8", ".js": "text/javascript; charset=utf-8"}.get(target.suffix, "application/octet-stream")
        data = target.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_POST(self):
        try:
            body = self._body()
            if self.path == "/api/pick":
                result = STATE.choose(body["kind"], bool(body.get("multiple")))
            elif self.path == "/api/analyze":
                result = STATE.analyze()
            elif self.path == "/api/select":
                result = STATE.select(int(body["index"]))
            elif self.path == "/api/export":
                output = body.get("output") or (STATE.dialog_provider("folder", False) or [""])[0]
                if not output:
                    result = {"cancelled": True}
                else:
                    result = STATE.export(body.get("index"), output, body.get("target", "z5"))
            elif self.path == "/api/export/open":
                result = STATE.open_export_directory()
            elif self.path == "/api/batch/create":
                result = STATE.create_batch(body["photos"], body["np3s"], body["output"])
            elif self.path == "/api/batch/control":
                action = body["action"]
                if action == "pause": STATE.queue.pause()
                elif action == "resume":
                    STATE.queue.resume()
                    if STATE.job:
                        STATE.queue.start(STATE.job)
                elif action == "cancel": STATE.queue.cancel(STATE.job)
                elif action == "retry" and STATE.job:
                    STATE.queue.retry_failed(STATE.job); STATE.queue.start(STATE.job)
                result = {"ok": True}
            elif self.path == "/api/nx/open":
                if not STATE.photo:
                    raise ValueError("请先选择参考照片")
                STATE.nx.open_photos([STATE.photo])
                result = {"ok": True}
            else:
                self._json({"error": "未知接口"}, 404)
                return
            self._json(result)
        except Exception as exc:
            self._json({"error": str(exc)}, 400)


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def _open_app(url: str) -> None:
    if sys.platform == "darwin":
        # Chrome/Edge can provide a lightweight app window. Fall back to the
        # default browser to keep the macOS build dependency-free.
        for browser in ("Google Chrome", "Microsoft Edge"):
            app_path = Path("/Applications") / f"{browser}.app"
            if app_path.exists():
                # -n passes the arguments on even if the browser is already running.
                subprocess.Popen(["open", "-na", str(app_path), "--args", f"--app={url}"])
                return
        webbrowser.open(url)
        return
    candidates = [
        Path(os.environ.get("PROGRAMFILES(X86)", "")) / "Microsoft/Edge/Application/msedge.exe",
        Path(os.environ.get("PROGRAMFILES", "")) / "Microsoft/Edge/Application/msedge.exe",
    ]
    for executable in candidates:
        if executable.exists():
            subprocess.Popen([str(executable), f"--app={url}", "--start-maximized", "--disable-features=msEdgeSidebarV2"])
            return
    webbrowser.open(url)


def _watch_for_closed_ui(server: ThreadingHTTPServer) -> None:
    """Stop the hidden local server after the desktop shell is closed."""
    while True:
        time.sleep(10)
        quiet_for = time.monotonic() - LAST_HEARTBEAT
        summary = STATE.batch_status().get("summary", {})
        active_batch = bool(summary.get("pending") or summary.get("running"))
        if quiet_for > 45 and not active_batch:
            server.shutdown()
            return


def main() -> int:
    port = int(os.environ.get("Z5COLORLAB_PORT") or _free_port())
    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    url = f"http://127.0.0.1:{port}/"
    if not os.environ.get("Z5COLORLAB_NO_BROWSER"):
        threading.Timer(0.35, _open_app, args=(url,)).start()
    if not os.environ.get("Z5COLORLAB_NO_WATCHDOG"):
        threading.Thread(target=_watch_for_closed_ui, args=(server,), daemon=True).start()
    try:
        server.serve_forever(poll_interval=0.25)
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0
