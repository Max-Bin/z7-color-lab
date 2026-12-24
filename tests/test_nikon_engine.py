import base64
import hashlib
import re
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock
from xml.sax.saxutils import unescape

from test_core import synthetic_flexible_np3
from z7colorlab import nikon_engine
from z7colorlab.nikon_engine import EngineError, NikonEngine, build_sidecar, unique_path

FAKE = """#!{python}
import pathlib, sys, time
mode = {mode!r}
job = dict(l.split("=", 1) for l in open(sys.argv[2], encoding="utf8").read().splitlines())
pathlib.Path({log!r}).write_text(open(sys.argv[2], encoding="utf8").read(), encoding="utf8")
if mode == "hang": time.sleep(30)
if mode == "silent": print("no license"); sys.exit(0)
assert pathlib.Path(job["InputFile"]).read_bytes() == b"raw bytes"
pathlib.Path(job["OutputFile"]).write_bytes(b"II*\\0" + b"x" * 100)
"""


class NikonEngineTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name) / "我的 照片"
        self.dir.mkdir()
        self.nef = self.dir / "大象 01.NEF"
        self.nef.write_bytes(b"raw bytes")
        self.log = self.dir / "job.log"
        self.out = self.dir / "成品" / "大象.tif"

    def engine(self, mode="ok"):
        exe = self.dir / "SaveProcess"
        exe.write_text(FAKE.format(python=sys.executable, mode=mode, log=str(self.log)), encoding="utf8")
        exe.chmod(0o755)
        return NikonEngine(exe)

    def test_sidecar_carries_the_exact_np3(self):
        np3 = synthetic_flexible_np3()
        text = unescape(build_sidecar(np3), {"&#xA;": "\n"})
        blob = re.search(r"<ExportData>(.*?)</ExportData>", text, re.S).group(1)
        self.assertEqual(base64.b64decode(blob), np3)
        self.assertIn(f"<ExportDataSize>{len(blob)}</ExportDataSize>", text)

    def test_render_with_chinese_and_spaces_keeps_nef(self):
        before = hashlib.sha256(self.nef.read_bytes()).hexdigest()
        result = self.engine().render(self.nef, synthetic_flexible_np3(), self.out, width=1200, color_mode=1)
        self.assertEqual(result, self.out)
        self.assertTrue(result.read_bytes().startswith(b"II*"))
        self.assertEqual(hashlib.sha256(self.nef.read_bytes()).hexdigest(), before)
        job = self.log.read_text(encoding="utf8")
        self.assertIn("ConvertWidth=1200", job)
        self.assertIn("DevelopColorMode=1", job)
        self.assertNotIn(f"InputFile={self.nef}", job)

    def test_the_engine_starts_without_forking(self):
        # Forking hangs in the packaged app: numpy's threads and fork wait for each other.
        with mock.patch("subprocess._fork_exec", side_effect=AssertionError("forked")):
            self.assertTrue(self.engine().render(self.nef, None, self.out).is_file())

    def test_existing_output_is_never_overwritten(self):
        self.out.parent.mkdir()
        self.out.write_bytes(b"mine")
        result = self.engine().render(self.nef, None, self.out)
        self.assertEqual(result.name, "大象-2.tif")
        self.assertEqual(self.out.read_bytes(), b"mine")
        self.assertEqual(unique_path(self.out).name, "大象-3.tif")

    def test_bad_np3_is_rejected_before_rendering(self):
        good = synthetic_flexible_np3()
        for bad in (b"not a picture control", good[:-9]):
            with self.assertRaisesRegex(EngineError, "filter"):
                self.engine().render(self.nef, bad, self.out)
        self.assertFalse(self.log.exists())

    def test_missing_program(self):
        engine = NikonEngine(self.dir / "nothing")
        self.assertFalse(engine.status().available)
        self.assertIn("NX Studio", engine.status().detail)
        with self.assertRaisesRegex(EngineError, "NX Studio"):
            engine.render(self.nef, None, self.out)

    def test_missing_nef(self):
        with self.assertRaisesRegex(EngineError, "cannot be found"):
            self.engine().render(self.dir / "x.NEF", None, self.out)

    def test_no_output_and_timeout_leave_nothing(self):
        with self.assertRaisesRegex(EngineError, "no license"):
            self.engine("silent").render(self.nef, None, self.out)
        with self.assertRaisesRegex(EngineError, "did not finish"):
            self.engine("hang").render(self.nef, None, self.out, timeout=1)
        self.assertFalse(self.out.exists())

    def test_low_disk_space_stops(self):
        usage = mock.Mock(free=nikon_engine.MIN_FREE_BYTES - 1)
        with mock.patch.object(nikon_engine.shutil, "disk_usage", return_value=usage):
            with self.assertRaisesRegex(EngineError, "disk space"):
                self.engine().render(self.nef, None, self.out)


if __name__ == "__main__":
    unittest.main()
