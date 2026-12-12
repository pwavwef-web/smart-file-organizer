"""Colour palettes, fonts, icons and ttk styles for the desktop app.

The look is "aurora glass": a soft colour wash in the sidebar, frosted panels
with a bright top edge, pill buttons and rounded fields. Tk has no rounded
corners, so every rounded thing here is a Pillow-drawn image element.
"""
from __future__ import annotations

import os
import tkinter as tk
from pathlib import Path
from tkinter import font as tkfont
from tkinter import ttk

from PIL import Image, ImageDraw

from . import ui_glass as glass


# ------------------------------------------------------------------ fonts
def _font_installed(*files: str) -> bool:
    folders = [Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts"]
    local = os.environ.get("LOCALAPPDATA")
    if local:
        folders.append(Path(local) / "Microsoft" / "Windows" / "Fonts")
    return any((folder / name).exists() for folder in folders for name in files)


_VARIABLE = _font_installed("SegUIVar.ttf")
FONT = "Segoe UI Variable Text" if _VARIABLE else "Segoe UI"
FONT_SEMI = "Segoe UI Variable Text Semibold" if _VARIABLE else "Segoe UI Semibold"
DISPLAY = "Segoe UI Variable Display Semib" if _VARIABLE else "Segoe UI Semibold"
NUMERIC = "Bahnschrift SemiBold" if _font_installed("bahnschrift.ttf") else DISPLAY
EYEBROW = NUMERIC  # small all-caps labels
# Symbols live here; asking Segoe UI for them makes Tk search every font (slow).
SYMBOL_FONT = "Segoe UI Symbol"
ICON_FONT = ("Segoe Fluent Icons" if _font_installed("SegoeIcons.ttf")
             else "Segoe MDL2 Assets" if _font_installed("segmdl2.ttf") else "")

# Fluent glyph, then a Segoe UI Symbol stand-in (also used when there's no Fluent glyph).
ICONS: dict[str, tuple[str, str]] = {
    "plan": ("\ue9d5", "▤"), "activity": ("\ue81c", "↻"), "folders": ("\ue8b7", "⧉"),
    "insights": ("\ue9d2", "▥"), "rules": ("\ue7c1", "⚑"), "settings": ("\ue713", "⚙"), "about": ("\ue946", "ⓘ"),
    "files": ("\ue8a5", "▤"), "tag": ("\ue8ec", "◆"), "selected": ("\ue73a", "☑"), "size": ("\ue7b8", "▣"),
    "groups": ("\ue7c4", "⧉"), "fold": ("\ue8da", "↘"), "move": ("\ue8ab", "⇄"), "kept": ("\ue930", "✓"),
    "batches": ("\ue81e", "≡"), "undo": ("\ue7a7", "↶"), "star": ("\ue734", "★"),
    "sun": ("\ue706", "☀"), "moon": ("\ue708", "☾"), "bolt": ("\ue945", "ϟ"), "close": ("\ue711", "✕"),
    "check": ("\ue73e", "✓"), "good": ("\ue930", "✓"), "warn": ("\ue7ba", "!"), "bad": ("\ue783", "✕"),
    "off": ("", "○"), "keyboard": ("\ue765", "⌨"), "power": ("\ue7e8", "⏻"), "spark": ("", "✦"),
    "search": ("\ue721", "⌕"),
    "storage": ("\ueda2", "▦"), "copies": ("\ue8c8", "⧉"), "clock": ("\ue823", "◷"), "recycle": ("\ue74d", "♻"),
    "pie": ("\ueb05", "◔"),
}


def icon(name: str) -> tuple[str, str]:
    """(text, font family) for a named icon."""
    glyph, fallback = ICONS[name]
    return (glyph, ICON_FONT) if glyph and ICON_FONT else (fallback, SYMBOL_FONT)


def mono_font(root: tk.Misc) -> str:
    try:
        families = set(tkfont.families(root))
    except tk.TclError:
        return "Consolas"
    return "Cascadia Mono" if "Cascadia Mono" in families else "Consolas"


# --------------------------------------------------------------- palettes
LIGHT: dict[str, str] = {
    "mode": "light",
    "bg": "#f4f5fb", "card": "#ffffff", "ink": "#181a2c", "muted": "#5d6280", "faint": "#9ca1bb",
    "sidebar": "#eef0fd", "sidebar_ink": "#1c1a45", "sidebar_muted": "#5c5f87",
    "nav_hover": "#ffffff", "nav_active": "#ffffff",
    "accent": "#6b4ef6", "accent_active": "#5a3ce8", "accent_ink": "#ffffff", "accent2": "#3d8bfd",
    "accent_soft": "#efebff", "accent_text": "#5b3fe4",
    "mint": "#10b47c", "mint_active": "#0b9f6c", "mint_ink": "#ffffff",
    "button": "#f3f4fa", "button_active": "#e9ebf7", "button_edge": "#dfe2ef",
    "disabled": "#f1f2f7", "disabled_ink": "#a6aac2",
    "field": "#f8f9fd", "border": "#e0e3ef", "edge": "#e4e7f2", "edge_top": "#ffffff",
    "soft": "#f5f6fb", "soft_ink": "#4b5070",
    "row_alt": "#fafbfe", "selected": "#ece8ff", "selected_ink": "#2a1b86",
    "heading": "#ffffff", "heading_ink": "#868ba6",
    "status_bg": "#ece8ff", "status_ink": "#4a32c8", "trough": "#e8eaf3",
    "stat1": "#7c5cff", "stat2": "#0ab5d6", "stat3": "#ec4899", "stat4": "#f59e0b",
    "stat_ink": "#181a2c", "stat_label": "#71768f",
    "low": "#fff7e3", "dup_ink": "#a0a5bd", "moved": "#e4f7ee", "moved_ink": "#0b7a52",
    "failed": "#ffe6ea", "failed_ink": "#c42150",
    "toast": "#1b1c30", "toast_ink": "#ffffff", "toast_muted": "#b9bbd6", "toast_action": "#b8a6ff",
    "toast_edge": "#34365a",
    "spark": "#7c5cff", "spark2": "#3d8bfd",
    "warn": "#c96a00", "good": "#0d9f6a",
    "shadow": "#262a55", "shadow_alpha": "0.08",
    "glass": "#ffffff", "glass_alpha": "0.70", "glass_hover": "0.38", "glass_edge": "#ffffff", "glass_edge_alpha": "1.0",
    "aurora_top": "#f2efff", "aurora_bottom": "#e8f1ff",
    "aurora1": "#b49dff", "aurora2": "#8ccfff", "aurora3": "#ffb0d6", "aurora4": "#9ef0d6", "aurora_alpha": "0.8",
    "divider": "#e2e4f3", "caption": "#f4f5fb",
    "blob": "#e9e5ff", "folder_back": "#7c5cff", "folder_back2": "#4f7dff", "folder_front": "#a48bff",
    "folder_front2": "#62b5ff", "paper": "#ffffff", "paper_line": "#cfc6ff", "face": "#ffffff",
}

DARK: dict[str, str] = {
    "mode": "dark",
    "bg": "#0f1020", "card": "#171930", "ink": "#ecebfb", "muted": "#a2a5c6", "faint": "#6c7096",
    "sidebar": "#0b0c19", "sidebar_ink": "#efedff", "sidebar_muted": "#a3a2cb",
    "nav_hover": "#1d1f3a", "nav_active": "#25284a",
    "accent": "#7b61ff", "accent_active": "#8e78ff", "accent_ink": "#ffffff", "accent2": "#3d8bfd",
    "accent_soft": "#25204d", "accent_text": "#b3a4ff",
    "mint": "#12a978", "mint_active": "#18bd88", "mint_ink": "#ffffff",
    "button": "#21233d", "button_active": "#2a2d4c", "button_edge": "#2f3254",
    "disabled": "#1b1d33", "disabled_ink": "#5e6288",
    "field": "#12142a", "border": "#2a2d4a", "edge": "#252845", "edge_top": "#3a3e6a",
    "soft": "#1c1e37", "soft_ink": "#c6c8e6",
    "row_alt": "#1a1c34", "selected": "#2e2866", "selected_ink": "#f0ecff",
    "heading": "#171930", "heading_ink": "#8d90b6",
    "status_bg": "#231f4a", "status_ink": "#c4b8ff", "trough": "#25283f",
    "stat1": "#8b6cff", "stat2": "#22c3e6", "stat3": "#f0569e", "stat4": "#f7a823",
    "stat_ink": "#f2f1ff", "stat_label": "#9a9dc0",
    "low": "#2c2617", "dup_ink": "#6d7196", "moved": "#0f2a20", "moved_ink": "#6ee7b7",
    "failed": "#3a1625", "failed_ink": "#ff9fb7",
    "toast": "#24264a", "toast_ink": "#ffffff", "toast_muted": "#b4b6d8", "toast_action": "#c2b4ff",
    "toast_edge": "#3b3e6e",
    "spark": "#a48bff", "spark2": "#62b5ff",
    "warn": "#fbbf24", "good": "#34d399",
    "shadow": "#000000", "shadow_alpha": "0.42",
    "glass": "#ffffff", "glass_alpha": "0.10", "glass_hover": "0.05", "glass_edge": "#ffffff", "glass_edge_alpha": "0.18",
    "aurora_top": "#0e0b25", "aurora_bottom": "#071321",
    "aurora1": "#6a3cf2", "aurora2": "#1f6feb", "aurora3": "#b8257a", "aurora4": "#0e8f86", "aurora_alpha": "0.62",
    "divider": "#1d1f38", "caption": "#0f1020",
    "blob": "#1d1a3d", "folder_back": "#6d4dff", "folder_back2": "#3768f0", "folder_front": "#8f74ff",
    "folder_front2": "#4aa3ff", "paper": "#ebe8ff", "paper_line": "#a99dff", "face": "#ffffff",
}

CHART = ("#7c5cff", "#1fb6d1", "#f06595", "#f59f00", "#20c997", "#4c6ef5", "#ff8787", "#94a3b8")

PALETTES = {"light": LIGHT, "dark": DARK}


def palette(name: str) -> dict[str, str]:
    return PALETTES.get(name, LIGHT)


def alpha(c: dict[str, str], key: str) -> float:
    return float(c[key])


# ------------------------------------------------------------ image parts
def _ensure_element(style: ttk.Style, name: str, image: tk.PhotoImage, *specs: tuple, **options: object) -> None:
    if name not in style.element_names():
        style.element_create(name, "image", image, *specs, **options)


def _states(style: ttk.Style, name: str, images: dict[str, tk.PhotoImage], order: tuple[str, ...],
            **options: object) -> None:
    specs = tuple((state, images[state]) for state in order if state in images)
    _ensure_element(style, name, images["normal"], *specs, **options)


def _chevron(size: tuple[int, int], color: str, *, down: bool = True, weight: float = 1.6) -> Image.Image:
    ss = 4
    width, height = size
    image = Image.new("RGBA", (width * ss, height * ss), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    cx, cy = width * ss / 2, height * ss / 2
    arm = min(width, height) * ss * 0.2
    if down:
        points = [(cx - arm, cy - arm * 0.5), (cx, cy + arm * 0.5), (cx + arm, cy - arm * 0.5)]
    else:
        points = [(cx - arm * 0.5, cy - arm), (cx + arm * 0.5, cy), (cx - arm * 0.5, cy + arm)]
    draw.line(points, fill=glass.rgba(color), width=int(weight * ss), joint="curve")
    for x, y in (points[0], points[-1]):
        r = weight * ss / 2
        draw.ellipse((x - r, y - r, x + r, y + r), fill=glass.rgba(color))
    return image.resize(size, Image.LANCZOS)


def _check_box(size: int, c: dict[str, str], *, on: bool, hover: bool = False, disabled: bool = False) -> Image.Image:
    radius = size * 0.28
    if disabled:
        fill, edge = (glass.rgba(c["disabled_ink"]) if on else glass.rgba(c["disabled"])), glass.rgba(c["disabled_ink"], 0.6)
    elif on:
        fill = (glass.rgba(glass.mix(c["accent"], "#ffffff", 0.12)), glass.rgba(c["accent"]))
        edge = (glass.rgba(glass.mix(c["accent"], "#ffffff", 0.3)), glass.rgba(c["accent_active"]))
    else:
        fill = glass.rgba(c["field"])
        edge = glass.rgba(glass.mix(c["border"], c["accent"], 0.55 if hover else 0.18))
    image = glass.panel((size, size), radius, fill, border=edge, border_width=max(1.0, size / 14))
    if on:
        ss = 4
        mark = Image.new("RGBA", (size * ss, size * ss), (0, 0, 0, 0))
        points = [(size * ss * 0.27, size * ss * 0.52), (size * ss * 0.44, size * ss * 0.68),
                  (size * ss * 0.74, size * ss * 0.34)]
        ImageDraw.Draw(mark).line(points, fill=(255, 255, 255, 255), width=int(size * ss * 0.12), joint="curve")
        image = Image.alpha_composite(image, mark.resize((size, size), Image.LANCZOS))
    return image


def _radio(size: int, c: dict[str, str], *, on: bool, hover: bool = False, disabled: bool = False) -> Image.Image:
    image = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    if on and not disabled:
        image = glass.orb(size, glass.mix(c["accent"], "#ffffff", 0.1), c["accent_active"])
        dot = int(size * 0.38)
        inner = Image.new("RGBA", (size, size), (0, 0, 0, 0))
        inner.alpha_composite(glass.orb(dot, "#ffffff", "#f1efff"), ((size - dot) // 2, (size - dot) // 2))
        return Image.alpha_composite(image, inner)
    edge = c["disabled_ink"] if disabled else glass.mix(c["border"], c["accent"], 0.55 if hover else 0.18)
    image.alpha_composite(glass.orb(size, edge, edge))
    inset = max(1, round(size / 12))
    fill = c["disabled"] if disabled else c["field"]
    image.alpha_composite(glass.orb(size - inset * 2, fill, fill), (inset, inset))
    if on:
        dot = int(size * 0.36)
        image.alpha_composite(glass.orb(dot, c["disabled_ink"], c["disabled_ink"]), ((size - dot) // 2, (size - dot) // 2))
    return image


def _switch(width: int, height: int, c: dict[str, str], *, on: bool, hover: bool = False,
            disabled: bool = False) -> Image.Image:
    radius = height / 2
    if disabled:
        track = glass.rgba(c["disabled"])
        edge = glass.rgba(c["disabled_ink"], 0.4)
    elif on:
        track = (glass.rgba(glass.mix(c["accent"], "#ffffff", 0.1)), glass.rgba(c["accent"]))
        edge = glass.rgba(c["accent_active"], 0.0)
    else:
        track = glass.rgba(glass.mix(c["trough"], c["accent"], 0.12 if hover else 0.0))
        edge = glass.rgba(glass.mix(c["border"], c["accent"], 0.4 if hover else 0.0))
    image = glass.panel((width, height), radius, track, border=edge, border_width=1)
    knob = height - max(4, round(height * 0.24))
    pad = (height - knob) // 2
    x = width - pad - knob if on else pad
    layer = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    shade = glass.radial(int(knob * 1.25), glass.rgba("#000000", 0.16 if c["mode"] == "light" else 0.4))
    glass.paste_centered(layer, shade, x + knob / 2, pad + knob / 2 + 1)
    knob_color = c["disabled_ink"] if disabled and not on else "#ffffff"
    layer.alpha_composite(glass.orb(knob, knob_color, glass.mix(knob_color, "#e6e6f2", 0.6)), (x, pad))
    return Image.alpha_composite(image, layer)



# ------------------------------------------------------------------ styles
def apply_styles(style: ttk.Style, c: dict[str, str], scale: float = 1.0) -> None:
    """Configure every ttk style for one palette.

    Rounded parts are image elements. Each image is blended onto the surface it
    sits on (card or page background) so Tk can copy it opaquely, and has a
    roomy middle so Tk tiles it in a few copies — both matter for redraw speed.
    """

    def p(*values: float) -> tuple[int, ...] | int:
        scaled = tuple(int(round(value * scale)) for value in values)
        return scaled[0] if len(scaled) == 1 else scaled

    def s(value: float) -> int:
        return max(1, int(round(value * scale)))

    master = style.master
    if "clam" in style.theme_names():
        style.theme_use("clam")
    for name in ("TkDefaultFont", "TkTextFont", "TkMenuFont", "TkHeadingFont"):
        try:
            tkfont.nametofont(name, root=master).configure(family=FONT, size=10)
        except tk.TclError:
            pass
    for option, value in (("background", c["card"]), ("foreground", c["ink"]), ("selectBackground", c["selected"]),
                          ("selectForeground", c["selected_ink"]), ("font", (FONT, 10)), ("borderWidth", 0)):
        try:
            master.option_add(f"*TCombobox*Listbox.{option}", value)
        except tk.TclError:
            pass

    def img(key: str, picture: Image.Image) -> tk.PhotoImage:
        return glass.photo(master, picture, f"theme:{key}")

    def sliced(key: str, picture: Image.Image, border: tuple[int, int, int, int], surface: str,
               middle: tuple[int, int]) -> tk.PhotoImage:
        size = (border[0] + border[2] + middle[0], border[1] + border[3] + middle[1])
        return img(key, glass.stretch(glass.flatten(picture, surface), border, size))

    def minimum(border: tuple[int, int, int, int]) -> dict[str, int]:
        return {"width": border[0] + border[2] + 2, "height": border[1] + border[3] + 2}

    style.configure(".", font=(FONT, 10), background=c["bg"], foreground=c["ink"],
                    bordercolor=c["border"], lightcolor=c["border"], darkcolor=c["border"],
                    troughcolor=c["trough"], focuscolor=c["accent"], insertcolor=c["ink"],
                    selectbackground=c["selected"], selectforeground=c["selected_ink"])
    style.configure("TFrame", background=c["bg"])
    style.configure("Card.TFrame", background=c["card"])
    style.configure("TLabel", background=c["bg"], foreground=c["ink"])
    style.configure("Card.TLabel", background=c["card"], foreground=c["ink"])
    style.configure("CardMuted.TLabel", background=c["card"], foreground=c["muted"])
    style.configure("CardSmall.TLabel", background=c["card"], foreground=c["muted"], font=(FONT, 9))
    style.configure("CardStrong.TLabel", background=c["card"], foreground=c["ink"], font=(FONT_SEMI, 10))
    style.configure("Eyebrow.TLabel", background=c["card"], foreground=c["stat_label"], font=(EYEBROW, 8))
    style.configure("Header.TLabel", font=(DISPLAY, 20), background=c["bg"], foreground=c["ink"])
    style.configure("Section.TLabel", font=(FONT_SEMI, 12), background=c["card"], foreground=c["ink"])
    style.configure("Step.TLabel", font=(NUMERIC, 11), background=c["card"], foreground=c["accent_text"])
    style.configure("Muted.TLabel", foreground=c["muted"], background=c["bg"])
    style.configure("Link.TLabel", foreground=c["accent_text"], background=c["card"], font=(FONT_SEMI, 9))
    style.configure("Hint.TLabel", foreground=c["muted"], background=c["bg"], font=(FONT, 8))

    # ---- panels: rounded card, bright top edge, soft shadow
    shadow = glass.rgba(c["shadow"], alpha(c, "shadow_alpha"))
    radius, ml, mt, mr, mb = s(14), s(5), s(2), s(5), s(8)
    border = (ml + radius, mt + radius, mr + radius, mb + radius)
    card_image = glass.panel((border[0] + border[2] + 2, border[1] + border[3] + 2), radius, glass.rgba(c["card"]),
                             margin=(ml, mt, mr, mb), border=(glass.rgba(c["edge_top"]), glass.rgba(c["edge"])),
                             shadow=shadow, shadow_blur=s(5), shadow_offset=(0, s(2.5)))
    _ensure_element(style, "Sorter.Panel", sliced("panel", card_image, border, c["bg"], (720, 440)),
                    border=border, sticky="nsew", **minimum(border))
    style.layout("Panel.TFrame", [("Sorter.Panel", {"sticky": "nsew"})])
    style.configure("Panel.TFrame", background=c["bg"])

    # ---- buttons: pill faces with a bright top edge; primary ones glow
    bl, bt, br, bb = s(2), s(1), s(2), s(3)

    def face(fill: str, edge: tuple[str, str], corner: int, *, glow: str | None = None) -> Image.Image:
        size = (bl + br + 2 * corner + 2, bt + bb + 2 * corner + 2)
        quiet = glass.rgba(c["shadow"], 0.06 if c["mode"] == "light" else 0.3)
        return glass.panel(size, corner, glass.rgba(fill), margin=(bl, bt, br, bb),
                           border=(glass.rgba(edge[0]), glass.rgba(edge[1])),
                           shadow=glass.rgba(glow, 0.34) if glow else quiet,
                           shadow_blur=s(2.2) if glow else s(1), shadow_offset=(0, s(1.4) if glow else s(0.7)))

    radius, chip_radius = s(9), s(10)
    secondary_edge = (glass.mix(c["button_edge"], c["edge_top"], 0.5), c["button_edge"])
    disabled_edge = (c["disabled"], c["disabled"])
    kinds = {  # kind: (normal, hover, pressed, edge, glow, corner)
        "secondary": (c["button"], c["button_active"], glass.mix(c["button_active"], c["button_edge"], 0.6),
                      secondary_edge, None, radius),
        "primary": (c["accent"], c["accent_active"], glass.mix(c["accent_active"], "#000000", 0.08),
                    (glass.mix(c["accent"], "#ffffff", 0.32), c["accent_active"]), c["accent"], radius),
        "mint": (c["mint"], c["mint_active"], glass.mix(c["mint_active"], "#000000", 0.08),
                 (glass.mix(c["mint"], "#ffffff", 0.32), c["mint_active"]), c["mint"], radius),
        "chip": (c["button"], c["accent_soft"], c["accent_soft"], secondary_edge, None, chip_radius),
    }
    for kind, (normal, hover, pressed, edge, glow, corner) in kinds.items():
        border = (bl + corner, bt + corner, br + corner, bb + corner)
        middle = (200, 40) if kind == "chip" else (300, 40)
        for surface in ("card", "bg", "selected") if kind == "chip" else ("card", "bg"):
            def make(state: str, picture: Image.Image) -> tk.PhotoImage:
                return sliced(f"btn-{kind}-{surface}-{state}", picture, border, c[surface], middle)

            normal_image = make("normal", face(normal, edge, corner, glow=glow))
            _ensure_element(style, f"Sorter.Button.{kind}.{surface}", normal_image,
                            ("disabled", make("off", face(c["disabled"], disabled_edge, corner))),
                            ("pressed", make("down", face(pressed, edge, corner))),
                            ("active", make("hover", face(hover, edge, corner, glow=glow))),
                            border=border, sticky="nsew", padding=(bl + s(4), bt + s(2), br + s(4), bb + s(2)),
                            **minimum(border))

    def button_layout(kind: str, surface: str) -> list:
        return [(f"Sorter.Button.{kind}.{surface}", {"sticky": "nsew", "children": [
            ("Button.padding", {"sticky": "nsew", "children": [("Button.label", {"sticky": "nsew"})]})]})]

    for name, kind in (("TButton", "secondary"), ("Small.TButton", "chip"), ("Primary.TButton", "primary"),
                       ("Mint.TButton", "mint")):
        style.layout(name, button_layout(kind, "card"))
        style.layout(f"Bg.{name}", button_layout(kind, "bg"))
    style.layout("Selected.Small.TButton", button_layout("chip", "selected"))  # sits on a selected table row
    style.configure("TButton", background=c["card"], foreground=c["ink"], borderwidth=0, padding=p(10, 4),
                    font=(FONT, 10), anchor="center")
    style.map("TButton", foreground=[("disabled", c["disabled_ink"])])
    style.configure("Small.TButton", padding=p(8, 1), font=(FONT, 9))
    style.map("Small.TButton", foreground=[("disabled", c["disabled_ink"]), ("active", c["accent_text"])])
    for name, ink in (("Primary.TButton", c["accent_ink"]), ("Mint.TButton", c["mint_ink"])):
        style.configure(name, foreground=ink, font=(FONT_SEMI, 10))
        style.map(name, foreground=[("disabled", c["disabled_ink"])])

    # ---- menubutton: a secondary button with a chevron
    chevron = img("chevron", _chevron((s(16), s(14)), c["muted"]))
    chevron_off = img("chevron-off", _chevron((s(16), s(14)), c["disabled_ink"]))
    _ensure_element(style, "Sorter.Chevron", chevron, ("disabled", chevron_off), sticky="")
    style.layout("TMenubutton", [("Sorter.Button.secondary.card", {"sticky": "nsew", "children": [
        ("Menubutton.padding", {"sticky": "nsew", "children": [
            ("Sorter.Chevron", {"side": "right", "sticky": ""}),
            ("Menubutton.label", {"side": "left", "sticky": ""})]})]})])
    style.configure("TMenubutton", background=c["card"], foreground=c["ink"], padding=p(10, 4, 4, 4), font=(FONT, 10))

    # ---- fields: rounded, accent ring on focus
    radius, fm = s(8), s(2)
    border = (fm + radius,) * 4
    fsize = 2 * (radius + fm) + 2

    def field(fill: str, edge: str, *, ring: bool = False, width: float = 1.0) -> Image.Image:
        picture = glass.panel((fsize, fsize), radius, glass.rgba(fill), margin=(fm, fm, fm, fm),
                              border=glass.rgba(edge), border_width=width)
        if ring:
            halo = glass.panel((fsize, fsize), radius + fm, (0, 0, 0, 0), border=glass.rgba(c["accent"], 0.22),
                               border_width=fm)
            picture = Image.alpha_composite(halo, picture)
        return picture

    def field_image(key: str, picture: Image.Image) -> tk.PhotoImage:
        return sliced(f"field-{key}", picture, border, c["card"], (500, 40))

    hover_edge = glass.mix(c["border"], c["accent"], 0.35)
    fields = {
        "normal": field_image("normal", field(c["field"], c["border"])),
        "hover": field_image("hover", field(c["field"], hover_edge)),
        "focus": field_image("focus", field(c["card"], c["accent"], ring=True, width=s(1.2))),
        "disabled": field_image("off", field(c["disabled"], c["disabled"])),
        "readonly": field_image("ro", field(c["button"], c["button_edge"])),
        "readonly-hover": field_image("ro-hover", field(c["button_active"], c["button_edge"])),
    }
    _ensure_element(style, "Sorter.Entry.field", fields["normal"], ("disabled", fields["disabled"]),
                    ("focus", fields["focus"]), ("hover", fields["hover"]),
                    border=border, padding=(fm + s(9), fm + s(5), fm + s(9), fm + s(5)), sticky="nsew",
                    **minimum(border))
    _ensure_element(style, "Sorter.Combobox.field", fields["normal"], ("disabled", fields["disabled"]),
                    ("focus", fields["focus"]), ("readonly hover", fields["readonly-hover"]),
                    ("readonly", fields["readonly"]), ("hover", fields["hover"]),
                    border=border, padding=(fm + s(9), fm + s(5), fm + s(2), fm + s(5)), sticky="nsew",
                    **minimum(border))
    arrow = img("arrow", _chevron((s(24), s(14)), c["muted"]))
    arrow_off = img("arrow-off", _chevron((s(24), s(14)), c["disabled_ink"]))
    _ensure_element(style, "Sorter.Combobox.arrow", arrow, ("disabled", arrow_off), sticky="")
    style.layout("TEntry", [("Sorter.Entry.field", {"sticky": "nswe", "children": [
        ("Entry.padding", {"sticky": "nswe", "children": [("Entry.textarea", {"sticky": "nswe"})]})]})])
    style.layout("TCombobox", [("Sorter.Combobox.field", {"sticky": "nswe", "children": [
        ("Sorter.Combobox.arrow", {"side": "right", "sticky": "ns"}),
        ("Combobox.padding", {"expand": "1", "sticky": "nswe", "children": [
            ("Combobox.textarea", {"sticky": "nswe"})]})]})])
    for widget in ("TEntry", "TCombobox", "TSpinbox"):
        style.configure(widget, foreground=c["ink"], padding=p(1, 0), insertcolor=c["ink"],
                        fieldbackground=c["field"], background=c["card"], selectbackground=c["selected"],
                        selectforeground=c["selected_ink"], insertwidth=s(1.5))
        style.map(widget, foreground=[("disabled", c["disabled_ink"])],
                  fieldbackground=[("readonly", c["button"]), ("disabled", c["disabled"])],
                  selectbackground=[("!focus", c["selected"])], selectforeground=[("!focus", c["selected_ink"])])

    # ---- check boxes, radios and switches
    box = s(17)
    sw, sh = s(34), s(19)
    makers = {
        "check": lambda **kw: _check_box(box, c, **kw),
        "radio": lambda **kw: _radio(box, c, **kw),
        "switch": lambda **kw: _switch(sw, sh, c, **kw),
    }
    gap = s(8)
    for kind, draw in makers.items():
        def flat(key: str, **kw: bool) -> tk.PhotoImage:
            return img(f"{kind}-{key}", glass.flatten(draw(**kw), c["card"]))

        width = sw if kind == "switch" else box
        _ensure_element(style, f"Sorter.{kind.title()}.indicator", flat("off", on=False),
                        ("selected disabled", flat("on-dis", on=True, disabled=True)),
                        ("disabled", flat("off-dis", on=False, disabled=True)),
                        ("selected", flat("on", on=True)), ("active", flat("off-hover", on=False, hover=True)),
                        width=width + gap, sticky="w")
    for name, kind, element in (("TCheckbutton", "Checkbutton", "Sorter.Check.indicator"),
                                ("TRadiobutton", "Radiobutton", "Sorter.Radio.indicator"),
                                ("Switch.TCheckbutton", "Checkbutton", "Sorter.Switch.indicator")):
        style.layout(name, [(f"{kind}.padding", {"sticky": "nswe", "children": [
            (element, {"side": "left", "sticky": ""}),
            (f"{kind}.focus", {"side": "left", "sticky": "w", "children": [(f"{kind}.label", {"sticky": "nswe"})]}),
        ]})])
    for widget in ("TCheckbutton", "TRadiobutton", "Switch.TCheckbutton"):
        style.configure(widget, background=c["card"], foreground=c["ink"], padding=p(2, 3), focusthickness=0,
                        font=(FONT, 10))
        style.map(widget, background=[("active", c["card"])], foreground=[("disabled", c["disabled_ink"])])

    # ---- slider
    rail_h, rail_end = s(22), s(4)
    rail_border = (rail_end, 0, rail_end, 0)
    rail = glass.panel((2 * rail_end + 2, rail_h), s(2.5), glass.rgba(c["trough"]),
                       margin=(0, (rail_h - s(5)) / 2, 0, (rail_h - s(5)) / 2))
    _ensure_element(style, "Sorter.Scale.trough", sliced("rail", rail, rail_border, c["card"], (600, 0)),
                    border=rail_border, sticky="ew", width=2 * rail_end + 2, height=rail_h)
    knob = s(20)
    knob_image = Image.new("RGBA", (knob, knob), (0, 0, 0, 0))
    knob_image.alpha_composite(glass.radial(knob, glass.rgba("#000000", 0.22 if c["mode"] == "light" else 0.5)), (0, 1))
    inner = knob - s(4)
    knob_image.alpha_composite(glass.orb(inner, c["accent"], c["accent2"]), (s(2), s(2)))
    dot = max(2, inner // 3)
    knob_image.alpha_composite(glass.orb(dot, "#ffffff", "#ffffff"), ((knob - dot) // 2, (knob - dot) // 2))
    knob_hover = knob_image.copy()
    knob_hover.alpha_composite(glass.ring(knob, s(2), glass.rgba(c["accent"], 0.35)))
    _ensure_element(style, "Sorter.Scale.slider", img("knob", glass.flatten(knob_image, c["card"])),
                    ("active", img("knob-hover", glass.flatten(knob_hover, c["card"]))),
                    ("pressed", img("knob-down", glass.flatten(knob_hover, c["card"]))), sticky="")
    style.layout("Horizontal.TScale", [("Sorter.Scale.trough", {"sticky": "ew", "children": [
        ("Sorter.Scale.slider", {"side": "left", "sticky": ""})]})])
    style.configure("Horizontal.TScale", background=c["card"])

    # ---- scrollbars: thin floating capsules (on cards, or on the page)
    bar = s(11)
    pad = (bar - s(6)) / 2
    cap = s(6)
    for surface in ("card", "bg"):
        base = c[surface]
        idle, hover = glass.mix(base, c["faint"], 0.55), glass.mix(base, c["muted"], 0.75)

        def thumb(vertical: bool, color: str) -> Image.Image:
            size = (bar, 2 * cap + 2) if vertical else (2 * cap + 2, bar)
            margin = (pad, s(2), pad, s(2)) if vertical else (s(2), pad, s(2), pad)
            return glass.panel(size, s(3), glass.rgba(color), margin=margin)

        vertical_border, horizontal_border = (0, cap, 0, cap), (cap, 0, cap, 0)
        trough = img(f"trough-{surface}", Image.new("RGB", (bar, bar), glass.rgb(base)))
        _ensure_element(style, f"Sorter.Vscroll.{surface}.trough", trough, sticky="nswe", width=bar)
        _ensure_element(style, f"Sorter.Hscroll.{surface}.trough", trough, sticky="nswe", height=bar)
        for direction, vertical, border in (("V", True, vertical_border), ("H", False, horizontal_border)):
            middle = (0, 300) if vertical else (300, 0)
            normal = sliced(f"thumb-{direction}-{surface}", thumb(vertical, idle), border, base, middle)
            lit = sliced(f"thumb-{direction}-{surface}-hover", thumb(vertical, hover), border, base, middle)
            _ensure_element(style, f"Sorter.{direction}scroll.{surface}.thumb", normal, ("pressed", lit),
                            ("active", lit), border=border, sticky="nswe", **minimum(border))
        prefix = "" if surface == "card" else "Bg."
        style.layout(f"{prefix}Vertical.TScrollbar", [(f"Sorter.Vscroll.{surface}.trough", {
            "sticky": "ns", "children": [(f"Sorter.Vscroll.{surface}.thumb", {"expand": "1", "sticky": "nswe"})]})])
        style.layout(f"{prefix}Horizontal.TScrollbar", [(f"Sorter.Hscroll.{surface}.trough", {
            "sticky": "we", "children": [(f"Sorter.Hscroll.{surface}.thumb", {"expand": "1", "sticky": "nswe"})]})])
    style.configure("TScrollbar", background=c["card"], troughcolor=c["card"])

    # ---- tables
    # No field element: the table sits flat inside its card, with no focus border.
    style.layout("Treeview", [("Treeview.padding", {"sticky": "nswe", "children": [
        ("Treeview.treearea", {"sticky": "nswe"})]})])
    style.configure("Treeview", rowheight=p(28), background=c["card"], fieldbackground=c["card"],
                    foreground=c["ink"], borderwidth=0, bordercolor=c["card"], lightcolor=c["card"],
                    darkcolor=c["card"], font=(FONT, 10))
    style.map("Treeview", background=[("selected", c["selected"])], foreground=[("selected", c["selected_ink"])])
    heading_border = (1, 1, 1, 2)

    def heading(fill: str, line: str) -> Image.Image:
        picture = Image.new("RGBA", (5, 5), glass.rgba(fill))
        ImageDraw.Draw(picture).line((0, 4, 4, 4), fill=glass.rgba(line))
        return picture

    _ensure_element(style, "Sorter.Heading.cell",
                    sliced("heading", heading(c["heading"], c["edge"]), heading_border, c["card"], (600, 30)),
                    ("active", sliced("heading-hover", heading(c["soft"], glass.mix(c["edge"], c["accent"], 0.5)),
                                      heading_border, c["card"], (600, 30))),
                    border=heading_border, sticky="nsew", **minimum(heading_border))
    style.layout("Treeview.Heading", [("Sorter.Heading.cell", {"sticky": "nswe"}), ("Treeheading.padding", {
        "sticky": "nswe", "children": [("Treeheading.image", {"side": "right", "sticky": ""}),
                                       ("Treeheading.text", {"sticky": "we"})]})])
    style.configure("Treeview.Heading", background=c["heading"], foreground=c["heading_ink"], padding=p(8, 7),
                    font=(FONT_SEMI, 9), relief="flat", borderwidth=0)
    style.map("Treeview.Heading", foreground=[("active", c["ink"])])
    tree_open = img("tree-open", _chevron((s(18), s(18)), c["muted"]))
    tree_closed = img("tree-closed", _chevron((s(18), s(18)), c["muted"], down=False))
    blank = img("tree-leaf", Image.new("RGBA", (s(18), s(18)), (0, 0, 0, 0)))
    _ensure_element(style, "Sorter.Treeitem.indicator", tree_closed, ("user2", blank), ("user1", tree_open),
                    sticky="", padding=(s(2), 0, s(4), 0))
    style.layout("Item", [("Treeitem.padding", {"sticky": "nswe", "children": [
        ("Sorter.Treeitem.indicator", {"side": "left", "sticky": ""}),
        ("Treeitem.image", {"side": "left", "sticky": ""}),
        ("Treeitem.focus", {"side": "left", "sticky": "", "children": [("Treeitem.text", {"side": "left", "sticky": ""})]}),
    ]})])
    style.configure("Item", focuscolor=c["card"])
    # Tick-box tables (Big files, Old files): the first column holds only a box, lined up with
    # the select-all box in its heading.
    style.layout("Check.Treeview.Item", [("Treeitem.padding", {"sticky": "nswe", "children": [
        ("Treeitem.image", {"side": "left", "sticky": ""})]})])
    style.configure("Check.Treeview.Item", padding=(p(8), 0, 0, 0))
    style.layout("Check.Treeview.Heading", [("Sorter.Heading.cell", {"sticky": "nswe"}), ("Treeheading.padding", {
        "sticky": "nswe", "children": [("Treeheading.image", {"side": "left", "sticky": ""}),
                                       ("Treeheading.text", {"sticky": "we"})]})])

    # ---- status chip in the footer
    chip_r = s(12)
    chip_border = (chip_r,) * 4
    chip = glass.panel((2 * chip_r + 2, 2 * chip_r + 2), chip_r, glass.rgba(c["status_bg"]))
    _ensure_element(style, "Sorter.Chip", sliced("chip", chip, chip_border, c["bg"], (700, 20)),
                    border=chip_border, padding=0, sticky="nsew", **minimum(chip_border))
    style.layout("Status.TLabel", [("Sorter.Chip", {"sticky": "nswe", "children": [
        ("Label.padding", {"sticky": "nswe", "children": [("Label.label", {"sticky": "nswe"})]})]})])
    style.configure("Status.TLabel", foreground=c["status_ink"], background=c["bg"], padding=p(14, 5),
                    font=(FONT_SEMI, 9))

    # ---- segmented switch: chip pills, the chosen one filled with the accent
    corner = chip_radius
    seg_border = (bl + corner, bt + corner, br + corner, bb + corner)

    def segment(state: str, picture: Image.Image) -> tk.PhotoImage:
        return sliced(f"segment-{state}", picture, seg_border, c["card"], (200, 40))

    accent_edge = (glass.mix(c["accent"], "#ffffff", 0.32), c["accent_active"])
    _ensure_element(style, "Sorter.Segment", segment("normal", face(c["button"], secondary_edge, corner)),
                    ("selected disabled", segment("on-off", face(glass.mix(c["accent"], c["disabled"], 0.55),
                                                                disabled_edge, corner))),
                    ("disabled", segment("off", face(c["disabled"], disabled_edge, corner))),
                    ("selected", segment("on", face(c["accent"], accent_edge, corner))),
                    ("active", segment("hover", face(c["accent_soft"], secondary_edge, corner))),
                    border=seg_border, sticky="nsew", padding=(bl + s(4), bt + s(1), br + s(4), bb + s(1)),
                    **minimum(seg_border))
    style.layout("Segment.TRadiobutton", [("Sorter.Segment", {"sticky": "nsew", "children": [
        ("Radiobutton.padding", {"sticky": "nsew", "children": [("Radiobutton.label", {"sticky": "nsew"})]})]})])
    style.configure("Segment.TRadiobutton", background=c["card"], foreground=c["ink"], padding=p(10, 2),
                    font=(FONT, 9), anchor="center")
    style.map("Segment.TRadiobutton", background=[("active", c["card"])],
              foreground=[("disabled", c["disabled_ink"]), ("selected", c["accent_ink"]),
                          ("active", c["accent_text"])])

    style.configure("TProgressbar", background=c["accent"], troughcolor=c["trough"], borderwidth=0,
                    lightcolor=c["accent"], darkcolor=c["accent"])
    style.configure("TSeparator", background=c["edge"])
