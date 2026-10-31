"""Colour palettes and ttk styles for the desktop app (light and dark)."""
from __future__ import annotations

import math
import tkinter as tk
from tkinter import ttk


FONT = "Segoe UI"
# Symbols live here; asking Segoe UI for them makes Tk search every font (slow).
SYMBOL_FONT = "Segoe UI Symbol"

LIGHT: dict[str, str] = {
    "bg": "#fffaf2", "card": "#ffffff", "ink": "#293b38", "muted": "#657771", "faint": "#93a198",
    "sidebar": "#e1f0df", "sidebar_ink": "#2d5943", "sidebar_muted": "#5b7561",
    "nav_hover": "#d3e8d0", "nav_active": "#c3dfc0",
    "accent": "#eb765c", "accent_active": "#d6634b", "accent_ink": "#ffffff",
    "mint": "#ccebd9", "mint_active": "#b4ddc5", "mint_ink": "#22493a",
    "button": "#f2eee5", "button_active": "#e6e0d3", "disabled": "#efeee9", "disabled_ink": "#929b95",
    "field": "#ffffff", "border": "#dedfd5", "soft": "#f4f7ef", "soft_ink": "#526650",
    "row_alt": "#f7faf4", "selected": "#d8eee1", "selected_ink": "#23483c",
    "heading": "#f3f4ed", "heading_ink": "#53675c",
    "status_bg": "#e1f4e9", "status_ink": "#226a58", "trough": "#f4e7da",
    "stat1": "#fff0d0", "stat2": "#e3efdf", "stat3": "#fce3dc", "stat4": "#e2ecf6",
    "stat_ink": "#344e41", "stat_label": "#65736a",
    "low": "#fff3d6", "dup_ink": "#8d9690", "moved": "#e6f4ea", "moved_ink": "#2f6b4d",
    "failed": "#fde0d9", "failed_ink": "#9a3b28",
    "toast": "#293b38", "toast_ink": "#ffffff", "toast_action": "#f7cf78",
    "blob": "#cee3c8", "folder_back": "#e4b65d", "folder_front": "#f7cf78", "paper": "#fffaf2",
    "paper_line": "#c8d9c3", "face": "#685b40", "spark": "#df795f", "spark2": "#5a8970",
    "warn": "#b5651d", "good": "#2f7a57",
}

DARK: dict[str, str] = {
    "bg": "#1b211f", "card": "#242c29", "ink": "#e4ece7", "muted": "#9fb0a7", "faint": "#71827a",
    "sidebar": "#151b19", "sidebar_ink": "#cfe7d6", "sidebar_muted": "#8fa597",
    "nav_hover": "#212b27", "nav_active": "#2b3a33",
    "accent": "#ef8a6f", "accent_active": "#f19e86", "accent_ink": "#1b211f",
    "mint": "#2f5544", "mint_active": "#386651", "mint_ink": "#dff3e7",
    "button": "#323c38", "button_active": "#3d4944", "disabled": "#2a312e", "disabled_ink": "#6e7b75",
    "field": "#1d2422", "border": "#3a4541", "soft": "#1f2725", "soft_ink": "#b9cbbf",
    "row_alt": "#28312e", "selected": "#2f5544", "selected_ink": "#e9f7ee",
    "heading": "#2c3532", "heading_ink": "#b4c5bb",
    "status_bg": "#21392f", "status_ink": "#9fdcbf", "trough": "#33302b",
    "stat1": "#3a3424", "stat2": "#26362b", "stat3": "#3b2b27", "stat4": "#25303b",
    "stat_ink": "#eef4ef", "stat_label": "#a9b8ae",
    "low": "#3a3322", "dup_ink": "#7f8b85", "moved": "#233b2f", "moved_ink": "#a6e0c0",
    "failed": "#43281f", "failed_ink": "#f3b3a2",
    "toast": "#e4ece7", "toast_ink": "#1b211f", "toast_action": "#b5651d",
    "blob": "#22322b", "folder_back": "#b98f43", "folder_front": "#d9b062", "paper": "#e9e4d8",
    "paper_line": "#9db59a", "face": "#3f3626", "spark": "#ef8a6f", "spark2": "#7fb898",
    "warn": "#f0b46b", "good": "#8fd3ae",
}

CHART = ("#eb765c", "#5a8970", "#e4b65d", "#7aa6c9", "#b48ac2", "#88b69a", "#d99a7b", "#9aa5a0")

PALETTES = {"light": LIGHT, "dark": DARK}


def palette(name: str) -> dict[str, str]:
    return PALETTES.get(name, LIGHT)


_INDICATOR_IMAGES: list[tk.PhotoImage] = []  # Tk drops images Python forgets
_INDICATOR_SETS = [0]


def _segment_distance(x: float, y: float, a: tuple[float, float], b: tuple[float, float]) -> float:
    dx, dy = b[0] - a[0], b[1] - a[1]
    t = max(0.0, min(1.0, ((x - a[0]) * dx + (y - a[1]) * dy) / (dx * dx + dy * dy)))
    return math.hypot(x - a[0] - t * dx, y - a[1] - t * dy)


def _indicator(master: tk.Misc, size: int, *, radio: bool, checked: bool, fill: str, border: str,
               mark: str, back: str) -> tk.PhotoImage:
    """Draw a check box or radio dot pixel by pixel (no image files needed)."""
    stroke = max(1.0, size / 11)
    radius = size * 0.24
    tick = ((size * 0.24, size * 0.52), (size * 0.43, size * 0.71), (size * 0.77, size * 0.31))
    rows: list[str] = []
    for row in range(size):
        line: list[str] = []
        for column in range(size):
            x, y = column + 0.5, row + 0.5
            if radio:
                distance = math.hypot(x - size / 2, y - size / 2)
                outside = distance > size / 2
                edge = distance > size / 2 - stroke
                dot = checked and distance < size * 0.22
            else:
                cx = min(max(x, radius), size - radius)
                cy = min(max(y, radius), size - radius)
                corner = math.hypot(x - cx, y - cy)
                outside = corner > radius
                inner = min(x, y, size - x, size - y)
                edge = corner > radius - stroke if (cx != x or cy != y) else inner < stroke
                dot = checked and min(_segment_distance(x, y, tick[0], tick[1]),
                                      _segment_distance(x, y, tick[1], tick[2])) < stroke * 0.95
            if outside:
                color = back
            elif dot:
                color = mark
            elif edge:
                color = fill if checked else border
            else:
                color = fill if checked and not radio else back
            line.append(color)
        rows.append("{" + " ".join(line) + "}")
    image = tk.PhotoImage(master=master, width=size, height=size)
    image.put(" ".join(rows))
    _INDICATOR_IMAGES.append(image)
    return image


def _install_indicators(style: ttk.Style, c: dict[str, str], scale: float) -> None:
    master = style.master
    size = max(13, int(round(15 * scale)))
    _INDICATOR_SETS[0] += 1
    prefix = f"Sorter{_INDICATOR_SETS[0]}"
    gap = int(round(6 * scale))
    for kind, radio in (("Checkbutton", False), ("Radiobutton", True)):
        def draw(checked: bool, border: str, fill: str) -> tk.PhotoImage:
            return _indicator(master, size, radio=radio, checked=checked, fill=fill, border=border,
                              mark=c["card"] if not radio else c["good"], back=c["card"])
        off = draw(False, c["faint"], c["good"])
        on = draw(True, c["good"], c["good"])
        dimmed = draw(False, c["disabled_ink"], c["disabled_ink"])
        dimmed_on = draw(True, c["disabled_ink"], c["disabled_ink"])
        element = f"{prefix}.{kind}.indicator"
        style.element_create(element, "image", off, ("selected", "disabled", dimmed_on), ("selected", on),
                             ("disabled", dimmed), width=size + gap, sticky="w")
        style.layout(f"T{kind}", [(f"{kind}.padding", {"sticky": "nswe", "children": [
            (element, {"side": "left", "sticky": ""}),
            (f"{kind}.focus", {"side": "left", "sticky": "w", "children": [(f"{kind}.label", {"sticky": "nswe"})]}),
        ]})])


def apply_styles(style: ttk.Style, c: dict[str, str], scale: float = 1.0) -> None:
    def p(*values: int) -> tuple[int, ...] | int:
        scaled = tuple(int(round(value * scale)) for value in values)
        return scaled[0] if len(scaled) == 1 else scaled

    if "clam" in style.theme_names():
        style.theme_use("clam")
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
    style.configure("Header.TLabel", font=(FONT, 18, "bold"), background=c["bg"], foreground=c["ink"])
    style.configure("Section.TLabel", font=(FONT, 13, "bold"), background=c["card"], foreground=c["ink"])
    style.configure("Muted.TLabel", foreground=c["muted"], background=c["bg"])
    style.configure("Status.TLabel", foreground=c["status_ink"], background=c["status_bg"], padding=p(12, 6))
    style.configure("Link.TLabel", foreground=c["accent"], background=c["card"], font=(FONT, 9, "underline"))

    style.configure("TButton", background=c["button"], foreground=c["ink"], borderwidth=0,
                    padding=p(12, 5), focusthickness=2, focuscolor=c["accent"])
    style.map("TButton", background=[("active", c["button_active"]), ("disabled", c["disabled"])],
              foreground=[("disabled", c["disabled_ink"])])
    style.configure("Small.TButton", padding=p(8, 2), font=(FONT, 9))
    style.map("Small.TButton", background=[("active", c["button_active"]), ("disabled", c["disabled"])],
              foreground=[("disabled", c["disabled_ink"])])
    style.configure("Primary.TButton", background=c["accent"], foreground=c["accent_ink"], font=(FONT, 10, "bold"))
    style.map("Primary.TButton", background=[("active", c["accent_active"]), ("disabled", c["disabled"])],
              foreground=[("disabled", c["disabled_ink"])])
    style.configure("Mint.TButton", background=c["mint"], foreground=c["mint_ink"], font=(FONT, 10, "bold"))
    style.map("Mint.TButton", background=[("active", c["mint_active"]), ("disabled", c["disabled"])],
              foreground=[("disabled", c["disabled_ink"])])
    style.configure("TMenubutton", background=c["button"], foreground=c["ink"], borderwidth=0, padding=p(10, 4),
                    arrowcolor=c["muted"])
    style.map("TMenubutton", background=[("active", c["button_active"])])

    for widget in ("TEntry", "TCombobox", "TSpinbox"):
        style.configure(widget, fieldbackground=c["field"], foreground=c["ink"], padding=p(5),
                        bordercolor=c["border"], lightcolor=c["border"], darkcolor=c["border"],
                        arrowcolor=c["muted"], background=c["button"], insertcolor=c["ink"], arrowsize=p(12))
        style.map(widget, fieldbackground=[("readonly", c["field"]), ("disabled", c["disabled"])],
                  foreground=[("disabled", c["disabled_ink"])],
                  bordercolor=[("focus", c["accent"])], lightcolor=[("focus", c["accent"])])
    for widget in ("TCheckbutton", "TRadiobutton"):
        style.configure(widget, background=c["card"], foreground=c["ink"], padding=p(3),
                        indicatorsize=p(13), indicatormargin=p(0, 1, 6, 1),
                        indicatorbackground=c["field"], indicatorforeground=c["good"],
                        upperbordercolor=c["faint"], lowerbordercolor=c["faint"])
        style.map(widget, background=[("active", c["card"])],
                  indicatorbackground=[("selected", c["mint"]), ("active", c["soft"])],
                  indicatorforeground=[("selected", c["mint_ink"])])
    style.configure("Horizontal.TScale", background=c["accent"], troughcolor=c["trough"], bordercolor=c["border"],
                    lightcolor=c["accent"], darkcolor=c["accent"], arrowsize=p(16), sliderlength=p(18), gripcount=0)
    style.map("Horizontal.TScale", background=[("active", c["accent_active"])])
    _install_indicators(style, c, scale)

    style.configure("Treeview", rowheight=p(28), background=c["card"], fieldbackground=c["card"],
                    foreground=c["ink"], borderwidth=0)
    style.map("Treeview", background=[("selected", c["selected"])], foreground=[("selected", c["selected_ink"])])
    style.configure("Treeview.Heading", background=c["heading"], foreground=c["heading_ink"], padding=p(8, 6),
                    font=(FONT, 9, "bold"), relief="flat", borderwidth=0)
    style.map("Treeview.Heading", background=[("active", c["button_active"])])
    style.configure("TProgressbar", background=c["accent"], troughcolor=c["trough"], borderwidth=0,
                    lightcolor=c["accent"], darkcolor=c["accent"])
    style.configure("TScrollbar", background=c["button"], troughcolor=c["card"], arrowcolor=c["muted"],
                    bordercolor=c["card"], lightcolor=c["button"], darkcolor=c["button"], arrowsize=p(13),
                    gripcount=0)
    style.map("TScrollbar", background=[("active", c["button_active"])])
    style.configure("TSeparator", background=c["border"])
