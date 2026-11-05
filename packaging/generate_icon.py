"""Draw the app mark (gradient tile, white folder, sparkle) at Windows icon sizes."""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from smart_sorter.ui_glass import brand_mark  # noqa: E402

image = brand_mark(232, "#7c5cff", "#3fa9f5", margin=12)
directory = ROOT / "smart_sorter" / "assets"
directory.mkdir(parents=True, exist_ok=True)
image.save(directory / "organizer.ico", sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])
