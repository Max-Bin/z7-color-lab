import json
import re
import unittest
from html.parser import HTMLParser
from pathlib import Path

SOURCE = Path(__file__).resolve().parents[1] / "src" / "z7colorlab"
WEB = SOURCE / "studio_web"
SPOKEN = ("studio.py", "library.py", "export_queue.py", "nikon_engine.py", "develop.py", "matching.py", "match_desk.py", "lightroom.py", "preset_desk.py")


class Page(HTMLParser):
    def __init__(self):
        super().__init__()
        self.texts = set()

    def handle_starttag(self, tag, attributes):
        self.texts |= {value for name, value in attributes if name in ("title", "placeholder", "aria-label", "alt") and value}

    def handle_data(self, data):
        self.texts.add(data.strip())


def page_texts():
    page = Page()
    page.feed((WEB / "index.html").read_text("utf-8").split("<body>")[1])
    script = (WEB / "studio.js").read_text("utf-8")
    texts = page.texts | set(re.findall(r"\bt\((?:\w+ \? )?'([^']+)'", script)) | set(re.findall(r"\bt\(\w+ \? '[^']+' : '([^']+)'", script))
    for one, many in re.findall(r"count\([^,]+, '([^']+)', '([^']+)'\)", script):
        texts |= {one, many}
    texts |= set(re.findall(r"'[^'a-z]+': '([^']+)'", script[script.index("const FOLDERS") : script.index("function folderName")]))
    return texts - {"", "JPEG", "100", "Z7 Color Lab"}


def program_texts():
    found = set()
    for name in SPOKEN:
        code = (SOURCE / name).read_text("utf-8")
        for kind in (r"(?:ValueError|EngineError)\(", r"\.pause\(", r"self\.notice = ", r'\{"error": ', r'EngineStatus\(False, "", '):
            found |= set(re.findall(kind + r'f?"([^"]+)"', code))
    return {re.sub(r"\{(?:\w+\.)?(\w+)[^}]*\}", r"{\1}", text) for text in found}


class LanguageTests(unittest.TestCase):
    def test_every_language_has_every_text(self):
        texts = page_texts() | program_texts()
        self.assertGreater(len(texts), 90)
        files = list((WEB / "languages").glob("*.json"))
        self.assertTrue(files)
        for path in files:
            words = json.loads(path.read_text("utf-8"))
            with self.subTest(language=path.stem):
                self.assertEqual(sorted(texts - set(words)), [])
                for text, translation in words.items():
                    self.assertEqual(sorted(re.findall(r"\{\w+\}", text)), sorted(re.findall(r"\{\w+\}", translation)), text)

    def test_the_code_itself_is_english(self):
        for name in (*SPOKEN, "looks.py", "chart.py", "studio_web/index.html"):
            code = (SOURCE / name).read_text("utf-8").replace("0-我导入的", "").replace("0-我仿的色", "")
            self.assertNotRegex(code, "[\u4e00-\u9fff]", name)
