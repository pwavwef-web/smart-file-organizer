"""Find: search every file the organizer has moved, by any name it has had."""
from __future__ import annotations

import tkinter as tk
from pathlib import Path
from tkinter import ttk
from typing import Callable

from . import locate
from .formatting import format_local_time, relative_time
from .locate import Trail
from .ui_dialogs import Dialog
from .ui_theme import FONT, icon

STATE_LABELS = {
    locate.STATE_SORTED: "Sorted",
    locate.STATE_PUT_BACK: "Put back",
    locate.STATE_RECYCLED: "Recycle Bin",
    locate.STATE_MISSING: "Not there now",
    locate.STATE_CLOUD: "Google Drive",
}
LIMIT = 200


def _short_folder(path: Path, home: Path) -> str:
    try:
        return str(path.parent.relative_to(home))
    except ValueError:
        return str(path.parent)


class FindDialog(Dialog):
    """A search box over the history log's file trails.

    ``load`` returns the trails (the app caches them); ``on_put_back``
    undoes one move and returns a message for the status line.
    """

    def __init__(self, parent: tk.Misc, colors: dict[str, str], *, load: Callable[[], list[Trail]],
                 on_reveal: Callable[[Path], None], on_open: Callable[[Path], None],
                 on_put_back: Callable[[Trail], str], query: str = "") -> None:
        super().__init__(parent, "Find a file", colors, modal=False)
        self.load = load
        self.on_reveal, self.on_open, self.on_put_back = on_reveal, on_open, on_put_back
        self.trails: list[Trail] = []
        self.shown: list[Trail] = []
        self.states: dict[int, str] = {}
        self.search_job: str | None = None
        self.home = Path.home()
        self.query_var = tk.StringVar(value=query)
        self.count_var = tk.StringVar()
        self.detail_var = tk.StringVar()
        px = lambda value: int(round(value * self.scale))  # noqa: E731
        body = self.body
        body.columnconfigure(0, weight=1)
        body.rowconfigure(2, weight=1)

        ttk.Label(body, text="Find a file", style="Section.TLabel").grid(row=0, column=0, sticky="w")
        ttk.Label(body, text="Everything Smart File Organizer has moved — search by any name it has had, "
                             "its category or folder.", style="CardMuted.TLabel").grid(
            row=0, column=0, sticky="e")
        search = ttk.Frame(body, style="Card.TFrame")
        search.grid(row=1, column=0, sticky="ew", pady=(px(10), px(8)))
        search.columnconfigure(1, weight=1)
        glyph, family = icon("search")
        tk.Label(search, text=glyph, font=(family, 13), background=colors["card"],
                 foreground=colors["accent"]).grid(row=0, column=0, padx=(0, px(8)))
        self.entry = ttk.Entry(search, textvariable=self.query_var, font=(FONT, 12))
        self.entry.grid(row=0, column=1, sticky="ew")
        ttk.Label(search, textvariable=self.count_var, style="CardSmall.TLabel").grid(
            row=0, column=2, padx=(px(10), 0))

        frame = ttk.Frame(body, style="Card.TFrame")
        frame.grid(row=2, column=0, sticky="nsew")
        frame.columnconfigure(0, weight=1)
        frame.rowconfigure(0, weight=1)
        columns = ("name", "where", "when", "state")
        self.tree = ttk.Treeview(frame, columns=columns, show="headings", selectmode="browse", height=9)
        for column, title, width, stretch in (("name", "File", 300, True), ("where", "Where it is now", 300, True),
                                              ("when", "Moved", 120, False), ("state", "State", 100, False)):
            self.tree.heading(column, text=title, anchor="w")
            self.tree.column(column, width=px(width), minwidth=px(60), stretch=stretch)
        scroll = ttk.Scrollbar(frame, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=scroll.set)
        self.tree.grid(row=0, column=0, sticky="nsew")
        scroll.grid(row=0, column=1, sticky="ns")
        self.tree.tag_configure("faded", foreground=colors["faint"])
        self.tree.tag_configure("alternate", background=colors["row_alt"])

        detail = ttk.Label(body, textvariable=self.detail_var, style="CardSmall.TLabel", justify="left",
                           wraplength=px(760))
        detail.grid(row=3, column=0, sticky="ew", pady=(px(8), 0))
        buttons = ttk.Frame(body, style="Card.TFrame")
        buttons.grid(row=4, column=0, sticky="ew", pady=(px(10), 0))
        self.show_button = ttk.Button(buttons, text="Show in folder", style="Primary.TButton", command=self.reveal)
        self.show_button.pack(side="left")
        self.open_button = ttk.Button(buttons, text="Open", command=self.open)
        self.open_button.pack(side="left", padx=(px(8), 0))
        self.back_button = ttk.Button(buttons, text="Put back", command=self.put_back)
        self.back_button.pack(side="left", padx=(px(8), 0))
        ttk.Label(buttons, text="Enter  show   ·   Ctrl+Enter  open   ·   Esc  close",
                  style="CardSmall.TLabel").pack(side="left", padx=(px(14), 0))
        ttk.Button(buttons, text="Close", command=self.cancel).pack(side="right")

        self.query_var.trace_add("write", lambda *args: self._schedule())
        self.tree.bind("<<TreeviewSelect>>", lambda event: self._selected())
        self.tree.bind("<Double-1>", lambda event: self.reveal())
        for widget in (self.entry, self.tree):
            widget.bind("<Return>", lambda event: (self.reveal(), "break")[1])
            widget.bind("<Control-Return>", lambda event: (self.open(), "break")[1])
        self.entry.bind("<Down>", lambda event: self._step(1))
        self.entry.bind("<Up>", lambda event: self._step(-1))
        self.tree.bind("<Up>", lambda event: self._tree_up(event))
        self.reload()
        self.present(880, 560)
        self.entry.focus_set()
        self.entry.icursor(tk.END)

    # ---------------------------------------------------------------- data
    def reload(self) -> None:
        self.trails = self.load()
        self.render()

    def focus_search(self, query: str | None = None) -> None:
        if query is not None:
            self.query_var.set(query)
        self.deiconify()
        self.lift()
        self.entry.focus_set()
        self.entry.select_range(0, tk.END)

    def _schedule(self) -> None:
        if self.search_job:
            self.after_cancel(self.search_job)
        self.search_job = self.after(90, self.render)

    def render(self) -> None:
        if self.search_job:
            try:
                self.after_cancel(self.search_job)  # a direct call replaces the pending one
            except tk.TclError:
                pass
            self.search_job = None
        query = self.query_var.get()
        self.shown = locate.search(self.trails, query, limit=LIMIT)
        self.states.clear()
        tree = self.tree
        tree.delete(*tree.get_children())
        for index, trail in enumerate(self.shown):
            state = locate.refresh_state(trail)
            self.states[index] = state
            when = relative_time(trail.timestamp) if trail.timestamp else ""
            if trail.state == locate.STATE_RECYCLED:
                where = f"Recycle Bin (was in {_short_folder(trail.path, self.home)})"
            elif trail.state == locate.STATE_CLOUD:
                where = f"Google Drive (was in {_short_folder(trail.path, self.home)})"
            else:
                where = _short_folder(trail.path, self.home)
            tags = ["faded"] if state in (locate.STATE_MISSING, locate.STATE_RECYCLED) else []
            if index % 2:
                tags.append("alternate")
            tree.insert("", tk.END, iid=str(index), values=(trail.name, where, when, STATE_LABELS.get(state, state)),
                        tags=tuple(tags))
        total = len(self.trails)
        if not query.strip():
            self.count_var.set(f"{total:,} files · newest first")
        else:
            more = "+" if len(self.shown) >= LIMIT else ""
            self.count_var.set(f"{len(self.shown)}{more} of {total:,}")
        if self.shown:
            tree.selection_set("0")
            tree.see("0")
        self._selected()

    # ------------------------------------------------------------ selection
    def _current(self) -> tuple[Trail, str] | None:
        selection = self.tree.selection()
        if not selection:
            return None
        index = int(selection[0])
        return self.shown[index], self.states.get(index, locate.STATE_SORTED)

    def _selected(self) -> None:
        current = self._current()
        if current is None:
            self.detail_var.set("Nothing matches. Try part of the old name, the category or the folder."
                                if self.query_var.get().strip() else "Nothing has been sorted yet.")
            for button in (self.show_button, self.open_button, self.back_button):
                button.state(["disabled"])
            return
        trail, state = current
        lines = [str(trail.path)]
        earlier = [name for name in trail.names if name != trail.name]
        if earlier:
            lines.append("Also known as: " + ", ".join(earlier[-3:]))
        facts = [part for part in (trail.category, format_local_time(trail.timestamp) if trail.timestamp else "",
                                   trail.reason) if part]
        if facts:
            lines.append("  ·  ".join(facts))
        if state == locate.STATE_MISSING:
            lines.append("It isn't there any more — it was moved, renamed or deleted outside the app.")
        elif state == locate.STATE_RECYCLED:
            lines.append("Cleared on the Storage page; restore it from the Recycle Bin.")
        elif state == locate.STATE_CLOUD:
            lines.append("Moved to Google Drive to free space. Open shows it there; Storage › Google Drive "
                         "brings it back.")
        self.detail_var.set("\n".join(lines))
        present = state in (locate.STATE_SORTED, locate.STATE_PUT_BACK)
        self.show_button.state(["!disabled"] if present or state == locate.STATE_RECYCLED else ["disabled"])
        self.open_button.state(["!disabled"] if present or (state == locate.STATE_CLOUD and trail.link)
                               else ["disabled"])
        self.back_button.state(["!disabled"] if trail.can_put_back and present else ["disabled"])

    def _step(self, delta: int) -> str:
        if not self.shown:
            return "break"
        selection = self.tree.selection()
        index = int(selection[0]) if selection else -1
        index = max(0, min(len(self.shown) - 1, index + delta))
        self.tree.selection_set(str(index))
        self.tree.see(str(index))
        if delta > 0:
            self.tree.focus(str(index))
        return "break"

    def _tree_up(self, event: tk.Event) -> str | None:
        selection = self.tree.selection()
        if selection and selection[0] == "0":
            self.entry.focus_set()
            return "break"
        return None

    # -------------------------------------------------------------- actions
    def reveal(self) -> None:
        current = self._current()
        if current is not None:
            trail, state = current
            if state == locate.STATE_RECYCLED:
                self.on_open(trail.path.parent)
            elif state != locate.STATE_MISSING:
                self.on_reveal(trail.path)

    def open(self) -> None:
        current = self._current()
        if current is not None and current[1] in (locate.STATE_SORTED, locate.STATE_PUT_BACK):
            self.on_open(current[0].path)
        elif current is not None and current[1] == locate.STATE_CLOUD and current[0].link:
            link = current[0].link
            if link.lower().startswith("https://"):
                from . import winshell

                winshell.open_url(link)
            else:
                self.on_reveal(Path(link))  # a Google Drive for desktop folder

    def put_back(self) -> None:
        current = self._current()
        if current is None or not current[0].can_put_back:
            return
        message = self.on_put_back(current[0])
        self.reload()
        self.detail_var.set(message)

    def cancel(self) -> None:
        if self.search_job:
            try:
                self.after_cancel(self.search_job)
            except tk.TclError:
                pass
            self.search_job = None
        super().cancel()
