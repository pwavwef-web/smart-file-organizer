from __future__ import annotations

import csv
import json
import os
import tempfile
import time
import tkinter as tk
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from smart_sorter import storage
from smart_sorter.config import load_settings
from smart_sorter.formatting import format_size
from smart_sorter.models import Classification, PlannedMove
from smart_sorter.ui import (
    ALL_CATEGORIES,
    VIEW_DUPLICATES,
    VIEW_LOW,
    SmartSorterApp,
    matches_filters,
    shorten_path,
)
from smart_sorter.ui_state import UIState, load_state, save_state, state_path
from smart_sorter.ui_theme import palette
from smart_sorter.watcher import TidyRound

MiB = 1024 * 1024


class FilterHelperTests(unittest.TestCase):
    def _move(self, name: str, category: str, confidence: float = 0.9, note: str = "") -> PlannedMove:
        return PlannedMove(Path(f"C:/in/{name}"), Path(f"C:/out/{category}/{name}"),
                           Classification(category, "{Documents}", confidence, "because", "unit"), note=note)

    def test_matches_filters_search_category_and_views(self) -> None:
        move = self._move("tax return.pdf", "PDFs")
        self.assertTrue(matches_filters(move, query="tax pdfs"))
        self.assertFalse(matches_filters(move, query="invoice"))
        self.assertTrue(matches_filters(move, category=ALL_CATEGORIES))
        self.assertFalse(matches_filters(move, category="Images"))
        self.assertFalse(matches_filters(move, view=VIEW_LOW))
        self.assertTrue(matches_filters(self._move("x.bin", "Other", 0.4), view=VIEW_LOW))
        self.assertTrue(matches_filters(self._move("d.txt", "Documents", note="duplicate -> Duplicates"),
                                        view=VIEW_DUPLICATES))

    def test_shorten_path_keeps_both_ends(self) -> None:
        value = "C:\\" + "very-long-folder\\" * 10 + "file.txt"
        short = shorten_path(value, 40)
        self.assertEqual(len(short), 40)
        self.assertTrue(short.startswith("C:\\very"))
        self.assertTrue(short.endswith("file.txt"))
        self.assertEqual(shorten_path("C:\\a.txt"), "C:\\a.txt")

    def test_ui_state_round_trip_and_bad_values(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            path = state_path(Path(temp) / "config.json")
            state = UIState(theme="dark", welcomed=True)
            for index in range(12):
                state.remember_folder(f"C:/folder{index}")
            state.remember_folder("c:/FOLDER11")
            save_state(path, state)
            loaded = load_state(path)
            self.assertEqual(loaded.theme, "dark")
            self.assertTrue(loaded.welcomed)
            self.assertEqual(loaded.recent_folders[0], "c:/FOLDER11")
            self.assertEqual(len(loaded.recent_folders), 8)
            path.write_text(json.dumps({"theme": 5, "welcomed": "yes", "page": "rules"}), encoding="utf-8")
            loaded = load_state(path)
            self.assertEqual((loaded.theme, loaded.welcomed, loaded.page), ("light", False, "rules"))
            path.write_text("not json", encoding="utf-8")
            self.assertEqual(load_state(path), UIState())


class UIFlowTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.base = Path(self.temp.name)
        self.inbox = self.base / "inbox"
        self.inbox.mkdir()
        self.config = self.base / "config.json"
        self.config.write_text(json.dumps({
            "inbox_folders": ["inbox"], "library_root": "sorted", "log_file": "history.jsonl",
            "locations": {name: f"sorted/{name}" for name in ("Documents", "Pictures", "Videos", "Music")},
            "minimum_age_seconds": 0, "gemini": {"enabled": False}, "notifications": {"enabled": False},
            "rules": [{"name": "Invoices", "destination": "{Documents}\\Invoices", "keywords": ["invoice"],
                       "extensions": [], "priority": 80}],
        }), encoding="utf-8")
        for name, text in (("a-notes.txt", "notes"), ("b-invoice.txt", "invoice amount due"),
                           ("c-data.json", "{}"), ("d-sheet.csv", "a,b")):
            (self.inbox / name).write_text(text, encoding="utf-8")
        self.root = tk.Tk()
        self.root.withdraw()
        self.app = SmartSorterApp(self.root, self.config)

    def tearDown(self) -> None:
        try:
            self.root.destroy()
        except tk.TclError:
            pass
        self.temp.cleanup()

    def wait(self) -> None:
        deadline = time.monotonic() + 10
        while self.app.busy and time.monotonic() < deadline:
            self.root.update()
            time.sleep(0.01)
        self.assertFalse(self.app.busy)
        self.root.update()

    def preview(self) -> None:
        self.app.preview()
        self.wait()

    def names(self) -> list[str]:
        return [self.app.tree.item(iid, "values")[0] for iid in self.app.tree.get_children()]

    def test_search_category_filter_and_sorting(self) -> None:
        self.preview()
        self.assertEqual(len(self.names()), 4)
        self.app.search_var.set("invoice")
        self.app._render_plan()
        self.assertEqual(self.names(), ["b-invoice.txt"])
        self.app.search_var.set("")
        self.app.category_filter_var.set("Data")
        self.assertEqual(self.names(), ["c-data.json"])
        self.app.category_filter_var.set(ALL_CATEGORIES)
        self.app._sort_by("file")
        self.assertEqual(self.names(), sorted(self.names(), key=str.casefold))
        self.app._sort_by("file")
        self.assertEqual(self.names(), sorted(self.names(), key=str.casefold, reverse=True))
        self.assertIn("▼", self.app.tree.heading("file", "text"))

    def test_preview_flags_rows_that_need_a_new_folder(self) -> None:
        self.preview()
        notes = {self.app.moves_by_iid[iid].source.name: self.app._row_note(iid) for iid in self.app.tree.get_children()}
        self.assertEqual(set(notes.values()), {"new folder"})
        self.assertIn("new folder(s)", self.app.status_var.get())

    def test_folders_page_finds_keeps_and_merges_twins(self) -> None:
        general = self.base / "sorted" / "Documents" / "General"
        for name, files in (("Action Plan", 1), ("Action Plans", 2), ("Assignments", 1)):
            (general / name).mkdir(parents=True)
            for index in range(files):
                (general / name / f"{name}-{index}.docx").write_text(name, encoding="utf-8")
        self.app._show_page("folders")
        self.assertEqual([(group.keep, group.others) for group in self.app.folder_groups],
                         [("Action Plans", ("Action Plan",))])
        self.assertEqual(self.app.sidebar.badges.get("folders"), "1")
        self.assertTrue(self.app.sidebar.canvas.find_withtag("badge-folders"))
        self.assertEqual(self.app.folder_stat_vars["files"].get(), "1")

        self.app.folder_tree.selection_set("group-0-0")
        self.app._keep_selected_folder()
        self.assertEqual(self.app.folder_groups[0].keep, "Action Plan")
        self.app.refresh_folders()  # the choice survives a rescan
        self.assertEqual(self.app.folder_groups[0].keep, "Action Plan")

        with patch("smart_sorter.ui.messagebox.askyesno", return_value=True):
            self.app.merge_folder_groups(list(self.app.folder_groups))
            self.wait()
        self.assertFalse((general / "Action Plans").exists())
        self.assertEqual(len(list((general / "Action Plan").iterdir())), 3)
        self.assertEqual(self.app.folder_groups, [])
        self.assertIsNone(self.app.sidebar.badges.get("folders"))
        self.assertFalse(self.app.sidebar.canvas.find_withtag("badge-folders"))
        self.assertEqual(self.app.history_data[0]["count"], 2)

        with patch("smart_sorter.ui.messagebox.askyesno", return_value=True):
            self.app.undo_batch(self.app.history_data[0]["batch_id"])
            self.wait()
        self.assertEqual(len(list((general / "Action Plans").iterdir())), 2)
        self.assertEqual(len(self.app.folder_groups), 1)

    def test_remove_rows_and_change_category(self) -> None:
        self.preview()
        first = self.app.tree.get_children()[0]
        self.app.tree.selection_set(first)
        self.app.remove_selected_rows()
        self.assertEqual(len(self.app.preview_moves), 3)
        target = next(iid for iid in self.app.tree.get_children()
                      if self.app.moves_by_iid[iid].source.name == "d-sheet.csv")
        self.app.tree.selection_set(target)

        class Picked:
            def __init__(self, *args: object, **kwargs: object) -> None:
                self.result = "Invoices"

        with patch("smart_sorter.ui.CategoryDialog", Picked):
            self.app.change_category()
        move = self.app.moves_by_iid[target]
        self.assertEqual(move.classification.category, "Invoices")
        self.assertEqual(move.classification.source, "manual")
        self.assertIn("Invoices", str(move.destination))

    def test_organize_marks_rows_moved_and_keeps_the_rest(self) -> None:
        self.preview()
        rows = self.app.tree.get_children()
        self.app.tree.selection_set(rows[:2])
        with patch("smart_sorter.ui.messagebox.askyesno", return_value=True) as ask:
            self.app.apply_selected()
        self.wait()
        self.assertIn("Organize 2 files", ask.call_args.args[1])
        states = sorted(self.app.row_state.values())
        self.assertEqual(states, ["moved", "moved", "pending", "pending"])
        self.assertEqual(len(self.app.preview_moves), 2)
        self.assertEqual(len(self.app.history.get_children()), 1)
        self.assertIsNotNone(self.app.toast.frame)

    def test_failed_move_is_reported_on_its_row(self) -> None:
        self.preview()
        locked = self.inbox / "a-notes.txt"
        real_move = __import__("shutil").move

        def fussy(source: str, destination: str) -> str:
            if Path(source) == locked:
                raise PermissionError(13, "The file is in use")
            return real_move(source, destination)

        self.app._select_all()
        with patch("smart_sorter.ui.messagebox.askyesno", return_value=True), \
                patch("smart_sorter.organizer.shutil.move", fussy), \
                patch("smart_sorter.ui.messagebox.showwarning") as warn:
            self.app.apply_selected()
            self.wait()
        warn.assert_called_once()
        failed = [iid for iid, state in self.app.row_state.items() if state == "failed"]
        self.assertEqual(len(failed), 1)
        self.assertIn("in use", self.app.row_error[failed[0]])
        self.assertTrue(locked.exists())

    def test_undo_specific_older_batch_from_activity(self) -> None:
        self.preview()
        rows = list(self.app.tree.get_children())
        with patch("smart_sorter.ui.messagebox.askyesno", return_value=True):
            self.app.tree.selection_set(rows[0])
            self.app.apply_selected()
            self.wait()
            self.app.tree.selection_set(rows[1])
            self.app.apply_selected()
            self.wait()
        self.assertEqual(len(self.app.history.get_children()), 2)
        older = self.app.history.get_children()[-1]
        self.app.history.selection_set(older)
        with patch("smart_sorter.ui.messagebox.askyesno", return_value=True):
            self.app._undo_selected_batch()
        self.wait()
        statuses = [self.app.history.item(iid, "values")[3] for iid in self.app.history.get_children()]
        self.assertEqual(statuses, ["Kept", "Undone"])

    def test_ignore_kind_updates_config_and_plan(self) -> None:
        self.preview()
        with patch("smart_sorter.ui.messagebox.askyesno", return_value=True):
            self.app.ignore_kind(extension=".json")
        raw = json.loads(self.config.read_text(encoding="utf-8"))
        self.assertIn(".json", raw["ignored_extensions"])
        self.assertIn(".part", raw["ignored_extensions"])  # defaults kept
        self.assertNotIn("c-data.json", self.names())
        self.assertTrue((self.base / "config.json.bak").exists())

    def test_settings_form_saves_and_reloads(self) -> None:
        self.app.s_vars["interval"].set("42")
        self.app.s_vars["cleanup"].set(True)
        self.assertTrue(self.app.settings_dirty)
        self.app.save_settings()
        settings = load_settings(self.config)
        self.assertEqual(settings.scan_interval_seconds, 42)
        self.assertTrue(settings.cleanup_empty_folders)
        self.assertFalse(self.app.settings_dirty)
        self.app.s_vars["interval"].set("soon")
        with patch("smart_sorter.ui.messagebox.showerror") as error:
            self.app.save_settings()
        error.assert_called_once()
        self.assertEqual(load_settings(self.config).scan_interval_seconds, 42)

    def test_add_and_delete_rule(self) -> None:
        new_rule = {"name": "Notes", "destination": "{Documents}\\Notes", "keywords": ["notes"],
                    "extensions": ["txt"], "priority": 90}
        with patch.object(SmartSorterApp, "_rule_dialog", return_value=new_rule):
            self.app.add_rule()
        names = [rule["name"] for rule in json.loads(self.config.read_text(encoding="utf-8"))["rules"]]
        self.assertEqual(names, ["Invoices", "Notes"])
        self.assertEqual(len(self.app.rules_tree.get_children()), 2)
        self.app.rules_tree.selection_set("rule-1")
        with patch("smart_sorter.ui.messagebox.askyesno", return_value=True):
            self.app.delete_rule()
        names = [rule["name"] for rule in json.loads(self.config.read_text(encoding="utf-8"))["rules"]]
        self.assertEqual(names, ["Invoices"])

    def test_export_plan_writes_csv(self) -> None:
        self.preview()
        target = self.base / "plan.csv"
        with patch("smart_sorter.ui.filedialog.asksaveasfilename", return_value=str(target)):
            self.app.export_plan()
        with target.open(encoding="utf-8-sig") as handle:
            rows = list(csv.DictReader(handle))
        self.assertEqual(len(rows), 4)
        self.assertEqual({row["status"] for row in rows}, {"pending"})

    def test_auto_tidy_round_updates_history_and_toast(self) -> None:
        self.app._set_auto_tidy(True, confirm=False)
        try:
            self.assertTrue(self.app.auto_tidy is not None and self.app.auto_tidy.running)
            deadline = time.monotonic() + 10
            while any(self.inbox.iterdir()) and time.monotonic() < deadline:
                self.root.update()
                time.sleep(0.05)
            for _ in range(5):
                self.app._tick()
                self.root.update()
        finally:
            self.app._set_auto_tidy(False)
        self.assertFalse(any(self.inbox.iterdir()))
        self.assertEqual(len(self.app.history.get_children()), 1)
        self.assertTrue(self.app.last_auto_round.startswith("Last sorted 4 file(s)"))
        self.app._handle_auto_round(TidyRound(batch_id=None, error="disk full"))
        self.assertIn("disk full", self.app.status_var.get())

    def test_session_end_closes_without_asking_and_keeps_auto_tidy(self) -> None:
        self.app._set_auto_tidy(True, confirm=False)
        self.app._session_ending()  # what Windows sends before sign-out or an upgrade
        with patch("smart_sorter.ui.messagebox.askyesno", side_effect=AssertionError("asked")):
            self.app.close()
        self.assertTrue(load_state(state_path(self.config.resolve())).auto_tidy)
        with self.assertRaises(tk.TclError):
            self.root.winfo_exists()

    def test_theme_switch_and_state_saved_on_close(self) -> None:
        self.app.set_theme("dark")
        self.assertEqual(self.app.colors["bg"], palette("dark")["bg"])
        self.assertEqual(self.app.colors["mode"], "dark")
        self.app._show_page("insights")
        self.app.close()
        state = load_state(state_path(self.config.resolve()))
        self.assertEqual((state.theme, state.page), ("dark", "insights"))

    def test_open_folder_request_previews_that_folder(self) -> None:
        other = self.base / "elsewhere"
        other.mkdir()
        (other / "photo.png").write_bytes(b"\x89PNG")
        self.app.open_folder_request(str(other))
        self.wait()
        self.assertEqual(self.names(), ["photo.png"])
        self.assertIn(str(other), self.app.ui_state.recent_folders)


def _image(value: object) -> str:
    """A row's or heading's image name (Tk hands back a string or a 1-tuple)."""
    return str(value[0] if isinstance(value, tuple) and value else value)


class _FakeScan:
    """Stands in for a scan that is still running."""

    def __init__(self) -> None:
        self.cancelled = False

    @property
    def running(self) -> bool:
        return not self.cancelled

    def cancel(self) -> None:
        self.cancelled = True

    def poll(self):
        return None, None, None, False


class StoragePageTests(UIFlowTests.__bases__[0]):  # a plain TestCase sharing the UIFlowTests fixture
    tearDown = UIFlowTests.tearDown

    def setUp(self) -> None:
        UIFlowTests.setUp(self)
        # Never measure (or clear) the real machine's temporary files and caches.
        self.app.junk_kinds_factory = lambda settings: []
        self.app.system_facts = lambda: (True, 0)
        self.app.running_apps = lambda: set()
    wait = UIFlowTests.wait
    preview = UIFlowTests.preview

    def make_disk(self) -> Path:
        disk = self.base / "disk"
        blob = os.urandom(MiB + 1000)
        for folder in ("Music", "Downloads", "Desktop"):
            (disk / folder).mkdir(parents=True)
        (disk / "Music" / "song.mp3").write_bytes(blob)
        (disk / "Downloads" / "song (1).mp3").write_bytes(blob)
        (disk / "Desktop" / "song - Copy.mp3").write_bytes(blob)
        (disk / "Downloads" / "big.iso").write_bytes(os.urandom(200_000))
        return disk

    def use_disk(self, disk: Path) -> None:
        app = self.app
        app.list_drives = lambda: [storage.drive_for_folder(disk, label="Test disk")]
        app.guard_factory = lambda settings: replace(storage.default_guard(settings, config_path=self.config),
                                                     protect_appdata=False)
        app.recycle_policy = lambda root: (False, None)
        app.bin_info = lambda root: None
        self.bin = self.base / "bin"
        self.bin.mkdir(exist_ok=True)
        app.recycler = lambda path, hwnd: os.replace(path, self.bin / f"{len(os.listdir(self.bin))}-{Path(path).name}")

    def wait_scan(self) -> None:
        deadline = time.monotonic() + 20
        while self.app.storage_scan is not None and time.monotonic() < deadline:
            self.root.update()
            time.sleep(0.01)
        self.assertIsNone(self.app.storage_scan)
        self.root.update()

    def test_showing_the_page_lists_drives_but_never_scans(self) -> None:
        calls = []
        self.app.list_drives = lambda: calls.append(1) or []
        with patch("smart_sorter.storage.scan", side_effect=AssertionError("no scan until asked")):
            self.app._show_page("storage")
            self.root.update()
            self.assertEqual(self.app.storage_tab_var.get(), "suggest")  # suggestions first, no scan needed
            self.assertFalse(self.app.storage_intro.winfo_manager())
            self.app.show_storage_tab("overview")
            self.root.update()
        self.assertEqual(calls, [1])
        self.assertIsNone(self.app.storage_report)
        self.assertTrue(self.app.storage_intro.winfo_manager())  # the tabs that need a scan say so
        self.assertEqual(str(self.app.storage_buttons[0].cget("state")), "disabled")

    def test_scan_fills_tiles_and_recycle_all_keeps_one_copy(self) -> None:
        self.preview()
        self.app._select_all()
        with patch("smart_sorter.ui.messagebox.askyesno", return_value=True):
            self.app.apply_selected()
        self.wait()
        disk = self.make_disk()
        self.use_disk(disk)
        self.app._show_page("storage")
        self.app.start_storage_scan()
        self.wait_scan()
        report = self.app.storage_report
        self.assertIsNotNone(report)
        self.assertEqual(len(report.duplicates), 1)
        self.assertEqual(self.app.storage_stat_vars["duplicates"].get(), format_size(2 * (MiB + 1000)))
        self.assertFalse(self.app.storage_intro.winfo_manager())
        self.app.storage_tab_var.set("duplicates")
        self.app._storage_tab_changed()
        tree = self.app.storage_trees["duplicates"]
        tree.selection_set(*tree.get_children(), *tree.get_children(tree.get_children()[0]))  # every copy
        with patch("smart_sorter.ui.messagebox.askyesno", return_value=True) as ask:
            self.app._recycle_duplicates(selected=True)
            self.wait()
        self.assertIn("Move 2 files", ask.call_args.args[1])
        self.assertTrue((disk / "Music" / "song.mp3").exists())
        self.assertFalse((disk / "Downloads" / "song (1).mp3").exists())
        self.assertEqual(len(os.listdir(self.bin)), 2)
        self.assertEqual(self.app.storage_report.duplicates, [])
        statuses = [self.app.history.item(iid, "values")[3] for iid in self.app.history.get_children()]
        self.assertTrue(statuses[0].startswith("In Recycle Bin"))
        self.assertEqual(statuses[1], "Kept")
        # Ctrl+Z after a clean-up explains the Recycle Bin instead of undoing the older sort
        with patch.object(SmartSorterApp, "explain_recycle_restore") as explain, \
                patch("smart_sorter.ui.messagebox.askyesno", return_value=True) as ask:
            self.app.undo_last_batch()
            self.wait()
        explain.assert_called_once()
        ask.assert_not_called()
        self.assertFalse((self.inbox / "a-notes.txt").exists())

    def test_big_files_recycle_and_activity_details(self) -> None:
        disk = self.make_disk()
        self.use_disk(disk)
        self.app._show_page("storage")
        self.app.start_storage_scan()
        self.wait_scan()
        tree = self.app.storage_trees["biggest"]
        iso = next(iid for iid in tree.get_children() if tree.item(iid, "values")[0] == "big.iso")
        tree.selection_set(iso)
        with patch("smart_sorter.ui.messagebox.askyesno", return_value=True):
            self.app._recycle_selected("biggest")
            self.wait()
        self.assertFalse((disk / "Downloads" / "big.iso").exists())
        self.assertNotIn("big.iso", [tree.item(iid, "values")[0] for iid in tree.get_children()])
        batch = self.app.history_data[0]
        self.assertEqual((batch["kind"], batch["count"]), ("recycle", 1))

    def test_big_files_tick_several_and_recycle_them_together(self) -> None:
        disk = self.make_disk()
        (disk / "Downloads" / "movie.mkv").write_bytes(os.urandom(300_000))
        (disk / "Desktop" / "app" / "node_modules").mkdir(parents=True)
        (disk / "Desktop" / "app" / "node_modules" / "engine.bin").write_bytes(os.urandom(250_000))
        self.use_disk(disk)
        self.app._show_page("storage")
        self.app.storage_tab_var.set("biggest")
        self.app._storage_tab_changed()
        self.app.start_storage_scan()
        self.wait_scan()
        app, tree = self.app, self.app.storage_trees["biggest"]
        by_name = {tree.item(iid, "values")[0]: iid for iid in tree.get_children()}
        movie, iso, engine = by_name["movie.mkv"], by_name["big.iso"], by_name["engine.bin"]
        images = app.check_images
        self.assertEqual(_image(tree.item(movie, "image")), str(images["off"]))
        self.assertEqual(_image(tree.item(engine, "image")), str(images["locked"]))  # project files never tick
        # each box adds its row; nothing else is dropped
        app._tick_rows("biggest", movie)
        app._tick_rows("biggest", iso)
        self.root.update()
        self.assertEqual(set(tree.selection()), {movie, iso})
        self.assertEqual(_image(tree.item(movie, "image")), str(images["on"]))
        self.assertEqual(_image(tree.heading("#0", "image")), str(images["some"]))
        self.assertIn("2 files selected", app.storage_hint.cget("text"))
        app._tick_rows("biggest", iso)  # a second click unticks
        self.root.update()
        self.assertEqual(tree.selection(), (movie,))
        self.assertEqual(_image(tree.item(iso, "image")), str(images["off"]))
        app._tick_rows("biggest", engine)  # a locked box does nothing
        self.assertEqual(tree.selection(), (movie,))
        # the heading box (or Ctrl+A) ticks every row that can be cleared, and again unticks them
        app.tick_all("biggest")
        self.root.update()
        ready = [iid for iid in tree.get_children() if iid != engine]
        self.assertEqual(set(tree.selection()), set(ready))
        self.assertEqual(_image(tree.heading("#0", "image")), str(images["on"]))
        app.tick_all("biggest")
        self.root.update()
        self.assertEqual(tree.selection(), ())
        self.assertEqual(_image(tree.heading("#0", "image")), str(images["off"]))
        app._tick_rows("biggest", movie)
        app._tick_rows("biggest", iso)
        with patch("smart_sorter.ui.messagebox.askyesno", return_value=True) as ask:
            app._recycle_selected("biggest")
            self.wait()
        self.assertIn("Move 2 files", ask.call_args.args[1])
        self.assertFalse((disk / "Downloads" / "movie.mkv").exists())
        self.assertFalse((disk / "Downloads" / "big.iso").exists())
        self.assertTrue((disk / "Desktop" / "app" / "node_modules" / "engine.bin").exists())
        names = [tree.item(iid, "values")[0] for iid in tree.get_children()]
        self.assertNotIn("movie.mkv", names)
        self.assertEqual(tree.selection(), ())
        self.assertNotIn("selected", app.storage_hint.cget("text"))

    def test_another_task_finishing_mid_scan_keeps_clean_up_off(self) -> None:
        self.use_disk(self.make_disk())
        self.app._show_page("storage")
        self.app.start_storage_scan()
        self.wait_scan()
        self.assertEqual(str(self.app.storage_buttons[-1].cget("state")), "normal")
        self.app.storage_scan = _FakeScan()
        self.app._set_busy(True)
        self.app._set_busy(False)
        self.assertTrue(all(str(button.cget("state")) == "disabled" for button in self.app.storage_buttons))
        self.assertEqual(str(self.app.storage_scan_button.cget("state")), "disabled")

    def test_escape_and_close_stop_a_running_scan_without_asking(self) -> None:
        fake = _FakeScan()
        self.app.storage_scan = fake
        self.app._show_page("storage")
        self.app._escape()
        self.assertTrue(fake.cancelled)
        other = _FakeScan()
        self.app.storage_scan = other
        with patch("smart_sorter.ui.messagebox.showinfo", side_effect=AssertionError("asked")), \
                patch("smart_sorter.ui.messagebox.askyesno", side_effect=AssertionError("asked")):
            self.app.close()
        self.assertTrue(other.cancelled)

    def test_sidebar_has_eight_pages_and_a_beta_tag(self) -> None:
        self.assertTrue(self.root.bind("<Control-Key-8>"))
        sidebar = self.app.sidebar
        self.assertTrue(sidebar.canvas.find_withtag("tag-storage"))
        self.app.set_theme("dark")
        self.assertTrue(sidebar.canvas.find_withtag("tag-storage"))
        for height in (560, 600, 650):
            sidebar.size = (sidebar.px(212), sidebar.px(height))
            sidebar._layout()
            self.assertLessEqual(sidebar.auto_box[3], sidebar.toggle_box[1], height)
        sidebar.size = (sidebar.px(212), sidebar.px(560))
        sidebar._layout()
        self.assertEqual(sidebar.item, 34)  # short window: compact rows

    def test_storage_choices_round_trip(self) -> None:
        path = state_path(self.config)
        state = UIState(storage_drives=["C:", "D:"], storage_tab="duplicates", storage_months="12")
        save_state(path, state)
        loaded = load_state(path)
        self.assertEqual((loaded.storage_drives, loaded.storage_tab, loaded.storage_months),
                         (["C:", "D:"], "duplicates", "12"))


if __name__ == "__main__":
    unittest.main()
