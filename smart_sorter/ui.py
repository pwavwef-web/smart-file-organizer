from __future__ import annotations

import csv
import logging
import os
import queue
import threading
import time
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Iterable

import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from . import __version__, applog, classifier as classifier_module, config_store, explorer, learn, locate, notifier, winshell
from .config import Settings, ai_service, load_settings
from .folder_match import FolderGroup
from .formatting import (
    AGE_UNITS,
    LARGE_FILE_BYTES,
    age_to_seconds,
    batch_status,
    confirm_text,
    format_local_time,
    format_mtime,
    format_size,
    relative_time,
)
from .insights import summarize
from .models import PlannedMove
from .organizer import Organizer, ScanCancelled
from .schedule import (
    CLOCK_SLIP,
    DAY_NAMES,
    RUN,
    SKIP,
    TidySchedule,
    decide,
    describe_moment,
    next_slot,
    parse_moment,
    parse_times,
)
from .tray import SEPARATOR, SESSION_END, TRAY_READY, MenuItem, TrayIcon
from .ui_dialogs import BatchDialog, CategoryDialog, RuleDialog, ShortcutsDialog
from .ui_find import FindDialog
from .ui_glass import mix, style_window
from .ui_motion import Motion, ease_out_cubic, ease_out_quint
from .ui_sidebar import Sidebar
from .ui_state import load_state, save_state, state_path
from .ui_storage import StoragePage
from .ui_theme import FONT, apply_styles, icon, mono_font, palette
from .ui_widgets import (
    EmptyState,
    Painter,
    ScrollableFrame,
    ShimmerBar,
    StatTile,
    Toast,
    Tooltip,
    draw_columns,
    draw_hbars,
)
from .versions import CopyStack, modified as versions_modified
from .watcher import AutoTidy, TidyRound, tidy_once

log = logging.getLogger(__name__)

SCHEDULE_START_DELAY = 60  # seconds after starting before a scheduled tidy may run, so sign-in stays quick
SCHEDULE_QUIT_WAIT = 20    # seconds quitting waits for a scheduled tidy that is part-way through moving files


@dataclass(frozen=True)
class PreviewResult:
    settings: Settings
    files: list[Path]
    moves: list[PlannedMove]
    skipped_in_place: int
    duplicates: int
    gemini_error: str | None
    meta: dict[Path, tuple[int | None, float | None]] = field(default_factory=dict)
    folders: tuple[Path, ...] = ()
    recursive: bool = False
    unreadable: int = 0  # files plan() had to leave out (damaged, odd dates)
    picked: bool = False  # files picked in Explorer rather than a folder
    left_out: int = 0  # picked files the settings never move (shortcuts, lock files)


@dataclass(frozen=True)
class ApplyResult:
    settings: Settings
    batch_id: str
    moves: list[PlannedMove]
    failures: list[tuple[PlannedMove, str]] = field(default_factory=list)
    cleaned: int = 0


PAGES: tuple[tuple[str, str, str], ...] = (  # key, title, icon name (see ui_theme.ICONS)
    ("plan", "Sort plan", "plan"),
    ("activity", "Activity", "activity"),
    ("folders", "Folders", "folders"),
    ("insights", "Insights", "insights"),
    ("storage", "Storage", "storage"),
    ("rules", "Rules", "rules"),
    ("settings", "Settings", "settings"),
    ("about", "About", "about"),
)
STORAGE_KINDS = ("move", "recycle", "clean", "offload")  # the history events the Activity page lists
ALL_CATEGORIES = "All categories"
VIEW_ALL = "All rows"
VIEW_PENDING = "Still to organize"
VIEW_LOW = "Needs a look (low confidence)"
VIEW_DUPLICATES = "Duplicates"
VIEW_LARGE = "Large files (100 MB+)"
VIEWS = (VIEW_ALL, VIEW_PENDING, VIEW_LOW, VIEW_DUPLICATES, VIEW_LARGE)
LOW_CONFIDENCE = 0.6
HIGH_CONFIDENCE = 0.8
AI_CHOICES = {"gemini": "Gemini (Google)", "claude": "Claude (Anthropic)"}
DUPLICATE_CHOICES = {
    "separate": "Keep both — park the copy in Duplicates",
    "skip": "Leave the copy where it is",
    "version": "Keep both side by side, numbered",
}
PLAN_COLUMNS = (
    ("file", "File", 210), ("size", "Size", 74), ("modified", "Modified", 128), ("category", "Category", 112),
    ("destination", "Goes to", 260), ("action", "Action", 92), ("confidence", "Confidence", 86),
    ("classifier", "Recognized by", 112), ("reason", "Why", 260), ("note", "Note", 150),
)


def parse_extensions(value: str) -> set[str]:
    result: set[str] = set()
    for item in value.split(","):
        cleaned = item.strip().casefold()
        if cleaned:
            result.add(cleaned if cleaned.startswith(".") else f".{cleaned}")
    return result


def parse_optional_int(value: str, *, minimum: int = 0) -> int | None:
    cleaned = value.strip()
    if not cleaned:
        return None
    number = int(cleaned)
    if number < minimum:
        raise ValueError(f"Must be {minimum} or higher")
    return number


def move_action_label(move: PlannedMove, *, applied: bool) -> str:
    if move.note == "duplicate skipped":
        return "Skipped" if applied else "Skip duplicate"
    return "Moved" if applied else "Move"


def format_confidence(value: float) -> str:
    return f"{value:.0%}"


def category_summary(moves: Iterable[PlannedMove]) -> str:
    counts = Counter(move.classification.category for move in moves if move.note != "duplicate skipped")
    if not counts:
        return "No movable files"
    return ", ".join(f"{name}: {count}" for name, count in counts.most_common(4))


def matches_filters(move: PlannedMove, *, query: str = "", category: str = ALL_CATEGORIES, view: str = VIEW_ALL,
                    size: int | None = None, state: str = "pending") -> bool:
    """Whether a plan row should be visible under the search box and filters."""
    if category not in ("", ALL_CATEGORIES) and move.classification.category != category:
        return False
    if view == VIEW_PENDING and state != "pending":
        return False
    if view == VIEW_LOW and move.classification.confidence >= LOW_CONFIDENCE:
        return False
    if view == VIEW_DUPLICATES and "duplicate" not in move.note:
        return False
    if view == VIEW_LARGE and (size or 0) < LARGE_FILE_BYTES:
        return False
    terms = query.casefold().split()
    if terms:
        haystack = " ".join((move.source.name, move.classification.category, str(move.destination),
                             move.classification.reason, move.classification.source, move.note)).casefold()
        return all(term in haystack for term in terms)
    return True


def split_list(value: str) -> list[str]:
    return [item.strip() for item in value.split(",") if item.strip()]


def shorten_path(value: str, limit: int = 84) -> str:
    """Middle-ellipsize a long path so both the drive and the file stay visible."""
    if len(value) <= limit:
        return value
    keep = (limit - 1) // 2
    return f"{value[:keep]}…{value[-(limit - 1 - keep):]}"


class SmartSorterApp(StoragePage):
    def __init__(self, root: tk.Tk, config_path: Path, *, handoff_dir: Path | None = None,
                 start_folder: str | None = None, background: bool = False, tray: bool = False,
                 notice: str | None = None, watch_storage: bool = False,
                 start_files: list[str] | None = None) -> None:
        self.root = root
        self.watch_storage = watch_storage  # free-space alerts and the weekly junk check (the real app only)
        self.last_error_notice = 0.0
        self.root.report_callback_exception = self._report_callback_exception
        self.root.title("Smart File Organizer")
        self.root.protocol("WM_DELETE_WINDOW", self.close)
        # Windows sign-out, or an installer closing the app to upgrade it.
        self.root.protocol("WM_SAVE_YOURSELF", self._session_ending)
        self.session_ending = False
        self.config_path = config_path
        self.state_file = state_path(Path(config_path).expanduser().resolve())
        self.ui_state = load_state(self.state_file)
        self.colors = palette(self.ui_state.theme)
        self.paint = Painter(self.colors)
        self.scale = max(1.0, self.root.winfo_fpixels("1i") / 96)
        self.style = ttk.Style(self.root)
        apply_styles(self.style, self.colors, self.scale)
        self.root.configure(background=self.colors["bg"])
        self.motion = Motion(self.root, enabled=self.ui_state.animations)
        self.mono = mono_font(self.root)
        self.tiles: list[StatTile] = []
        self._place_window()

        self.handoff_dir = handoff_dir
        self.settings: Settings | None = None
        self.moves_by_iid: dict[str, PlannedMove] = {}
        self.row_state: dict[str, str] = {}
        self.row_error: dict[str, str] = {}
        self.new_folder_rows: set[str] = set()  # pending rows whose destination folder isn't there yet
        self.row_order: list[str] = []
        self.meta: dict[Path, tuple[int | None, float | None]] = {}
        self.preview_moves: list[PlannedMove] = []
        self.preview_settings: Settings | None = None
        self.preview_folders: tuple[Path, ...] = ()
        self.preview_recursive = False
        self.picked_files: list[Path] = []  # files picked in Explorer: the plan covers just these
        self.explorer_requests: list[tuple[str, list[str]]] = []  # waiting for the current task to finish
        self.history_rows: dict[str, dict[str, Any]] = {}
        self.history_data: list[dict[str, Any]] = []
        self.busy = False
        self.input_widgets: list[tk.Misc] = []
        self.worker: threading.Thread | None = None
        self.queue: queue.Queue[tuple[str, object]] = queue.Queue()
        self.success_handler: Callable[[object], None] | None = None
        self.cancel_event = threading.Event()
        self.fs_lock = threading.Lock()
        self.auto_tidy: AutoTidy | None = None
        self.auto_queue: queue.Queue[TidyRound] = queue.Queue()
        self.last_auto_round = ""
        self.current_page = "plan"
        self.insights_dirty = True
        self.loading_form = False
        self.settings_dirty = False
        self.tick_count = 0
        self.tick_id: str | None = None
        self.search_job: str | None = None
        self.folders_job: str | None = None
        self.fade_job: str | None = None
        self.closing = False
        self.folder_groups: list[FolderGroup] = []
        self.folder_rows: dict[str, tuple[int, str]] = {}
        self.folder_keep_choice: dict[str, str] = {}
        self.pages: dict[str, ttk.Frame] = {}
        self.chart_canvases: list[tuple[tk.Canvas, Callable[[tk.Canvas], None]]] = []
        self.inbox_items: list[str] = []
        self.rules_raw: list[dict[str, Any]] = []
        self.explained: PlannedMove | None = None
        self.tray: TrayIcon | None = None
        self.tray_job: str | None = None
        self.tray_menu_state: tuple[object, ...] = ()
        self.hide_when_tray_ready = False  # minimized only because the tray icon wasn't showing yet
        self.find_dialog: FindDialog | None = None
        self.find_cache: tuple[tuple[int, int], list[locate.Trail]] | None = None
        self.copy_stacks: list[CopyStack] = []
        self.copy_rows: dict[str, int] = {}
        self.paused_until = 0.0  # auto-tidy paused from the tray until this time
        self.schedule_worker: threading.Thread | None = None
        self.schedule_ready_at = time.monotonic() + SCHEDULE_START_DELAY
        self.schedule_line = ""
        self.topmost_job: str | None = None
        self._init_storage()

        self.config_var = tk.StringVar(value=str(config_path))
        self.folder_var = tk.StringVar()
        self.extensions_var = tk.StringVar()
        self.categories_var = tk.StringVar()
        self.limit_var = tk.StringVar()
        self.min_age_var = tk.StringVar(value="0")
        self.min_age_unit_var = tk.StringVar(value=self.ui_state.age_unit if self.ui_state.age_unit in AGE_UNITS else "seconds")
        self.recursive_var = tk.BooleanVar(value=False)
        self.status_var = tk.StringVar(value="Loading settings…")
        self.summary_var = tk.StringVar(value="Your next little fresh start begins here.")
        self.gemini_var = tk.StringVar(value="")
        self.last_scan_var = tk.StringVar(value="")
        self.file_count_var = tk.StringVar(value="0")
        self.category_count_var = tk.StringVar(value="0")
        self.selected_count_var = tk.StringVar(value="0")
        self.selected_size_var = tk.StringVar(value="0 B")
        self.search_var = tk.StringVar()
        self.category_filter_var = tk.StringVar(value=ALL_CATEGORIES)
        self.view_filter_var = tk.StringVar(value=VIEW_ALL)
        self.history_search_var = tk.StringVar()
        self.auto_pill_var = tk.StringVar(value="○  Auto-tidy is off")
        self.schedule_status_var = tk.StringVar(value="")
        self.theme_var = tk.StringVar(value=self.ui_state.theme)
        self.auto_tidy_var = tk.BooleanVar(value=False)
        self.startup_var = tk.BooleanVar(value=winshell.startup_enabled())
        self.explorer_var = tk.BooleanVar(value=explorer.registered())
        self.details_var = tk.BooleanVar(value=self.ui_state.show_details)
        self.animations_var = tk.BooleanVar(value=self.ui_state.animations)
        self.tray_var = tk.BooleanVar(value=self.ui_state.close_to_tray)
        self.filters_open = False
        self.sort_column = self.ui_state.sort_column
        self.sort_descending = self.ui_state.sort_descending

        self._build_layout()
        self._apply_tree_tags()
        self._load_config_from_entry(show_errors=True, reset_controls=True)
        for variable in (self.config_var, self.folder_var, self.extensions_var, self.categories_var,
                         self.limit_var, self.min_age_var, self.min_age_unit_var, self.recursive_var):
            variable.trace_add("write", self._invalidate_preview)
        for variable in (self.extensions_var, self.categories_var, self.limit_var, self.min_age_var):
            variable.trace_add("write", lambda *args: self._update_filter_badge())
        self.folder_var.trace_add("write", lambda *args: self._folder_typed())
        self.search_var.trace_add("write", lambda *args: self._schedule_render())
        self.category_filter_var.trace_add("write", lambda *args: self._render_plan())
        self.view_filter_var.trace_add("write", lambda *args: self._render_plan())
        self.history_search_var.trace_add("write", lambda *args: self._render_history())
        self._bind_shortcuts()
        page = self.ui_state.page if self.ui_state.page in dict((key, 0) for key, _, _ in PAGES) else "plan"
        self._show_page(page)
        if self.ui_state.auto_tidy and self.settings is not None:
            self._set_auto_tidy(True, confirm=False)
        self.tick_id = self.root.after(500, self._tick)
        self.root.bind("<Destroy>", lambda event: self._cancel_timers() if event.widget is self.root else None, add="+")
        if tray:
            self._start_tray()
        if start_folder:
            self.root.after(250, lambda: self.open_folder_request(start_folder))
        if start_files:
            self.root.after(250, lambda: self.explorer_request("preview", list(start_files)))
        if notice:
            self.root.after(700, lambda: self._show_notice(notice, background=background))
        if background:
            # Signed in to Windows: wait quietly in the notification area (or the taskbar).
            self.root.after(50, self._hide_at_sign_in)
        elif self.motion.enabled:
            self.root.attributes("-alpha", 0.0)  # fade in once the first frame is painted
            self.fade_job = self.root.after(40, lambda: self.motion.tween(
                "window", 420, lambda t: self.root.attributes("-alpha", t), ease=ease_out_cubic))
        self._style_chrome()

    # ------------------------------------------------------------------ errors
    def _report_callback_exception(self, kind: type[BaseException], value: BaseException, tb: Any) -> None:
        """A button, key or timer hit an unexpected error: record it, say so, keep going."""
        log.error("Unexpected error in the window", exc_info=(kind, value, tb))
        now = time.monotonic()
        if now - self.last_error_notice < 30:
            return  # one line per burst, not one per timer tick
        self.last_error_notice = now
        try:
            self.status_var.set("Something went wrong — the details are in the app log (About › App log)")
        except (AttributeError, tk.TclError):
            pass

    def _show_notice(self, text: str, *, background: bool) -> None:
        """Something the user should know about start-up (settings put back from a backup)."""
        if background:
            threading.Thread(target=notifier.notify, name="notify", daemon=True,
                             args=("Smart File Organizer", text.split("\n\n")[0])).start()
        else:
            messagebox.showwarning("Smart File Organizer", text, parent=self.root)

    # ------------------------------------------------------------------ window
    def px(self, value: float) -> int:
        """Design pixels to screen pixels (the app is DPI aware for crisp text)."""
        return int(round(value * self.scale))

    def _work_area(self) -> tuple[int, int, int, int]:
        """The usable screen rectangle (left, top, width, height), taskbar excluded."""
        if os.name == "nt":
            try:
                import ctypes
                from ctypes import wintypes

                rect = wintypes.RECT()
                if ctypes.windll.user32.SystemParametersInfoW(0x30, 0, ctypes.byref(rect), 0):  # SPI_GETWORKAREA
                    return rect.left, rect.top, rect.right - rect.left, rect.bottom - rect.top
            except (AttributeError, OSError):
                pass
        return 0, 0, self.root.winfo_screenwidth(), self.root.winfo_screenheight() - self.px(48)

    def _place_window(self) -> None:
        area_left, area_top, area_width, area_height = self._work_area()
        chrome = self.px(40)  # title bar and borders sit outside the geometry we set
        width = min(self.px(1240), area_width - self.px(24))
        height = min(self.px(820), area_height - chrome - self.px(8))
        self.root.minsize(min(self.px(980), width), min(self.px(600), height))
        geometry = f"{width}x{height}+{area_left + self.px(12)}+{area_top + self.px(4)}"
        saved = self.ui_state.geometry
        try:
            size, x, y = saved.replace("-", "+-").split("+")[:3] if saved else ("", "", "")
            saved_width, saved_height = (int(part) for part in size.split("x"))
            left, top = int(x), int(y)
            if (self.px(360) <= saved_width <= area_width and self.px(300) <= saved_height <= area_height - chrome
                    and area_left - self.px(20) <= left < area_left + area_width - self.px(120)
                    and area_top <= top < area_top + area_height - self.px(120)):
                geometry = f"{saved_width}x{saved_height}+{left}+{top}"
        except ValueError:
            pass
        self.root.geometry(geometry)
        if self.ui_state.zoomed:
            try:
                self.root.state("zoomed")
            except tk.TclError:
                pass

    def _save_ui_state(self) -> None:
        try:
            state = self.root.state()
            if state in ("normal", "zoomed"):  # not while hidden in the tray or minimized
                if state == "normal":
                    self.ui_state.geometry = self.root.geometry()
                self.ui_state.zoomed = state == "zoomed"
        except tk.TclError:
            pass
        self.ui_state.page = self.current_page
        self.ui_state.theme = self.theme_var.get()
        self.ui_state.age_unit = self.min_age_unit_var.get()
        self.ui_state.show_details = bool(self.details_var.get())
        self.ui_state.sort_column = self.sort_column
        self.ui_state.sort_descending = self.sort_descending
        self.ui_state.auto_tidy = (self.auto_tidy is not None and self.auto_tidy.running) or self.paused_until > 0
        save_state(self.state_file, self.ui_state)

    def _label(self, parent: tk.Misc, *, bg: str = "card", fg: str = "ink", **options: Any) -> tk.Label:
        options.setdefault("font", (FONT, 10))
        return self.paint(tk.Label(parent, **options), background=bg, foreground=fg)

    def _tip(self, widget: tk.Misc, text: str | Callable[[], str]) -> None:
        Tooltip(widget, text, lambda: self.colors)

    def _card(self, parent: tk.Misc, padding: int | tuple[int, ...] | None = None) -> ttk.Frame:
        """A frosted panel. Its rounded edge and shadow live in the frame's
        border, so the padding grows by that margin."""
        values = (self.px(16),) if padding is None else (padding if isinstance(padding, tuple) else (padding,))
        if len(values) == 1:
            left = top = right = bottom = values[0]
        elif len(values) == 2:
            left, top = values
            right, bottom = values
        else:
            left, top, right, bottom = values[:4]
        return ttk.Frame(parent, style="Panel.TFrame", padding=(left + self.px(5), top + self.px(2),
                                                                 right + self.px(5), bottom + self.px(8)))

    def _tile(self, parent: tk.Misc, title: str, variable: tk.StringVar, icon_name: str, tint: str,
              tip: str = "") -> StatTile:
        tile = StatTile(parent, title=title, variable=variable, icon_name=icon_name, tint=tint,
                        colors=lambda: self.colors, motion=self.motion, scale=self.scale)
        if tip:
            self._tip(tile.canvas, tip)
        self.tiles.append(tile)
        return tile

    def _style_chrome(self) -> None:
        """Match the Windows title bar to the theme."""
        style_window(self.root, dark=self.colors["mode"] == "dark", caption=self.colors["caption"],
                     text=self.colors["ink"], corners=False)

    def _page_header(self, page: ttk.Frame, title: str, subtitle: str) -> ttk.Frame:
        header = ttk.Frame(page)
        header.grid(row=0, column=0, sticky="ew")
        header.columnconfigure(0, weight=1)
        ttk.Label(header, text=title, style="Header.TLabel").grid(row=0, column=0, sticky="w")
        ttk.Label(header, text=subtitle, style="Muted.TLabel").grid(row=1, column=0, sticky="w", pady=(2, 0))
        return header

    # ------------------------------------------------------------------ layout
    def _build_layout(self) -> None:
        self.root.columnconfigure(1, weight=1)
        self.root.rowconfigure(0, weight=1)
        self._build_sidebar()
        self.content = ttk.Frame(self.root)
        self.content.grid(row=0, column=1, sticky="nsew")
        self.content.columnconfigure(0, weight=1)
        self.content.rowconfigure(0, weight=1)
        self.holder = ttk.Frame(self.content)
        self.holder.grid(row=0, column=0, sticky="nsew")
        for key, _, _ in PAGES:
            # Pages are placed rather than gridded so they can slide in.
            page = ttk.Frame(self.holder, padding=(self.px(22), self.px(10), self.px(22), self.px(2)))
            page.columnconfigure(0, weight=1)
            self.pages[key] = page
        self._build_plan_page(self.pages["plan"])
        self._build_activity_page(self.pages["activity"])
        self._build_folders_page(self.pages["folders"])
        self._build_insights_page(self.pages["insights"])
        self._build_storage_page(self.pages["storage"])
        self._build_rules_page(self.pages["rules"])
        self._build_settings_page(self.pages["settings"])
        self._build_about_page(self.pages["about"])
        self._build_footer()
        self.toast = Toast(self.content, self.paint, self.scale, self.motion)

    def _build_sidebar(self) -> None:
        self.sidebar = Sidebar(
            self.root, pages=PAGES, scale=self.scale, colors=self.colors, motion=self.motion,
            theme=self.theme_var.get(), on_page=self._show_page,
            on_auto=lambda: self._set_auto_tidy(not (self.auto_tidy and self.auto_tidy.running)),
            on_theme=self.set_theme, on_close=self.quit_app, on_find=self.open_find)
        self.sidebar.grid(row=0, column=0, sticky="nsew")
        self.sidebar.set_tag("storage", "NEW")

    def _build_footer(self) -> None:
        px = self.px
        footer = ttk.Frame(self.content, padding=(px(22), px(2), px(22), px(10)))
        footer.grid(row=1, column=0, sticky="ew")
        footer.columnconfigure(1, weight=1)
        ttk.Label(footer, textvariable=self.status_var, style="Status.TLabel").grid(row=0, column=0, sticky="w")
        meta = ttk.Frame(footer)
        meta.grid(row=0, column=1, sticky="e", padx=(px(12), 0))
        ttk.Label(meta, textvariable=self.last_scan_var, style="Hint.TLabel").pack(anchor="e")
        ttk.Label(meta, textvariable=self.gemini_var, style="Hint.TLabel").pack(anchor="e")
        self.progress = ShimmerBar(footer, colors=lambda: self.colors, scale=self.scale, length=150)
        self.progress.grid(row=0, column=2, padx=(px(12), 0))
        self.progress.grid_remove()
        self.cancel_button = ttk.Button(footer, text="Cancel", style="Bg.Small.TButton", command=self.cancel_task)
        self.cancel_button.grid(row=0, column=3, padx=(px(8), 0))
        self.cancel_button.grid_remove()
        self._tip(self.cancel_button, "Stop the scan (Esc)")

    # ------------------------------------------------------------- plan page
    def _build_plan_page(self, page: ttk.Frame) -> None:
        px = self.px
        page.rowconfigure(4, weight=1)
        header = self._page_header(page, "Make space for good things.",
                                   "Preview first, organize what you like, undo anything.")
        hint = ttk.Label(header, text="F1 · Shortcuts", style="Hint.TLabel", cursor="hand2")
        hint.grid(row=0, column=1, sticky="ne", pady=(px(6), 0))
        hint.bind("<Button-1>", lambda event: self.show_shortcuts())

        self.welcome = self._card(page, padding=(px(14), px(6)))
        self.welcome.grid(row=1, column=0, sticky="ew", pady=(px(8), 0))
        self.welcome.columnconfigure(1, weight=1)
        glyph, family = icon("spark")
        self._label(self.welcome, text=glyph, font=(family, 14), fg="accent").grid(row=0, column=0, padx=(0, px(10)))
        welcome_text = self._label(
            self.welcome, fg="ink", justify="left", anchor="w", font=(FONT, 9),
            text="Welcome! Pick a folder — or leave it blank for all your inboxes — and press Preview. "
                 "Check where each file would go (right-click a row to change it), then Organize. "
                 "Every batch can be undone from Activity.")
        welcome_text.grid(row=0, column=1, sticky="ew")
        self.welcome.bind("<Configure>", lambda event: welcome_text.configure(
            wraplength=max(px(200), event.width - px(190))))
        ttk.Button(self.welcome, text="Got it", style="Small.TButton", command=self._dismiss_welcome).grid(
            row=0, column=2, padx=(px(10), 0))
        if self.ui_state.welcomed:
            self.welcome.grid_remove()

        stats = ttk.Frame(page)
        stats.grid(row=2, column=0, sticky="ew", pady=(px(10), px(2)))
        for index, (title, variable, tint, icon_name, tip) in enumerate((
                ("Files in plan", self.file_count_var, "stat1", "files", "Files the preview found something to do with"),
                ("Categories", self.category_count_var, "stat2", "tag", "Different kinds of files in the plan"),
                ("Selected", self.selected_count_var, "stat3", "selected", "Rows that Organize will move"),
                ("Size selected", self.selected_size_var, "stat4", "size", "Total size of the selected files"))):
            stats.columnconfigure(index, weight=1, uniform="stat")
            self._tile(stats, title, variable, icon_name, tint, tip).grid(
                row=0, column=index, sticky="ew", padx=(0 if index == 0 else px(4), 0))

        source = self._card(page, padding=(px(14), px(8)))
        source.grid(row=3, column=0, sticky="ew", pady=(0, px(2)))
        source.columnconfigure(0, weight=1)
        self._section_title(source, "01", "Choose a corner to tidy").grid(row=0, column=0, sticky="w")
        self.chips = ttk.Frame(source, style="Card.TFrame")
        self.chips.grid(row=0, column=1, columnspan=4, sticky="e")

        self.folder_box = ttk.Combobox(source, textvariable=self.folder_var, values=(), state="normal")
        self.folder_box.grid(row=1, column=0, sticky="ew", pady=(px(6), 0))
        self._tip(self.folder_box, "Leave blank to preview all your inbox folders at once")
        recursive = ttk.Checkbutton(source, text="Include subfolders", variable=self.recursive_var)
        recursive.grid(row=1, column=1, padx=(px(10), 0), pady=(px(6), 0))
        self._tip(recursive, "Also look inside folders within the chosen folder")
        self.filters_button = ttk.Button(source, text="Filters ▸", command=self._toggle_filters)
        self.filters_button.grid(row=1, column=2, padx=(px(8), 0), pady=(px(6), 0))
        self._tip(self.filters_button, "Limit the preview by file type, category, count or age")
        browse = ttk.Button(source, text="Choose folder…", command=self._choose_folder)
        browse.grid(row=1, column=3, padx=(px(8), 0), pady=(px(6), 0))
        self._tip(browse, "Ctrl+O")
        self.preview_button = ttk.Button(source, text="Preview files  →", style="Primary.TButton", command=self.preview)
        self.preview_button.grid(row=1, column=4, padx=(px(8), 0), pady=(px(6), 0))
        self._tip(self.preview_button, "See where everything would go. Nothing moves yet. (F5)")
        self.input_widgets.extend((self.folder_box, browse, recursive))

        self.filters = ttk.Frame(source, style="Card.TFrame")
        self.filters.grid(row=2, column=0, columnspan=5, sticky="ew", pady=(px(8), 0))
        fields = (("Only types", self.extensions_var, 14, "Comma separated, e.g. pdf, jpg, docx"),
                  ("Categories", self.categories_var, 14, "Only plan these categories, e.g. PDFs, Images"),
                  ("Max files", self.limit_var, 6, "Stop after this many files — handy for a quick test"),
                  ("Older than", self.min_age_var, 5, "Skip files changed more recently than this"))
        for index, (label, variable, width, tip) in enumerate(fields):
            ttk.Label(self.filters, text=label, style="CardMuted.TLabel").grid(
                row=0, column=index * 2, sticky="w", padx=(0 if index == 0 else px(12), px(6)))
            entry = ttk.Entry(self.filters, textvariable=variable, width=width)
            entry.grid(row=0, column=index * 2 + 1, sticky="w")
            self._tip(entry, tip)
            self.input_widgets.append(entry)
        unit = ttk.Combobox(self.filters, textvariable=self.min_age_unit_var, values=tuple(AGE_UNITS),
                            state="readonly", width=8)
        unit.grid(row=0, column=8, sticky="w", padx=(px(4), 0))
        self.input_widgets.append(unit)
        reset = ttk.Label(self.filters, text="Reset", style="Link.TLabel", cursor="hand2")
        reset.grid(row=0, column=9, sticky="w", padx=(px(12), 0))
        reset.bind("<Button-1>", lambda event: self._reset_filters())
        self.filters.grid_remove()

        self.picked_bar = ttk.Frame(source, style="Card.TFrame")
        self.picked_bar.grid(row=3, column=0, columnspan=5, sticky="ew", pady=(px(8), 0))
        self.picked_bar.columnconfigure(1, weight=1)
        glyph, family = icon("files")
        self._label(self.picked_bar, text=glyph, font=(family, 11), fg="accent").grid(row=0, column=0,
                                                                                     padx=(0, px(8)))
        self.picked_label = self._label(self.picked_bar, text="", fg="ink", anchor="w", font=(FONT, 9))
        self.picked_label.grid(row=0, column=1, sticky="ew")
        back = ttk.Label(self.picked_bar, text="Show folders instead", style="Link.TLabel", cursor="hand2")
        back.grid(row=0, column=2, padx=(px(10), 0))
        back.bind("<Button-1>", lambda event: self._clear_picked())
        self._tip(back, "Go back to previewing a folder, or all your inboxes")
        self.picked_bar.grid_remove()

        plan = self._card(page, padding=(px(14), px(10)))
        plan.grid(row=4, column=0, sticky="nsew")
        plan.columnconfigure(0, weight=1)
        plan.rowconfigure(1, weight=1)
        toolbar = ttk.Frame(plan, style="Card.TFrame")
        toolbar.grid(row=0, column=0, sticky="ew", pady=(0, px(8)))
        toolbar.columnconfigure(1, weight=1)
        self._section_title(toolbar, "02", "Your plan").grid(row=0, column=0, sticky="w")
        self._search_icon(toolbar).grid(row=0, column=2, padx=(0, px(6)))
        self.search_entry = ttk.Entry(toolbar, textvariable=self.search_var, width=16)
        self.search_entry.grid(row=0, column=3)
        self._tip(self.search_entry, "Filter rows by name, category, folder or reason (Ctrl+F, Esc clears)")
        self.category_filter = ttk.Combobox(toolbar, textvariable=self.category_filter_var, values=(ALL_CATEGORIES,),
                                            state="readonly", width=13)
        self.category_filter.grid(row=0, column=4, padx=(px(6), 0))
        self._tip(self.category_filter, "Show one category")
        self.view_filter = ttk.Combobox(toolbar, textvariable=self.view_filter_var, values=VIEWS, state="readonly", width=19)
        self.view_filter.grid(row=0, column=5, padx=(px(6), 0))
        self._tip(self.view_filter, "Show only rows that need a look, duplicates, large files…")
        select = ttk.Menubutton(toolbar, text="Select")
        select.grid(row=0, column=6, padx=(px(6), 0))
        self.select_menu = tk.Menu(select, tearoff=False)
        select["menu"] = self.select_menu
        self._fill_select_menu()
        export = ttk.Button(toolbar, text="Export", command=self.export_plan)
        export.grid(row=0, column=7, padx=(px(6), 0))
        self._tip(export, "Save the plan as a CSV spreadsheet (Ctrl+E)")

        table = ttk.Frame(plan, style="Card.TFrame")
        table.grid(row=1, column=0, sticky="nsew")
        table.columnconfigure(0, weight=1)
        table.rowconfigure(0, weight=1)
        columns = tuple(key for key, _, _ in PLAN_COLUMNS)
        self.tree = ttk.Treeview(table, columns=columns, show="headings", selectmode="extended", height=3)
        self.tree.grid(row=0, column=0, sticky="nsew")
        for key, title_text, width in PLAN_COLUMNS:
            self.tree.heading(key, text=title_text, anchor="e" if key in ("size", "confidence") else "w",
                              command=lambda column=key: self._sort_by(column))
            self.tree.column(key, width=px(width), minwidth=px(50), stretch=False,
                             anchor="e" if key in ("size", "confidence") else "w")
        self._refresh_headings()
        self.tree.bind("<<TreeviewSelect>>", lambda event: self._update_selection())
        self.tree.bind("<Double-1>", self._open_selected_destination)
        self.tree.bind("<Button-3>", self._plan_menu)
        self.tree.bind("<Delete>", lambda event: self.remove_selected_rows())
        self.tree.bind("<Return>", lambda event: self._open_selected_destination())
        yscroll = ttk.Scrollbar(table, orient="vertical", command=self.tree.yview)
        yscroll.grid(row=0, column=1, sticky="ns")
        xscroll = ttk.Scrollbar(table, orient="horizontal", command=self.tree.xview)
        xscroll.grid(row=1, column=0, sticky="ew")
        self.tree.configure(yscrollcommand=yscroll.set, xscrollcommand=xscroll.set)
        self.empty_label = EmptyState(
            table, self.paint, icon_name="folders", scale=self.scale,
            text="A fresh start is a click away.\nPreview a folder to see where everything belongs.")
        self.empty_label.place(relx=0.5, rely=0.55, anchor="center")

        self.details = ttk.Frame(plan, style="Card.TFrame")
        self.details.grid(row=2, column=0, sticky="ew", pady=(px(6), 0))
        self.details.columnconfigure(1, weight=1)
        self.detail_title = self._label(self.details, text="", font=(FONT, 9, "bold"), anchor="w")
        self.detail_title.grid(row=0, column=0, columnspan=2, sticky="w")
        self.detail_values: dict[str, tk.Label] = {}
        for index, key in enumerate(("Path", "Why"), start=1):
            self._label(self.details, text=key, fg="muted", font=(FONT, 8, "bold"), width=5, anchor="w").grid(
                row=index, column=0, sticky="nw")
            value = self._label(self.details, text="", fg="ink", anchor="w", justify="left",
                                font=(self.mono, 8) if key == "Path" else (FONT, 8))
            value.grid(row=index, column=1, sticky="ew")
            self.detail_values[key] = value
        self.details.bind("<Configure>", lambda event: [label.configure(wraplength=max(px(200), event.width - px(60)))
                                                        for label in self.detail_values.values()])
        self.details.grid_remove()  # shown by _toggle_details once a plan exists

        actions = ttk.Frame(plan, style="Card.TFrame")
        actions.grid(row=3, column=0, sticky="ew", pady=(px(8), 0))
        actions.columnconfigure(1, weight=1)
        details_toggle = ttk.Checkbutton(actions, text="Details", variable=self.details_var,
                                         command=self._toggle_details, style="Switch.TCheckbutton")
        details_toggle.grid(row=0, column=0, sticky="w")
        self._tip(details_toggle, "Show the full paths and reasoning for the selected row")
        summary = ttk.Label(actions, textvariable=self.summary_var, style="CardMuted.TLabel")
        summary.grid(row=0, column=1, sticky="w", padx=(px(10), 0))
        self._tip(summary, "Review first. Every move can be undone.")
        self.undo_button = ttk.Button(actions, text="Undo last batch", command=self.undo_last_batch)
        self.undo_button.grid(row=0, column=2, padx=(px(8), px(8)))
        self._tip(self.undo_button, "Put the most recent batch back where it came from (Ctrl+Z)")
        self.apply_button = ttk.Button(actions, text="Organize selected", style="Mint.TButton",
                                       command=self.apply_selected, state="disabled")
        self.apply_button.grid(row=0, column=3)
        self._tip(self.apply_button, "Move the selected rows to their new homes (Ctrl+Enter)")

    def _fill_select_menu(self) -> None:
        menu = self.select_menu
        menu.delete(0, tk.END)
        menu.configure(background=self.colors["card"], foreground=self.colors["ink"],
                       activebackground=self.colors["selected"], activeforeground=self.colors["selected_ink"])
        menu.add_command(label="All visible rows", accelerator="Ctrl+A", command=self._select_all)
        menu.add_command(label="None", command=lambda: self.tree.selection_remove(self.tree.selection()))
        menu.add_command(label="Invert selection", command=self._invert_selection)
        menu.add_separator()
        menu.add_command(label=f"High confidence only (≥ {HIGH_CONFIDENCE:.0%})", command=self._select_confident)
        menu.add_command(label="Same category as the selected row", command=self._select_same_category)

    def _toggle_filters(self) -> None:
        self.filters_open = not self.filters_open
        if self.filters_open:
            self.filters.grid()
        else:
            self.filters.grid_remove()
        self._update_filter_badge()

    def _active_filter_count(self) -> int:
        values = (self.extensions_var.get(), self.categories_var.get(), self.limit_var.get(),
                  self.min_age_var.get().strip().lstrip("0"))
        return sum(1 for value in values if value.strip())

    def _update_filter_badge(self) -> None:
        count = self._active_filter_count()
        arrow = "▾" if self.filters_open else "▸"
        self.filters_button.configure(text=f"Filters ({count}) {arrow}" if count else f"Filters {arrow}")

    def _reset_filters(self) -> None:
        for variable in (self.extensions_var, self.categories_var, self.limit_var):
            variable.set("")
        self.min_age_var.set("0")

    def _toggle_details(self) -> None:
        # The strip only earns its space once there is a plan to explain.
        if self.details_var.get() and self.moves_by_iid:
            self.details.grid()
            self._show_details()
        else:
            self.details.grid_remove()

    def _dismiss_welcome(self) -> None:
        self.welcome.grid_remove()
        self.ui_state.welcomed = True
        save_state(self.state_file, self.ui_state)

    def show_welcome(self) -> None:
        self.welcome.grid()
        self._show_page("plan")

    def _refresh_chips(self) -> None:
        for child in self.chips.winfo_children():
            child.destroy()
        self.input_widgets = [widget for widget in self.input_widgets if widget.winfo_exists()]
        if self.settings is None:
            return
        ttk.Label(self.chips, text="Quick picks", style="CardSmall.TLabel").pack(side="left", padx=(0, self.px(6)))
        picks: list[tuple[str, str]] = [("All inboxes", "")]
        seen = set()
        for folder in self.settings.inbox_folders:
            picks.append((folder.name or str(folder), str(folder)))
            seen.add(str(folder).casefold())
        for recent in self.ui_state.recent_folders:
            if recent.casefold() not in seen and len(picks) < 5:
                picks.append((f"↺ {Path(recent).name or recent}", recent))
                seen.add(recent.casefold())
        for title, folder in picks[:5]:
            chip = ttk.Button(self.chips, text=title, style="Small.TButton",
                              command=lambda value=folder: self._quick_pick(value))
            chip.pack(side="left", padx=(0, self.px(4)))
            self._tip(chip, folder or "Preview every inbox folder from your settings")
            self.input_widgets.append(chip)
            if self.busy:
                chip.configure(state="disabled")

    def _quick_pick(self, folder: str) -> None:
        if self.busy:
            return
        self._clear_picked()
        self.folder_var.set(folder)
        self.preview()

    def open_folder_request(self, folder: str) -> None:
        """Preview a folder handed over from Explorer or a second launch."""
        self._bring_to_front()
        if self.busy or not folder:
            return
        self._show_page("plan")
        self._clear_picked()
        self.folder_var.set(folder)
        self.preview()

    # ------------------------------------------------- files from Explorer
    def explorer_request(self, action: str, files: list[str]) -> None:
        """Explorer's *Sort now* or *Preview* on selected files (see explorer.py).

        Requests wait their turn while another task runs, so none is lost.
        """
        files = [item for item in files if item]
        if action not in explorer.ACTIONS or not files:
            return
        if action == "preview":
            self._bring_to_front()
        self.explorer_requests.append((action, files))
        if self.busy or (self.worker and self.worker.is_alive()):
            self.status_var.set(f"Explorer's request ({len(files)} item(s)) is next, once this finishes")
        self._serve_explorer_requests()

    def _serve_explorer_requests(self) -> None:
        if self.closing or not self.explorer_requests or self.busy or (self.worker and self.worker.is_alive()):
            return
        action, files = self.explorer_requests.pop(0)
        if action == "preview":
            self.preview_picked(files)
        else:
            self.sort_picked(files)

    def preview_picked(self, files: list[str]) -> None:
        """Show where just these files would go; Organize moves them as usual."""
        self._bring_to_front()
        self._show_page("plan")
        self.folder_var.set("")
        self.picked_files = [Path(item) for item in files]
        folders = {path.parent for path in self.picked_files}
        where = f" (from {next(iter(folders)).name or next(iter(folders))})" if len(folders) == 1 else ""
        count = len(self.picked_files)
        self.picked_label.configure(
            text=f"Just the {'file' if count == 1 else f'{count} items'} you picked in Explorer{where} "
                 f"— nothing else is in this plan.")
        self.picked_bar.grid()
        self.preview()

    def _clear_picked(self) -> None:
        if not self.picked_files:
            return
        self.picked_files = []
        self.picked_bar.grid_remove()

    def _folder_typed(self) -> None:
        if self.picked_files and self.folder_var.get().strip():
            self._clear_picked()  # a folder was typed or chosen: that's what to preview now

    def sort_picked(self, files: list[str]) -> None:
        """Explorer's *Sort now*: move the picked files straight away, as one undoable batch."""
        if not self._load_config_from_entry(show_errors=True) or self.settings is None:
            return
        settings = self.settings

        def progress(done: int, total: int, path: Path) -> None:
            self.queue.put(("progress", (done, total, f"Sorting {path.name}")))

        def work() -> explorer.SortOutcome:
            return explorer.sort_selection(settings, files, lock=self.fs_lock, on_progress=progress)

        self._start_task(f"Sorting {len(files)} item(s) from Explorer…", work, self._show_explorer_sort)

    def _show_explorer_sort(self, payload: object) -> None:
        outcome = payload if isinstance(payload, explorer.SortOutcome) else None
        if outcome is None:
            return
        title, message, folder = explorer.describe(outcome)
        # The person is looking at Explorer, not this window: always say what happened.
        threading.Thread(target=notifier.notify, args=(title, message), kwargs={"open_folder": folder},
                         name="notify", daemon=True).start()
        moved = outcome.moved
        self.status_var.set(f"{title} (from Explorer)")
        if outcome.ai_error and self.settings is not None:
            self.gemini_var.set(f"{ai_service(self.settings)[0]} fallback used: {outcome.ai_error}"[:90])
        if not moved:
            return
        self.toast.show(f"✓  {title} from Explorer.", [
            ("Undo", lambda: self.undo_batch(outcome.batch_id, confirm=False)),
            ("Open folder", lambda: winshell.open_path(moved[0].destination.parent))], duration_ms=12000)
        sources = {move.source for move in moved}
        if any(move.source in sources for move in self.preview_moves):
            # Some rows in the open plan were just moved: that plan is out of date.
            if any(path.resolve() in sources for path in self.picked_files):
                self._clear_picked()
            self._invalidate_preview()
            self.summary_var.set("Some of these files were just sorted from Explorer. Preview again for a fresh plan.")
        self._files_changed()

    def _bring_to_front(self) -> None:
        try:
            self.root.deiconify()
            if self.root.state() == "iconic":
                self.root.state("normal")
            self.root.lift()
            self.root.attributes("-topmost", True)
            if self.topmost_job:
                self.root.after_cancel(self.topmost_job)
            self.topmost_job = self.root.after(300, self._unpin)
            self.root.focus_force()
        except tk.TclError:
            pass

    def _unpin(self) -> None:
        self.topmost_job = None
        try:
            self.root.attributes("-topmost", False)
        except tk.TclError:
            pass

    # ----------------------------------------------------------- activity
    def _build_activity_page(self, page: ttk.Frame) -> None:
        page.rowconfigure(1, weight=1)
        self._page_header(page, "Your little wins, all in one place",
                          "Every batch is listed here — and any of them can be undone, not just the last. "
                          "Storage clean-ups are restored from the Recycle Bin.")
        card = self._card(page)
        card.grid(row=1, column=0, sticky="nsew", pady=(self.px(12), 0))
        card.columnconfigure(0, weight=1)
        card.rowconfigure(1, weight=1)
        toolbar = ttk.Frame(card, style="Card.TFrame")
        toolbar.grid(row=0, column=0, columnspan=2, sticky="ew", pady=(0, 10))
        toolbar.columnconfigure(2, weight=1)
        self._search_icon(toolbar).grid(row=0, column=0, padx=(0, 6))
        search = ttk.Entry(toolbar, textvariable=self.history_search_var, width=24)
        search.grid(row=0, column=1, sticky="w")
        self._tip(search, "Filter by category, date or status")
        for column, (title, command, tip) in enumerate((
                ("View files", self._view_batch, "See every file in the selected batch (or double-click)"),
                ("Undo batch", self._undo_selected_batch, "Put the selected batch's files back"),
                ("Export CSV", self.export_history, "Save every move as a spreadsheet"),
                ("Refresh", self.refresh_history, "Reload the history log")), start=3):
            button = ttk.Button(toolbar, text=title, command=command)
            button.grid(row=0, column=column, padx=(8, 0))
            self._tip(button, tip)
        columns = ("time", "ago", "count", "status", "categories")
        self.history = ttk.Treeview(card, columns=columns, show="headings", height=5, selectmode="browse")
        for column, title, width, stretch in (("time", "When", 190, False), ("ago", "", 90, False),
                                              ("count", "Files", 60, False), ("status", "Status", 150, False),
                                              ("categories", "Categories", 420, True)):
            self.history.heading(column, text=title, anchor="center" if column == "count" else "w")
            self.history.column(column, width=self.px(width), minwidth=self.px(50), stretch=stretch,
                                anchor="center" if column == "count" else "w")
        self.history.grid(row=1, column=0, sticky="nsew")
        scroll = ttk.Scrollbar(card, orient="vertical", command=self.history.yview)
        scroll.grid(row=1, column=1, sticky="ns")
        self.history.configure(yscrollcommand=scroll.set)
        self.history.bind("<Double-1>", lambda event: self._view_batch())
        self.history.bind("<Return>", lambda event: self._view_batch())
        self.history_empty = EmptyState(card, self.paint, icon_name="activity", scale=self.scale,
                                        text="Nothing organized yet.\nYour batches will show up here.")
        self.history_note = ttk.Label(card, text="", style="CardSmall.TLabel")
        self.history_note.grid(row=2, column=0, sticky="w", pady=(8, 0))

    # -------------------------------------------------------------- folders
    def _build_folders_page(self, page: ttk.Frame) -> None:
        px = self.px
        page.rowconfigure(2, weight=1)
        self._page_header(page, "One home, one name",
                          "Fold look-alike folders together and stack numbered copies so the newest keeps the name. "
                          "Every change can be undone.")
        stats = ttk.Frame(page)
        stats.grid(row=1, column=0, sticky="ew", pady=(px(10), px(2)))
        self.folder_stat_vars: dict[str, tk.StringVar] = {}
        for index, (key, title, tint, icon_name, tip) in enumerate((
                ("groups", "Look-alike groups", "stat1", "groups", "Sets of folders whose names mean the same thing"),
                ("stacks", "Copy pile-ups", "stat3", "fold",
                 "Files saved again and again as (1), (2)…: the newest keeps the name, the rest go to Older versions"),
                ("files", "Files to move", "stat2", "move", "Files that move when everything here is tidied"))):
            stats.columnconfigure(index, weight=1, uniform="fstat")
            variable = tk.StringVar(value="0")
            self.folder_stat_vars[key] = variable
            self._tile(stats, title, variable, icon_name, tint, tip).grid(
                row=0, column=index, sticky="ew", padx=(0 if index == 0 else px(4), 0))

        card = self._card(page, padding=px(12))
        card.grid(row=2, column=0, sticky="nsew")
        card.columnconfigure(0, weight=1)
        card.rowconfigure(1, weight=1)
        toolbar = ttk.Frame(card, style="Card.TFrame")
        toolbar.grid(row=0, column=0, columnspan=2, sticky="ew", pady=(0, px(8)))
        toolbar.columnconfigure(0, weight=1)
        ttk.Label(toolbar, text="Folders and copies", style="Section.TLabel").grid(row=0, column=0, sticky="w")
        for column, (title, command, style, tip) in enumerate((
                ("Scan again", self.refresh_folders, "TButton", "Look for look-alike folders and copy pile-ups again"),
                ("Keep this name", self._keep_selected_folder, "TButton",
                 "Make the selected folder the one the others fold into"),
                ("Tidy selected", self._tidy_selected, "TButton", "Merge or stack only what you selected"),
                ("Tidy all", lambda: self.merge_folder_groups(list(self.folder_groups), list(self.copy_stacks)),
                 "Primary.TButton", "Fold every group into the folder marked keep and stack every pile-up")),
                start=1):
            button = ttk.Button(toolbar, text=title, style=style, command=command)
            button.grid(row=0, column=column, padx=(px(8), 0))
            self._tip(button, tip)
            self.input_widgets.append(button)

        self.folder_tree = ttk.Treeview(card, columns=("files", "action", "where"), show="tree headings",
                                        selectmode="extended", height=4)
        self.folder_tree.heading("#0", text="Folder", anchor="w")
        self.folder_tree.column("#0", width=px(280), minwidth=px(120), stretch=False)
        for column, title, width, stretch in (("files", "Items", 70, False), ("action", "What happens", 330, False),
                                              ("where", "Inside", 260, True)):
            self.folder_tree.heading(column, text=title, anchor="center" if column == "files" else "w")
            self.folder_tree.column(column, width=px(width), minwidth=px(50), stretch=stretch,
                                    anchor="center" if column == "files" else "w")
        self.folder_tree.grid(row=1, column=0, sticky="nsew")
        scroll = ttk.Scrollbar(card, orient="vertical", command=self.folder_tree.yview)
        scroll.grid(row=1, column=1, sticky="ns")
        self.folder_tree.configure(yscrollcommand=scroll.set)
        self.folder_tree.bind("<Double-1>", lambda event: self._open_selected_folder())
        self.folder_tree.bind("<Return>", lambda event: self._open_selected_folder())
        self.folder_tree.bind("<Button-3>", self._folder_menu)
        self.folder_empty = EmptyState(card, self.paint, icon_name="folders", scale=self.scale,
                                       text="Nothing to tidy\nEvery topic has one folder and every file one name.")
        self.folder_note = self._label(card, text="", font=(FONT, 9), fg="muted", anchor="w", justify="left")
        self.folder_note.grid(row=2, column=0, columnspan=2, sticky="ew", pady=(px(8), 0))
        card.bind("<Configure>", lambda event: self.folder_note.configure(wraplength=max(px(200), event.width - px(30))))

    # ----------------------------------------------------------- insights
    def _build_insights_page(self, page: ttk.Frame) -> None:
        page.rowconfigure(1, weight=1)
        self._page_header(page, "How tidy are things?", "All-time numbers from your sorting history.")
        scroller = ScrollableFrame(page, self.paint, style="TFrame", surface="bg")
        scroller.grid(row=1, column=0, sticky="nsew", pady=(self.px(10), 0))
        body = scroller.body
        body.columnconfigure(0, weight=1, uniform="half")
        body.columnconfigure(1, weight=1, uniform="half")
        stats = ttk.Frame(body)
        stats.grid(row=0, column=0, columnspan=2, sticky="ew", pady=(0, self.px(6)))
        self.insight_vars: dict[str, tk.StringVar] = {}
        for index, (key, title, tint, icon_name) in enumerate((
                ("kept", "Files organized", "stat1", "kept"), ("batches", "Batches", "stat2", "batches"),
                ("undone", "Put back by undo", "stat3", "undo"), ("top", "Favourite category", "stat4", "star"))):
            stats.columnconfigure(index, weight=1, uniform="istat")
            variable = tk.StringVar(value="0")
            self.insight_vars[key] = variable
            self._tile(stats, title, variable, icon_name, tint).grid(
                row=0, column=index, sticky="ew", padx=(0 if index == 0 else self.px(4), 0))
        self.insight_since = ttk.Label(body, text="", style="Muted.TLabel", font=(FONT, 9))
        self.insight_since.grid(row=1, column=0, columnspan=2, sticky="w", pady=(0, 8))

        def chart_card(row: int, column: int, title: str, subtitle: str, height: int) -> tk.Canvas:
            card = self._card(body)
            card.grid(row=row, column=column, sticky="nsew", padx=(0 if column == 0 else 3, 3 if column == 0 else 0),
                      pady=(0, self.px(4)))
            card.columnconfigure(0, weight=1)
            ttk.Label(card, text=title, style="Section.TLabel").grid(row=0, column=0, sticky="w")
            ttk.Label(card, text=subtitle, style="CardSmall.TLabel").grid(row=1, column=0, sticky="w", pady=(0, 8))
            canvas = self.paint(tk.Canvas(card, height=self.px(height), highlightthickness=0), background="card")
            canvas.grid(row=2, column=0, sticky="ew")
            return canvas

        self.category_chart = chart_card(2, 0, "Where things went", "Top categories, all time", 200)
        self.month_chart = chart_card(2, 1, "Last six months", "Files organized per month", 200)
        self.classifier_chart = chart_card(3, 0, "How files were recognized", "Rules, AI or file type", 110)
        folders = self._card(body)
        folders.grid(row=3, column=1, sticky="nsew", padx=(3, 0), pady=(0, self.px(4)))
        folders.columnconfigure(0, weight=1)
        ttk.Label(folders, text="Busiest folders", style="Section.TLabel").grid(row=0, column=0, sticky="w")
        ttk.Label(folders, text="Click one to open it", style="CardSmall.TLabel").grid(row=1, column=0, sticky="w", pady=(0, 8))
        self.folder_list = ttk.Frame(folders, style="Card.TFrame")
        self.folder_list.grid(row=2, column=0, sticky="ew")
        for canvas in (self.category_chart, self.month_chart, self.classifier_chart):
            canvas.bind("<Configure>", lambda event: self._schedule_chart_redraw())
        self.chart_job: str | None = None
        self.latest_insights = None

    # ---------------------------------------------------------------- rules
    def _build_rules_page(self, page: ttk.Frame) -> None:
        page.rowconfigure(1, weight=1)
        self._page_header(page, "Teach it your kind of tidy",
                          "Rules run first and the highest priority wins. Everything else is sorted by type.")
        card = self._card(page)
        card.grid(row=1, column=0, sticky="nsew", pady=(self.px(12), self.px(2)))
        card.columnconfigure(0, weight=1)
        card.rowconfigure(1, weight=1)
        toolbar = ttk.Frame(card, style="Card.TFrame")
        toolbar.grid(row=0, column=0, columnspan=2, sticky="ew", pady=(0, 10))
        toolbar.columnconfigure(0, weight=1)
        ttk.Label(toolbar, text="Your rules", style="Section.TLabel").grid(row=0, column=0, sticky="w")
        ttk.Button(toolbar, text="+ New rule", style="Primary.TButton", command=self.add_rule).grid(row=0, column=1, padx=(8, 0))
        ttk.Button(toolbar, text="Edit", command=self.edit_rule).grid(row=0, column=2, padx=(8, 0))
        ttk.Button(toolbar, text="Delete", command=self.delete_rule).grid(row=0, column=3, padx=(8, 0))
        columns = ("priority", "name", "destination", "keywords", "types")
        self.rules_tree = ttk.Treeview(card, columns=columns, show="headings", height=4, selectmode="browse")
        for column, title, width, stretch in (("priority", "Priority", 70, False), ("name", "Name", 150, False),
                                              ("destination", "Destination", 260, False),
                                              ("keywords", "Keywords", 280, True), ("types", "Only types", 140, False)):
            self.rules_tree.heading(column, text=title, anchor="w")
            self.rules_tree.column(column, width=self.px(width), minwidth=self.px(50), stretch=stretch)
        self.rules_tree.grid(row=1, column=0, sticky="nsew")
        scroll = ttk.Scrollbar(card, orient="vertical", command=self.rules_tree.yview)
        scroll.grid(row=1, column=1, sticky="ns")
        self.rules_tree.configure(yscrollcommand=scroll.set)
        self.rules_tree.bind("<Double-1>", lambda event: self.edit_rule())
        self.rules_tree.bind("<Delete>", lambda event: self.delete_rule())

        lower = ttk.Frame(page)
        lower.grid(row=2, column=0, sticky="nsew")
        lower.columnconfigure(0, weight=1, uniform="lower")
        lower.columnconfigure(1, weight=1, uniform="lower")
        tester = self._card(lower)
        tester.grid(row=0, column=0, sticky="nsew", padx=(0, 3))
        tester.columnconfigure(0, weight=1)
        top = ttk.Frame(tester, style="Card.TFrame")
        top.grid(row=0, column=0, sticky="ew")
        top.columnconfigure(0, weight=1)
        ttk.Label(top, text="Try a file", style="Section.TLabel").grid(row=0, column=0, sticky="w")
        self.try_button = ttk.Button(top, text="Choose a file…", command=self.explain_file)
        self.try_button.grid(row=0, column=1)
        self.try_result = self._label(tester, justify="left", anchor="w", fg="muted", font=(FONT, 9),
                                      wraplength=self.px(420),
                                      text="See exactly where a file would go and why — nothing is moved.")
        self.try_result.grid(row=1, column=0, sticky="ew", pady=(8, 0))
        tester.bind("<Configure>", lambda event: self.try_result.configure(
            wraplength=max(self.px(200), event.width - self.px(30))))
        self.try_folder_button = ttk.Button(tester, text="Preview its folder", command=self._preview_explained_folder)
        self.try_folder_button.grid(row=2, column=0, sticky="w", pady=(8, 0))
        self.try_folder_button.grid_remove()

        roots = self._card(lower)
        roots.grid(row=0, column=1, sticky="nsew", padx=(3, 0))
        roots.columnconfigure(0, weight=1)
        ttk.Label(roots, text="Where your files feel at home", style="Section.TLabel").grid(row=0, column=0, sticky="w")
        ttk.Label(roots, text="Roots you can use in rules · double-click to open", style="CardSmall.TLabel").grid(
            row=1, column=0, sticky="w", pady=(0, 6))
        self.roots_tree = ttk.Treeview(roots, columns=("root", "path", "state"), show="headings", height=5)
        for column, title, width, stretch in (("root", "Root", 90, False), ("path", "Folder", 260, True),
                                              ("state", "", 80, False)):
            self.roots_tree.heading(column, text=title, anchor="w")
            self.roots_tree.column(column, width=self.px(width), minwidth=self.px(50), stretch=stretch)
        self.roots_tree.grid(row=2, column=0, sticky="nsew")
        self.roots_tree.bind("<Double-1>", self._open_root)

    # ------------------------------------------------------------- settings
    def _build_settings_page(self, page: ttk.Frame) -> None:
        page.rowconfigure(1, weight=1)
        self._page_header(page, "Make it your kind of tidy",
                          "Changes to sorting are saved to your settings file. App preferences apply right away.")
        wrap = self._card(page, padding=(self.px(4), self.px(6)))
        wrap.grid(row=1, column=0, sticky="nsew", pady=(self.px(12), 0))
        wrap.columnconfigure(0, weight=1)
        wrap.rowconfigure(0, weight=1)
        scroller = ScrollableFrame(wrap, self.paint)
        scroller.grid(row=0, column=0, sticky="nsew")
        self.settings_scroller = scroller
        body = scroller.body
        body.configure(padding=(self.px(14), self.px(8)))
        body.columnconfigure(1, weight=1)
        self.s_vars: dict[str, tk.Variable] = {
            "library": tk.StringVar(), "duplicate": tk.StringVar(), "confidence": tk.IntVar(value=0),
            "review": tk.StringVar(), "recursive": tk.BooleanVar(), "hidden": tk.BooleanVar(),
            "cleanup": tk.BooleanVar(), "min_age": tk.StringVar(), "interval": tk.StringVar(),
            "ignored_ext": tk.StringVar(), "patterns": tk.StringVar(), "notify": tk.BooleanVar(),
            "notify_max": tk.StringVar(), "gemini": tk.BooleanVar(), "model": tk.StringVar(),
            "ai": tk.StringVar(), "claude_model": tk.StringVar(),
            "g_images": tk.BooleanVar(), "g_pdf": tk.BooleanVar(), "g_text": tk.BooleanVar(),
            "g_subfolder": tk.BooleanVar(), "g_reuse": tk.BooleanVar(), "versions": tk.BooleanVar(),
            "g_titles": tk.BooleanVar(),
            "st_alerts": tk.BooleanVar(), "st_low": tk.StringVar(), "st_weekly": tk.BooleanVar(),
            "st_auto": tk.BooleanVar(), "st_photos": tk.BooleanVar(), "st_folders": tk.BooleanVar(),
            "st_mindup": tk.StringVar(), "st_cloud_folder": tk.StringVar(), "st_cloud_mb": tk.StringVar(),
            "st_cloud_days": tk.StringVar(),
            "sch_on": tk.BooleanVar(), "sch_times": tk.StringVar(), "sch_catch": tk.BooleanVar(),
            **{f"sch_day{index}": tk.BooleanVar() for index in range(len(DAY_NAMES))},
        }
        self.exclude_items: list[str] = []
        row = 0

        def section(title: str, subtitle: str = "") -> None:
            nonlocal row
            if row:
                ttk.Separator(body).grid(row=row, column=0, columnspan=3, sticky="ew", pady=14)
                row += 1
            ttk.Label(body, text=title, style="Section.TLabel").grid(row=row, column=0, columnspan=3, sticky="w")
            row += 1
            if subtitle:
                ttk.Label(body, text=subtitle, style="CardSmall.TLabel").grid(row=row, column=0, columnspan=3, sticky="w",
                                                                              pady=(0, 6))
                row += 1

        def labelled(label: str, widget: tk.Misc, hint: str = "", *, extra: tk.Misc | None = None) -> None:
            nonlocal row
            ttk.Label(body, text=label, style="Card.TLabel").grid(row=row, column=0, sticky="w", padx=(0, 14), pady=4)
            widget.grid(row=row, column=1, sticky="ew" if not isinstance(widget, ttk.Checkbutton) else "w", pady=4)
            if extra is not None:
                extra.grid(row=row, column=2, sticky="w", padx=(8, 0))
            if hint:
                self._tip(widget, hint)
            row += 1

        def check(label: str, key: str, hint: str = "") -> None:
            nonlocal row
            box = ttk.Checkbutton(body, text=label, variable=self.s_vars[key], style="Switch.TCheckbutton")
            box.grid(row=row, column=0, columnspan=3, sticky="w", pady=2)
            if hint:
                self._tip(box, hint)
            row += 1

        section("Inbox folders", "Where new files land. Previews, auto-tidy and the schedule look here.")
        inbox_frame = ttk.Frame(body, style="Card.TFrame")
        inbox_frame.grid(row=row, column=0, columnspan=3, sticky="ew")
        inbox_frame.columnconfigure(0, weight=1)
        self.inbox_list = self.paint(tk.Listbox(inbox_frame, height=4, activestyle="none", borderwidth=0,
                                                highlightthickness=1, font=(FONT, 10)),
                                     background="field", foreground="ink", selectbackground="selected",
                                     selectforeground="selected_ink", highlightbackground="border",
                                     highlightcolor="accent")
        self.inbox_list.grid(row=0, column=0, rowspan=2, sticky="ew")
        ttk.Button(inbox_frame, text="Add folder…", command=self._add_inbox).grid(row=0, column=1, sticky="ew", padx=(8, 0))
        ttk.Button(inbox_frame, text="Remove", command=self._remove_inbox).grid(row=1, column=1, sticky="new", padx=(8, 0), pady=(6, 0))
        row += 1

        section("Scheduled tidy", "Sort your inbox folders at set times, so files stay put while you're using them.")
        check("Tidy my inbox folders on a schedule", "sch_on",
              "Files already in them are sorted too. Every batch shows up in Activity and can be undone.")
        days_row = ttk.Frame(body, style="Card.TFrame")
        for index, name in enumerate(DAY_NAMES):
            ttk.Checkbutton(days_row, text=name.title(), variable=self.s_vars[f"sch_day{index}"]).pack(
                side="left", padx=(0, self.px(10)))
        labelled("Days", days_row)
        times_row = ttk.Frame(body, style="Card.TFrame")
        ttk.Entry(times_row, textvariable=self.s_vars["sch_times"], width=24).pack(side="left")
        ttk.Label(times_row, text="For example 18:00, or 9 am, 6:30 pm", style="CardSmall.TLabel").pack(
            side="left", padx=(self.px(10), 0))
        labelled("Times", times_row)
        check("If the PC is off or asleep at that time, tidy when it's next on", "sch_catch",
              "Just once, however many times were missed")
        status_row = ttk.Frame(body, style="Card.TFrame")
        status_row.grid(row=row, column=0, columnspan=3, sticky="ew", pady=(self.px(6), 0))
        status_row.columnconfigure(0, weight=1)
        ttk.Label(status_row, textvariable=self.schedule_status_var, style="CardSmall.TLabel", justify="left").grid(
            row=0, column=0, sticky="w")
        tidy_now = ttk.Button(status_row, text="Tidy now", style="Small.TButton", command=self._tidy_now)
        tidy_now.grid(row=0, column=1, sticky="e", padx=(self.px(8), 0))
        self._tip(tidy_now, "Sort your inbox folders once, right now")
        self.input_widgets.append(tidy_now)
        row += 1

        section("Sorting")
        library = ttk.Entry(body, textvariable=self.s_vars["library"])
        library_browse = ttk.Button(body, text="Browse…", command=self._choose_library)
        labelled("Library folder", library, "The {Library} root: archives, installers and anything without a better home",
                 extra=library_browse)
        duplicate = ttk.Combobox(body, textvariable=self.s_vars["duplicate"], values=tuple(DUPLICATE_CHOICES.values()),
                                 state="readonly")
        labelled("When a file is a duplicate", duplicate, "What to do when an identical file already sits in the destination")
        check("Keep the newest version under its name; older ones go to an Older versions folder", "versions",
              "When a document with the same name but different content arrives (a re-download), it takes the name "
              "and the older one moves into Older versions. Off: the new one gets a number, like Report (1).docx. "
              "Photos, music and videos always get a number.")
        confidence_row = ttk.Frame(body, style="Card.TFrame")
        confidence_row.columnconfigure(0, weight=1)
        scale = ttk.Scale(confidence_row, from_=0, to=100, orient="horizontal",
                          command=lambda value: self.s_vars["confidence"].set(int(float(value))))
        scale.grid(row=0, column=0, sticky="ew")
        self.confidence_scale = scale
        self.confidence_label = ttk.Label(confidence_row, text="0%", style="Card.TLabel", width=5)
        self.confidence_label.grid(row=0, column=1, padx=(8, 0))
        self.s_vars["confidence"].trace_add("write", lambda *args: self.confidence_label.configure(
            text=f"{self.s_vars['confidence'].get()}%"))
        labelled("Send to Review below", confidence_row,
                 "Files the sorter is less sure about than this go to the Review folder instead")
        labelled("Review folder", ttk.Entry(body, textvariable=self.s_vars["review"]),
                 "Destination template for low-confidence files, e.g. {Library}\\Review\\{category}")
        check("Look inside subfolders by default", "recursive")
        check("Include hidden files (names starting with a dot)", "hidden")
        check("Remove empty folders left behind after organizing subfolders", "cleanup",
              "Only folders inside the folder you scanned, and only when they are completely empty")

        section("Timing", "Used by auto-tidy so half-downloaded files are left alone.")
        labelled("Wait before sorting new files (seconds)", ttk.Entry(body, textvariable=self.s_vars["min_age"], width=8))
        labelled("Auto-tidy checks every (seconds)", ttk.Entry(body, textvariable=self.s_vars["interval"], width=8))

        section("Leave these alone", "Comma separated. Shortcuts and partial downloads are good candidates.")
        labelled("File types to ignore", ttk.Entry(body, textvariable=self.s_vars["ignored_ext"]), "e.g. .lnk, .tmp, .part")
        labelled("Name patterns to ignore", ttk.Entry(body, textvariable=self.s_vars["patterns"]), "Wildcards work: *.bak, ~*")

        section("Notifications")
        check("Show a Windows notification after files are moved", "notify")
        labelled("Files listed per notification", ttk.Entry(body, textvariable=self.s_vars["notify_max"], width=8))

        section("AI help", "Optional: Gemini or Claude can look inside files to recognize them.")
        self.gemini_key_label = ttk.Label(body, text="", style="CardSmall.TLabel")
        self.gemini_key_label.grid(row=row, column=0, columnspan=3, sticky="w", pady=(0, 4))
        row += 1
        check("Use AI to classify files", "gemini")
        ai_choice = ttk.Combobox(body, textvariable=self.s_vars["ai"], values=tuple(AI_CHOICES.values()),
                                 state="readonly")
        labelled("AI service", ai_choice, "Which AI looks inside files. Each needs its own API key, kept in an "
                                          "environment variable and never in the settings file.")
        self.s_vars["ai"].trace_add("write", lambda *args: self._show_ai_key_state())
        labelled("Gemini model", ttk.Entry(body, textvariable=self.s_vars["model"]))
        labelled("Claude model", ttk.Entry(body, textvariable=self.s_vars["claude_model"]),
                 "claude-opus-5-5 is the most careful. claude-haiku-5-5 costs far less per file.")
        check("Send images to the AI", "g_images")
        check("Send PDF files to the AI", "g_pdf")
        check("Send extracted document text to the AI", "g_text")
        check("Let the AI name a content subfolder (e.g. Screenshots\\2026\\Terminal)", "g_subfolder")
        check("Reuse a look-alike folder instead of making a near-twin (Action Plan / Action Plans)", "g_reuse",
              "Before creating a folder, look for one whose name means the same thing and file it there")
        check("Describe files with meaningless names (Screenshot 2026-11-04 191104 - API usage quotas.png)",
              "g_titles", "Screenshots, IMG_1234, download.jpg and similar get a short description of what they "
                          "show, so you can find them by what's in them. Undo restores the original name.")

        section("Storage", "The Storage page and its checks in the background.")
        check("Tell me when a drive is running low on space", "st_alerts",
              "A Windows notification, at most once a day (every few hours when it's nearly full)")
        labelled("Low means less than (% free)", ttk.Entry(body, textvariable=self.s_vars["st_low"], width=8),
                 "Between 5 GB and 25 GB whatever the percentage, so big disks don't warn too early")
        check("Look for junk once a week and tell me when there's a lot", "st_weekly",
              "Temporary files, caches and the Recycle Bin. Nothing is cleared without you.")
        check("Clear temporary files and crash reports by myself once a week", "st_auto",
              "Only files at least 3 days old that no app is using. Each clean-up is in the Activity history.")
        check("Find photos that look the same (resized, re-saved, bursts)", "st_photos")
        check("Find whole folders that are copies of other folders", "st_folders")
        labelled("Smallest file to compare for duplicates (KB)",
                 ttk.Entry(body, textvariable=self.s_vars["st_mindup"], width=8))
        ttk.Label(body, text="Never offer files from these folders for clearing or moving",
                  style="Card.TLabel").grid(row=row, column=0, columnspan=3, sticky="w", pady=(8, 2))
        row += 1
        exclude_frame = ttk.Frame(body, style="Card.TFrame")
        exclude_frame.grid(row=row, column=0, columnspan=3, sticky="ew")
        exclude_frame.columnconfigure(0, weight=1)
        self.exclude_list = self.paint(tk.Listbox(exclude_frame, height=3, activestyle="none", borderwidth=0,
                                                  highlightthickness=1, font=(FONT, 10)),
                                       background="field", foreground="ink", selectbackground="selected",
                                       selectforeground="selected_ink", highlightbackground="border",
                                       highlightcolor="accent")
        self.exclude_list.grid(row=0, column=0, rowspan=2, sticky="ew")
        ttk.Button(exclude_frame, text="Add folder…", command=self._add_exclude).grid(row=0, column=1, sticky="ew",
                                                                                     padx=(8, 0))
        ttk.Button(exclude_frame, text="Remove", command=self._remove_exclude).grid(row=1, column=1, sticky="new",
                                                                                    padx=(8, 0), pady=(6, 0))
        row += 1
        cloud_row = ttk.Frame(body, style="Card.TFrame")
        self.cloud_settings_label = ttk.Label(cloud_row, text="", style="CardSmall.TLabel")
        self.cloud_settings_label.pack(side="left")
        ttk.Button(cloud_row, text="Google Drive…", style="Small.TButton",
                   command=lambda: self.show_storage_tab("cloud")).pack(side="left", padx=(10, 0))
        labelled("Google Drive", cloud_row)
        labelled("Folder in Google Drive", ttk.Entry(body, textvariable=self.s_vars["st_cloud_folder"]),
                 "Files you move go into this folder in My Drive, in the same folders they were in here")
        labelled("Suggest moving files bigger than (MB)",
                 ttk.Entry(body, textvariable=self.s_vars["st_cloud_mb"], width=8))
        labelled("…that haven't changed for (days)",
                 ttk.Entry(body, textvariable=self.s_vars["st_cloud_days"], width=8))

        section("App", "These apply immediately.")
        theme_row = ttk.Frame(body, style="Card.TFrame")
        for value, label in (("light", "Light"), ("dark", "Dark")):
            ttk.Radiobutton(theme_row, text=label, value=value, variable=self.theme_var,
                            command=lambda: self.set_theme(self.theme_var.get())).pack(side="left", padx=(0, 12))
        labelled("Theme", theme_row)
        auto = ttk.Checkbutton(body, text="Auto-tidy: sort new files in my inbox folders automatically",
                               variable=self.auto_tidy_var, style="Switch.TCheckbutton",
                               command=lambda: self._set_auto_tidy(bool(self.auto_tidy_var.get())))
        auto.grid(row=row, column=0, columnspan=3, sticky="w", pady=2)
        row += 1
        startup = ttk.Checkbutton(body, text="Open Smart File Organizer when I sign in to Windows (minimized)",
                                  variable=self.startup_var, command=self._toggle_startup, style="Switch.TCheckbutton")
        startup.grid(row=row, column=0, columnspan=3, sticky="w", pady=2)
        self._tip(startup, "Pairs well with auto-tidy so new downloads are sorted all day")
        row += 1
        menu_box = ttk.Checkbutton(body, text="Show Smart File Organizer when I right-click files and folders in "
                                              "Explorer", variable=self.explorer_var,
                                   command=self._toggle_explorer_menu, style="Switch.TCheckbutton")
        menu_box.grid(row=row, column=0, columnspan=3, sticky="w", pady=2)
        self._tip(menu_box, "Pick some files, right-click, then Smart File Organizer › Sort now or Preview. "
                            "On Windows 11 it's under Show more options (or Shift+right-click).")
        row += 1
        tray_box = ttk.Checkbutton(body, text="Keep running in the notification area when I close the window",
                                   variable=self.tray_var, command=self._toggle_close_to_tray,
                                   style="Switch.TCheckbutton")
        tray_box.grid(row=row, column=0, columnspan=3, sticky="w", pady=2)
        self._tip(tray_box, "Auto-tidy keeps sorting with the window closed. Click the tray icon to open the app; "
                            "right-click it to pause auto-tidy, find a file or quit.")
        row += 1
        motion = ttk.Checkbutton(body, text="Animations and effects", variable=self.animations_var,
                                 command=self._toggle_animations, style="Switch.TCheckbutton")
        motion.grid(row=row, column=0, columnspan=3, sticky="w", pady=2)
        self._tip(motion, "Sliding pages, counting numbers and the drifting sidebar. "
                          "Also off when Windows animation effects are off.")
        row += 1

        section("Settings file", "Advanced: switch to a different settings file or edit it by hand.")
        config_row = ttk.Frame(body, style="Card.TFrame")
        config_row.grid(row=row, column=0, columnspan=3, sticky="ew")
        config_row.columnconfigure(0, weight=1)
        entry = ttk.Entry(config_row, textvariable=self.config_var)
        entry.grid(row=0, column=0, sticky="ew")
        browse = ttk.Button(config_row, text="Browse…", command=self._choose_config)
        browse.grid(row=0, column=1, padx=(8, 0))
        reload = ttk.Button(config_row, text="Reload", command=self._reload_config)
        reload.grid(row=0, column=2, padx=(8, 0))
        ttk.Button(config_row, text="Open in editor", command=self._open_config).grid(row=0, column=3, padx=(8, 0))
        self.input_widgets.extend((entry, browse, reload))
        row += 1

        bar = ttk.Frame(page)
        bar.grid(row=2, column=0, sticky="ew", pady=(10, 0))
        bar.columnconfigure(0, weight=1)
        self.settings_dirty_label = ttk.Label(bar, text="", style="Muted.TLabel")
        self.settings_dirty_label.grid(row=0, column=0, sticky="w")
        self.revert_button = ttk.Button(bar, text="Revert", style="Bg.TButton", command=self._load_settings_form,
                                        state="disabled")
        self.revert_button.grid(row=0, column=1, padx=(8, 8))
        self.save_button = ttk.Button(bar, text="Save changes", style="Bg.Primary.TButton", command=self.save_settings,
                                      state="disabled")
        self.save_button.grid(row=0, column=2)
        for variable in self.s_vars.values():
            variable.trace_add("write", lambda *args: self._mark_settings_dirty())

    # ---------------------------------------------------------------- about
    def _build_about_page(self, page: ttk.Frame) -> None:
        page.rowconfigure(2, weight=1)
        self._page_header(page, "About Smart File Organizer", f"Version {__version__} · safe, explainable file sorting for Windows")
        paths = self._card(page)
        paths.grid(row=1, column=0, sticky="ew", pady=(self.px(12), self.px(2)))
        paths.columnconfigure(1, weight=1)
        ttk.Label(paths, text="Where things are kept", style="Section.TLabel").grid(row=0, column=0, columnspan=3, sticky="w", pady=(0, 8))
        self.about_paths: dict[str, ttk.Label] = {}
        for index, key in enumerate(("Settings file", "History log", "App data folder", "App log"), start=1):
            ttk.Label(paths, text=key, style="CardMuted.TLabel").grid(row=index, column=0, sticky="w", padx=(0, 16), pady=3)
            value = ttk.Label(paths, text="", style="Card.TLabel", font=(self.mono, 8))
            value.grid(row=index, column=1, sticky="w", pady=3)
            self.about_paths[key] = value
            ttk.Button(paths, text="Open", style="Small.TButton",
                       command=lambda name=key: self._open_about_path(name)).grid(row=index, column=2, sticky="e")
        health = self._card(page)
        health.grid(row=2, column=0, sticky="nsew")
        health.columnconfigure(0, weight=1)
        top = ttk.Frame(health, style="Card.TFrame")
        top.grid(row=0, column=0, sticky="ew")
        top.columnconfigure(0, weight=1)
        ttk.Label(top, text="Health check", style="Section.TLabel").grid(row=0, column=0, sticky="w")
        ttk.Button(top, text="Keyboard shortcuts", command=self.show_shortcuts).grid(row=0, column=1, padx=(8, 0))
        ttk.Button(top, text="Show welcome tips", command=self.show_welcome).grid(row=0, column=2, padx=(8, 0))
        ttk.Button(top, text="Run again", command=self._refresh_about).grid(row=0, column=3, padx=(8, 0))
        health.rowconfigure(1, weight=1)
        # The list outgrows the card on smaller screens: let it scroll rather than cut the last lines off.
        health_scroll = ScrollableFrame(health, self.paint)
        health_scroll.grid(row=1, column=0, sticky="nsew", pady=(10, 0))
        self.health_frame = health_scroll.body
        ttk.Label(page, text="MIT licensed · Files never leave your PC unless you switch AI help on or move them "
                             "to Google Drive.",
                  style="Hint.TLabel").grid(row=3, column=0, sticky="w", pady=(self.px(4), 0))

    # ------------------------------------------------------------ navigation
    def _show_page(self, page: str) -> None:
        if page not in self.pages:
            return
        target = self.pages[page]
        changed = page != self.current_page or not target.winfo_ismapped()
        first = not any(frame.winfo_manager() for frame in self.pages.values())
        self.current_page = page
        for key, frame in self.pages.items():
            if key != page and frame.winfo_manager():
                frame.place_forget()
        target.place(x=0, y=0, relwidth=1, relheight=1)
        target.tkraise()
        if changed and not first:
            shift = self.px(28)
            self.motion.tween("page", 340, lambda t: target.place_configure(x=int(round(shift * (1 - t)))),
                              ease=ease_out_quint)
        self.sidebar.set_active(page, animate=not first)
        if page == "insights" and self.insights_dirty:
            self.refresh_insights()
        elif page == "about":
            self._refresh_about()
        elif page == "activity":
            self.history.focus_set()
        elif page == "folders" and not self.busy:
            self.refresh_folders()
        elif page == "storage":
            self._storage_shown()

    def _bind_shortcuts(self) -> None:
        root = self.root

        def guarded(action: Callable[[], object]) -> Callable[[tk.Event], str]:
            def handler(event: tk.Event) -> str:
                action()
                return "break"
            return handler

        root.bind("<F5>", guarded(lambda: self.start_storage_scan() if self.current_page == "storage"
                                  else (self.preview() if not self.busy else None)))
        root.bind("<Control-p>", guarded(lambda: self.preview() if not self.busy else None))
        root.bind("<Control-Return>", guarded(self.apply_selected))
        root.bind("<Control-z>", guarded(lambda: self.undo_last_batch() if not self._typing() else None))
        root.bind("<Control-f>", guarded(self._focus_search))
        root.bind("<Control-a>", lambda event: self._select_all() if self.root.focus_get() == self.tree else None)
        root.bind("<Control-e>", guarded(self.export_plan))
        root.bind("<Control-o>", guarded(self._choose_folder))
        root.bind("<Control-t>", guarded(self.toggle_theme))
        root.bind("<F1>", guarded(self.show_shortcuts))
        root.bind("<Control-k>", guarded(self.open_find))
        root.bind("<Control-K>", guarded(self.open_find))
        root.bind("<Escape>", lambda event: self._escape())
        for index, (key, _, _) in enumerate(PAGES, start=1):
            root.bind(f"<Control-Key-{index}>", guarded(lambda page=key: self._show_page(page)))

    def _typing(self) -> bool:
        return isinstance(self.root.focus_get(), (tk.Entry, ttk.Entry, tk.Text))

    def _focus_search(self) -> None:
        self._show_page("plan")
        self.search_entry.focus_set()
        self.search_entry.select_range(0, tk.END)

    def _escape(self) -> None:
        if self.current_page == "storage" and self.storage_scanning:
            self.cancel_storage_scan()
        elif self.busy:
            self.cancel_task()
        elif self.search_var.get():
            self.search_var.set("")

    def show_shortcuts(self) -> None:
        ShortcutsDialog(self.root, self.colors)

    # ----------------------------------------------------------------- theme
    def toggle_theme(self) -> None:
        self.set_theme("dark" if self.theme_var.get() == "light" else "light")

    def set_theme(self, name: str) -> None:
        if name not in ("light", "dark"):
            return
        # A quick dip in window opacity hides the repaint and reads as a cross-fade.
        dip = self.motion.enabled and self.root.state() in ("normal", "zoomed") and bool(self.root.winfo_viewable())
        if dip:
            self.root.attributes("-alpha", 0.82)
        self.theme_var.set(name)
        self.colors = palette(name)
        apply_styles(self.style, self.colors, self.scale)
        self.root.configure(background=self.colors["bg"])
        self.paint.repaint(self.colors)
        self._apply_tree_tags()
        self._fill_select_menu()
        self.sidebar.set_theme(name, self.colors)
        self._refresh_auto_pill()
        for tile in self.tiles:
            tile.repaint()
        self.progress.repaint()
        self.storage_progress.repaint()
        self._redraw_charts()
        self._draw_storage_meters()
        self._fill_suggestions()
        self._refresh_about()
        self._style_chrome()
        self.toast.hide(animate=False)
        self._close_find()
        self.ui_state.theme = name
        save_state(self.state_file, self.ui_state)
        if dip:
            self.root.update_idletasks()
            self.motion.tween("window", 320, lambda t: self.root.attributes("-alpha", 0.82 + 0.18 * t),
                              ease=ease_out_cubic)

    def _toggle_close_to_tray(self) -> None:
        self.ui_state.close_to_tray = bool(self.tray_var.get())
        save_state(self.state_file, self.ui_state)

    def _toggle_animations(self) -> None:
        enabled = bool(self.animations_var.get())
        self.motion.set_enabled(enabled)
        self.ui_state.animations = enabled
        save_state(self.state_file, self.ui_state)
        if not enabled:
            self.root.attributes("-alpha", 1.0)

    def _section_title(self, parent: tk.Misc, step: str, title: str) -> ttk.Frame:
        frame = ttk.Frame(parent, style="Card.TFrame")
        ttk.Label(frame, text=step, style="Step.TLabel").pack(side="left", padx=(0, self.px(8)))
        ttk.Label(frame, text=title, style="Section.TLabel").pack(side="left")
        return frame

    def _search_icon(self, parent: tk.Misc) -> tk.Label:
        glyph, family = icon("search")
        return self._label(parent, text=glyph, font=(family, 11), fg="muted")

    def _apply_tree_tags(self) -> None:
        c = self.colors
        self.tree.tag_configure("alternate", background=c["row_alt"])
        self.tree.tag_configure("low", background=c["low"])
        self.tree.tag_configure("duplicate", foreground=c["dup_ink"])
        self.tree.tag_configure("moved", background=c["moved"], foreground=c["moved_ink"])
        self.tree.tag_configure("failed", background=c["failed"], foreground=c["failed_ink"])
        self.history.tag_configure("alternate", background=c["row_alt"])
        self.history.tag_configure("undone", foreground=c["dup_ink"])
        self.rules_tree.tag_configure("alternate", background=c["row_alt"])
        self.roots_tree.tag_configure("missing", foreground=c["dup_ink"])
        self.folder_tree.tag_configure("keep", background=c["soft"], foreground=c["ink"], font=(FONT, 10, "bold"))
        self.folder_tree.tag_configure("other", foreground=c["ink"])
        self.folder_tree.tag_configure("empty", foreground=c["dup_ink"])
        self._apply_storage_tags()

    # ---------------------------------------------------------------- config
    def _reload_config(self) -> None:
        self._invalidate_preview()
        self._load_config_from_entry(show_errors=True, reset_controls=True)

    def _invalidate_preview(self, *args: object) -> None:
        if not self.moves_by_iid:
            return
        self.preview_moves = []
        self.preview_settings = None
        self._populate_moves([], applied=False)
        self.file_count_var.set("0")
        self.category_count_var.set("0")
        self.apply_button.configure(state="disabled")
        self.summary_var.set("Settings changed. Preview again to update your plan.")

    def _choose_config(self) -> None:
        selected = filedialog.askopenfilename(
            title="Choose Smart File Organizer config",
            filetypes=(("JSON config", "*.json"), ("All files", "*.*")),
            initialdir=str(self.config_path.parent),
        )
        if selected:
            self.config_var.set(selected)
            self._load_config_from_entry(show_errors=True, reset_controls=True)

    def _choose_folder(self) -> None:
        if self.busy:
            return
        initial = str(Path(self.folder_var.get()).expanduser()) if self.folder_var.get().strip() else str(Path.home())
        selected = filedialog.askdirectory(title="Choose folder to scan", initialdir=initial)
        if selected:
            self._show_page("plan")
            self.folder_var.set(str(Path(selected)))

    def _open_config(self) -> None:
        path = Path(self.config_var.get()).expanduser()
        if path.exists():
            os.startfile(path)

    def _load_config_from_entry(self, *, show_errors: bool, reset_controls: bool = False) -> bool:
        try:
            path = Path(self.config_var.get()).expanduser().resolve()
            settings = load_settings(path)
        except (OSError, ValueError, KeyError) as exc:
            self.status_var.set("Settings problem — see Settings › Settings file")
            if show_errors:
                messagebox.showerror("Settings problem", str(exc))
            return False

        self.config_path = path
        previous_schedule = self.settings.schedule if self.settings is not None else None
        self.settings = settings
        if previous_schedule is not None and previous_schedule != settings.schedule:
            self._mark_schedule_handled(datetime.now())  # a new schedule starts from now, with nothing to catch up
        self._refresh_folder_choices()
        if reset_controls:
            self.recursive_var.set(settings.recursive)
        self.status_var.set(f"Ready · {len(settings.inbox_folders)} inbox folders · leave the folder blank to preview them all")
        self.gemini_var.set(self._gemini_state(settings))
        self._refresh_chips()
        self._set_roots(settings)
        self.refresh_history()
        self._refresh_rules()
        if not self.settings_dirty:
            self._load_settings_form()
        self.insights_dirty = True
        if self.current_page == "insights":
            self.refresh_insights()
        if self.folders_job is None:
            self.folders_job = self.root.after_idle(self._scheduled_folder_refresh)
        if self.auto_tidy is not None and self.auto_tidy.running:
            self.auto_tidy.stop()
            self._start_auto_tidy()
        self._refresh_schedule_status()
        return True

    def _refresh_folder_choices(self) -> None:
        if self.settings is None:
            return
        inboxes = [str(folder) for folder in self.settings.inbox_folders]
        extra = [item for item in self.ui_state.recent_folders if item not in inboxes]
        self.folder_box.configure(values=[""] + inboxes + extra)

    def _set_roots(self, settings: Settings) -> None:
        self.roots_tree.delete(*self.roots_tree.get_children())
        for name, path in sorted(settings.locations.items()):
            exists = path.exists()
            self.roots_tree.insert("", tk.END, iid=f"root-{name}", values=("{" + name + "}", str(path),
                                   "ready" if exists else "made on use"), tags=() if exists else ("missing",))

    def _open_root(self, event: object = None) -> None:
        selection = self.roots_tree.selection()
        if selection:
            winshell.open_path(Path(self.roots_tree.item(selection[0], "values")[1]))

    @staticmethod
    def _gemini_state(settings: Settings) -> str:
        """One line on the AI the settings pick (Gemini or Claude)."""
        name, model, key = ai_service(settings)
        if not settings.gemini.enabled:
            return f"{name}: off · sorting uses your rules and file types"
        if os.environ.get(key):
            return f"{name}: ready ({model})"
        return f"{name}: on, but {key} is not set ({model})"

    def _show_ai_key_state(self) -> None:
        """Say under AI help whether the picked service has its API key."""
        chosen = str(self.s_vars["ai"].get())
        provider = next((key for key, label in AI_CHOICES.items() if label == chosen), "gemini")
        name, variable = ("Claude", "ANTHROPIC_API_KEY") if provider == "claude" else ("Gemini", "GEMINI_API_KEY")
        self.gemini_key_label.configure(
            text=f"✓ An API key is set in the {variable} environment variable." if os.environ.get(variable) else
            f"No {variable} environment variable found — {name} stays off until one is set.")

    def _selected_folder(self) -> str | None:
        value = self.folder_var.get().strip()
        return value or None

    def _categories(self) -> set[str]:
        return {item.strip().casefold() for item in self.categories_var.get().split(",") if item.strip()}

    def _validate_inputs(self) -> tuple[set[str], int | None, int] | None:
        try:
            extensions = parse_extensions(self.extensions_var.get())
            limit = parse_optional_int(self.limit_var.get(), minimum=1)
            minimum_age = parse_optional_int(self.min_age_var.get(), minimum=0)
        except ValueError as exc:
            messagebox.showerror("Filter problem", f"{exc}. Check Max files and Older than under Filters.")
            return None
        return extensions, limit, age_to_seconds(minimum_age or 0, self.min_age_unit_var.get())

    # --------------------------------------------------------------- preview
    def preview(self) -> None:
        if self.busy:
            return
        if not self._load_config_from_entry(show_errors=True):
            return
        parsed = self._validate_inputs()
        if parsed is None:
            return
        extensions, limit, minimum_age = parsed
        picked = list(self.picked_files)
        selected_folder = None if picked else self._selected_folder()
        if selected_folder and not Path(selected_folder).expanduser().is_dir():
            messagebox.showerror("Folder not found", f"This folder doesn't exist (or isn't a folder):\n{selected_folder}")
            return
        recursive = self.recursive_var.get()
        categories = self._categories()
        settings = self.settings
        if settings is None:
            return
        if selected_folder:
            self.ui_state.remember_folder(str(Path(selected_folder).expanduser()))
            self._refresh_folder_choices()
            self._refresh_chips()
        self._show_page("plan")
        self._invalidate_preview()
        if picked:
            folders: tuple[Path, ...] = ()
        else:
            folders = tuple([Path(selected_folder).expanduser().resolve()] if selected_folder else settings.inbox_folders)
        cancel = self.cancel_event = threading.Event()

        def progress(done: int, total: int, path: Path) -> None:
            self.queue.put(("progress", (done, total, f"Looking at {path.name}")))

        def work() -> PreviewResult:
            organizer = Organizer(settings)
            files: list[Path] = []
            left_out = 0
            if picked:
                selection = explorer.gather(picked, settings)
                files, left_out = selection.files, len(selection.left_out)
            for folder in folders:
                files.extend(organizer.discover(folder, recursive=recursive, minimum_age=minimum_age))
            if extensions:
                files = [path for path in files if path.suffix.casefold() in extensions]
            if limit is not None:
                files = files[:limit]
            moves = organizer.plan(files, on_progress=progress, should_cancel=cancel.is_set)
            if categories:
                moves = [move for move in moves if move.classification.category.casefold() in categories]
            meta: dict[Path, tuple[int | None, float | None]] = {}
            for move in moves:
                try:
                    stat = move.source.stat()
                    meta[move.source] = (stat.st_size, stat.st_mtime)
                except OSError:
                    meta[move.source] = (None, None)
            return PreviewResult(
                settings=settings,
                files=files,
                moves=moves,
                skipped_in_place=organizer.last_skipped_in_place,
                duplicates=organizer.last_duplicates,
                gemini_error=organizer.classifier.last_ai_error,
                meta=meta,
                folders=folders,
                recursive=recursive and not picked,
                unreadable=len(organizer.last_plan_errors),
                picked=bool(picked),
                left_out=left_out,
            )

        where = (f"the {len(picked)} item(s) you picked" if picked else
                 Path(selected_folder).name if selected_folder else "your inbox folders")
        self._start_task(f"Looking through {where}…", work, self._show_preview, cancellable=True)

    def _show_preview(self, payload: object) -> None:
        result = payload if isinstance(payload, PreviewResult) else None
        if result is None:
            return
        self.settings = result.settings
        self.preview_settings = result.settings
        self.preview_folders = result.folders
        self.preview_recursive = result.recursive
        self.meta = dict(result.meta)
        self._populate_moves(result.moves, applied=False)
        self.preview_moves = list(result.moves)
        self.file_count_var.set(str(len(result.moves)))
        self.category_count_var.set(str(len({move.classification.category for move in result.moves})))
        categories = sorted({move.classification.category for move in result.moves}, key=str.casefold)
        self.category_filter.configure(values=(ALL_CATEGORIES, *categories))
        if self.category_filter_var.get() not in categories:
            self.category_filter_var.set(ALL_CATEGORIES)
        self._render_plan()
        self._select_all()
        extras = []
        if result.skipped_in_place:
            extras.append(f"{result.skipped_in_place} already in place")
        if result.duplicates:
            extras.append(f"{result.duplicates} duplicate(s)")
        if result.unreadable:
            extras.append(f"{result.unreadable} couldn't be read and stay put — see the app log")
        if result.left_out:
            extras.append(f"{result.left_out} left out — shortcuts, lock files and kinds you've told it to ignore")
        new_folders ={self.moves_by_iid[iid].destination.parent for iid in self.new_folder_rows}
        if new_folders:
            extras.append(f"{len(new_folders)} new folder(s)")
        extra_text = f" ({', '.join(extras)})" if extras else ""
        picked_text = " you picked in Explorer" if result.picked else ""
        self.status_var.set(f"Previewed {len(result.moves)} action(s) from {len(result.files)} file(s)"
                            f"{picked_text}{extra_text}")
        self.last_scan_var.set(f"Last preview {time.strftime('%H:%M')} · {len(result.files)} file(s) checked")
        if result.gemini_error:
            self.gemini_var.set(f"{ai_service(result.settings)[0]} fallback used: {result.gemini_error}"[:90])
        else:
            self.gemini_var.set(self._gemini_state(result.settings))
        if not result.moves and result.picked:
            self.empty_label.configure(text="These files are already where they belong.\nNothing to move.")
        elif not result.moves:
            self.empty_label.configure(text="All tidy here — nothing to move.\nTry another folder or include subfolders.")
        self._update_selection()

    # --------------------------------------------------------- plan table
    def _populate_moves(self, moves: list[PlannedMove], *, applied: bool) -> None:
        self.moves_by_iid.clear()
        self.row_state.clear()
        self.row_error.clear()
        self.new_folder_rows.clear()
        self.row_order = []
        for index, move in enumerate(moves):
            iid = f"move-{index}"
            self.moves_by_iid[iid] = move
            self.row_state[iid] = ("skipped" if move.note == "duplicate skipped" else "moved") if applied else "pending"
            self.row_order.append(iid)
            if not applied and not move.destination.parent.is_dir():
                self.new_folder_rows.add(iid)
        if not moves:
            self.empty_label.configure(text="A fresh start is a click away.\nPreview a folder to see where everything belongs.")
        self._render_plan()

    def _schedule_render(self) -> None:
        if self.search_job:
            self.root.after_cancel(self.search_job)
        self.search_job = self.root.after(140, self._render_plan)

    def _row_values(self, iid: str) -> tuple[str, ...]:
        move = self.moves_by_iid[iid]
        size, mtime = self.meta.get(move.source, (None, None))
        state = self.row_state.get(iid, "pending")
        if state == "pending":
            action = move_action_label(move, applied=False)
        else:
            action = {"moved": "Moved ✓", "failed": "Not moved", "skipped": "Skipped"}.get(state, state)
        goes_to = notifier.friendly_folder(move.destination.parent, Path.home())
        return (
            move.source.name,
            format_size(size),
            format_mtime(mtime),
            move.classification.category,
            f"{goes_to}  (new)" if self._row_note(iid) == "new folder" else goes_to,
            action,
            format_confidence(move.classification.confidence),
            move.classification.source,
            move.classification.reason,
            self._row_note(iid),
        )

    def _row_note(self, iid: str) -> str:
        move = self.moves_by_iid[iid]
        if self.row_error.get(iid) or move.note:
            return self.row_error.get(iid) or move.note
        return "new folder" if iid in self.new_folder_rows and self.row_state.get(iid) == "pending" else ""

    def _row_tags(self, iid: str, position: int) -> tuple[str, ...]:
        move = self.moves_by_iid[iid]
        state = self.row_state.get(iid, "pending")
        tags = ["alternate"] if position % 2 else []
        if state == "moved":
            tags.append("moved")
        elif state == "failed":
            tags.append("failed")
        elif "duplicate" in move.note:
            tags.append("duplicate")
        elif move.classification.confidence < LOW_CONFIDENCE:
            tags.append("low")
        return tuple(tags)

    def _sort_key(self, iid: str) -> object:
        move = self.moves_by_iid[iid]
        size, mtime = self.meta.get(move.source, (None, None))
        column = self.sort_column
        if column == "size":
            return size or 0
        if column == "modified":
            return mtime or 0
        if column == "confidence":
            return move.classification.confidence
        index = [key for key, _, _ in PLAN_COLUMNS].index(column) if column in dict((k, 0) for k, _, _ in PLAN_COLUMNS) else 0
        return str(self._row_values(iid)[index]).casefold()

    def _sort_by(self, column: str) -> None:
        if self.sort_column == column:
            self.sort_descending = not self.sort_descending
        else:
            self.sort_column, self.sort_descending = column, column in ("size", "modified", "confidence")
        self._refresh_headings()
        self._render_plan()

    def _refresh_headings(self) -> None:
        for key, title, _ in PLAN_COLUMNS:
            arrow = (" ▼" if self.sort_descending else " ▲") if key == self.sort_column else ""
            self.tree.heading(key, text=title + arrow)

    def _visible_iids(self) -> list[str]:
        query = self.search_var.get().strip()
        category = self.category_filter_var.get()
        view = self.view_filter_var.get()
        rows = [iid for iid in self.row_order if iid in self.moves_by_iid and matches_filters(
            self.moves_by_iid[iid], query=query, category=category, view=view,
            size=self.meta.get(self.moves_by_iid[iid].source, (None, None))[0], state=self.row_state.get(iid, "pending"))]
        if self.sort_column:
            rows.sort(key=self._sort_key, reverse=self.sort_descending)
        return rows

    def _render_plan(self) -> None:
        if self.search_job:
            try:
                self.root.after_cancel(self.search_job)
            except tk.TclError:
                pass
            self.search_job = None
        selected = set(self.tree.selection())
        children = self.tree.get_children()
        if children:
            self.tree.delete(*children)
        rows = self._visible_iids()
        for position, iid in enumerate(rows):
            self.tree.insert("", tk.END, iid=iid, values=self._row_values(iid), tags=self._row_tags(iid, position))
        keep = [iid for iid in rows if iid in selected]
        if keep:
            self.tree.selection_set(keep)
        if rows:
            self.empty_label.place_forget()
        else:
            if self.moves_by_iid:
                self.empty_label.configure(text="No rows match the search or filters.\nPress Esc to clear the search.")
            self.empty_label.place(relx=0.5, rely=0.55, anchor="center")
        self._toggle_details()
        total = len(self.moves_by_iid)
        if total:
            shown = f"Showing {len(rows)} of {total} · " if len(rows) != total else ""
            visible = [self.moves_by_iid[iid] for iid in rows if self.row_state.get(iid) == "pending"]
            self.summary_var.set(shown + category_summary(visible or [self.moves_by_iid[iid] for iid in rows]))
        self._update_selection()

    def _selected_pending(self) -> list[str]:
        return [iid for iid in self.tree.selection() if iid in self.moves_by_iid
                and self.row_state.get(iid) == "pending" and self.moves_by_iid[iid].note != "duplicate skipped"]

    def _update_selection(self) -> None:
        selected = self._selected_pending()
        self.selected_count_var.set(str(len(selected)) if self.preview_moves else "0")
        total = sum(self.meta.get(self.moves_by_iid[iid].source, (0, None))[0] or 0 for iid in selected)
        self.selected_size_var.set(format_size(total) if selected and self.preview_moves else "0 B")
        enabled = bool(selected and self.preview_moves and not self.busy)
        self.apply_button.configure(state="normal" if enabled else "disabled",
                                    text=f"Organize selected ({len(selected)})" if enabled else "Organize selected")
        self._show_details()

    def _show_details(self) -> None:
        if not self.details_var.get():
            return
        selection = [iid for iid in self.tree.selection() if iid in self.moves_by_iid]
        if not selection:
            self.detail_title.configure(text="Select a row to see the full story.")
            for label in self.detail_values.values():
                label.configure(text="")
            return
        if len(selection) > 1:
            moves = [self.moves_by_iid[iid] for iid in selection]
            size = sum(self.meta.get(move.source, (0, None))[0] or 0 for move in moves)
            folders = len({move.destination.parent for move in moves})
            fresh = len({self.moves_by_iid[iid].destination.parent for iid in selection if self._row_note(iid) == "new folder"})
            self.detail_title.configure(text=f"{len(selection)} rows selected · {format_size(size)}")
            sources = len({move.source.parent for move in moves})
            self.detail_values["Path"].configure(text=f"from {sources} folder(s)  →  into {folders} folder(s)"
                                                      + (f", {fresh} of them new" if fresh else ""))
            self.detail_values["Why"].configure(text=category_summary(moves))
            return
        iid = selection[0]
        move = self.moves_by_iid[iid]
        size, mtime = self.meta.get(move.source, (None, None))
        parts = [move.source.name, format_size(size), f"modified {format_mtime(mtime)}" if mtime else ""]
        self.detail_title.configure(text="  ·  ".join(part for part in parts if part))
        self.detail_values["Path"].configure(text=f"{move.source.parent}  →  {move.destination}")
        why = f"{move.classification.reason}  ·  {move.classification.source}  ·  {format_confidence(move.classification.confidence)}"
        note = self._row_note(iid)
        self.detail_values["Why"].configure(text=why + (f"  ·  {note}" if note else ""))

    def _select_all(self) -> None:
        children = self.tree.get_children()
        if children:
            self.tree.selection_set(children)

    def _invert_selection(self) -> None:
        selected = set(self.tree.selection())
        self.tree.selection_set([iid for iid in self.tree.get_children() if iid not in selected])

    def _select_confident(self) -> None:
        self.tree.selection_set([iid for iid in self.tree.get_children()
                                 if self.moves_by_iid[iid].classification.confidence >= HIGH_CONFIDENCE])

    def _select_same_category(self, category: str | None = None) -> None:
        if category is None:
            selection = self.tree.selection()
            if not selection:
                return
            category = self.moves_by_iid[selection[0]].classification.category
        self.tree.selection_set([iid for iid in self.tree.get_children()
                                 if self.moves_by_iid[iid].classification.category == category])

    def _open_selected_destination(self, event: object = None) -> None:
        selected = self.tree.selection()
        if selected and selected[0] in self.moves_by_iid:
            move = self.moves_by_iid[selected[0]]
            winshell.open_path(move.destination.parent if self.row_state.get(selected[0]) == "moved"
                               else move.destination.parent)

    def _current_path(self, iid: str) -> Path:
        move = self.moves_by_iid[iid]
        return move.destination if self.row_state.get(iid) == "moved" else move.source

    def _plan_menu(self, event: tk.Event) -> None:
        iid = self.tree.identify_row(event.y)
        if not iid:
            return
        if iid not in self.tree.selection():
            self.tree.selection_set(iid)
        self.tree.focus(iid)
        move = self.moves_by_iid[iid]
        pending = self.row_state.get(iid) == "pending"
        c = self.colors
        menu = tk.Menu(self.root, tearoff=False, background=c["card"], foreground=c["ink"],
                       activebackground=c["selected"], activeforeground=c["selected_ink"],
                       disabledforeground=c["faint"])
        current = self._current_path(iid)
        menu.add_command(label="Open file", command=lambda: winshell.open_path(current))
        menu.add_command(label="Show in Explorer", command=lambda: winshell.reveal(current))
        menu.add_command(label="Open destination folder", command=lambda: winshell.open_path(move.destination.parent))
        menu.add_separator()
        menu.add_command(label="Change category…", command=self.change_category,
                         state="normal" if pending and not self.busy else "disabled")
        menu.add_command(label="Always sort files like this…", command=lambda: self.change_category(teach=True),
                         state="normal" if pending and not self.busy else "disabled")
        menu.add_command(label=f"Select all “{move.classification.category}”",
                         command=lambda: self._select_same_category(move.classification.category))
        menu.add_command(label="Remove from plan", accelerator="Del", command=self.remove_selected_rows,
                         state="normal" if pending else "disabled")
        menu.add_separator()
        menu.add_command(label="Copy file path", command=lambda: self._copy(str(current)))
        menu.add_command(label="Copy destination path", command=lambda: self._copy(str(move.destination)))
        menu.add_separator()
        suffix = move.source.suffix.casefold()
        menu.add_command(label=f"Never sort {suffix} files" if suffix else "Never sort files without a type",
                         command=lambda: self.ignore_kind(extension=suffix) if suffix else None,
                         state="normal" if suffix and not self.busy else "disabled")
        menu.add_command(label=f"Never sort “{move.source.name}”",
                         command=lambda: self.ignore_kind(pattern=move.source.name),
                         state="normal" if not self.busy else "disabled")
        try:
            menu.tk_popup(event.x_root, event.y_root)
        finally:
            menu.grab_release()

    def _copy(self, text: str) -> None:
        self.root.clipboard_clear()
        self.root.clipboard_append(text)
        self.status_var.set("Copied to the clipboard")

    def remove_selected_rows(self) -> None:
        targets = [iid for iid in self.tree.selection() if self.row_state.get(iid) == "pending"]
        if not targets or self.busy:
            return
        for iid in targets:
            self.moves_by_iid.pop(iid, None)
            self.row_state.pop(iid, None)
        self.row_order = [iid for iid in self.row_order if iid in self.moves_by_iid]
        self.preview_moves = [self.moves_by_iid[iid] for iid in self.row_order if self.row_state.get(iid) == "pending"]
        self.file_count_var.set(str(len(self.moves_by_iid)))
        self.category_count_var.set(str(len({move.classification.category for move in self.moves_by_iid.values()})))
        self._render_plan()
        self.status_var.set(f"Removed {len(targets)} row(s) from the plan — those files stay where they are")

    def change_category(self, *, teach: bool = False) -> None:
        targets = [iid for iid in self.tree.selection() if self.row_state.get(iid) == "pending"]
        if not targets or self.preview_settings is None:
            return
        organizer = Organizer(self.preview_settings)
        current = self.moves_by_iid[targets[0]].classification.category
        names = [self.moves_by_iid[iid].source.name for iid in targets]
        keywords = {learn.suggested_keyword(name) for name in names}
        suffixes = {Path(name).suffix.casefold() for name in names}
        dialog = CategoryDialog(self.root, self.colors, categories=organizer.categories(), current=current,
                                count=len(targets), keyword=keywords.pop() if len(keywords) == 1 else "",
                                extension=suffixes.pop() if len(suffixes) == 1 else "", teach=teach)
        category = dialog.result
        learned = getattr(dialog, "learned", None)
        if not category:
            return
        problems: list[str] = []
        for iid in targets:
            reserved = {move.destination for key, move in self.moves_by_iid.items() if key != iid}
            try:
                self.moves_by_iid[iid] = organizer.retarget(self.moves_by_iid[iid], category, reserved=reserved)
            except ValueError as exc:
                problems.append(str(exc))
        self.preview_moves = [self.moves_by_iid[iid] for iid in self.row_order if self.row_state.get(iid) == "pending"]
        categories = sorted({move.classification.category for move in self.moves_by_iid.values()}, key=str.casefold)
        self.category_filter.configure(values=(ALL_CATEGORIES, *categories))
        self.category_count_var.set(str(len(categories)))
        self._render_plan()
        self.status_var.set(f"Moved {len(targets) - len(problems)} row(s) to {category}")
        if problems:
            messagebox.showinfo("Change category", "\n".join(problems[:8]))
        if learned:
            self._learn_rule(organizer, category, *learned)

    def _learn_rule(self, organizer: Organizer, category: str, keyword: str, extension: str) -> None:
        """Save a correction as a rule so files like it go there by themselves."""
        destination = organizer.classifier._destination_for_category(category)
        if destination is None:
            return
        try:
            learn.teach(self.config_path, category=category, destination=destination, keyword=keyword,
                        extension=extension or None)
        except (OSError, ValueError) as exc:
            messagebox.showerror("Couldn't save the rule", str(exc))
            return
        self.settings_dirty = False
        self._load_config_from_entry(show_errors=True)
        what = f"{extension} files" if extension else "files"
        self.toast.show(f"✓  Learned: {what} named “{keyword}” go to {category} from now on.",
                        [("Rules", lambda: self._show_page("rules"))], duration_ms=9000)

    def ignore_kind(self, *, extension: str | None = None, pattern: str | None = None) -> None:
        what = f"{extension} files" if extension else f"files named “{pattern}”"
        if not messagebox.askyesno("Leave these alone", f"Never sort {what} again?\n\n"
                                   "You can change this later under Settings › Leave these alone."):
            return
        try:
            config_store.add_ignore(self.config_path, extension=extension, pattern=pattern)
        except (OSError, ValueError) as exc:
            messagebox.showerror("Settings problem", str(exc))
            return
        removed = [iid for iid, move in self.moves_by_iid.items() if self.row_state.get(iid) == "pending" and (
            (extension and move.source.suffix.casefold() == extension) or
            (pattern and move.source.name.casefold() == pattern.casefold()))]
        for iid in removed:
            self.moves_by_iid.pop(iid, None)
            self.row_state.pop(iid, None)
        self.row_order = [iid for iid in self.row_order if iid in self.moves_by_iid]
        self.preview_moves = [self.moves_by_iid[iid] for iid in self.row_order if self.row_state.get(iid) == "pending"]
        self.file_count_var.set(str(len(self.moves_by_iid)))
        self.settings_dirty = False
        self._load_config_from_entry(show_errors=True)
        self._render_plan()
        self.toast.show(f"Got it — {what} will be left alone.", duration_ms=6000)

    def export_plan(self) -> None:
        if not self.moves_by_iid:
            messagebox.showinfo("Export plan", "Preview a folder first — there's nothing to export yet.")
            return
        target = filedialog.asksaveasfilename(title="Export plan", defaultextension=".csv",
                                              initialfile=f"sorting-plan-{time.strftime('%Y%m%d-%H%M')}.csv",
                                              filetypes=(("CSV spreadsheet", "*.csv"),))
        if not target:
            return
        try:
            with open(target, "w", newline="", encoding="utf-8-sig") as handle:
                writer = csv.writer(handle)
                writer.writerow(("file", "status", "category", "confidence", "recognized_by", "reason", "note",
                                 "size_bytes", "modified", "source", "destination"))
                for iid in self.row_order:
                    move = self.moves_by_iid[iid]
                    size, mtime = self.meta.get(move.source, (None, None))
                    writer.writerow((move.source.name, self.row_state.get(iid, ""), move.classification.category,
                                     f"{move.classification.confidence:.2f}", move.classification.source,
                                     move.classification.reason, self.row_error.get(iid) or move.note,
                                     size if size is not None else "", format_mtime(mtime), str(move.source),
                                     str(move.destination)))
        except OSError as exc:
            messagebox.showerror("Export plan", str(exc))
            return
        self.toast.show(f"Saved {len(self.row_order)} rows to {Path(target).name}",
                        [("Show file", lambda: winshell.reveal(Path(target)))])

    # ----------------------------------------------------------------- apply
    def apply_selected(self) -> None:
        if self.busy or not self.preview_moves or self.preview_settings is None:
            return
        selected = self._selected_pending()
        moves = [self.moves_by_iid[iid] for iid in selected]
        if not moves:
            messagebox.showinfo("Organize", "Select at least one row that still needs organizing.")
            return
        if not messagebox.askyesno("Organize selected", confirm_text(moves, {k: v[0] for k, v in self.meta.items()})):
            return

        settings = self.preview_settings
        folders = self.preview_folders
        cleanup = settings.cleanup_empty_folders and self.preview_recursive

        def progress(done: int, total: int, path: Path) -> None:
            self.queue.put(("progress", (done, total, f"Moving {path.name}")))

        def work() -> ApplyResult:
            organizer = Organizer(settings)
            with self.fs_lock:
                batch_id, results = organizer.apply(moves, on_progress=progress)
                cleaned = sum(organizer.remove_empty_folders(folder) for folder in folders) if cleanup else 0
            self._notify_moves(results, settings)
            return ApplyResult(settings=settings, batch_id=batch_id, moves=results,
                               failures=list(organizer.last_failures), cleaned=cleaned)

        self.pending_apply = set(selected)
        self._start_task(f"Moving {len(moves)} file(s)…", work, self._show_apply)

    def _show_apply(self, payload: object) -> None:
        result = payload if isinstance(payload, ApplyResult) else None
        if result is None:
            return
        self.settings = result.settings
        sent = getattr(self, "pending_apply", set())
        by_source = {self.moves_by_iid[iid].source: iid for iid in sent if iid in self.moves_by_iid}
        handled: set[str] = set()
        for move in result.moves:
            iid = by_source.get(move.source)
            if iid:
                self.moves_by_iid[iid] = move
                self.row_state[iid] = "skipped" if move.note == "duplicate skipped" else "moved"
                handled.add(iid)
        for move, reason in result.failures:
            iid = by_source.get(move.source)
            if iid:
                self.row_state[iid] = "failed"
                self.row_error[iid] = f"Couldn't move: {reason}"
                handled.add(iid)
        for iid in sent - handled:
            if iid in self.moves_by_iid:
                self.row_state[iid] = "failed"
                self.row_error[iid] = "File was no longer there"
        self.preview_moves = [self.moves_by_iid[iid] for iid in self.row_order if self.row_state.get(iid) == "pending"]
        if not self.preview_moves:
            self.preview_settings = None
        self.tree.selection_remove(self.tree.selection())
        self._render_plan()
        self._flash_moved()
        moved = [move for move in result.moves if move.note != "duplicate skipped"]
        folders = len({move.destination.parent for move in moved})
        status = f"Organized {len(moved)} file(s) into {folders} folder(s)"
        if result.failures:
            status += f" · {len(result.failures)} couldn't be moved"
        if result.cleaned:
            status += f" · tidied {result.cleaned} empty folder(s)"
        self.status_var.set(status)
        actions: list[tuple[str, Callable[[], None]]] = []
        if moved:
            actions.append(("Undo", lambda: self.undo_batch(result.batch_id, confirm=False)))
            actions.append(("Open folder", lambda: winshell.open_path(moved[0].destination.parent)))
        self.toast.show(f"✓  {status}.", actions, duration_ms=12000)
        self._update_selection()
        self._files_changed()
        if result.failures:
            lines = [f"{move.source.name}: {reason}" for move, reason in result.failures[:8]]
            if len(result.failures) > 8:
                lines.append(f"…and {len(result.failures) - 8} more")
            messagebox.showwarning("Some files stayed put",
                                   "These files are probably open in another app:\n\n" + "\n".join(lines))

    def _flash_moved(self) -> None:
        """Freshly moved rows light up green, then settle."""
        glow = mix(self.colors["good"], self.colors["card"], 0.55)

        def step(t: float) -> None:
            self.tree.tag_configure("moved", background=mix(glow, self.colors["moved"], t))

        self.motion.tween("moved-rows", 1100, step, ease=ease_out_cubic)

    # ------------------------------------------------------------------ undo
    def undo_last_batch(self) -> None:
        if self.busy:
            return
        if not self._load_config_from_entry(show_errors=True):
            return
        newest = Organizer(self.settings).newest_batch() if self.settings is not None else None
        if newest is not None and newest.get("kind") in ("recycle", "clean", "offload"):
            self.explain_storage_batch(str(newest.get("kind")))  # Storage work isn't undone from here
            return
        if not messagebox.askyesno("Undo last batch", "Put the most recent batch of files back where they came from?"):
            return
        self._run_undo(None)

    def undo_batch(self, batch_id: str, *, confirm: bool = True) -> None:
        if self.busy or self.settings is None:
            return
        if confirm and not messagebox.askyesno("Undo batch", "Put every file from this batch back where it came from?"):
            return
        self._run_undo(batch_id)

    def _run_undo(self, batch_id: str | None) -> None:
        settings = self.settings
        if settings is None:
            return
        self._invalidate_preview()

        def work() -> tuple[str | None, int, list[str]]:
            organizer = Organizer(settings)
            with self.fs_lock:
                return organizer.undo_batch(batch_id)

        self._start_task("Putting files back…", work, self._show_undo)

    def _show_undo(self, payload: object) -> None:
        batch_id, restored, warnings = payload  # type: ignore[misc]
        if batch_id is None:
            self.status_var.set("Nothing to undo")
            messagebox.showinfo("Undo", "Nothing is available to undo.")
            return
        self.status_var.set(f"Put back {restored} file(s) from batch {batch_id[:8]}")
        self.toast.show(f"↺  Put back {restored} file(s) where they came from.", duration_ms=7000)
        if warnings:
            messagebox.showwarning("Undo finished with warnings", "\n".join(warnings[:12]))
        self._files_changed()

    # --------------------------------------------------------------- history
    def refresh_history(self) -> None:
        settings = self.settings
        if settings is None:
            try:
                settings = load_settings(Path(self.config_var.get()).expanduser())
            except (OSError, ValueError, KeyError):
                return
        try:
            self.history_data = Organizer(settings).history(limit=5000, kinds=STORAGE_KINDS)
        except OSError:
            return
        self._render_history()

    def _render_history(self) -> None:
        children = self.history.get_children()
        if children:
            self.history.delete(*children)
        self.history_rows.clear()
        terms = self.history_search_var.get().casefold().split()
        shown = 0
        for index, row in enumerate(self.history_data):
            categories = row.get("categories", {})
            category_text = ", ".join(f"{name}: {count}" for name, count in sorted(
                categories.items(), key=lambda item: -int(item[1]))) if isinstance(categories, dict) else ""
            count, undone = int(row.get("count", 0)), int(row.get("undone", 0))
            kind = row.get("kind")
            recycled = kind in ("recycle", "clean", "offload")
            size = format_size(int(row.get("bytes", 0) or 0))
            if kind == "recycle":
                status = f"In Recycle Bin · {size}"
            elif kind == "clean":
                status = f"Cleaned up · {size}"
            elif kind == "offload":
                status = f"In Google Drive · {size}"
            else:
                status = batch_status(count, undone)
            values = (format_local_time(row.get("timestamp", "")), relative_time(row.get("timestamp", "")),
                      count, status, category_text)
            if terms and not all(term in " ".join(str(value) for value in values).casefold() for term in terms):
                continue
            iid = f"history-{index}"
            self.history_rows[iid] = row
            tags = ["alternate"] if shown % 2 else []
            if undone >= count and not recycled:
                tags.append("undone")
            self.history.insert("", tk.END, iid=iid, values=values, tags=tuple(tags))
            shown += 1
        if self.history_data:
            self.history_empty.place_forget()
            self.history_note.configure(text=f"{len(self.history_data)} batch(es) · double-click one to see its files")
        else:
            self.history_empty.place(relx=0.5, rely=0.5, anchor="center")
            self.history_note.configure(text="")

    def _selected_batch(self) -> dict[str, Any] | None:
        selection = self.history.selection()
        if not selection:
            messagebox.showinfo("Activity", "Select a batch first.")
            return None
        return self.history_rows.get(selection[0])

    def _view_batch(self) -> None:
        batch = self._selected_batch()
        if batch is None or self.settings is None:
            return
        kind = str(batch.get("kind"))
        records = Organizer(self.settings).batch_records(str(batch.get("batch_id")), kinds=STORAGE_KINDS)
        BatchDialog(self.root, self.colors, batch=batch, records=records, on_open=winshell.open_path,
                    on_reveal=winshell.reveal,
                    on_undo=(lambda batch_id: self.explain_storage_batch(kind)) if kind != "move"
                    else (lambda batch_id: self.undo_batch(batch_id)))

    def explain_storage_batch(self, kind: str) -> None:
        """Ctrl+Z / Undo on Storage work: say how to get things back instead of undoing an older sort."""
        if kind == "clean":
            messagebox.showinfo("Clean-ups can't be undone", "Deep clean deletes temporary files and caches, which "
                                "apps make again when they need them, so there's nothing to put back. Leftovers "
                                "from Downloads went to the Recycle Bin, where you can restore them.")
        elif kind == "offload":
            if messagebox.askyesno("Bring files back from Google Drive", "Files moved to Google Drive are brought "
                                   "back from Storage › Google Drive (select them, then Bring back). The copy that "
                                   "was on this PC is also in the Recycle Bin.\n\nOpen Storage › Google Drive now?"):
                self.show_storage_tab("cloud")
        else:
            self.explain_recycle_restore()

    def _undo_selected_batch(self) -> None:
        batch = self._selected_batch()
        if batch is None:
            return
        if batch.get("kind") in ("recycle", "clean", "offload"):
            self.explain_storage_batch(str(batch.get("kind")))
            return
        if int(batch.get("undone", 0)) >= int(batch.get("count", 0)):
            messagebox.showinfo("Undo batch", "Everything in this batch has already been put back.")
            return
        self.undo_batch(str(batch.get("batch_id")))

    def export_history(self) -> None:
        if self.settings is None:
            return
        records = [record for record in Organizer(self.settings).records() if record.get("event") == "move"]
        if not records:
            messagebox.showinfo("Export history", "There's no history to export yet.")
            return
        target = filedialog.asksaveasfilename(title="Export history", defaultextension=".csv",
                                              initialfile=f"sorting-history-{time.strftime('%Y%m%d')}.csv",
                                              filetypes=(("CSV spreadsheet", "*.csv"),))
        if not target:
            return
        undone = {record.get("operation_id") for record in Organizer(self.settings).records() if record.get("event") == "undo"}
        try:
            with open(target, "w", newline="", encoding="utf-8-sig") as handle:
                writer = csv.writer(handle)
                writer.writerow(("time", "batch", "file", "category", "recognized_by", "reason", "undone", "source", "destination"))
                for record in records:
                    writer.writerow((format_local_time(record.get("timestamp", "")), record.get("batch_id", ""),
                                     Path(str(record.get("source", ""))).name, record.get("category", ""),
                                     record.get("classifier", ""), record.get("reason", ""),
                                     "yes" if record.get("operation_id") in undone else "no",
                                     record.get("source", ""), record.get("destination", "")))
        except OSError as exc:
            messagebox.showerror("Export history", str(exc))
            return
        self.toast.show(f"Saved {len(records)} moves to {Path(target).name}",
                        [("Show file", lambda: winshell.reveal(Path(target)))])

    # -------------------------------------------------------------- insights
    # ------------------------------------------------------------- folders
    def _scheduled_folder_refresh(self) -> None:
        self.folders_job = None
        self.refresh_folders()

    def refresh_folders(self) -> None:
        if self.settings is None:
            return
        organizer = Organizer(self.settings)
        try:
            groups = organizer.look_alike_folders()
        except OSError:
            groups = []
        try:
            self.copy_stacks = organizer.copy_stacks()
        except OSError:
            self.copy_stacks = []
        chosen = []
        for group in groups:
            # Remember a "Keep this name" choice across rescans.
            pick = next((self.folder_keep_choice[key] for key in (os.path.normcase(str(group.parent / name))
                         for name in group.names) if key in self.folder_keep_choice), None)
            chosen.append(group.with_keep(pick) if pick in group.names else group)
        self.folder_groups = chosen
        self._render_folder_groups()

    def _render_folder_groups(self) -> None:
        tree = self.folder_tree
        selected = {self.folder_rows.get(iid) for iid in tree.selection()}
        tree.delete(*tree.get_children())
        self.folder_rows.clear()
        home = Path.home()
        for index, group in enumerate(self.folder_groups):
            moving = group.files_to_move
            iid = f"group-{index}"
            self.folder_rows[iid] = (index, group.keep)
            tree.insert("", tk.END, iid=iid, open=True, text=f"  {group.keep}", tags=("keep",), values=(
                group.counts.get(group.keep, 0),
                f"keep · {moving} item(s) fold in" if moving else "keep · the others are empty",
                notifier.friendly_folder(group.parent, home)))
            for position, name in enumerate(group.others):
                count = group.counts.get(name, 0)
                child = f"group-{index}-{position}"
                self.folder_rows[child] = (index, name)
                tree.insert(iid, tk.END, iid=child, text=name, tags=("other",) if count else ("empty",), values=(
                    count, f"merge into “{group.keep}”" if count else "remove — it's empty", ""))
        for iid, row in self.folder_rows.items():
            if row in selected:
                tree.selection_add(iid)
        selected_stacks = {self.copy_rows.get(iid) for iid in tree.selection()}
        self.copy_rows.clear()
        for index, stack in enumerate(self.copy_stacks):
            iid = f"stack-{index}"
            self.copy_rows[iid] = index
            older = len(stack.older)
            tree.insert("", tk.END, iid=iid, open=False, text=f"  {stack.plain_name}", tags=("keep",), values=(
                len(stack.members), f"newest keeps the name · {older} to Older versions",
                notifier.friendly_folder(stack.folder, home)))
            for position, member in enumerate(stack.members):
                child = f"stack-{index}-{position}"
                self.copy_rows[child] = index
                changed = format_mtime(versions_modified(member))
                tree.insert(iid, tk.END, iid=child, text=member.name, tags=("other",), values=(
                    "", (f"newest ({changed}) — keeps “{stack.plain_name}”" if position == 0
                         else f"→ Older versions ({changed})"), ""))
            if index in selected_stacks:
                tree.selection_add(iid)
        groups, stacks = self.folder_groups, self.copy_stacks
        self.folder_stat_vars["groups"].set(str(len(groups)))
        self.folder_stat_vars["stacks"].set(str(len(stacks)))
        self.folder_stat_vars["files"].set(str(sum(group.files_to_move for group in groups)
                                               + sum(len(stack.moves()) for stack in stacks)))
        if groups or stacks:
            self.folder_empty.place_forget()
        else:
            self.folder_empty.place(relx=0.5, rely=0.5, anchor="center")
        settings = self.settings
        reuse = settings is not None and settings.gemini.reuse_similar_folders
        versions_on = settings is not None and settings.on_name_clash == "versions"
        notes = ["✓  New files go into the closest existing folder, so new twins won't appear."
                 if reuse else "Reusing look-alike folders is off, so new twins can still appear (Settings › AI help)."]
        notes.append("✓  A new download of a file you already have replaces it and the older one moves to "
                     "Older versions, so new pile-ups won't appear." if versions_on else
                     "Numbered copies are on, so new pile-ups can still appear (Settings › Sorting).")
        notes.append("Nothing is deleted: clashing names get a number and only folders left empty are removed.")
        self.folder_note.configure(text=" ".join(notes))
        self._update_nav_badge("folders", len(groups) + len(stacks))

    def _update_nav_badge(self, page: str, count: int) -> None:
        self.sidebar.set_badge(page, count)

    def _selected_folder_groups(self) -> list[FolderGroup]:
        indexes = sorted({self.folder_rows[iid][0] for iid in self.folder_tree.selection() if iid in self.folder_rows})
        return [self.folder_groups[index] for index in indexes]

    def _selected_copy_stacks(self) -> list[CopyStack]:
        indexes = sorted({self.copy_rows[iid] for iid in self.folder_tree.selection() if iid in self.copy_rows})
        return [self.copy_stacks[index] for index in indexes]

    def _tidy_selected(self) -> None:
        groups, stacks = self._selected_folder_groups(), self._selected_copy_stacks()
        if not groups and not stacks:
            messagebox.showinfo("Folders", "Select a group or a pile-up (or one of its rows) first.")
            return
        self.merge_folder_groups(groups, stacks)

    def _keep_selected_folder(self) -> None:
        selection = [iid for iid in self.folder_tree.selection() if iid in self.folder_rows]
        if len(selection) != 1:
            messagebox.showinfo("Folders", "Select the one folder whose name you want to keep.")
            return
        index, name = self.folder_rows[selection[0]]
        group = self.folder_groups[index]
        if name == group.keep:
            return
        self.folder_groups[index] = group.with_keep(name)
        for member in group.names:
            self.folder_keep_choice[os.path.normcase(str(group.parent / member))] = name
        self._render_folder_groups()
        self.folder_tree.selection_set(f"group-{index}")

    def _open_selected_folder(self) -> None:
        selection = list(self.folder_tree.selection())
        if not selection:
            return
        iid = selection[0]
        if iid in self.folder_rows:
            index, name = self.folder_rows[iid]
            winshell.open_path(self.folder_groups[index].parent / name)
        elif iid in self.copy_rows:
            stack = self.copy_stacks[self.copy_rows[iid]]
            position = iid.rsplit("-", 1)[-1] if iid.count("-") == 2 else ""
            if position.isdigit():
                winshell.reveal(stack.members[int(position)])
            else:
                winshell.open_path(stack.folder)

    def _folder_menu(self, event: tk.Event) -> None:
        iid = self.folder_tree.identify_row(event.y)
        if iid in self.copy_rows:
            if iid not in self.folder_tree.selection():
                self.folder_tree.selection_set(iid)
            stack = self.copy_stacks[self.copy_rows[iid]]
            menu = tk.Menu(self.root, tearoff=False, background=self.colors["card"], foreground=self.colors["ink"],
                           activebackground=self.colors["selected"], activeforeground=self.colors["selected_ink"])
            menu.add_command(label="Show in Explorer", command=self._open_selected_folder)
            menu.add_separator()
            menu.add_command(label="Stack these copies", command=lambda: self.merge_folder_groups([], [stack]),
                             state="disabled" if self.busy else "normal")
            menu.tk_popup(event.x_root, event.y_root)
            return
        if not iid or iid not in self.folder_rows:
            return
        if iid not in self.folder_tree.selection():
            self.folder_tree.selection_set(iid)
        index, name = self.folder_rows[iid]
        group = self.folder_groups[index]
        menu = tk.Menu(self.root, tearoff=False, background=self.colors["card"], foreground=self.colors["ink"],
                       activebackground=self.colors["selected"], activeforeground=self.colors["selected_ink"])
        menu.add_command(label=f"Open “{name}”", command=self._open_selected_folder)
        menu.add_command(label="Keep this name", command=self._keep_selected_folder,
                         state="disabled" if name == group.keep else "normal")
        menu.add_separator()
        menu.add_command(label="Merge this group", command=lambda: self.merge_folder_groups([group]),
                         state="disabled" if self.busy else "normal")
        menu.tk_popup(event.x_root, event.y_root)

    def merge_folder_groups(self, groups: list[FolderGroup], stacks: list[CopyStack] | None = None) -> None:
        settings = self.settings
        stacks = list(stacks or [])
        if (not groups and not stacks) or self.busy or settings is None:
            return
        files = sum(group.files_to_move for group in groups) + sum(len(stack.moves()) for stack in stacks)
        folders = sum(len(group.others) for group in groups)
        lines = [f"•  {', '.join(group.others)}  →  {group.keep}" for group in groups[:8]]
        lines += [f"•  {stack.plain_name}: the newest of {len(stack.members)} keeps the name, "
                  f"{len(stack.older)} go to Older versions" for stack in stacks[:max(0, 10 - len(lines))]]
        hidden = len(groups) + len(stacks) - len(lines)
        if hidden > 0:
            lines.append(f"…and {hidden} more")
        what = []
        if groups:
            what.append(f"{folders} folder(s) will be folded in")
        if stacks:
            what.append(f"{len(stacks)} pile-up(s) will be stacked")
        if not messagebox.askyesno(
                "Tidy folders and copies",
                "\n".join(lines) + f"\n\n{files} item(s) will move: {' and '.join(what)}. "
                "Nothing is deleted except folders left empty, and you can undo this from Activity.\n\nGo ahead?"):
            return

        def work() -> tuple[str, list[PlannedMove], int, list[tuple[PlannedMove, str]]]:
            organizer = Organizer(settings)
            with self.fs_lock:
                batch_id, moves, removed = organizer.merge_folders((group.merge for group in groups), stacks)
            return batch_id, moves, removed, list(organizer.last_failures)

        self._start_task("Tidying folders and copies…", work, self._show_merge)

    def _show_merge(self, payload: object) -> None:
        batch_id, moves, removed, failures = payload  # type: ignore[misc]
        moved = [move for move in moves if move.note != "duplicate skipped"]
        status = f"Tidied folders and copies · {len(moved)} file(s) moved, {removed} empty folder(s) removed"
        if failures:
            status += f" · {len(failures)} couldn't be moved"
        self.status_var.set(status)
        actions: list[tuple[str, Callable[[], None]]] = []
        if moved:
            actions.append(("Undo", lambda: self.undo_batch(batch_id, confirm=False)))
            actions.append(("Open folder", lambda: winshell.open_path(moved[0].destination.parent)))
        self.toast.show(f"✓  {status}.", actions, duration_ms=12000)
        self._files_changed()
        if failures:
            lines = [f"{move.source.name}: {reason}" for move, reason in failures[:8]]
            messagebox.showwarning("Some files stayed put",
                                   "These files are probably open in another app:\n\n" + "\n".join(lines))

    def _files_changed(self) -> None:
        """Refresh every view that reads the history log or the sorted folders."""
        self.refresh_history()
        self.refresh_folders()
        self.insights_dirty = True
        if self._find_open():
            self.find_dialog.reload()  # type: ignore[union-attr]
        if self.current_page == "insights":
            self.refresh_insights()

    def refresh_insights(self) -> None:
        if self.settings is None:
            return
        try:
            insights = summarize(Organizer(self.settings).records())
        except OSError:
            return
        self.insights_dirty = False
        self.latest_insights = insights
        self.insight_vars["kept"].set(f"{insights.files_kept:,}")
        self.insight_vars["batches"].set(f"{insights.batches:,}")
        self.insight_vars["undone"].set(f"{insights.files_undone:,}")
        self.insight_vars["top"].set(insights.top_category)
        self.insight_since.configure(text=f"Keeping count since {insights.first_seen}." if insights.first_seen else
                                     "Organize something and your numbers will appear here.")
        for child in self.folder_list.winfo_children():
            child.destroy()
        home = Path.home()
        if not insights.top_folders:
            ttk.Label(self.folder_list, text="Nothing yet", style="CardMuted.TLabel").pack(anchor="w")
        for folder, count in insights.top_folders:
            row = ttk.Frame(self.folder_list, style="Card.TFrame")
            row.pack(fill="x", pady=2)
            link = ttk.Label(row, text=notifier.friendly_folder(Path(folder), home), style="Link.TLabel", cursor="hand2")
            link.pack(side="left")
            link.bind("<Button-1>", lambda event, path=folder: winshell.open_path(Path(path)))
            ttk.Label(row, text=f"{count:,} files", style="CardSmall.TLabel").pack(side="right")
        self.motion.tween("charts", 900, lambda t: self._redraw_charts(progress=t), ease=lambda t: t)

    def _schedule_chart_redraw(self) -> None:
        if self.closing:
            return
        if self.chart_job:
            self.root.after_cancel(self.chart_job)
        self.chart_job = self.root.after(120, self._redraw_charts)

    def _redraw_charts(self, progress: float = 1.0) -> None:
        if self.chart_job:  # a direct call replaces any pending one
            try:
                self.root.after_cancel(self.chart_job)
            except tk.TclError:
                pass
            self.chart_job = None
        insights = self.latest_insights
        if insights is None:
            return
        if progress >= 1 and self.motion.running("charts"):
            return  # the grow-in animation is still drawing
        draw_hbars(self.category_chart, insights.by_category.most_common(8), self.colors,
                   empty="Organize a few files to see this fill up", scale=self.scale, progress=progress)
        labels = []
        for key, value in insights.by_month:
            year, month = key.split("-")
            labels.append((time.strftime("%b", time.strptime(month, "%m")), value))
        draw_columns(self.month_chart, labels, self.colors, scale=self.scale, progress=progress)
        draw_hbars(self.classifier_chart, insights.by_classifier.most_common(4), self.colors, scale=self.scale,
                   progress=progress)

    # ----------------------------------------------------------------- rules
    def _refresh_rules(self) -> None:
        try:
            raw = config_store.read_raw(self.config_path)
        except (OSError, ValueError):
            return
        self.rules_raw = [rule for rule in raw.get("rules", []) if isinstance(rule, dict)]
        self.rules_tree.delete(*self.rules_tree.get_children())
        ordered = sorted(enumerate(self.rules_raw), key=lambda item: -int(item[1].get("priority", 50)))
        for position, (index, rule) in enumerate(ordered):
            self.rules_tree.insert("", tk.END, iid=f"rule-{index}", tags=("alternate",) if position % 2 else (), values=(
                rule.get("priority", 50), rule.get("name", ""), rule.get("destination", ""),
                ", ".join(rule.get("keywords", [])), ", ".join(rule.get("extensions", [])) or "any"))

    def _rule_dialog(self, rule: dict[str, Any] | None, skip_index: int | None) -> dict[str, Any] | None:
        if self.settings is None:
            return None
        taken = {str(item.get("name", "")) for index, item in enumerate(self.rules_raw) if index != skip_index}
        dialog = RuleDialog(self.root, self.colors, rule=rule, root_tokens=set(self.settings.locations),
                            default_root=self.settings.default_location, taken_names=taken)
        return dialog.result

    def _save_rules(self, rules: list[dict[str, Any]], message: str) -> None:
        try:
            config_store.save_rules(self.config_path, rules)
        except (OSError, ValueError) as exc:
            messagebox.showerror("Rules", str(exc))
            return
        self._invalidate_preview()
        self._load_config_from_entry(show_errors=True)
        self.toast.show(message, duration_ms=5000)

    def add_rule(self) -> None:
        result = self._rule_dialog(None, None)
        if result:
            rule = config_store.rule_to_raw(**result)
            self._save_rules([*self.rules_raw, rule], f"Added the “{rule['name']}” rule.")

    def _selected_rule_index(self) -> int | None:
        selection = self.rules_tree.selection()
        if not selection:
            messagebox.showinfo("Rules", "Select a rule first.")
            return None
        return int(selection[0].split("-", 1)[1])

    def edit_rule(self) -> None:
        index = self._selected_rule_index()
        if index is None:
            return
        result = self._rule_dialog(self.rules_raw[index], index)
        if result:
            rules = list(self.rules_raw)
            rules[index] = {**rules[index], **config_store.rule_to_raw(**result)}
            self._save_rules(rules, f"Updated the “{result['name']}” rule.")

    def delete_rule(self) -> None:
        index = self._selected_rule_index()
        if index is None:
            return
        name = self.rules_raw[index].get("name", "this rule")
        if messagebox.askyesno("Delete rule", f"Delete the “{name}” rule? Matching files will be sorted by type instead."):
            self._save_rules([rule for position, rule in enumerate(self.rules_raw) if position != index],
                             f"Deleted the “{name}” rule.")

    def explain_file(self) -> None:
        if self.busy or self.settings is None:
            return
        selected = filedialog.askopenfilename(title="Choose a file to try", initialdir=str(Path.home() / "Downloads"))
        if not selected:
            return
        settings = self.settings
        path = Path(selected)
        self._start_task(f"Looking at {path.name}…", lambda: Organizer(settings).explain(path), self._show_explained)

    def _show_explained(self, payload: object) -> None:
        if not isinstance(payload, PlannedMove):
            return
        self.explained = payload
        info = payload.classification
        lines = [
            f"{payload.source.name}",
            f"Category:  {info.category}  ({format_confidence(info.confidence)}, {info.source})",
            f"Would go to:  {payload.destination.parent}",
            f"Why:  {info.reason}",
        ]
        if payload.note:
            lines.append(f"Note:  {payload.note}")
        self.try_result.configure(text="\n".join(lines), foreground=self.colors["ink"])
        self.try_folder_button.grid()
        self.status_var.set(f"Tried {payload.source.name} — nothing was moved")

    def _preview_explained_folder(self) -> None:
        if self.explained is not None:
            self.open_folder_request(str(self.explained.source.parent))

    # -------------------------------------------------------------- settings
    def _load_settings_form(self) -> None:
        try:
            raw = config_store.read_raw(self.config_path)
        except (OSError, ValueError):
            return
        self.loading_form = True
        try:
            v = self.s_vars
            self.inbox_items = [str(item) for item in raw.get("inbox_folders", [])]
            self.inbox_list.delete(0, tk.END)
            for item in self.inbox_items:
                self.inbox_list.insert(tk.END, item)
            v["library"].set(str(raw.get("library_root", "")))
            v["duplicate"].set(DUPLICATE_CHOICES.get(str(raw.get("on_duplicate", "separate")).casefold(),
                                                     DUPLICATE_CHOICES["separate"]))
            confidence = int(round(float(raw.get("minimum_confidence", 0.0)) * 100))
            v["confidence"].set(confidence)
            self.confidence_scale.set(confidence)
            v["review"].set(str(raw.get("review_location", "{Library}\\Review\\{category}")))
            v["recursive"].set(bool(raw.get("recursive", False)))
            v["hidden"].set(bool(raw.get("include_hidden", False)))
            v["cleanup"].set(bool(raw.get("cleanup_empty_folders", False)))
            v["versions"].set(str(raw.get("on_name_clash", "versions")).casefold() == "versions")
            v["min_age"].set(str(raw.get("minimum_age_seconds", 10)))
            v["interval"].set(str(raw.get("scan_interval_seconds", 15)))
            v["ignored_ext"].set(", ".join(str(item) for item in raw.get("ignored_extensions", [])))
            v["patterns"].set(", ".join(str(item) for item in raw.get("ignore_patterns", [])))
            notifications = raw.get("notifications", {}) if isinstance(raw.get("notifications"), dict) else {}
            v["notify"].set(bool(notifications.get("enabled", True)))
            v["notify_max"].set(str(notifications.get("max_files", 5)))
            gemini = raw.get("gemini", {}) if isinstance(raw.get("gemini"), dict) else {}
            v["gemini"].set(bool(gemini.get("enabled", True)))
            v["model"].set(str(gemini.get("model", "gemini-3.6-flash")))
            claude = raw.get("claude", {}) if isinstance(raw.get("claude"), dict) else {}
            v["claude_model"].set(str(claude.get("model", "claude-opus-5-5")))
            v["ai"].set(AI_CHOICES.get(str(raw.get("ai_provider", "gemini")).casefold(), AI_CHOICES["gemini"]))
            v["g_images"].set(bool(gemini.get("send_images", True)))
            v["g_pdf"].set(bool(gemini.get("send_pdf_files", True)))
            v["g_text"].set(bool(gemini.get("send_document_text", True)))
            v["g_subfolder"].set(bool(gemini.get("suggest_subfolder", False)))
            v["g_reuse"].set(bool(gemini.get("reuse_similar_folders", True)))
            v["g_titles"].set(bool(gemini.get("describe_generic_names", True)))
            store = raw.get("storage", {}) if isinstance(raw.get("storage"), dict) else {}
            v["st_alerts"].set(bool(store.get("alerts", True)))
            v["st_low"].set(str(store.get("low_space_percent", 10)))
            v["st_weekly"].set(bool(store.get("weekly_check", True)))
            v["st_auto"].set(bool(store.get("auto_clean", False)))
            v["st_photos"].set(bool(store.get("similar_photos", True)))
            v["st_folders"].set(bool(store.get("duplicate_folders", True)))
            v["st_mindup"].set(str(store.get("min_duplicate_kb", 1024)))
            v["st_cloud_folder"].set(str(store.get("cloud_folder", "Smart File Organizer")))
            v["st_cloud_mb"].set(str(store.get("cloud_min_mb", 50)))
            v["st_cloud_days"].set(str(store.get("cloud_untouched_days", 180)))
            try:
                plan = TidySchedule.from_raw(raw.get("schedule"))
            except ValueError:
                plan = TidySchedule()
            v["sch_on"].set(plan.enabled)
            v["sch_times"].set(", ".join(plan.times))
            v["sch_catch"].set(plan.catch_up)
            for index in range(len(DAY_NAMES)):
                v[f"sch_day{index}"].set(index in plan.days)
            self.exclude_items = [str(item) for item in store.get("exclude", []) if str(item).strip()]
            self.exclude_list.delete(0, tk.END)
            for item in self.exclude_items:
                self.exclude_list.insert(tk.END, item)
            try:
                self.cloud_settings_label.configure(text=self._cloud_status())
            except Exception:  # never let a damaged sign-in file stop the settings page
                self.cloud_settings_label.configure(text="")
            self._show_ai_key_state()
        finally:
            self.loading_form = False
        self._set_settings_dirty(False)

    def _mark_settings_dirty(self) -> None:
        if not self.loading_form:
            self._set_settings_dirty(True)

    def _set_settings_dirty(self, dirty: bool) -> None:
        self.settings_dirty = dirty
        state = "normal" if dirty else "disabled"
        self.save_button.configure(state=state)
        self.revert_button.configure(state=state)
        self.settings_dirty_label.configure(text="● Unsaved changes" if dirty else "All changes saved")

    def _add_inbox(self) -> None:
        selected = filedialog.askdirectory(title="Add an inbox folder", initialdir=str(Path.home()))
        if selected:
            value = str(Path(selected))
            if value.casefold() not in [item.casefold() for item in self.inbox_items]:
                self.inbox_items.append(value)
                self.inbox_list.insert(tk.END, value)
                self._mark_settings_dirty()

    def _remove_inbox(self) -> None:
        selection = self.inbox_list.curselection()
        if not selection:
            return
        index = selection[0]
        self.inbox_list.delete(index)
        del self.inbox_items[index]
        self._mark_settings_dirty()

    def _choose_library(self) -> None:
        selected = filedialog.askdirectory(title="Choose the library folder", initialdir=str(Path.home()))
        if selected:
            self.s_vars["library"].set(str(Path(selected)))

    def _collect_settings_raw(self) -> dict[str, Any]:
        v = self.s_vars
        raw = config_store.read_raw(self.config_path)

        def whole(key: str, label: str, minimum: int) -> int:
            try:
                number = int(str(v[key].get()).strip())
            except ValueError:
                raise ValueError(f"{label} must be a whole number") from None
            if number < minimum:
                raise ValueError(f"{label} must be {minimum} or more")
            return number

        if not self.inbox_items:
            raise ValueError("Add at least one inbox folder")
        raw["inbox_folders"] = list(self.inbox_items)
        library = str(v["library"].get()).strip()
        if not library:
            raise ValueError("Choose a library folder")
        if library != raw.get("library_root"):
            raw["library_root"] = library
            if isinstance(raw.get("locations"), dict) and "Library" in raw["locations"]:
                raw["locations"]["Library"] = library
        chosen = str(v["duplicate"].get())
        raw["on_duplicate"] = next((key for key, label in DUPLICATE_CHOICES.items() if label == chosen), "separate")
        raw["minimum_confidence"] = round(int(v["confidence"].get()) / 100, 2)
        raw["review_location"] = str(v["review"].get()).strip() or "{Library}\\Review\\{category}"
        raw["recursive"] = bool(v["recursive"].get())
        raw["include_hidden"] = bool(v["hidden"].get())
        raw["cleanup_empty_folders"] = bool(v["cleanup"].get())
        raw["on_name_clash"] = "versions" if v["versions"].get() else "number"
        raw["minimum_age_seconds"] = whole("min_age", "Wait before sorting", 0)
        raw["scan_interval_seconds"] = whole("interval", "Auto-tidy interval", 2)
        raw["ignored_extensions"] = sorted(parse_extensions(str(v["ignored_ext"].get())))
        raw["ignore_patterns"] = split_list(str(v["patterns"].get()))
        notifications = raw.get("notifications", {}) if isinstance(raw.get("notifications"), dict) else {}
        raw["notifications"] = {**notifications, "enabled": bool(v["notify"].get()),
                                "max_files": whole("notify_max", "Files per notification", 1)}
        chosen_ai = str(v["ai"].get())
        raw["ai_provider"] = next((key for key, label in AI_CHOICES.items() if label == chosen_ai), "gemini")
        claude = raw.get("claude", {}) if isinstance(raw.get("claude"), dict) else {}
        raw["claude"] = {**claude, "model": str(v["claude_model"].get()).strip() or "claude-opus-5-5"}
        gemini = raw.get("gemini", {}) if isinstance(raw.get("gemini"), dict) else {}
        raw["gemini"] = {**gemini, "enabled": bool(v["gemini"].get()),
                         "model": str(v["model"].get()).strip() or "gemini-3.6-flash",
                         "send_images": bool(v["g_images"].get()), "send_pdf_files": bool(v["g_pdf"].get()),
                         "send_document_text": bool(v["g_text"].get()),
                         "suggest_subfolder": bool(v["g_subfolder"].get()),
                         "reuse_similar_folders": bool(v["g_reuse"].get()),
                         "describe_generic_names": bool(v["g_titles"].get())}
        store = raw.get("storage", {}) if isinstance(raw.get("storage"), dict) else {}
        folder = str(v["st_cloud_folder"].get()).strip().strip("/\\") or "Smart File Organizer"
        if any(character in folder for character in '<>:"|?*\\/'):
            raise ValueError("The Google Drive folder must be a plain folder name")
        raw["storage"] = {**store, "alerts": bool(v["st_alerts"].get()),
                          "low_space_percent": min(50, whole("st_low", "Low space percentage", 1)),
                          "weekly_check": bool(v["st_weekly"].get()), "auto_clean": bool(v["st_auto"].get()),
                          "similar_photos": bool(v["st_photos"].get()),
                          "duplicate_folders": bool(v["st_folders"].get()),
                          "min_duplicate_kb": whole("st_mindup", "Smallest duplicate size", 1),
                          "exclude": list(self.exclude_items), "cloud_folder": folder,
                          "cloud_min_mb": whole("st_cloud_mb", "Google Drive size", 1),
                          "cloud_untouched_days": whole("st_cloud_days", "Google Drive days", 0)}
        days = tuple(index for index in range(len(DAY_NAMES)) if v[f"sch_day{index}"].get())
        if not days:
            raise ValueError("Pick at least one day for the scheduled tidy")
        raw["schedule"] = TidySchedule(enabled=bool(v["sch_on"].get()), days=days,
                                       times=parse_times(str(v["sch_times"].get())),
                                       catch_up=bool(v["sch_catch"].get())).to_raw()
        return raw

    def _add_exclude(self) -> None:
        selected = filedialog.askdirectory(title="Never offer files from this folder", initialdir=str(Path.home()))
        if selected:
            value = str(Path(selected))
            if value.casefold() not in [item.casefold() for item in self.exclude_items]:
                self.exclude_items.append(value)
                self.exclude_list.insert(tk.END, value)
                self._mark_settings_dirty()

    def _remove_exclude(self) -> None:
        selection = self.exclude_list.curselection()
        if not selection:
            return
        index = selection[0]
        self.exclude_list.delete(index)
        del self.exclude_items[index]
        self._mark_settings_dirty()

    def save_settings(self) -> None:
        try:
            raw = self._collect_settings_raw()
            plan = TidySchedule.from_raw(raw["schedule"])
            turning_on = plan.enabled and not (self.settings is not None and self.settings.schedule.enabled)
            stop_auto_tidy = False
            if turning_on:
                proceed, stop_auto_tidy = self._confirm_schedule(plan, len(raw["inbox_folders"]))
                if not proceed:
                    return
            config_store.save_raw(self.config_path, raw)
        except (OSError, ValueError, KeyError) as exc:
            messagebox.showerror("Couldn't save settings", str(exc))
            return
        self._set_settings_dirty(False)
        self._invalidate_preview()
        self._load_config_from_entry(show_errors=True, reset_controls=True)
        if stop_auto_tidy:
            self._set_auto_tidy(False)
        if turning_on:
            self.toast.show(f"✓  Saved. Your inbox folders will be sorted {plan.describe()}.", duration_ms=6000)
            return
        self.toast.show("✓  Settings saved. A backup of the previous file was kept as config.json.bak.", duration_ms=6000)

    def _toggle_explorer_menu(self) -> None:
        enabled = bool(self.explorer_var.get())
        try:
            explorer.register() if enabled else explorer.unregister()
        except OSError as exc:
            self.explorer_var.set(not enabled)
            messagebox.showerror("Explorer menu", str(exc))
            return
        self.toast.show("Right-click files in Explorer: Smart File Organizer › Sort now or Preview." if enabled else
                        "Smart File Organizer is off Explorer's right-click menu.", duration_ms=6000)

    def _toggle_startup(self) -> None:
        enabled = bool(self.startup_var.get())
        try:
            winshell.set_startup(enabled)
        except OSError as exc:
            self.startup_var.set(not enabled)
            messagebox.showerror("Open at sign-in", str(exc))
            return
        self.toast.show("Smart File Organizer will open when you sign in." if enabled else
                        "Smart File Organizer won't open at sign-in anymore.", duration_ms=5000)

    # ----------------------------------------------------------- auto-tidy
    def _set_auto_tidy(self, enabled: bool, *, confirm: bool = True) -> None:
        paused = self.paused_until > 0
        self.paused_until = 0.0
        running = self.auto_tidy is not None and self.auto_tidy.running
        if enabled == running and not paused:
            self.auto_tidy_var.set(running)
            return
        if enabled and paused:
            self._start_auto_tidy()
            self.toast.show("Auto-tidy is back on.", duration_ms=4000)
            return
        if enabled:
            if self.settings is None:
                self.auto_tidy_var.set(False)
                return
            if confirm and not messagebox.askyesno(
                    "Turn on auto-tidy",
                    f"Auto-tidy checks your {len(self.settings.inbox_folders)} inbox folder(s) every "
                    f"{self.settings.scan_interval_seconds} seconds and moves settled files straight away — "
                    "including files that are already there.\n\nEvery batch shows up in Activity and can be undone. "
                    "Turn it on?"):
                self.auto_tidy_var.set(False)
                return
            self._start_auto_tidy()
            self.toast.show("Auto-tidy is on. New files will find their homes by themselves.", duration_ms=5000)
        else:
            if self.auto_tidy is not None:
                self.auto_tidy.stop()
            self.auto_tidy = None
            self.status_var.set("Auto-tidy is off")
        self.auto_tidy_var.set(enabled)
        self.ui_state.auto_tidy = enabled
        save_state(self.state_file, self.ui_state)
        self._refresh_auto_pill()

    def _start_auto_tidy(self) -> None:
        if self.settings is None:
            return
        self.auto_tidy = AutoTidy(self.settings, self.auto_queue.put, lock=self.fs_lock)
        self.auto_tidy.start()
        self.auto_tidy_var.set(True)
        self._refresh_auto_pill()

    def pause_auto_tidy(self, seconds: int = 3600) -> None:
        """Stop sorting for a while (from the tray); it comes back on by itself."""
        if self.auto_tidy is None or not self.auto_tidy.running:
            return
        self.auto_tidy.stop()
        self.auto_tidy = None
        self.paused_until = time.time() + seconds
        self.status_var.set(f"Auto-tidy paused until {time.strftime('%H:%M', time.localtime(self.paused_until))}")
        self._refresh_auto_pill()
        self._sync_tray()

    def _refresh_auto_pill(self) -> None:
        running = self.auto_tidy is not None and self.auto_tidy.running
        if self.paused_until > 0 and not running:
            back = time.strftime("%H:%M", time.localtime(self.paused_until))
            self.auto_pill_var.set(f"◐  Auto-tidy paused until {back}")
            self.sidebar.set_auto(False, "Auto-tidy paused", f"Back on at {back} · click to resume now")
            return
        if running and self.auto_tidy is not None:
            wait = self.auto_tidy.seconds_until_next()
            title = f"Auto-tidy on · {'checking…' if wait == 0 else f'next in {wait}s'}"
            self.auto_pill_var.set(f"●  {title}")
            detail = self.last_auto_round or "Watching your inbox folders"
        else:
            title = "Auto-tidy is off"
            self.auto_pill_var.set(f"○  {title}")
            next_tidy = self._next_tidy()
            detail = f"Next tidy {next_tidy}" if next_tidy else "Click to sort new files automatically"
        self.sidebar.set_auto(running, title, detail)

    def _handle_auto_round(self, result: TidyRound) -> None:
        who = "Scheduled tidy" if result.scheduled else "Auto-tidy"
        again = "at the next scheduled tidy" if result.scheduled else "later"
        if result.scheduled:
            self._record_schedule_run(self._scheduled_note(result))
        for failed, reason in result.failures:
            log.warning("%s couldn't move %s (%s); will retry", who, failed.source, reason)
        if result.moves:
            log.info("%s batch %s moved %d file(s)", who, result.batch_id, len(result.moves))
        if result.error:
            log.error("%s round failed: %s", who, result.error)
            self.last_auto_round = f"Last check hit a problem: {result.error[:80]}"
            self.status_var.set(f"{who} problem: {result.error}")
            return
        moved = [move for move in result.moves if move.note != "duplicate skipped"]
        if not moved:
            if result.failures:
                self.status_var.set(f"{who} will try {len(result.failures)} file(s) again {again} — "
                                    "they're open in another program or busy")
            elif result.skipped:
                names = ", ".join(path.name for path, _ in result.skipped[:2])
                self.status_var.set(f"{who} left {names} alone — it couldn't be read (details in the app log)")
            elif result.scheduled:
                self.status_var.set("Scheduled tidy found nothing new to sort")
            return
        if self.settings is not None:
            self._notify_moves(moved, self.settings)
        self.last_auto_round = f"Last sorted {len(moved)} file(s) at {time.strftime('%H:%M')}"
        status = f"{who} sorted {len(moved)} file(s)"
        if result.failures:
            status += f" · {len(result.failures)} busy file(s) will be retried {again}"
        self.status_var.set(status)
        actions: list[tuple[str, Callable[[], None]]] = []
        if moved and result.batch_id:
            batch_id = result.batch_id
            actions.append(("Undo", lambda: self.undo_batch(batch_id, confirm=False)))
            actions.append(("Open folder", lambda: winshell.open_path(moved[0].destination.parent)))
        names = ", ".join(move.source.name for move in moved[:2]) + ("…" if len(moved) > 2 else "")
        self.toast.show(f"✓  {who} sorted {names}", actions, duration_ms=10000)
        self._files_changed()

    # -------------------------------------------------------- scheduled tidy
    def _next_tidy(self, now: datetime | None = None) -> str:
        """When the next scheduled tidy is, in words; empty while there's no schedule."""
        plan = self.settings.schedule if self.settings is not None else None
        if plan is None or not plan.enabled:
            return ""
        moment = now or datetime.now()
        slot = next_slot(plan, moment)
        return describe_moment(slot, moment) if slot is not None else ""

    def _schedule_running(self) -> bool:
        return self.schedule_worker is not None and self.schedule_worker.is_alive()

    def _refresh_schedule_status(self) -> None:
        """Update the Settings line and the sidebar, when what they say has changed."""
        now = datetime.now()
        next_tidy = self._next_tidy(now)
        parts = [f"Next: {next_tidy}"] if next_tidy else []
        last = parse_moment(self.ui_state.schedule_last_run)
        if last is not None:
            note = self.ui_state.schedule_last_note
            parts.append(f"Last: {describe_moment(last, now)}" + (f", {note}" if note else ""))
        line = "   ·   ".join(parts) or "Off for now. Switch it on, choose your days and times, then save."
        if self._schedule_running():
            line = "Tidying your inbox folders now…"
        elif next_tidy and ((self.auto_tidy is not None and self.auto_tidy.running) or self.paused_until > 0):
            line += "\nAuto-tidy is on too, so new files are sorted as they arrive and the schedule has little left to do."
        elif next_tidy and not self.startup_var.get():
            line += "\nThe app has to be running at these times, and it doesn't open at sign-in. You can change that under App, below."
        if line != self.schedule_line:
            self.schedule_line = line
            self.schedule_status_var.set(line)
            self._refresh_auto_pill()

    def _mark_schedule_handled(self, moment: datetime) -> None:
        self.ui_state.schedule_handled = moment.isoformat(timespec="seconds")
        save_state(self.state_file, self.ui_state)

    def _record_schedule_run(self, note: str) -> None:
        self.ui_state.schedule_last_run = datetime.now().isoformat(timespec="seconds")
        self.ui_state.schedule_last_note = note
        save_state(self.state_file, self.ui_state)
        self._refresh_schedule_status()

    @staticmethod
    def _scheduled_note(result: TidyRound) -> str:
        moved = sum(move.note != "duplicate skipped" for move in result.moves)
        busy = len(result.failures)
        if result.error:
            return "it hit a problem (details in the app log)"
        if moved:
            return f"sorted {moved} file{'' if moved == 1 else 's'}" + (f", {busy} busy" if busy else "")
        return f"{busy} busy file{'' if busy == 1 else 's'} left for next time" if busy else "nothing new to sort"

    def _confirm_schedule(self, plan: TidySchedule, folders: int) -> tuple[bool, bool]:
        """Ask before the schedule starts moving files: (go ahead, turn auto-tidy off)."""
        if (self.auto_tidy is not None and self.auto_tidy.running) or self.paused_until > 0:
            answer = messagebox.askyesnocancel(
                "Auto-tidy is on too",
                f"Auto-tidy already sorts new files as they arrive, so a schedule would have little left to do.\n\n"
                f"Sort only {plan.describe()} from now on?\n\n"
                "Yes: turn auto-tidy off and use the schedule.\nNo: keep auto-tidy on as well.")
            return answer is not None, answer is True
        return messagebox.askyesno(
            "Turn on scheduled tidy",
            f"Your {folders} inbox folder(s) will be sorted {plan.describe()}, including files that are already "
            "there.\n\nEvery batch shows up in Activity and can be undone. Turn it on?"), False

    def _schedule_tick(self, now: datetime | None = None) -> None:
        """Start the scheduled tidy when one is due."""
        plan = self.settings.schedule if self.settings is not None else None
        if plan is None or not plan.enabled:
            return
        moment = now or datetime.now()
        handled = parse_moment(self.ui_state.schedule_handled)
        if handled is None or handled > moment + CLOCK_SLIP:
            self._mark_schedule_handled(moment)  # first look at this schedule, or the clock was wound back
            return
        decision = decide(plan, handled, moment)
        if decision == SKIP:
            log.info("Missed a scheduled tidy while the app wasn't running; catching up is off")
            self._mark_schedule_handled(moment)
        elif decision == RUN and not self.busy and self.paused_until <= 0 and not self._schedule_running():
            # Busy or paused: it stays due, and runs as soon as that's over.
            self._mark_schedule_handled(moment)
            self.run_scheduled_tidy()

    def run_scheduled_tidy(self) -> bool:
        """Sort the inbox folders once. Returns False when something else is using them."""
        if self.settings is None or self.busy or self._schedule_running():
            return False
        if self.auto_tidy is not None and self.auto_tidy.running:
            self.auto_tidy.poke()  # one sorter at a time; auto-tidy is already on the job
            self.status_var.set("Checking your inbox folders now…")
            self._record_schedule_run("auto-tidy checked")
            return True
        settings = self.settings
        self.status_var.set("Tidying your inbox folders…")
        self.schedule_worker = threading.Thread(
            target=lambda: self.auto_queue.put(tidy_once(settings, lock=self.fs_lock)),
            name="scheduled-tidy", daemon=True)
        self.schedule_worker.start()
        self._refresh_schedule_status()
        return True

    def _tidy_now(self) -> None:
        if self.settings is None:
            return
        running = self.auto_tidy is not None and self.auto_tidy.running
        if not running and not messagebox.askyesno(
                "Tidy now", f"Sort the files in your {len(self.settings.inbox_folders)} inbox folder(s) now, "
                            "without a preview?\n\nThe batch shows up in Activity and can be undone."):
            return
        self.run_scheduled_tidy()

    def show_schedule_settings(self) -> None:
        self._bring_to_front()
        self._show_page("settings")
        self.settings_scroller.canvas.yview_moveto(0)  # the section is near the top

    # ---------------------------------------------------------------- about
    def _about_targets(self) -> dict[str, Path]:
        data_dir = self.config_path.parent
        targets = {"Settings file": self.config_path, "App data folder": data_dir,
                   "App log": applog.log_dir(data_dir)}
        if self.settings is not None:
            targets["History log"] = self.settings.log_file
        return targets

    def _open_about_path(self, name: str) -> None:
        path = self._about_targets().get(name)
        if path is None:
            return
        if not path.exists():
            messagebox.showinfo("Not there yet", f"This file doesn't exist yet:\n{path}")
            return
        if path.is_file():
            winshell.reveal(path)
        else:
            winshell.open_path(path)

    def _refresh_about(self) -> None:
        for name, path in self._about_targets().items():
            self.about_paths[name].configure(text=shorten_path(str(path)) + ("" if path.exists() else "   (not created yet)"))
        for child in self.health_frame.winfo_children():
            child.destroy()
        checks: list[tuple[str, str]] = []
        if self.settings is None:
            checks.append(("bad", "Settings file could not be loaded — fix it under Settings › Settings file"))
        else:
            checks.append(("good", f"Settings loaded with {len(self.settings.rules)} custom rule(s)"))
            for folder in self.settings.inbox_folders:
                checks.append(("good", f"Inbox ready: {shorten_path(str(folder))}") if folder.is_dir() else
                              ("warn", f"Inbox not found, skipped: {shorten_path(str(folder))}"))
            gemini = self.settings.gemini
            ai_name, ai_model, ai_key = ai_service(self.settings)
            if not gemini.enabled:
                checks.append(("off", f"{ai_name} is off — sorting uses your rules and file types"))
            elif os.environ.get(ai_key):
                checks.append(("good", f"{ai_name} ready ({ai_model})"))
            else:
                checks.append(("warn", f"{ai_name} is on but {ai_key} is not set"))
            failure = classifier_module.last_ai_failure
            if gemini.enabled and failure is not None:
                when, service, why = failure
                checks.append(("warn", f"{service} couldn't be used at {time.strftime('%H:%M', time.localtime(when))}, "
                                       f"so files were sorted by your rules and file types — {why}"[:170]))
            checks.append(("good" if self.settings.notifications.enabled else "off",
                           "Notifications are " + ("on" if self.settings.notifications.enabled else "off")))
            if gemini.enabled and gemini.suggest_subfolder:
                checks.append(("good", "New files reuse look-alike folders instead of making twins")
                              if gemini.reuse_similar_folders else
                              ("off", f"Look-alike folder reuse is off — {ai_name} may make twin folders"))
            if self.folder_groups:
                checks.append(("warn", f"{len(self.folder_groups)} set(s) of look-alike folders — "
                                       "merge them on the Folders page"))
            checks.append(("good", "Re-downloads replace the older version, which is kept in Older versions")
                          if self.settings.on_name_clash == "versions" else
                          ("off", "Re-downloads get a number, e.g. Report (1).docx"))
            if self.copy_stacks:
                checks.append(("warn", f"{len(self.copy_stacks)} pile-up(s) of numbered copies — "
                                       "stack them on the Folders page"))
            if gemini.enabled and gemini.describe_generic_names:
                checks.append(("good", "Files with meaningless names get a short description"))
            options = self.settings.storage
            for warning in self.space_warnings:
                checks.append(("warn", f"{warning} — see Storage › Suggestions"))
            checks.append(("good", "Low-space alerts are on") if options.alerts else
                          ("off", "Low-space alerts are off"))
            if options.auto_clean:
                checks.append(("good", "Temporary files and crash reports are cleared once a week"))
            elif options.weekly_check:
                checks.append(("good", "Junk is checked once a week (nothing is cleared without you)"))
            try:
                cloud_line = self._cloud_status()
                checks.append(("good" if self.cloud_target_set() else "off", cloud_line))
            except Exception:  # a damaged sign-in file must not break the health check
                checks.append(("warn", "Google Drive sign-in can't be read — connect it again"))
        running = self.auto_tidy is not None and self.auto_tidy.running
        checks.append(("good" if running else "off", "Auto-tidy is " + ("on" if running else "off")))
        next_tidy = self._next_tidy()
        if next_tidy and not winshell.startup_enabled():
            checks.append(("warn", f"Scheduled tidy is on (next {next_tidy}), but only runs while the app is open "
                                   "— turn on opening at sign-in"))
        else:
            checks.append(("good", f"Scheduled tidy is on — next {next_tidy}") if next_tidy else
                          ("off", "Scheduled tidy is off"))
        if self.tray is not None and self.tray.available:
            checks.append(("good", "In the notification area — closing the window keeps it running"
                           if self.ui_state.close_to_tray else "In the notification area"))
        elif self.tray is not None:
            checks.append(("warn", "Waiting for the taskbar to show the tray icon — closing the window "
                                   "minimizes it meanwhile" if self.ui_state.close_to_tray else
                           "Waiting for the taskbar to show the tray icon"))
        startup = winshell.startup_enabled()
        self.startup_var.set(startup)
        checks.append(("good" if startup else "off", "Opens at sign-in" if startup else "Doesn't open at sign-in"))
        menu = explorer.registered()
        self.explorer_var.set(menu)
        checks.append(("good" if menu else "off", "On Explorer's right-click menu for files and folders" if menu else
                       "Not on Explorer's right-click menu (turn it on in Settings)"))
        tones = {"good": "good", "warn": "warn", "bad": "failed_ink", "off": "faint"}
        for index, (kind, text) in enumerate(checks):
            glyph, family = icon(kind)
            tk.Label(self.health_frame, text=glyph, font=(family, 11), background=self.colors["card"],
                     foreground=self.colors[tones[kind]], width=2).grid(row=index, column=0, sticky="w",
                                                                         padx=(0, self.px(6)))
            tk.Label(self.health_frame, text=text, font=(FONT, 10), background=self.colors["card"],
                     foreground=self.colors["ink"], anchor="w").grid(row=index, column=1, sticky="w", pady=1)

    # ----------------------------------------------------------- background
    def _tick(self) -> None:
        if self.tick_id:
            try:
                self.root.after_cancel(self.tick_id)  # keep a single loop if called directly
            except tk.TclError:
                pass
        self.tick_count += 1
        try:
            self._tick_work()
        finally:
            # One bad round must never stop auto-tidy results, the tray or
            # Explorer hand-offs from being handled for the rest of the day.
            if not self.closing:
                self.tick_id = self.root.after(500, self._tick)

    def _tick_work(self) -> None:
        try:
            while True:
                self._handle_auto_round(self.auto_queue.get_nowait())
        except queue.Empty:
            pass
        if self.paused_until and time.time() >= self.paused_until:
            self.paused_until = 0.0
            self._start_auto_tidy()
            self.status_var.set("Auto-tidy is back on after its pause")
        if self.watch_storage and time.time() - self.space_last_watch >= 600:
            self.storage_watch_tick()
        if self.tick_count % 2 == 0:
            if self.auto_tidy is not None:
                self._refresh_auto_pill()
            self._sync_tray()
            if self.handoff_dir is not None:
                for _ in range(20):  # a burst of right-clicks; the rest wait for the next tick
                    request = winshell.take_handoff(self.handoff_dir)
                    if request is None:
                        break
                    self._handle_handoff(request)
            self._serve_explorer_requests()
            self._refresh_schedule_status()
            if time.monotonic() >= self.schedule_ready_at:
                self._schedule_tick()

    def _handle_handoff(self, request: dict[str, object]) -> None:
        """A request a second launch left for this window (a folder, files from Explorer)."""
        action, files = str(request.get("explorer") or ""), request.get("files")
        if action and isinstance(files, list):
            self.explorer_request(action, [str(item) for item in files if isinstance(item, str)])
            return
        folder = str(request.get("folder") or "")
        if folder:
            self.open_folder_request(folder)
        elif request.get("show", True):
            self._bring_to_front()

    def _notify_moves(self, moves: list[PlannedMove], settings: Settings) -> None:
        if not settings.notifications.enabled:
            return
        moved = [move for move in moves if move.note != "duplicate skipped"]
        if not moved:
            return
        home = Path.home()
        limit = settings.notifications.max_files
        if len(moved) == 1:
            item = moved[0]
            title = "Smart Sorter"
            message = f"Moved {item.source.name}\n-> {notifier.friendly_folder(item.destination.parent, home)}"
        else:
            lines = [
                f"{item.source.name} -> {notifier.friendly_folder(item.destination.parent, home)}"
                for item in moved[:limit]
            ]
            if len(moved) > limit:
                lines.append(f"...and {len(moved) - limit} more")
            title = f"Smart Sorter - {len(moved)} files sorted"
            message = "\n".join(lines)
        threading.Thread(target=notifier.notify, args=(title, message),
                         kwargs={"open_folder": moved[0].destination.parent}, name="notify", daemon=True).start()

    def _start_task(self, label: str, work: Callable[[], object], on_success: Callable[[object], None], *,
                    cancellable: bool = False) -> None:
        if self.worker and self.worker.is_alive():
            return
        self.status_var.set(label)
        self.success_handler = on_success
        self._set_busy(True, cancellable=cancellable)

        def runner() -> None:
            try:
                self.queue.put(("ok", work()))
            except Exception as exc:  # The UI thread will show the specific error.
                self.queue.put(("error", exc))

        self.worker = threading.Thread(target=runner, daemon=False)
        self.worker.start()
        self.root.after(80, self._drain_queue)

    def cancel_task(self) -> None:
        if self.busy:
            self.cancel_event.set()
            self.status_var.set("Stopping…")

    def _drain_queue(self) -> None:
        if self.closing:
            return
        finished: tuple[str, object] | None = None
        try:
            while True:
                state, payload = self.queue.get_nowait()
                if state == "progress":
                    done, total, label = payload  # type: ignore[misc]
                    if total:
                        self.progress.configure(mode="determinate", maximum=max(1, total), value=done)
                        self.status_var.set(f"{label}  ({min(done + 1, total)} of {total})")
                    continue
                finished = (state, payload)
                break
        except queue.Empty:
            pass
        if finished is None:
            if self.worker and self.worker.is_alive():
                self.root.after(80, self._drain_queue)
            return

        state, payload = finished
        self.worker = None
        self._set_busy(False)
        if state == "error":
            if isinstance(payload, ScanCancelled):
                self.status_var.set("Scan cancelled — nothing was changed")
                return
            if isinstance(payload, BaseException):
                log.error("Task failed: %s", payload, exc_info=(type(payload), payload, payload.__traceback__))
            self.status_var.set("Ready")
            messagebox.showerror("Smart File Organizer", str(payload))
            return
        if self.success_handler:
            self.success_handler(payload)
        self.success_handler = None

    def _set_busy(self, busy: bool, *, cancellable: bool = False) -> None:
        self.busy = busy
        state = "disabled" if busy else "normal"
        for widget in self.input_widgets:
            try:
                widget.configure(state=("readonly" if isinstance(widget, ttk.Combobox) and widget is not self.folder_box
                                        and not busy else state))
            except tk.TclError:
                continue
        if busy:
            self.progress.grid()
            self.progress.configure(mode="indeterminate", value=0)
            self.progress.start(12)
            if cancellable:
                self.cancel_button.grid()
        else:
            self.progress.stop()
            self.progress.configure(mode="determinate", value=0)
            self.progress.grid_remove()
            self.cancel_button.grid_remove()
        for button in (self.preview_button, self.undo_button, self.try_button):
            button.configure(state=state)
        if busy:
            self.apply_button.configure(state="disabled")
        else:
            self._update_selection()
        self._sync_storage_controls()  # another task finishing must not re-enable clean-up mid-scan

    def _session_ending(self) -> None:
        """Windows is about to close the app (sign-out, or setup upgrading it).

        Save now, and let the close that follows go through without asking —
        a question nobody answers would block sign-out and the installer.
        """
        self.session_ending = True
        self._save_ui_state()

    def close(self) -> None:
        """The window's close button: carry on in the notification area when there is one."""
        if (self.tray is not None and self.tray.running and self.ui_state.close_to_tray
                and not self.session_ending):
            self.hide_to_tray()
            return
        self.quit_app()

    def _hide_at_sign_in(self) -> None:
        if self.tray is not None and self.tray.available:
            self.root.withdraw()
        else:
            self.root.iconify()
            self.hide_when_tray_ready = self.tray is not None

    def hide_to_tray(self) -> None:
        self._save_ui_state()
        self.toast.hide(animate=False)
        self._close_find()
        if self.tray is None or not self.tray.available:
            # Just after sign-in the taskbar may not take the icon yet. Keep sorting from the
            # taskbar meanwhile, and move into the notification area once the icon shows.
            self.hide_when_tray_ready = True
            self.root.iconify()
            return
        self.hide_when_tray_ready = False
        self.root.withdraw()
        if not self.ui_state.tray_hint_shown:
            self.ui_state.tray_hint_shown = True
            save_state(self.state_file, self.ui_state)
            running = self.auto_tidy is not None and self.auto_tidy.running
            threading.Thread(target=notifier.notify, name="notify", daemon=True, args=(
                "Smart File Organizer is still here",
                ("Auto-tidy keeps sorting from the notification area. " if running else "")
                + "Click its icon to open it, or right-click to pause, find a file or quit.")).start()

    def quit_app(self, *, confirm: bool = True) -> None:
        """Close the app for real (sidebar Close app, the tray's Quit, sign-out)."""
        if self.busy and not self.session_ending:
            self._bring_to_front()
            messagebox.showinfo("Just a moment", "Please let the current task finish before closing. "
                                                 "You can minimize the window while you wait.")
            return
        if self.auto_tidy is not None and self.auto_tidy.running:
            tip = ("Tip: close the window instead — the app keeps sorting from the notification area."
                   if self.tray is not None and self.tray.running else "Tip: minimize instead to keep it sorting.")
            if confirm and not self.session_ending and not messagebox.askyesno(
                    "Quit and stop auto-tidy?", f"Auto-tidy stops while the app is closed. Quit anyway?\n\n{tip}"):
                return
            self.auto_tidy.stop()
            self.ui_state.auto_tidy = True
            self._save_ui_state()
            self.ui_state.auto_tidy = True
            save_state(self.state_file, self.ui_state)
        else:
            self._save_ui_state()
        if self._schedule_running():
            # Held for good: moves under way finish, and a tidy still planning can't start any.
            self.fs_lock.acquire(timeout=SCHEDULE_QUIT_WAIT)
        self.root.destroy()

    # ------------------------------------------------------------------ tray
    def _start_tray(self) -> None:
        icon_path = Path(__file__).parent / "assets" / "organizer.ico"
        tray = TrayIcon(icon_path, "Smart File Organizer")
        if tray.start():
            # Kept even while the icon is still waiting for the taskbar (it keeps trying).
            self.tray = tray
            self._sync_tray()
            self.tray_job = self.root.after(150, self._poll_tray)
        else:
            log.warning("No notification area: closing the window will quit the app")

    def _sync_tray(self) -> None:
        """Keep the tray's tooltip and menu in step with auto-tidy."""
        tray = self.tray
        if tray is None:
            return
        running = self.auto_tidy is not None and self.auto_tidy.running
        paused = self.paused_until > 0 and not running
        if paused:
            line = f"Auto-tidy paused until {time.strftime('%H:%M', time.localtime(self.paused_until))}"
        elif running:
            line = "Auto-tidy on" + (f" · {self.last_auto_round}" if self.last_auto_round else "")
        else:
            line = "Auto-tidy off"
        low = next((text for text in self.space_warnings if "low" in text or "full" in text), "")
        next_tidy = self._next_tidy()
        tray.set_tooltip("\n".join(filter(None, ("Smart File Organizer", line, low,
                                                 f"Next tidy {next_tidy}" if next_tidy else ""))))
        scheduled = bool(next_tidy)
        state = (running, paused, self.busy, bool(low), scheduled)
        if state == self.tray_menu_state:
            return
        self.tray_menu_state = state
        tray.set_menu([
            MenuItem("Open Smart File Organizer", "open", default=True),
            MenuItem("Find a file…", "find"),
            MenuItem("Free up space…" + ("  (running low)" if low else ""), "space"),
            SEPARATOR,
            MenuItem("Tidy inboxes now" if running or scheduled else "Preview inboxes…", "tidy", enabled=not self.busy),
            MenuItem("Resume auto-tidy" if paused else "Auto-tidy", "auto", checked=running),
            MenuItem("Pause auto-tidy for 1 hour", "pause", enabled=running),
            MenuItem("Scheduled tidy…", "schedule", checked=scheduled),
            SEPARATOR,
            MenuItem("Quit", "quit"),
        ])

    def _poll_tray(self) -> None:
        if self.tray_job:  # called directly while a poll is waiting: keep a single chain of polls
            try:
                self.root.after_cancel(self.tray_job)
            except tk.TclError:
                pass
        self.tray_job = None
        tray = self.tray
        if tray is None or self.closing:
            return
        try:
            while not self.closing:
                self._tray_command(tray.commands.get_nowait())
        except queue.Empty:
            pass
        finally:
            if not self.closing and self.tray is not None:
                self.tray_job = self.root.after(150, self._poll_tray)

    def _tray_command(self, command: str) -> None:
        if command == TRAY_READY:
            # The icon showed after the taskbar finished starting: go where the person expects.
            waiting, self.hide_when_tray_ready = self.hide_when_tray_ready, False
            if waiting and not self.closing and self.root.state() == "iconic":
                self.hide_to_tray()
            if self.current_page == "about":
                self._refresh_about()
            return
        if command == SESSION_END:
            # Sign-out or an upgrade: save and close without asking anything.
            if not self.closing:
                self._session_ending()
                self.quit_app(confirm=False)
            return
        running = self.auto_tidy is not None and self.auto_tidy.running
        if command == "open":
            self._bring_to_front()
        elif command == "find":
            self._bring_to_front()
            self.open_find()
        elif command == "space":
            self._bring_to_front()
            self.show_storage_tab("suggest")
        elif command == "tidy":
            if running and self.auto_tidy is not None:
                self.auto_tidy.poke()
                self.status_var.set("Checking your inbox folders now…")
            elif self._next_tidy():
                self.run_scheduled_tidy()
            elif not self.busy:
                self._bring_to_front()
                self._show_page("plan")
                self._clear_picked()
                self.folder_var.set("")
                self.preview()
        elif command == "auto":
            if running:
                self._set_auto_tidy(False)
            else:
                if self.paused_until <= 0:
                    self._bring_to_front()  # turning it on asks first
                self._set_auto_tidy(True)
        elif command == "pause":
            self.pause_auto_tidy(3600)
        elif command == "schedule":
            self.show_schedule_settings()
        elif command == "quit":
            self.quit_app(confirm=False)
        self._sync_tray()

    # ------------------------------------------------------------------ find
    def _find_open(self) -> bool:
        try:
            return self.find_dialog is not None and bool(self.find_dialog.winfo_exists())
        except tk.TclError:
            return False

    def open_find(self, query: str | None = None) -> None:
        """Ctrl+K: search every file the organizer has moved."""
        if self._find_open():
            self.find_dialog.focus_search(query)  # type: ignore[union-attr]
            return
        self.find_dialog = FindDialog(self.root, self.colors, load=self._find_trails, on_reveal=winshell.reveal,
                                      on_open=winshell.open_path, on_put_back=self._put_back, query=query or "")

    def _close_find(self) -> None:
        if self._find_open():
            self.find_dialog.cancel()  # type: ignore[union-attr]
        self.find_dialog = None

    def _find_trails(self) -> list[locate.Trail]:
        """The history replayed into file trails, rebuilt only when the log changes."""
        if self.settings is None:
            return []
        try:
            stat = self.settings.log_file.stat()
        except OSError:
            return []
        key = (stat.st_mtime_ns, stat.st_size)
        if self.find_cache is None or self.find_cache[0] != key:
            self.find_cache = (key, locate.build_index(Organizer(self.settings).records()))
        return self.find_cache[1]

    def _put_back(self, trail: locate.Trail) -> str:
        if self.settings is None:
            return "Settings aren't loaded."
        if self.busy:
            return "Busy with another task — try again in a moment."
        try:
            with self.fs_lock:
                count, warnings = Organizer(self.settings).undo_operations([trail.operation_id])
        except OSError as exc:
            return f"Couldn't put it back: {exc}"
        self._files_changed()
        if count:
            self.status_var.set(f"Put {trail.name} back where it was")
            return f"✓  {trail.name} is back where it was before it was moved."
        return warnings[0] if warnings else "There was nothing to put back."

    def _cancel_timers(self) -> None:
        """Stop background loops so nothing fires into a destroyed window."""
        if self.auto_tidy is not None:
            self.auto_tidy.stop()
        self.closing = True
        if self.tray is not None:
            self.tray.stop()
            self.tray = None
        for job in (self.tick_id, self.search_job, self.chart_job, self.folders_job, self.fade_job, self.tray_job,
                    self.topmost_job):
            if job:
                try:
                    self.root.after_cancel(job)
                except tk.TclError:
                    pass
        self.tick_id = self.search_job = self.chart_job = self.folders_job = self.fade_job = self.tray_job = None
        self.topmost_job = None
        self.toast.hide(animate=False)
        self.progress.stop()
        self._stop_storage()
        self.motion.stop()
        self.sidebar.stop()
        for tile in self.tiles:
            tile.stop()


def run(config_path: Path, *, handoff_dir: Path | None = None, start_folder: str | None = None,
        background: bool = False, notice: str | None = None, start_files: list[str] | None = None) -> int:
    if os.name == "nt":
        import ctypes
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("SmartFileOrganizer.Desktop")
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(1)
        except (AttributeError, OSError):
            pass
    root = tk.Tk()
    icon = Path(__file__).parent / "assets" / "organizer.ico"
    if icon.exists():
        root.iconbitmap(default=str(icon))
    SmartSorterApp(root, config_path, handoff_dir=handoff_dir, start_folder=start_folder, background=background,
                   tray=True, notice=notice, watch_storage=True, start_files=start_files)
    root.mainloop()
    return 0
