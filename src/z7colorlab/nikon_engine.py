"""Render NEF files with NX Studio's own engine.

NX Studio ships a helper, ``SaveProcess``, that develops one file described by
a small job file. Calling it directly is not a documented Nikon feature, so
everything that depends on it stays in this module.

The job-file and sidecar layout follow nikon-picture-control-matcher
(MIT, Copyright (c) 2026 Gerry Needham).
"""
from __future__ import annotations

import base64
import os
import plistlib
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Optional
from xml.sax.saxutils import escape

from .models import FlexibleProfile
from .picture_control import PictureControlError, parse_picture_control

SAVE_PROCESS = Path("/Applications/Nikon Software/NX Studio/NX Studio.app/Contents/MacOS/SaveProcess")
MIN_FREE_BYTES = 2 * 1024**3


class EngineError(RuntimeError):
    pass


@dataclass(frozen=True)
class EngineStatus:
    available: bool
    version: str
    detail: str


def build_sidecar(np3: bytes) -> str:
    """NX Studio sidecar that applies ``np3`` as the photo's Picture Control."""
    encoded = base64.b64encode(np3).decode("ascii")
    blob = "".join(encoded[i : i + 60] + "\n" for i in range(0, len(encoded), 60))
    edits = (
        '<userData><filter id="nikon::PictureControl"><active>true</active><parameters><Export>'
        f"<ExportData>{blob}</ExportData><ExportDataSize>{len(blob)}</ExportDataSize></Export>"
        "<SelectedPictureControl>0</SelectedPictureControl><AutoContrast>255</AutoContrast>"
        "<AutoSaturation>255</AutoSaturation>"
        "<SelectedPictureControlVersion2>0</SelectedPictureControlVersion2>"
        "<SavedPicConProcess>0</SavedPicConProcess><PictureControl>16</PictureControl>"
        "</parameters></filter></userData>"
    )
    edits = escape(edits).replace("\n", "&#xA;")
    return f"""<?xpacket begin="\ufeff" id="W5M0MpCehiHzreSzNTczkc9d"?>
<x:xmpmeta xmlns:x="adobe:ns:meta/" x:xmptk="XMP Core 5.5.0">
   <rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">
      <rdf:Description rdf:about="" xmlns:sdc="http://ns.nikon.com/sdc/1.0/" xmlns:ast="http://ns.nikon.com/asteroid/1.0/" xmlns:astype="http://ns.nikon.com/asteroid/Types/1.0/" xmlns:nine="http://ns.nikon.com/nine/1.0/">
         <sdc:about>nikon sidecar/1.0</sdc:about>
         <sdc:version>1.1.0</sdc:version>
         <sdc:appversion>1.10 M</sdc:appversion>
         <sdc:appname>NX Studio</sdc:appname>
         <ast:about>core-asteroid-tags</ast:about>
         <ast:version>11.0.0.3000</ast:version>
         <nine:about>nine-tags</nine:about>
         <nine:version>2.0.0</nine:version>
         <nine:NineEdits>{edits}</nine:NineEdits>
      </rdf:Description>
   </rdf:RDF>
</x:xmpmeta>
<?xpacket end="w"?>"""


def unique_path(path: Path) -> Path:
    """``path`` itself, or ``name-2``, ``name-3`` ... if it is taken."""
    candidate, number = path, 2
    while candidate.exists():
        candidate = path.with_name(f"{path.stem}-{number}{path.suffix}")
        number += 1
    return candidate


def _copy(source: Path, target: Path) -> None:
    # An APFS clone takes no extra disk space; fall back to a normal copy.
    if subprocess.run(["/bin/cp", "-c", str(source), str(target)], capture_output=True).returncode:
        shutil.copyfile(source, target)


class NikonEngine:
    def __init__(self, executable: Path = SAVE_PROCESS):
        self.executable = Path(executable)

    def status(self) -> EngineStatus:
        if not os.access(self.executable, os.X_OK):
            return EngineStatus(False, "", "没有找到尼康工坊的渲染程序，请先安装 NX Studio 并登录尼康 ID")
        version = ""
        try:
            with (self.executable.parent.parent / "Info.plist").open("rb") as stream:
                version = str(plistlib.load(stream).get("CFBundleShortVersionString", ""))
        except (OSError, plistlib.InvalidFileException):
            pass
        return EngineStatus(True, version, f"尼康工坊 {version}".strip())

    def render(
        self,
        nef: Path,
        np3: Optional[bytes],
        output: Path,
        width: Optional[int] = None,
        color_mode: int = 0,
        timeout: float = 180,
    ) -> Path:
        """Develop ``nef`` to a 16-bit sRGB TIFF and return the path written.

        ``width`` bounds the long edge; ``None`` keeps full size. The original
        NEF is only read, and an existing output is never replaced.
        """
        status = self.status()
        if not status.available:
            raise EngineError(status.detail)
        nef, output = Path(nef), Path(output)
        if not nef.is_file():
            raise EngineError(f"找不到照片：{nef}")
        if np3 is not None:
            try:
                valid = isinstance(parse_picture_control(np3), FlexibleProfile)
            except (PictureControlError, IndexError, ValueError) as error:
                raise EngineError(f"滤镜文件已损坏或格式不对：{error}") from error
            if not valid:
                raise EngineError("这个滤镜不是云创/灵活颜色格式")
        output.parent.mkdir(parents=True, exist_ok=True)

        with tempfile.TemporaryDirectory(prefix="z7colorlab-") as folder:
            work = Path(folder)
            if min(shutil.disk_usage(p).free for p in (work, output.parent)) < MIN_FREE_BYTES:
                raise EngineError("磁盘空间不足 2 GB，已停止")
            source, result, job = work / "input.NEF", work / "output.tif", work / "job.hyd"
            _copy(nef, source)
            lines = [f"InputFile={source}", f"OutputFile={result}"]
            if np3 is not None:
                sidecar = work / "sidecar.nksc"
                sidecar.write_text(build_sidecar(np3), encoding="utf-8")
                lines.append(f"SidecarFile={sidecar}")
            lines += ["Format=FileType_TIFF", "TiffOption=ColorType_RGB16", "JpegQuality=100"]
            if width is not None:
                lines += [f"ConvertWidth={width}", f"ConvertHeight={width}"]
            lines += [
                "ConvertTosRGB=1",
                "UsePreview=0",
                "ApplicationName=NX_Studio",
                f"DevelopColorMode={color_mode}",
                "UpScaleRawSize=0",
                "DynamicRange=0",
                "HeifOption=0",
                "IsUseRGBProfileInstead=0",
                "TaskTypeSet=0",
            ]
            job.write_text("\n".join(lines) + "\n", encoding="utf-8")
            try:
                process = subprocess.run(
                    [str(self.executable), "TCJ", str(job)],
                    capture_output=True,
                    text=True,
                    errors="replace",
                    timeout=timeout,
                )
            except subprocess.TimeoutExpired as error:
                raise EngineError(f"渲染超时（{timeout:g} 秒）：{nef.name}") from error
            if not result.is_file() or result.stat().st_size == 0:
                message = (process.stdout + process.stderr).strip()[-300:]
                raise EngineError(f"尼康引擎没有输出图片：{nef.name} {message}".strip())
            final = unique_path(output)
            shutil.move(result, final)
            return final
