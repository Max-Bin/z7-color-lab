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
import struct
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
    if subprocess.run(["/bin/cp", "-c", str(source), str(target)], capture_output=True, close_fds=False).returncode:
        shutil.copyfile(source, target)


def _entries(file, offset: int, base: int, order: str) -> dict[int, tuple[int, int]]:
    """tag -> (value or offset, position of the value) of one directory in a NEF"""
    file.seek(offset)
    count = min(struct.unpack(order + "H", file.read(2))[0], 512)
    data = file.read(12 * count)
    found = {}
    for index in range(count):
        tag, _, _, value = struct.unpack_from(order + "HHII", data, 12 * index)
        found[tag] = (value + base, offset + 2 + 12 * index + 8)
    return found


def lighting_mark(nef: Path) -> Optional[int]:
    """Where a NEF says that Active D-Lighting was on; None if it was off or the camera has none."""
    try:
        with Path(nef).open("rb") as file:
            order = {b"II": "<", b"MM": ">"}[file.read(2)]
            file.seek(4)
            main = _entries(file, struct.unpack(order + "I", file.read(4))[0], 0, order)
            notes = _entries(file, main[0x8769][0], 0, order)[0x927C][0]
            file.seek(notes)
            if file.read(6) != b"Nikon\0":
                return None
            base = notes + 10
            file.seek(base)
            order = {b"II": "<", b"MM": ">"}[file.read(2)]
            file.seek(base + 4)
            position = _entries(file, base + struct.unpack(order + "I", file.read(4))[0], base, order)[0x22][1]
            file.seek(position)
            return position if any(file.read(2)) else None
    except (OSError, KeyError, struct.error):
        return None


class NikonEngine:
    def __init__(self, executable: Path = SAVE_PROCESS):
        self.executable = Path(executable)

    def status(self) -> EngineStatus:
        if not os.access(self.executable, os.X_OK):
            return EngineStatus(False, "", "NX Studio was not found. Install it and sign in with your Nikon ID, then open Z7 Color Lab again")
        version = ""
        try:
            with (self.executable.parent.parent / "Info.plist").open("rb") as stream:
                version = str(plistlib.load(stream).get("CFBundleShortVersionString", ""))
        except (OSError, plistlib.InvalidFileException):
            pass
        return EngineStatus(True, version, f"NX Studio {version}".strip())

    def render(
        self,
        nef: Path,
        np3: Optional[bytes],
        output: Path,
        width: Optional[int] = None,
        color_mode: int = 0,
        timeout: float = 180,
        lighting: bool = True,
    ) -> Path:
        """Develop ``nef`` to a 16-bit sRGB TIFF and return the path written.

        ``width`` bounds the long edge; ``None`` keeps full size. Without ``lighting``
        the photo is developed as if Active D-Lighting had been off in the camera. The original
        NEF is only read, and an existing output is never replaced.
        """
        status = self.status()
        if not status.available:
            raise EngineError(status.detail)
        nef, output = Path(nef), Path(output)
        if not nef.is_file():
            raise EngineError(f"The photo cannot be found: {nef}")
        if np3 is not None:
            try:
                valid = isinstance(parse_picture_control(np3), FlexibleProfile)
            except (PictureControlError, IndexError, ValueError) as error:
                raise EngineError("This filter file is damaged or has the wrong format") from error
            if not valid:
                raise EngineError("This filter is not a Flexible Color recipe")
        output.parent.mkdir(parents=True, exist_ok=True)

        with tempfile.TemporaryDirectory(prefix="z7colorlab-") as folder:
            work = Path(folder)
            if min(shutil.disk_usage(p).free for p in (work, output.parent)) < MIN_FREE_BYTES:
                raise EngineError("Less than 2 GB of disk space is left")
            source, result, job = work / "input.NEF", work / "output.tif", work / "job.hyd"
            _copy(nef, source)
            mark = None if lighting else lighting_mark(source)
            if mark:
                with source.open("r+b") as copy:
                    copy.seek(mark)
                    copy.write(bytes(2))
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
                    stdin=subprocess.DEVNULL,
                    close_fds=False,  # so Python does not fork, which can hang while numpy's threads work
                )
            except subprocess.TimeoutExpired as error:
                raise EngineError(f"NX Studio did not finish within {timeout:g} seconds: {nef.name}") from error
            if not result.is_file() or result.stat().st_size == 0:
                message = (process.stdout + process.stderr).strip()[-300:]
                detail = f"{nef.name} {message}".strip()
                raise EngineError(f"NX Studio produced no image: {detail}")
            final = unique_path(output)
            shutil.move(result, final)
            return final
