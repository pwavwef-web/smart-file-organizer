"""The Storage page: suggestions, drive overview, deep clean, duplicates, big and old files, Google Drive.

Mixed into SmartSorterApp. Scans run on their own background thread
(``storage.BackgroundScan``) so the rest of the app stays usable while a whole
drive is read; clearing or moving files goes through the app's task runner and
file lock, like sorting does. The Clean up and Google Drive tabs live in
``ui_cleanup`` and ``ui_cloud``.
"""
from __future__ import annotations

import os
import threading
import time
import tkinter as tk
from datetime import datetime, timezone
from pathlib import Path
from tkinter import messagebox, ttk
from typing import Any, Callable

from . import notifier, similar, storage, winshell
from .formatting import LARGE_FILE_BYTES, format_mtime, format_size, relative_time
from .organizer import Organizer, ScanCancelled
from .storecache import StorageCache, cache_path
from .ui_cleanup import CleanupPanel
from .ui_cloud import CloudPanel
from .ui_theme import FONT, FONT_SEMI
from .ui_widgets import EmptyState, ShimmerBar, draw_meters

TABS: tuple[tuple[str, str], ...] = (
    ("suggest", "Suggestions"), ("overview", "Overview"), ("cleanup", "Clean up"), ("duplicates", "Duplicates"),
    ("biggest", "Big files"), ("old", "Old files"), ("cloud", "Google Drive"),
)
SCAN_TABS = frozenset({"overview", "duplicates", "biggest", "old"})  # these need a drive scan first
DUP_VIEWS: tuple[tuple[str, str], ...] = (("exact", "Exact copies"), ("folders", "Copied folders"),
                                          ("similar", "Similar photos"))
MONTHS: dict[str, str] = {"3": "3 months", "6": "6 months", "12": "1 year", "24": "2 years"}
METER_WIDTH = 250
PREVIEW = 136  # px, each photo in the similar-photos preview


def _short(value: str, limit: int = 70) -> str:
    if len(value) <= limit:
        return value
    keep = (limit - 1) // 2
    return f"{value[:keep]}…{value[-(limit - 1 - keep):]}"


def _share(size: int, whole: int) -> str:
    if whole <= 0:
        return ""
    percent = 100 * size / whole
    return "<1%" if 0 < percent < 1 else f"{percent:.0f}%"


def _ago(timestamp: float) -> str:
    if not timestamp:
        return ""
    try:
        return relative_time(datetime.fromtimestamp(timestamp, timezone.utc).isoformat())
    except (OSError, OverflowError, ValueError):  # dates before 1970 on Windows
        return ""


def _elapsed(seconds: float) -> str:
    seconds = max(0, int(round(seconds)))
    return f"{seconds} s" if seconds < 60 else f"{seconds // 60} min {seconds % 60:02d} s"


def folder_note(node: storage.FolderNode) -> str:
    if node.unreadable:
        return "can't be read"
    if node.flags & storage.F_EXCLUDED:
        return "excluded by you"
    if node.flags & storage.F_PROTECTED:
        return "system or apps"
    if node.flags & storage.F_HIDDEN:
        return "hidden"
    if node.flags & storage.F_INTERNAL:
        return "project files"
    if node.flags & storage.F_SYNCED:
        return "OneDrive"
    return ""


SHORT_REASONS = {
    "a link": "link", "online-only": "online-only", "Windows, program or app file": "system or app",
    "hidden or system file": "hidden", "part of a project or app": "project", "program file": "program",
    "path too long for the Recycle Bin": "path too long", "synced to the cloud": "synced",
    "in a folder you excluded": "excluded",
}


def file_note(info: storage.FileInfo) -> str:
    reason = info.locked()
    if reason:
        return f"locked · {SHORT_REASONS.get(reason, reason)}"
    return "OneDrive" if info.flags & storage.F_SYNCED else ""


class StoragePage(CleanupPanel, CloudPanel):
    """The Storage page's state, widgets and actions (expects SmartSorterApp around it)."""

    # Provided by SmartSorterApp.
    root: tk.Tk
    settings: Any
    config_path: Path
    ui_state: Any
    colors: dict[str, str]
    busy: bool
    closing: bool
    current_page: str
    fs_lock: threading.Lock

    def _init_storage(self) -> None:
        self.storage_report: storage.StorageReport | None = None
        self.storage_scan: storage.BackgroundScan | None = None
        self.storage_scan_guard: storage.Guard | None = None
        self.storage_scan_expected = 0
        self.storage_guard: storage.Guard | None = None
        self.storage_poll_job: str | None = None
        self.storage_meter_job: str | None = None
        self.storage_wrap_job: str | None = None
        self.storage_drives: list[storage.Drive] | None = None  # read when the page is first shown
        tab = self.ui_state.storage_tab if self.ui_state.storage_tab in dict(TABS) else "suggest"
        self.storage_tab_var = tk.StringVar(value=tab)
        months = self.ui_state.storage_months if self.ui_state.storage_months in MONTHS else "6"
        self.storage_months_var = tk.StringVar(value=MONTHS[months])
        view = self.ui_state.storage_dup_view if self.ui_state.storage_dup_view in dict(DUP_VIEWS) else "exact"
        self.storage_dup_view = view
        self.storage_dup_view_var = tk.StringVar(value=dict(DUP_VIEWS)[view])
        self.storage_stat_vars: dict[str, tk.StringVar] = {}
        self.storage_rows: dict[str, dict[str, Any]] = {key: {} for key, _ in TABS}
        self.storage_lazy: dict[str, tuple[storage.FolderNode, int]] = {}
        self.storage_serial = 0
        self.storage_buttons: list[ttk.Button] = []  # need a finished scan
        self.storage_hints: dict[str, str] = {}
        self.storage_previews: list[Any] = []
        # Tick boxes: in these tables a row's box shows whether it's selected, so several can be picked.
        self.storage_tick_tabs: tuple[str, ...] = ()
        self.storage_tick_column: dict[str, bool] = {}  # True: the whole first column is the box
        self.storage_tickable: dict[str, set[str]] = {}
        self.storage_ticked: dict[str, set[str]] = {}
        self.storage_tick_groups: dict[str, tuple[str, ...]] = {}
        self.storage_picked: dict[str, str] = {}
        # Seams the tests replace so they never touch real drives or the real Recycle Bin.
        self.list_drives: Callable[[], list[storage.Drive]] = storage.list_drives
        self.guard_factory: Callable[[Any], storage.Guard] = (
            lambda settings: storage.default_guard(settings, config_path=self.config_path))
        self.recycler: Callable[[str, int], None] = (
            lambda path, hwnd: winshell.recycle(path, hwnd=hwnd, allow_folder=True))
        self.recycle_policy: Callable[[str], tuple[bool, int | None]] = winshell.recycle_bin_policy
        self.bin_info: Callable[[str], tuple[int, int] | None] = winshell.recycle_bin_info
        self.storage_cache_factory: Callable[[Any], StorageCache | None] = (
            lambda settings: StorageCache(cache_path(settings)))
        self._init_cleanup()
        self._init_cloud()

    # ------------------------------------------------------------------ build
    def _build_storage_page(self, page: ttk.Frame) -> None:
        px = self.px  # type: ignore[attr-defined]
        page.rowconfigure(2, weight=1)
        header = self._page_header(page, "Room to breathe",  # type: ignore[attr-defined]
                                   "See what fills your drives, clear junk and copies, or move big files to "
                                   "Google Drive. Your own files only ever go to the Recycle Bin.")
        controls = ttk.Frame(header)
        controls.grid(row=0, column=1, rowspan=2, sticky="e")
        self.storage_drives_button = ttk.Button(controls, text="Drives…", style="Bg.TButton",
                                                command=self._storage_drive_menu)
        self.storage_drives_button.grid(row=0, column=0, padx=(0, px(8)))
        self._tip(self.storage_drives_button, "Choose which drives to scan")  # type: ignore[attr-defined]
        self.storage_scan_button = ttk.Button(controls, text="Scan drives", style="Bg.Primary.TButton",
                                              command=self.start_storage_scan)
        self.storage_scan_button.grid(row=0, column=1)
        self._tip(self.storage_scan_button,  # type: ignore[attr-defined]
                  "Read the chosen drives (F5). Nothing changes until you pick files to clear.")

        stats = ttk.Frame(page)
        stats.grid(row=1, column=0, sticky="ew", pady=(px(10), px(2)))
        for index, (key, title, tint, icon_name, tip) in enumerate((
                ("free", "Free space", "stat1", "storage", "Free space on the drives you scan"),
                ("junk", "Junk & caches", "stat4", "recycle",
                 "Temporary files, caches and leftovers you can clear on the Clean up tab"),
                ("duplicates", "Duplicate copies", "stat3", "copies",
                 "Space extra copies of files and whole folders take up. One copy always stays."),
                ("big", "Big files", "stat2", "size", "Files of 100 MB or more that you could clear or move"))):
            stats.columnconfigure(index, weight=1, uniform="sstat")
            variable = tk.StringVar(value="—")
            self.storage_stat_vars[key] = variable
            self._tile(stats, title, variable, icon_name, tint, tip).grid(  # type: ignore[attr-defined]
                row=0, column=index, sticky="ew", padx=(0 if index == 0 else px(4), 0))

        card = self._card(page, padding=px(12))  # type: ignore[attr-defined]
        card.grid(row=2, column=0, sticky="nsew")
        card.columnconfigure(0, weight=1)
        card.rowconfigure(2, weight=1)
        segments = ttk.Frame(card, style="Card.TFrame")
        segments.grid(row=0, column=0, sticky="w")
        for index, (key, title) in enumerate(TABS):
            ttk.Radiobutton(segments, text=title, value=key, variable=self.storage_tab_var,
                            style="Segment.TRadiobutton", command=self._storage_tab_changed).grid(
                row=0, column=index, padx=(0 if index == 0 else px(4), 0))
        toolbar = ttk.Frame(card, style="Card.TFrame")
        toolbar.grid(row=1, column=0, sticky="ew", pady=(px(8), px(8)))
        toolbar.columnconfigure(0, weight=1)
        self.storage_hint = self._label(toolbar, text="", font=(FONT, 9), fg="muted",  # type: ignore[attr-defined]
                                        anchor="w", justify="left")
        self.storage_hint.grid(row=0, column=0, sticky="ew")
        actions = ttk.Frame(toolbar, style="Card.TFrame")
        actions.grid(row=0, column=1, sticky="e")
        self.storage_actions_holder = actions
        self.storage_action_frames: dict[str, ttk.Frame] = {}
        toolbar.bind("<Configure>", lambda event: self._wrap_storage_hint())

        body = ttk.Frame(card, style="Card.TFrame")
        body.grid(row=2, column=0, sticky="nsew")
        body.columnconfigure(0, weight=1)
        body.rowconfigure(0, weight=1)
        self.storage_body = body
        self.storage_views: dict[str, ttk.Frame] = {}
        self.storage_trees: dict[str, ttk.Treeview] = {}
        self.storage_empty: dict[str, EmptyState] = {}

        self.action_row("overview", (("Open folder", self._storage_open, "TButton", "Open the selected folder"),
                                     ("Exclude folder", self._storage_exclude_selected, "TButton",
                                      "Never offer files from this folder for clearing or moving")))
        self.action_row("biggest", (
            ("Show file", lambda: self._storage_reveal("biggest"), "TButton", "Show the selected file in Explorer"),
            ("Move to Google Drive", lambda: self.offload_selected("biggest"), "TButton",
             "Upload the selected files to Google Drive, then send the copy here to the Recycle Bin"),
            ("Recycle selected", lambda: self._recycle_selected("biggest"), "Primary.TButton",
             "Move the selected files to the Recycle Bin")))
        dup_row = self.action_row("duplicates", (
            ("Keep this", self._storage_keep_copy, "TButton", "Keep the selected copy instead"),
            ("Recycle extras", lambda: self._recycle_duplicates(selected=True), "TButton",
             "Recycle the extra copies in the groups you selected"),
            ("Recycle all", lambda: self._recycle_duplicates(selected=False), "Primary.TButton",
             "Recycle every extra copy; the copy marked keep stays")), start=1)
        self.storage_dup_box = ttk.Combobox(dup_row, textvariable=self.storage_dup_view_var, state="readonly",
                                            values=[title for _, title in DUP_VIEWS], width=22)
        self.storage_dup_box.grid(row=0, column=0)
        self.storage_dup_box.bind("<<ComboboxSelected>>", lambda event: self._storage_dup_view_changed())
        self._tip(self.storage_dup_box,  # type: ignore[attr-defined]
                  "Exact copies of files, folders that are copies of other folders, or photos that look the same")
        old_row = self.action_row("old", (
            ("Show file", lambda: self._storage_reveal("old"), "TButton", "Show the selected file in Explorer"),
            ("Move to Google Drive", lambda: self.offload_selected("old"), "TButton",
             "Upload the selected files to Google Drive, then send the copy here to the Recycle Bin"),
            ("Recycle selected", lambda: self._recycle_selected("old"), "Primary.TButton",
             "Move the selected files to the Recycle Bin")), start=2)
        ttk.Label(old_row, text="Untouched for", style="CardMuted.TLabel").grid(row=0, column=0, padx=(0, px(6)))
        months = ttk.Combobox(old_row, textvariable=self.storage_months_var, values=list(MONTHS.values()),
                              state="readonly", width=9)
        months.grid(row=0, column=1)
        months.bind("<<ComboboxSelected>>", lambda event: self._storage_months_changed())
        self._tip(months, "How long a file has sat untouched in your inbox folders")  # type: ignore[attr-defined]

        # Overview: drive meters beside a folder tree that opens level by level.
        overview = ttk.Frame(body, style="Card.TFrame")
        overview.columnconfigure(1, weight=1)
        overview.rowconfigure(1, weight=1)
        self.storage_views["overview"] = overview
        ttk.Label(overview, text="Drives", style="CardStrong.TLabel").grid(row=0, column=0, sticky="w")
        self.storage_meters = self.paint(  # type: ignore[attr-defined]
            tk.Canvas(overview, width=px(METER_WIDTH), height=px(66), highlightthickness=0, borderwidth=0),
            background="card")
        self.storage_meters.grid(row=1, column=0, sticky="nw", padx=(0, px(16)), pady=(px(6), 0))
        self.storage_meters.bind("<Configure>", lambda event: self._schedule_meter_redraw())
        self.storage_trend = self._label(overview, text="", font=(FONT, 9), fg="muted",  # type: ignore[attr-defined]
                                         anchor="nw", justify="left", wraplength=px(METER_WIDTH))
        self.storage_trend.grid(row=2, column=0, sticky="nw", padx=(0, px(16)), pady=(px(6), 0))
        tree = ttk.Treeview(overview, columns=("size", "files", "share", "note"), show="tree headings",
                            selectmode="browse", height=4)
        tree.heading("#0", text="Folder", anchor="w")
        tree.column("#0", width=px(300), minwidth=px(140), stretch=True)
        for key, title, width, anchor in (("size", "Size", 84, "e"), ("files", "Files", 80, "e"),
                                          ("share", "Share", 60, "e"), ("note", "", 190, "w")):
            tree.heading(key, text=title, anchor=anchor)
            tree.column(key, width=px(width), minwidth=px(44), stretch=key == "note", anchor=anchor)
        tree.grid(row=0, column=1, rowspan=3, sticky="nsew")
        scroll = ttk.Scrollbar(overview, orient="vertical", command=tree.yview)
        scroll.grid(row=0, column=2, rowspan=3, sticky="ns")
        tree.configure(yscrollcommand=scroll.set)
        tree.bind("<<TreeviewOpen>>", lambda event: self._storage_expand())
        tree.bind("<Double-1>", lambda event: self._storage_open())
        tree.bind("<Button-3>", lambda event: self._storage_menu(event, "overview"))
        self.storage_trees["overview"] = tree

        file_columns = (("size", "Size", 84, False, "e"), ("modified", "Changed", 130, False, "w"),
                        ("folder", "Folder", 300, True, "w"), ("note", "", 170, False, "w"))
        self.storage_table("biggest", (("name", "File", 240, False, "w"), *file_columns), tree_column=None,
                           checks=True)
        self.storage_table("duplicates", (("size", "Size", 84, False, "e"), ("modified", "Changed", 130, False, "w"),
                                          ("folder", "Folder", 260, True, "w"),
                                          ("action", "What happens", 200, False, "w")),
                           tree_column=("Copy", 240))
        self.storage_table("old", (("name", "File", 240, False, "w"), ("size", "Size", 84, False, "e"),
                                   ("modified", "Last touched", 110, False, "w"),
                                   ("folder", "Folder", 300, True, "w"), ("note", "", 150, False, "w")),
                           tree_column=None, checks=True)
        for tab in ("biggest", "duplicates", "old"):
            self.storage_trees[tab].bind("<Double-1>", lambda event, name=tab: (
                self._tick_double(event, name) or self._storage_reveal(name)))
            self.storage_trees[tab].bind("<Return>", lambda event, name=tab: self._storage_reveal(name))
        self.storage_trees["duplicates"].bind("<<TreeviewSelect>>", lambda event: self._storage_preview(), add="+")
        # Similar photos: the selected photo beside the one being kept.
        preview = ttk.Frame(self.storage_views["duplicates"], style="Card.TFrame")
        preview.grid(row=0, column=2, sticky="ns", padx=(px(10), 0))
        self.storage_preview_frame = preview
        self.storage_preview_labels: list[tuple[tk.Label, tk.Label]] = []
        for row, title in enumerate(("Kept", "Selected")):
            image = self.paint(tk.Label(preview, borderwidth=0, width=px(PREVIEW), height=px(PREVIEW)),  # type: ignore[attr-defined]
                               background="soft")
            image.grid(row=row * 2, column=0, pady=(0 if row == 0 else px(8), px(2)))
            caption = self._label(preview, text=title, font=(FONT, 8), fg="muted",  # type: ignore[attr-defined]
                                  wraplength=px(PREVIEW))
            caption.grid(row=row * 2 + 1, column=0)
            self.storage_preview_labels.append((image, caption))
        preview.grid_remove()

        self._build_suggest_view(body)
        self._build_cleanup_view(body)
        self._build_cloud_view(body)

        self.storage_intro = EmptyState(
            body, self.paint, icon_name="storage", scale=self.scale,  # type: ignore[attr-defined]
            text="See where your space goes\nScan your drives to find big files, duplicate copies, copied folders "
                 "and similar photos.\nNothing changes until you pick files to clear. A full drive can take a few "
                 "minutes.", action=("Scan drives", self.start_storage_scan))

        footer = ttk.Frame(card, style="Card.TFrame")
        footer.grid(row=3, column=0, sticky="ew", pady=(px(8), 0))
        footer.columnconfigure(1, weight=1)
        self.storage_progress = ShimmerBar(footer, colors=lambda: {**self.colors, "bg": self.colors["card"]},
                                           scale=self.scale, length=150)  # type: ignore[attr-defined]
        self.storage_progress.grid(row=0, column=0, padx=(0, px(10)))
        self.storage_progress.grid_remove()
        self.storage_note = self._label(footer, text="", font=(FONT, 9), fg="muted",  # type: ignore[attr-defined]
                                        anchor="w", justify="left")
        self.storage_note.grid(row=0, column=1, sticky="ew")
        self.storage_cancel = ttk.Button(footer, text="Stop", style="Small.TButton", command=self.cancel_storage_scan)
        self.storage_cancel.grid(row=0, column=2, padx=(px(8), 0))
        self.storage_cancel.grid_remove()
        footer.bind("<Configure>", lambda event: self.storage_note.configure(
            wraplength=max(px(200), event.width - px(200))))
        self._show_storage_tab(self.storage_tab_var.get())
        self._sync_storage_controls()

    def action_row(self, tab: str, specs: tuple[tuple[str, Callable[[], None], str, str], ...], *,
                   start: int = 1, scan_needed: bool = True) -> ttk.Frame:
        """The buttons shown in the toolbar while ``tab`` is open."""
        px = self.px  # type: ignore[attr-defined]
        frame = ttk.Frame(self.storage_actions_holder, style="Card.TFrame")
        buttons: list[ttk.Button] = []
        for column, (title, command, style, tip) in enumerate(specs, start=start):
            button = ttk.Button(frame, text=title, style=style, command=command)
            button.grid(row=0, column=column, padx=(px(8), 0))
            self._tip(button, tip)  # type: ignore[attr-defined]
            buttons.append(button)
        if scan_needed:
            self.storage_buttons.extend(buttons)
        frame.buttons = buttons  # type: ignore[attr-defined]
        self.storage_action_frames[tab] = frame
        return frame

    def storage_table(self, tab: str, columns: tuple[tuple[str, str, int, bool, str], ...], *,
                      tree_column: tuple[str, int] | None, select: str = "extended",
                      checks: bool = False) -> ttk.Treeview:
        """A table on the Storage page. ``checks`` gives it a first column of tick boxes."""
        px = self.px  # type: ignore[attr-defined]
        view = ttk.Frame(self.storage_body, style="Card.TFrame")
        view.columnconfigure(0, weight=1)
        view.rowconfigure(0, weight=1)
        self.storage_views[tab] = view
        tree = ttk.Treeview(view, columns=[key for key, *_ in columns], style="Check.Treeview" if checks else "Treeview",
                            show="tree headings" if tree_column or checks else "headings", selectmode=select, height=4)
        if checks:
            tree.heading("#0", text="", anchor="w", command=lambda name=tab: self.tick_all(name))
            tree.column("#0", width=px(40), minwidth=px(40), stretch=False)
        elif tree_column:
            tree.heading("#0", text=tree_column[0], anchor="w")
            tree.column("#0", width=px(tree_column[1]), minwidth=px(120), stretch=True)
        for key, title, width, stretch, anchor in columns:
            tree.heading(key, text=title, anchor=anchor)
            tree.column(key, width=px(width), minwidth=px(50), stretch=stretch, anchor=anchor)
        tree.grid(row=0, column=0, sticky="nsew")
        scroll = ttk.Scrollbar(view, orient="vertical", command=tree.yview)
        scroll.grid(row=0, column=1, sticky="ns")
        tree.configure(yscrollcommand=scroll.set)
        tree.bind("<Button-3>", lambda event, name=tab: self._storage_menu(event, name))
        self.storage_trees[tab] = tree
        self.storage_empty[tab] = EmptyState(view, self.paint, icon_name="good", text="",  # type: ignore[attr-defined]
                                             scale=self.scale)  # type: ignore[attr-defined]
        if checks:
            self.enable_ticks(tab, whole_column=True)
        return tree

    # ------------------------------------------------------------ tick boxes
    def enable_ticks(self, tab: str, *, whole_column: bool) -> None:
        """Give ``tab``'s rows tick boxes that add or remove a row from the selection.

        ``whole_column``: the table's first column is only the box (Big files, Old files);
        otherwise the box sits before the name and only the box itself ticks (Google Drive).
        Ctrl+click and Shift+click still work as usual; Ctrl+A or the heading box ticks every row.
        """
        tree = self.storage_trees[tab]
        self.storage_tick_tabs = (*self.storage_tick_tabs, tab)
        self.storage_tick_column[tab] = whole_column
        self.storage_tickable[tab] = set()
        self.storage_ticked[tab] = set()
        tree.bind("<Button-1>", lambda event, name=tab: self._tick_click(event, name), add="+")
        tree.bind("<space>", lambda event, name=tab: self._tick_rows(name, tree.focus()) or "break")
        for key in ("<Control-a>", "<Control-A>"):
            tree.bind(key, lambda event, name=tab: self.tick_all(name, on=True) or "break")
        tree.bind("<<TreeviewSelect>>", lambda event, name=tab: self._paint_ticks(name), add="+")

    def _tick_box(self, tab: str, iid: str, *, locked: bool = False) -> Any:
        """Note whether a new row can be ticked; the image it starts with (nothing selected yet)."""
        if not locked:
            self.storage_tickable[tab].add(iid)
        if not self.check_images:  # type: ignore[attr-defined]
            return ""
        return self.check_images["locked" if locked else "off"]  # type: ignore[attr-defined]

    def _reset_ticks(self, tab: str) -> None:
        """Before a table is filled again."""
        self.storage_tickable[tab] = set()
        self.storage_ticked[tab] = set()

    def _tick_targets(self, tab: str, iid: str) -> list[str]:
        """The rows a click on ``iid``'s box ticks: the row itself, or every row in its group."""
        tickable = self.storage_tickable.get(tab, set())
        if iid in tickable:
            return [iid]
        tree = self.storage_trees[tab]
        return [child for child in tree.get_children(iid) if child in tickable] if tree.exists(iid) else []

    def _on_tick(self, event: tk.Event, tab: str) -> str:
        """The row whose box was clicked, or ''."""
        tree = self.storage_trees[tab]
        iid = tree.identify_row(event.y)
        if not iid or tree.identify_region(event.x, event.y) not in ("tree", "cell"):
            return ""
        if self.storage_tick_column.get(tab):
            return iid if tree.identify_column(event.x) == "#0" else ""
        return iid if "image" in tree.identify_element(event.x, event.y) else ""

    def _tick_click(self, event: tk.Event, tab: str) -> str | None:
        if int(event.state) & 0x0005:  # Shift or Ctrl: Tk's own range and toggle selection
            return None
        iid = self._on_tick(event, tab)
        if not iid or not self._tick_targets(tab, iid):
            return None  # an ordinary click (a locked row's box selects just that row)
        self._tick_rows(tab, iid)
        return "break"

    def _tick_double(self, event: tk.Event, tab: str) -> str | None:
        """A quick second click on a box ticks again instead of opening the file."""
        if tab not in self.storage_tick_tabs:
            return None
        return self._tick_click(event, tab)

    def _tick_rows(self, tab: str, iid: str) -> None:
        tree = self.storage_trees[tab]
        targets = self._tick_targets(tab, iid) if iid else []
        if not targets:
            return
        selected = set(tree.selection())
        if all(target in selected for target in targets):
            tree.selection_remove(*targets)
        else:
            tree.selection_add(*targets)
        tree.focus(iid)  # Shift+click picks a range from here
        tree.focus_set()

    def _tick_order(self, tab: str) -> list[str]:
        tree = self.storage_trees[tab]
        tickable = self.storage_tickable.get(tab, set())
        order: list[str] = []
        for iid in tree.get_children():
            if iid in tickable:
                order.append(iid)
            order.extend(child for child in tree.get_children(iid) if child in tickable)
        return order

    def tick_all(self, tab: str, *, on: bool | None = None) -> None:
        """Tick every row that can be cleared, or untick them all if they already are."""
        tree = self.storage_trees[tab]
        rows = self._tick_order(tab)
        if on is None:
            selected = set(tree.selection())
            on = not rows or not all(iid in selected for iid in rows)
        tree.selection_set(rows if on else ())
        tree.focus_set()

    def _tick_state(self, rows: list[str], selected: set[str]) -> Any:
        picked = sum(1 for iid in rows if iid in selected)
        if not rows:
            return self.check_images["locked"]  # type: ignore[attr-defined]
        return self.check_images["on" if picked == len(rows) else "some" if picked else "off"]  # type: ignore[attr-defined]

    def _paint_ticks(self, tab: str, *, full: bool = False) -> None:
        """Match the boxes to the selection (only the rows that changed, unless ``full``)."""
        tree = self.storage_trees.get(tab)
        if tree is None:
            return
        tickable = self.storage_tickable.get(tab, set())
        selection = tree.selection()
        selected = set(selection) & tickable
        if self.check_images:  # type: ignore[attr-defined]
            images = self.check_images  # type: ignore[attr-defined]
            if full:
                for iid in self.storage_rows[tab]:
                    if tree.exists(iid):
                        tree.item(iid, image=images["on" if iid in selected else "off" if iid in tickable
                                                    else "locked"])
            else:
                for iid in selected ^ self.storage_ticked.get(tab, set()):
                    if iid in tickable and tree.exists(iid):
                        tree.item(iid, image=images["on" if iid in selected else "off"])
            for group in self.storage_tick_groups.get(tab, ()):
                if tree.exists(group):
                    rows = [child for child in tree.get_children(group) if child in tickable]
                    tree.item(group, image=self._tick_state(rows, selected) if rows else "")
            if self.storage_tick_column.get(tab):
                tree.heading("#0", image=self._tick_state(self._tick_order(tab), selected))
        self.storage_ticked[tab] = selected
        rows = self.storage_rows[tab]
        picked = [rows[iid] for iid in selection if iid in rows]
        size = sum(int(getattr(item, "size", 0) or 0) for item in picked)
        self.storage_picked[tab] = (f"{len(picked):,} file{'s' if len(picked) != 1 else ''} selected · "
                                    f"{format_size(size)}" if picked else "")
        self._set_storage_hint()

    # -------------------------------------------------------------- drives
    def _storage_shown(self) -> None:
        if self.storage_drives is None:
            self._load_storage_drives()
        self._render_storage()
        self._junk_on_show()

    def _load_storage_drives(self) -> None:
        try:
            self.storage_drives = list(self.list_drives())
        except OSError:
            self.storage_drives = []

    def _selected_drives(self) -> list[storage.Drive]:
        chosen = {key.upper() for key in self.ui_state.storage_drives}
        drives = [drive for drive in (self.storage_drives or []) if not drive.locked]
        picked = [drive for drive in drives if drive.key.upper() in chosen]
        return picked or drives

    def _storage_drive_menu(self) -> None:
        if self.storage_drives is None:
            self._load_storage_drives()
        menu = tk.Menu(self.root, tearoff=False, background=self.colors["card"], foreground=self.colors["ink"],
                       activebackground=self.colors["selected"], activeforeground=self.colors["selected_ink"],
                       selectcolor=self.colors["accent"])
        selected = {drive.key for drive in self._selected_drives()}
        self.storage_drive_vars: dict[str, tk.BooleanVar] = {}
        for drive in self.storage_drives or []:
            variable = tk.BooleanVar(value=drive.key in selected)
            self.storage_drive_vars[drive.key] = variable
            label = (f"{drive.title} — locked" if drive.locked else
                     f"{drive.title} — {format_size(drive.free)} free of {format_size(drive.total)}")
            menu.add_checkbutton(label=label, variable=variable, state="disabled" if drive.locked else "normal",
                                 command=lambda key=drive.key: self._toggle_storage_drive(key))
        if not self.storage_drives:
            menu.add_command(label="No drives found", state="disabled")
        button = self.storage_drives_button
        menu.tk_popup(button.winfo_rootx(), button.winfo_rooty() + button.winfo_height())

    def _toggle_storage_drive(self, key: str) -> None:
        picked = [name for name, variable in self.storage_drive_vars.items() if variable.get()]
        if not picked:  # keep at least one drive
            self.storage_drive_vars[key].set(True)
            picked = [key]
        unlocked = [drive.key for drive in self.storage_drives or [] if not drive.locked]
        self.ui_state.storage_drives = [] if set(picked) >= set(unlocked) else picked
        self._save_storage_state()
        self._update_storage_tiles()
        self._draw_storage_meters()

    def _save_storage_state(self) -> None:
        from .ui_state import save_state

        self.ui_state.storage_tab = self.storage_tab_var.get()
        self.ui_state.storage_months = next((key for key, label in MONTHS.items()
                                             if label == self.storage_months_var.get()), "6")
        self.ui_state.storage_dup_view = self.storage_dup_view
        save_state(self.state_file, self.ui_state)  # type: ignore[attr-defined]

    # ---------------------------------------------------------------- scan
    @property
    def storage_scanning(self) -> bool:
        return self.storage_scan is not None and self.storage_scan.running

    def start_storage_scan(self) -> None:
        if self.storage_scanning or self.settings is None:
            return
        self._load_storage_drives()
        drives = self._selected_drives()
        if not drives:
            messagebox.showinfo("Storage", "No drives to scan were found.")
            return
        settings = self.settings
        guard = self.guard_factory(settings)
        bin_info = self.bin_info
        cache_factory = self.storage_cache_factory
        self.storage_scan_guard = guard
        self.storage_scan_expected = sum(drive.used for drive in drives)

        def work(publish: Callable[[storage.ScanProgress], None], cancelled: Callable[[], bool]) -> storage.StorageReport:
            cache = cache_factory(settings)
            try:
                return storage.scan(drives, guard=guard, settings=settings, on_progress=publish,
                                    should_cancel=cancelled, bin_info=bin_info, cache=cache)
            finally:
                if cache is not None:
                    cache.close()

        self.storage_scan = storage.BackgroundScan(work).start()
        self.storage_progress.grid()
        self.storage_progress.configure(mode="indeterminate", value=0)
        self.storage_progress.start()
        self.storage_cancel.grid()
        self.storage_note.configure(text=f"Reading {', '.join(drive.letter for drive in drives)} …")
        self.status_var.set("Scanning drives for the Storage page…")  # type: ignore[attr-defined]
        self._sync_storage_controls()
        self.storage_poll_job = self.root.after(120, self._poll_storage_scan)

    def cancel_storage_scan(self) -> None:
        if self.storage_scan is not None:
            self.storage_scan.cancel()
            self.storage_note.configure(text="Stopping…")

    def _poll_storage_scan(self) -> None:
        self.storage_poll_job = None
        scan = self.storage_scan
        if scan is None or self.closing:
            return
        progress, result, error, done = scan.poll()
        if progress is not None and not scan.cancel_event.is_set():
            self.storage_progress.configure(mode="determinate", maximum=1000, value=int(progress.fraction * 1000))
            if progress.phase == "walk":
                text = (f"Reading {_short(progress.current)}  ·  {format_size(progress.done_bytes)} of about "
                        f"{format_size(self.storage_scan_expected)}")
            elif progress.phase == "photos":
                text = (f"Comparing photos  ·  {progress.done_bytes:,} of {progress.entries:,}" if progress.entries
                        else "Comparing photos…")
            elif progress.phase == "folders":
                text = "Comparing folders that look like copies…"
            else:
                text = f"Comparing look-alike files  ·  {int(progress.fraction * 100)}%"
            self.storage_note.configure(text=text)
        if not done:
            self.storage_poll_job = self.root.after(150, self._poll_storage_scan)
            return
        self.storage_scan = None
        self.storage_progress.stop()
        self.storage_progress.grid_remove()
        self.storage_cancel.grid_remove()
        if error is not None:
            if isinstance(error, ScanCancelled):
                self.status_var.set("Storage scan stopped — nothing was changed")  # type: ignore[attr-defined]
            else:
                self.status_var.set("Storage scan failed")  # type: ignore[attr-defined]
                messagebox.showerror("Storage", f"The scan stopped with an error:\n\n{error}")
        elif result is not None:
            self.storage_report = result
            self.storage_guard = self.storage_scan_guard
            self._scan_finished(result)
            self.status_var.set(f"Storage scan finished · {format_size(result.scanned_bytes)} read in "  # type: ignore[attr-defined]
                                f"{_elapsed(result.elapsed)}")
            if self.current_page != "storage":
                self.toast.show("✓  Storage scan finished.",  # type: ignore[attr-defined]
                                [("Show", lambda: self._show_page("storage"))])  # type: ignore[attr-defined]
        self._render_storage()

    # -------------------------------------------------------------- render
    def _render_storage(self) -> None:
        report = self.storage_report
        self._update_storage_tiles()
        self._draw_storage_meters()
        if report is not None:
            self._fill_overview(report)
            self._fill_biggest(report)
            self._fill_duplicates(report)
            self._fill_old(report)
        self._fill_cloud()
        self._fill_suggestions()
        self._show_storage_tab(self.storage_tab_var.get())
        if not self.storage_scanning:
            if report is None:
                self.storage_note.configure(text="Nothing scanned yet. Pick drives with Drives…, then Scan drives.")
            else:
                self._storage_idle_note(report)
        self._sync_storage_controls()

    def _storage_idle_note(self, report: storage.StorageReport) -> None:
        when = time.strftime("%H:%M", time.localtime(report.finished_at)) if report.finished_at else ""
        parts = [f"Read {format_size(report.scanned_bytes)} on {len(report.drives)} drive(s) in "
                 f"{_elapsed(report.elapsed)}" + (f" at {when}" if when else "")]
        unreadable = sum(drive.unreadable for drive in report.drives)
        if unreadable:
            parts.append(f"{unreadable:,} folder(s) need admin rights to read")
        if report.hash_cancelled:
            parts.append("the comparison was stopped early — scan again to finish it")
        parts.append("Windows, program and app files are never offered for clearing")
        self.storage_note.configure(text="  ·  ".join(parts))

    def _update_storage_tiles(self) -> None:
        if self.storage_drives is not None:
            drives = self._selected_drives()
            self.storage_stat_vars["free"].set(format_size(sum(drive.free for drive in drives)) if drives else "—")
        junk = self.junk_report
        self.storage_stat_vars["junk"].set(format_size(junk.total) if junk is not None else "—")
        report = self.storage_report
        if report is None:
            for key in ("duplicates", "big"):
                self.storage_stat_vars[key].set("—")
            return
        self.storage_stat_vars["duplicates"].set(format_size(report.reclaimable))
        big = sum(info.size for info in report.biggest if info.size >= LARGE_FILE_BYTES and info.locked() is None)
        self.storage_stat_vars["big"].set(format_size(big))

    def _schedule_meter_redraw(self) -> None:
        if self.closing:
            return
        if self.storage_meter_job:
            self.root.after_cancel(self.storage_meter_job)
        self.storage_meter_job = self.root.after(100, self._draw_storage_meters)

    def _draw_storage_meters(self, progress: float = 1.0) -> None:
        if self.storage_meter_job:
            try:
                self.root.after_cancel(self.storage_meter_job)
            except tk.TclError:
                pass
            self.storage_meter_job = None
        items: list[tuple[str, int, int, str]] = []
        report = self.storage_report
        if report is not None:
            for drive_report in report.drives:
                drive = drive_report.drive
                notes = []
                if drive_report.bin_bytes:
                    notes.append(f"Recycle Bin {format_size(drive_report.bin_bytes)}")
                if drive_report.other:
                    notes.append(f"system and other {format_size(drive_report.other)}")
                items.append((drive.title, drive.used, drive.total, "  ·  ".join(notes)))
        elif self.storage_drives is not None:
            items = [(drive.title, drive.used, drive.total, drive.filesystem) for drive in self._selected_drives()]
        draw_meters(self.storage_meters, items, self.colors, scale=self.scale, progress=progress)  # type: ignore[attr-defined]
        self.storage_trend.configure(text=self._trend_text())

    def _next_iid(self, prefix: str) -> str:
        self.storage_serial += 1
        return f"{prefix}-{self.storage_serial}"

    def _fill_overview(self, report: storage.StorageReport) -> None:
        tree = self.storage_trees["overview"]
        tree.delete(*tree.get_children())
        rows = self.storage_rows["overview"]
        rows.clear()
        self.storage_lazy.clear()
        for drive_report in report.drives:
            node = drive_report.tree
            whole = drive_report.drive.used or node.size
            iid = self._next_iid("drive")
            rows[iid] = node
            tree.insert("", tk.END, iid=iid, open=True, text=f"  {drive_report.drive.title}", tags=("group",),
                        values=(format_size(node.size), f"{node.files:,}", _share(node.size, whole),
                                "skipped" if drive_report.skipped else ""))
            self._insert_folder_children(iid, node, whole)
            if drive_report.other:
                tree.insert(iid, tk.END, iid=self._next_iid("other"), text="System, Recycle Bin and other",
                            tags=("locked",), values=(format_size(drive_report.other), "",
                                                      _share(drive_report.other, whole), "not scanned"))

    def _insert_folder_children(self, parent: str, node: storage.FolderNode, whole: int) -> None:
        tree = self.storage_trees["overview"]
        rows = self.storage_rows["overview"]
        for index, child in enumerate(node.children):
            iid = self._next_iid("folder")
            rows[iid] = child
            tags = ["alternate"] if index % 2 else []
            if folder_note(child):
                tags.append("locked")
            tree.insert(parent, tk.END, iid=iid, text=child.name, tags=tuple(tags), values=(
                format_size(child.size), f"{child.files:,}", _share(child.size, whole), folder_note(child)))
            if child.children:
                tree.insert(iid, tk.END, iid=f"{iid}:more", text="…")
                self.storage_lazy[iid] = (child, whole)
        rest = node.size - node.shown_size
        if node.children and rest > 0:
            tree.insert(parent, tk.END, iid=self._next_iid("rest"), text="Other files and smaller folders",
                        tags=("locked",), values=(format_size(rest), "", _share(rest, whole), ""))

    def _storage_expand(self) -> None:
        tree = self.storage_trees["overview"]
        iid = tree.focus()
        if iid in self.storage_lazy:
            node, whole = self.storage_lazy.pop(iid)
            if tree.exists(f"{iid}:more"):
                tree.delete(f"{iid}:more")
            self._insert_folder_children(iid, node, whole)

    def _fill_files(self, tab: str, files: list[storage.FileInfo], *, when: Callable[[storage.FileInfo], str],
                    empty: str) -> None:
        tree = self.storage_trees[tab]
        tree.delete(*tree.get_children())
        rows = self.storage_rows[tab]
        rows.clear()
        self._reset_ticks(tab)
        home = Path.home()
        for index, info in enumerate(files):
            iid = self._next_iid(tab)
            rows[iid] = info
            tags = ["alternate"] if index % 2 else []
            locked = bool(info.locked())
            if locked:
                tags.append("locked")
            tree.insert("", tk.END, iid=iid, tags=tuple(tags), image=self._tick_box(tab, iid, locked=locked),
                        values=(info.name, format_size(info.size), when(info),
                                notifier.friendly_folder(Path(info.folder), home), file_note(info)))
        self._toggle_empty(tab, not files, empty)
        self._paint_ticks(tab)

    def _toggle_empty(self, tab: str, empty: bool, text: str) -> None:
        state = self.storage_empty[tab]
        if empty:
            state.configure(text=text)
            state.place(relx=0.5, rely=0.5, anchor="center")
        else:
            state.place_forget()

    def _fill_biggest(self, report: storage.StorageReport) -> None:
        self._fill_files("biggest", report.biggest, when=lambda info: format_mtime(info.modified),
                         empty="No big files found\nNothing on the scanned drives stood out.")

    def _old_files(self) -> list[storage.FileInfo]:
        if self.storage_report is None:
            return []
        months = next((int(key) for key, label in MONTHS.items() if label == self.storage_months_var.get()), 6)
        return storage.old_files(self.storage_report.inbox_files, older_than_days=int(months * 30.44))

    def _fill_old(self, report: storage.StorageReport) -> None:
        label = self.storage_months_var.get()
        self._fill_files("old", self._old_files(), when=lambda info: _ago(info.last_touched),
                         empty=f"Nothing older than {label}\nYour inbox folders are nice and fresh.")

    # ---------------------------------------------------------- duplicates
    def _dup_groups(self, view: str | None = None) -> list[Any]:
        report = self.storage_report
        if report is None:
            return []
        view = view or self.storage_dup_view
        return {"exact": report.duplicates, "folders": report.folders, "similar": report.similar}[view]

    def _dup_titles(self) -> list[str]:
        titles = []
        for key, title in DUP_VIEWS:
            groups = self._dup_groups(key)
            titles.append(f"{title} ({len(groups)})" if self.storage_report is not None else title)
        return titles

    def _storage_dup_view_changed(self) -> None:
        chosen = self.storage_dup_view_var.get()
        for (key, _), title in zip(DUP_VIEWS, self._dup_titles()):
            if chosen == title or chosen.startswith(dict(DUP_VIEWS)[key]):
                self.storage_dup_view = key
        if self.storage_report is not None:
            self._fill_duplicates(self.storage_report)
        self._save_storage_state()

    def set_dup_view(self, view: str) -> None:
        if view in dict(DUP_VIEWS):
            self.storage_dup_view = view
            if self.storage_report is not None:
                self._fill_duplicates(self.storage_report)
            else:
                self.storage_dup_view_var.set(dict(DUP_VIEWS)[view])

    def _fill_duplicates(self, report: storage.StorageReport) -> None:
        tree = self.storage_trees["duplicates"]
        view = self.storage_dup_view
        selected = {self.storage_rows["duplicates"].get(iid) for iid in tree.selection()}
        tree.delete(*tree.get_children())
        rows = self.storage_rows["duplicates"]
        rows.clear()
        home = Path.home()
        titles = self._dup_titles()
        self.storage_dup_box.configure(values=titles)
        self.storage_dup_view_var.set(titles[[key for key, _ in DUP_VIEWS].index(view)])
        groups = self._dup_groups()
        photos = view == "similar"
        tree.heading("modified", text="Pixels" if photos else "Changed")

        def second(group: Any, position: int, info: Any) -> str:
            return group.dimensions(position) if photos else format_mtime(info.modified)

        for index, group in enumerate(groups):
            keeper = group.keeper
            extras = group.extras
            iid = f"dup-{index}"
            rows[iid] = (view, index, None)
            summary = (f"keep · {len(extras)} extra · {format_size(group.reclaimable)}" if extras
                       else "keep · other copies locked")
            name = f"{keeper.name}  ·  {keeper.files:,} files" if view == "folders" else keeper.name
            tree.insert("", tk.END, iid=iid, open=True, text=f"  {name}", tags=("keep",), values=(
                format_size(group.size), second(group, 0, keeper),
                notifier.friendly_folder(Path(keeper.folder), home), summary))
            for position, copy in enumerate(group.copies[1:], start=1):
                child = f"dup-{index}-{position}"
                rows[child] = (view, index, position)
                reason = copy.locked(duplicate=True)
                tree.insert(iid, tk.END, iid=child, text=copy.name, tags=("locked",) if reason else ("other",),
                            values=(format_size(copy.size), second(group, position, copy),
                                    notifier.friendly_folder(Path(copy.folder), home),
                                    f"kept · {SHORT_REASONS.get(reason, reason)}" if reason
                                    else "goes to the Recycle Bin"))
        for iid, row in rows.items():
            if row in selected:
                tree.selection_add(iid)
        if report.hash_cancelled and not groups:
            text = "The comparison was stopped\nScan again to finish comparing files."
        elif view == "folders":
            text = ("No copied folders\nNo folder of 5 MB or more is an exact copy of another."
                    if (self.settings is None or self.settings.storage.duplicate_folders)
                    else "Copied folders aren't looked for\nSwitch it on under Settings › Storage.")
        elif view == "similar":
            text = ("No similar photos\nNo two photos look the same." if report.photos_checked or
                    (self.settings is not None and self.settings.storage.similar_photos)
                    else "Similar photos aren't looked for\nSwitch it on under Settings › Storage.")
        else:
            text = "No duplicate copies\nEvery file you could clear here is one of a kind."
        self._toggle_empty("duplicates", not groups, text)
        if view == "similar":
            self.storage_preview_frame.grid()
            self._storage_preview()
        else:
            self.storage_preview_frame.grid_remove()
        self._set_storage_hint()

    def _storage_preview(self) -> None:
        if self.storage_dup_view != "similar" or not hasattr(self, "storage_preview_labels"):
            return
        group, position = None, 0
        for iid in self.storage_trees["duplicates"].selection()[:1]:
            row = self.storage_rows["duplicates"].get(iid)
            if row is not None and row[0] == "similar":
                groups = self._dup_groups("similar")
                if row[1] < len(groups):
                    group, position = groups[row[1]], row[2] or 0
        self.storage_previews.clear()
        shown = [(0, "Kept"), (position, "Selected")] if group is not None else []
        for (image_label, caption), slot in zip(self.storage_preview_labels, range(2)):
            if slot >= len(shown) or (slot == 1 and shown[1][0] == 0):
                image_label.configure(image="", text="")
                caption.configure(text="Select a photo to compare" if slot == 0 and group is None else "")
                continue
            index, title = shown[slot]
            info = group.copies[index]  # type: ignore[union-attr]
            photo = self._thumbnail(info.path)
            image_label.configure(image=photo or "", text="" if photo else "(can't show)")
            caption.configure(text=f"{title} · {group.dimensions(index)} · {format_size(info.size)}")  # type: ignore[union-attr]

    def _thumbnail(self, path: str) -> Any:
        box = (self.px(PREVIEW), self.px(PREVIEW))  # type: ignore[attr-defined]
        image = similar.thumbnail(storage._long(path), box)
        if image is None:
            return None
        try:
            from PIL import ImageTk

            photo = ImageTk.PhotoImage(image, master=self.root)
        except (ImportError, tk.TclError):
            return None
        self.storage_previews.append(photo)  # keep a reference while it's shown
        return photo

    def _show_storage_tab(self, tab: str) -> None:
        needs_scan = tab in SCAN_TABS and self.storage_report is None
        for key, view in self.storage_views.items():
            if key == tab and not needs_scan:
                view.grid(row=0, column=0, sticky="nsew")
            else:
                view.grid_remove()
        if needs_scan:
            self.storage_intro.place(relx=0.5, rely=0.5, anchor="center")
            self.storage_intro.lift()
        else:
            self.storage_intro.place_forget()
        for key, frame in self.storage_action_frames.items():
            if key == tab:
                frame.grid(row=0, column=0, sticky="e")
            else:
                frame.grid_remove()
        self._set_storage_hint()

    def _set_storage_hint(self) -> None:
        if not hasattr(self, "storage_hint"):
            return
        tab = self.storage_tab_var.get()
        text = self.storage_hints.get(tab, "")
        if not text:
            text = {
                "overview": "Open a folder to see what's inside. Folders marked system, project or excluded are "
                            "never offered for clearing.",
                "biggest": "The largest files on the scanned drives. Tick the boxes to pick several, "
                           "or Ctrl+A for all.",
                "old": "Files that have sat in your inbox folders untouched for a while. Tick the boxes to pick "
                       "several, or Ctrl+A for all.",
                "cleanup": "Click a row's box to tick it. Caches and temporary files are deleted — apps make them "
                           "again; leftovers in Downloads go to the Recycle Bin.",
                "duplicates": {"exact": "The same file in more than one place. The copy marked keep stays.",
                               "folders": "Whole folders that hold exactly the same files. One stays.",
                               "similar": "Photos that look the same but aren't identical — check the preview. "
                                          "The biggest, sharpest one is kept."}.get(self.storage_dup_view, ""),
            }.get(tab, "")
        picked = self.storage_picked.get(tab, "")
        if picked:
            text = f"{picked}  ·  {text}" if tab == "cloud" else picked
        self.storage_hint.configure(text=text)
        if self.storage_wrap_job is None and not self.closing:
            self.storage_wrap_job = self.root.after_idle(self._wrap_storage_hint)

    def _wrap_storage_hint(self) -> None:
        """Keep the hint beside the tab's buttons, wrapping instead of running underneath them."""
        self.storage_wrap_job = None
        if self.closing:
            return
        try:
            toolbar = self.storage_hint.master
            frame = self.storage_action_frames.get(self.storage_tab_var.get())
            used = frame.winfo_reqwidth() if frame is not None else 0
            width = toolbar.winfo_width()
            if width > 1:
                self.storage_hint.configure(wraplength=max(self.px(160), width - used - self.px(16)))  # type: ignore[attr-defined]
        except tk.TclError:
            pass

    def _storage_tab_changed(self) -> None:
        self._show_storage_tab(self.storage_tab_var.get())
        self._save_storage_state()
        if self.storage_tab_var.get() == "cleanup":
            self._junk_on_show()

    def show_storage_tab(self, tab: str) -> None:
        """Open the Storage page on ``tab`` (e.g. from a suggestion, the tray or a notification)."""
        if tab not in dict(TABS):
            return
        self.storage_tab_var.set(tab)
        if self.current_page != "storage":
            self._show_page("storage")  # type: ignore[attr-defined]
        self._storage_tab_changed()

    def _storage_months_changed(self) -> None:
        if self.storage_report is not None:
            self._fill_old(self.storage_report)
            self._update_storage_tiles()
            self._fill_suggestions()
        self._save_storage_state()

    def _sync_storage_controls(self) -> None:
        if not hasattr(self, "storage_scan_button"):
            return
        scanning = self.storage_scanning
        ready = self.storage_report is not None and not scanning and not self.busy
        for button in self.storage_buttons:
            try:
                button.configure(state="normal" if ready else "disabled")
            except tk.TclError:
                continue
        self.storage_scan_button.configure(state="disabled" if scanning else "normal",
                                           text="Scanning…" if scanning else "Scan drives")
        self.storage_drives_button.configure(state="disabled" if scanning else "normal")
        if self.storage_intro.button is not None:
            self.storage_intro.button.configure(state="disabled" if scanning else "normal")
        self._sync_cleanup_controls()
        self._sync_cloud_controls()

    def _apply_storage_tags(self) -> None:
        c = self.colors
        for tree in self.storage_trees.values():
            tree.tag_configure("alternate", background=c["row_alt"])
            tree.tag_configure("locked", foreground=c["dup_ink"])
            tree.tag_configure("group", font=(FONT_SEMI, 10))
            tree.tag_configure("keep", background=c["soft"], foreground=c["ink"], font=(FONT, 10, "bold"))
            tree.tag_configure("other", foreground=c["ink"])
        self._make_check_images()

    # ------------------------------------------------------------- actions
    def _selected_infos(self, tab: str) -> list[storage.FileInfo]:
        rows = self.storage_rows[tab]
        return [rows[iid] for iid in self.storage_trees[tab].selection() if isinstance(rows.get(iid), storage.FileInfo)]

    def _selected_copy(self) -> Any:
        tree = self.storage_trees["duplicates"]
        for iid in tree.selection():
            row = self.storage_rows["duplicates"].get(iid)
            if row is not None:
                view, index, position = row
                groups = self._dup_groups(view)
                if index < len(groups):
                    return groups[index].copies[position or 0]
        return None

    def _focused_info(self, tab: str) -> storage.FileInfo | None:
        """The row last clicked if it's selected, else the first selected one."""
        tree = self.storage_trees[tab]
        focus = self.storage_rows[tab].get(tree.focus())
        if isinstance(focus, storage.FileInfo) and tree.focus() in tree.selection():
            return focus
        return next(iter(self._selected_infos(tab)), None)

    def _storage_reveal(self, tab: str) -> None:
        info = self._selected_copy() if tab == "duplicates" else self._focused_info(tab)
        if info is None:
            return
        if isinstance(info, storage.FolderInfo):
            winshell.open_path(Path(info.path))
        else:
            winshell.reveal(Path(info.path))

    def _storage_open(self) -> None:
        node = self._selected_folder_node()
        if node is not None:
            winshell.open_path(Path(node.path))

    def _selected_folder_node(self) -> storage.FolderNode | None:
        tree = self.storage_trees["overview"]
        node = self.storage_rows["overview"].get(tree.focus() or next(iter(tree.selection()), ""))
        return node if isinstance(node, storage.FolderNode) else None

    def _storage_exclude_selected(self) -> None:
        node = self._selected_folder_node()
        if node is None:
            messagebox.showinfo("Exclude folder", "Select a folder in the list first.")
            return
        self.exclude_folder(node.path)

    def exclude_folder(self, path: str) -> None:
        """Never offer files from ``path`` for clearing or moving (saved to the settings)."""
        from . import config_store

        if storage._is_drive_root(path):
            messagebox.showinfo("Exclude folder", "A whole drive can't be excluded. Pick a folder on it.")
            return
        if not messagebox.askyesno("Exclude folder", f"Never offer files in this folder for clearing or moving?\n\n"
                                   f"{path}\n\nIts size still shows on the Overview. You can undo this under "
                                   "Settings › Storage."):
            return
        try:
            raw = config_store.read_raw(self.config_path)
            section = raw.get("storage") if isinstance(raw.get("storage"), dict) else {}
            excluded = [str(item) for item in section.get("exclude", [])]
            if os.path.normcase(path) not in [os.path.normcase(item) for item in excluded]:
                excluded.append(path)
            raw["storage"] = {**section, "exclude": excluded}
            config_store.save_raw(self.config_path, raw)
        except (OSError, ValueError) as exc:
            messagebox.showerror("Exclude folder", f"The settings couldn't be saved:\n\n{exc}")
            return
        self._load_config_from_entry(show_errors=False)  # type: ignore[attr-defined]
        if self.settings is not None and self.storage_report is not None:
            guard = self.guard_factory(self.settings)
            self.storage_guard = guard
            self.storage_report = _rescan_flags(self.storage_report, guard)
        self._render_storage()
        self.toast.show(f"✓  Files in {os.path.basename(path)} won't be offered any more.",  # type: ignore[attr-defined]
                        duration_ms=6000)

    def _storage_keep_copy(self) -> None:
        report = self.storage_report
        tree = self.storage_trees["duplicates"]
        picked = [self.storage_rows["duplicates"][iid] for iid in tree.selection()
                  if iid in self.storage_rows["duplicates"]]
        if report is None or len(picked) != 1 or picked[0][2] is None:
            messagebox.showinfo("Duplicates", "Select the one copy you want to keep.")
            return
        view, index, position = picked[0]
        groups = self._dup_groups(view)
        group = groups[index]
        groups[index] = group.keep(group.copies[position].path)
        self._fill_duplicates(report)
        self._update_storage_tiles()
        tree.selection_set(f"dup-{index}")

    def _storage_menu(self, event: tk.Event, tab: str) -> None:
        tree = self.storage_trees[tab]
        iid = tree.identify_row(event.y)
        if not iid:
            return
        if iid not in tree.selection():
            tree.selection_set(iid)
        tree.focus(iid)
        menu = tk.Menu(self.root, tearoff=False, background=self.colors["card"], foreground=self.colors["ink"],
                       activebackground=self.colors["selected"], activeforeground=self.colors["selected_ink"])
        off = "disabled" if self.busy or self.storage_scanning else "normal"
        if tab == "overview":
            if not isinstance(self.storage_rows["overview"].get(iid), storage.FolderNode):
                return
            menu.add_command(label="Open folder", command=self._storage_open)
            menu.add_command(label="Never offer files from this folder…", command=self._storage_exclude_selected,
                             state=off)
        elif tab in ("cleanup", "cloud"):
            self._panel_menu(menu, tab, iid, off)
        else:
            menu.add_command(label="Show in Explorer", command=lambda: self._storage_reveal(tab))
            menu.add_separator()
            if tab == "duplicates":
                menu.add_command(label="Keep this copy", command=self._storage_keep_copy, state=off)
                menu.add_command(label="Recycle this group's extras", state=off,
                                 command=lambda: self._recycle_duplicates(selected=True))
            else:
                count = len(self._selected_infos(tab))
                what = f"{count:,} files " if count > 1 else ""
                menu.add_command(label=f"Move {what}to Google Drive…", state=off,
                                 command=lambda: self.offload_selected(tab))
                menu.add_command(label=f"Move {what}to the Recycle Bin", state=off,
                                 command=lambda: self._recycle_selected(tab))
            info = self._selected_copy() if tab == "duplicates" else self._focused_info(tab)
            if info is not None:
                menu.add_separator()
                menu.add_command(label="Never offer files from this folder…", state=off,
                                 command=lambda: self.exclude_folder(info.folder))
        menu.tk_popup(event.x_root, event.y_root)

    def _recycle_selected(self, tab: str) -> None:
        infos = self._selected_infos(tab)
        if not infos:
            messagebox.showinfo("Storage", "Select one or more files first.")
            return
        if tab == "biggest":
            items = [storage.RecycleItem(info, "Big file", "Big file cleared from Storage") for info in infos]
            self.recycle_storage(items, title="Recycle big files")
        else:
            label = self.storage_months_var.get()
            items = [storage.RecycleItem(info, "Old download", f"Not touched for {label}") for info in infos]
            self.recycle_storage(items, title="Recycle old downloads")

    def _recycle_duplicates(self, *, selected: bool) -> None:
        report = self.storage_report
        if report is None:
            return
        view = self.storage_dup_view
        groups_all = self._dup_groups(view)
        if selected:
            tree = self.storage_trees["duplicates"]
            indexes = sorted({self.storage_rows["duplicates"][iid][1] for iid in tree.selection()
                              if iid in self.storage_rows["duplicates"]})
            if not indexes:
                messagebox.showinfo("Duplicates", "Select a group (or one of its copies) first.")
                return
            groups = [groups_all[index] for index in indexes if index < len(groups_all)]
        else:
            groups = list(groups_all)
        if view == "folders":
            items = [storage.RecycleItem(copy, "Duplicate folder", f"Copy of {group.keeper.path}", keeper=group.keeper)
                     for group in groups for copy in group.extras]
            title = "Recycle copied folders"
        elif view == "similar":
            items = [storage.RecycleItem(copy, "Similar photo", f"Looks like {group.keeper.path}",
                                         keeper=group.keeper, match="similar")
                     for group in groups for copy in group.extras]
            title = "Recycle similar photos"
        else:
            items = [storage.RecycleItem(copy, "Duplicate", f"Duplicate of {group.keeper.path}", keeper=group.keeper)
                     for group in groups for copy in group.extras]
            title = "Recycle duplicate copies"
        if not items:
            messagebox.showinfo("Duplicates", "There are no extra copies that can be cleared here.")
            return
        self.recycle_storage(items, title=title)

    def _window_handle(self) -> int:
        try:
            return int(self.root.wm_frame(), 16)
        except (tk.TclError, ValueError):
            return 0

    def recycle_storage(self, items: list[storage.RecycleItem], *, title: str) -> None:
        settings, guard = self.settings, self.storage_guard
        if self.busy or self.storage_scanning or settings is None or guard is None or not items:
            return
        ready, refused = storage.plan_recycle(items, guard, policy=self.recycle_policy)
        if not ready:
            lines = [f"{item.info.name}: {why}" for item, why in refused[:8]]
            messagebox.showinfo(title, "None of these can be cleared from here:\n\n" + "\n".join(lines))
            return
        total = sum(item.info.size for item in ready)
        folders = sum(1 for item in ready if item.is_folder)

        def line(item: storage.RecycleItem) -> str:
            extra = f", {item.info.files:,} files" if item.is_folder else ""  # type: ignore[union-attr]
            return f"•  {item.info.name}  ({format_size(item.info.size)}{extra})"

        lines = [line(item) for item in ready[:10]]
        if len(ready) > 10:
            lines.append(f"…and {len(ready) - 10} more")
        notes: list[str] = []
        if any(item.match == "similar" for item in ready):
            notes.append("These photos look like the ones being kept but aren't byte-for-byte the same — "
                         "check the preview if you're unsure. The biggest one of each set stays.")
        elif any(item.keeper is not None for item in ready):
            notes.append("One copy of every file stays where it is." if not folders else
                         "One copy of every folder stays where it is; each file is checked again first.")
        synced = sum(1 for item in ready if item.info.flags & storage.F_SYNCED)
        if synced:
            notes.append(f"{synced} of them sync to OneDrive, so they'll go from your other devices too "
                         "(OneDrive keeps its own recycle bin).")
        if refused:
            notes.append(f"{len(refused)} other item(s) stay put because they're locked or not safe to clear.")
        notes.extend(self._bin_warnings(ready))
        noun = "folder" if folders == len(ready) else "item" if folders else "file"
        text = (f"Move {len(ready)} {noun}{'s' if len(ready) != 1 else ''} ({format_size(total)}) to the Recycle Bin?"
                "\n\n" + "\n".join(lines) + ("\n\n" + " ".join(notes) if notes else "") +
                "\n\nYou can restore them from the Recycle Bin. The space comes back once you empty it.")
        if not messagebox.askyesno(title, text, icon="warning", default="no"):
            return
        hwnd = self._window_handle()
        recycler = self.recycler
        cancel = self.cancel_event = threading.Event()  # type: ignore[attr-defined]
        work_queue = self.queue  # type: ignore[attr-defined]

        def progress(done: int, count: int, label: str) -> None:
            work_queue.put(("progress", (done, count, label)))

        def work() -> storage.RecycleResult:
            with winshell.com_apartment():
                verified, stale = storage.verify_recycle(ready, should_cancel=cancel.is_set, on_progress=progress)
                if not verified:
                    return storage.RecycleResult("", refused=stale)
                with self.fs_lock:
                    result = storage.recycle_items(
                        verified, organizer=Organizer(settings), recycler=lambda path: recycler(path, hwnd),
                        should_cancel=cancel.is_set,
                        on_progress=lambda done, count, path: progress(done, count,
                                                                       f"Recycling {os.path.basename(path)}"))
            result.refused[:0] = stale
            return result

        self._sync_storage_controls()
        self._start_task("Moving files to the Recycle Bin…", work, self._show_recycle,  # type: ignore[attr-defined]
                         cancellable=True)

    def _bin_warnings(self, items: list[storage.RecycleItem]) -> list[str]:
        by_root: dict[str, int] = {}
        for item in items:
            drive = os.path.splitdrive(item.info.path)[0]
            if drive:
                by_root[drive + "\\"] = by_root.get(drive + "\\", 0) + item.info.size
        notes = []
        for root, adding in by_root.items():
            try:
                _, capacity = self.recycle_policy(root)
                held = self.bin_info(root)
            except OSError:
                continue
            if capacity and held is not None and held[0] + adding > capacity:
                notes.append(f"The Recycle Bin on {root[:2]} is nearly full, so Windows may empty its oldest "
                             "items to make room.")
        return notes

    def _show_recycle(self, payload: object) -> None:
        result = payload if isinstance(payload, storage.RecycleResult) else None
        if result is None:
            return
        report, guard = self.storage_report, self.storage_guard
        if result.recycled and report is not None and guard is not None:
            self.storage_report = report.without([item.info.path for item in result.recycled], guard)
        self._render_storage()
        if result.recycled:
            status = (f"Moved {len(result.recycled)} item(s) · {format_size(result.bytes)} to the Recycle Bin"
                      + (" · stopped part-way" if result.cancelled else ""))
            self.status_var.set(status)  # type: ignore[attr-defined]
            self.toast.show(f"✓  Moved {format_size(result.bytes)} to the Recycle Bin — "  # type: ignore[attr-defined]
                            "empty it to get the space back.", [("Open Recycle Bin", self.open_recycle_bin)],
                            duration_ms=12000)
            self._files_changed()  # type: ignore[attr-defined]
            self._junk_stale()
        else:
            self.status_var.set("Nothing was moved to the Recycle Bin")  # type: ignore[attr-defined]
        if result.log_error:
            messagebox.showerror("History log", "The files went to the Recycle Bin, but the history log could not "
                                                f"be written, so the clean-up stopped:\n\n{result.log_error}")
        if result.refused:
            lines = [f"{item.info.name}: {why}" for item, why in result.refused[:8]]
            if len(result.refused) > 8:
                lines.append(f"…and {len(result.refused) - 8} more")
            messagebox.showwarning("Some files were kept", "These stayed where they were:\n\n" + "\n".join(lines))

    def open_recycle_bin(self) -> None:
        try:
            winshell.open_recycle_bin()
        except OSError as exc:
            messagebox.showerror("Recycle Bin", str(exc))

    def explain_recycle_restore(self) -> None:
        if messagebox.askyesno("Restore from the Recycle Bin",
                               "Files cleared from the Storage page are in the Windows Recycle Bin. To put one back, "
                               "right-click it there and choose Restore.\n\nOpen the Recycle Bin now?"):
            self.open_recycle_bin()

    def _stop_storage(self) -> None:
        """Window closing: stop the scan thread and timers."""
        if self.storage_scan is not None:
            self.storage_scan.cancel()
        for job in (self.storage_poll_job, self.storage_meter_job, self.storage_wrap_job):
            if job:
                try:
                    self.root.after_cancel(job)
                except tk.TclError:
                    pass
        self.storage_poll_job = self.storage_meter_job = self.storage_wrap_job = None
        if hasattr(self, "storage_progress"):
            self.storage_progress.stop()
        self._stop_cleanup()


def _rescan_flags(report: storage.StorageReport, guard: storage.Guard) -> storage.StorageReport:
    """The same report with every file's lock flags worked out again (after an exclusion changed)."""
    from dataclasses import replace

    def mark(info):
        return replace(info, flags=info.flags | guard.file_flags(info.path))

    return replace(
        report, biggest=[mark(info) for info in report.biggest], inbox_files=[mark(info) for info in report.inbox_files],
        duplicates=[replace(group, copies=tuple(mark(copy) for copy in group.copies)) for group in report.duplicates],
        similar=[replace(group, copies=tuple(mark(copy) for copy in group.copies)) for group in report.similar],
        folders=[replace(group, copies=tuple(mark(copy) for copy in group.copies)) for group in report.folders])
