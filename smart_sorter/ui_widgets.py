"""Reusable Tk pieces: theming registry, tooltips, toasts, stat tiles, charts."""
from __future__ import annotations

import math
import time
import tkinter as tk
from tkinter import ttk
from typing import Callable, Iterable, Sequence


from . import ui_glass as glass
from .ui_motion import Motion, ease_in_out_cubic, ease_out_back, ease_out_cubic, number_tween
from .ui_theme import CHART, EYEBROW, FONT, FONT_SEMI, NUMERIC, alpha, icon


class Painter:
    """Remembers which palette colour each plain-Tk widget option uses.

    ttk widgets follow the style; classic Tk widgets (Frame, Label, Canvas,
    Text, Listbox) need recolouring by hand when the theme changes.
    """

    def __init__(self, colors: dict[str, str]) -> None:
        self.colors = colors
        self.items: list[tuple[tk.Misc, dict[str, str]]] = []

    def __call__(self, widget, **roles: str):
        self.items.append((widget, roles))
        widget.configure(**{option: self.colors[key] for option, key in roles.items()})
        return widget

    def repaint(self, colors: dict[str, str]) -> None:
        self.colors = colors
        alive: list[tuple[tk.Misc, dict[str, str]]] = []
        for widget, roles in self.items:
            try:
                if not widget.winfo_exists():
                    continue
                widget.configure(**{option: colors[key] for option, key in roles.items()})
                alive.append((widget, roles))
            except tk.TclError:
                continue
        self.items = alive


def _fade_in(window: tk.Toplevel, target: float = 1.0, duration: float = 0.14) -> None:
    """Fade a popup window in with its own tiny loop (works without Motion)."""
    start = time.perf_counter()

    def step() -> None:
        try:
            t = min(1.0, (time.perf_counter() - start) / duration)
            window.attributes("-alpha", target * ease_out_cubic(t))
            if t < 1.0:
                window.after(15, step)
        except tk.TclError:
            pass

    try:
        window.attributes("-alpha", 0.0)
    except tk.TclError:
        return
    step()


class Tooltip:
    """A small rounded hint that fades in after hovering a widget for a moment.

    Bound to a widget, or driven by hand with ``show_at``/``hide`` (canvas parts).
    """

    def __init__(self, widget: tk.Misc, text: str | Callable[[], str], colors: Callable[[], dict[str, str]], *,
                 bind: bool = True) -> None:
        self.widget = widget
        self.text = text
        self.colors = colors
        self.window: tk.Toplevel | None = None
        self.pending: str | None = None
        if bind:
            widget.bind("<Enter>", self._schedule, add="+")
            widget.bind("<Leave>", self._hide, add="+")
            widget.bind("<ButtonPress>", self._hide, add="+")
            widget.bind("<Destroy>", self._hide, add="+")

    def _schedule(self, event: object = None) -> None:
        self._cancel()
        self.pending = self.widget.after(550, self._show)

    def _cancel(self) -> None:
        if self.pending:
            try:
                self.widget.after_cancel(self.pending)
            except tk.TclError:
                pass
            self.pending = None

    def _show(self) -> None:
        self.pending = None
        x = self.widget.winfo_rootx() + 8
        y = self.widget.winfo_rooty() + self.widget.winfo_height() + 6
        self.show_at(self.text() if callable(self.text) else self.text, x, y)

    def schedule_at(self, text: str, x: int, y: int) -> None:
        self._cancel()
        self.pending = self.widget.after(550, lambda: (setattr(self, "pending", None), self.show_at(text, x, y)))

    def show_at(self, text: str, x: int, y: int) -> None:
        if not text or self.window is not None:
            return
        colors = self.colors()
        try:
            self.window = tk.Toplevel(self.widget)
        except tk.TclError:
            return
        self.window.wm_overrideredirect(True)
        self.window.attributes("-topmost", True)
        self.window.configure(background=colors["toast"])
        scale = max(1.0, self.widget.winfo_fpixels("1i") / 96)
        tk.Label(self.window, text=text, justify="left", wraplength=int(320 * scale), padx=int(10 * scale),
                 pady=int(6 * scale), background=colors["toast"], foreground=colors["toast_ink"],
                 font=(FONT, 9)).pack()
        self.window.wm_geometry(f"+{x}+{y}")
        glass.style_window(self.window, dark=True, border=colors["toast_edge"])
        _fade_in(self.window, 0.97)

    def hide(self) -> None:
        self._hide()

    def _hide(self, event: object = None) -> None:
        self._cancel()
        if self.window is not None:
            try:
                self.window.destroy()
            except tk.TclError:
                pass
            self.window = None


class Toast:
    """A rounded message card that floats up from the bottom of the window,
    with optional action links, and fades away on its own."""

    ICONS = {"✓": ("good", "check"), "↺": ("accent", "undo")}

    def __init__(self, parent: tk.Misc, paint: Painter, scale: float = 1.0, motion: Motion | None = None) -> None:
        self.parent = parent
        self.paint = paint
        self.scale = scale
        self.motion = motion
        self.window: tk.Toplevel | None = None
        self.frame: tk.Frame | None = None
        self.timer: str | None = None
        self.offset = 0.0
        parent.winfo_toplevel().bind("<Configure>", lambda event: self._place(), add="+")

    def px(self, value: float) -> int:
        return int(round(value * self.scale))

    def show(self, message: str, actions: Sequence[tuple[str, Callable[[], None]]] = (), *,
             duration_ms: int = 9000, tone: str = "toast") -> None:
        self.hide(animate=False)
        colors = self.paint.colors
        background = colors[tone] if tone in colors else colors["toast"]
        kind = None
        for glyph, spec in self.ICONS.items():
            if message.startswith(glyph):
                kind = spec
                message = message[len(glyph):].strip()
                break
        window = tk.Toplevel(self.parent)
        window.withdraw()
        window.wm_overrideredirect(True)
        window.configure(background=background)
        try:
            window.transient(self.parent.winfo_toplevel())
        except tk.TclError:
            pass
        frame = tk.Frame(window, background=background, padx=self.px(14), pady=self.px(10))
        frame.pack(fill="both", expand=True)
        color_key, icon_name = kind or ("accent", "spark")
        glyph, family = icon(icon_name)
        badge = tk.Label(frame, text=glyph, font=(family, 11), background=background,
                         foreground=colors["good"] if color_key == "good" else colors["toast_action"])
        badge.pack(side="left", padx=(0, self.px(10)))
        tk.Label(frame, text=message, background=background, foreground=colors["toast_ink"],
                 font=(FONT, 10), justify="left", wraplength=self.px(380)).pack(side="left")
        for label, callback in actions:
            link = tk.Label(frame, text=label, background=background, foreground=colors["toast_action"],
                            font=(FONT_SEMI, 10), cursor="hand2", padx=self.px(8))
            link.pack(side="left")
            link.bind("<Button-1>", lambda event, run=callback: (self.hide(), run()))
            link.bind("<Enter>", lambda event, widget=link: widget.configure(foreground=colors["toast_ink"]))
            link.bind("<Leave>", lambda event, widget=link: widget.configure(foreground=colors["toast_action"]))
        close_glyph, close_family = icon("close")
        close = tk.Label(frame, text=close_glyph, background=background, foreground=colors["toast_muted"],
                         font=(close_family, 8), cursor="hand2", padx=self.px(4))
        close.pack(side="left", padx=(self.px(6), 0))
        close.bind("<Button-1>", lambda event: self.hide())
        self.window, self.frame = window, frame
        if self._parent_visible():
            self.offset = self.px(16)
            self._place()
            window.deiconify()
            glass.style_window(window, dark=True, border=colors["toast_edge"])
            self._animate_in()
        if duration_ms:
            self.timer = self.parent.after(duration_ms, self.hide)

    def _parent_visible(self) -> bool:
        try:
            top = self.parent.winfo_toplevel()
            return top.state() in ("normal", "zoomed") and bool(top.winfo_viewable())
        except tk.TclError:
            return False

    def _place(self) -> None:
        window = self.window
        if window is None:
            return
        try:
            window.update_idletasks()
            width, height = window.winfo_reqwidth(), window.winfo_reqheight()
            x = self.parent.winfo_rootx() + self.parent.winfo_width() - width - self.px(28)
            y = self.parent.winfo_rooty() + self.parent.winfo_height() - height - self.px(62) + int(self.offset)
            window.geometry(f"+{x}+{y}")
        except tk.TclError:
            pass

    def _animate_in(self) -> None:
        window = self.window
        if window is None:
            return
        start = self.offset

        def step(t: float) -> None:
            if self.window is not window:
                return
            self.offset = start * (1 - t)
            window.attributes("-alpha", 0.98 * min(1.0, t * 1.4))
            self._place()

        if self.motion is not None:
            self.motion.tween("toast", 340, step, ease=ease_out_back)
        else:
            step(1.0)

    def hide(self, animate: bool = True) -> None:
        if self.timer:
            try:
                self.parent.after_cancel(self.timer)
            except tk.TclError:
                pass
            self.timer = None
        window = self.window
        self.window = self.frame = None
        if window is None:
            return
        if self.motion is not None:
            self.motion.cancel("toast")

        def destroy() -> None:
            try:
                window.destroy()
            except tk.TclError:
                pass

        if animate and self.motion is not None and self.motion.enabled:
            try:
                if not window.winfo_viewable():
                    destroy()
                    return
            except tk.TclError:
                return
            self.motion.tween(f"toast-out-{id(window)}", 160,
                              lambda t: window.attributes("-alpha", 0.98 * (1 - t)), done=destroy)
        else:
            destroy()


class ScrollableFrame(ttk.Frame):
    """A vertically scrolling container; put children in ``.body``."""

    def __init__(self, parent: tk.Misc, paint: Painter, *, style: str = "Card.TFrame",
                 surface: str = "card") -> None:
        super().__init__(parent, style=style)
        self.canvas = paint(tk.Canvas(self, highlightthickness=0, borderwidth=0), background=surface)
        self.scrollbar = ttk.Scrollbar(self, orient="vertical", command=self.canvas.yview,
                                       style="Vertical.TScrollbar" if surface == "card" else "Bg.Vertical.TScrollbar")
        self.body = ttk.Frame(self.canvas, style=style)
        self.window = self.canvas.create_window((0, 0), window=self.body, anchor="nw")
        self.canvas.configure(yscrollcommand=self.scrollbar.set)
        self.canvas.grid(row=0, column=0, sticky="nsew")
        self.scrollbar.grid(row=0, column=1, sticky="ns")
        self.columnconfigure(0, weight=1)
        self.rowconfigure(0, weight=1)
        self.body.bind("<Configure>", lambda event: self.canvas.configure(scrollregion=self.canvas.bbox("all")))
        self.canvas.bind("<Configure>", lambda event: self.canvas.itemconfigure(self.window, width=event.width))
        self.bind("<Enter>", lambda event: self.bind_all("<MouseWheel>", self._wheel))
        self.bind("<Leave>", lambda event: self.unbind_all("<MouseWheel>"))

    def _wheel(self, event: tk.Event) -> None:
        if self.body.winfo_height() > self.canvas.winfo_height():
            self.canvas.yview_scroll(int(-event.delta / 120), "units")


class EmptyState(tk.Frame):
    """A friendly placeholder: an icon, a short title and a hint underneath.

    ``configure(text=...)`` takes "Title\\nHint" like the plain label it replaced.
    """

    def __init__(self, parent: tk.Misc, paint: Painter, *, icon_name: str, text: str, scale: float = 1.0,
                 action: tuple[str, Callable[[], None]] | None = None) -> None:
        super().__init__(parent)
        paint(self, background="card")
        glyph, family = icon(icon_name)
        self.badge = paint(tk.Label(self, text=glyph, font=(family, 20)), background="card", foreground="accent")
        self.badge.pack(pady=(0, int(6 * scale)))
        self.title = paint(tk.Label(self, font=(FONT_SEMI, 11), justify="center"), background="card", foreground="ink")
        self.title.pack()
        self.hint = paint(tk.Label(self, font=(FONT, 9), justify="center"), background="card", foreground="muted")
        self.hint.pack(pady=(int(2 * scale), 0))
        self.button: ttk.Button | None = None
        if action is not None:
            label, command = action
            self.button = ttk.Button(self, text=label, style="Primary.TButton", command=command)
            self.button.pack(side="bottom", pady=(int(12 * scale), 0))
        self._set_text(text)

    def _set_text(self, text: str) -> None:
        title, _, hint = text.partition("\n")
        self.title.configure(text=title)
        self.hint.configure(text=hint)
        if not hint:
            self.hint.pack_forget()
        elif self.button is not None:
            self.hint.pack(pady=(2, 0), before=self.button)
        else:
            self.hint.pack(pady=(2, 0))

    def configure(self, cnf=None, **kw):  # type: ignore[override]
        text = kw.pop("text", None)
        if text is not None:
            self._set_text(str(text))
        if cnf or kw:
            return super().configure(cnf, **kw)
        return None

    config = configure


class StatTile:
    """A frosted number tile: gradient icon badge, small caps label, a value
    that counts up when it changes, and a soft glow in the tile's colour."""

    def __init__(self, parent: tk.Misc, *, title: str, variable: tk.StringVar, icon_name: str, tint: str,
                 colors: Callable[[], dict[str, str]], motion: Motion, scale: float, height: int = 54) -> None:
        self.title = title
        self.variable = variable
        self.icon_name = icon_name
        self.tint = tint
        self.colors = colors
        self.motion = motion
        self.scale = scale
        self.canvas = tk.Canvas(parent, height=self.px(height), highlightthickness=0, borderwidth=0,
                                background=colors()["bg"])
        self.image: tk.PhotoImage | None = None
        self.cache: dict[tuple[int, int, str], object] = {}  # (w, h, theme) -> rendered tile
        self.size = (0, 0)
        self.job: str | None = None
        self.shown = variable.get()
        self.items: dict[str, int] = {}
        self.dead = False
        self.canvas.bind("<Configure>", lambda event: self._schedule())
        self.canvas.bind("<Destroy>", lambda event: self._destroyed(), add="+")
        variable.trace_add("write", lambda *args: self._value_changed())

    def _destroyed(self) -> None:
        self.dead = True
        self.stop()

    def px(self, value: float) -> int:
        return int(round(value * self.scale))

    def grid(self, **options: object) -> None:
        self.canvas.grid(**options)

    def _schedule(self) -> None:
        self.stop()
        if self.dead:
            return
        delay = 1 if not self.items else 70
        self.job = self.canvas.after(delay, self.render)

    def stop(self) -> None:
        if self.job:
            try:
                self.canvas.after_cancel(self.job)
            except tk.TclError:
                pass
            self.job = None

    def margins(self) -> tuple[int, int, int, int]:
        return self.px(4), self.px(1), self.px(4), self.px(7)

    def render(self) -> None:
        self.stop()  # a direct call (theme change) replaces any pending one
        c = self.colors()
        width, height = self.canvas.winfo_width(), self.canvas.winfo_height()
        if width < 20 or height < 20:
            return
        self.canvas.configure(background=c["bg"])
        ml, mt, mr, mb = self.margins()
        badge = self.px(30)
        top = mt + (height - mt - mb - badge) // 2 - self.px(6)
        key = (width, height, c["mode"])
        flat = self.cache.get(key)
        if flat is None:
            flat = self._paint(c, width, height, badge, top)
            self.cache[key] = flat
        self.image = glass.photo(self.canvas, flat)  # type: ignore[arg-type]
        self.canvas.delete("all")
        self.items["bg"] = self.canvas.create_image(0, 0, image=self.image, anchor="nw")
        glyph, family = icon(self.icon_name)
        center_x, center_y = ml + self.px(14) + badge / 2, top + self.px(6) + badge / 2
        self.items["icon"] = self.canvas.create_text(center_x, center_y, text=glyph, fill="#ffffff",
                                                     font=(family, 11))
        text_x = ml + self.px(54)
        middle = mt + (height - mt - mb) / 2
        self.items["title"] = self.canvas.create_text(text_x, middle - self.px(9), text=self.title.upper(),
                                                      anchor="w", fill=c["stat_label"], font=(EYEBROW, 7))
        self.items["value"] = self.canvas.create_text(text_x, middle + self.px(8), text=self._fit(self.shown),
                                                      anchor="w", fill=c["stat_ink"], font=(NUMERIC, 15))
        self.size = (width, height)

    def _paint(self, c: dict[str, str], width: int, height: int, badge: int, top: int):
        ml, mt, mr, mb = self.margins()
        tint = c[self.tint]
        picture = glass.panel((width, height), self.px(14), glass.rgba(c["card"]), margin=(ml, mt, mr, mb),
                              border=(glass.rgba(c["edge_top"]), glass.rgba(c["edge"])),
                              shadow=glass.rgba(c["shadow"], alpha(c, "shadow_alpha")), shadow_blur=self.px(4),
                              shadow_offset=(0, self.px(2)),
                              glow=(glass.rgba(tint, 0.16 if c["mode"] == "light" else 0.24), 0.97, 0.05, 0.7))
        orb = glass.orb(badge, glass.mix(tint, "#ffffff", 0.18), glass.mix(tint, c["accent2"], 0.35),
                        glow=0.35, margin=self.px(6))
        picture.alpha_composite(orb, (ml + self.px(8), top))
        return glass.flatten(picture, c["bg"])

    def _fit(self, text: str) -> str:
        room = max(4, int((self.canvas.winfo_width() - self.px(70)) / self.px(10)))
        return text if len(text) <= room else text[: room - 1] + "…"

    def _value_changed(self) -> None:
        new = self.variable.get()
        old = self.shown
        self.shown = new
        if "value" not in self.items or self.dead:
            return
        counter = number_tween(old, new)
        item = self.items["value"]
        if counter is None:
            self.canvas.itemconfigure(item, text=self._fit(new))
            self._pop()
            return
        self.motion.tween(f"tile-{id(self)}", 650, lambda t: self.canvas.itemconfigure(item, text=counter(t)),
                          ease=ease_out_cubic)
        self._pop()

    def _pop(self) -> None:
        """A little lift of the icon when the number changes."""
        item = self.items.get("icon")
        if item is None:
            return
        x, base_y = self.canvas.coords(item)

        def step(t: float) -> None:
            lift = math.sin(math.pi * t) * self.px(3)
            self.canvas.coords(item, x, base_y - lift)

        self.motion.tween(f"tile-pop-{id(self)}", 420, step, ease=ease_in_out_cubic,
                          done=lambda: self.canvas.coords(item, x, base_y))

    def repaint(self) -> None:
        self.render()


class ShimmerBar(tk.Canvas):
    """A slim capsule progress bar: a gleam sweeps across while busy, and it
    fills smoothly once the total is known. Mirrors the ttk.Progressbar calls
    the app makes (start, stop, configure mode/maximum/value)."""

    def __init__(self, parent: tk.Misc, *, colors: Callable[[], dict[str, str]], scale: float,
                 length: int = 150) -> None:
        self._colors = colors
        self._scale = scale
        height = max(6, int(round(8 * scale)))
        super().__init__(parent, width=int(length * scale), height=height, highlightthickness=0, borderwidth=0,
                         background=colors()["bg"])
        self._mode = "indeterminate"
        self._maximum = 100.0
        self._value = 0.0
        self._shown = 0.0
        self._job: str | None = None
        self._start = time.perf_counter()
        self.bind("<Configure>", lambda event: self._draw())

    def configure(self, cnf=None, **kw):  # type: ignore[override]
        mode = kw.pop("mode", None)
        maximum = kw.pop("maximum", None)
        value = kw.pop("value", None)
        if mode is not None:
            self._mode = str(mode)
        if maximum is not None:
            self._maximum = max(1.0, float(maximum))
        if value is not None:
            self._value = float(value)
            if self._mode == "determinate" and self._job is None:
                self._shown = self._value
        if cnf or kw:
            return super().configure(cnf, **kw)
        self._draw()
        return None

    config = configure

    def start(self, interval: int = 12) -> None:
        self._start = time.perf_counter()
        if self._job is None:
            self._tick()

    def stop(self) -> None:
        if self._job is not None:
            try:
                self.after_cancel(self._job)
            except tk.TclError:
                pass
            self._job = None
        self._draw()

    def _tick(self) -> None:
        self._job = None
        if self._mode == "determinate":
            self._shown += (self._value - self._shown) * 0.25
        self._draw()
        try:
            self._job = self.after(30, self._tick)
        except tk.TclError:
            self._job = None

    def repaint(self) -> None:
        self.configure(background=self._colors()["bg"])
        self._draw()

    def _draw(self) -> None:
        try:
            width, height = self.winfo_width(), self.winfo_height()
        except tk.TclError:
            return
        if width < 4:
            return
        c = self._colors()
        self.delete("all")
        thick = height - 2
        y = height / 2
        r = thick / 2
        self.create_line(r + 1, y, width - r - 1, y, width=thick, capstyle="round", fill=c["trough"])
        if self._mode == "determinate":
            fraction = max(0.0, min(1.0, self._shown / self._maximum))
            if fraction > 0:
                end = r + 1 + (width - 2 * r - 2) * fraction
                self.create_line(r + 1, y, max(r + 1.5, end), y, width=thick, capstyle="round", fill=c["accent"])
            return
        if self._job is None:
            return
        phase = ((time.perf_counter() - self._start) / 1.25) % 1.0
        eased = ease_in_out_cubic(phase)
        span = width * 0.38
        head = -span + (width + span) * eased
        for offset, color in ((0.0, c["accent2"]), (span * 0.35, c["accent"])):
            x0 = max(r + 1, head + offset)
            x1 = min(width - r - 1, head + span)
            if x1 > x0:
                self.create_line(x0, y, x1, y, width=thick, capstyle="round", fill=color)


def _stagger(progress: float, index: int, count: int) -> float:
    if progress >= 1:
        return 1.0
    spread = 0.35
    local = progress * (1 + spread) - spread * index / max(1, count - 1)
    return ease_out_cubic(max(0.0, min(1.0, local)))


def draw_hbars(canvas: tk.Canvas, items: Iterable[tuple[str, int]], colors: dict[str, str], *,
               empty: str = "Nothing to show yet", scale: float = 1.0, progress: float = 1.0,
               value_format: Callable[[int], str] = lambda value: f"{value:,}") -> None:
    """Rounded horizontal bars on faint tracks; ``progress`` grows them in."""
    canvas.delete("all")
    items = list(items)
    s = scale
    width = max(canvas.winfo_width(), int(240 * s))
    if not items:
        canvas.create_text(width / 2, 50 * s, text=empty, fill=colors["muted"], font=(FONT, 10))
        return
    peak = max(value for _, value in items) or 1
    label_width = min(int(150 * s), max(int(90 * s), int(width * 0.3)))
    bar_room = max(40 * s, width - label_width - 64 * s)
    row = 26 * s
    thick = 10 * s
    for index, (label, value) in enumerate(items):
        y = 13 * s + index * row
        grow = _stagger(progress, index, len(items))
        canvas.create_text(label_width - 12 * s, y, text=label[:22], anchor="e", fill=colors["ink"], font=(FONT, 9))
        x0 = label_width + thick / 2
        canvas.create_line(x0, y, label_width + bar_room - thick / 2, y, width=thick, capstyle="round",
                           fill=colors["soft"] if colors["mode"] == "light" else colors["row_alt"])
        length = max(thick * 0.6, bar_room * value / peak) * grow
        x1 = max(x0 + 0.5, label_width + length - thick / 2)
        canvas.create_line(x0, y, x1, y, width=thick, capstyle="round", fill=CHART[index % len(CHART)])
        shown = int(round(value * grow))
        canvas.create_text(label_width + bar_room + 8 * s, y, text=value_format(shown), anchor="w",
                           fill=colors["muted"], font=(FONT_SEMI, 9))
    canvas.configure(height=int(max(60 * s, 8 * s + len(items) * row)))


def draw_meters(canvas: tk.Canvas, drives: Sequence[tuple[str, int, int, str]], colors: dict[str, str], *,
                scale: float = 1.0, progress: float = 1.0, warn_at: float = 0.9) -> None:
    """One usage meter per drive: ``(title, used, total, note)``.

    The title sits over a rounded track that fills to the used share (amber
    once the drive is ``warn_at`` full); free space is printed on the right and
    the note underneath. ``progress`` grows the fills in.
    """
    from .formatting import format_size

    canvas.delete("all")
    s = scale
    width = max(canvas.winfo_width(), int(200 * s))
    if not drives:
        canvas.create_text(width / 2, 30 * s, text="No drives to show", fill=colors["muted"], font=(FONT, 10))
        canvas.configure(height=int(60 * s))
        return
    block = (86 if any(note for *_, note in drives) else 66) * s
    thick = 10 * s
    left, right = 4 * s, width - 4 * s
    for index, (title, used, total, note) in enumerate(drives):
        top = index * block
        grow = _stagger(progress, index, len(drives))
        canvas.create_text(left, top + 10 * s, text=title, anchor="w", fill=colors["ink"], font=(FONT_SEMI, 10))
        free = max(0, total - used)
        canvas.create_text(right, top + 10 * s, text=f"{format_size(free)} free", anchor="e",
                           fill=colors["muted"], font=(FONT, 9))
        y = top + 30 * s
        x0, x1 = left + thick / 2, right - thick / 2
        canvas.create_line(x0, y, x1, y, width=thick, capstyle="round",
                           fill=colors["soft"] if colors["mode"] == "light" else colors["row_alt"])
        share = (used / total) if total else 0.0
        fill = colors["warn"] if share >= warn_at else CHART[0]
        if share > 0:
            end = x0 + max(0.5, (x1 - x0) * min(1.0, share) * grow)
            canvas.create_line(x0, y, end, y, width=thick, capstyle="round", fill=fill)
        canvas.create_text(left, top + 42 * s, text=f"{format_size(used)} of {format_size(total)} used", anchor="nw",
                           fill=colors["muted"], font=(FONT, 8))
        if note:
            canvas.create_text(left, top + 58 * s, text=note, anchor="nw", fill=colors["muted"], font=(FONT, 8),
                               width=max(1, right - left))
    canvas.configure(height=int(len(drives) * block))


def draw_columns(canvas: tk.Canvas, items: Sequence[tuple[str, int]], colors: dict[str, str], *,
                 scale: float = 1.0, progress: float = 1.0) -> None:
    """Rounded vertical columns (files per month) that rise from the baseline."""
    canvas.delete("all")
    width = max(canvas.winfo_width(), int(240 * scale))
    height = max(canvas.winfo_height(), int(150 * scale))
    if not items:
        return
    peak = max(value for _, value in items) or 1
    slot = width / len(items)
    base = height - 26 * scale          # bottom of the columns
    ceiling = 22 * scale                # leaves room for the value above the tallest one
    thick = min(slot * 0.34, 22 * scale)
    canvas.create_line(0, base + 4 * scale, width, base + 4 * scale, fill=colors["edge"])
    for index, (label, value) in enumerate(items):
        grow = _stagger(progress, index, len(items))
        x = (index + 0.5) * slot
        top = base - (base - ceiling) * value / peak * grow
        if value and base - top > thick:
            color = CHART[0] if index == len(items) - 1 else glass.mix(CHART[0], colors["card"], 0.45)
            canvas.create_line(x, base - thick / 2, x, top + thick / 2, width=thick, capstyle="round", fill=color)
        elif value:
            canvas.create_oval(x - thick / 2, base - thick, x + thick / 2, base, fill=CHART[0], outline="")
            top = base - thick
        else:
            canvas.create_line(x - thick / 2, base - 2 * scale, x + thick / 2, base - 2 * scale, width=3 * scale,
                               capstyle="round", fill=colors["border"])
            top = base - 2 * scale
        canvas.create_text(x, top - 9 * scale, text=f"{int(round(value * grow)):,}",
                           fill=colors["muted"], font=(FONT_SEMI, 8))
        canvas.create_text(x, base + 15 * scale, text=label, fill=colors["ink"], font=(FONT, 9))
