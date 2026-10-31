"""Reusable Tk pieces: theming registry, tooltips, toasts, charts, scrolling."""
from __future__ import annotations

import tkinter as tk
from tkinter import ttk
from typing import Callable, Iterable, Sequence

from .ui_theme import CHART, FONT, SYMBOL_FONT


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


class Tooltip:
    """A small hint that appears after hovering a widget for a moment."""

    def __init__(self, widget: tk.Misc, text: str | Callable[[], str], colors: Callable[[], dict[str, str]]) -> None:
        self.widget = widget
        self.text = text
        self.colors = colors
        self.window: tk.Toplevel | None = None
        self.pending: str | None = None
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
        text = self.text() if callable(self.text) else self.text
        if not text or self.window is not None:
            return
        colors = self.colors()
        self.window = tk.Toplevel(self.widget)
        self.window.wm_overrideredirect(True)
        self.window.attributes("-topmost", True)
        scale = max(1.0, self.widget.winfo_fpixels("1i") / 96)
        tk.Label(self.window, text=text, justify="left", wraplength=int(320 * scale), padx=10, pady=6,
                 background=colors["toast"], foreground=colors["toast_ink"], font=(FONT, 9)).pack()
        x = self.widget.winfo_rootx() + 8
        y = self.widget.winfo_rooty() + self.widget.winfo_height() + 6
        self.window.wm_geometry(f"+{x}+{y}")

    def _hide(self, event: object = None) -> None:
        self._cancel()
        if self.window is not None:
            try:
                self.window.destroy()
            except tk.TclError:
                pass
            self.window = None


class Toast:
    """An in-window message with optional action links that fades out."""

    def __init__(self, parent: tk.Misc, paint: Painter, scale: float = 1.0) -> None:
        self.parent = parent
        self.paint = paint
        self.scale = scale
        self.frame: tk.Frame | None = None
        self.timer: str | None = None

    def show(self, message: str, actions: Sequence[tuple[str, Callable[[], None]]] = (), *,
             duration_ms: int = 9000, tone: str = "toast") -> None:
        self.hide()
        colors = self.paint.colors
        frame = tk.Frame(self.parent, background=colors[tone], padx=14, pady=10)
        tk.Label(frame, text=message, background=colors[tone], foreground=colors["toast_ink"],
                 font=(FONT, 10), justify="left", wraplength=int(420 * self.scale)).pack(side="left")
        for label, callback in actions:
            link = tk.Label(frame, text=label, background=colors[tone], foreground=colors["toast_action"],
                            font=(FONT, 10, "bold"), cursor="hand2", padx=8)
            link.pack(side="left")
            link.bind("<Button-1>", lambda event, run=callback: (self.hide(), run()))
        close = tk.Label(frame, text="✕", background=colors[tone], foreground=colors["toast_ink"],
                         font=(SYMBOL_FONT, 10), cursor="hand2", padx=4)
        close.pack(side="left", padx=(6, 0))
        close.bind("<Button-1>", lambda event: self.hide())
        frame.place(relx=1.0, rely=1.0, x=-int(24 * self.scale), y=-int(58 * self.scale), anchor="se")
        frame.lift()
        self.frame = frame
        if duration_ms:
            self.timer = self.parent.after(duration_ms, self.hide)

    def hide(self) -> None:
        if self.timer:
            try:
                self.parent.after_cancel(self.timer)
            except tk.TclError:
                pass
            self.timer = None
        if self.frame is not None:
            self.frame.destroy()
            self.frame = None


class ScrollableFrame(ttk.Frame):
    """A vertically scrolling container; put children in ``.body``."""

    def __init__(self, parent: tk.Misc, paint: Painter, *, style: str = "Card.TFrame") -> None:
        super().__init__(parent, style=style)
        self.canvas = paint(tk.Canvas(self, highlightthickness=0, borderwidth=0), background="card")
        self.scrollbar = ttk.Scrollbar(self, orient="vertical", command=self.canvas.yview)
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


def draw_folder(canvas: tk.Canvas, colors: dict[str, str], *, scale: float = 1.0) -> None:
    """The friendly folder mascot, redrawn in the current palette."""
    canvas.delete("all")
    s = scale

    def pts(*values: float) -> list[float]:
        return [value * s for value in values]

    canvas.create_oval(*pts(14, 22, 162, 164), fill=colors["blob"], outline="")
    canvas.create_polygon(*pts(27, 70, 27, 54, 75, 54, 88, 68, 149, 68, 149, 141, 27, 141), fill=colors["folder_back"], outline="")
    canvas.create_polygon(*pts(45, 43, 117, 36, 128, 108, 56, 117), fill=colors["paper"], outline="")
    canvas.create_line(*pts(61, 61, 104, 56), fill=colors["paper_line"], width=max(2, int(4 * s)))
    canvas.create_line(*pts(63, 74, 109, 69), fill=colors["paper_line"], width=max(2, int(4 * s)))
    canvas.create_polygon(*pts(21, 82, 157, 82, 145, 146, 33, 146), fill=colors["folder_front"], outline="")
    canvas.create_oval(*pts(69, 104, 75, 110), fill=colors["face"], outline="")
    canvas.create_oval(*pts(106, 104, 112, 110), fill=colors["face"], outline="")
    canvas.create_arc(*pts(81, 105, 100, 122), start=190, extent=160, style="arc", outline=colors["face"], width=2)
    canvas.create_text(*pts(148, 34), text="✦", fill=colors["spark"], font=(SYMBOL_FONT, int(24 * s)))
    canvas.create_text(*pts(23, 31), text="✧", fill=colors["spark2"], font=(SYMBOL_FONT, int(17 * s)))


def draw_hbars(canvas: tk.Canvas, items: Iterable[tuple[str, int]], colors: dict[str, str], *,
               empty: str = "Nothing to show yet", scale: float = 1.0) -> None:
    """Horizontal bars, one row per label, value printed at the end."""
    canvas.delete("all")
    items = list(items)
    s = scale
    width = max(canvas.winfo_width(), int(240 * s))
    if not items:
        canvas.create_text(width / 2, 50 * s, text=empty, fill=colors["muted"], font=(FONT, 10))
        return
    peak = max(value for _, value in items) or 1
    label_width = min(int(150 * s), max(int(90 * s), int(width * 0.3)))
    bar_room = max(40 * s, width - label_width - 70 * s)
    row = 24 * s
    for index, (label, value) in enumerate(items):
        y = 6 * s + index * row
        canvas.create_text(label_width - 10 * s, y + 8 * s, text=label[:22], anchor="e", fill=colors["ink"], font=(FONT, 9))
        length = max(3, bar_room * value / peak)
        canvas.create_rectangle(label_width, y + 1 * s, label_width + length, y + 15 * s,
                                fill=CHART[index % len(CHART)], outline="")
        canvas.create_text(label_width + length + 8 * s, y + 8 * s, text=f"{value:,}", anchor="w",
                           fill=colors["muted"], font=(FONT, 9, "bold"))
    canvas.configure(height=int(max(60 * s, 12 * s + len(items) * row)))


def draw_columns(canvas: tk.Canvas, items: Sequence[tuple[str, int]], colors: dict[str, str], *,
                 scale: float = 1.0) -> None:
    """Vertical columns (e.g. files per month) with labels underneath."""
    canvas.delete("all")
    width = max(canvas.winfo_width(), int(240 * scale))
    height = max(canvas.winfo_height(), int(150 * scale))
    if not items:
        return
    peak = max(value for _, value in items) or 1
    slot = width / len(items)
    base = height - 24 * scale
    for index, (label, value) in enumerate(items):
        x0 = index * slot + slot * 0.24
        x1 = (index + 1) * slot - slot * 0.24
        top = base - (base - 22 * scale) * value / peak
        canvas.create_rectangle(x0, top, x1, base, fill=CHART[1] if value else colors["border"], outline="")
        canvas.create_text((x0 + x1) / 2, top - 9 * scale, text=f"{value:,}", fill=colors["muted"], font=(FONT, 8, "bold"))
        canvas.create_text((x0 + x1) / 2, base + 12 * scale, text=label, fill=colors["ink"], font=(FONT, 9))
    canvas.create_line(0, base, width, base, fill=colors["border"])
