"""Storage page: the Google Drive tab, the Connect dialog, moving files there and bringing them back.

Mixed into the Storage page. Uploads run through the app's task runner (one
at a time, cancellable); the file lock is only held for the moment the copy
on this PC goes to the Recycle Bin, so auto-tidy isn't held up by a long upload.
"""
from __future__ import annotations

import logging
import threading
import time
import tkinter as tk
from pathlib import Path
from tkinter import messagebox, ttk
from typing import Any, Callable

from . import cloud, notifier, space_watch, storage, winshell
from .formatting import format_local_time, format_mtime, format_size
from .organizer import Organizer
from .ui_dialogs import Dialog

log = logging.getLogger(__name__)

STEPS = (
    "1.  Open the Google Cloud console (button below) and create a project — any name.",
    "2.  APIs & Services › Library: turn on the Google Drive API.",
    "3.  OAuth consent screen: choose External, fill in the app name and your e-mail, then Publish the app "
    "(the only permission asked for is drive.file, so Google doesn't need to review it).",
    "4.  Credentials › Create credentials › OAuth client ID › Desktop app.",
    "5.  Copy the Client ID and Client secret into the boxes here and press Connect.",
)


class ConnectDialog(Dialog):
    """Pick Google Drive for desktop (when it's installed) or connect directly with an OAuth client."""

    def __init__(self, parent: tk.Misc, colors: dict[str, str], *, desktop: list[cloud.DesktopDrive],
                 open_url: Callable[[str], None]) -> None:
        super().__init__(parent, "Connect Google Drive", colors)
        body = self.body
        streamed = [item for item in desktop if item.streamed]
        self.choice = tk.StringVar(value="desktop" if streamed else "google")
        self.desktop = streamed[0] if streamed else None
        buttons = ttk.Frame(body, style="Card.TFrame")  # packed first so it always keeps its room
        buttons.pack(fill="x", side="bottom", pady=(12, 0))
        ttk.Button(buttons, text="Cancel", command=self.cancel).pack(side="right")
        ttk.Button(buttons, text="Connect", style="Primary.TButton", command=self._ok).pack(side="right", padx=(0, 8))
        ttk.Label(body, text="Move big files you rarely use into Google Drive", style="Section.TLabel").pack(anchor="w")
        ttk.Label(body, text="Each file is uploaded and checked, then the copy on this PC goes to the Recycle Bin. "
                             "Storage › Google Drive brings any of them back.", style="CardSmall.TLabel",
                  wraplength=int(560 * self.scale), justify="left").pack(anchor="w", pady=(2, 10))
        if self.desktop is not None:
            ttk.Radiobutton(body, text=f"Use Google Drive for desktop ({self.desktop.root}) — easiest",
                            value="desktop", variable=self.choice, command=self._sync).pack(anchor="w")
            ttk.Label(body, text="Files are copied into its My Drive folder and it uploads them. Nothing to set up.",
                      style="CardSmall.TLabel").pack(anchor="w", padx=(24, 0), pady=(0, 8))
            ttk.Radiobutton(body, text="Connect directly with my Google account", value="google",
                            variable=self.choice, command=self._sync).pack(anchor="w")
        elif desktop:
            ttk.Label(body, text=f"Google Drive for desktop is set to Mirror ({desktop[0].root}), which keeps a full "
                                 "copy on this PC — so moving files there wouldn't free space. Switch it to Stream, "
                                 "or connect directly:", style="CardSmall.TLabel", wraplength=int(560 * self.scale),
                      justify="left").pack(anchor="w", pady=(0, 8))
        self.form = ttk.Frame(body, style="Card.TFrame")
        self.form.pack(fill="x", pady=(4, 0))
        self.form.columnconfigure(1, weight=1)
        ttk.Label(self.form, text="Connecting directly needs your own free Google Cloud \"OAuth client\" (about five "
                                  "minutes, once):", style="CardSmall.TLabel", wraplength=int(560 * self.scale),
                  justify="left").grid(row=0, column=0, columnspan=2, sticky="w")
        for row, step in enumerate(STEPS, start=1):
            ttk.Label(self.form, text=step, style="CardSmall.TLabel", wraplength=int(540 * self.scale),
                      justify="left").grid(row=row, column=0, columnspan=2, sticky="w", padx=(8, 0))
        self.client_id = tk.StringVar()
        self.client_secret = tk.StringVar()
        row = len(STEPS) + 1
        ttk.Label(self.form, text="Client ID", style="Card.TLabel").grid(row=row, column=0, sticky="w", pady=(10, 2),
                                                                         padx=(0, 10))
        self.id_entry = ttk.Entry(self.form, textvariable=self.client_id)
        self.id_entry.grid(row=row, column=1, sticky="ew", pady=(10, 2))
        ttk.Label(self.form, text="Client secret", style="Card.TLabel").grid(row=row + 1, column=0, sticky="w",
                                                                             padx=(0, 10))
        self.secret_entry = ttk.Entry(self.form, textvariable=self.client_secret, show="•")
        self.secret_entry.grid(row=row + 1, column=1, sticky="ew")
        ttk.Button(self.form, text="Open Google Cloud console", style="Small.TButton",
                   command=lambda: open_url(cloud.CONSOLE_URL)).grid(row=row + 2, column=1, sticky="w", pady=(6, 0))
        ttk.Label(body, text="Only the drive.file permission is asked for: the app sees just the files it puts in "
                             "Drive, nothing else. The sign-in is stored encrypted for your Windows account.",
                  style="CardSmall.TLabel", wraplength=int(560 * self.scale), justify="left").pack(anchor="w",
                                                                                                pady=(12, 0))
        self.bind("<Return>", lambda event: self._ok())
        self._sync()
        self.present(640, 470 if not desktop else 560)

    def _sync(self) -> None:
        state = ["!disabled"] if self.choice.get() == "google" else ["disabled"]
        for entry in (self.id_entry, self.secret_entry):
            entry.state(state)

    def _ok(self) -> None:
        if self.choice.get() == "desktop" and self.desktop is not None:
            self.result = ("desktop", str(self.desktop.root), self.desktop.streamed)
        else:
            client = self.client_id.get().strip()
            if not client.endswith(".apps.googleusercontent.com"):
                messagebox.showinfo("Connect Google Drive", "Paste the Client ID from the Google Cloud console — it "
                                    "ends in .apps.googleusercontent.com.", parent=self)
                return
            self.result = ("google", client, self.client_secret.get().strip())
        self.destroy()


class CloudPanel:
    """The Google Drive tab (expects the Storage page and SmartSorterApp around it)."""

    root: tk.Tk
    settings: Any
    config_path: Path
    colors: dict[str, str]
    busy: bool
    ui_state: Any
    fs_lock: threading.Lock

    def _init_cloud(self) -> None:
        self.cloud_drive: cloud.GoogleDrive | None = None
        self.cloud_moved: list[cloud.CloudFile] = []
        self.cloud_account = ""
        # Seams the tests replace.
        self.cloud_factory: Callable[[Any], cloud.GoogleDrive] = lambda settings: cloud.GoogleDrive(
            cloud.TokenStore(Path(self.config_path).expanduser().parent / cloud.TOKEN_FILE),
            root_folder=settings.storage.cloud_folder if settings is not None else "Smart File Organizer")
        self.find_desktop: Callable[[], list[cloud.DesktopDrive]] = cloud.find_drive_desktop
        self.open_browser: Callable[[str], object] = _open_browser
        self.cloud_in_use: Callable[[str], bool] | None = None

    # ------------------------------------------------------------- target
    def google_drive(self) -> cloud.GoogleDrive:
        if self.cloud_drive is None:
            self.cloud_drive = self.cloud_factory(self.settings)
        return self.cloud_drive

    def cloud_target(self) -> Any:
        """Where files go: Google Drive (connected), a Drive for desktop folder, or None."""
        choice = str(self.ui_state.cloud_target or "")
        folder = self.settings.storage.cloud_folder if self.settings is not None else "Smart File Organizer"
        if choice.startswith("desktop:"):
            path, _, mode = choice[len("desktop:"):].rpartition("|")
            return cloud.DesktopDrive(Path(path or mode), streamed=mode == "stream", root_folder=folder)
        drive = self.google_drive()
        drive.root_folder = folder
        return drive if drive.connected else None

    def cloud_ready(self) -> bool:
        try:
            target = self.cloud_target()
        except Exception:
            return False
        return target is not None and target.ready() is None

    def cloud_candidates(self) -> list[storage.FileInfo]:
        report = self.storage_report  # type: ignore[attr-defined]
        if report is None or self.settings is None:
            return []
        options = self.settings.storage
        files = [*report.biggest, *report.inbox_files]
        return space_watch.cloud_candidates(files, min_bytes=options.cloud_min_mb * 1024 ** 2,
                                            untouched_days=options.cloud_untouched_days)

    def _cloud_status(self) -> str:
        choice = str(self.ui_state.cloud_target or "")
        if choice.startswith("desktop:"):
            target = self.cloud_target()
            problem = target.ready()
            return problem or f"Using Google Drive for desktop: {target.root}"
        drive = self.google_drive()
        if drive.connected:
            return f"Connected to Google Drive as {drive.account or 'your account'}" + (
                f" · files go to “{drive.root_folder}”" if drive.root_folder else "")
        return "Google Drive isn't connected yet — Connect… sets it up once."

    # -------------------------------------------------------------- build
    def _build_cloud_view(self, body: ttk.Frame) -> None:
        tree = self.storage_table("cloud", (("size", "Size", 84, False, "e"), ("when", "Changed", 130, False, "w"),  # type: ignore[attr-defined]
                                            ("folder", "Folder", 280, True, "w"), ("note", "", 190, False, "w")),
                                  tree_column=("File", 250))
        self.enable_ticks("cloud", whole_column=False)  # type: ignore[attr-defined]
        self.storage_tick_groups["cloud"] = ("cloud-ready", "cloud-moved")  # type: ignore[attr-defined]
        tree.bind("<Double-1>", lambda event: self._tick_double(event, "cloud") or self.open_in_drive_selected())  # type: ignore[attr-defined]
        frame = self.action_row("cloud", (  # type: ignore[attr-defined]
            ("Connect…", self.connect_cloud, "TButton", "Set up Google Drive (once)"),
            ("Open in Drive", self.open_in_drive_selected, "TButton", "Open the selected file in Google Drive"),
            ("Bring back", self.bring_back_selected, "TButton",
             "Download the selected files back to where they were"),
            ("Move to Drive", lambda: self.offload_selected("cloud"), "Primary.TButton",
             "Upload the selected files, check them, then send the copy here to the Recycle Bin")),
            scan_needed=False)
        self.cloud_buttons: list[ttk.Button] = list(frame.buttons)  # type: ignore[attr-defined]
        self.cloud_connect_button = self.cloud_buttons[0]

    def _fill_cloud(self) -> None:
        tree = self.storage_trees.get("cloud")  # type: ignore[attr-defined]
        if tree is None:
            return
        rows = self.storage_rows["cloud"]  # type: ignore[attr-defined]
        tree.delete(*tree.get_children())
        rows.clear()
        self._reset_ticks("cloud")  # type: ignore[attr-defined]
        self.cloud_moved = []
        if self.settings is not None:
            try:
                self.cloud_moved = cloud.cloud_files(Organizer(self.settings).records())
            except OSError:
                self.cloud_moved = []
        home = Path.home()
        candidates = self.cloud_candidates()
        options = getattr(self.settings, "storage", None)
        if candidates or self.storage_report is not None:  # type: ignore[attr-defined]
            total = sum(info.size for info in candidates)
            tree.insert("", tk.END, iid="cloud-ready", open=True, tags=("group",),
                        text=f"  Could move ({len(candidates):,})", values=(format_size(total) if total else "", "",
                                                                         "", ""))
            for index, info in enumerate(candidates):
                iid = f"cloud-c-{index}"
                rows[iid] = info
                idle = max(0, int((time.time() - info.last_touched) // 86400))
                tree.insert("cloud-ready", tk.END, iid=iid, text=f" {info.name}", tags=("other",),
                            image=self._tick_box("cloud", iid), values=(  # type: ignore[attr-defined]
                    format_size(info.size), format_mtime(info.modified),
                    notifier.friendly_folder(Path(info.folder), home),
                    f"untouched for {idle:,} days" if idle >= 2 else "changed recently"))
            if not candidates:
                tree.insert("cloud-ready", tk.END, iid="cloud-none", tags=("locked",),
                            text=f"Nothing of {getattr(options, 'cloud_min_mb', 50)} MB or more has sat unchanged "
                                 f"for {getattr(options, 'cloud_untouched_days', 180)} days", values=("", "", "", ""))
        if self.cloud_moved:
            total = sum(item.size for item in self.cloud_moved)
            tree.insert("", tk.END, iid="cloud-moved", open=True, tags=("group",),
                        text=f"  In Google Drive ({len(self.cloud_moved):,})", values=(format_size(total), "", "", ""))
            for index, item in enumerate(self.cloud_moved):
                iid = f"cloud-m-{index}"
                rows[iid] = item
                tree.insert("cloud-moved", tk.END, iid=iid, text=f" {item.name}", tags=("other",),
                            image=self._tick_box("cloud", iid), values=(  # type: ignore[attr-defined]
                    format_size(item.size), format_local_time(item.timestamp),
                    notifier.friendly_folder(Path(item.folder), home),
                    "Drive for desktop" if item.cloud == cloud.KIND_DESKTOP else "Google Drive"))
        empty = not rows and self.storage_report is None  # type: ignore[attr-defined]
        self._toggle_empty("cloud", empty, "Keep big files in Google Drive\nScan your drives to find big files you "  # type: ignore[attr-defined]
                           "rarely use, or pick some on Big files and Old files and choose Move to Google Drive.")
        self.storage_hints["cloud"] = self._cloud_status()  # type: ignore[attr-defined]
        connected = self.cloud_target_set()
        if hasattr(self, "cloud_connect_button"):
            self.cloud_connect_button.configure(text="Disconnect" if connected else "Connect…",
                                                command=self.disconnect_cloud if connected else self.connect_cloud)
        self._paint_ticks("cloud")  # type: ignore[attr-defined]  (group boxes, then the hint)

    def cloud_target_set(self) -> bool:
        choice = str(self.ui_state.cloud_target or "")
        if choice.startswith("desktop:"):
            return True
        return self.google_drive().connected

    def _sync_cloud_controls(self) -> None:
        for button in getattr(self, "cloud_buttons", []):
            try:
                button.configure(state="disabled" if self.busy else "normal")
            except tk.TclError:
                continue

    # --------------------------------------------------------- connecting
    def connect_cloud(self) -> None:
        if self.busy:
            return
        try:
            desktop = self.find_desktop()
        except OSError:
            desktop = []
        dialog = ConnectDialog(self.root, self.colors, desktop=desktop, open_url=lambda url: self.open_browser(url))
        if not dialog.result:
            return
        kind = dialog.result[0]
        if kind == "desktop":
            _, path, streamed = dialog.result
            self.ui_state.cloud_target = f"desktop:{path}|{'stream' if streamed else 'mirror'}"
            self._save_storage_state()  # type: ignore[attr-defined]
            self._render_storage()  # type: ignore[attr-defined]
            self.toast.show("✓  Files you move will go to Google Drive for desktop.", duration_ms=6000)  # type: ignore[attr-defined]
            return
        _, client_id, secret = dialog.result
        drive = self.google_drive()
        cancel = self.cancel_event = threading.Event()  # type: ignore[attr-defined]
        opener = self.open_browser

        def work() -> str:
            return drive.authorize(client_id, secret, open_url=opener, should_cancel=cancel.is_set)

        self._start_task("Waiting for you to allow access in your browser…", work, self._connected,  # type: ignore[attr-defined]
                         cancellable=True)

    def _connected(self, payload: object) -> None:
        self.ui_state.cloud_target = "google"
        self._save_storage_state()  # type: ignore[attr-defined]
        self._render_storage()  # type: ignore[attr-defined]
        self.status_var.set(f"Google Drive connected as {payload}")  # type: ignore[attr-defined]
        self.toast.show(f"✓  Google Drive is connected ({payload}).", duration_ms=7000)  # type: ignore[attr-defined]

    def disconnect_cloud(self) -> None:
        if self.busy:
            return
        choice = str(self.ui_state.cloud_target or "")
        if not messagebox.askyesno("Disconnect Google Drive", "Stop using Google Drive here?\n\nFiles already in "
                                   "Google Drive stay there and keep their place in Find and the history."):
            return
        if choice.startswith("desktop:"):
            self.ui_state.cloud_target = ""
            self._save_storage_state()  # type: ignore[attr-defined]
            self._render_storage()  # type: ignore[attr-defined]
            return
        drive = self.google_drive()

        def work() -> None:
            drive.disconnect()

        def done(payload: object) -> None:
            self.ui_state.cloud_target = ""
            self._save_storage_state()  # type: ignore[attr-defined]
            self._render_storage()  # type: ignore[attr-defined]
            self.status_var.set("Google Drive disconnected")  # type: ignore[attr-defined]

        self._start_task("Disconnecting Google Drive…", work, done)  # type: ignore[attr-defined]

    # ----------------------------------------------------------- moving
    def offload_selected(self, tab: str) -> None:
        if self.busy or self.settings is None:
            return
        if tab == "cloud":
            rows = self.storage_rows["cloud"]  # type: ignore[attr-defined]
            tree = self.storage_trees["cloud"]  # type: ignore[attr-defined]
            infos = [rows[iid] for iid in tree.selection() if isinstance(rows.get(iid), storage.FileInfo)]
            if not infos and "cloud-ready" in tree.selection():
                infos = [info for info in rows.values() if isinstance(info, storage.FileInfo)]
        else:
            infos = self._selected_infos(tab)  # type: ignore[attr-defined]
        if not infos:
            messagebox.showinfo("Google Drive", "Select one or more files to move first.")
            return
        target = self.cloud_target()
        if target is None:
            if messagebox.askyesno("Google Drive", "Google Drive isn't connected yet. Set it up now?"):
                self.connect_cloud()
                target = self.cloud_target()
            if target is None:
                return
        problem = target.ready()
        if problem:
            messagebox.showinfo("Google Drive", problem)
            return
        locked = [(info, info.locked(duplicate=True)) for info in infos]
        ready = [info for info, why in locked if why is None]
        if not ready:
            reasons = "\n".join(f"{info.name}: {why}" for info, why in locked[:8])
            messagebox.showinfo("Google Drive", f"None of these can be moved from here:\n\n{reasons}")
            return
        total = sum(info.size for info in ready)
        lines = [f"•  {info.name}  ({format_size(info.size)})" for info in ready[:10]]
        if len(ready) > 10:
            lines.append(f"…and {len(ready) - 10} more")
        where = getattr(target, "title", "Google Drive")
        extra = f"\n\n{len(infos) - len(ready)} other file(s) stay: they're locked." if len(ready) < len(infos) else ""
        if not messagebox.askyesno("Move to Google Drive", f"Move {len(ready)} file(s) ({format_size(total)}) to "
                                   f"{where}?\n\n" + "\n".join(lines) + "\n\nEach one is uploaded and checked first; "
                                   "then the copy on this PC goes to the Recycle Bin. Storage › Google Drive brings "
                                   "any of them back." + extra):
            return
        settings = self.settings
        hwnd = self._window_handle()  # type: ignore[attr-defined]
        recycler = self.recycler  # type: ignore[attr-defined]
        in_use = self.cloud_in_use
        cancel = self.cancel_event = threading.Event()  # type: ignore[attr-defined]
        work_queue = self.queue  # type: ignore[attr-defined]
        category = {"biggest": "Big file", "old": "Old download"}.get(tab, "Big file")
        items = [cloud.OffloadItem(info, category) for info in ready]

        def work() -> cloud.OffloadResult:
            with winshell.com_apartment():
                return cloud.offload(items, target, organizer=Organizer(settings),
                                     recycler=lambda path: recycler(path, hwnd), lock=self.fs_lock,
                                     should_cancel=cancel.is_set, in_use=in_use,
                                     on_progress=lambda done, count, label: work_queue.put(
                                         ("progress", (done, count, label))))

        self._start_task("Moving files to Google Drive…", work, self._show_offload, cancellable=True)  # type: ignore[attr-defined]

    def _show_offload(self, payload: object) -> None:
        result = payload if isinstance(payload, cloud.OffloadResult) else None
        if result is None:
            return
        report, guard = self.storage_report, self.storage_guard  # type: ignore[attr-defined]
        if result.moved and report is not None and guard is not None:
            self.storage_report = report.without([item.info.path for item in result.moved], guard)  # type: ignore[attr-defined]
        self._render_storage()  # type: ignore[attr-defined]
        if result.moved:
            self.status_var.set(f"Moved {len(result.moved)} file(s) · {format_size(result.bytes)} to Google Drive"  # type: ignore[attr-defined]
                                + (" · stopped part-way" if result.cancelled else ""))
            self.toast.show(f"✓  {format_size(result.bytes)} is in Google Drive now — empty the Recycle Bin to get "  # type: ignore[attr-defined]
                            "the space back.", [("Open Recycle Bin", self.open_recycle_bin)],  # type: ignore[attr-defined]
                            duration_ms=12000)
            self._files_changed()  # type: ignore[attr-defined]
        else:
            self.status_var.set("Nothing was moved to Google Drive")  # type: ignore[attr-defined]
        problems = []
        if result.stopped:
            problems.append(f"Stopped: {result.stopped}")
        problems += [f"{item.info.name}: kept — {why}" for item, why in result.kept[:8]]
        problems += [f"{item.info.name}: it's in Google Drive, but the copy here stayed ({why})"
                     for item, why in result.local_kept[:4]]
        if result.log_error:
            messagebox.showerror("History log", f"The history log could not be written, so moving stopped:\n\n"
                                                f"{result.log_error}")
        elif problems:
            messagebox.showwarning("Google Drive", "\n".join(problems))
        if result.stopped and "connect" in result.stopped.casefold():
            self._render_storage()  # type: ignore[attr-defined]

    def _selected_cloud_files(self) -> list[cloud.CloudFile]:
        rows = self.storage_rows["cloud"]  # type: ignore[attr-defined]
        tree = self.storage_trees["cloud"]  # type: ignore[attr-defined]
        return [rows[iid] for iid in tree.selection() if isinstance(rows.get(iid), cloud.CloudFile)]

    def open_in_drive_selected(self) -> None:
        files = self._selected_cloud_files()
        if not files:
            infos = [info for info in (self.storage_rows["cloud"].get(iid)  # type: ignore[attr-defined]
                                       for iid in self.storage_trees["cloud"].selection())  # type: ignore[attr-defined]
                     if isinstance(info, storage.FileInfo)]
            if infos:
                winshell.reveal(Path(infos[0].path))
            return
        item = files[0]
        try:
            if item.link.lower().startswith("https://"):
                winshell.open_url(item.link)
            else:
                winshell.reveal(Path(str(item.record.get("remote_path") or "")))
        except (OSError, ValueError) as exc:
            messagebox.showerror("Google Drive", str(exc))

    def bring_back_selected(self) -> None:
        files = self._selected_cloud_files()
        if self.busy or self.settings is None:
            return
        if not files:
            messagebox.showinfo("Google Drive", "Select files under “In Google Drive” first.")
            return
        settings = self.settings
        targets: dict[str, Any] = {}
        for item in files:
            if item.cloud == cloud.KIND_DESKTOP:
                targets[item.operation_id] = cloud.DesktopDrive(Path(str(item.record.get("remote_path", ""))).parent,
                                                                streamed=True)
            else:
                drive = self.google_drive()
                if not drive.connected:
                    messagebox.showinfo("Google Drive", "Connect Google Drive again to bring files back from it.")
                    return
                targets[item.operation_id] = drive
        cancel = self.cancel_event = threading.Event()  # type: ignore[attr-defined]
        work_queue = self.queue  # type: ignore[attr-defined]

        def work() -> tuple[list[str], list[str]]:
            done, failed = [], []
            organizer = Organizer(settings)
            for index, item in enumerate(files):
                if cancel.is_set():
                    break
                work_queue.put(("progress", (index, len(files), f"Bringing back {item.name}")))
                try:
                    done.append(cloud.bring_back(item, targets[item.operation_id], organizer=organizer,
                                                 lock=self.fs_lock, should_cancel=cancel.is_set))
                except (cloud.DriveError, OSError) as exc:
                    failed.append(f"{item.name}: {exc}")
            return done, failed

        def show(payload: object) -> None:
            done, failed = payload  # type: ignore[misc]
            self._render_storage()  # type: ignore[attr-defined]
            if done:
                self.toast.show(f"✓  Brought back {len(done)} file(s). The copies in Google Drive stay until you "  # type: ignore[attr-defined]
                                "delete them there.", [("Show", lambda: winshell.reveal(Path(done[0])))],
                                duration_ms=9000)
                self._files_changed()  # type: ignore[attr-defined]
            if failed:
                messagebox.showwarning("Google Drive", "Some files couldn't be brought back:\n\n" + "\n".join(failed[:8]))

        self._start_task("Bringing files back from Google Drive…", work, show, cancellable=True)  # type: ignore[attr-defined]

    def _cloud_menu(self, menu: tk.Menu, iid: str, off: str) -> None:
        row = self.storage_rows["cloud"].get(iid)  # type: ignore[attr-defined]
        if isinstance(row, storage.FileInfo):
            menu.add_command(label="Show in Explorer", command=lambda: winshell.reveal(Path(row.path)))
            menu.add_command(label="Move to Google Drive…", state=off, command=lambda: self.offload_selected("cloud"))
        elif isinstance(row, cloud.CloudFile):
            menu.add_command(label="Open in Google Drive", command=self.open_in_drive_selected)
            menu.add_command(label="Bring back", state=off, command=self.bring_back_selected)


def _open_browser(url: str) -> object:
    import webbrowser

    return webbrowser.open(url)
