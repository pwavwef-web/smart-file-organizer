"""Draw the app's simple folder mark at Windows icon sizes."""
from pathlib import Path
from PIL import Image, ImageDraw

image = Image.new("RGBA", (256, 256), (0, 0, 0, 0))
draw = ImageDraw.Draw(image)
draw.rounded_rectangle((5, 5, 251, 251), radius=58, fill="#e1f0df")
draw.polygon(((37, 85), (37, 62), (106, 62), (125, 83), (221, 83), (221, 211), (37, 211)), fill="#dfb35c")
draw.rounded_rectangle((63, 45, 181, 155), radius=8, fill="#fffaf2")
draw.line((82, 68, 159, 68), fill="#c8d9c3", width=7)
draw.line((82, 89, 159, 89), fill="#c8d9c3", width=7)
draw.polygon(((28, 108), (230, 108), (211, 216), (47, 216)), fill="#f7cf78")
draw.ellipse((93, 143, 103, 154), fill="#685b40")
draw.ellipse((157, 143, 167, 154), fill="#685b40")
draw.arc((113, 151, 148, 181), 10, 170, fill="#685b40", width=4)
draw.polygon(((212, 30), (217, 45), (232, 50), (217, 55), (212, 70), (207, 55), (192, 50), (207, 45)), fill="#eb765c")
directory = Path(__file__).resolve().parents[1] / "smart_sorter" / "assets"
directory.mkdir(parents=True, exist_ok=True)
image.save(directory / "organizer.ico", sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])
