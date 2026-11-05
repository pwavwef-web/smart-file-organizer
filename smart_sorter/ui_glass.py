"""Pixel work for the glass look: rounded panels, glows, the aurora backdrop.

Tk can't blur, round corners or blend translucent shapes on its own, so the
shapes are drawn with Pillow (supersampled for smooth edges) and handed to Tk
as PNG photo images, which keep their alpha channel.
"""
from __future__ import annotations

import base64
import io
import math
import os
import tkinter as tk
from typing import Iterable, Sequence

from PIL import Image, ImageChops, ImageDraw, ImageFilter

RGBA = tuple[int, int, int, int]
Box = tuple[float, float, float, float]

SUPERSAMPLE = 3


# ------------------------------------------------------------------ colours
def rgb(color: str) -> tuple[int, int, int]:
    value = color.lstrip("#")
    return int(value[0:2], 16), int(value[2:4], 16), int(value[4:6], 16)


def rgba(color: str, alpha: float = 1.0) -> RGBA:
    return (*rgb(color), max(0, min(255, int(round(alpha * 255)))))


def hex_color(value: Sequence[float]) -> str:
    return "#" + "".join(f"{max(0, min(255, int(round(part)))):02x}" for part in value[:3])


def mix(a: str, b: str, t: float) -> str:
    """Blend two hex colours; t=0 gives a, t=1 gives b."""
    first, second = rgb(a), rgb(b)
    return hex_color([x + (y - x) * t for x, y in zip(first, second)])


# ------------------------------------------------------------- Tk handoff
def _store(master: tk.Misc) -> dict[str, tk.PhotoImage]:
    root = master._root()  # one store per Tk interpreter, gone with the window
    store = getattr(root, "_sorter_images", None)
    if store is None:
        store = {}
        setattr(root, "_sorter_images", store)
    return store


def _png(image: Image.Image) -> bytes:
    if image.mode == "RGB":  # opaque: raw PPM is quicker to hand over than PNG
        return f"P6 {image.width} {image.height} 255 ".encode("ascii") + image.tobytes()
    buffer = io.BytesIO()
    image.save(buffer, "PNG", compress_level=1)
    return base64.b64encode(buffer.getvalue())


def flatten(image: Image.Image, surface: str) -> Image.Image:
    """Blend a transparent image onto the colour it will sit on.

    Tk draws opaque photos with a plain copy; anything with partial alpha is
    blended pixel by pixel on every redraw, which is slow for big shapes.
    """
    base = Image.new("RGBA", image.size, rgba(surface))
    base.alpha_composite(image)
    return base.convert("RGB")


def stretch(image: Image.Image, border: tuple[int, int, int, int], size: tuple[int, int]) -> Image.Image:
    """Grow a nine-slice image by repeating its middle row and column.

    Tk tiles the middle of an image element one copy at a time, so a roomy
    middle means a handful of copies instead of thousands.
    """
    left, top, right, bottom = border
    width, height = image.size
    target_w, target_h = max(size[0], width), max(size[1], height)
    middle_w, middle_h = target_w - left - right, target_h - top - bottom
    columns = Image.new(image.mode, (target_w, height))
    columns.paste(image.crop((0, 0, left, height)), (0, 0))
    columns.paste(image.crop((left, 0, width - right, height)).resize((middle_w, height), Image.NEAREST), (left, 0))
    columns.paste(image.crop((width - right, 0, width, height)), (target_w - right, 0))
    result = Image.new(image.mode, (target_w, target_h))
    result.paste(columns.crop((0, 0, target_w, top)), (0, 0))
    result.paste(columns.crop((0, top, target_w, height - bottom)).resize((target_w, middle_h), Image.NEAREST), (0, top))
    result.paste(columns.crop((0, height - bottom, target_w, height)), (0, target_h - bottom))
    return result


def photo(master: tk.Misc, image: Image.Image, key: str | None = None) -> tk.PhotoImage:
    """A Tk photo of a Pillow image.

    With a key the same PhotoImage is reused and refilled, so ttk elements and
    canvas items that show it pick up a new theme without being rebuilt.
    """
    data = _png(image)
    if key is None:
        return tk.PhotoImage(master=master, data=data)
    store = _store(master)
    existing = store.get(key)
    if existing is not None:
        try:
            existing.blank()
            existing.configure(width=0, height=0, data=data)
            return existing
        except tk.TclError:
            pass
    created = tk.PhotoImage(master=master, data=data)
    store[key] = created
    return created


# ------------------------------------------------------------------ shapes
def _mask(size: tuple[int, int], box: Box, radius: float, *, ellipse: bool = False) -> Image.Image:
    """An anti-aliased rounded-rectangle (or ellipse) coverage mask."""
    ss = SUPERSAMPLE
    width, height = size
    mask = Image.new("L", (width * ss, height * ss), 0)
    draw = ImageDraw.Draw(mask)
    x0, y0, x1, y1 = box
    scaled = (x0 * ss, y0 * ss, x1 * ss - 1, y1 * ss - 1)
    if ellipse:
        draw.ellipse(scaled, fill=255)
    else:
        draw.rounded_rectangle(scaled, max(0.0, radius * ss), fill=255)
    return mask.resize(size, Image.LANCZOS)


def _vertical(size: tuple[int, int], top: RGBA, bottom: RGBA) -> Image.Image:
    width, height = size
    ramp = Image.linear_gradient("L").resize((max(1, width), max(1, height)), Image.BILINEAR)
    return Image.composite(Image.new("RGBA", size, bottom), Image.new("RGBA", size, top), ramp)


def _diagonal(size: tuple[int, int], first: RGBA, second: RGBA) -> Image.Image:
    width, height = size
    side = max(width, height) * 2
    ramp = Image.linear_gradient("L").rotate(45, resample=Image.BICUBIC, expand=True)
    ramp = ramp.resize((side, side), Image.BILINEAR).crop(
        ((side - width) // 2, (side - height) // 2, (side - width) // 2 + width, (side - height) // 2 + height))
    return Image.composite(Image.new("RGBA", size, first), Image.new("RGBA", size, second), ramp)


def _with_alpha(layer: Image.Image, mask: Image.Image) -> Image.Image:
    alpha = ImageChops.multiply(layer.getchannel("A"), mask)
    layer = layer.copy()
    layer.putalpha(alpha)
    return layer


def panel(size: tuple[int, int], radius: float, fill: RGBA | tuple[RGBA, RGBA], *,
          margin: tuple[float, float, float, float] = (0, 0, 0, 0),
          border: RGBA | tuple[RGBA, RGBA] | None = None, border_width: float = 1.0,
          shadow: RGBA | None = None, shadow_blur: float = 0.0, shadow_offset: tuple[float, float] = (0, 0),
          glow: tuple[RGBA, float, float, float] | None = None) -> Image.Image:
    """A rounded panel on a transparent canvas.

    ``fill`` and ``border`` take one colour or a (top, bottom) pair for a
    vertical gradient — a brighter top edge is what reads as glass. ``glow`` is
    (colour, centre-x, centre-y, radius) in fractions of the panel, a soft
    light spot clipped to the shape. The shape sits inside ``margin``, which
    leaves room for the shadow.
    """
    width, height = size
    left, top, right, bottom = margin
    box = (left, top, width - right, height - bottom)
    image = Image.new("RGBA", size, (0, 0, 0, 0))
    if shadow is not None and shadow[3]:
        dx, dy = shadow_offset
        shape = _mask(size, (box[0] + dx, box[1] + dy, box[2] + dx, box[3] + dy), radius)
        if shadow_blur:
            shape = shape.filter(ImageFilter.GaussianBlur(shadow_blur))
        layer = Image.new("RGBA", size, shadow[:3] + (255,))
        layer.putalpha(shape.point(lambda value: value * shadow[3] // 255))
        image = Image.alpha_composite(image, layer)
    outer = _mask(size, box, radius)
    inset = border_width if border is not None else 0
    inner = _mask(size, (box[0] + inset, box[1] + inset, box[2] - inset, box[3] - inset), max(0.0, radius - inset)) \
        if inset else outer
    fills = fill if isinstance(fill[0], tuple) else (fill, fill)  # type: ignore[index]
    body = _vertical(size, fills[0], fills[1])  # type: ignore[arg-type]
    if glow is not None:
        color, gx, gy, reach = glow
        spot = radial(int(max(width, height) * reach * 2), color)
        paste_centered(body, spot, width * gx, height * gy)
    image = Image.alpha_composite(image, _with_alpha(body, inner))
    if border is not None:
        edges = border if isinstance(border[0], tuple) else (border, border)  # type: ignore[index]
        ring = ImageChops.subtract(outer, inner)
        image = Image.alpha_composite(image, _with_alpha(_vertical(size, edges[0], edges[1]), ring))  # type: ignore[arg-type]
    return image


def paste_centered(base: Image.Image, spot: Image.Image, cx: float, cy: float) -> None:
    layer = Image.new("RGBA", base.size, (0, 0, 0, 0))
    layer.paste(spot, (int(cx - spot.width / 2), int(cy - spot.height / 2)))
    base.alpha_composite(layer)


def radial(diameter: int, color: RGBA, *, softness: float = 2.2) -> Image.Image:
    """A soft round light: full colour in the middle fading to nothing."""
    diameter = max(2, diameter)
    small = 96
    # radial_gradient is 0 in the middle and 255 in the corners, so the inscribed
    # circle sits at about 181; the fade has to reach nothing there.
    lut = []
    for value in range(256):
        distance = min(1.0, value / 181)
        lut.append(int(color[3] * (1 - distance) ** softness))
    falloff = Image.radial_gradient("L").resize((small, small), Image.BILINEAR)
    alpha = falloff.point(lut).resize((diameter, diameter), Image.BICUBIC)
    layer = Image.new("RGBA", (diameter, diameter), color[:3] + (255,))
    layer.putalpha(alpha)
    return layer


def ring(size: int, width: float, color: RGBA) -> Image.Image:
    outer = _mask((size, size), (0, 0, size, size), 0, ellipse=True)
    inner = _mask((size, size), (width, width, size - width, size - width), 0, ellipse=True)
    layer = Image.new("RGBA", (size, size), color[:3] + (255,))
    layer.putalpha(ImageChops.multiply(ImageChops.subtract(outer, inner), Image.new("L", (size, size), color[3])))
    return layer


def orb(diameter: int, first: str, second: str, *, glow: float = 0.0, margin: int = 0) -> Image.Image:
    """A glossy gradient disc — icon badges, the live dot, the brand mark."""
    size = diameter + margin * 2
    image = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    if glow:
        halo = radial(int(diameter * 1.9), rgba(first, glow))
        image.alpha_composite(halo, ((size - halo.width) // 2, (size - halo.height) // 2 + max(1, diameter // 12)))
    box = (margin, margin, margin + diameter, margin + diameter)
    body = _diagonal((size, size), rgba(first), rgba(second))
    image = Image.alpha_composite(image, _with_alpha(body, _mask((size, size), box, 0, ellipse=True)))
    shine = _mask((size, size), (margin + diameter * 0.18, margin + diameter * 0.06,
                                 margin + diameter * 0.82, margin + diameter * 0.52), 0, ellipse=True)
    highlight = Image.new("RGBA", (size, size), (255, 255, 255, 255))
    highlight.putalpha(shine.point(lambda value: value * 52 // 255))
    return Image.alpha_composite(image, highlight)


def rounded_badge(size: int, radius: float, first: str, second: str, *, glow: float = 0.0, margin: int = 0) -> Image.Image:
    """Like orb, but a rounded square (the brand mark)."""
    full = size + margin * 2
    image = Image.new("RGBA", (full, full), (0, 0, 0, 0))
    if glow:
        halo = radial(int(size * 1.8), rgba(first, glow))
        image.alpha_composite(halo, ((full - halo.width) // 2, (full - halo.height) // 2 + max(1, size // 10)))
    box = (margin, margin, margin + size, margin + size)
    body = _diagonal((full, full), rgba(first), rgba(second))
    image = Image.alpha_composite(image, _with_alpha(body, _mask((full, full), box, radius)))
    shine = _mask((full, full), (margin + 1, margin + 1, margin + size - 1, margin + size * 0.55), radius)
    # The light fades out completely before the bottom of the shine, so no edge shows.
    highlight = Image.new("RGBA", (full, full), (255, 255, 255, 0))
    highlight.paste(_vertical((full, max(1, int(margin + size * 0.55))), (255, 255, 255, 70), (255, 255, 255, 0)), (0, 0))
    return Image.alpha_composite(image, _with_alpha(highlight, shine))


def star(draw: ImageDraw.ImageDraw, cx: float, cy: float, radius: float, fill: RGBA, *, waist: float = 0.28) -> None:
    """A four-point sparkle."""
    points = []
    for index in range(8):
        angle = math.pi / 4 * index - math.pi / 2
        reach = radius if index % 2 == 0 else radius * waist
        points.append((cx + math.cos(angle) * reach, cy + math.sin(angle) * reach))
    draw.polygon(points, fill=fill)


def brand_mark(size: int, first: str = "#7c5cff", second: str = "#3fa9f5", *, margin: int = 0,
               glow: float = 0.0) -> Image.Image:
    """The app mark: a gradient tile with a white folder and a sparkle."""
    image = rounded_badge(size, size * 0.3, first, second, glow=glow, margin=margin)
    ss = 4
    overlay = Image.new("RGBA", (image.width * ss, image.height * ss), (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay)
    o = margin * ss
    s = size * ss
    tab = [(o + s * 0.22, o + s * 0.36), (o + s * 0.22, o + s * 0.30), (o + s * 0.42, o + s * 0.30),
           (o + s * 0.48, o + s * 0.36)]
    draw.polygon(tab, fill=(255, 255, 255, 215))
    draw.rounded_rectangle((o + s * 0.22, o + s * 0.35, o + s * 0.78, o + s * 0.74), s * 0.06, fill=(255, 255, 255, 235))
    draw.rounded_rectangle((o + s * 0.22, o + s * 0.44, o + s * 0.78, o + s * 0.74), s * 0.06, fill=(255, 255, 255, 255))
    star(draw, o + s * 0.74, o + s * 0.27, s * 0.13, (255, 255, 255, 255))
    overlay = overlay.resize(image.size, Image.LANCZOS)
    return Image.alpha_composite(image, overlay)


def mascot(width: int, height: int, *, back: tuple[str, str], front: tuple[str, str], paper: str,
           line: str, face: str, shadow: RGBA) -> Image.Image:
    """The glassy folder friend that floats at the bottom of the sidebar."""
    ss = 4
    w, h = width * ss, height * ss
    image = Image.new("RGBA", (w, h), (0, 0, 0, 0))

    def layer_from(shape_draw, fill_image: Image.Image) -> None:
        mask = Image.new("L", (w, h), 0)
        shape_draw(ImageDraw.Draw(mask))
        image.alpha_composite(_with_alpha(fill_image, mask))

    floor = Image.new("L", (w, h), 0)
    ImageDraw.Draw(floor).ellipse((w * 0.2, h * 0.86, w * 0.8, h * 0.98), fill=255)
    floor = floor.filter(ImageFilter.GaussianBlur(w * 0.03))
    shade = Image.new("RGBA", (w, h), shadow[:3] + (255,))
    shade.putalpha(floor.point(lambda value: value * shadow[3] // 255))
    image.alpha_composite(shade)
    back_fill = _diagonal((w, h), rgba(back[0]), rgba(back[1]))
    layer_from(lambda d: (d.rounded_rectangle((w * 0.1, h * 0.12, w * 0.46, h * 0.3), w * 0.05, fill=255),
                          d.rounded_rectangle((w * 0.1, h * 0.2, w * 0.9, h * 0.82), w * 0.08, fill=255)), back_fill)
    sheet = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    sd = ImageDraw.Draw(sheet)
    sd.rounded_rectangle((w * 0.24, h * 0.06, w * 0.78, h * 0.62), w * 0.04, fill=rgba(paper))
    sd.rounded_rectangle((w * 0.32, h * 0.17, w * 0.66, h * 0.205), w * 0.02, fill=rgba(line))
    sd.rounded_rectangle((w * 0.32, h * 0.26, w * 0.7, h * 0.295), w * 0.02, fill=rgba(line))
    sheet = sheet.rotate(-7, resample=Image.BICUBIC, center=(w * 0.5, h * 0.4))
    image.alpha_composite(sheet)
    front_fill = _diagonal((w, h), rgba(front[0], 0.92), rgba(front[1], 0.92))
    layer_from(lambda d: d.rounded_rectangle((w * 0.06, h * 0.36, w * 0.94, h * 0.86), w * 0.09, fill=255), front_fill)
    gloss = Image.new("L", (w, h), 0)
    ImageDraw.Draw(gloss).rounded_rectangle((w * 0.1, h * 0.385, w * 0.9, h * 0.47), w * 0.05, fill=70)
    shine = Image.new("RGBA", (w, h), (255, 255, 255, 255))
    shine.putalpha(gloss)
    image.alpha_composite(shine)
    fd = ImageDraw.Draw(image)
    fd.ellipse((w * 0.36, h * 0.58, w * 0.42, h * 0.645), fill=rgba(face))
    fd.ellipse((w * 0.58, h * 0.58, w * 0.64, h * 0.645), fill=rgba(face))
    fd.arc((w * 0.43, h * 0.6, w * 0.57, h * 0.73), 20, 160, fill=rgba(face), width=max(2, int(w * 0.022)))
    fd.ellipse((w * 0.28, h * 0.655, w * 0.34, h * 0.69), fill=rgba("#ff8fb8", 0.55))
    fd.ellipse((w * 0.66, h * 0.655, w * 0.72, h * 0.69), fill=rgba("#ff8fb8", 0.55))
    return image.resize((width, height), Image.LANCZOS)


def aurora(width: int, height: int, top: str, bottom: str,
           blobs: Iterable[tuple[float, float, float, str, float]], *, seed: int = 7) -> Image.Image:
    """A soft multi-colour backdrop. Blobs are (x, y, radius, colour, alpha):
    x and radius are fractions of the width, y a fraction of the height."""
    width, height = max(2, width), max(2, height)
    base = _vertical((width, height), rgba(top), rgba(bottom))
    for x, y, radius, color, alpha in blobs:
        diameter = int(width * radius * 2)
        spot = radial(diameter, rgba(color, alpha), softness=1.7)
        paste_centered(base, spot, width * x, height * y)
    noise = Image.effect_noise((width, height), 10).point(lambda value: 128 + (value - 128) // 6)
    grain = Image.merge("RGB", (noise, noise, noise))
    flat = base.convert("RGB")
    return ImageChops.add(flat, grain, 1.0, -128)


# ------------------------------------------------------------- window chrome
def _colorref(color: str) -> int:
    red, green, blue = rgb(color)
    return red | (green << 8) | (blue << 16)


def style_window(window: tk.Misc, *, dark: bool, caption: str | None = None, text: str | None = None,
                 border: str | None = None, corners: bool = True) -> None:
    """Windows 11 chrome: dark title bar, caption colours, rounded corners.

    Older Windows quietly ignores the attributes it doesn't know.
    """
    if os.name != "nt":
        return
    try:
        import ctypes

        window.update_idletasks()
        hwnd = ctypes.windll.user32.GetParent(window.winfo_id()) or window.winfo_id()

        def put(attribute: int, value: int) -> None:
            data = ctypes.c_int(value)
            ctypes.windll.dwmapi.DwmSetWindowAttribute(hwnd, attribute, ctypes.byref(data), ctypes.sizeof(data))

        put(20, 1 if dark else 0)  # DWMWA_USE_IMMERSIVE_DARK_MODE
        if corners:
            put(33, 2)  # DWMWA_WINDOW_CORNER_PREFERENCE = round
        if caption:
            put(35, _colorref(caption))
        if text:
            put(36, _colorref(text))
        if border:
            put(34, _colorref(border))
    except (AttributeError, OSError, tk.TclError):
        pass
