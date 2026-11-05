"""The sidebar: an aurora backdrop with frosted-glass navigation, drawn on one canvas.

Everything here is a canvas item, so text and glass sit straight on the
colour wash (Tk widgets would paint opaque boxes over it).
"""
from __future__ import annotations

import math
import tkinter as tk
from typing import Callable, Sequence

from . import __version__
from . import ui_glass as glass
from .ui_motion import Motion, ease_out_back, ease_out_cubic, lerp
from .ui_theme import DISPLAY, EYEBROW, FONT, FONT_SEMI, SYMBOL_FONT, alpha, icon
from .ui_widgets import Tooltip

WIDTH = 212
INSET = 14          # glass pills sit this far from the edges
ITEM = 40           # nav row height
COMPACT_ITEM = 34   # row height when the window is too short for full rows
GAP = 3
FIND_TOP = 68       # the "Find a file" capsule under the brand
FIND_HEIGHT = 32
NAV_TOP = 112
COMPACT_NAV_TOP = 88  # short windows drop the find capsule (Ctrl+K still works)
AUTO_HEIGHT = 64
TOGGLE_HEIGHT = 36
DRIFT = (16, 34)    # how far the aurora wanders (x, y)


class Sidebar:
    def __init__(self, parent: tk.Misc, *, pages: Sequence[tuple[str, str, str]], scale: float,
                 colors: dict[str, str], motion: Motion, theme: str,
                 on_page: Callable[[str], None], on_auto: Callable[[], None],
                 on_theme: Callable[[str], None], on_close: Callable[[], None],
                 on_find: Callable[[], None] | None = None) -> None:
        self.pages = list(pages)
        self.scale = scale
        self.colors = colors
        self.motion = motion
        self.theme = theme
        self.on_page, self.on_auto, self.on_theme, self.on_close = on_page, on_auto, on_theme, on_close
        self.on_find = on_find
        self.canvas = tk.Canvas(parent, width=self.px(WIDTH), highlightthickness=0, borderwidth=0,
                                background=colors["sidebar"])
        self.images: dict[str, tk.PhotoImage] = {}
        self.items: dict[str, int] = {}
        self.nav: dict[str, dict[str, int]] = {}
        self.badges: dict[str, str] = {}  # page -> count text
        self.tags: dict[str, str] = {}    # page -> small outlined label ("BETA")
        self.item = ITEM
        self.nav_top = NAV_TOP
        self.active = ""
        self.hover: str | None = None
        self.pill_y = 0.0
        self.thumb_x = 0.0
        self.auto_running = False
        self.auto_title = "Auto-tidy is off"
        self.auto_detail = "Click to sort new files automatically"
        self.size = (0, 0)
        self.resize_job: str | None = None
        self.mascot_room = False
        self.mascot_size = "big"
        self.tooltip = Tooltip(self.canvas, "", lambda: self.colors, bind=False)
        self._build()
        self.canvas.bind("<Configure>", self._resized)
        self.canvas.bind("<Motion>", self._motion)
        self.canvas.bind("<Leave>", lambda event: self._set_hover(None))
        self.canvas.bind("<Button-1>", self._click)
        motion.ambient("sidebar", self._ambient)

    def px(self, value: float) -> int:
        return int(round(value * self.scale))

    def grid(self, **options: object) -> None:
        self.canvas.grid(**options)

    def stop(self) -> None:
        self.tooltip.hide()
        if self.resize_job:
            try:
                self.canvas.after_cancel(self.resize_job)
            except tk.TclError:
                pass
            self.resize_job = None

    # ---------------------------------------------------------------- build
    def _build(self) -> None:
        c, px, canvas = self.colors, self.px, self.canvas
        self.items["aurora"] = canvas.create_image(-px(DRIFT[0]), -px(DRIFT[1]), anchor="nw")
        self.items["divider"] = canvas.create_line(0, 0, 0, 0, fill=c["divider"])
        self.items["mark"] = canvas.create_image(px(21), px(34), anchor="w")
        self.items["brand"] = canvas.create_text(px(58), px(28), text="tidy days", anchor="w",
                                                 font=(DISPLAY, 16), fill=c["sidebar_ink"])
        self.items["tagline"] = canvas.create_text(px(59), px(49), text=f"SMART FILE ORGANIZER  ·  v{__version__}",
                                                   anchor="w", font=(EYEBROW, 7), fill=c["sidebar_muted"])
        # find capsule
        self.items["find"] = canvas.create_image(px(INSET), px(FIND_TOP), anchor="nw")
        glyph, family = icon("search")
        middle = px(FIND_TOP + FIND_HEIGHT / 2)
        self.items["find_icon"] = canvas.create_text(px(INSET + 18), middle, text=glyph, font=(family, 10),
                                                     fill=c["sidebar_muted"])
        self.items["find_text"] = canvas.create_text(px(INSET + 34), middle, text="Find a file", anchor="w",
                                                     font=(FONT, 9), fill=c["sidebar_muted"])
        self.items["find_key"] = canvas.create_text(px(WIDTH - INSET - 12), middle, text="Ctrl+K", anchor="e",
                                                    font=(EYEBROW, 7), fill=c["sidebar_muted"])
        self.find_box = (px(INSET), px(FIND_TOP), px(WIDTH - INSET), px(FIND_TOP + FIND_HEIGHT))
        self.items["hover"] = canvas.create_image(px(INSET), 0, anchor="nw", state="hidden")
        self.items["pill"] = canvas.create_image(px(INSET), 0, anchor="nw")
        self.items["bar"] = canvas.create_line(0, 0, 0, 0, width=px(3), capstyle="round", fill=c["accent"])
        for index, (key, title, icon_name) in enumerate(self.pages):
            y = self._row_center(index)
            glyph, family = icon(icon_name)
            self.nav[key] = {
                "icon": canvas.create_text(px(INSET + 22), y, text=glyph, font=(family, 12), fill=c["sidebar_muted"]),
                "text": canvas.create_text(px(INSET + 44), y, text=title, anchor="w", font=(FONT, 10),
                                           fill=c["sidebar_muted"]),
            }
        # auto-tidy capsule
        self.items["auto"] = canvas.create_image(px(INSET), 0, anchor="nw")
        self.items["ring"] = canvas.create_oval(0, 0, 0, 0, outline=c["mint"], width=px(1.5), state="hidden")
        self.items["dot"] = canvas.create_image(0, 0, anchor="center")
        self.items["auto_title"] = canvas.create_text(0, 0, anchor="w", font=(FONT_SEMI, 9), fill=c["sidebar_ink"])
        self.items["auto_detail"] = canvas.create_text(0, 0, anchor="nw", font=(FONT, 8), fill=c["sidebar_muted"],
                                                       width=px(WIDTH - 2 * INSET - 26))
        # mascot and sparkles
        self.items["mascot"] = canvas.create_image(0, 0, anchor="center")
        for index in range(3):
            self.items[f"spark{index}"] = canvas.create_text(0, 0, text="✦", font=(SYMBOL_FONT, (11, 8, 7)[index]),
                                                             fill=c["spark"])
        # theme switch and close
        self.items["track"] = canvas.create_image(px(INSET), 0, anchor="nw")
        self.items["thumb"] = canvas.create_image(0, 0, anchor="nw")
        for side, (name, label) in enumerate((("sun", "Light"), ("moon", "Dark"))):
            glyph, family = icon(name)
            self.items[f"mode_icon{side}"] = canvas.create_text(0, 0, text=glyph, font=(family, 10), anchor="e")
            self.items[f"mode_text{side}"] = canvas.create_text(0, 0, text=label, font=(FONT, 9), anchor="w")
        self.items["close_glass"] = canvas.create_image(px(INSET), 0, anchor="nw", state="hidden")
        glyph, family = icon("power")
        self.items["close_icon"] = canvas.create_text(0, 0, text=glyph, font=(family, 9), fill=c["sidebar_muted"],
                                                      anchor="e")
        self.items["close_text"] = canvas.create_text(0, 0, text="Close app", font=(FONT, 9),
                                                      fill=c["sidebar_muted"], anchor="w")
        self._render_static()

    def _row_center(self, index: int) -> float:
        return self.px(self.nav_top + index * (self.item + GAP) + self.item / 2)

    def _row_top(self, key: str) -> float:
        index = [page for page, _, _ in self.pages].index(key)
        return self.px(self.nav_top + index * (self.item + GAP))

    def _nav_bottom(self) -> float:
        return self.px(self.nav_top + len(self.pages) * (self.item + GAP))

    def _place_nav(self) -> None:
        for index, (key, _, _) in enumerate(self.pages):
            y = self._row_center(index)
            self.canvas.coords(self.nav[key]["icon"], self.px(INSET + 22), y)
            self.canvas.coords(self.nav[key]["text"], self.px(INSET + 44), y)

    def _fit_rows(self, height: int) -> None:
        """Use shorter nav rows when full ones would push auto-tidy into the theme switch."""
        px = self.px
        toggle_top = height - px(14 + 30) - px(8 + TOGGLE_HEIGHT)
        # Full rows with the find capsule, then shorter rows, then shorter rows without it.
        for nav_top, wanted in ((NAV_TOP, ITEM), (NAV_TOP, COMPACT_ITEM), (COMPACT_NAV_TOP, COMPACT_ITEM)):
            bottom = px(nav_top + len(self.pages) * (wanted + GAP) + 14 + AUTO_HEIGHT)
            if bottom + px(8) <= toggle_top:
                break
        if nav_top != self.nav_top:
            self.nav_top = nav_top
            state = "normal" if nav_top == NAV_TOP else "hidden"
            for key in ("find", "find_icon", "find_text", "find_key"):
                self.canvas.itemconfigure(self.items[key], state=state)
            self._place_nav()
        if wanted == self.item:
            return
        self.item = wanted
        c = self.colors
        inner = px(WIDTH - 2 * INSET)
        self.images["pill"] = self._glass(inner, px(self.item), px(12), alpha(c, "glass_alpha"),
                                          shadow=0.07 if c["mode"] == "light" else 0.3)
        self.images["hover"] = self._glass(inner, px(self.item), px(12), alpha(c, "glass_hover"), edge=0.5)
        for key in ("pill", "hover"):
            self.canvas.itemconfigure(self.items[key], image=self.images[key])
        self._place_nav()

    # ------------------------------------------------------------- imagery
    def _glass(self, width: int, height: int, radius: float, fill_alpha: float, *, edge: float = 1.0,
               shadow: float = 0.0) -> tk.PhotoImage:
        c = self.colors
        top_edge = glass.rgba(c["glass_edge"], alpha(c, "glass_edge_alpha") * edge)
        low_edge = glass.rgba(c["glass_edge"], alpha(c, "glass_edge_alpha") * edge * 0.35)
        margin = self.px(3) if shadow else 0
        picture = glass.panel((width + 2 * margin, height + 2 * margin), radius,
                              glass.rgba(c["glass"], fill_alpha), margin=(margin, margin, margin, margin),
                              border=(top_edge, low_edge),
                              shadow=glass.rgba(c["shadow"], shadow) if shadow else None,
                              shadow_blur=self.px(3), shadow_offset=(0, self.px(1.5)))
        return glass.photo(self.canvas, picture)

    def _render_static(self) -> None:
        """Images that depend on the palette but not the window height."""
        c, px = self.colors, self.px
        inner = px(WIDTH - 2 * INSET)
        self.images["mark"] = glass.photo(self.canvas, glass.brand_mark(px(28), c["accent"], c["accent2"],
                                                                       margin=px(4), glow=0.35))
        self.images["pill"] = self._glass(inner, px(self.item), px(12), alpha(c, "glass_alpha"),
                                          shadow=0.07 if c["mode"] == "light" else 0.3)
        self.images["hover"] = self._glass(inner, px(self.item), px(12), alpha(c, "glass_hover"), edge=0.5)
        self.images["auto"] = self._glass(inner, px(AUTO_HEIGHT), px(14), alpha(c, "glass_alpha") * 0.7, edge=0.8)
        self.images["track"] = self._glass(inner, px(TOGGLE_HEIGHT), px(TOGGLE_HEIGHT / 2),
                                           alpha(c, "glass_alpha") * 0.45, edge=0.6)
        thumb_alpha = 0.92 if c["mode"] == "light" else 0.16
        self.images["thumb"] = self._glass(inner // 2 - px(4), px(TOGGLE_HEIGHT - 8), px((TOGGLE_HEIGHT - 8) / 2),
                                           thumb_alpha, shadow=0.08 if c["mode"] == "light" else 0.3)
        self.images["close"] = self._glass(inner, px(30), px(15), alpha(c, "glass_hover"), edge=0.5)
        self.images["find"] = self._glass(inner, px(FIND_HEIGHT), px(FIND_HEIGHT / 2),
                                          alpha(c, "glass_alpha") * 0.55, edge=0.7)
        self.images["dot_on"] = glass.photo(self.canvas, glass.orb(px(10), glass.mix(c["mint"], "#ffffff", 0.25),
                                                                   c["mint"], glow=0.5, margin=px(4)))
        self.images["dot_off"] = glass.photo(self.canvas, glass.ring(px(10), px(1.6), glass.rgba(c["sidebar_muted"])))
        self._render_mascot()
        canvas = self.canvas
        for key in ("mark", "pill", "hover", "auto", "track", "thumb", "find"):
            canvas.itemconfigure(self.items[key], image=self.images[key])
        canvas.itemconfigure(self.items["close_glass"], image=self.images["close"])
        canvas.itemconfigure(self.items["brand"], fill=c["sidebar_ink"])
        canvas.itemconfigure(self.items["tagline"], fill=c["sidebar_muted"])
        canvas.itemconfigure(self.items["divider"], fill=c["divider"])
        canvas.itemconfigure(self.items["bar"], fill=c["accent"])
        canvas.itemconfigure(self.items["ring"], outline=c["mint"])
        canvas.itemconfigure(self.items["auto_title"], fill=c["sidebar_ink"])
        canvas.itemconfigure(self.items["auto_detail"], fill=c["sidebar_muted"])
        for key in ("close_icon", "close_text", "find_key"):
            canvas.itemconfigure(self.items[key], fill=c["sidebar_muted"])
        self._paint_find()
        for index in range(3):
            canvas.itemconfigure(self.items[f"spark{index}"], fill=(c["spark"], c["spark2"], c["spark"])[index])
        self._paint_nav()
        self._paint_auto()
        self._paint_modes()

    def _render_mascot(self) -> None:
        c, px = self.colors, self.px
        big = self.mascot_size == "big"
        self.images["mascot"] = glass.photo(self.canvas, glass.mascot(
            px(92 if big else 66), px(82 if big else 59), back=(c["folder_back"], c["folder_back2"]),
            front=(c["folder_front"], c["folder_front2"]), paper=c["paper"], line=c["paper_line"], face=c["face"],
            shadow=glass.rgba(c["shadow"], 0.18 if c["mode"] == "light" else 0.5)))
        self.canvas.itemconfigure(self.items["mascot"], image=self.images["mascot"])

    def _render_aurora(self) -> None:
        c = self.colors
        width, height = self.size
        if width < 10 or height < 10:
            return
        dx, dy = self.px(DRIFT[0]), self.px(DRIFT[1])
        blobs_alpha = alpha(c, "aurora_alpha")
        picture = glass.aurora(width + 2 * dx, height + 2 * dy, c["aurora_top"], c["aurora_bottom"], (
            (0.0, 0.04, 0.85, c["aurora1"], blobs_alpha),
            (1.05, 0.3, 0.8, c["aurora2"], blobs_alpha * 0.9),
            (-0.05, 0.56, 0.8, c["aurora3"], blobs_alpha * 0.75),
            (0.95, 0.76, 0.7, c["aurora1"], blobs_alpha * 0.55),
            (0.3, 0.98, 0.85, c["aurora4"], blobs_alpha * 0.85),
        ))
        self.images["aurora"] = glass.photo(self.canvas, picture)
        self.canvas.itemconfigure(self.items["aurora"], image=self.images["aurora"])

    # -------------------------------------------------------------- layout
    def _resized(self, event: tk.Event) -> None:
        first = self.size == (0, 0)
        self.size = (event.width, event.height)
        self._layout()
        if self.resize_job:
            self.canvas.after_cancel(self.resize_job)
        if first:
            self._render_aurora()
        else:
            self.resize_job = self.canvas.after(120, self._render_aurora)

    def _layout(self) -> None:
        px, canvas = self.px, self.canvas
        width, height = self.size
        self._fit_rows(height)
        canvas.coords(self.items["divider"], width - 1, 0, width - 1, height)
        auto_top = self._nav_bottom() + px(14)
        canvas.coords(self.items["auto"], px(INSET), auto_top)
        dot_x, dot_y = px(INSET + 20), auto_top + px(21)
        canvas.coords(self.items["dot"], dot_x, dot_y)
        canvas.coords(self.items["ring"], dot_x, dot_y, dot_x, dot_y)
        canvas.coords(self.items["auto_title"], px(INSET + 34), dot_y)
        canvas.coords(self.items["auto_detail"], px(INSET + 34), auto_top + px(33))
        self.auto_box = (px(INSET), auto_top, px(WIDTH - INSET), auto_top + px(AUTO_HEIGHT))
        close_top = height - px(14 + 30)
        toggle_top = close_top - px(8 + TOGGLE_HEIGHT)
        canvas.coords(self.items["track"], px(INSET), toggle_top)
        canvas.coords(self.items["close_glass"], px(INSET), close_top)
        mid = px(WIDTH / 2)
        canvas.coords(self.items["close_icon"], mid - px(32), close_top + px(15))
        canvas.coords(self.items["close_text"], mid - px(26), close_top + px(15))
        self.close_box = (px(INSET), close_top, px(WIDTH - INSET), close_top + px(30))
        self.toggle_box = (px(INSET), toggle_top, px(WIDTH - INSET), toggle_top + px(TOGGLE_HEIGHT))
        half = (px(WIDTH - 2 * INSET)) / 2
        for side in range(2):
            center = px(INSET) + half * side + half / 2
            canvas.coords(self.items[f"mode_icon{side}"], center - px(10), toggle_top + px(TOGGLE_HEIGHT / 2))
            canvas.coords(self.items[f"mode_text{side}"], center - px(4), toggle_top + px(TOGGLE_HEIGHT / 2))
        self._place_thumb(self._thumb_target())
        free_top, free_bottom = self.auto_box[3], toggle_top
        room = free_bottom - free_top
        self.mascot_room = room > px(84)
        size = "big" if room > px(124) else "small"
        if size != self.mascot_size:
            self.mascot_size = size
            self._render_mascot()
        self.mascot_center = (mid, (free_top + free_bottom) / 2)
        state = "normal" if self.mascot_room else "hidden"
        canvas.itemconfigure(self.items["mascot"], state=state)
        canvas.coords(self.items["mascot"], *self.mascot_center)
        spread = 1.0 if self.mascot_size == "big" else 0.75
        sparks = ((px(52 * spread), -px(34 * spread)), (-px(50 * spread), -px(20 * spread)),
                  (px(46 * spread), px(16 * spread)))
        for index, (dx, dy) in enumerate(sparks):
            canvas.itemconfigure(self.items[f"spark{index}"], state=state)
            canvas.coords(self.items[f"spark{index}"], self.mascot_center[0] + dx, self.mascot_center[1] + dy)
        if self.active:
            self._place_pill(self._row_top(self.active))
        if self.hover:
            canvas.coords(self.items["hover"], px(INSET), self._row_top(self.hover))
        self._place_badges()

    def _place_pill(self, y: float, stretch: float = 0.0) -> None:
        px = self.px
        self.pill_y = y
        self.canvas.coords(self.items["pill"], px(INSET), y)
        reach = px(9) + stretch
        center = y + px(self.item / 2)
        self.canvas.coords(self.items["bar"], px(INSET + 6), center - reach, px(INSET + 6), center + reach)

    def _thumb_target(self) -> float:
        half = self.px(WIDTH - 2 * INSET) / 2
        return self.px(INSET) + self.px(4) + (half if self.theme == "dark" else 0)

    def _place_thumb(self, x: float) -> None:
        self.thumb_x = x
        top = self.toggle_box[1] if hasattr(self, "toggle_box") else 0
        self.canvas.coords(self.items["thumb"], x, top + self.px(4))

    # ------------------------------------------------------------- painting
    def _paint_nav(self) -> None:
        c = self.colors
        for key, parts in self.nav.items():
            active = key == self.active
            self.canvas.itemconfigure(parts["text"], fill=c["sidebar_ink"] if active else c["sidebar_muted"],
                                      font=(FONT_SEMI, 10) if active else (FONT, 10))
            self.canvas.itemconfigure(parts["icon"], fill=c["accent"] if active else c["sidebar_muted"])
        self.canvas.itemconfigure(self.items["pill"], state="normal" if self.active else "hidden")

    def _paint_auto(self) -> None:
        c = self.colors
        self.canvas.itemconfigure(self.items["dot"], image=self.images["dot_on" if self.auto_running else "dot_off"])
        self.canvas.itemconfigure(self.items["auto_title"], text=self.auto_title)
        detail = self.auto_detail if len(self.auto_detail) <= 64 else self.auto_detail[:63] + "…"
        self.canvas.itemconfigure(self.items["auto_detail"], text=detail)
        if not self.auto_running:
            self.canvas.itemconfigure(self.items["ring"], state="hidden")
        self.canvas.itemconfigure(self.items["auto_title"], fill=c["sidebar_ink"])

    def _paint_modes(self) -> None:
        c = self.colors
        for side, mode in enumerate(("light", "dark")):
            on = self.theme == mode
            color = c["sidebar_ink"] if on else c["sidebar_muted"]
            self.canvas.itemconfigure(self.items[f"mode_icon{side}"], fill=c["accent"] if on else color)
            self.canvas.itemconfigure(self.items[f"mode_text{side}"], fill=color,
                                      font=(FONT_SEMI, 9) if on else (FONT, 9))

    def _place_badges(self) -> None:
        for page in list(self.badges):
            self._draw_badge(page)
        for page in list(self.tags):
            self._draw_tag(page)

    # ------------------------------------------------------------------ API
    def set_active(self, page: str, *, animate: bool = True) -> None:
        if page == self.active:
            return
        previous = self.active
        self.active = page
        self._paint_nav()
        target = self._row_top(page)
        if not previous or not animate:
            self._place_pill(target)
            return
        start = self.pill_y
        distance = abs(target - start)

        def step(t: float) -> None:
            stretch = math.sin(math.pi * min(1.0, t)) * min(self.px(14), distance * 0.25)
            self._place_pill(lerp(start, target, t), stretch)

        self.motion.tween("nav-pill", 420, step, ease=ease_out_back)

    def set_badge(self, page: str, count: int) -> None:
        if not self.canvas.winfo_exists():
            return
        self.canvas.delete(f"badge-{page}")
        self.badges.pop(page, None)
        if count and page in self.nav:
            self.badges[page] = str(count)
            self._draw_badge(page)
        if page in self.tags:
            self._draw_tag(page)

    def set_tag(self, page: str, text: str) -> None:
        """A small outlined label after a page's name, e.g. "BETA" (empty text removes it)."""
        if not self.canvas.winfo_exists():
            return
        self.canvas.delete(f"tag-{page}")
        self.tags.pop(page, None)
        if text and page in self.nav:
            self.tags[page] = text
            self._draw_tag(page)

    def _draw_tag(self, page: str) -> None:
        self.canvas.delete(f"tag-{page}")
        c, px = self.colors, self.px
        index = [key for key, _, _ in self.pages].index(page)
        y = self._row_center(index)
        right = px(WIDTH - INSET - 10)
        if page in self.badges:
            box = self.canvas.bbox(f"badge-{page}")
            if box:
                right = box[0] - px(5)
        label = self.canvas.create_text(right - px(6), y, text=self.tags[page], anchor="e", font=(EYEBROW, 7),
                                        fill=c["accent"], tags=(f"tag-{page}",))
        x0, _, x1, _ = self.canvas.bbox(label)
        pill = _round_rect(self.canvas, x0 - px(6), y - px(8), x1 + px(6), y + px(8), px(8), fill="",
                           outline=c["accent"], width=max(1, px(1)), tags=(f"tag-{page}",))
        self.canvas.tag_lower(pill, label)

    def _draw_badge(self, page: str) -> None:
        self.canvas.delete(f"badge-{page}")
        text = self.badges[page]
        c, px = self.colors, self.px
        index = [key for key, _, _ in self.pages].index(page)
        y = self._row_center(index)
        right = px(WIDTH - INSET - 10)
        label = self.canvas.create_text(right, y, text=text, anchor="e", font=(FONT_SEMI, 8), fill=c["accent_ink"],
                                        tags=(f"badge-{page}",))
        x0, y0, x1, y1 = self.canvas.bbox(label)
        pad = px(6)
        pill = _round_rect(self.canvas, x0 - pad, y - px(9), x1 + pad, y + px(9), px(9), fill=c["accent"],
                           outline="", tags=(f"badge-{page}",))
        self.canvas.tag_lower(pill, label)

    def set_auto(self, running: bool, title: str, detail: str) -> None:
        changed = running != self.auto_running
        self.auto_running, self.auto_title, self.auto_detail = running, title, detail
        self._paint_auto()
        if changed and running:
            self._pulse_once()

    def set_theme(self, name: str, colors: dict[str, str]) -> None:
        old = self.thumb_x
        self.theme = name
        self.colors = colors
        self.canvas.configure(background=colors["sidebar"])
        self._render_static()
        self._render_aurora()
        self._place_badges()
        target = self._thumb_target()
        self.motion.tween("theme-thumb", 380, lambda t: self._place_thumb(lerp(old, target, t)), ease=ease_out_back)

    # --------------------------------------------------------------- events
    def _paint_find(self) -> None:
        hot = self.hover == "find"
        c = self.colors
        self.canvas.itemconfigure(self.items["find_text"], fill=c["sidebar_ink"] if hot else c["sidebar_muted"])
        self.canvas.itemconfigure(self.items["find_icon"], fill=c["accent"] if hot else c["sidebar_muted"])

    def _region(self, x: float, y: float) -> str | None:
        px = self.px
        if self.on_find is not None and self.nav_top == NAV_TOP and self.find_box[0] <= x <= self.find_box[2] \
                and self.find_box[1] <= y <= self.find_box[3]:
            return "find"
        if px(INSET) <= x <= px(WIDTH - INSET):
            top = px(self.nav_top)
            if top <= y < self._nav_bottom():
                index = int((y - top) // px(self.item + GAP))
                if 0 <= index < len(self.pages):
                    return self.pages[index][0]
            for name, box in (("auto", self.auto_box), ("toggle", self.toggle_box), ("close", self.close_box)):
                if box[1] <= y <= box[3]:
                    return name
        return None

    def _motion(self, event: tk.Event) -> None:
        self._set_hover(self._region(event.x, event.y))

    def _set_hover(self, region: str | None) -> None:
        if region == self.hover:
            return
        self.hover = region
        canvas, px = self.canvas, self.px
        canvas.configure(cursor="hand2" if region else "")
        self.tooltip.hide()
        is_page = region in self.nav
        if is_page and region != self.active:
            canvas.coords(self.items["hover"], px(INSET), self._row_top(region))
            canvas.itemconfigure(self.items["hover"], state="normal")
        else:
            canvas.itemconfigure(self.items["hover"], state="hidden")
        canvas.itemconfigure(self.items["close_glass"], state="normal" if region == "close" else "hidden")
        self._paint_find()
        for key, parts in self.nav.items():
            if key == self.active:
                continue
            canvas.itemconfigure(parts["text"], fill=self.colors["sidebar_ink"] if key == region
                                 else self.colors["sidebar_muted"])
        if is_page:
            index = [key for key, _, _ in self.pages].index(region)
            self._nudge(region)
            self.tooltip.schedule_at(f"Ctrl+{index + 1}", canvas.winfo_rootx() + px(WIDTH - 8),
                                     canvas.winfo_rooty() + int(self._row_top(region)) + px(8))
        elif region == "auto":
            self.tooltip.schedule_at("Click to switch auto-tidy on or off. While on, new files in your inbox "
                                     "folders are sorted automatically every few seconds.",
                                     canvas.winfo_rootx() + px(WIDTH - 8), canvas.winfo_rooty() + int(self.auto_box[1]))
        elif region == "toggle":
            self.tooltip.schedule_at("Ctrl+T", canvas.winfo_rootx() + px(WIDTH - 8),
                                     canvas.winfo_rooty() + int(self.toggle_box[1]))
        elif region == "find":
            self.tooltip.schedule_at("Find any file the organizer has moved, by any name it has had",
                                     canvas.winfo_rootx() + px(WIDTH - 8), canvas.winfo_rooty() + int(self.find_box[1]))

    def _nudge(self, page: str) -> None:
        """Slide a hovered nav label a touch to the right and back."""
        parts = self.nav[page]
        index = [key for key, _, _ in self.pages].index(page)
        y = self._row_center(index)
        base = self.px(INSET + 44)

        def step(t: float) -> None:
            offset = math.sin(math.pi * t) * self.px(3)
            self.canvas.coords(parts["text"], base + offset, y)

        self.motion.tween(f"nudge-{page}", 260, step, ease=ease_out_cubic)

    def _click(self, event: tk.Event) -> None:
        region = self._region(event.x, event.y)
        self.tooltip.hide()
        if region in self.nav:
            self.on_page(region)  # type: ignore[arg-type]
        elif region == "auto":
            self.on_auto()
        elif region == "toggle":
            half = self.px(WIDTH / 2)
            self.on_theme("dark" if event.x >= half else "light")
        elif region == "close":
            self.on_close()
        elif region == "find" and self.on_find is not None:
            self.on_find()

    # --------------------------------------------------------------- motion
    def _pulse_once(self) -> None:
        self._ring_phase(0.0)

    def _ring_phase(self, phase: float | None) -> None:
        ring = self.items["ring"]
        if phase is None or not self.auto_running:
            self.canvas.itemconfigure(ring, state="hidden")
            return
        x, y = self.canvas.coords(self.items["dot"])
        radius = self.px(5) + self.px(9) * phase
        self.canvas.coords(ring, x - radius, y - radius, x + radius, y + radius)
        base = glass.mix(self.colors["glass"], self.colors["aurora_top"], 0.5) if self.colors["mode"] == "light" \
            else self.colors["sidebar"]
        self.canvas.itemconfigure(ring, state="normal", outline=glass.mix(self.colors["mint"], base, phase ** 0.7))

    def _ambient(self, t: float | None) -> None:
        canvas, px = self.canvas, self.px
        if t is None:  # window went to the background: settle everything
            self._ring_phase(None)
            if self.mascot_room:
                canvas.coords(self.items["mascot"], *self.mascot_center)
            return
        dx, dy = px(DRIFT[0]), px(DRIFT[1])
        x = round(-dx + dx * math.sin(t / 9.0))
        y = round(-dy + dy * math.sin(t / 13.0 + 1.3))
        if tuple(canvas.coords(self.items["aurora"])) != (float(x), float(y)):
            canvas.coords(self.items["aurora"], x, y)
        if self.auto_running:
            self._ring_phase((t % 1.8) / 1.8)
        if self.mascot_room:
            cx, cy = self.mascot_center
            bob = round(px(4) * math.sin(t * 2 * math.pi / 3.6))
            if canvas.coords(self.items["mascot"])[1] != cy + bob:
                canvas.coords(self.items["mascot"], cx, cy + bob)
            base = self.colors["aurora_top"] if self.colors["mode"] == "dark" else glass.mix(
                self.colors["aurora_top"], "#ffffff", 0.3)
            for index in range(3):
                glow = (math.sin(t * (1.7 + index * 0.6) + index * 2.1) + 1) / 2
                color = (self.colors["spark"], self.colors["spark2"], self.colors["spark"])[index]
                canvas.itemconfigure(self.items[f"spark{index}"], fill=glass.mix(base, color, 0.25 + 0.75 * glow))


def _round_rect(canvas: tk.Canvas, x0: float, y0: float, x1: float, y1: float, radius: float, **options: object) -> int:
    r = min(radius, (x1 - x0) / 2, (y1 - y0) / 2)
    points = (x0 + r, y0, x1 - r, y0, x1, y0, x1, y0 + r, x1, y1 - r, x1, y1, x1 - r, y1, x0 + r, y1,
              x0, y1, x0, y1 - r, x0, y0 + r, x0, y0)
    return canvas.create_polygon(points, smooth=True, splinesteps=12, **options)
