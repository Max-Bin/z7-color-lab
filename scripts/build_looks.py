"""Measure every filter once with the bundled sample photo.

The app ships with these color tables, so previews are instant from the first start. It then
refines them with the user's own photos. Takes about an hour; run again to continue.
"""
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from z7colorlab.develop import develop, save_jpeg
from z7colorlab.library import FilterLibrary
from z7colorlab.looks import NEUTRAL, LookTables, table_name
from z7colorlab.nikon_engine import NikonEngine
from z7colorlab.previews import EngineSlots
from z7colorlab.traits import save_signatures


EXAMPLE = ROOT / "samples" / "Z7II-landscape.NEF"


def main() -> int:
    tables = LookTables(ROOT / "build" / "looks", NikonEngine(), EngineSlots())
    tables.prepare(ROOT / "samples" / "Z7-colorchecker.NEF")
    for name, recipe in (("example.jpg", NEUTRAL), ("example-camera.jpg", None)):
        if not (tables.folder / name).is_file():
            save_jpeg(tables.folder / name, develop(tables.engine, EXAMPLE, recipe, edge=720), quality=88)
    recipes = [item.path.read_bytes() for item in FilterLibrary(ROOT / "filters").entries()]
    waiting = [recipe for recipe in dict.fromkeys(recipes) if not tables.has(recipe)]
    started, failed = time.time(), 0

    def build(recipe):
        try:
            tables.build(recipe)
            return True
        except Exception as error:
            print("failed:", error, flush=True)
            return False

    with ThreadPoolExecutor(2) as pool:
        for number, worked in enumerate(pool.map(build, waiting), 1):
            failed += not worked
            if number % 50 == 0 or number == len(waiting):
                print(f"{number}/{len(waiting)} {time.time() - started:.0f} s", flush=True)
    save_signatures(tables.folder / "signatures.npz", {table_name(recipe): tables.table(recipe) for recipe in dict.fromkeys(recipes) if tables.has(recipe)})
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
