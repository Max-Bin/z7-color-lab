from __future__ import annotations

import os
import plistlib
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Optional


DEFAULT_EXE = Path(r"C:\Program Files\Nikon\NXStudio\NXStudio.exe")


@dataclass(frozen=True)
class NxStudioStatus:
    available: bool
    executable: Optional[Path]
    detail: str


class NxStudioBridge:
    """Isolate optional NX Studio integration from the core local workflow."""

    def __init__(self, executable: Path | str | None = None):
        self.executable = Path(executable) if executable else self._discover()

    @staticmethod
    def _discover() -> Path:
        if os.name == "nt":
            candidates = [
                DEFAULT_EXE,
                Path(os.environ.get("PROGRAMFILES", "")) / "Nikon/NXStudio/NXStudio.exe",
                Path(os.environ.get("PROGRAMFILES(X86)", "")) / "Nikon/NXStudio/NXStudio.exe",
            ]
        elif sys.platform == "darwin":
            candidates = [
                Path("/Applications/NX Studio.app"),
                Path.home() / "Applications/NX Studio.app",
            ]
        else:
            candidates = []
        return next(
            (candidate for candidate in candidates if candidate.exists()),
            candidates[0] if candidates else Path(),
        )

    def status(self) -> NxStudioStatus:
        if not self.executable or not self.executable.exists():
            return NxStudioStatus(False, None, "未找到尼康工坊 1.10.1")
        version = self._file_version()
        if version and not version.startswith("1.10.1"):
            return NxStudioStatus(False, self.executable, f"检测到 {version}，原型只保证 1.10.1")
        return NxStudioStatus(True, self.executable, f"尼康工坊 {version or '1.10.1'} 可用")

    def _file_version(self) -> str:
        if not self.executable or not self.executable.exists():
            return ""
        if sys.platform == "darwin":
            info = self.executable / "Contents" / "Info.plist"
            try:
                with info.open("rb") as stream:
                    values = plistlib.load(stream)
                return str(values.get("CFBundleShortVersionString") or values.get("CFBundleVersion") or "")
            except (OSError, plistlib.InvalidFileException):
                return ""
        if os.name != "nt":
            return ""
        escaped = str(self.executable).replace("'", "''")
        script = (
            f"$v=(Get-Item -LiteralPath '{escaped}').VersionInfo.FileVersion; "
            "[Console]::OutputEncoding=[Text.Encoding]::UTF8; Write-Output $v"
        )
        try:
            result = subprocess.run(
                ["powershell", "-NoProfile", "-Command", script],
                capture_output=True,
                text=True,
                timeout=8,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            return result.stdout.strip()
        except Exception:
            return ""

    def open_photos(self, photos: Iterable[Path | str]) -> subprocess.Popen:
        status = self.status()
        if not status.available or not status.executable:
            raise RuntimeError(status.detail)
        paths = [str(Path(path)) for path in photos]
        if sys.platform == "darwin":
            return subprocess.Popen(["open", "-a", str(status.executable), *paths])
        return subprocess.Popen([str(status.executable), *paths])

    def write_handoff_manifest(
        self,
        photos: Iterable[Path | str],
        profiles: Iterable[Path | str],
        output: Path | str,
        manifest: Path | str,
    ) -> Path:
        """Write a deterministic handoff consumed by the optional NX adapter."""
        import json

        manifest = Path(manifest)
        manifest.parent.mkdir(parents=True, exist_ok=True)
        manifest.write_text(
            json.dumps(
                {
                    "adapter": "nxstudio-1.10.1-zh-CN",
                    "photos": [str(Path(p)) for p in photos],
                    "profiles": [str(Path(p)) for p in profiles],
                    "output": str(Path(output)),
                },
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )
        return manifest
