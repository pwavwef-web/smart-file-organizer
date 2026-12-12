"""Storage page: the Suggestions and Clean up tabs, and the background space watch.

Mixed into the Storage page. Measuring junk is read-only and quick (a few
seconds), so it runs on its own thread when the page is first shown and once
a week in the background. Clearing it goes through the app's task runner and
file lock. The space watch samples free space every few minutes, keeps a daily
trend, and says once a day when a drive runs low.
"""
from __future__ import annotations

import logging
import os
import threading
import time
import tkinter as tk
from pathlib import Path
from tkinter import messagebox, ttk
from typing import Any, Callable

from . import deepclean, notifier, space_watch, storage, winshell
from .formatting import format_size
from .organizer import Organizer, ScanCancelled
from .ui_theme import FONT, FONT_SEMI, icon
from .ui_widgets import ScrollableFrame

log = logging.getLogger(__name__)

WATCH_EVERY = 600          # seconds between free-space checks
WATCH_FIRST = 90           # …and the first one after start-up
JUNK_FRESH = 600           # a junk check this recent is shown as is
WEEK = 7 * 86400
NOTIFY_JUNK_BYTES = 1024 ** 3
GROUP_ORDER = ("Windows", "Browsers", "Apps", "Developer tools", "Downloads", "Folders", "Recycle Bin")
SUGGESTION_ICONS = {"warn": "warn", "clock": "clock", "trash": "recycle", "spark": "spark", "copies": "copies",
                    "folders": "folders", "image": "pie", "cloud": "move", "storage": "storage", "settings": "settings"}


class CleanupPanel:
    """Suggestions + Clean up + space watch (expects the Storage page and SmartSorterApp around it)."""

    root: tk.Tk
    settings: Any
    config_path: Path
    colors: dict[str, str]
    busy: bool
    closing: bool
    fs_lock: threading.Lock

    def _init_cleanup(self) -> None:
        self.junk_report: deepclean.JunkReport | None = None
        self.junk_scan: storage.BackgroundScan | None = None
        self.junk_background = False
        self.junk_poll_job: str | None = None
        self.junk_checked: dict[str, bool] = {}
        self.auto_clean_thread: threading.Thread | None = None
        self.auto_clean_result: deepclean.CleanResult | None = None
        self.space_state = space_watch.load_state(space_watch.state_path(Path(self.config_path).expanduser()))
        self.space_last_watch = time.time() - WATCH_EVERY + WATCH_FIRST
        self.space_warnings: list[str] = []
        self.check_images: dict[str, Any] = {}
        self.suggestion_widgets: list[tk.Misc] = []
        self.storage_sense: bool | None = None
        self.windows_old = 0
        # Seams the tests replace so they never read or clear the real machine.
        self.junk_kinds_factory: Callable[[Any], list[deepclean.JunkKind]] = self._default_junk_kinds
        self.precious_factory: Callable[[Any], deepclean.Precious] = deepclean.precious_folders
        self.running_apps: Callable[[], set[str]] = winshell.running_processes
        self.in_use_check: Callable[[str], bool] | None = None  # None: fileops.in_use
        self.bin_emptier: Callable[[str, int], None] | None = None  # None: the real Recycle Bin
        self.notify_os: Callable[..., None] = notifier.notify
        self.system_facts: Callable[[], tuple[bool | None, int]] = (
            lambda: (winshell.storage_sense_enabled(), space_watch.windows_old_size()))

    def _default_junk_kinds(self, settings: Any) -> list[deepclean.JunkKind]:
        if self.storage_drives is None:  # type: ignore[attr-defined]
            try:  # the weekly check can run before the Storage page was ever opened
                self.storage_drives = list(self.list_drives())  # type: ignore[attr-defined]
            except OSError:
                self.storage_drives = []  # type: ignore[attr-defined]
        drives = [drive.root for drive in self._selected_drives()]  # type: ignore[attr-defined]
        return deepclean.junk_kinds(settings, drives=drives)

    # ------------------------------------------------------------- building
    def _build_suggest_view(self, body: ttk.Frame) -> None:
        view = ttk.Frame(body, style="Card.TFrame")
        view.columnconfigure(0, weight=1)
        view.rowconfigure(0, weight=1)
        self.storage_views["suggest"] = view  # type: ignore[attr-defined]
        self.suggest_scroller = ScrollableFrame(view, self.paint)  # type: ignore[attr-defined]
        self.suggest_scroller.grid(row=0, column=0, sticky="nsew")
        self.suggest_scroller.body.columnconfigure(1, weight=1)
        self.suggestion_details: list[tk.Label] = []
        self.suggest_scroller.body.bind("<Configure>", lambda event: self._wrap_suggestions(event.width), add="+")
        self.action_row("suggest", (  # type: ignore[attr-defined]
            ("Check again", self.refresh_suggestions, "TButton", "Measure junk and free space again"),
            ("Scan drives", self.start_storage_scan, "Primary.TButton",  # type: ignore[attr-defined]
             "Read whole drives for duplicates, copied folders, similar photos and big files")), scan_needed=False)

    def _build_cleanup_view(self, body: ttk.Frame) -> None:
        px = self.px  # type: ignore[attr-defined]
        tree = self.storage_table("cleanup", (("size", "Size", 90, False, "e"), ("items", "Items", 80, False, "e"),  # type: ignore[attr-defined]
                                              ("what", "What happens", 260, True, "w")),
                                  tree_column=("What to clear", 300), select="browse")
        tree.bind("<Button-1>", self._cleanup_click, add="+")
        tree.bind("<space>", lambda event: self._toggle_junk(tree.focus()) or "break")
        tree.bind("<<TreeviewSelect>>", lambda event: self._cleanup_selected(), add="+")
        frame = self.action_row("cleanup", (  # type: ignore[attr-defined]
            ("Check again", self.start_junk_check, "TButton", "Measure junk again"),
            ("Open folder", self._open_junk_folder, "TButton", "Open where the selected kind of junk lives"),
            ("Clean selected", self.clean_selected, "Primary.TButton",
             "Clear every ticked row. Tick or untick a row by clicking it.")), scan_needed=False)
        self.cleanup_buttons: list[ttk.Button] = list(frame.buttons)  # type: ignore[attr-defined]
        self.clean_button = self.cleanup_buttons[-1]
        _ = px

    def _make_check_images(self) -> None:
        """Small tick boxes for the Clean up list, drawn to match the theme."""
        try:
            from PIL import Image, ImageDraw, ImageTk
        except ImportError:  # pragma: no cover
            return
        size = self.px(16)  # type: ignore[attr-defined]
        big = size * 4
        c = self.colors

        def box(fill: str | None, edge: str, mark: str = "") -> Any:
            image = Image.new("RGBA", (big, big), (0, 0, 0, 0))
            draw = ImageDraw.Draw(image)
            draw.rounded_rectangle((4, 4, big - 5, big - 5), radius=big // 5, fill=fill, outline=edge,
                                   width=max(4, big // 10))
            if mark == "tick":
                draw.line([(big * 0.27, big * 0.52), (big * 0.44, big * 0.69), (big * 0.75, big * 0.33)],
                          fill=c["accent_ink"], width=max(5, big // 9), joint="curve")
            elif mark == "dash":  # some, not all, rows ticked
                draw.line([(big * 0.3, big * 0.5), (big * 0.7, big * 0.5)], fill=c["accent_ink"],
                          width=max(5, big // 9))
            return ImageTk.PhotoImage(image.resize((size, size), Image.Resampling.LANCZOS), master=self.root)

        self.check_images = {"on": box(c["accent"], c["accent"], "tick"), "off": box(c["card"], c["faint"]),
                             "some": box(c["accent"], c["accent"], "dash"), "locked": box(c["soft"], c["border"])}
        if self.junk_report is not None and "cleanup" in getattr(self, "storage_trees", {}):
            self._fill_cleanup()
        for tab in getattr(self, "storage_tick_tabs", ()):
            self._paint_ticks(tab, full=True)  # type: ignore[attr-defined]

    # ---------------------------------------------------------- measuring
    def _junk_on_show(self) -> None:
        report = self.junk_report
        if self.junk_scan is None and (report is None or time.time() - report.finished_at > JUNK_FRESH):
            self.start_junk_check()

    def _junk_stale(self) -> None:
        if self.junk_report is not None:
            self.junk_report.finished_at = 0.0

    def refresh_suggestions(self) -> None:
        self.storage_sense = None
        self.start_junk_check()

    def start_junk_check(self, *, background: bool = False) -> None:
        if self.junk_scan is not None or self.settings is None or self.closing:
            return
        settings = self.settings
        try:
            kinds = self.junk_kinds_factory(settings)
            precious = self.precious_factory(settings)
        except Exception as exc:  # a broken folder must never stop the page
            log.error("Couldn't list junk folders: %s", exc)
            return
        running_apps = self.running_apps
        bin_info = self.bin_info  # type: ignore[attr-defined]
        facts = self.system_facts
        want_facts = self.storage_sense is None

        def work(publish: Callable[[storage.ScanProgress], None], cancelled: Callable[[], bool]):
            try:
                running = running_apps()
            except OSError:
                running = set()
            report = deepclean.analyze(kinds, precious=precious, should_cancel=cancelled, running=running,
                                       bin_info=bin_info, on_progress=publish)
            sense, old = facts() if want_facts else (None, -1)
            return report, sense, old

        self.junk_background = background
        self.junk_scan = storage.BackgroundScan(work).start()  # type: ignore[arg-type]
        if not background and hasattr(self, "storage_hints"):
            self.storage_hints["cleanup"] = "Measuring temporary files, caches and leftovers…"  # type: ignore[attr-defined]
            self._set_storage_hint()  # type: ignore[attr-defined]
        self._sync_cleanup_controls()
        self.junk_poll_job = self.root.after(150, self._poll_junk)

    def _poll_junk(self) -> None:
        self.junk_poll_job = None
        scan = self.junk_scan
        if scan is None or self.closing:
            return
        _, result, error, done = scan.poll()
        if not done:
            self.junk_poll_job = self.root.after(150, self._poll_junk)
            return
        self.junk_scan = None
        background = self.junk_background
        if error is not None:
            if not isinstance(error, ScanCancelled):
                log.error("Junk check failed: %s", error, exc_info=(type(error), error, error.__traceback__))
            self._sync_cleanup_controls()
            return
        report, sense, old = result  # type: ignore[misc]
        if old >= 0:
            self.storage_sense, self.windows_old = sense, old
        previous = {key: value for key, value in self.junk_checked.items()}
        self.junk_report = report
        self.junk_checked = {finding.kind.key: previous.get(finding.kind.key, finding.kind.default)
                             for finding in report.findings}
        state = self.space_state
        state.last_junk_check = time.time()
        state.last_junk_bytes = report.total
        self._save_space_state()
        if background:
            self._weekly_junk_done(report)
        self.storage_hints["cleanup"] = ""  # type: ignore[attr-defined]
        self._update_storage_tiles()  # type: ignore[attr-defined]
        self._fill_cleanup()
        self._fill_suggestions()
        self._sync_cleanup_controls()

    # -------------------------------------------------------------- clean up
    def _fill_cleanup(self) -> None:
        tree = self.storage_trees.get("cleanup")  # type: ignore[attr-defined]
        if tree is None:
            return
        rows = self.storage_rows["cleanup"]  # type: ignore[attr-defined]
        focus = tree.focus()
        tree.delete(*tree.get_children())
        rows.clear()
        report = self.junk_report
        if report is None:
            self._toggle_empty("cleanup", True, "Measuring junk…\nThis takes a few seconds.")  # type: ignore[attr-defined]
            return
        groups: dict[str, list[deepclean.JunkFinding]] = {}
        for finding in report.findings:
            if finding.bytes or finding.files or finding.folders or finding.blocked:
                groups.setdefault(finding.kind.group, []).append(finding)
        for name in sorted(groups, key=lambda group: GROUP_ORDER.index(group) if group in GROUP_ORDER else 99):
            findings = groups[name]
            parent = f"grp-{name}"
            total = sum(finding.bytes for finding in findings)
            tree.insert("", tk.END, iid=parent, open=True, text=f"  {name}", tags=("group",),
                        values=(format_size(total) if total else "", "", ""))
            for finding in findings:
                iid = f"junk-{finding.kind.key}"
                rows[iid] = finding
                tree.insert(parent, tk.END, iid=iid, text=f" {finding.kind.title}", image=self._check_image(finding),
                            tags=("locked",) if not finding.cleanable else ("other",),
                            values=(format_size(finding.bytes) if finding.bytes else "—", self._junk_count(finding),
                                    finding.blocked or finding.kind.what_happens))
        if focus and tree.exists(focus):
            tree.focus(focus)
            tree.selection_set(focus)
        self._toggle_empty("cleanup", not rows, "Nothing to clean\nNo temporary files, caches or leftovers worth "  # type: ignore[attr-defined]
                           "clearing right now.")
        self._update_clean_button()

    @staticmethod
    def _junk_count(finding: deepclean.JunkFinding) -> str:
        if finding.kind.how == deepclean.FOLDERS:
            return f"{len(finding.folders):,} folder{'s' if len(finding.folders) != 1 else ''}"
        return f"{finding.files:,}" if finding.files else ""

    def _check_image(self, finding: deepclean.JunkFinding) -> Any:
        if not self.check_images:
            return ""
        if not finding.cleanable:
            return self.check_images["locked"]
        return self.check_images["on" if self.junk_checked.get(finding.kind.key) else "off"]

    def _cleanup_click(self, event: tk.Event) -> None:
        tree = self.storage_trees["cleanup"]  # type: ignore[attr-defined]
        iid = tree.identify_row(event.y)
        if iid and iid.startswith("junk-") and tree.identify_column(event.x) == "#0":
            self._toggle_junk(iid)

    def _toggle_junk(self, iid: str) -> None:
        finding = self.storage_rows["cleanup"].get(iid)  # type: ignore[attr-defined]
        if not isinstance(finding, deepclean.JunkFinding) or not finding.cleanable or self.busy:
            return
        key = finding.kind.key
        self.junk_checked[key] = not self.junk_checked.get(key)
        self.storage_trees["cleanup"].item(iid, image=self._check_image(finding))  # type: ignore[attr-defined]
        self._update_clean_button()

    def _cleanup_selected(self) -> None:
        tree = self.storage_trees["cleanup"]  # type: ignore[attr-defined]
        finding = self.storage_rows["cleanup"].get(tree.focus())  # type: ignore[attr-defined]
        if isinstance(finding, deepclean.JunkFinding):
            text = finding.kind.detail
            if finding.biggest:
                text += f"  Biggest: {os.path.basename(finding.biggest[0][1])} ({format_size(finding.biggest[0][0])})."
            if finding.unreadable:
                text += f"  {finding.unreadable:,} item(s) couldn't be read."
            self.storage_hints["cleanup"] = text  # type: ignore[attr-defined]
        else:
            self.storage_hints["cleanup"] = ""  # type: ignore[attr-defined]
        self._set_storage_hint()  # type: ignore[attr-defined]

    def chosen_junk(self) -> list[deepclean.JunkFinding]:
        report = self.junk_report
        if report is None:
            return []
        return [finding for finding in report.findings if finding.cleanable and self.junk_checked.get(finding.kind.key)]

    def _update_clean_button(self) -> None:
        if not hasattr(self, "clean_button"):
            return
        total = sum(finding.bytes for finding in self.chosen_junk())
        self.clean_button.configure(text=f"Clean {format_size(total)}" if total else "Clean selected")

    def _open_junk_folder(self) -> None:
        tree = self.storage_trees["cleanup"]  # type: ignore[attr-defined]
        finding = self.storage_rows["cleanup"].get(tree.focus())  # type: ignore[attr-defined]
        if not isinstance(finding, deepclean.JunkFinding):
            messagebox.showinfo("Clean up", "Select a row first.")
            return
        if finding.kind.how == deepclean.EMPTY_BIN:
            self.open_recycle_bin()  # type: ignore[attr-defined]
            return
        folder = (finding.folders[0] if finding.folders else
                  os.path.dirname(finding.biggest[0][1]) if finding.biggest else finding.kind.roots[0])
        try:
            winshell.open_path(Path(folder))
        except OSError as exc:
            messagebox.showerror("Clean up", str(exc))

    def select_junk(self, key: str) -> None:
        """Tick one kind of junk and show it (a suggestion's button)."""
        self.show_storage_tab("cleanup")  # type: ignore[attr-defined]
        if self.junk_report is not None and self.junk_report.by_key(key) is not None:
            self.junk_checked[key] = True
            self._fill_cleanup()
            tree = self.storage_trees["cleanup"]  # type: ignore[attr-defined]
            iid = f"junk-{key}"
            if tree.exists(iid):
                tree.selection_set(iid)
                tree.focus(iid)
                tree.see(iid)

    def clean_selected(self) -> None:
        settings = self.settings
        chosen = self.chosen_junk()
        if self.busy or settings is None:
            return
        if not chosen:
            messagebox.showinfo("Clean up", "Tick the rows you want to clear first (click a row's box).")
            return
        total = sum(finding.bytes for finding in chosen)
        lines = []
        for finding in chosen:
            how = {deepclean.DELETE: "deleted", deepclean.RECYCLE: "to the Recycle Bin",
                   deepclean.EMPTY_BIN: "emptied for good", deepclean.FOLDERS: "removed"}[finding.kind.how]
            size = format_size(finding.bytes) if finding.bytes else self._junk_count(finding)
            lines.append(f"•  {finding.kind.title} — {size}, {how}")
            if finding.kind.how == deepclean.FOLDERS:
                home = Path.home()
                names = [notifier.friendly_folder(Path(folder), home) for folder in finding.folders[:5]]
                lines += [f"      {name}" for name in names]
                if len(finding.folders) > 5:
                    lines.append(f"      …and {len(finding.folders) - 5} more")
        notes = ["Temporary files and caches are deleted, not recycled — apps make them again when they need them."]
        emptying = any(finding.kind.how == deepclean.EMPTY_BIN for finding in chosen)
        if emptying:
            notes.append("Emptying the Recycle Bin can't be undone: everything in it is gone for good.")
        notes.append("Anything in use, read-only or touched recently is left alone.")
        if not messagebox.askyesno("Clean up", f"Clear {format_size(total)}?\n\n" + "\n".join(lines) + "\n\n"
                                   + " ".join(notes), icon="warning", default="no"):
            return
        precious = self.precious_factory(settings)
        guard = self.storage_guard or self.guard_factory(settings)  # type: ignore[attr-defined]
        hwnd = self._window_handle()  # type: ignore[attr-defined]
        recycler = self.recycler  # type: ignore[attr-defined]
        policy = self.recycle_policy  # type: ignore[attr-defined]
        in_use = self.in_use_check
        emptier = self.bin_emptier
        running_apps = self.running_apps
        cancel = self.cancel_event = threading.Event()  # type: ignore[attr-defined]
        work_queue = self.queue  # type: ignore[attr-defined]

        def work() -> deepclean.CleanResult:
            with winshell.com_apartment():
                options: dict[str, Any] = {}
                if in_use is not None:
                    options["in_use"] = in_use
                return deepclean.run_clean(
                    chosen, organizer=Organizer(settings), precious=precious, guard=guard,
                    recycler=lambda path: recycler(path, hwnd), policy=policy, should_cancel=cancel.is_set,
                    hwnd=hwnd, running=running_apps(), empty_bin=emptier, lock=self.fs_lock,
                    on_progress=lambda done, count, label: work_queue.put(("progress", (done, count, label))),
                    **options)

        self._start_task("Cleaning up…", work, self._show_clean, cancellable=True)  # type: ignore[attr-defined]

    def _show_clean(self, payload: object) -> None:
        result = payload if isinstance(payload, deepclean.CleanResult) else None
        if result is None:
            return
        recycled = result.recycle.recycled if result.recycle else []
        report, guard = self.storage_report, self.storage_guard  # type: ignore[attr-defined]
        if recycled and report is not None and guard is not None:
            self.storage_report = report.without([item.info.path for item in recycled], guard)  # type: ignore[attr-defined]
        skipped = sum(outcome.in_use for outcome in result.outcomes)
        if result.bytes or result.files:
            self.status_var.set(f"Cleaned up {format_size(result.bytes)}"  # type: ignore[attr-defined]
                                + (f" · {skipped:,} file(s) in use were left" if skipped else "")
                                + (" · stopped part-way" if result.cancelled else ""))
            self.toast.show(f"✓  Freed {format_size(result.bytes)} — temporary files and caches are gone.",  # type: ignore[attr-defined]
                            duration_ms=9000)
            self._files_changed()  # type: ignore[attr-defined]
        else:
            self.status_var.set("Nothing needed clearing" if not result.cancelled else "Clean-up stopped")  # type: ignore[attr-defined]
        notes = [f"{outcome.kind.title}: {outcome.note}" for outcome in result.outcomes if outcome.note]
        if result.recycle and result.recycle.refused:
            notes += [f"{item.info.name}: {why}" for item, why in result.recycle.refused[:6]]
        if result.log_error:
            messagebox.showerror("History log", f"The history log could not be written, so the clean-up "
                                                f"stopped:\n\n{result.log_error}")
        elif notes:
            messagebox.showinfo("Clean up", "Some things were left alone:\n\n" + "\n".join(notes[:10]))
        self.start_junk_check()

    # ------------------------------------------------------------ suggestions
    def _current_suggestions(self) -> list[space_watch.Suggestion]:
        settings = self.settings
        options = getattr(settings, "storage", None)
        drives = self._selected_drives() if self.storage_drives is not None else []  # type: ignore[attr-defined]
        candidates = self.cloud_candidates() if self.storage_report is not None else []  # type: ignore[attr-defined]
        return space_watch.suggestions(
            drives=drives, state=self.space_state, report=self.storage_report, junk=self.junk_report,  # type: ignore[attr-defined]
            low_percent=getattr(options, "low_space_percent", 10), cloud_ready=self.cloud_ready(),  # type: ignore[attr-defined]
            cloud_candidates=candidates, storage_sense=self.storage_sense, windows_old=self.windows_old)

    def _fill_suggestions(self) -> None:
        scroller = getattr(self, "suggest_scroller", None)
        if scroller is None:
            return
        px = self.px  # type: ignore[attr-defined]
        for widget in self.suggestion_widgets:
            widget.destroy()
        self.suggestion_widgets.clear()
        self.suggestion_details.clear()
        tips = self._current_suggestions()
        body = scroller.body
        if self.junk_report is None and self.junk_scan is not None:
            tips.append(space_watch.Suggestion("measuring", "Measuring junk…",
                                               "Temporary files, caches and the Recycle Bin, in a few seconds.",
                                               icon="clock"))
        if not any(tip.bytes or tip.level == "warn" for tip in tips):
            tips.insert(0, space_watch.Suggestion("clear", "Nothing big to clear right now",
                                                  "Your drives have room and there's little junk. Scan your drives "
                                                  "now and then to catch copies and big files.", icon="storage"))
        c = self.colors
        for row, tip in enumerate(tips):
            glyph, family = icon(SUGGESTION_ICONS.get(tip.icon, "spark"))
            tone = "warn" if tip.level == "warn" else "accent"
            badge = tk.Label(body, text=glyph, font=(family, 14), background=c["card"], foreground=c[tone])
            badge.grid(row=row * 2, column=0, sticky="nw", padx=(px(6), px(12)), pady=(px(10), 0))
            text = ttk.Frame(body, style="Card.TFrame")
            text.grid(row=row * 2, column=1, sticky="ew", pady=(px(8), px(6)))
            text.columnconfigure(0, weight=1)
            tk.Label(text, text=tip.title, font=(FONT_SEMI, 10), background=c["card"], foreground=c["ink"],
                     anchor="w").grid(row=0, column=0, sticky="w")
            detail = tk.Label(text, text=tip.detail, font=(FONT, 9), background=c["card"], foreground=c["muted"],
                              anchor="w", justify="left", wraplength=px(560))
            detail.grid(row=1, column=0, sticky="w")
            size = tk.Label(body, text=format_size(tip.bytes) if tip.bytes else "", font=(FONT_SEMI, 11),
                            background=c["card"], foreground=c["ink"])
            size.grid(row=row * 2, column=2, sticky="e", padx=(px(12), px(8)), pady=(px(10), 0))
            widgets: list[tk.Misc] = [badge, text, size]
            if tip.button and tip.action:
                button = ttk.Button(body, text=tip.button, style="Small.TButton",
                                    command=lambda action=tip.action: self.run_suggestion(action))
                button.grid(row=row * 2, column=3, sticky="e", padx=(0, px(6)), pady=(px(8), 0))
                widgets.append(button)
            if row < len(tips) - 1:
                line = ttk.Separator(body)
                line.grid(row=row * 2 + 1, column=0, columnspan=4, sticky="ew", padx=px(6))
                widgets.append(line)
            self.suggestion_widgets.extend(widgets)
            self.suggestion_details.append(detail)
        self._wrap_suggestions(body.winfo_width())
        warnings = [tip.title for tip in tips if tip.level == "warn"]
        self.space_warnings = warnings
        self._update_nav_badge("storage", len(warnings))  # type: ignore[attr-defined]
        total = sum(tip.bytes for tip in tips if tip.action.startswith(("tab:", "clean:")))
        self.storage_hints["suggest"] = (  # type: ignore[attr-defined]
            f"Up to {format_size(total)} could be freed." if total else "") + (
            "" if self.storage_report is not None else "  Scan your drives for the full picture.")  # type: ignore[attr-defined]
        self._set_storage_hint()  # type: ignore[attr-defined]

    def _wrap_suggestions(self, width: int) -> None:
        if width <= 1:
            return
        wrap = max(self.px(240), width - self.px(300))  # type: ignore[attr-defined]
        for label in self.suggestion_details:
            try:
                label.configure(wraplength=wrap)
            except tk.TclError:
                continue

    def run_suggestion(self, action: str) -> None:
        kind, _, rest = action.partition(":")
        if kind == "tab":
            tab, _, view = rest.partition(":")
            if view:
                self.set_dup_view(view)  # type: ignore[attr-defined]
            self.show_storage_tab(tab)  # type: ignore[attr-defined]
        elif kind == "clean":
            self.select_junk(rest)
        elif kind == "scan":
            self.show_storage_tab("overview")  # type: ignore[attr-defined]
            self.start_storage_scan()  # type: ignore[attr-defined]
        elif kind == "windows":
            try:
                winshell.open_storage_settings()
            except OSError as exc:
                messagebox.showerror("Storage settings", str(exc))

    # ------------------------------------------------------------- the watch
    def _scan_finished(self, report: storage.StorageReport) -> None:
        self.space_state.last_scan = time.time()
        self._save_space_state()

    def _save_space_state(self) -> None:
        space_watch.save_state(space_watch.state_path(Path(self.config_path).expanduser()), self.space_state)

    def _trend_text(self) -> str:
        if self.storage_drives is None:  # type: ignore[attr-defined]
            return ""
        lines = []
        for drive in self._selected_drives():  # type: ignore[attr-defined]
            forecast = self.space_state.forecast(drive.key)
            if forecast is not None and forecast.describe():
                lines.append(f"{drive.letter} {forecast.describe()[0].lower()}{forecast.describe()[1:]}.")
        return "\n".join(lines)

    def storage_watch_tick(self, *, now: float | None = None) -> None:
        """Every few minutes: note free space, warn when it's low, look for junk weekly."""
        settings = self.settings
        if settings is None or self.closing:
            return
        moment = time.time() if now is None else now
        options = settings.storage
        self.space_last_watch = moment
        try:
            drives = [drive for drive in self.list_drives() if not drive.locked]  # type: ignore[attr-defined]
        except OSError:
            return
        state = self.space_state
        alerts: list[tuple[storage.Drive, str]] = []
        for drive in drives:
            state.record(drive.key, drive.free, drive.total)
            level = space_watch.space_level(drive.free, drive.total, low_percent=options.low_space_percent)
            if options.alerts and state.should_alert(drive.key, level, now=moment):
                alerts.append((drive, level))
            elif not options.alerts:
                state.alerts.pop(drive.key, None)
        self._save_space_state()
        if self.storage_drives is not None:  # type: ignore[attr-defined]
            self.storage_drives = [*drives, *(drive for drive in self.storage_drives if drive.locked)]  # type: ignore[attr-defined]
        for drive, level in alerts:
            self._alert_low_space(drive, level)
        if self.current_page == "storage":  # type: ignore[attr-defined]
            self._update_storage_tiles()  # type: ignore[attr-defined]
            self._draw_storage_meters()  # type: ignore[attr-defined]
        self._fill_suggestions()
        due = moment - state.last_junk_check >= WEEK
        if (options.weekly_check or options.auto_clean) and due and not self.busy and self.junk_scan is None:
            self.start_junk_check(background=True)

    def _window_visible(self) -> bool:
        try:
            return self.root.state() in ("normal", "zoomed") and bool(self.root.winfo_viewable())
        except tk.TclError:
            return False

    def _notify(self, title: str, message: str) -> None:
        threading.Thread(target=self.notify_os, args=(title, message), name="notify", daemon=True).start()

    def _alert_low_space(self, drive: storage.Drive, level: str) -> None:
        title = f"{drive.letter} is {'almost full' if level == space_watch.CRITICAL else 'running low on space'}"
        message = (f"{format_size(drive.free)} free of {format_size(drive.total)}. "
                   "Open Smart File Organizer › Storage for ways to free some up.")
        log.info("Low space on %s: %s free (%s)", drive.key, format_size(drive.free), level)
        if self._window_visible():
            self.toast.show(f"!  {title} — {format_size(drive.free)} free.",  # type: ignore[attr-defined]
                            [("Free up space", lambda: self.show_storage_tab("suggest"))],  # type: ignore[attr-defined]
                            duration_ms=15000)
        else:
            self._notify(title, message)

    def _weekly_junk_done(self, report: deepclean.JunkReport) -> None:
        options = self.settings.storage if self.settings is not None else None
        if options is None:
            return
        moment = time.time()
        if options.auto_clean and moment - self.space_state.last_auto_clean >= WEEK:
            self._auto_clean(report)
            return
        if options.weekly_check and report.total >= NOTIFY_JUNK_BYTES:
            title = f"You can free {format_size(report.total)}"
            message = "Temporary files, caches and leftovers. Open Storage › Clean up to see them."
            if self._window_visible():
                self.toast.show(f"✦  {title} of junk.",  # type: ignore[attr-defined]
                                [("Review", lambda: self.show_storage_tab("cleanup"))],  # type: ignore[attr-defined]
                                duration_ms=12000)
            else:
                self._notify(title, message)

    def _auto_clean(self, report: deepclean.JunkReport) -> None:
        """The optional weekly clean: temporary files and crash reports only, logged like any other."""
        settings = self.settings
        if settings is None or self.auto_clean_thread is not None:
            return
        safe = {kind.key for kind in deepclean.auto_kinds(finding.kind for finding in report.findings)}
        findings = [finding for finding in report.findings if finding.kind.key in safe and finding.cleanable]
        self.space_state.last_auto_clean = time.time()
        self._save_space_state()
        if not findings:
            return
        precious = self.precious_factory(settings)
        in_use = self.in_use_check

        def work() -> None:
            try:
                options: dict[str, Any] = {"in_use": in_use} if in_use is not None else {}
                self.auto_clean_result = deepclean.run_clean(findings, organizer=Organizer(settings),
                                                             precious=precious, lock=self.fs_lock, running=set(),
                                                             **options)
            except Exception as exc:
                log.error("Weekly clean-up failed: %s", exc, exc_info=True)
                self.auto_clean_result = None

        self.auto_clean_thread = threading.Thread(target=work, name="auto-clean", daemon=True)
        self.auto_clean_thread.start()
        self.root.after(500, self._poll_auto_clean)

    def _poll_auto_clean(self) -> None:
        thread = self.auto_clean_thread
        if thread is None or self.closing:
            return
        if thread.is_alive():
            self.root.after(500, self._poll_auto_clean)
            return
        self.auto_clean_thread = None
        result = self.auto_clean_result
        if result is not None and result.bytes:
            log.info("Weekly clean-up freed %s", format_size(result.bytes))
            self._notify("Weekly clean-up", f"Cleared {format_size(result.bytes)} of temporary files and crash "
                                            "reports. Turn this off under Settings › Storage.")
            self.start_junk_check()

    def _panel_menu(self, menu: tk.Menu, tab: str, iid: str, off: str) -> None:
        if tab == "cleanup":
            finding = self.storage_rows["cleanup"].get(iid)  # type: ignore[attr-defined]
            if not isinstance(finding, deepclean.JunkFinding):
                return
            menu.add_command(label="Untick" if self.junk_checked.get(finding.kind.key) else "Tick",
                             command=lambda: self._toggle_junk(iid),
                             state="normal" if finding.cleanable and off == "normal" else "disabled")
            menu.add_command(label="Open folder", command=self._open_junk_folder)
        else:
            self._cloud_menu(menu, iid, off)  # type: ignore[attr-defined]

    def _sync_cleanup_controls(self) -> None:
        buttons = getattr(self, "cleanup_buttons", [])
        measuring = self.junk_scan is not None
        for index, button in enumerate(buttons):
            ready = not self.busy and not measuring and (index < 2 or self.junk_report is not None)
            try:
                button.configure(state="normal" if ready else "disabled")
            except tk.TclError:
                continue

    def _stop_cleanup(self) -> None:
        if self.junk_scan is not None:
            self.junk_scan.cancel()
        if self.junk_poll_job:
            try:
                self.root.after_cancel(self.junk_poll_job)
            except tk.TclError:
                pass
            self.junk_poll_job = None
